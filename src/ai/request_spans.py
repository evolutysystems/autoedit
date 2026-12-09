# 利用者が名指しした区間を秒へ割り付ける (ver17 resolve1 §4)
#
# 「フリー走行、予選、スプリント決勝、フィーチャーレース決勝を残す」という指示を
# **必ず残す区間 (fixed)** へ変える工程である。ver16 までは指示が文 (形 A) か
# 保護の種類 (形 B) にしかならず、「予選」のような**場面の名指し**を秒へ結び付ける
# 道が無かった。2026-12-04 の実行ではそれが `keep=off` になり、4 セッションのうち
# 1 つしか残らなかった (docs/error/20261204/error.md)。
#
# 決まり:
#   ・ここは **Qt 非依存**。見せる・確認するのは画面側 (user_request.py と同じ作法)。
#   ・名前の突き合わせは**まず文字で行う** (AI を呼ばない)。
#     当たらなかった語だけを呼び出し側が AI へ 1 回まとめて聞く (§4.2 の 2 段目)。
#   ・時刻は**作らない**。地図 (segments) か指示そのものが持つ秒だけを使う。
#   ・割り付けられなかった語は捨てずに missing として返す (§4.6 の確認の材料)。
import unicodedata

from ..utils.logger import get_logger
from . import plan_schema

_logger = get_logger(__name__)


# 場面の状態を表す語 → 地図の kind (ver18 resolve1 §4.1)
#
# 「予選」のような**章の名前**は見出し (label) に当たるが、
# 「車を運転しているシーン」のような**状態**は当たらない。
# 地図の kind (match / talk / menu / replay) は状態そのものなので、
# 語をそこへ落とす。表は設定で足せる (ai.request.spans.state_words)。
#
# 2026-12-05 の「車が走っているシーン」と 12-07 の「運転シーン」は
# どちらも `見つからない語` で落ちた。
# **語は「章の名前の部分文字列になりにくい形」で持つ。** 「レース」「走行」
# 「試合」のような裸の語を入れると、「フィーチャーレース決勝」「フリー走行」
# のような**章の名前**が kind=match の全区間に当たってしまう (設計 §4.1 の表から
# 実装時に直した)。状態を表すなら「中」が付く形が自然である。
DEFAULT_STATE_WORDS = {
    "match": ["運転", "走行", "走って", "走ってる", "コクピット", "車載",
              "プレイ中", "試合中", "レース中", "操作して", "ゲーム中", "対戦中"],
    "talk": ["雑談", "トーク", "おしゃべり", "話して", "振り返り"],
    "menu": ["メニュー", "待機", "準備中", "設定画面", "セットアップ"],
    "replay": ["リプレイ", "見返し", "観戦"],
}


# 語が状態語の表に当たるなら、その kind を返す (当たらなければ "")。
#
# 突き合わせは normalize 済みの**部分一致**。表が空 (state_words={}) のときは
# 何も返さず、従来どおり missing になる。
def state_kind(value, state_words=None):
    table = state_words if isinstance(state_words, dict) else DEFAULT_STATE_WORDS
    folded = normalize(value)
    if not folded:
        return ""
    for kind, words in table.items():
        for word in (words or []):
            needle = normalize(word)
            if needle and needle in folded:
                return str(kind)

    return ""


# 突き合わせのために語を揃える。
#
# NFKC で全角・半角を揃え、小文字化し、空白と区切り (中黒・ハイフン・括弧) を外す。
# 「予選 (Q1)」と「予選Q1」と「ＱＵＡＬＩＦＹ」が同じ土俵に乗る。
def normalize(text):
    folded = unicodedata.normalize("NFKC", str(text or "")).lower()
    drop = " \t　-_・･、。,.()[]（）「」【】/:："

    return "".join(ch for ch in folded if ch not in drop)


# 別名表を引いて「この語を指す綴り」の集合を作る。
#
# 例: 「予選」→ {予選, qualifying, qualify, q1, q2, q3}
# 別名表は双方向に引く (「qualifying」と書かれても「予選」の段へ当たる)。
def _spellings(value, aliases):
    wanted = {normalize(value)}
    for key, names in (aliases or {}).items():
        keyed = {normalize(key)} | {normalize(name) for name in (names or [])}
        if wanted & keyed:
            wanted |= keyed

    return {word for word in wanted if word}


# 章の名前を指す語か (ver18 resolve1 §4.1 の歯止め)
#
# **状態語を引く前に止めるためにある。** 「フィーチャーレース決勝」は章の名前だが
# 「レース」を含むため、そのまま状態語の表へ落とすと `kind=match` の全区間
# (= 配信のプレイ中すべて) に当たってしまう。別名表に載っている語を含むなら
# **その配信の章を名指ししている**と見て、状態語は引かず missing にする
# (見つからないことは確認ダイアログで利用者へ出る)。
def _is_chapter_name(value, aliases):
    folded = normalize(value)
    if not folded:
        return False
    for key, names in (aliases or {}).items():
        for word in [key] + list(names or []):
            spelled = normalize(word)
            if spelled and spelled in folded:
                return True

    return False


# 語が地図の見出しに当たるか。部分一致 (「予選」⊂「予選 (Q1)」) を許す。
def _hits(label, spellings):
    folded = normalize(label)
    if not folded:
        return False

    return any(word in folded or folded in word for word in spellings)


# 指示の区間を秒へ割り付ける (§4.3)
#
# spans    : plan_schema.normalize_user_request の "spans" (形 D)
# segments : 素材の地図 [{"start","end","label","kind"}] (無ければ時刻の指示だけ効く)
# duration : 素材の全長 (秒)。地図と指示の秒をこの中へ収める
# aliases  : 別名表 {"予選": ["qualifying", ...]}
# resolved : AI へ聞いて分かった対応 {"スプリント決勝": [区間の index, ...]} (§4.2 の 2 段目)
# state_words: 状態語の表 {"match": ["運転", ...]} (ver18 §4.1 / None なら既定の表)
#
# 戻り値: {"fixed": [...], "banned": [...], "prefer": [...], "missing": [...]}
#   fixed   = [{"start","end","label","action","source":"request",
#               "by":"name|time|kind|state|ai"}]
#   banned  = action="drop" の区間 (③はここと重なる窓を選ばない)
#   prefer  = 尺で削ってよい要求 (文の指示へ落とす / 優先度は ① ではない)
#   missing = [{"value","action","why"}]  割り付けられなかった語
def resolve_spans(spans, segments=None, duration_sec=0.0, aliases=None,
                  resolved=None, state_words=None):
    duration = max(float(duration_sec or 0.0), 0.0)
    pieces = _usable_segments(segments, duration)
    fixed, banned, prefer, missing = [], [], [], []
    for span in spans or []:
        action = str(span.get("action", "") or "")
        match = span.get("match") if isinstance(span.get("match"), dict) else {}
        by = str(match.get("by", "") or "")
        value = str(match.get("value", "") or "")
        if action == plan_schema.SPAN_PREFER:
            # 尺で削ってよい = 枠は取らない (§4.3)
            prefer.append({"value": value or by, "why": span.get("why", "")})
            continue
        found = _ranges_for(match, by, value, pieces, duration, aliases, resolved,
                            state_words)
        if not found:
            missing.append({"value": value, "action": action,
                            "why": "no_match" if by != plan_schema.MATCH_TIME
                                   else "outside"})
            continue
        bucket = banned if action == plan_schema.SPAN_DROP else fixed
        for item in found:
            item["action"] = action
            bucket.append(item)

    return {"fixed": merge_ranges(fixed), "banned": merge_ranges(banned),
            "prefer": prefer, "missing": missing}


# 1 件の指示が指す区間を返す。
#
# 当てる順は **by="time" → resolved (AI の答え) → by="kind" → 見出し (name)
# → 状態語 → missing** (ver18 resolve1 §4.1)。状態語を最後に置くのは、
# 見出しに同じ語がある配信 (「雑談」という章がある等) を壊さないため。
def _ranges_for(match, by, value, pieces, duration, aliases, resolved,
                state_words=None):
    if by == plan_schema.MATCH_TIME:
        start = max(float(match.get("start", 0.0) or 0.0), 0.0)
        end = float(match.get("end", 0.0) or 0.0)
        end = min(end, duration) if duration > 0 else end
        if end - start <= 0:
            return []

        return [{"start": round(start, 3), "end": round(end, 3),
                 "label": value or "", "source": "request", "by": "time"}]

    # AI へ聞いて分かった対応があれば先に使う (§4.2 の 2 段目)。
    # 1 つの呼び名が**複数の区間**を指してよい (ver18 resolve1 §4.2)。
    picked = []
    for index in (resolved or {}).get(value, []):
        try:
            number = int(index)
        except (TypeError, ValueError):
            continue
        if 0 <= number < len(pieces):
            picked.append(_from_piece(pieces[number], "ai"))
    if picked:
        return picked

    if by == plan_schema.MATCH_KIND:
        wanted = normalize(value)

        return [_from_piece(piece, "kind") for piece in pieces
                if normalize(piece.get("kind", "")) == wanted]

    spellings = _spellings(value, aliases)
    hit = [_from_piece(piece, "name") for piece in pieces
           if _hits(piece.get("label", ""), spellings)]
    if hit:
        return hit

    # 見出しで当たらなかったら状態語の表を引く (ver18 resolve1 §4.1)。
    # 「運転シーン」→ kind=match の区間すべて。
    # ただし**章の名前は状態語へ落とさない** (「フィーチャーレース決勝」が
    # 「レース」で全プレイ区間に当たってしまう)。
    if _is_chapter_name(value, aliases):
        return []
    kind = state_kind(value, state_words)
    if not kind:
        return []
    wanted = normalize(kind)
    found = [_from_piece(piece, "state") for piece in pieces
             if normalize(piece.get("kind", "")) == wanted]
    if found:
        _logger.info("状態語で割り付けました: %s → kind=%s (%d 件)",
                     value, kind, len(found))

    return found


def _from_piece(piece, by):
    return {"start": round(float(piece["start"]), 3),
            "end": round(float(piece["end"]), 3),
            "label": str(piece.get("label", "") or ""),
            "source": "request", "by": by}


# 地図のうち使える区間だけを順に並べる (全長の外は落とし、はみ出しは丸める)。
def _usable_segments(segments, duration):
    out = []
    for piece in segments or []:
        try:
            start = max(float(piece.get("start", 0.0)), 0.0)
            end = float(piece.get("end", 0.0))
        except (TypeError, ValueError):
            continue
        if duration > 0:
            end = min(end, duration)
        if end - start <= 0:
            continue
        out.append({"start": start, "end": end,
                    "label": piece.get("label", ""), "kind": piece.get("kind", "")})
    out.sort(key=lambda piece: piece["start"])

    return out


# 重なる・接する区間を 1 本へ畳む (§4.3)。
#
# **隙間では繋がない** (`merge_gap_sec` は使わない)。指示の区間は利用者が
# 名指しした塊であり、離れている 2 つを勝手に繋ぐと間の素材まで残ってしまう。
def merge_ranges(ranges):
    ordered = sorted(ranges or [], key=lambda item: (item["start"], item["end"]))
    out = []
    for item in ordered:
        if out and item["start"] <= out[-1]["end"]:
            last = out[-1]
            last["end"] = max(last["end"], item["end"])
            labels = [part for part in (last.get("label", ""), item.get("label", ""))
                      if part]
            # 同じ名前は重ねない (「予選 / 予選」にしない)
            seen = []
            for part in labels:
                if part not in seen:
                    seen.append(part)
            last["label"] = " / ".join(seen)
            continue
        out.append(dict(item))

    return out


# 区間の合計秒
def total_sec(ranges):
    return round(sum(max(float(item["end"]) - float(item["start"]), 0.0)
                     for item in ranges or []), 3)


# 指示の実現度 (ver17 resolve1 §11 / ver18 resolve1 §3.3)。
#
# 要望の核は「指示がどれくらい実現できているか」である。**測れないものは
# 良くならない**ので、1 本ごとに 9 つの数を残す。
#
# spans   : 受け取った要求 (形 D)
# fixed   : 秒へ割り付いた区間
# scenes  : 構成が組んだシーン [{"source_start","source_end"}]
# output  : 出力に乗った区間 [(start, end)] (Timeline のクリップ / 省略時は scenes)
# restored: 差し戻し・レビューから守った回数
# rules   : 文の指示の件数 (形 A へ落ちた数 / ver18 §3.3)
# missing : 割り付けられなかった語の数 (同)
# no_cut_sec: no_cut で無音カットを掛けなかった秒 (A1 の効き / 同)
#
# 戻り値: {"wanted","matched","matched_sec","planned","planned_sec",
#          "output_sec","rate","restored","rules","missing","no_cut_sec"}
def achievement(spans=None, fixed=None, scenes=None, output=None, restored=0,
                rules=0, missing=0, no_cut_sec=0.0):
    wanted = len(spans or [])
    matched_sec = total_sec(fixed)
    planned, planned_sec = _covered(fixed, _ranges_of(scenes))
    _, output_sec = _covered(fixed, output if output is not None
                             else _ranges_of(scenes))
    rate = (output_sec / matched_sec) if matched_sec > 0 else 0.0

    return {"wanted": wanted,
            "matched": len(fixed or []), "matched_sec": round(matched_sec, 1),
            "planned": planned, "planned_sec": round(planned_sec, 1),
            "output_sec": round(output_sec, 1),
            "rate": round(min(rate, 1.0), 3),
            "restored": int(restored or 0),
            "rules": int(rules or 0), "missing": int(missing or 0),
            "no_cut_sec": round(float(no_cut_sec or 0.0), 1)}


# 実現度を 1 行の文へ (ログと読み物で同じ文を使う)
def achievement_line(stats):
    # 古い形 (ver17 の 8 鍵) で呼ばれても落ちないように既定で補う。
    filled = {"rules": 0, "missing": 0, "no_cut_sec": 0.0}
    filled.update(stats or {})

    return ("指示の実現: 要求 {wanted} 件 / 規則 {rules} 件"
            " / 見つからない {missing} 件 / 割付 {matched} 件 {matched_sec:.0f}s"
            " / 構成 {planned} 件 {planned_sec:.0f}s / 出力 {output_sec:.0f}s"
            " (実現率 {rate:.2f}) / 無音カットなし {no_cut_sec:.0f}s"
            " / 差し戻し {restored} 件").format(**filled)


# fixed のうち、与えられた区間に覆われている件数と秒
def _covered(fixed, ranges):
    count = 0
    seconds = 0.0
    for item in fixed or []:
        start = float(item.get("start", 0.0))
        end = float(item.get("end", 0.0))
        used = 0.0
        for low, high in ranges:
            used += max(min(end, high) - max(start, low), 0.0)
        if used > 0:
            count += 1
        seconds += min(used, max(end - start, 0.0))

    return count, seconds


def _ranges_of(scenes):
    out = []
    for scene in scenes or []:
        if isinstance(scene, dict):
            start = float(scene.get("source_start", scene.get("start", 0.0)) or 0.0)
            end = float(scene.get("source_end", scene.get("end", 0.0)) or 0.0)
        else:
            start, end = float(scene[0]), float(scene[1])
        if end > start:
            out.append((start, end))

    return out


# 地図の見出しのうち、どれにも当たらなかった語を返す (AI へ聞く相手 / §4.2)。
#
# 状態語で当たる語は**聞かない** (ver18 resolve1 §4.1 が先に当てるため)。
def unmatched_values(spans, segments=None, aliases=None, state_words=None):
    pieces = _usable_segments(segments, 0.0)
    kinds = {normalize(piece.get("kind", "")) for piece in pieces}
    out = []
    for span in spans or []:
        match = span.get("match") if isinstance(span.get("match"), dict) else {}
        if str(match.get("by", "")) != plan_schema.MATCH_NAME:
            continue
        value = str(match.get("value", "") or "")
        if not value or value in out:
            continue
        spellings = _spellings(value, aliases)
        if any(_hits(piece.get("label", ""), spellings) for piece in pieces):
            continue
        if not _is_chapter_name(value, aliases):
            kind = state_kind(value, state_words)
            if kind and normalize(kind) in kinds:
                continue
        out.append(value)

    return out


# ---- 2 段目: 当たらなかった語を AI へ 1 回聞く (ver18 resolve1 §4.2) --------
#
# ver17 で設定 (`ai.request.spans.ask_ai` / 既定 true) と
# `archive.pipeline.analyze(resolved_spans=…)` の引数だけが入り、
# **呼び出し側が無いまま配線されていなかった**。ここで中身を用意する。
#
# 送るのは **語の一覧と地図の見出し・種類・秒だけ**。利用者の原文も VOD も送らない
# (genre_classify と同じ方針 / ai/context_builder.py §5.5)。
#
# **1 本あたり 1 回まで / 画像 0 枚。** 失敗しても割り付けは止めない
# (missing のまま確認ダイアログへ出す)。

# 前置きを使い回す意思表示 (§6.4)
_RESOLVE_CACHE_PREFIX = "resolve_spans-v1"


# 当たらなかった語を AI へ聞く関数を返す (pipeline.analyze の resolve_missing へ渡す形)。
#
# 戻り値: resolve_missing(values, segments) -> {"語": [index, ...]}
#         プロバイダーが無い・設定で切ってあるときは None (= 聞かない)
#
# 呼び出し側 (gui/archive_tab) は archive へ**関数として**渡す。
# これで archive/ は ai/ を import しない (依存の向きを保つ / genre_classify と同じ)。
def resolver(settings, provider):
    if provider is None:
        return None
    # 通信と前置きはここでだけ要る。archive/ からの遅延 import を軽く保つため
    # モジュールの先頭では読み込まない。
    from . import config as ai_config

    cfg = ai_config.ai_config(settings)
    try:
        spans_cfg = cfg["request"]["spans"]
    except (KeyError, TypeError):
        spans_cfg = {}
    if not spans_cfg.get("enabled", True) or not spans_cfg.get("ask_ai", True):
        return None
    asked = {"count": 0}

    def resolve_missing(values, segments):
        wanted = [str(name) for name in (values or []) if str(name or "").strip()]
        if not wanted or not segments:
            return {}
        if asked["count"] >= 1:
            # 1 本あたり 1 回まで。同じ配信で何度も払わない
            return {}
        asked["count"] += 1

        return ask(wanted, segments, provider, cfg)

    return resolve_missing


# AI へ 1 回聞く。失敗しても {} を返すだけ (割り付けは止めない)。
def ask(values, segments, provider, cfg):
    from ..exceptions import AiError
    from . import config as ai_config
    from . import prompts, remote
    from .provider import AiRequest

    pieces = _usable_segments(segments, 0.0)
    if not pieces:
        return {}
    payload = {"values": list(values),
               "segments": [{"index": index,
                             "label": str(piece.get("label", "") or ""),
                             "kind": str(piece.get("kind", "") or ""),
                             "start": round(float(piece["start"]), 1),
                             "end": round(float(piece["end"]), 1)}
                            for index, piece in enumerate(pieces)]}
    wire_role, model_key = _resolve_roles(provider, ai_config, remote)
    request = AiRequest(
        role=wire_role, system=prompts.RESOLVE_SPANS, payload=payload,
        schema=plan_schema.resolve_spans_schema(),
        cache_prefix_id=_RESOLVE_CACHE_PREFIX,
        max_output_tokens=cfg["max_output_tokens"],
        model_key=model_key)
    try:
        completion = provider.complete_json(request)
        answer = plan_schema.normalize_resolved_spans(
            completion.result, values=values, count=len(pieces))
    except AiError as e:
        _logger.warning("見つからない語を AI へ聞けませんでした: %s", e)

        return {}
    if not answer:
        _logger.info("AI も語を区間へ当てられませんでした: %s", "・".join(values))

        return {}
    _logger.info("AI が語を区間へ当てました: %s",
                 " / ".join("{0}→{1} 件".format(key, len(items))
                            for key, items in answer.items()))

    return answer


# 線の上で使う役。サーバーの許可リストに classify が無ければ scene_eval で送る
# (genre_classify._roles_for と同じ作法 / 2026-12-05 のログに前例がある)。
def _resolve_roles(provider, ai_config, remote):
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
