# 経路 D — EditPlan から編集済みプロジェクトを作る (docs/AiEditor/resolve1.md §11.2)
#
# この段では **AI を呼ばない**。手書き (またはすでに手元にある) EditPlan を食わせて
# 「plan → 素材 → Timeline → 保存」まで通す (§21 Phase 1 の 7 番)。
# AI 側の品質とエンジン側の不具合を切り分けられるようにするためである。
#
# 工程 (§11.2 の [1]〜[5] に対応する。[1] の採点と [3][4] の AI 呼び出しは後の段):
#   ① 事前確認    ffmpeg の有無 / 出力キャンバスの解決
#   ② 検証        plan_validator (VOD の尺と設定の上限に照らす)
#   ③ 素材        plan のシーンごとに cut_region → 正規化 → 編集点検出 → 文字起こし
#   ④ Timeline    archive/timeline_builder.build_archive_timeline (plan の順で並ぶ)
#   ⑤ 適用        plan_applier (既存コマンド経由。Undo が効く)
#   ⑥ 保存        project_io.save + <project>.plan.json
#   ⑦ 縦          縦ターゲットなら縦プロジェクトも作る (元 VOD が要る)
#
# 工程 [6] (レンダリング・出力) より後ろは経路 A/B/C と**完全に同一**であり、
# ここでは行わない。保存したプロジェクトを既存の経路が開いて書き出す。
#
# 素材は <プロジェクト名>.media へ置く (既存の規約 / project_io.media_dir_path)。
# 一時フォルダへ置くと、保存したプロジェクトを開いたときに素材が無い。
import copy
import os
import shutil
import tempfile
import time

from ..ai import (context_builder, event_scan as ai_event_scan,
                  genre_classify as ai_genre_classify, plan_applier,
                  plan_schema, plan_validator, planner, profile as ai_profile,
                  request_spans, review_report, reviewer, scene_finder,
                  scene_scanner)
from ..ai import config as ai_config
from ..archive import clip_writer, config as archive_config, features as archive_features
from ..archive import keep_events as archive_keep_events
from ..archive import vod_rebase
from ..archive import pipeline as archive_pipeline
from ..archive import timeline_builder as archive_timeline
from ..exceptions import (AiPlanError, AutoEditError, DiskSpaceError, InputError,
                          PipelineCancelled)
from ..i18n import tr
from ..modules import ffmpeg_runner, output_profile
from ..timeline import crop, project_io, vertical_builder
from ..timeline.builder import timeline_config
from ..timeline.commands import CommandStack
from ..utils import stage_timer
from ..utils.logger import get_logger

_logger = get_logger(__name__)

# 進捗の割り当て (合計 1.0)。素材の用意が最も長い。
_RATIO_VALIDATE = 0.05
_RATIO_PREPARE = 0.70
_RATIO_BUILD = 0.80
_RATIO_APPLY = 0.90
_RATIO_SAVE = 1.0


# 1 回の実行の結果。
class AiRunResult:

    def __init__(self, project_path="", plan_path="", timeline=None, report=None,
                 prepared=None, media_dir="", vertical_path="", stack=None,
                 base_path="", report_path="", report_html="", review=None):
        self.project_path = str(project_path or "")
        self.plan_path = str(plan_path or "")
        self.timeline = timeline
        self.report = report
        self.prepared = list(prepared or [])
        self.media_dir = str(media_dir or "")
        # 縦ターゲットのときに作った縦プロジェクト ("" = 作れなかった / 作らない)
        self.vertical_path = str(vertical_path or "")
        # 適用に使った履歴 (画面へ渡すと AI の 1 手も Undo できる)
        self.stack = stack
        # 指示の実現度 (ver17 resolve1 §11)。指示が無い実行では None
        self.achievement = None
        # AI 版のスナップショット (§14.1 の <project>.ai-base.json)
        self.base_path = str(base_path or "")
        # レビューの読み物 (HTML)。PDF 化は gui/ai_report.py が行う (§12.6)
        self.report_path = str(report_path or "")
        self.report_html = str(report_html or "")
        # reviewer.ReviewResult (レビューを回していなければ None)
        self.review = review
        # 無音カットを掛けなかった秒 (A1 の効き / ver18 resolve1 §2)。
        # run_plan が scenes[].no_cut から数えて入れる
        self.no_cut_sec = 0.0


# EditPlan を 1 本のプロジェクトへ落とす。
#
# input_path   : 元 VOD (またはローカル長尺動画) のパス
# plan         : EditPlan (plan_schema の形。検証はここで行う)
# target       : 出力先。省略時は plan の値
# project_path : 保存先。省略時は project_io.default_project_path
# duration_sec : 元 VOD の尺。0 なら ffprobe で測る
# progress_cb  : progress_cb(ratio 0..1, label)
# cancel_cb    : True を返すと PipelineCancelled
# prepare      : 素材を用意する呼び出し (テストで差し替える)
# vertical     : 縦ターゲットのときに縦プロジェクトも作るか
# curve        : 採点グラフの窓スコア列 (archive_pipeline.analyze の "curve")。
#                source.archive.curve へ残さないと、保存したプロジェクトを開いた
#                ときに採点グラフの折れ線が出ない
#                (docs/error/20261125/resolve.md §4 R3)。
# comments     : comment_source.normalize_comments 済みのチャット
#                (R4 / docs/request/ver14/resolve1.md §4.4)。素材の下ごしらえへ
#                渡すと、配信者が読み上げた所のテロップへ候補の印が付く。
# keeps        : カテゴリー規則で決まった保護区間 [(start, end), ...] (VOD 絶対秒 /
#                ver15 resolve1 §7.2)。渡すとその区間へ無音カットを掛けない。
# category     : カテゴリーの控え (archive/category.to_project の結果 / §3.3)。
#                プロジェクトへ残し、再編集でも同じ規則を使えるようにする。
def run_plan(input_path, settings, plan, target=None, project_path="",
             duration_sec=0.0, progress_cb=None, cancel_cb=None,
             vod_source=None, vod_scan=None, stack=None, media_dir="",
             prepare=None, vertical=True, rebase_plan=None, vertical_build=None,
             report=None, curve=None, kept_ratio=1.0, comments=None,
             keeps=None, category=None, vod_meta=None, request=None,
             media_cache=None, fixed=None):
    stage_timer.reset()
    started_at = time.monotonic()
    if not input_path or not os.path.exists(input_path):
        raise InputError(tr("入力の動画が見つかりません。{path}").format(path=input_path))

    ffmpeg_runner.ensure_available((settings or {}).get("ffmpeg", {}))
    # 出力キャンバスを素材等倍へ解決し、実行用の設定コピーへ書き戻す (既存と同じ作法)。
    # setting.json の保存値は変えない。
    settings = output_profile.apply_canvas_to_settings(settings, input_path=input_path)
    ffmpeg_cfg = settings.get("ffmpeg", {})
    chosen = target if target in plan_schema.TARGETS else _plan_target(plan)

    # ---- ② 検証 (素材を作る前に行う。使えない指示のために ffmpeg を回さない)
    _notify(progress_cb, _RATIO_VALIDATE, tr("AI の編集計画を確認しています"))
    duration = float(duration_sec or 0.0)
    if duration <= 0:
        duration = float(ffmpeg_runner.probe_duration(input_path, ffmpeg_cfg) or 0.0)
    with stage_timer.timed("ai_validate"):
        validated, checked = plan_validator.validate(
            plan, duration_sec=duration, settings=settings, target=chosen,
            # max_sec は出力尺なので素材尺へ割り戻して測る (resolve3.md §9)
            kept_ratio=kept_ratio,
            # 保護区間を部分的に切るシーンは覆う側へ広げる (ver15 resolve1 §7.4)
            keeps=keeps,
            # 利用者が名指しした区間は落とさせない・縮めさせない (ver17 §7.3)
            fixed=fixed)
    # 呼び出し側が記録を持っているなら (run_ai) そこへ足す。件数を分けて数えない。
    if report is None:
        report = checked
    else:
        report.extend(checked.notes)
    scenes = validated["scenes"]

    # 構成が「無音カットしない」と印を付けたシーン (ver18 resolve1 §2)。
    # **保護区間へ合流させ、以降は ver15 と同じ道で運ぶ**
    # (clip_writer(protect_ranges=…) → silence_cutter(protect=…))。
    # 新しい経路を作らないことで、出どころが 1 本に保たれる。
    no_cut_sec = 0.0
    if ai_config.no_cut_enabled(settings):
        plan_keeps = archive_keep_events.from_scenes(scenes)
        if plan_keeps:
            keeps = list(keeps or []) + plan_keeps
            no_cut_sec = archive_keep_events.protected_sec(plan_keeps)
            _logger.info("無音カットしないシーン: %d 件 / 合計 %.0fs (構成の指定)",
                         len(plan_keeps), no_cut_sec)

    project_path = project_path or _default_project_path(settings, input_path, chosen)
    media_dir = media_dir or project_io.media_dir_path(
        project_path, project_suffix=timeline_config(settings)["project_suffix"])
    os.makedirs(media_dir, exist_ok=True)

    # ---- ③ 素材 (plan の順に用意する。並べ替えのコマンドを使わないため / plan_applier ②)
    clip_pipe = archive_config.clip_pipeline_config(settings) \
        if hasattr(archive_config, "clip_pipeline_config") else {}
    clip_settings = clip_writer.build_clip_settings(settings, media_dir, clip_pipe)
    make = prepare if prepare is not None else clip_writer.prepare_one_clip
    # VOD 全体で 1 回だけ測る値 (カット閾値・ラウドネス / F7・F9)。
    # 経路 B は昔からこれを渡しており、経路 D だけが渡していなかったため
    # `cut_db_scope` / `loudness_scope` = "vod" の設定が効かず、クリップごとに
    # 測り直していた (docs/reduce/20261204_ai_waste.md §2-F)。
    vod_analysis = _vod_analysis(input_path, settings, scenes, vod_scan, cancel_cb)
    prepared = []
    for position, scene in enumerate(scenes):
        _check_cancel(cancel_cb)
        _notify(progress_cb,
                _RATIO_VALIDATE + (_RATIO_PREPARE - _RATIO_VALIDATE)
                * (position / max(len(scenes), 1)),
                tr("素材を用意しています ({done}/{total})").format(
                    done=position + 1, total=len(scenes)))
        # 同じ区間の素材は作り直さない (docs/error/20261204/resolve.md R3)。
        # 同じプリセットの中 (同じ区間のシーンが 2 本) でも、プリセットをまたいでも
        # 効く。切り出し・正規化・音量解析・文字起こしを丸ごと省ける。
        key = _media_key(scene)
        cached = media_cache.get(key) if isinstance(media_cache, dict) else None
        if cached is not None:
            reused = _reuse_prepared(cached, position, media_dir)
            if reused is not None:
                prepared.append(reused)
                continue
        with stage_timer.timed("ai_prepare"):
            entry = make(
                input_path, settings, clip_settings,
                {"index": position, "start": scene["source_start"],
                 "end": scene["source_end"], "score": 0.0},
                ffmpeg_cfg, media_dir, use_timeline=True,
                # 読み上げコメントの候補付け (R4 / ver14 resolve1 §4.4)。
                # 差し替えた prepare がこの引数を取らない場合に備えて
                # チャットが無いときは渡さない (テストの足場を壊さない)。
                **({"comments": comments} if comments else {}),
                # 保護区間 (ver15 resolve1 §7.2)。同じ理由で**あるときだけ**渡す
                **({"protect_ranges": _protect_pairs(keeps)} if keeps else {}),
                # 配信タイトル・カテゴリー (文字起こしの initial_prompt / §3.4)
                **({"vod_meta": vod_meta} if vod_meta else {}),
                # VOD 全体で測った値 (同じ理由で**取れたときだけ**渡す)
                **({"vod_analysis": vod_analysis} if vod_analysis else {}))
        prepared.append(entry)
        if isinstance(media_cache, dict):
            media_cache[key] = entry
    if not prepared:
        raise AiPlanError(tr("EditPlan に使えるシーンがありません。"))

    # ---- ④ Timeline
    _check_cancel(cancel_cb)
    _notify(progress_cb, _RATIO_BUILD, tr("Timeline を組んでいます"))
    with stage_timer.timed("ai_build"):
        timeline = archive_timeline.build_archive_timeline(
            prepared, clip_settings, source_path=input_path, curve=curve,
            # 保存するのは analyze_vod の戻り値 ({"cut_db","measured"})。
            # 生の全長 1 パス解析 (vod_scan) とは形が違う (timeline_builder §4.4)。
            vod_source=vod_source, vod_analysis=vod_analysis, category=category,
            # 利用者が実行前に入力した指示 (ver16 resolve1 §7.1)
            request=request)

    # ---- ⑤ 適用
    _check_cancel(cancel_cb)
    _notify(progress_cb, _RATIO_APPLY, tr("AI の指示を適用しています"))
    stack = stack if stack is not None else CommandStack()
    with stage_timer.timed("ai_apply"):
        timeline, report = plan_applier.apply_plan(
            timeline, validated, stack=stack, settings=settings, report=report)

    # ---- ⑥ 保存
    _notify(progress_cb, _RATIO_SAVE, tr("プロジェクトを保存しています"))
    project_io.save(timeline, project_path, generator="ai_runner",
                    project_path=project_path)
    plan_path = plan_schema.plan_path_for(project_path)
    plan_schema.save(validated, plan_path)
    # AI 版のスナップショット (§14.1)。**適用直後に 1 回だけ**取る。
    # これが無いと「人間が直したのか AI がそう作ったのか」が後から分からない。
    base_path = plan_schema.base_path_for(project_path)
    project_io.save(timeline, base_path, generator="ai_runner",
                    project_path=project_path)
    stack.mark_clean()

    result = AiRunResult(project_path=project_path, plan_path=plan_path,
                         timeline=timeline, report=report, prepared=prepared,
                         media_dir=media_dir, stack=stack)
    result.base_path = base_path
    # A1 の効き (実現度の記録へ / ver18 resolve1 §3.3)
    result.no_cut_sec = no_cut_sec

    # ---- ⑦ 縦 (縦ターゲットのときだけ)
    if vertical and chosen in plan_schema.VERTICAL_TARGETS:
        result.vertical_path = _make_vertical(
            timeline, validated, settings, project_path, report,
            rebase_plan=rebase_plan, vertical_build=vertical_build)

    stage_timer.report("AI 編集", total_sec=time.monotonic() - started_at)
    message = report.message()
    _logger.info("経路 D 完了: %s (シーン %d%s)", project_path, len(scenes),
                 " / " + message if message else "")

    return result


# ---- ⑦ 縦プロジェクト ---------------------------------------------------
#
# 縦は「切り抜きの指定を持った別プロジェクト」である (切り抜き済み動画は作らない)。
# 元 VOD を参照するため、VOD が手元に無ければ作らずに記録だけ残す
# (横のプロジェクトは完成しているので、後から作り直せる)。
#
# 切り抜きの枠は素材ごとに 1 つしか持てない (crop.make_layout は media 1 件ぶん)。
# plan のシーンごとの crop.mode は**最も多いもの**へ寄せる。
def _make_vertical(timeline, plan, settings, project_path, report,
                   rebase_plan=None, vertical_build=None):
    build = vertical_build if vertical_build is not None else vertical_builder.build
    cfg = crop.config(settings)

    # 素材の持ち方は既定で「複製して自己完結」(crop.MEDIA_COPY) である。
    # 素材は <プロジェクト名>.media に残るため、張り替えは要らない。
    # media_mode="rebase" のときだけ元 VOD へ張り替える (画面と同じ判断)。
    rebase = None
    if cfg["media_mode"] == crop.MEDIA_REBASE:
        planner = rebase_plan if rebase_plan is not None else vod_rebase.plan
        try:
            rebase = planner(timeline, settings)
        except AutoEditError as e:
            report.add("A8", "vertical", plan_schema.ACTION_DROP, "no vod")
            _logger.warning("縦プロジェクトを作れませんでした: %s", e)

            return ""

    media = rebase.get("media") if rebase else _dominant_media(timeline)
    clip_ids = [clip.id for clip in timeline.base_clips(include_disabled=True)]
    mode = _crop_mode(plan)
    layout = _layout_for(mode, media, settings, cfg)
    try:
        vertical, warnings = build(timeline, clip_ids, layout, settings,
                                   close_gaps=cfg["close_gaps"], rebase=rebase)
    except (ValueError, AutoEditError) as e:
        report.add("A8", "vertical", plan_schema.ACTION_DROP, "build")
        _logger.warning("縦プロジェクトを作れませんでした: %s", e)

        return ""
    for warning in warnings or []:
        _logger.info("縦プロジェクト: %s", warning)

    suffix = str(cfg.get("project_suffix", "_vertical") or "_vertical")
    dest = project_io.default_project_path(
        settings, project_path, timeline_cfg=timeline_config(settings),
        name_suffix=suffix)
    project_io.save(vertical, dest, generator="ai_runner", project_path=dest)
    report.add("A8", "vertical", plan_schema.ACTION_WRAP, mode)

    return dest


# plan のシーンで最も多い切り抜きの寄せ方。
def _crop_mode(plan):
    counts = {}
    for scene in plan.get("scenes") or []:
        mode = (scene.get("crop") or {}).get("mode") or plan_schema.DEFAULT_CROP_MODE
        counts[mode] = counts.get(mode, 0) + 1
    if not counts:
        return plan_schema.DEFAULT_CROP_MODE

    return sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))[0][0]


# V1 で最も使われている素材 (切り抜きの枠は素材 1 件ぶんしか持てない)。
def _dominant_media(timeline):
    counts = {}
    for clip in timeline.base_clips(include_disabled=True):
        counts[clip.media_id] = counts.get(clip.media_id, 0) + clip.duration
    if not counts:
        return None
    media_id = sorted(counts.items(), key=lambda pair: -pair[1])[0][0]

    return timeline.media_by_id(media_id)


# 寄せ方から縦 1 枠の切り抜きを作る。
# 素材の高さをそのまま使い、幅は縦キャンバスの比 (既定 9:16) で取る。
def _layout_for(mode, media, settings, cfg):
    width = int(getattr(media, "width", 0) or 0)
    height = int(getattr(media, "height", 0) or 0)
    # 縦キャンバスは vertical_builder.build と同じ出どころから取る。
    profile = output_profile._portrait_profile((settings or {}).get("vertical", {}))
    canvas_w = int(profile["width"])
    canvas_h = int(profile["height"])
    if width <= 0 or height <= 0:
        return None

    frame_w = min(width, max(int(round(height * canvas_w / float(canvas_h))), 2))
    if mode == "left":
        x = 0
    elif mode == "right":
        x = width - frame_w
    else:
        # center / face は中央。face (顔追従) は blur の検出が要るため後の段 (§9.4)。
        x = max((width - frame_w) // 2, 0)

    return crop.make_layout(crop.MODE_SINGLE, [(x, 0, frame_w, height)], media,
                            canvas_w, canvas_h, background=cfg["background"])


# ---- 小物 ----------------------------------------------------------------

def _plan_target(plan):
    project = plan.get("project") if isinstance(plan, dict) else None
    value = project.get("target") if isinstance(project, dict) else None

    return value if value in plan_schema.TARGETS else plan_schema.TARGET_YOUTUBE_LONG


# 保存先 (既存の規約どおり <入力名><接尾辞>。ターゲットを名前へ入れて取り違えを防ぐ)
def _default_project_path(settings, input_path, target):
    return project_io.default_project_path(
        settings, input_path, timeline_cfg=timeline_config(settings),
        name_suffix=".ai_" + str(target))


def _notify(progress_cb, ratio, label):
    if progress_cb is None:
        return
    try:
        progress_cb(float(ratio), label)
    except Exception:  # noqa: BLE001 (進捗の失敗で本処理を止めない)
        _logger.exception("進捗コールバックで例外発生")


def _check_cancel(cancel_cb):
    if cancel_cb is None:
        return
    try:
        requested = bool(cancel_cb())
    except Exception:  # noqa: BLE001 (中止判定の失敗で処理を壊さない)
        _logger.exception("cancel_cb コールバックで例外発生")

        return
    if requested:
        raise PipelineCancelled(tr("AI の編集を中止しました"))


# ---- AI に決めさせる経路 (§11.2 の [1]〜[5] 全部) ------------------------

# 1 回の実行の結果 (ターゲットごとのプロジェクトをまとめて持つ)。
class AiAutoResult:

    def __init__(self, bundle=None, scenes=None, report=None, runs=None,
                 eval_path=""):
        self.bundle = bundle
        self.scenes = list(scenes or [])
        self.report = report
        # ターゲットごとの AiRunResult
        self.runs = list(runs or [])
        self.eval_path = str(eval_path or "")

    @property
    def project_paths(self):
        return [run.project_path for run in self.runs]


# 解析 → 候補の文字起こし → AI のシーン評価 → 構成 → 編集指示 → プロジェクト。
#
# provider が None なら AI を呼ばず、既存の採点だけで構成する (経路 B 相当まで縮退)。
# analysis を渡すと採点をやり直さない (画面が既に採点済みのときに使う)。
#
# targets   : ["youtube_long", "youtube_shorts"] など。省略時は ai.plan.targets
# comments  : comment_source.normalize_comments 済みのコメント
# source    : {"video_id","title","game","width","height","fps"} (分かるものだけ)
# meta      : twitch_source.video_meta の結果 (カテゴリー・章)。
#             渡すとジャンル別の「必ず残す区間」が効く (ver15 resolve1 §7.0)
# request   : 実行前に利用者が入力した指示 (ai/user_request.Directive / ver16 resolve1)。
#             **設定と保護規則への適用は画面側が済ませてある**ため、ここでは
#             文の指示 (形 A) を payload へ運ぶだけ。None なら従来と完全に同一
# analyze / transcribe / prepare : 工程の差し替え口 (テストは ffmpeg を呼ばない)
def run_ai(input_path, settings, provider=None, targets=None, analysis=None,
           comments=None, source=None, duration_sec=0.0, progress_cb=None,
           cancel_cb=None, vod_source=None, prepare=None, transcribe=None,
           analyze=None, vertical=True, reuse_eval=True, meta=None, request=None):
    cfg = ai_config.ai_config(settings)
    chosen = [target for target in (targets or cfg["plan"]["targets"])
              if target in plan_schema.TARGETS]
    if not chosen:
        raise AiPlanError(tr("EditPlan の target が不正です。"))

    # ① 採点 (docs/AiEditor/resolve2.md)。
    # 機械測定はそのまま。AI のスイープを**関数として**渡し、山を候補へ混ぜる。
    # ai.scan.ai_weight = 0 の間は混ざらず、従来と同じ結果になる (§6.1)。
    _check_cancel(cancel_cb)
    scoring_settings = context_builder.analysis_settings(settings)
    if analysis is None:
        _notify(progress_cb, 0.05, tr("配信を解析しています"))
        runner = analyze if analyze is not None else archive_pipeline.analyze
        analysis = runner(input_path, scoring_settings,
                          lambda ratio, label: _notify(
                              progress_cb, 0.05 + ratio * 0.35, label),
                          comments, None,
                          scan=_scan_runner(settings, provider, cancel_cb),
                          # カテゴリー規則の「必ず残す区間」(ver15 resolve1 §7)
                          meta=meta,
                          event_scan=event_scan_runner(settings, provider, cancel_cb),
                          # 未知のゲーム名を AI へ聞く (既定 OFF / §4.3)
                          classify=classify_runner(settings, provider))
    duration = float(duration_sec or analysis.get("duration", 0.0) or 0.0)

    bundle = context_builder.build(analysis, settings, source=source,
                                   comments=comments, request=request)
    if request is not None:
        _logger.info("利用者の指示を構成へ渡します: %s",
                     getattr(request, "summary", lambda: "")() or tr("規則なし"))
    if bundle.moments:
        _logger.info("AI の山: %d 件 (採点へ混ぜた比率 %.2f)",
                     len(bundle.moments), archive_pipeline.ai_scan_weight(settings))
    if not bundle.candidates:
        raise AiPlanError(tr("EditPlan に使えるシーンがありません。"))

    # ② 候補だけ文字起こしする (§5.3)
    _check_cancel(cancel_cb)
    _notify(progress_cb, 0.42, tr("候補を文字起こししています"))
    with tempfile.TemporaryDirectory(prefix="ai_transcribe_",
                                     ignore_cleanup_errors=True) as workdir:
        # transcribe を渡すと文字起こしの工程ごと差し替える (テストと別経路のため)。
        transcriber = (transcribe if transcribe is not None
                       else context_builder.transcribe_candidates)
        # 指示で必ず残す区間 (fixed) は**評価用の文字起こしをしない**
        # (ver17 resolve1 §10.1 の 1)。評価せずに残すことが決まっており、
        # 48 分の fixed を認識すると**それだけで 43 分**掛かる (0.9 × 実時間)。
        # 書き出し段では保護区間として丸ごと残るため、内容は失われない。
        wanted = _candidates_outside_fixed(bundle.candidates,
                                           analysis.get("fixed"), settings)
        with stage_timer.timed("ai_transcribe"):
            bundle.transcript = transcriber(
                input_path, settings, wanted, workdir,
                duration_sec=duration,
                progress_cb=lambda ratio, done, total: _notify(
                    progress_cb, 0.42 + ratio * 0.18,
                    tr("候補を文字起こししています ({done}/{total})").format(
                        done=done, total=total)),
                cancel_cb=cancel_cb)

    # ③ AI のシーン評価 (失敗したバッチは既存の採点へ落ちる / §7.2)
    _check_cancel(cancel_cb)
    _notify(progress_cb, 0.62, tr("シーンを評価しています"))
    # 評価の保存先は最初のターゲットのプロジェクトの隣 (<project>.ai.json / §7.2)。
    primary = _default_project_path(settings, input_path, chosen[0])
    with stage_timer.timed("ai_scene_eval"):
        scenes, report = scene_finder.evaluate(
            bundle, provider, settings, use=planner.use_of(chosen[0]),
            project_path=primary, reuse=reuse_eval,
            progress_cb=lambda ratio, done, total: _notify(
                progress_cb, 0.62 + ratio * 0.10, tr("シーンを評価しています")),
            cancel_cb=cancel_cb)

    # ④⑤ ターゲットごとに構成 → 編集指示 → プロジェクト (§8.1 / §11.2)
    #
    # 素材キャッシュはプリセットのループの**外**に置く (R3)。
    # 3 プリセットが同じ区間を選んだとき、2 本目以降はコピーで済む。
    media_cache = {}
    runs = []
    for position, target in enumerate(chosen):
        _check_cancel(cancel_cb)
        base = 0.75 + position * (0.25 / max(len(chosen), 1))
        _notify(progress_cb, base, tr("構成を組んでいます"))
        ranked = scene_finder.rank(scenes, settings, use=planner.use_of(target))
        # 編集プロファイルは**参考**として添える (§8.2 / §13.4)。未設定なら使わない。
        bundle.profile = ai_profile.for_prompt(
            ai_profile.active(settings, target), settings)
        with stage_timer.timed("ai_plan"):
            plan, report = planner.build(bundle, scene_finder.top_scenes(ranked),
                                         provider, settings, target, report=report)
        if plan is None:
            report.add("P4", target, plan_schema.ACTION_DROP, "no plan")
            continue

        # レビューと修正 (§12)。既定は無効 (ai.review.enabled = false)。
        with stage_timer.timed("ai_review"):
            checked = reviewer.review(
                plan, bundle, ranked, provider, settings, target,
                input_path=input_path, workdir=tempfile.gettempdir(),
                report=report, cancel_cb=cancel_cb,
                # 利用者が名指しした区間への trim / drop / reorder は採用しない
                # (優先① / ver17 resolve1 §7.3)。出力先が apply_to の外なら参考扱い
                fixed=(analysis.get("fixed") or []
                       if _fixed_applies(settings, target) else []),
                # 保護区間 (尺の見込みを実態に近づける / ver18 resolve1 §7.1)
                keeps=analysis.get("keeps") or [])
        plan = checked.plan
        # 下限に届かないときは機械が候補から埋める (C3-2 / ver18 resolve1 §7.2)。
        # **レビューの後**に行う (レビューが落としたシーンの後で測る必要がある)。
        # 埋められないときは警告も出さずそのまま進む (素材が尽きている実行で
        # 実行を失敗させる理由が無い)。
        if ai_config.fill_min_sec(settings):
            plan, filled = planner.fill_to_min(
                plan, scene_finder.top_scenes(ranked), settings, target,
                keeps=analysis.get("keeps") or [], kept_ratio=bundle.kept_ratio)
            for note in filled:
                report.add("V19", note["where"], plan_schema.ACTION_ADD, note["why"])

        run = run_plan(
            input_path, settings, plan, target=target, duration_sec=duration,
            progress_cb=lambda ratio, label, base=base: _notify(
                progress_cb, base + ratio * (0.25 / max(len(chosen), 1)), label),
            cancel_cb=cancel_cb, vod_source=vod_source, prepare=prepare,
            vertical=vertical, report=report,
            curve=analysis.get("curve") or [],
            kept_ratio=bundle.kept_ratio, comments=comments,
            # 保護区間とカテゴリーの控え (ver15 resolve1 §7.2 / §3.3)
            keeps=analysis.get("keeps") or [],
            category=analysis.get("category") or {},
            vod_meta=_vod_meta(meta, source, analysis),
            # 利用者の指示 (プロジェクトへ控える / ver16 resolve1 §7.1)
            request=request,
            # 採点で測った全長 1 パス解析 (F7 / F9 を経路 D でも効かせる)
            vod_scan=analysis.get("audio_scan"),
            # 利用者が名指しした区間 (優先① / ver17 resolve1 §7.3)。
            # 出力先が apply_to の外なら参考扱いなので渡さない (§8.4)
            fixed=(analysis.get("fixed") or []
                   if _fixed_applies(settings, target) else []),
            # 同じ区間の素材を作り直さない (R3)
            media_cache=media_cache)
        run.review = checked
        # 指示の実現度 (ver17 resolve1 §11)。ログ・plan.json・読み物の 3 か所へ
        _record_achievement(run, plan, analysis, request, report, settings, target)
        _write_report(run, plan, bundle, ranked, checked, settings,
                      analysis=analysis)
        runs.append(run)

    if not runs:
        raise AiPlanError(tr("EditPlan に使えるシーンがありません。"))
    _logger.info("AI の経路 D 完了: %s", ", ".join(run.project_path for run in runs))

    return AiAutoResult(bundle=bundle, scenes=scenes, report=report, runs=runs,
                        eval_path=plan_schema.eval_path_for(primary))


# 文字起こしの initial_prompt へ渡す配信タイトル・カテゴリー (ver15 resolve1 §3.4)。
# meta → source → 解析の控え の順に拾う (どれも無ければ空 = 従来と同一)。
def _vod_meta(meta, source, analysis):
    meta = meta if isinstance(meta, dict) else {}
    source = source if isinstance(source, dict) else {}
    category = (analysis or {}).get("category") or {}
    title = str(meta.get("title") or source.get("title") or "")
    game = str(meta.get("game") or source.get("game") or category.get("game") or "")
    if not title and not game:
        return {}

    return {"title": title, "game": game}


# 未知のゲーム名からジャンルを当てる関数を返す (ver15 resolve1 §4.3)。
#
# archive/pipeline は ai/ を import しないため、ここで作って**関数として**渡す。
# archive.category.classify_with_ai が false (既定) のときは呼ばれない
# (判定の順序を持っているのは category 側であり、鍵もあちらで見る)。
def classify_runner(settings, provider):
    return ai_genre_classify.classifier(settings, provider)


# 文字で当たらなかった名指しの語を AI へ聞く関数 (ver18 resolve1 §4.2)。
#
# `archive.pipeline.analyze(resolve_missing=…)` へ渡す形で返す。
# 設定 (`ai.request.spans.ask_ai`) が false のときと AI が使えないときは None
# (= 従来どおり missing のまま確認ダイアログへ出る)。
def span_resolver(settings, provider):
    return request_spans.resolver(settings, provider)


# 素材キャッシュの鍵 (docs/error/20261204/resolve.md R3)。
#
# **要求した区間**で引く (実測した切り出し原点ではない)。0.1 秒へ丸めるのは
# plan の時刻が小数 1 桁で来るためで、それ以上の精度で分けても当たらない。
def _media_key(scene):
    return (round(float(scene["source_start"]), 1), round(float(scene["source_end"]), 1))


# 同じ区間の素材を作り直さず、ファイルを複製して prepared を使い回す (同 R3)。
#
# **参照の共有はしない。** 保存したプロジェクトは素材が隣に無いと開けないため
# (project_io.media_dir_path の規約)、新しいプリセットの .media へコピーする。
# コピーは数十 MB で一瞬であり、省けるのは切り出し・正規化・音量解析・文字起こし。
# 複製できなければ None を返し、呼び出し側は普通に作り直す (安全側)。
def _reuse_prepared(cached, index, media_dir):
    try:
        entry = copy.deepcopy(cached)
    except Exception as e:  # noqa: BLE001 (使い回しの失敗で経路を止めない)
        _logger.info("素材の使い回しをやめ、作り直します: %s", e)

        return None
    entry["index"] = index
    target_dir = os.path.join(media_dir, "clip{0}".format(index))
    try:
        os.makedirs(target_dir, exist_ok=True)
        for key in ("normalized_path", "prepared_path"):
            source = str(cached.get(key) or "")
            if not source or not os.path.isfile(source):
                entry[key] = source
                continue
            destination = os.path.join(target_dir, os.path.basename(source))
            if os.path.abspath(source) != os.path.abspath(destination):
                shutil.copy2(source, destination)
            entry[key] = destination
    except OSError as e:
        _logger.info("素材を複製できなかったため作り直します: %s", e)

        return None
    _logger.info("clip%d は %.1f-%.1fs の素材を使い回しました (切り出しと文字起こしを省略)",
                 index, float(entry.get("start", 0.0)), float(entry.get("end", 0.0)))

    return entry


# VOD 全体で 1 回だけ測る値を返す (F7 / F9 / docs/reduce/20261204_ai_waste.md §2-F)。
#
# scan (採点で測った全長 1 パス解析) は**測定条件が今の設定と一致するときだけ**使う。
# cut_db_scope / loudness_scope が "per_clip" なら analyze_vod は何もしない。
# 失敗しても None を返し、クリップごとの測定へ落ちる (従来の挙動)。
def _vod_analysis(input_path, settings, scenes, vod_scan, cancel_cb=None):
    used = [{"start": float(scene["source_start"]), "end": float(scene["source_end"])}
            for scene in scenes
            if float(scene["source_end"]) > float(scene["source_start"])]
    scan = None
    if vod_scan is not None:
        if archive_features.scan_matches(vod_scan, settings):
            scan = vod_scan
        else:
            _logger.info("採点時の音声解析は測定条件が違うため使いません (測り直します)")
    try:
        result = clip_writer.analyze_vod(input_path, settings, used=used, scan=scan,
                                         cancel_cb=cancel_cb)
    except (PipelineCancelled, DiskSpaceError):
        raise
    except Exception:  # noqa: BLE001 (測れなくてもクリップ単位で続ける)
        _logger.exception("VOD 全体の解析に失敗 → クリップごとの測定で続けます")

        return None
    # どちらも測っていない (スコープが per_clip) なら渡さない = 従来と同一
    if not result or (result.get("cut_db") is None and not result.get("measured")):
        return None

    return result


# 指示で必ず残す区間と**完全に重なる候補**を文字起こしの対象から外す
# (ver17 resolve1 §10.1)。
#
# 外すのは「どう編集するか決める必要が無い」候補だけである。fixed に半分だけ
# 掛かる候補は残す (残り半分の判断に文字起こしが要る)。
# 設定で地図ごと切ってあるときや fixed が無い実行では**何も変わらない**。
def _candidates_outside_fixed(candidates, fixed, settings):
    ranges = []
    for item in (fixed or []):
        low = float(item.get("start", 0.0) or 0.0)
        high = float(item.get("end", 0.0) or 0.0)
        if high > low:
            ranges.append((low, high))
    if not ranges:
        return candidates
    kept = []
    skipped = 0.0
    for item in candidates or []:
        start = float(item.get("start", 0.0) or 0.0)
        end = float(item.get("end", 0.0) or 0.0)
        inside = any(low - 0.05 <= start and end <= high + 0.05
                     for low, high in ranges)
        if inside:
            skipped += max(end - start, 0.0)
            continue
        kept.append(item)
    if skipped > 0:
        _logger.info("指示の区間に入る候補 %.0fs は文字起こししません"
                     " (評価せずに残すため / 認識 約%.0f 分の節約)",
                     skipped, skipped * 0.9 / 60.0)
    # 全部が fixed の中なら 1 件だけ残す (文字起こしが 0 件でも動くが、
    # 構成が「何を話しているか」を全く知らない状態は避ける)。
    if not kept and candidates:
        kept = [candidates[0]]

    return kept


# 指示の実現度を数えて残す (ver17 resolve1 §11 / ver18 resolve1 §3.3)。
#
# **1 本ごとに 9 つの数**をログ 1 行と `<project>.plan.json` の generated.request へ。
# 「この指示がどれくらい実現できているかでソフトの価値が決まる」(利用者 2026-12-04)
# ため、後から比べられる形で残す。
#
# **指示があった実行では必ず 1 行残す** (ver18 §3.3)。spans が 0 件 =
# 受付が文や設定へ寄せてしまった実行こそ**いちばん測りたい失敗**であり、
# ver17 の `if not fixed and not spans: return` はそれを丸ごと落としていた
# (2026-12-05 / 12-07 の実行で 1 行も残らなかった)。
def _record_achievement(run, plan, analysis, request, report, settings, target):
    fixed = list((analysis or {}).get("fixed") or [])
    spans = list(getattr(request, "spans", None) or [])
    if request is None:
        return
    notes = report.notes if report is not None else []
    restored = sum(1 for item in notes
                   if "fixed" in str(item.get("where", ""))
                   or "fixed" in str(item.get("detail", "")))
    scenes = (plan or {}).get("scenes") or []
    stats = request_spans.achievement(spans=spans, fixed=fixed, scenes=scenes,
                                      output=_timeline_ranges(run),
                                      restored=restored,
                                      # 形 A へ落ちた文の指示 (ver18 §3.3)
                                      rules=len(getattr(request, "rules", None) or []),
                                      # 秒へ割り付けられなかった語
                                      missing=len((analysis or {}).get(
                                          "fixed_missing") or []),
                                      # no_cut で無音カットを掛けなかった秒 (A1)
                                      no_cut_sec=getattr(run, "no_cut_sec", 0.0))
    stats["target"] = str(target or "")
    _logger.info("%s", request_spans.achievement_line(stats))
    try:
        saved = plan_schema.load(run.plan_path)
        saved.setdefault("generated", {})["request"] = stats
        plan_schema.save(saved, run.plan_path)
    except Exception as e:  # noqa: BLE001 (記録の失敗で経路を止めない)
        _logger.debug("指示の実現度を plan.json へ残せませんでした: %s", e)
    run.achievement = stats


# 出力に乗った区間を **VOD の秒**で返す (ver17 resolve1 §11 の ④)。
#
# 下ごしらえの結果 (prepared) から数える。`keep_segments` は無音カット後に
# 残る区間 (素材内の秒) なので、`media_vod_start` を足して VOD の秒へ戻す。
# 指示の区間には無音カットを掛けないため (§4.7)、そこは丸ごと残っている。
# 取れなければ None を返し、呼び出し側は構成のシーンで数える。
def _timeline_ranges(run):
    prepared = list(getattr(run, "prepared", None) or [])
    if not prepared:
        return None
    out = []
    for entry in prepared:
        if not isinstance(entry, dict):
            continue
        origin = float(entry.get("media_vod_start", entry.get("start", 0.0)) or 0.0)
        kept = entry.get("keep_segments") or []
        if kept:
            for start, end in kept:
                if float(end) > float(start):
                    out.append((origin + float(start), origin + float(end)))
            continue
        start = float(entry.get("start", 0.0) or 0.0)
        end = float(entry.get("end", 0.0) or 0.0)
        if end > start:
            out.append((start, end))

    return out or None


# 利用者が名指しした区間をこの出力先へ効かせるか (ver17 resolve1 §8.4)。
#
# fixed は横長の指示である。15〜60 秒のショートに 40 分の固定区間は入らないため、
# `ai.request.spans.apply_to` (既定 ["youtube_long"]) の外では参考 (prefer) 扱いにする。
def _fixed_applies(settings, target):
    try:
        cfg = ai_config.ai_config(settings)["request"]["spans"]
    except Exception:  # noqa: BLE001 (設定が読めなくても経路は止めない)
        return True
    if not cfg.get("enabled", True):
        return False
    apply_to = [str(name) for name in (cfg.get("apply_to") or [])]

    return not apply_to or target in apply_to


# 保護区間を (start, end) の対の一覧へ直す (ver15 resolve1 §7.2)。
# analyze の戻り値は {"start","end","labels",…} の辞書なので、素材の下ごしらえへ
# 渡す形へ合わせる。対の一覧をそのまま渡された場合もそのまま通す。
def _protect_pairs(keeps):
    pairs = []
    for item in keeps or []:
        if isinstance(item, dict):
            start, end = float(item.get("start", 0.0)), float(item.get("end", 0.0))
        else:
            start, end = float(item[0]), float(item[1])
        if end > start:
            pairs.append((start, end))

    return pairs


# 映像イベント検出 (D3) を archive/pipeline へ渡す形にする (ver15 resolve1 §6.3)。
#
# pipeline は ai/ を import しない。**関数を渡す**ことで依存の向きを保つ
# (_scan_runner と同じ作法)。プロバイダーが無い・設定で切ってあるときは None を返し、
# pipeline 側は音のリアクション (D1) とコメント (D2) だけで保護区間を作る。
def event_scan_runner(settings, provider, cancel_cb=None):
    cfg = ai_config.ai_config(settings)["event_scan"]
    if provider is None or not cfg.get("enabled", True):
        return None

    def run(input_path, spans, anchors, duration, per_sec=None):
        # フレームはここで作って片づける (送信後に消える)。
        with tempfile.TemporaryDirectory(prefix="ai_event_",
                                         ignore_cleanup_errors=True) as workdir:
            return ai_event_scan.scan(
                input_path, settings, provider, anchors=anchors, spans=spans,
                duration_sec=duration, per_sec=per_sec, workdir=workdir,
                cancel_cb=cancel_cb)

    return run


# 採点スイープを archive/pipeline へ渡す形にする (docs/AiEditor/resolve2.md §6.2)。
#
# pipeline は ai/ を import しない。**関数を渡す**ことで依存の向きを保つ。
# プロバイダーが無い (AI 無効・未ログイン) ときや設定で切ってあるときは None を返し、
# pipeline 側は従来どおり機械採点だけで動く。
def _scan_runner(settings, provider, cancel_cb=None):
    if provider is None or not ai_config.ai_config(settings)["scan"].get("enabled", True):
        return None

    def run(input_path, scoring_settings, cells, comments, duration):
        # 作業フォルダはここで作って片づける (フレームは送信後に消える)。
        segments = []
        with tempfile.TemporaryDirectory(prefix="ai_scan_",
                                         ignore_cleanup_errors=True) as workdir:
            found = scene_scanner.scan(
                input_path, settings, provider, cells=cells, comments=comments,
                duration_sec=duration, workdir=workdir, cancel_cb=cancel_cb,
                # 素材の地図 (ver17 resolve1 §3)。同じ応答から読むので費用は増えない
                segments_out=segments)

        # 山と地図を 1 つの辞書で返す (pipeline._run_scan が両方を受ける)。
        # 一覧だけを返す従来の関数も受けられるようにしてあるため、
        # 差し替えた scan を渡す呼び出し (テスト) は変えなくてよい。
        return {"moments": [moment.as_dict() for moment in found],
                "segments": segments}

    return run


# 採点スイープを**画面の採点から**渡すための公開口 (docs/AiEditor/resolve3.md §3.4)。
#
# 中身は run_ai が使うものと同一である。GUI は採点を自分で先に済ませてから
# run_ai へ渡すため、run_ai の中の `analysis is None` 分岐には入らない。
# そのため画面側が `pipeline.analyze(scan=...)` へ直接渡せる口を用意する。
def scan_runner(settings, provider, cancel_cb=None):
    return _scan_runner(settings, provider, cancel_cb)


# ---- レビューの読み物 (§12.6) -------------------------------------------
#
# **レビューを回していなくても出す** (AI が何を考えて組んだかの記録になる / §12.6)。
# ここでは HTML だけを書く。PDF 化は PySide6 を持つ gui/ai_report.py が行う
# (pipeline から gui を import しないため / §4 の依存の向き)。
def _write_report(run, plan, bundle, scenes, checked, settings, analysis=None):
    cfg = ai_config.ai_config(settings)["report"]
    if not cfg.get("enabled", True):
        return ""
    try:
        html = review_report.build_html(
            plan,
            # 構成の表は EditPlan から作る (VideoPlan は planner の中で消えるため。
            # 役割・区間・理由は EditPlan にも載っている / §12.6)
            video_plan=None, scenes=scenes,
            issues=checked.issues if checked else None,
            checks=checked.checks if checked else None,
            notes=run.report.notes if run.report else None,
            settings=settings, source=bundle.source if bundle else None,
            # 保護区間とカテゴリー (ver15 resolve1 §7.4)。尺が伸びた理由を残す
            keeps=getattr(bundle, "keeps", None) if bundle else None,
            category=getattr(bundle, "category", None) if bundle else None,
            # 利用者が実行前に入力した指示 (ver16 resolve1 §7.2)
            request=getattr(bundle, "request", None) if bundle else None,
            # 指示の区間の扱いと実現度 (ver17 resolve1 §11)
            fixed=(analysis or {}).get("fixed"),
            missing=((analysis or {}).get("fixed_missing") or [])
            + [dict(item, why="length")
               for item in ((analysis or {}).get("fixed_prefer") or [])],
            achievement=getattr(run, "achievement", None))
        run.report_html = html
        run.report_path = review_report.write_html(
            html, review_report.report_path_for(settings, run.project_path, "html"))
    except Exception as e:  # noqa: BLE001 (読み物が作れなくても編集結果は残す)
        _logger.warning("レビューの読み物を作れませんでした: %s", e)

        return ""

    return run.report_path
