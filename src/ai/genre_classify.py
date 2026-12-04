# ゲーム名からジャンルを当てる (ver15 resolve1 §4.3 / 任意・既定 OFF)
#
# 何のためにあるか:
#   archive/category.py は ids → names → keywords の表でジャンルを決める。
#   表に無い新しいゲームは unknown になり、「必ず残す区間」の規則が効かない。
#   そこを AI へ 1 回だけ聞けるようにする。
#
# 既定 OFF の理由 (§4.3):
#   カテゴリーの誤判定は「残す区間の規則が丸ごと入れ替わる」ため、黙って推測させない。
#   利用者が archive.category.genre_map へ 1 行足すほうが確実である。
#   映像イベント検出 (D3 / 既定 ON) とは別の鍵として持つ。
#
# 送るもの:
#   **ゲーム名と選択肢だけ**。VOD ID・タイトル・パス・利用者の情報は送らない
#   (ai/context_builder.py §5.5 の方針)。
#
# 1 本あたり最大 1 回。答えは %LOCALAPPDATA%\Stretheus\ai\genres.json へ控え、
# 次回からは聞かない (同じゲームで毎回払わない)。
import os
import time

from ..exceptions import AiError
from ..utils.logger import get_logger
from . import config as ai_config
from . import plan_schema, prompts, remote, store
from .provider import AiRequest

_logger = get_logger(__name__)

# 控えの置き場 (ai/store.py の root の下)
_CACHE_NAME = "genres.json"

# 前置きを使い回す意思表示 (§6.4)
_CACHE_PREFIX = "classify_genre-v1"

# 聞く相手に見せる選択肢。unknown は「当てはまらない」の答えとして使う
_CHOICES = ("fps", "race", "moba", "irl")


# 控えの場所
def cache_path(root=""):
    return os.path.join(root or store.root_dir(), _CACHE_NAME)


# ジャンルを聞く関数を返す (archive/category.genre_of の classify へ渡す形)。
#
# 戻り値: classify(game_name) -> {"genre","confidence"} / None
#         プロバイダーが無い・設定で切ってあるときは None (= 聞かない)
#
# 呼び出し側 (pipeline/ai_runner) は archive へ**関数として**渡す。
# これで archive/ は ai/ を import しない (依存の向きを保つ)。
def classifier(settings, provider, cache=None):
    if provider is None:
        return None

    saved = cache if isinstance(cache, dict) else store.load_json(cache_path(), {})
    saved = saved if isinstance(saved, dict) else {}
    cfg = ai_config.ai_config(settings)
    asked = {"count": 0}

    def classify(game, game_id=""):
        key = _key(game, game_id)
        if not key:
            return None
        if key in saved:
            _logger.info("ジャンルの控えを使います: %s → %s", key, saved[key].get("genre"))

            return dict(saved[key])
        if asked["count"] >= 1:
            # 1 本あたり 1 回まで (§4.3)。同じ配信で何度も聞かない
            return None
        asked["count"] += 1
        answer = _ask(provider, cfg, game)
        if answer is None:
            return None
        saved[key] = dict(answer, at=time.time())
        try:
            store.save_json(saved, cache_path())
        except OSError as e:
            _logger.warning("ジャンルの控えを保存できませんでした: %s", e)

        return answer

    return classify


# 控えの鍵。game_id があればそれ (改名で変わらない)、無ければ正規化した名前
def _key(game, game_id=""):
    wanted = str(game_id or "").strip()
    if wanted:
        return "id:" + wanted
    name = store.slugify(str(game or "").strip().lower())

    return ("name:" + name) if name else ""


# AI へ 1 回聞く (失敗しても None を返すだけ。採点は止めない)
def _ask(provider, cfg, game):
    wire_role, model_key = _roles_for(provider)
    request = AiRequest(
        role=wire_role, system=prompts.CLASSIFY_GENRE,
        payload={"game": str(game or ""), "genres": list(_CHOICES)},
        schema=plan_schema.classify_genre_schema(),
        cache_prefix_id=_CACHE_PREFIX,
        max_output_tokens=cfg["max_output_tokens"],
        model_key=model_key)
    try:
        completion = provider.complete_json(request)
        answer = plan_schema.normalize_genre(completion.result, _CHOICES)
    except AiError as e:
        _logger.warning("ジャンルの判定に失敗しました (表の判定で続けます): %s", e)

        return None
    if answer is None:
        # 選択肢の外・unknown の答え (当てはまらないと言われた)
        _logger.info("AI はジャンルを決められませんでした: %r", game)

        return None
    _logger.info("AI のジャンル判定: %r → %s (確信度 %.2f)",
                 game, answer["genre"], answer["confidence"])

    return answer


# 線の上で使う役。サーバーの許可リストに classify は入っている (§4.3)
def _roles_for(provider):
    want = ai_config.ROLE_CLASSIFY
    wire = remote.wire_role(want)
    getter = getattr(provider, "server_config", None)
    if getter is None:
        return want, want
    try:
        roles = getattr(getter(), "roles", None)
    except Exception as e:  # noqa: BLE001 (構成を引けなくても試す)
        _logger.debug("AI の構成を引けませんでした: %s", e)

        return want, want
    if isinstance(roles, dict) and wire not in roles:
        _logger.info("サーバーが %s をまだ受け付けないため %s として送ります",
                     wire, remote.wire_role(ai_config.ROLE_SCENE_EVAL))

        return ai_config.ROLE_SCENE_EVAL, want

    return want, want
