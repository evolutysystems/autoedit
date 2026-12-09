# EditPlan の検証 (docs/AiEditor/resolve1.md §10 / R7)
#
# **AI の出力をそのまま実行しない。** 検証は 2 段で行う。
#   ・形の検証 (V1〜V5)   plan_schema.normalize が行う (読める形か)
#   ・中身の検証 (V6〜V14) ここが行う (素材と設定に対して実行できるか)
#   ・V15 (適用後の Timeline が project_io.validate を通るか) は plan_applier が行う。
#     CommandStack のスナップショットで巻き戻せる場所でしか判定できないため。
#
# 原則は「黙って崩さない」(§10 末尾 / design.md §5.4)。
#   落とす   = その要素を捨てる (理由を記録)
#   丸める   = 既定値へ寄せる
#   切る     = 範囲へ収める
# 落ちた件数は画面へ 1 行で出し、理由はログへ残す (§18.2)。
#
# ここも Qt 非依存であり、timeline / settings_window を import しない。
# 設定は渡された dict から読む (既存の archive/config.py と同じ作法)。
import os

from ..exceptions import AiPlanError
from ..i18n import tr
from ..utils.logger import get_logger
from . import config as ai_config
from . import plan_schema as schema

_logger = get_logger(__name__)

# 設定が渡されなかったときの既定 (出どころは settings_window.DEFAULT_SETTINGS)。
# ai/ は settings_window を import しないため写しを持つ。
_DEFAULT_MIN_CLIP_SEC = 0.05            # timeline.min_clip_sec
_DEFAULT_MAX_LINE_LENGTH = 20           # subtitle.max_line_length
_DEFAULT_MAX_LINES = 2                  # subtitle.subtitle_max_lines
_DEFAULT_MAX_MIX_INPUTS = 32            # timeline.sound_tracks.max_mix_inputs
# テロップの重なり判定の許容差 (project_io._OVERLAP_TOLERANCE_SEC と同じ)。
# ミリ秒精度の丸めで生じる 1ms 程度のずれを重なりとみなさない。
_OVERLAP_TOLERANCE_SEC = 0.0015
# 尺を削るときに残す役割 (§10.2 V10)。山と入りは落とさない。
_KEEP_ROLES = ("opening", "climax", "hook", "punchline")


# 検証の結果。落とした件数と理由を持つ。
class PlanReport:

    def __init__(self, notes=None):
        self.notes = list(notes or [])

    def add(self, check, where, action, detail=""):
        self.notes.append(schema.note(check, where, action, detail))

    def extend(self, notes):
        self.notes.extend(notes or [])

    # 落とした件数 (画面に出すのはこれだけ)。
    @property
    def dropped(self):
        return schema.dropped_count(self.notes)

    # 手を入れた件数 (落とした分を含む)。
    @property
    def changed(self):
        return len(self.notes)

    # 画面へ出す 1 行。手を入れていなければ空文字 (何も出さない)。
    def message(self):
        if not self.dropped:
            return ""

        return tr("AI の指示のうち {count} 件を適用できませんでした。").format(
            count=self.dropped)

    # ログへ 1 行。本文 (テロップの文言) は含まない (§17.2)。
    def log(self):
        if not self.notes:
            return
        _logger.info("EditPlan の検証: 変更 %d 件 (落とした %d 件) %s",
                     self.changed, self.dropped, schema.format_notes(self.notes))


# 手元にある素材の区間 (§10.2 V8)。
#
# ranges は候補として切り出した VOD 区間 [(start, end), ...]。
# ensure は無い区間を取り直す呼び出し (pipeline/ai_runner が vod_range.fetch_range を渡す)。
# どちらも渡さなければ「素材の有無は問わない」= 手書きの EditPlan をそのまま通す。
class Materials:

    def __init__(self, ranges=None, ensure=None):
        self.ranges = [(float(a), float(b)) for a, b in (ranges or [])]
        self._ensure = ensure
        # 取り直した区間 (呼び出し側が素材の対応を更新するために見る)
        self.fetched = []

    # 区間が手元の素材に収まっているか。
    def covers(self, start, end):
        if not self.ranges and self._ensure is None:
            return True

        return any(a - _OVERLAP_TOLERANCE_SEC <= start
                   and end <= b + _OVERLAP_TOLERANCE_SEC
                   for a, b in self.ranges)

    # 無ければ取り直す。取れたら True。
    def ensure(self, start, end):
        if self.covers(start, end):
            return True
        if self._ensure is None:
            return False
        try:
            if not self._ensure(start, end):
                return False
        except Exception as e:  # noqa: BLE001 (取り直しの失敗で経路を止めない)
            _logger.warning("区間 %.1f〜%.1f の取り直しに失敗しました: %s", start, end, e)

            return False
        self.ranges.append((float(start), float(end)))
        self.fetched.append((float(start), float(end)))

        return True


# EditPlan を検証して「実行できる形」へ直す。返り値は (plan, PlanReport).
#
# duration_sec は元 VOD の尺。0 のときは plan の値を使い、どちらも無ければ V7 を飛ばす。
# materials を渡すと素材の有無を見る (V8)。exists はファイルの実在確認 (テストで差し替える)。
# keeps: カテゴリー規則の保護区間 [{"start","end",…}] (ver15 resolve1 §7.4)。
#        シーンが保護区間を部分的に切っているときは覆う側へ広げる
#        (既定では広げない / docs/error/20261204/resolve.md R1)。
# fixed: 利用者が名指しした必ず残す区間 [{"start","end","label"}] (ver17 §7.3)。
#        **落ちていたら差し戻し、縮められていたら戻す。** 上限 (V10) でも削らない。
def validate(plan, duration_sec=0.0, settings=None, target=None, materials=None,
             exists=None, kept_ratio=1.0, keeps=None, fixed=None):
    cfg = ai_config.ai_config(settings)
    limits = _limits(settings, cfg, plan, target, kept_ratio=kept_ratio)
    normalized, notes = schema.normalize(plan, target=target,
                                         gain_limits=limits["gain"])
    report = PlanReport(notes)
    holder = materials if materials is not None else Materials()
    is_file = exists if exists is not None else os.path.isfile

    duration = float(duration_sec or 0.0)
    if duration <= 0:
        duration = float(normalized["project"]["duration_sec"] or 0.0)
    if duration > 0:
        normalized["project"]["duration_sec"] = round(duration, 3)

    scenes = _check_scenes(normalized["scenes"], duration, limits, holder, report,
                           keeps=keeps)
    if not scenes:
        raise AiPlanError(tr("EditPlan に使えるシーンがありません。"))
    # V17 同じ区間になったシーンを畳む (docs/error/20261204/resolve.md R2)。
    # **_fit_duration より前**に行う (畳んでから合計尺と本数を見る)。
    scenes, remap = _dedupe_scenes(scenes, limits, report)
    if remap:
        _remap_scene_ids(normalized["subtitles"], remap, report, "subtitles")
        _remap_scene_ids(normalized["sounds"], remap, report, "sounds")
        normalized["subtitles"] = _dedupe_subtitles(normalized["subtitles"], report)
    # 利用者が名指しした区間を差し戻す (ver17 resolve1 §7.2 / §7.3)。
    # **畳んだ後・尺を収める前**に行う (順番は error/20261204 §6.3 で固定)。
    # 先に差し戻すと、挿し直した区間が V17 で畳まれて消える順番が生まれる。
    scenes = _restore_fixed(scenes, fixed, duration, limits, report)
    # V20 「無音カットしない」の印を整える (ver18 resolve1 §2.3 / §2.4)。
    # **差し戻しの後**に行う (差し戻したシーンにも印を書き戻すため)。
    scenes = _fit_no_cut(scenes, fixed, limits, report)
    # V10 の尺は出力秒で測る (保護を渡す / C3-1 / ver18 resolve1 §7.1)
    scenes = _fit_duration(scenes, limits, report, keeps=keeps)
    for position, scene in enumerate(scenes):
        scene["order"] = position + 1
    normalized["scenes"] = scenes

    by_id = {scene["id"]: scene for scene in scenes}
    normalized["subtitles"] = _check_subtitles(
        normalized["subtitles"], by_id, limits, report)
    normalized["sounds"] = _check_sounds(
        normalized["sounds"], by_id, limits, report, is_file)

    report.log()

    return normalized, report


# ---- シーン (V6〜V10) ----------------------------------------------------

def _check_scenes(scenes, duration, limits, materials, report, keeps=None):
    protect = _protect_pairs(keeps)
    kept = []
    for index, scene in enumerate(scenes):
        where = "scenes[{0}]".format(index)
        start = scene["source_start"]
        end = scene["source_end"]

        # V16 保護区間を覆う側へ広げる (ver15 resolve1 §7.4)。
        #
        # **既定では行わない** (docs/error/20261204/resolve.md R1)。保護区間に掛かった
        # シーンを 1 件ずつ全体へ広げると、同じ保護区間に 2 シーンが掛かったときに
        # 「まったく同じ区間のシーン」が 2 本でき、同じ素材を 2 回切って同じ 12 分
        # クリップが 2 本並ぶ (2026-12-04 の VOD 2948678747)。
        # 保護は書き出し段 (clip_writer._protect_for_media → silence_cutter) が
        # 「シーンと重なっている部分だけ」効かせるため、ここで広げる必要は無い。
        # ai.plan.cover_protect = true で従来の挙動へ戻せる。
        if protect and limits["cover_protect"]:
            start, end, widened = _cover_protect(start, end, protect, duration)
            if widened:
                report.add("V16", where, schema.ACTION_WRAP,
                           "{0:.1f}-{1:.1f}".format(start, end))
        elif protect:
            # 広げないが「保護区間を跨いだ」ことは残す (V16' / どれだけ使われたか)。
            kept_sec, total_sec = _protect_overlap(start, end, protect)
            if kept_sec > 0.0 and total_sec - kept_sec > _OVERLAP_TOLERANCE_SEC:
                report.add("V16", where, schema.ACTION_DEFAULT,
                           "partial-keep {0:.1f}/{1:.1f}s".format(kept_sec, total_sec))

        # V6 start < end
        if end <= start:
            report.add("V6", where, schema.ACTION_DROP, "start>=end")
            continue

        # V7 VOD の尺に収める
        if duration > 0:
            start, end, cut = _clip_range(start, end, duration)
            if cut:
                report.add("V7", where, schema.ACTION_CUT,
                           "{0:.1f}-{1:.1f}".format(start, end))
            if end <= start:
                report.add("V7", where, schema.ACTION_DROP, "outside")
                continue

        # V9 最短尺
        if end - start < limits["min_clip_sec"]:
            report.add("V9", where, schema.ACTION_DROP,
                       "{0:.3f}".format(end - start))
            continue

        # V8 素材が手元にあるか (無ければ取り直す)
        if not materials.ensure(start, end):
            report.add("V8", where, schema.ACTION_DROP, "no media")
            continue
        if (start, end) in materials.fetched:
            report.add("V8", where, schema.ACTION_REFETCH,
                       "{0:.1f}-{1:.1f}".format(start, end))

        scene["source_start"] = round(start, 3)
        scene["source_end"] = round(end, 3)
        kept.append(scene)

    return kept


# 保護区間を (start, end) の対へ直す (辞書でも対でも受ける)
def _protect_pairs(keeps):
    pairs = []
    for item in keeps or []:
        try:
            if isinstance(item, dict):
                start, end = float(item.get("start", 0.0)), float(item.get("end", 0.0))
            else:
                start, end = float(item[0]), float(item[1])
        except (TypeError, ValueError, IndexError):
            continue
        if end > start:
            pairs.append((start, end))

    return pairs


# シーンが保護区間へ少しでも掛かっているなら、その保護区間を覆うまで広げる。
# 掛かっていない保護区間は無視する (シーンを勝手に増やさない)。
# 戻り値: (start, end, 広げたか)
def _cover_protect(start, end, protect, duration):
    new_start, new_end = float(start), float(end)
    for p_start, p_end in protect:
        if p_end <= new_start or p_start >= new_end:
            continue            # 掛かっていない
        new_start = min(new_start, p_start)
        new_end = max(new_end, p_end)
    if duration > 0:
        new_start = max(new_start, 0.0)
        new_end = min(new_end, duration)
    widened = (new_start < float(start) - 1e-6) or (new_end > float(end) + 1e-6)

    return new_start, new_end, widened


# シーンと保護区間の重なり (使う秒数, 掛かった保護区間の合計秒) を返す。
# V16 を行わないときの記録用 (docs/error/20261204/resolve.md R1 / V16')。
def _protect_overlap(start, end, protect):
    used = 0.0
    total = 0.0
    for p_start, p_end in protect:
        if p_end <= start or p_start >= end:
            continue
        used += max(min(end, p_end) - max(start, p_start), 0.0)
        total += max(p_end - p_start, 0.0)

    return used, total


# V17 同じ区間になったシーンを畳む (docs/error/20261204/resolve.md R2)。
#
# **意図的な使い回しは壊さない。** prompts.PLAN は「同じシーンを 2 回使ってよい
# (冒頭で山を見せ、後で全部見せる)」と認めているため、畳むのは次の 2 つだけ。
#   A  並びが隣どうしで、区間が同一 (±eps) または包含   → 広い方を残す
#   B  離れていて、区間が同一かつ尺が min_sec 以上      → 先に出る方を残す
# 隣どうしで overlap_ratio 以上重なるときは、後ろの start を前の end へ寄せる。
#
# 戻り値: (残したシーン, {落とした id: 残した id})
def _dedupe_scenes(scenes, limits, report):
    if not limits["dedupe"]:
        return list(scenes), {}
    eps = limits["dedupe_eps_sec"]
    min_sec = limits["dedupe_min_sec"]
    ratio = limits["dedupe_overlap_ratio"]
    kept = []
    remap = {}
    for scene in scenes:
        target = _dedupe_target(kept, scene, eps, min_sec)
        if target is not None:
            keep, drop = _wider(target, scene)
            if keep is scene:
                # 後から来た方が広い: 入れ替えて前のものを落とす
                kept[kept.index(target)] = scene
            remap[drop["id"]] = keep["id"]
            report.add("V17", "scenes[{0}]".format(scene.get("order", len(kept))),
                       schema.ACTION_DROP,
                       "same-range {0:.1f}-{1:.1f} -> {2}".format(
                           drop["source_start"], drop["source_end"], keep["id"]))
            continue
        # 隣どうしの部分的な重なりは、後ろの頭を前の終わりへ寄せる
        if kept and ratio > 0:
            previous = kept[-1]
            over = (min(previous["source_end"], scene["source_end"])
                    - max(previous["source_start"], scene["source_start"]))
            length = scene["source_end"] - scene["source_start"]
            if over > 0 and length > 0 and over / length >= ratio:
                moved = previous["source_end"]
                if scene["source_end"] - moved < limits["min_clip_sec"]:
                    remap[scene["id"]] = previous["id"]
                    report.add("V17", "scenes[{0}]".format(scene.get("order", 0)),
                               schema.ACTION_DROP,
                               "overlap {0:.0f}% -> {1}".format(
                                   over / length * 100.0, previous["id"]))
                    continue
                report.add("V17", "scenes[{0}]".format(scene.get("order", 0)),
                           schema.ACTION_SHIFT,
                           "overlap {0:.1f} -> {1:.1f}".format(
                               scene["source_start"], moved))
                scene["source_start"] = round(moved, 3)
        kept.append(scene)

    return kept, remap


# 畳む相手を探す。無ければ None。
def _dedupe_target(kept, scene, eps, min_sec):
    if not kept:
        return None
    start, end = scene["source_start"], scene["source_end"]
    for position, other in enumerate(kept):
        same = (abs(other["source_start"] - start) <= eps
                and abs(other["source_end"] - end) <= eps)
        inside = (other["source_start"] - eps <= start
                  and end <= other["source_end"] + eps)
        covers = (start - eps <= other["source_start"]
                  and other["source_end"] <= end + eps)
        neighbour = position == len(kept) - 1
        if neighbour and (same or inside or covers):
            return other
        if same and min(end - start,
                        other["source_end"] - other["source_start"]) >= min_sec:
            return other

    return None


# 2 つのうち広い方 (同じなら先に来た方) を残す
def _wider(first, second):
    if (second["source_end"] - second["source_start"]
            > first["source_end"] - first["source_start"]):
        return second, first

    return first, second


# 落としたシーンへ向いていたテロップ・効果音を、残したシーンへ付け替える。
# 付け替えないと _check_subtitles / _check_sounds が「属するシーンが落ちた」として
# 捨ててしまう (docs/error/20261204/resolve.md R2 §3.3)。
#
# 記録は**まとめて 1 行**にする。テロップは 1 本のシーンに 100 件以上付くため、
# 1 件ずつ残すとログとレビューの読み物が埋まる。
def _remap_scene_ids(items, remap, report, label):
    moved = 0
    for item in items or []:
        current = item.get("scene_id")
        seen = set()
        while current in remap and current not in seen:
            seen.add(current)
            current = remap[current]
        if current != item.get("scene_id"):
            item["scene_id"] = current
            moved += 1
    if moved:
        report.add("V17", label, schema.ACTION_SHIFT,
                   "re-point {0} 件".format(moved))

    return moved


# 付け替えで重なった「同じシーン・同じ時刻・同じ本文」のテロップを 1 本へ畳む。
# 記録はまとめて 1 行 (件数が多くなるため / _remap_scene_ids と同じ理由)。
def _dedupe_subtitles(subtitles, report):
    kept = []
    seen = set()
    dropped = 0
    for item in subtitles or []:
        key = (item.get("scene_id"), round(float(item.get("source_start", 0.0)), 2),
               round(float(item.get("source_end", 0.0)), 2),
               str(item.get("text", "")), str(item.get("track_role", "")))
        if key in seen:
            dropped += 1
            continue
        seen.add(key)
        kept.append(item)
    if dropped:
        report.add("V17", "subtitles", schema.ACTION_DROP,
                   "duplicate text {0} 件".format(dropped))

    return kept


# ver17 落ちた / 縮められた「必ず残す区間」を差し戻す (resolve1 §7.2 / §7.3)。
#
# 構成 (AI) が守らなかったときの最後の歯止めである。**優先①は守られたかを
# 確かめられなければ意味が無い**ため、ここで直して PlanReport へ残す。
# 差し戻したシーンには fixed の印を付け、V10 (尺と本数の上限) で削らせない。
def _restore_fixed(scenes, fixed, duration, limits, report):
    ranges = _fixed_pairs(fixed)
    if not ranges:
        return scenes
    out = list(scenes)
    for start, end in ranges:
        if duration > 0:
            start, end = max(start, 0.0), min(end, duration)
        if end - start <= limits["min_clip_sec"]:
            continue
        covering = [scene for scene in out
                    if scene["source_end"] > start and scene["source_start"] < end]
        exact = [scene for scene in covering
                 if scene["source_start"] <= start + 0.05
                 and scene["source_end"] >= end - 0.05]
        if exact:
            for scene in exact:
                scene["fixed"] = True
            continue
        if covering:
            # 一部だけ使われている: 覆う側へ広げる (「フルで残す」が指示である)
            scene = max(covering, key=lambda item: (item["source_end"]
                                                    - item["source_start"]))
            scene["source_start"] = round(min(scene["source_start"], start), 3)
            scene["source_end"] = round(max(scene["source_end"], end), 3)
            scene["fixed"] = True
            report.add("V18", "scenes[{0}]".format(out.index(scene)),
                       schema.ACTION_WRAP,
                       "fixed {0:.1f}-{1:.1f}".format(start, end))
            continue
        # まるごと落ちている: 挿し直す (**critical** / §7.3)
        out.append({"id": _fixed_id(out), "role": schema.DEFAULT_SCENE_ROLE,
                    "source_start": round(start, 3), "source_end": round(end, 3),
                    "order": len(out) + 1, "fixed": True})
        report.add("V18", "scenes", schema.ACTION_DEFAULT,
                   "fixed restored {0:.1f}-{1:.1f}".format(start, end))
    out.sort(key=lambda scene: scene["source_start"])

    return out


# 必ず残す区間を (start, end) の対へ直す。重なりは畳む。
def _fixed_pairs(fixed):
    pairs = []
    for item in fixed or []:
        if isinstance(item, dict):
            start = float(item.get("start", 0.0) or 0.0)
            end = float(item.get("end", 0.0) or 0.0)
        else:
            start, end = float(item[0]), float(item[1])
        if end > start:
            pairs.append((start, end))
    pairs.sort()
    merged = []
    for start, end in pairs:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            continue
        merged.append((start, end))

    return merged


# V20 「無音カットしない」の印を整える (ver18 resolve1 §2.3 / §2.4)
#
# **検査の番号は設計書の V18 から V20 へ変えた。** V18 は ver17 の
# `_restore_fixed` (指示の区間の差し戻し) がすでに使っている。
#
# 3 つを行う。**シーンは落とさない** (落とすのは印だけ = 尺が縮むだけ)。
#   ① 指示 (fixed) に覆われたシーンへ印を**書き戻す**。ver17 の決定で fixed には
#      もともと無音カットが掛からないので、画面と記録のために印を揃えるだけである。
#   ② `by_plan=false` なら構成が立てた印を外す (A1 の効果を ① に限定する)。
#   ③ 合計が上限を超えたら、**長いシーンから**印を外す。
#      fixed 由来は対象外 (ver17 の決定 = fixed に上限を掛けない)。
def _fit_no_cut(scenes, fixed, limits, report):
    if not limits.get("no_cut_enabled", True):
        # 印を丸ごと無視する (切り戻し / ai.plan.no_cut.enabled=false)
        for scene in scenes:
            scene["no_cut"] = False

        return scenes
    ranges = _fixed_pairs(fixed)
    by_plan = bool(limits.get("no_cut_by_plan", True))
    for index, scene in enumerate(scenes):
        where = "scenes[{0}].no_cut".format(index)
        start = float(scene.get("source_start", 0.0) or 0.0)
        end = float(scene.get("source_end", 0.0) or 0.0)
        # ① 指示に覆われているか (端まで入っているものだけを「覆われた」とする)
        inside = any(low <= start and end <= high for low, high in ranges)
        scene["no_cut_fixed"] = bool(inside)
        if inside:
            if not scene.get("no_cut"):
                report.add("V20", where, schema.ACTION_DEFAULT, "fixed")
            scene["no_cut"] = True
            continue
        # ② 構成の判断を許さない設定なら外す
        if scene.get("no_cut") and not by_plan:
            scene["no_cut"] = False
            report.add("V20", where, schema.ACTION_DEFAULT, "by_plan")

    # ③ 総量の上限。長いシーンから外す (印の無い分は機械の残存率で縮む)
    cap = float(limits.get("no_cut_max_sec", 0.0) or 0.0)
    if cap <= 0:
        return scenes
    order = sorted(
        (index for index, scene in enumerate(scenes)
         if scene.get("no_cut") and not scene.get("no_cut_fixed")),
        key=lambda index: -_scene_sec(scenes[index]))
    total = sum(_scene_sec(scene) for scene in scenes if scene.get("no_cut"))
    for index in order:
        if total <= cap:
            break
        scenes[index]["no_cut"] = False
        total -= _scene_sec(scenes[index])
        report.add("V20", "scenes[{0}].no_cut".format(index),
                   schema.ACTION_DEFAULT, "max_total_sec")

    return scenes


def _scene_sec(scene):
    return max(float(scene.get("source_end", 0.0) or 0.0)
               - float(scene.get("source_start", 0.0) or 0.0), 0.0)


# 挿し直すシーンの id (既存とぶつからない名前にする)
def _fixed_id(scenes):
    used = {str(scene.get("id", "")) for scene in scenes}
    for number in range(1, len(scenes) + 2):
        name = "fixed{0}".format(number)
        if name not in used:
            return name

    return "fixed"


# V10 合計尺と本数を上限へ収める。後ろの body から削り、山と入りは残す。
def _fit_duration(scenes, limits, report, keeps=None):
    kept = list(scenes)
    max_scenes = limits["max_scenes"]
    while max_scenes > 0 and len(kept) > max_scenes:
        index = _droppable_index(kept)
        if index is None:
            break
        report.add("V10", "scenes[{0}]".format(index), schema.ACTION_DROP, "max_scenes")
        kept.pop(index)

    # 尺は**出力秒どうしで**測る (C3-1 / ver18 resolve1 §7.1)。
    # no_cut のシーンと保護に覆われた部分は縮まないため、素材秒へ割り戻す
    # 従来の見方では収まっているように見えてしまう。
    max_sec = float(limits.get("out_max_sec", 0.0) or 0.0)
    ratio = float(limits.get("kept_ratio", 1.0) or 1.0)
    if max_sec <= 0:
        return kept

    def output_of(items):
        return ai_config.plan_output_sec(items, keeps=keeps, kept_ratio=ratio)

    while output_of(kept) > max_sec and len(kept) > 1:
        index = _droppable_index(kept)
        if index is None:
            break
        report.add("V10", "scenes[{0}]".format(index), schema.ACTION_DROP, "max_sec")
        kept.pop(index)

    over = output_of(kept) - max_sec
    if over > 0 and kept and not kept[-1].get("fixed"):
        # 落とせる役割が無くなっても超えるときは最後のシーンの終わりを詰める。
        # **利用者が名指しした区間は詰めない** (ver17 resolve1 §7.3)。
        # 収まらないときは尺を超えたまま進み、§8 の確認で利用者が決める。
        last = kept[-1]
        # 詰める量は**素材秒**で要る。そのシーンが縮む比率で割り戻す
        # (no_cut のシーンは 1:1、それ以外は残存率ぶんだけ出力へ効く)。
        shrink = 1.0 if last.get("no_cut") else max(min(ratio, 1.0), 0.01)
        allowed = max(last["source_end"] - over / shrink,
                      last["source_start"] + limits["min_clip_sec"])
        if allowed < last["source_end"]:
            report.add("V10", "scenes[{0}]".format(len(kept) - 1),
                       schema.ACTION_CUT, "{0:.1f}".format(allowed))
            last["source_end"] = round(allowed, 3)

    return kept


# 後ろから探して、落としてよい役割のシーンの位置を返す。
def _droppable_index(scenes):
    for index in range(len(scenes) - 1, -1, -1):
        # 利用者が名指しした区間は落とさない (優先① / ver17 resolve1 §7.3)
        if scenes[index].get("fixed"):
            continue
        if scenes[index]["role"] not in _KEEP_ROLES:
            return index

    return None


def _total_sec(scenes):
    return sum(scene["source_end"] - scene["source_start"] for scene in scenes)


# ---- テロップ (V4 / V11 / V12) -------------------------------------------

def _check_subtitles(subtitles, by_id, limits, report):
    kept = []
    for index, item in enumerate(subtitles):
        where = "subtitles[{0}]".format(index)
        scene = by_id.get(item["scene_id"])
        if scene is None:
            # 属するシーンが落ちた (V10 など)。テロップも一緒に落ちる。
            report.add("V11", where, schema.ACTION_DROP, "scene dropped")
            continue

        start = item["source_start"]
        end = item["source_end"]
        if end <= start:
            report.add("V6", where, schema.ACTION_DROP, "start>=end")
            continue

        # V11 シーンの区間内へ収める
        if end <= scene["source_start"] or start >= scene["source_end"]:
            report.add("V11", where, schema.ACTION_DROP, "outside scene")
            continue
        start, end, cut = _clip_range(start, end, scene["source_end"],
                                      low=scene["source_start"])
        if cut:
            report.add("V11", where, schema.ACTION_CUT,
                       "{0:.1f}-{1:.1f}".format(start, end))
        if end - start < limits["min_clip_sec"]:
            report.add("V11", where, schema.ACTION_DROP, "too short")
            continue

        # V4 文字数の上限 (上限 = max_line_length × subtitle_max_lines)
        item["text"] = _shorten_text(item["text"], limits["max_text_chars"],
                                     report, where)
        item["source_start"] = round(start, 3)
        item["source_end"] = round(end, 3)
        kept.append(item)

    return _resolve_overlaps(kept, by_id, limits, report)


# V12 同じシーン・同じトラックのテロップが重ならないようにする。
#
# コメント役割は専用トラック (S2) へ置き分かれるため、本人・サブとは重なっても構わない
# (timeline.model.subtitle_track_for_role)。
def _resolve_overlaps(subtitles, by_id, limits, report):
    groups = {}
    for position, item in enumerate(subtitles):
        key = (item["scene_id"], schema.is_comment_role(item["track_role"]))
        groups.setdefault(key, []).append(position)

    dropped = set()
    for key, positions in groups.items():
        scene = by_id.get(key[0])
        order = sorted(positions, key=lambda p: subtitles[p]["source_start"])
        cursor = None
        for position in order:
            item = subtitles[position]
            start = item["source_start"]
            end = item["source_end"]
            if cursor is not None and start < cursor - _OVERLAP_TOLERANCE_SEC:
                start = cursor
                if end - start < limits["min_clip_sec"]:
                    end = start + limits["min_clip_sec"]
                if scene is not None and end > scene["source_end"]:
                    report.add("V12", "subtitles[{0}]".format(position),
                               schema.ACTION_DROP, "no room")
                    dropped.add(position)
                    continue
                report.add("V12", "subtitles[{0}]".format(position),
                           schema.ACTION_SHIFT, "{0:.3f}".format(start))
                item["source_start"] = round(start, 3)
                item["source_end"] = round(end, 3)
            cursor = item["source_end"]

    return [item for position, item in enumerate(subtitles) if position not in dropped]


# 上限を超えた本文を詰める。手動改行 (\N) は文字数に数えない。
def _shorten_text(text, max_chars, report, where):
    if max_chars <= 0:
        return text
    plain = text.replace("\\N", "")
    if len(plain) <= max_chars:
        return text
    report.add("V4", where, schema.ACTION_WRAP, str(max_chars))

    return plain[:max_chars]


# ---- SE (V13 / V14) ------------------------------------------------------

def _check_sounds(sounds, by_id, limits, report, is_file):
    presets = limits["presets"]
    kept = []
    for index, item in enumerate(sounds):
        where = "sounds[{0}]".format(index)
        scene = by_id.get(item["scene_id"])
        if scene is None:
            report.add("V14", where, schema.ACTION_DROP, "scene dropped")
            continue

        # SE はシーン先頭からの相対秒 (§9.2)。シーンの外に鳴らす指示は落とす。
        length = scene["source_end"] - scene["source_start"]
        if item["offset_sec"] >= length:
            report.add("V6", where + ".offset_sec", schema.ACTION_DROP,
                       "{0:.1f}".format(item["offset_sec"]))
            continue

        # V14 プリセットが登録されていて、ファイルが実在するか
        path = presets.get(item["preset"]) if isinstance(presets, dict) else None
        if not isinstance(path, str) or not path.strip():
            report.add("V14", where + ".preset", schema.ACTION_DROP, "unknown")
            continue
        if not is_file(path):
            report.add("V14", where + ".preset", schema.ACTION_DROP, "missing file")
            continue
        item["path"] = path

        # V13 1 回の ffmpeg へ渡せる本数の上限
        if limits["max_mix_inputs"] > 0 and len(kept) >= limits["max_mix_inputs"]:
            report.add("V13", where, schema.ACTION_DROP,
                       str(limits["max_mix_inputs"]))
            continue
        kept.append(item)

    return kept


# ---- 設定の読み出し ------------------------------------------------------

# kept_ratio: 無音を除いて残る割合 (resolve3.md §9)。
# plan の max_sec は**出力尺**なので、素材尺で測る V10 のために割り戻す。
def _limits(settings, cfg, plan, target, kept_ratio=1.0):
    values = settings if isinstance(settings, dict) else {}
    timeline = values.get("timeline", {}) if isinstance(values.get("timeline"), dict) else {}
    sound = timeline.get("sound_tracks", {}) if isinstance(timeline.get("sound_tracks"), dict) else {}
    subtitle = values.get("subtitle", {}) if isinstance(values.get("subtitle"), dict) else {}

    chosen = target if target in schema.TARGETS else _plan_target(plan)
    plan_all = cfg.get("plan", {}) if isinstance(cfg.get("plan"), dict) else {}
    plan_cfg = plan_all.get(chosen, {})
    sounds_cfg = cfg.get("sounds", {})
    # シーンの畳み込みと V16 の切り替え (docs/error/20261204/resolve.md R1 / R2)
    dedupe_cfg = plan_all.get("dedupe", {})
    dedupe_cfg = dedupe_cfg if isinstance(dedupe_cfg, dict) else {}

    return {
        "min_clip_sec": _positive(timeline.get("min_clip_sec"), _DEFAULT_MIN_CLIP_SEC),
        "max_text_chars": int(_positive(subtitle.get("max_line_length"),
                                        _DEFAULT_MAX_LINE_LENGTH)
                              * _positive(subtitle.get("subtitle_max_lines"),
                                          _DEFAULT_MAX_LINES)),
        "max_mix_inputs": int(_positive(sound.get("max_mix_inputs"),
                                        _DEFAULT_MAX_MIX_INPUTS)),
        "gain": (_number(sound.get("gain_min_db"), schema.GAIN_MIN_DB),
                 _number(sound.get("gain_max_db"), schema.GAIN_MAX_DB)),
        # 出力尺 → 素材尺へ換算 (resolve3.md §9)
        "max_sec": ai_config.source_sec(_number(plan_cfg.get("max_sec"), 0.0),
                                        kept_ratio),
        "max_scenes": int(_number(plan_cfg.get("max_scenes"), 0.0)),
        # 出力尺のままの上限と残存率 (C3-1 / ver18 resolve1 §7.1)。
        # V10 を `plan_output_sec` で測るために持つ (no_cut と保護を 1.0 で数える)
        "out_max_sec": _number(plan_cfg.get("max_sec"), 0.0),
        "kept_ratio": float(kept_ratio or 1.0),
        # SE が無効なら登録済みでも適用しない (§16)。
        "presets": sounds_cfg.get("presets", {}) if sounds_cfg.get("enabled") else {},
        # V16 (保護区間を覆う) を行うか。既定 false = 行わない
        "cover_protect": bool(plan_all.get("cover_protect", False)),
        # A1 シーン単位の「無音カットしない」(V20 / ver18 resolve1 §2.4)。
        # 上限は**出力尺のまま**使う (no_cut の場面は素材の秒がそのまま出力になる)。
        "no_cut_enabled": ai_config.no_cut_enabled(values),
        "no_cut_by_plan": ai_config.no_cut_by_plan(values),
        "no_cut_max_sec": ai_config.no_cut_max_total_sec(values, chosen),
        # V17 シーンの畳み込み
        "dedupe": bool(dedupe_cfg.get("enabled", True)),
        "dedupe_min_sec": _number(dedupe_cfg.get("min_sec"), 120.0),
        "dedupe_eps_sec": _number(dedupe_cfg.get("eps_sec"), 0.05),
        "dedupe_overlap_ratio": _number(dedupe_cfg.get("overlap_ratio"), 0.5),
    }


def _plan_target(plan):
    project = plan.get("project") if isinstance(plan, dict) else None
    value = project.get("target") if isinstance(project, dict) else None

    return value if value in schema.TARGETS else schema.TARGET_YOUTUBE_LONG


# 区間を [low, high] へ収める。返り値は (start, end, 切ったか).
def _clip_range(start, end, high, low=0.0):
    new_start = max(start, low)
    new_end = min(end, high)

    return new_start, new_end, (new_start != start or new_end != end)


def _number(value, default):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return float(default)

    return float(value)


def _positive(value, default):
    number = _number(value, default)

    return number if number > 0 else float(default)
