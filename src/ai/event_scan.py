# 映像イベント検出 (ver15 resolve1 §6.3 / D3)
#
# 「キルした / クラッシュした瞬間」を画面から拾う。
#
# なぜ採点スイープ (scene_scanner) と別に要るのか:
#   ai.scan.frame_interval_sec は 30 秒である。キル 1 回 (約 2〜4 秒) ・
#   クラッシュ (約 2 秒) は 30 秒の隙に落ちるため、**今のフレームからは当てられない**。
#   一方で全長を 2 秒間隔にすると 6,500 秒の VOD で 3,250 枚 = 約 200 回の呼び出しとなり
#   ai.cost.max_calls_per_project (60) を超える。
#
# そこで**アンカー方式**を採る (§6.3.2):
#   音のリアクション (D1) を手がかりに、その前後 anchor_span_sec だけを
#   frame_interval_sec で密に見る。声が動いていない所のキルは拾えないが、
#   そこは切り抜きの価値も低いので割り切る。
#
# 決まり:
#   ・**前置き (prompts.EVENT_SCAN) はジャンルごとに変えない。** ジャンル・拾う種類・
#     その説明は payload へ入れる (キャッシュの前方一致を壊さない / resolve1.md §6.4)。
#   ・1 区間が失敗しても残りで続ける。全滅したら空を返し、呼び出し側は D1/D2 で続ける。
#   ・Qt は引かない。プロバイダーは呼び出し側が渡す (テストは差し替える)。
import base64
import os

from ..exceptions import AiError
from ..utils.logger import get_logger
from . import config as ai_config
from . import plan_schema, prompts, remote, vision
from .provider import AiImage, AiRequest

_logger = get_logger(__name__)

# 前置きを使い回す意思表示 (resolve1.md §6.4)
_CACHE_PREFIX = "event_scan-v1"

# リアクション以外の種類が無いジャンル (irl 等) は呼ばない。
# 画面から拾う出来事が無く、送っても費用だけが増える (§6.3.4)。
_SKIP_KIND = "reaction"


# 映像イベントを検出する (VOD 秒・開始順)。
#
# input_path  : 元 VOD
# settings    : setting.json
# provider    : ai/provider.AiProvider (None なら何もしない)
# anchors     : 音のリアクション (archive/keep_events.detect の結果)。
#               at / score / genre を見る。空なら何もしない
# spans       : ジャンルの時間割 (archive/category.genre_timeline の結果)
# rules       : archive/config.keep_rules_config の結果 (ジャンル別の種類と説明)。
#               渡さなければ settings から読む (ai/ は archive/ を遅延 import する)
# per_sec     : 1 秒ごとの {"rms","peak"} (features.scan_audio の per_sec)。あれば添える
# frames      : フレーム抽出の差し替え口 (テストは ffmpeg を呼ばない)
#
# 失敗しても例外を上げない。空の一覧を返し、呼び出し側は D1/D2 だけで続ける。
def scan(input_path, settings, provider, anchors=None, spans=None, rules=None,
         duration_sec=0.0, per_sec=None, workdir="", frames=None,
         progress_cb=None, cancel_cb=None, report=None):
    cfg = ai_config.ai_config(settings)
    scan_cfg = cfg["event_scan"]
    if not scan_cfg.get("enabled", True) or provider is None:
        _logger.info("映像イベント検出を行いません (設定 %s / プロバイダー %s)",
                     scan_cfg.get("enabled", True), provider is not None)

        return []
    if not anchors:
        _logger.info("アンカー (音の山) が無いため映像イベント検出を行いません")

        return []

    rules = rules if isinstance(rules, dict) else _keep_rules(settings)
    duration = float(duration_sec or 0.0)
    picked = _pick_anchors(anchors, rules, scan_cfg)
    if not picked:
        _logger.info("映像から拾う出来事があるアンカーがありません (ジャンル規則が空)")

        return []

    ranges = _ranges_for(picked, scan_cfg, duration)
    extract = frames if frames is not None else vision.frames_in_ranges
    shots = extract(input_path, workdir or os.path.dirname(os.path.abspath(input_path)),
                    settings, [(r["start"], r["end"]) for r in ranges],
                    interval_sec=float(scan_cfg.get("frame_interval_sec") or 2.0),
                    edge_px=int(scan_cfg.get("frame_edge_px") or 512),
                    max_frames=0,
                    fast_decode=bool(scan_cfg.get("fast_decode", True)))
    if not shots:
        # 画像が無いまま文字だけで送らない。それでは要望 (画面を見る) を満たさない
        _logger.warning("フレームを抜けなかったため映像イベント検出を飛ばします")

        return []

    wire_role, model_key = _roles_for(provider)
    system = prompts.render(prompts.EVENT_SCAN,
                            max_reason_chars=int(scan_cfg.get("max_reason_chars") or 60),
                            language=_language(settings))
    schema = plan_schema.event_scan_schema(
        max_reason_chars=int(scan_cfg.get("max_reason_chars") or 60))
    image_limit = _image_limit(provider, scan_cfg)
    max_calls = max(int(scan_cfg.get("max_calls") or 0), 0)

    events = []
    calls = 0
    for position, span in enumerate(ranges):
        if cancel_cb is not None and cancel_cb():
            break
        if max_calls and calls >= max_calls:
            _logger.info("映像イベント検出の呼び出し上限 (%d 回) に達しました", max_calls)
            break
        if progress_cb is not None:
            progress_cb(position / max(len(ranges), 1), position + 1, len(ranges))
        found, called = _scan_range(provider, system, schema, cfg, scan_cfg, rules,
                                    span, shots, per_sec, position, report,
                                    wire_role, model_key, image_limit)
        calls += 1 if called else 0
        events.extend(found)

    _cleanup(shots)
    events.sort(key=lambda e: e["at"])
    _logger.info("映像イベント検出完了: 区間 %d / 呼び出し %d 回 → 出来事 %d 件",
                 len(ranges), calls, len(events))

    return events


# ジャンル別の規則を archive から読む (遅延 import / context_builder と同じ作法)
def _keep_rules(settings):
    from ..archive import config as archive_config      # noqa: PLC0415

    return archive_config.keep_rules_config(settings)


# そのジャンルで**映像から拾う**種類 (reaction は音で拾うので除く)
def kinds_for(genre, rules):
    entry = (rules or {}).get(genre) or {}
    kinds = [kind for kind in (entry.get("events") or {}) if kind != _SKIP_KIND]

    return sorted(kinds)


# アンカーを選ぶ (点の高い順に max_anchors 件 / §6.3.2)。
# 映像から拾う種類が無いジャンル (irl / unknown) のアンカーは外す。
# すでに AI が見つけた出来事 (source=ai) はアンカーにしない (二度見にならないように)。
def _pick_anchors(anchors, rules, scan_cfg):
    usable = []
    for anchor in anchors or []:
        if str(anchor.get("source", "")) == "ai":
            continue
        genre = str(anchor.get("genre", "") or "")
        if not kinds_for(genre, rules):
            continue
        usable.append(anchor)
    usable.sort(key=lambda a: -float(a.get("score", 0.0) or 0.0))
    limit = max(int(scan_cfg.get("max_anchors") or 0), 0)
    if limit:
        usable = usable[:limit]
    usable.sort(key=lambda a: float(a.get("at", 0.0) or 0.0))

    return usable


# アンカーの前後 anchor_span_sec を区間にする。重なる区間は 1 つへ繋ぐ
# (隣り合うアンカーで同じ絵を 2 回送らないため)。
def _ranges_for(anchors, scan_cfg, duration):
    span = max(float(scan_cfg.get("anchor_span_sec") or 0.0), 1.0)
    ranges = []
    for anchor in anchors:
        at = float(anchor.get("at", 0.0) or 0.0)
        start = max(at - span, 0.0)
        end = at + span
        if duration > 0:
            end = min(end, duration)
        if end <= start:
            continue
        genre = str(anchor.get("genre", "") or "")
        if ranges and start <= ranges[-1]["end"] and ranges[-1]["genre"] == genre:
            ranges[-1]["end"] = max(ranges[-1]["end"], end)
            continue
        ranges.append({"start": start, "end": end, "genre": genre})

    return ranges


# 区間 1 つを見る。戻り値: (出来事の一覧, 呼び出したか)
def _scan_range(provider, system, schema, cfg, scan_cfg, rules, span, shots,
                per_sec, position, report, wire_role, model_key, image_limit):
    where = "range[{0}]".format(position)
    images, shown = _images_for(shots, span["start"], span["end"], image_limit)
    if not images:
        _note(report, "E0", where, plan_schema.ACTION_DROP, "no frame")

        return [], False

    genre = span["genre"]
    kinds = kinds_for(genre, rules)
    guide = {kind: text for kind, text in
             ((rules.get(genre) or {}).get("guide") or {}).items() if kind in kinds}
    payload = {
        "genre": genre,
        "event_kinds": kinds,
        "event_guide": guide,
        "range": {"start": round(float(span["start"]), 1),
                  "end": round(float(span["end"]), 1)},
        "frames": [round(float(at), 1) for at in shown],
        "levels": _levels_for(per_sec, span["start"], span["end"]),
    }
    request = AiRequest(
        role=wire_role or ai_config.ROLE_EVENT_SCAN, system=system,
        payload=payload, schema=schema, images=images,
        cache_prefix_id=_CACHE_PREFIX,
        max_output_tokens=cfg["max_output_tokens"],
        model_key=model_key or ai_config.ROLE_EVENT_SCAN)
    try:
        completion = provider.complete_json(request)
        found, notes = plan_schema.normalize_events(
            completion.result, span["start"], span["end"],
            min_confidence=float(scan_cfg.get("min_confidence") or 0.0),
            kinds=kinds,
            max_reason_chars=int(scan_cfg.get("max_reason_chars") or 60))
    except AiError as e:
        _note(report, "E0", where, plan_schema.ACTION_DROP,
              getattr(e, "code", None) or type(e).__name__)
        _logger.warning("映像イベント検出の区間 %d を飛ばします: %s", position, e)

        return [], True
    for item in notes or []:
        _note(report, item.get("check"), item.get("where"),
              item.get("action"), item.get("detail"))
    if found:
        _logger.info("区間 %.0f-%.0fs (%s): 出来事 %d 件 (画像 %d 枚)",
                     span["start"], span["end"], genre, len(found), len(images))

    return found, True


# 区間に入るフレームを limit 枚まで選び、送信用へ読み込む。
# 戻り値: (AiImage の一覧, その秒の一覧)
def _images_for(shots, start, end, limit):
    inside = [shot for shot in shots if start <= shot.at_sec <= end]
    if limit > 0 and len(inside) > limit:
        # 端を残して均等に間引く (起こりと落ちが落ちないように)
        last = len(inside) - 1
        keep = sorted({int(round(i * last / float(limit - 1))) for i in range(limit)}) \
            if limit > 1 else [0]
        inside = [inside[i] for i in keep]

    images = []
    shown = []
    for shot in inside:
        try:
            with open(shot.path, "rb") as handle:
                data = handle.read()
        except OSError as e:
            _logger.warning("フレームを読めませんでした (%s): %s", shot.path, e)
            continue
        if not data:
            continue
        images.append(AiImage(media_type="image/jpeg",
                              data_base64=base64.b64encode(data).decode("ascii")))
        shown.append(shot.at_sec)

    return images, shown


# 区間の 1 秒値 (音量) を添える。無ければ空
def _levels_for(per_sec, start, end):
    if not per_sec:
        return []
    levels = []
    for index in range(int(start), min(int(end) + 1, len(per_sec))):
        value = per_sec[index] or {}
        rms = value.get("rms")
        if rms is None:
            continue
        levels.append({"at": index, "rms": round(float(rms), 1)})

    return levels


# 線の上で使う役と、モデル・effort を引く鍵を決める。
#
# サーバーは役を許可リストで絞っており、2026-12-03 時点の許可は
# sceneEval / plan / review / profile / classify である。**eventScan はまだ無い**ため、
# そのまま送ると validation_failed で全区間が落ちる。
# サーバーが役を足すまでは、意味の最も近い sceneEval で送る
# (scene_scanner._roles_for と同じ退避)。
def _roles_for(provider):
    want = ai_config.ROLE_EVENT_SCAN
    wire = remote.wire_role(want)
    allowed = _server_roles(provider)
    if allowed is None or (wire and wire in allowed):
        return want, want

    _logger.info("サーバーが %s をまだ受け付けないため %s として送ります",
                 wire, remote.wire_role(ai_config.ROLE_SCENE_EVAL))

    return ai_config.ROLE_SCENE_EVAL, want


# サーバーが許可している役 (引けなければ None = 判断しない)
def _server_roles(provider):
    getter = getattr(provider, "server_config", None)
    if getter is None:
        return None
    try:
        config = getter()
    except Exception as e:  # noqa: BLE001 (構成を引けなくても試す)
        _logger.debug("AI の構成を引けませんでした: %s", e)

        return None
    roles = getattr(config, "roles", None)

    return set(roles) if isinstance(roles, dict) else None


# 1 回の呼び出しで送る画像の上限。サーバーの上限を優先する (超えると 400)。
def _image_limit(provider, scan_cfg):
    limit = max(int(scan_cfg.get("images_per_request") or 16), 1)
    getter = getattr(provider, "server_config", None)
    if getter is None:
        return limit
    try:
        limits = getattr(getter(), "limits", None) or {}
        server = int(limits.get("maxImagesPerRequest") or 0)
    except Exception:  # noqa: BLE001
        return limit
    if 0 < server < limit:
        return server

    return limit


# 出力言語 (scene_scanner._language と同じ規約)
def _language(settings):
    value = str((settings or {}).get("subtitle", {}).get("language", "ja") or "ja")

    return "日本語" if value.startswith("ja") else value


# 送り終えたフレームは消す (作業フォルダへ溜めない)
def _cleanup(shots):
    for shot in shots or []:
        try:
            if os.path.isfile(shot.path):
                os.remove(shot.path)
        except OSError:
            continue


def _note(report, check, where, action, detail=""):
    if report is None or not check:
        return
    try:
        report.add(check, where, action, detail)
    except Exception:  # noqa: BLE001 (記録で本処理を壊さない)
        _logger.debug("記録を足せませんでした: %s/%s", check, where)
