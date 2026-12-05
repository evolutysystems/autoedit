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
#
# 戻り値: {"fixed": [...], "banned": [...], "prefer": [...], "missing": [...]}
#   fixed   = [{"start","end","label","action","source":"request","by":"name|time|kind"}]
#   banned  = action="drop" の区間 (③はここと重なる窓を選ばない)
#   prefer  = 尺で削ってよい要求 (文の指示へ落とす / 優先度は ① ではない)
#   missing = [{"value","action","why"}]  割り付けられなかった語
def resolve_spans(spans, segments=None, duration_sec=0.0, aliases=None,
                  resolved=None):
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
        found = _ranges_for(match, by, value, pieces, duration, aliases, resolved)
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
def _ranges_for(match, by, value, pieces, duration, aliases, resolved):
    if by == plan_schema.MATCH_TIME:
        start = max(float(match.get("start", 0.0) or 0.0), 0.0)
        end = float(match.get("end", 0.0) or 0.0)
        end = min(end, duration) if duration > 0 else end
        if end - start <= 0:
            return []

        return [{"start": round(start, 3), "end": round(end, 3),
                 "label": value or "", "source": "request", "by": "time"}]

    # AI へ聞いて分かった対応があれば先に使う (§4.2 の 2 段目)
    for index in (resolved or {}).get(value, []):
        if 0 <= int(index) < len(pieces):
            piece = pieces[int(index)]
            return [_from_piece(piece, "ai")]

    if by == plan_schema.MATCH_KIND:
        wanted = normalize(value)

        return [_from_piece(piece, "kind") for piece in pieces
                if normalize(piece.get("kind", "")) == wanted]

    spellings = _spellings(value, aliases)

    return [_from_piece(piece, "name") for piece in pieces
            if _hits(piece.get("label", ""), spellings)]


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


# 指示の実現度 (ver17 resolve1 §11)。
#
# 要望の核は「指示がどれくらい実現できているか」である。**測れないものは
# 良くならない**ので、1 本ごとに 6 つの数を残す。
#
# spans   : 受け取った要求 (形 D)
# fixed   : 秒へ割り付いた区間
# scenes  : 構成が組んだシーン [{"source_start","source_end"}]
# output  : 出力に乗った区間 [(start, end)] (Timeline のクリップ / 省略時は scenes)
# restored: 差し戻し・レビューから守った回数
#
# 戻り値: {"wanted","matched","matched_sec","planned","planned_sec",
#          "output_sec","rate","restored"}
def achievement(spans=None, fixed=None, scenes=None, output=None, restored=0):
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
            "restored": int(restored or 0)}


# 実現度を 1 行の文へ (ログと読み物で同じ文を使う)
def achievement_line(stats):
    return ("指示の実現: 要求 {wanted} 件 / 割付 {matched} 件 {matched_sec:.0f}s"
            " / 構成 {planned} 件 {planned_sec:.0f}s / 出力 {output_sec:.0f}s"
            " (実現率 {rate:.2f}) / 差し戻し {restored} 件").format(**stats)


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
def unmatched_values(spans, segments=None, aliases=None):
    pieces = _usable_segments(segments, 0.0)
    out = []
    for span in spans or []:
        match = span.get("match") if isinstance(span.get("match"), dict) else {}
        if str(match.get("by", "")) != plan_schema.MATCH_NAME:
            continue
        value = str(match.get("value", "") or "")
        if not value or value in out:
            continue
        spellings = _spellings(value, aliases)
        if not any(_hits(piece.get("label", ""), spellings) for piece in pieces):
            out.append(value)

    return out
