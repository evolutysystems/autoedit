# 動画の企画・構成と編集指示 (docs/AiEditor/resolve1.md §8 / §9 / R5)
#
# 2 段に分ける。
#   ① VideoPlan  どのシーンをどの順で、どんな狙いで見せるか (§8.1)
#   ② EditPlan   それを既存の編集エンジンへの指示へ落とす (§9)
#
# 長尺と短尺は**別々に呼ぶ** (§8.1)。同じ VideoPlan を使い回さない。
# どちらの呼び出しも失敗したら**AI 無しで組んだ案へ落として完走する** (§11.2 の縮退)。
# 落ちた段は PlanReport に残り、画面には件数だけが出る。
#
# 時刻は元 VOD の秒。EditPlan の project はこちらで埋める (モデルに素材の情報を
# 作らせない)。形の検証と素材との整合は plan_validator が見る。
from ..exceptions import AiError
from ..utils.logger import get_logger
from . import config as ai_config
from . import plan_schema, prompts
from .plan_validator import PlanReport
from .provider import AiRequest
from .scene_finder import USE_LONG, USE_SHORTS

_logger = get_logger(__name__)

# 前置きを使い回す意思表示 (§6.4)。役と版が同じなら前方一致でキャッシュへ乗る。
# **前置きを書き換えたら番号を上げる** (前方一致が変わるため)。
# v2 = 固定区間 (fixed_sections) と優先順の規約を足した (ver17 §7.1)
# v3 = no_cut (無音カットを掛けない場面) の規約を足した (ver18 §2.5)
_CACHE_PLAN = "plan-v3"
_CACHE_EDIT = "edit_plan-v2"

# ターゲットごとの用途 (重みの組 / §7.3)
_USE_OF_TARGET = {
    plan_schema.TARGET_YOUTUBE_LONG: USE_LONG,
    plan_schema.TARGET_YOUTUBE_SHORTS: USE_SHORTS,
    plan_schema.TARGET_TIKTOK: USE_SHORTS,
}


# ターゲットに対応する重みの組。
def use_of(target):
    return _USE_OF_TARGET.get(target, USE_LONG)


# 構成 → 編集指示までを通して作る。返り値は (EditPlan, PlanReport).
#
# provider が None なら AI を呼ばず、評価の順位だけで組む (縮退)。
def build(bundle, scenes, provider, settings, target, report=None, model=""):
    report = report if report is not None else PlanReport()
    # 尺の目標は**出力尺**なので、素材尺へ割り戻して AI へ渡す (resolve3.md §9)
    limits = _limits(settings, target, getattr(bundle, "kept_ratio", 1.0))
    usable = [scene for scene in scenes if scene.duration_sec > 0]
    if not usable:
        return None, report

    video_plan = None
    if provider is not None:
        video_plan = _ask_video_plan(bundle, usable, provider, settings, target,
                                     limits, report)
    if video_plan is None:
        # 換算済みの limits をそのまま渡す (縮退でも尺の基準を揃える / §9)。
        # 固定区間 (優先①) は縮退でも守る (ver17 resolve1 §7.2)。
        video_plan = fallback_video_plan(
            usable, settings, target, limits=limits,
            fixed=fixed_sections(bundle, usable, target, settings))
        report.add("P4", "video_plan", plan_schema.ACTION_DEFAULT, "local")

    edit_plan = None
    if provider is not None:
        edit_plan = _ask_edit_plan(bundle, usable, video_plan, provider, settings,
                                   target, report, model=model)
    if edit_plan is None:
        edit_plan = fallback_edit_plan(bundle, usable, video_plan, settings, target)
        report.add("P4", "edit_plan", plan_schema.ACTION_DEFAULT, "local")

    _logger.info("構成: %s / section %d 件 → EditPlan のシーン %d 件 (%s)",
                 video_plan.get("title", ""), len(video_plan.get("sections") or []),
                 len(edit_plan.get("scenes") or []), target)

    return edit_plan, report


# ---- ① VideoPlan (§8.1) -------------------------------------------------

def _ask_video_plan(bundle, scenes, provider, settings, target, limits, report):
    cfg = ai_config.ai_config(settings)
    max_chars = int(cfg["scene_eval"]["max_reason_chars"])
    roles = plan_schema.SECTION_ROLE_ORDER.get(target, plan_schema.SCENE_ROLES)
    # 前置きは出力先に依らない (キャッシュを 3 出力先で共有する / §6.4)。
    # 出力先ごとに変わる値は payload へ入れる。
    system = prompts.render(prompts.PLAN, language=_language(settings),
                            max_chars=max_chars)
    request = AiRequest(
        role=ai_config.ROLE_PLAN, system=system,
        payload=_plan_payload(bundle, scenes, limits, target, roles,
                              settings=settings),
        schema=plan_schema.video_plan_schema(target, max_reason_chars=max_chars),
        cache_prefix_id=_CACHE_PLAN, max_output_tokens=cfg["max_output_tokens"])
    try:
        completion = provider.complete_json(request)
        video_plan, notes = plan_schema.normalize_video_plan(
            completion.result, target, max_reason_chars=max_chars)
    except AiError as e:
        report.add("P4", "video_plan", plan_schema.ACTION_DROP,
                   getattr(e, "code", None) or type(e).__name__)
        _logger.warning("構成の呼び出しに失敗したため手元で組みます: %s", e)

        return None
    report.extend(notes)

    return _fit_sections(video_plan, scenes, limits, report,
                         fixed=fixed_sections(bundle, scenes, target, settings))


def _plan_payload(bundle, scenes, limits, target, roles=(), settings=None):
    # 保護区間 (ver15 resolve1 §7.4)。「ここは必ず残る」ことを構成へ伝える。
    # **前置きは変えない** (キャッシュの前方一致を壊さないため / §6.4)。
    keeps = bundle.keep_payload() if hasattr(bundle, "keep_payload") else []
    payload = {
        "source": {"video_id": str(bundle.source.get("video_id", "") or ""),
                   "title": str(bundle.source.get("title", "") or ""),
                   "game": str(bundle.source.get("game", "") or ""),
                   "duration_sec": bundle.duration_sec},
        "target": target,
        # 役割の並び。前置きではなくここへ入れる (出力先ごとに変わるため / §6.4)
        "section_roles": list(roles),
        "limits": limits,
        "profile": bundle.profile,
        "scenes": [_scene_payload(bundle, scene) for scene in scenes],
    }
    if keeps:
        payload["keep_ranges"] = keeps
    # 利用者が名指しした必ず残す区間 (優先① / ver17 resolve1 §7.1)。
    # **シーンの番号で指す** (AI に新しい時刻を作らせないため)。
    fixed = fixed_sections(bundle, scenes, target, settings)
    if fixed:
        payload["fixed_sections"] = fixed
        # 尺の内訳を見せる (§7.1)。固定の分と、自由に使える残りを分けて書く
        fixed_sec = sum(item["end"] - item["start"] for item in fixed)
        payload["limits"] = dict(limits, fixed_sec=round(fixed_sec, 1),
                                 free_sec=round(max(float(limits.get("max_sec") or 0.0)
                                                    - fixed_sec, 0.0), 1))
    # 利用者の指示 (ver16 resolve1 §5.2)。無ければ鍵を入れない
    request = bundle.request_payload() if hasattr(bundle, "request_payload") else None
    if request:
        payload["user_request"] = request

    return payload


# 必ず残す区間を「シーンの番号つきの固定区間」へ直す (ver17 resolve1 §7.1)。
#
# 区間は候補 (forced) としてすでにシーンへ入っているので、**重なるシーンを探して
# その番号を付ける**。見つからない区間は渡さない (AI に時刻を作らせない)。
#
# fixed は横長の指示である。`ai.request.spans.apply_to` に無い出力先 (ショート等) では
# 空を返し、区間は「参考」(prefer) として扱われる (§8.4)。
def fixed_sections(bundle, scenes, target, settings=None):
    ranges = bundle.fixed_payload() if hasattr(bundle, "fixed_payload") else []
    if not ranges:
        return []
    apply_to = _spans_apply_to(bundle, settings)
    if apply_to and target not in apply_to:
        _logger.info("固定区間は %s にだけ効かせます (%s は参考)",
                     " / ".join(apply_to), target)

        return []
    out = []
    for item in ranges:
        start, end = float(item["start"]), float(item["end"])
        scene = _covering(scenes, start, end)
        if scene is None:
            continue
        out.append({"scene_ref": scene.index,
                    "start": round(max(start, scene.start), 3),
                    "end": round(min(end, scene.end), 3),
                    "label": str(item.get("label", "") or ""),
                    "must_use": True, "must_use_full": True})

    return out


# 区間と最もよく重なるシーン (無ければ None)
def _covering(scenes, start, end):
    best, best_overlap = None, 0.0
    for scene in scenes:
        overlap = min(scene.end, end) - max(scene.start, start)
        if overlap > best_overlap:
            best, best_overlap = scene, overlap

    return best


# fixed を効かせる出力先 (§8.4)。設定が読めなければ空 = すべての出力先へ効かせる。
def _spans_apply_to(bundle, settings=None):
    try:
        cfg = ai_config.ai_config(settings)["request"]["spans"] if settings else None
    except Exception:  # noqa: BLE001 (設定が読めなくても構成は続ける)
        cfg = None
    if cfg is None:
        cfg = getattr(bundle, "spans_cfg", None)

    return [str(name) for name in ((cfg or {}).get("apply_to") or [])]


# 構成が落とした・縮めた固定区間を機械が差し戻す (ver17 resolve1 §7.2)。
#
# AI が守らなかったときの歯止めである。**優先①は「守られたかどうか」を
# 確かめられなければ意味が無い**ため、ここで数えて PlanReport へ残す。
# 戻り値: (section の一覧, 差し戻した件数)
def restore_fixed(sections, fixed, scenes, report=None):
    if not fixed:
        return sections, 0
    by_ref = {scene.index: scene for scene in scenes}
    out = [dict(section) for section in sections or []]
    restored = 0
    for item in fixed:
        ref = item.get("scene_ref")
        start, end = float(item["start"]), float(item["end"])
        found = None
        for section in out:
            if section.get("scene_ref") == ref:
                found = section
                break
        if found is None:
            scene = by_ref.get(ref)
            out.append({"role": plan_schema.DEFAULT_SCENE_ROLE, "scene_ref": ref,
                        "start": start, "end": end,
                        "reason": item.get("label", "") or "利用者の指示",
                        "fixed": True})
            restored += 1
            if report is not None:
                report.add("P5", "fixed_restored", plan_schema.ACTION_DEFAULT,
                           "{0:.1f}-{1:.1f}".format(start, end))
            continue
        # 縮められていたら元へ戻す (指示は「フルで残す」である / §4.7)
        if float(found.get("start", start)) > start + 0.05 \
                or float(found.get("end", end)) < end - 0.05:
            found["start"], found["end"] = start, end
            restored += 1
            if report is not None:
                report.add("P5", "fixed_restored", plan_schema.ACTION_DEFAULT,
                           "widen {0:.1f}-{1:.1f}".format(start, end))
        found["fixed"] = True
    out.sort(key=lambda section: float(section.get("start", 0.0)))
    if restored:
        _logger.info("固定区間を %d 件差し戻しました (構成が落とした / 縮めた)", restored)

    return out, restored


def _scene_payload(bundle, scene):
    return {
        "scene_ref": scene.index,
        "start": scene.start,
        "end": scene.end,
        "duration_sec": round(scene.duration_sec, 1),
        "scores": scene.scores,
        "summary": scene.summary,
        "reason": scene.reason,
        "recommended_use": scene.recommended_use,
        "peak": scene.peak,
        "needed_context": scene.needed_context,
        "transcript": _transcript_in(bundle, scene.start, scene.end),
    }


# 構成の区間をシーンの範囲へ収める。範囲外の section は落とす (§8.1 の検証は §10 だが、
# 「存在しないシーンを指した」のはここで分かるため先に落とす)。
def _fit_sections(video_plan, scenes, limits, report, fixed=None):
    by_ref = {scene.index: scene for scene in scenes}
    sections = []
    for position, section in enumerate(video_plan.get("sections") or []):
        where = "sections[{0}]".format(position)
        scene = by_ref.get(section.get("scene_ref"))
        if scene is None:
            scene = _nearest(scenes, section.get("start"))
            if scene is None:
                report.add("P4", where, plan_schema.ACTION_DROP, "scene_ref")
                continue
            section["scene_ref"] = scene.index
            report.add("P4", where + ".scene_ref", plan_schema.ACTION_DEFAULT,
                       str(scene.index))
        start = min(max(float(section["start"]), scene.start), scene.end)
        end = min(max(float(section["end"]), scene.start), scene.end)
        if end - start <= 0:
            start, end = scene.start, scene.end
            report.add("P4", where, plan_schema.ACTION_DEFAULT, "range")
        elif start != section["start"] or end != section["end"]:
            report.add("P4", where, plan_schema.ACTION_CUT, "range")
        section["start"] = round(start, 3)
        section["end"] = round(end, 3)
        sections.append(section)

    video_plan["sections"] = sections or fallback_video_plan(
        scenes, None, video_plan["target"], limits=limits)["sections"]
    # 固定区間の差し戻し (ver17 resolve1 §7.2)。**収める前に戻す**
    # (戻してから尺を見ないと、戻した区間が上限で落ちる順番が生まれる)。
    if fixed:
        video_plan["sections"], _ = restore_fixed(video_plan["sections"], fixed,
                                                  scenes, report)

    return video_plan


# 時刻が近いシーン (scene_ref を外したときの受け皿)。
def _nearest(scenes, start):
    try:
        value = float(start)
    except (TypeError, ValueError):
        return None

    return min(scenes, key=lambda scene: abs(scene.start - value), default=None)


# AI 無しで組む構成 (縮退)。順位の上から尺が埋まるまで並べ、役割を割り当てる。
def fallback_video_plan(scenes, settings, target, limits=None, fixed=None):
    limits = limits or _limits(settings, target)
    roles = plan_schema.SECTION_ROLE_ORDER.get(target, plan_schema.SCENE_ROLES)
    # 固定区間のシーンは**先に確保する** (ver17 resolve1 §7.2)。
    # 縮退 (AI 無し) でも優先①が消えないようにする。
    fixed_refs = {item.get("scene_ref") for item in (fixed or [])}
    chosen = [scene for scene in scenes if scene.index in fixed_refs]
    total = sum(scene.duration_sec for scene in chosen)
    for scene in scenes:
        if scene.index in fixed_refs:
            continue
        if limits["max_scenes"] and len(chosen) >= limits["max_scenes"]:
            break
        if limits["max_sec"] and total + scene.duration_sec > limits["max_sec"]:
            continue
        chosen.append(scene)
        total += scene.duration_sec
    if not chosen and scenes:
        chosen = [scenes[0]]

    # 時間順に並べ替える (話の流れを壊さない)。先頭と末尾だけ役割を分ける。
    chosen.sort(key=lambda scene: scene.start)
    sections = []
    for position, scene in enumerate(chosen):
        sections.append({
            "role": _role_for(roles, position, len(chosen)),
            "scene_ref": scene.index,
            "start": scene.start,
            "end": scene.end,
            "reason": scene.summary or "",
        })

    return {
        "target": target,
        "title": (chosen[0].summary if chosen else "")[:40],
        "concept": "既存の採点と AI の評価で上位のシーンを時間順に並べた",
        "duration_sec": round(total, 1),
        "sections": sections,
        "direction": {"subtitle": "full", "emphasis_scenes": [],
                      "sound_effects": "light", "bgm": "none",
                      "vertical_crop": target in plan_schema.VERTICAL_TARGETS},
    }


def _role_for(roles, position, count):
    if not roles:
        return plan_schema.DEFAULT_SCENE_ROLE
    if position == 0:
        return roles[0]
    if position == count - 1:
        return roles[-1]
    middle = [role for role in roles if role in ("body", "context", "intro")]

    return middle[0] if middle else plan_schema.DEFAULT_SCENE_ROLE


# ---- ② EditPlan (§9) ----------------------------------------------------

def _ask_edit_plan(bundle, scenes, video_plan, provider, settings, target, report,
                   model=""):
    cfg = ai_config.ai_config(settings)
    max_chars = int(cfg["scene_eval"]["max_reason_chars"])
    presets = sorted((cfg["sounds"].get("presets") or {}).keys()) \
        if cfg["sounds"].get("enabled") else []
    # 前置きは出力先に依らない (VideoPlan と同じ / §6.4)。target は payload にある。
    # テロップの扱い (ai.plan.subtitle_mode)。前置きが変わるため、
    # キャッシュの前方一致の鍵にもモードを入れる (混ぜない)。
    mode = plan_schema.subtitle_mode(cfg["plan"].get("subtitle_mode"))
    system = prompts.render(
        prompts.EDIT_PLAN, language=_language(settings),
        animations=", ".join(plan_schema.ANIMATIONS),
        presets=", ".join(presets) if presets else "(なし)",
        subtitle_rule=prompts.subtitle_rule(mode))
    request = AiRequest(
        role=ai_config.ROLE_PLAN, system=system,
        payload=_edit_payload(bundle, scenes, video_plan, target),
        schema=plan_schema.edit_plan_schema(target, max_reason_chars=max_chars),
        cache_prefix_id=_CACHE_EDIT + "-" + mode,
        max_output_tokens=cfg["max_output_tokens"])
    try:
        completion = provider.complete_json(request)
    except AiError as e:
        report.add("P4", "edit_plan", plan_schema.ACTION_DROP,
                   getattr(e, "code", None) or type(e).__name__)
        _logger.warning("編集指示の呼び出しに失敗したため手元で組みます: %s", e)

        return None

    return _merge_edit_plan(completion.result, bundle, settings, target,
                            model=completion.model or model)


def _edit_payload(bundle, scenes, video_plan, target):
    by_ref = {scene.index: scene for scene in scenes}
    sections = []
    for section in video_plan.get("sections") or []:
        scene = by_ref.get(section.get("scene_ref"))
        sections.append({
            "role": section.get("role"),
            "scene_ref": section.get("scene_ref"),
            "start": section.get("start"),
            "end": section.get("end"),
            "reason": section.get("reason", ""),
            "summary": scene.summary if scene else "",
            "peak": scene.peak if scene else None,
            "transcript": _transcript_in(bundle, section.get("start"),
                                         section.get("end")),
        })

    payload = {
        "source": {"video_id": str(bundle.source.get("video_id", "") or ""),
                   "duration_sec": bundle.duration_sec},
        "target": target,
        "video_plan": {"title": video_plan.get("title", ""),
                       "concept": video_plan.get("concept", ""),
                       "direction": video_plan.get("direction", {})},
        "sections": sections,
    }
    # 利用者の指示 (ver16 resolve1 §5.2)。無ければ鍵を入れない
    request = bundle.request_payload() if hasattr(bundle, "request_payload") else None
    if request:
        payload["user_request"] = request

    return payload


# モデルの応答から EditPlan を組む。project は**こちらで埋める** (§9.1)。
def _merge_edit_plan(result, bundle, settings, target, model=""):
    data = result if isinstance(result, dict) else {}
    plan = plan_schema.new_plan(
        target,
        {"kind": "vod" if bundle.source.get("video_id") else "local",
         "video_id": bundle.source.get("video_id", ""), "path": ""},
        duration_sec=bundle.duration_sec, model=model)
    plan["scenes"] = data.get("scenes") or []
    plan["subtitles"] = data.get("subtitles") or []
    plan["sounds"] = data.get("sounds") or []
    editing = data.get("editing")
    if isinstance(editing, dict):
        plan["editing"].update({key: value for key, value in editing.items()
                                if key in plan["editing"]})
    plan["notes"] = str(data.get("notes", "") or "")
    _remember_request(plan, bundle)
    if not plan["scenes"]:
        return None

    return plan


# 利用者が実行前に入力した指示の原文を plan へ控える (ver16 resolve1 §7.1)。
# 検証には使わない。「なぜこの構成なのか」を後から読めるようにするだけ。
def _remember_request(plan, bundle):
    request = getattr(bundle, "request", None)
    text = str(getattr(request, "text", "") or "") if request is not None else ""
    if text:
        plan.setdefault("generated", {})["user_request"] = text

    return plan


# AI 無しで組む編集指示 (縮退)。
#
# シーンの区間と並びだけを指示する。テロップは**既存の自動生成がそのまま残る**ため
# 何も書かない (本文は文字起こしが正 / §19 の 6)。SE も付けない。
def fallback_edit_plan(bundle, scenes, video_plan, settings, target):
    plan = plan_schema.new_plan(
        target,
        {"kind": "vod" if bundle.source.get("video_id") else "local",
         "video_id": bundle.source.get("video_id", ""), "path": ""},
        duration_sec=bundle.duration_sec)
    plan["scenes"] = [
        {"id": "sc{0}".format(position + 1),
         "source_start": float(section["start"]),
         "source_end": float(section["end"]),
         "role": section.get("role") or plan_schema.DEFAULT_SCENE_ROLE,
         "order": position + 1,
         "reason": str(section.get("reason", "") or "")}
        for position, section in enumerate(video_plan.get("sections") or [])]
    plan["notes"] = str(video_plan.get("concept", "") or "")

    _remember_request(plan, bundle)

    return plan


# ---- 小物 ----------------------------------------------------------------

# 尺の目標を読む。min_sec / max_sec は**出力尺** (無音カット後) であり、
# kept_ratio で素材尺へ割り戻してから使う (resolve3.md §9)。
# AI は素材の時刻で区間を決めるため、渡す数字も素材尺でなければ噛み合わない。
def _limits(settings, target, kept_ratio=1.0):
    cfg = ai_config.ai_config(settings)["plan"]
    values = cfg.get(target) or {}
    limits = {"min_sec": ai_config.source_sec(values.get("min_sec"), kept_ratio),
              "max_sec": ai_config.source_sec(values.get("max_sec"), kept_ratio),
              "max_scenes": int(values.get("max_scenes") or 0)}
    # no_cut の総量の上限 (A1 / ver18 resolve1 §2.4)。
    # **出力尺のまま渡す** (no_cut の場面は素材の秒がそのまま出力になるため、
    # 割り戻すと二重に見積もることになる)。
    if ai_config.no_cut_enabled(settings) and ai_config.no_cut_by_plan(settings):
        limits["no_cut_max_sec"] = round(
            ai_config.no_cut_max_total_sec(settings, target), 1)

    return limits


def _transcript_in(bundle, start, end):
    try:
        low = float(start)
        high = float(end)
    except (TypeError, ValueError):
        return []

    return [{"start": item["start"], "end": item["end"], "text": item["text"]}
            for item in bundle.transcript
            if float(item["end"]) > low and float(item["start"]) < high]


def _language(settings):
    value = str((settings or {}).get("subtitle", {}).get("language", "ja") or "ja")

    return "日本語" if value.startswith("ja") else value


# ---- C3-2 完成尺の下限を機械が埋める (ver18 resolve1 §7.2) ----------------

# 足したシーンの出どころ (記録と読み物で見分けられるようにする)
ORIGIN_FILL = "fill"

# 足したシーンに書く理由
_FILL_REASON = "下限を満たすため機械が追加"


# 完成尺の下限に届かない plan へ、候補の残りからシーンを足す。
#
# レビューの指摘 (`major`) は 12-05 に出ていたが**直らなかった** (AI の修正が
# 適用できなかった)。AI の善意に任せるのをやめ、足りない分を機械が足す。
#
# ・足すのは**構成が使わなかった候補**だけ (新しい秒を作らない / prompts.PLAN と同じ規約)
# ・点の高い順。role は "body"、order は末尾。reason は「下限を満たすため機械が追加」
# ・`max_scenes` と `max_sec` を超えない。届かなければ届く範囲で終わる (無い物は足せない)
# ・足したシーンには origin="fill" を付ける
#
# plan      : EditPlan (レビューの後 / scenes を書き換えて返す)
# candidates: RankedScene の一覧 (scene_finder.top_scenes の結果)
# keeps     : 保護区間 (出力尺の見積もりに使う)
# 戻り値: (plan, 足した記録 [{"where","why"}])
def fill_to_min(plan, candidates, settings, target, keeps=None, kept_ratio=1.0):
    notes = []
    values = ai_config.ai_config(settings)["plan"].get(target) or {}
    min_sec = float(values.get("min_sec") or 0.0)
    max_sec = float(values.get("max_sec") or 0.0)
    max_scenes = int(values.get("max_scenes") or 0)
    if min_sec <= 0 or not isinstance(plan, dict):
        return plan, notes
    scenes = list(plan.get("scenes") or [])
    output = ai_config.plan_output_sec(scenes, keeps=keeps, kept_ratio=kept_ratio)
    if output >= min_sec:
        return plan, notes
    before = output
    # 点の高い順 (rank_score が無い縮退では base_score で並ぶ)
    ordered = sorted(candidates or [],
                     key=lambda scene: -(float(getattr(scene, "rank_score", 0.0) or 0.0)
                                         or float(getattr(scene, "base_score", 0.0) or 0.0)))
    for candidate in ordered:
        if output >= min_sec:
            break
        if max_scenes and len(scenes) >= max_scenes:
            break
        start = float(getattr(candidate, "start", 0.0) or 0.0)
        end = float(getattr(candidate, "end", 0.0) or 0.0)
        if end - start <= 0:
            continue
        # すでに使われている区間とは重ねない (同じ素材を 2 回出さない)
        if any(end > float(scene.get("source_start", 0.0) or 0.0)
               and start < float(scene.get("source_end", 0.0) or 0.0)
               for scene in scenes):
            continue
        added = {"id": _fill_id(scenes),
                 "source_start": round(start, 3), "source_end": round(end, 3),
                 "role": plan_schema.DEFAULT_SCENE_ROLE,
                 "order": len(scenes) + 1,
                 "reason": _FILL_REASON,
                 "crop": None, "zoom": None, "gain_db": 0.0, "no_cut": False,
                 "origin": ORIGIN_FILL}
        grown = ai_config.plan_output_sec(scenes + [added], keeps=keeps,
                                          kept_ratio=kept_ratio)
        if max_sec > 0 and grown > max_sec:
            # 上限を超えるものは足さない (次の候補を試す)
            continue
        scenes.append(added)
        output = grown
        notes.append({"where": "scenes[{0}]".format(len(scenes) - 1),
                      "why": "fill {0:.1f}-{1:.1f}".format(start, end)})
    if not notes:
        return plan, notes
    # 時間順に並べ直し、order を振り直す (話の流れを壊さない)
    scenes.sort(key=lambda scene: float(scene.get("source_start", 0.0) or 0.0))
    for position, scene in enumerate(scenes):
        scene["order"] = position + 1
    plan["scenes"] = scenes
    _logger.info("下限の埋め: 出力見込み %.1fs → 施行 %d 件追加 → %.1fs (下限 %.0fs)",
                 before, len(notes), output, min_sec)

    return plan, notes


# 足すシーンの id (既存とぶつからない名前にする)
def _fill_id(scenes):
    used = {str(scene.get("id", "")) for scene in scenes}
    for number in range(1, len(scenes) + 2):
        name = "fill{0}".format(number)
        if name not in used:
            return name

    return "fill"
