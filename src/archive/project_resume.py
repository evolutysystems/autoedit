# アーカイブ切り抜き用プロジェクトの再編集 (docs/request/ver3/resolve9.md §5.5 / §5.7)
#
# 保存されたアーカイブ用 Timeline が参照する素材 (クリップごとの中間ファイル) は
# 実行の終わりに消えている。映像は VOD から同じ引数で切り直し、音声は保存して
# おいたサイドカーを貼り直して復元する (§3-1 案D)。どちらもコピーのため速い。
# サイドカーが無い旧プロジェクトは、正規化をやり直して復元する (案B)。
#
# 復元した Timeline は編集画面へ渡し、確定後は通常の切り抜きと同じ書き出し
# (clip_writer.finish_clips) を通す。出力の作られ方は通常実行と変わらない。
import os
import tempfile
import time

from ..exceptions import InputError, PipelineCancelled
from ..i18n import tr
from ..modules import (
    ffmpeg_runner,
    loudness_normalizer,
    output_profile,
    subtitle_generator,
)
from ..services import points as points_service
from ..services import telemetry
from ..timeline import media_recovery, media_sidecar, project_io
from ..timeline.builder import timeline_config
from ..utils.logger import get_logger
from ..version import __version__
from . import clip_writer
from . import intro_source
from . import timeline_builder as archive_timeline

_logger = get_logger(__name__)


# アーカイブ切り抜き用のプロジェクトか
def is_archive_project(timeline):
    return project_io.project_kind(timeline) == project_io.KIND_ARCHIVE


# source.archive セクションを返す (無ければ空辞書)
def archive_section(timeline):
    return archive_timeline.archive_section(timeline)


# ------------------------------------------------------------------
# 素材の復旧 (§5.5)
# ------------------------------------------------------------------

# media_recovery.recover へ渡す復旧関数を作る
# workdir     : 復元先の作業ディレクトリ (クリップごとのサブフォルダを掘る)
# media_dir   : 音声サイドカーの置き場 (<プロジェクト名>.media/。無ければ空文字)
# vod_resolver: 元 VOD を「要るときだけ」解決するフック (make_vod_resolver / resolve §9-6)。
#               未指定なら従来どおり source からそのまま引く (CLI・テスト経路)。
# 戻り値: callable(media, source) -> 復旧したパス / None
def make_media_recover(timeline, settings, workdir, media_dir="", progress_cb=None,
                       stats=None, vod_resolver=None):
    ffmpeg_cfg = settings.get("ffmpeg", {})
    project_cfg = timeline_config(settings)["project"]
    tolerance = float(project_cfg["sidecar_tolerance_sec"])
    policy = str(project_cfg["missing_media_policy"])
    # 復元の対象は**素材 1 本ごと**。統合したセクションには素材が複数ぶら下がる
    # ため、セクション数で数えると進捗が合わない (ver5 resolve6 §5.3)。
    total = max(len(archive_timeline.archive_media(timeline))
                or len(archive_section(timeline).get("clips") or []), 1)
    counters = stats if isinstance(stats, dict) else {}
    counters.setdefault("from_sidecar", 0)
    counters.setdefault("renormalized", 0)
    counters.setdefault("raw", 0)
    done = [0]

    def recover_one(media, source):
        # 素材 1 本ごとの控えを引く (ver5 resolve6 §5.3)。
        # セクションの控え (clips) は統合で 1 件へ畳まれるため、そこから引くと
        # 畳まれた側の素材を復元できなかった (ver5 resolve6 §2.2)。
        entry = archive_timeline.archive_media_entry(timeline, media.id)
        if entry is None:
            return None                 # アーカイブのクリップ素材ではない (画像など)

        # 元 VOD はここで初めて要る。切り直す素材が 1 本も無ければ尋ねない
        # (自己完結プロジェクトは ① / ② で復旧が終わる / resolve §9-6)。
        vod = vod_resolver() if vod_resolver is not None else _vod_path(source)
        if not vod:
            _logger.warning("元 VOD が見つからないため素材 %s を復元できません", media.id)
            return None

        # 作業サブフォルダは**素材 ID**で分ける。統合後は 1 セクションに複数素材が
        # ぶら下がるため、セクション番号で分けると出力先が衝突する。
        clip_dir = os.path.join(workdir, f"media_{media.id}")
        os.makedirs(clip_dir, exist_ok=True)
        done[0] += 1
        position = (done[0] - 1) / total

        # ① 映像を切り直す (ストリームコピーのため数秒)
        if progress_cb:
            progress_cb(position,
                        tr("素材 {done}/{total} を復元中…（切り出し）",
                           done=done[0], total=total))
        raw = os.path.join(clip_dir, "raw.mp4")
        clip_writer.cut_region(vod, float(entry.get("vod_start", 0.0)),
                               float(entry.get("vod_end", 0.0)), raw, ffmpeg_cfg)

        # ② 正規化されていなかった素材はそのまま使う
        if str(entry.get("media_role", "normalized")) != "normalized":
            counters["raw"] += 1
            return raw

        # ③ 音声サイドカーがあれば貼り直す (再エンコードも測定も無い / §3-1 案D)
        sidecar = _sidecar_for(media_dir, media.id, ffmpeg_cfg)
        if sidecar:
            if progress_cb:
                progress_cb(position,
                            f"素材 {done[0]}/{total} を復元中…（音声の復元）")
            if media_sidecar.matches_duration(
                    sidecar, media.duration_sec, ffmpeg_cfg, tolerance):
                _container, video_suffix = media_sidecar.suffixes_for(ffmpeg_cfg)
                merged = media_sidecar.mux(
                    raw, sidecar, os.path.join(clip_dir, f"normalized{video_suffix}"),
                    ffmpeg_cfg)
                if merged:
                    counters["from_sidecar"] += 1
                    return merged

        # ④ サイドカーが無い / 使えない → 正規化をやり直す (時間がかかる)
        if policy == "use_source":
            _logger.info("設定に従い切り出したままの音量で使います: 素材 %s", media.id)
            counters["raw"] += 1
            return raw
        if progress_cb:
            progress_cb(position,
                        f"素材 {done[0]}/{total} を復元中…（音量を正規化）")
        _logger.info("音声サイドカーが無いため素材 %s の正規化をやり直します", media.id)
        normalized = loudness_normalizer.normalize_file(
            raw, os.path.join(clip_dir, "normalized.mp4"), settings)
        counters["renormalized"] += 1
        return normalized

    return recover_one


# 元 VOD のパスを取り出す (archive.vod_path → source.input_path の順)
def _vod_path(source):
    archive = (source or {}).get("archive") if isinstance(source, dict) else None
    candidates = []
    if isinstance(archive, dict):
        candidates.append(str(archive.get("vod_path", "") or ""))
    candidates.append(str((source or {}).get("input_path", "") or ""))
    for path in candidates:
        if path and os.path.exists(path):
            return path
    return ""


# メディアに対応する音声サイドカーのパス (無ければ空文字)
def _sidecar_for(media_dir, media_id, ffmpeg_cfg):
    if not media_dir or not os.path.isdir(media_dir):
        return ""
    path = media_sidecar.sidecar_path(media_dir, media_id, ffmpeg_cfg)
    return path if os.path.exists(path) else ""


# ダイアログと書き出しが要る prepared 相当を Timeline から組み直す (§5.13)
# items / eff_cfg / keep_segments / profile は入れない (字幕は Timeline 側にあり、
# Resolve 出力の eff_cfg は resolve_export が既定設定から組み直すため)。
# media_dir: 素材フォルダ (<プロジェクト名>.media/)。渡すとイントロカードの素の
#            控えを拾い、元 VOD を手放した後でもイントロを作れる (resolve.md §9-7)。
def rebuild_prepared(timeline, media_dir=""):
    prepared = []
    for entry in (archive_section(timeline).get("clips") or []):
        media = timeline.media_by_id(str(entry.get("media_id", "") or ""))
        if media is None or not media.path:
            continue
        prepared.append({
            "index": entry.get("index"),
            "start": float(entry.get("vod_start", 0.0)),
            "end": float(entry.get("vod_end", 0.0)),
            "score": float(entry.get("score", 0.0)),
            "normalized_path": media.path,
            "normalized_duration": float(media.duration_sec or 0.0),
            "theme": str(entry.get("theme", "") or ""),
            "media_role": str(entry.get("media_role", "normalized") or "normalized"),
            # ストリームマーカー由来の印 (ver3 resolve16 §5.8)。旧プロジェクトには
            # このキーが無いため既定 (False/空) で補う。
            "marker": bool(entry.get("marker")),
            "marker_labels": [str(label) for label in (entry.get("marker_labels") or [])],
            # イントロカードの素の控え (無ければ空文字 = 元 VOD から作る / §9-7)。
            # 控えは「セクション開始を担当する素材」の名前で持つ (ver9 resolve12 §3.2)。
            # 統合セクションでは代表 (media_id) と開始を持つ素材が食い違うため、
            # ここで取り違えるとカードの背景が無関係な位置の映像になる。
            "intro_source": clip_writer.existing_intro_source(
                media_dir, archive_timeline.intro_media_id(timeline, entry.get("index"))),
        })
    prepared.sort(key=lambda p: p["index"] if p["index"] is not None else 0)
    return prepared


# ------------------------------------------------------------------
# 再編集の実行 (§5.7)
# ------------------------------------------------------------------

# 保存済みのアーカイブ用プロジェクトを開いて編集し、書き出しまで行う
# project_path    : プロジェクトファイル
# result_callback : 編集画面のブリッジ (clip_writer.write_clips と同じ形)
#                   callback(prepared, curve, timeline) -> {"timeline","clips"} / None
# relink_callback : 見つからない素材を利用者へ尋ねるフック
# restore_path    : 自動保存から復元する場合の読み込み元 (保存先は project_path のまま)
# points          : PointsService (GUI 実行時のみ注入。None でポイント処理なし)
# 戻り値: 出力ファイルパスの一覧
def run_from_archive_project(project_path, settings, progress_cb=None,
                             result_callback=None, relink_callback=None,
                             restore_path=None, points=None,
                             watermark_confirm_callback=None, cancel_cb=None):
    # ログ送信 (request1 / resolve1 §7.2 / §7.3)。projectId はプロジェクト
    # ファイルに紐づけるため、再開を何度しても Projects は 1 行のままになる。
    project_id = telemetry.register_project(None, settings, project_path=project_path)
    started_at = telemetry.export_started(project_id, resumed=True)
    # 再開でも出力はできるため、通常実行と同じく 1 ジョブ 1 予約とする (ver5 resolve §3.2)
    reservation = points_service.reserve(
        points, points_service.JOB_ARCHIVE, points_service.OUTPUT_VIDEO)
    # 透かしが入るなら開始前に確認する (R12)
    if not points_service.confirmed(reservation, watermark_confirm_callback):
        points_service.cancel(points, reservation)
        _log_export(project_id, settings, started_at, False, cancelled=True)
        raise PipelineCancelled(tr("透かし入りでの出力を取りやめました"))
    try:
        outputs = _run_from_archive_project(
            project_path, settings, progress_cb, result_callback, relink_callback,
            restore_path, points_service.watermark_required(reservation),
            cancel_cb=cancel_cb)
    except PipelineCancelled as e:
        # 中止は異常終了ではない (resolve3 R9-5)。ポイントを戻してキャンセルを記録する。
        points_service.cancel(points, reservation)
        _log_export(project_id, settings, started_at, False, cancelled=True)
        _logger.info("書き出しを中止しました: %s", e)
        return []
    except Exception as e:  # noqa: BLE001 (記録して再送出する)
        # 失敗・中断では消費しない (R6)
        points_service.cancel(points, reservation)
        _log_export(project_id, settings, started_at, False, error=e)
        raise

    if outputs:
        points_service.commit(points, reservation)
        _log_export(project_id, settings, started_at, True)
    else:
        points_service.cancel(points, reservation)
        _log_export(project_id, settings, started_at, False, cancelled=True)
    return outputs


# 再開からの出力 1 回分の結果をログへ積む (request1 / resolve1 §7.3)。
def _log_export(project_id, settings, started_at, success, cancelled=False, error=None):
    telemetry.export_finished(
        project_id, success, (time.monotonic() - started_at) * 1000.0,
        settings=settings, cancelled=cancelled,
        # 実際に使ったエンコーダを載せる (ver16 resolve §10)
        codec=ffmpeg_runner.hardware_encoder(settings.get("ffmpeg", {})))
    if error is not None:
        telemetry.report_error("project_resume", error)


# 保存済み Timeline の fps を取る (無ければ設定値 / resolve3 R2)
def _timeline_fps(timeline, settings):
    try:
        fps = int(getattr(timeline, "fps", 0) or 0)
    except (TypeError, ValueError):
        fps = 0
    return fps if fps > 0 else ffmpeg_runner.get_output_fps(settings.get("ffmpeg", {}))


def _run_from_archive_project(project_path, settings, progress_cb=None,
                              result_callback=None, relink_callback=None,
                              restore_path=None, watermark_required=False,
                              cancel_cb=None):
    _logger.info("=" * 50)
    _logger.info("保存済みアーカイブプロジェクトから再開: %s", project_path)

    if not project_path or not os.path.exists(project_path):
        raise InputError(
            tr("プロジェクトファイルが見つかりません: {path}", path=project_path))

    ffmpeg_cfg = settings.get("ffmpeg", {})
    ffmpeg_runner.ensure_available(ffmpeg_cfg)
    # GPU を使えるかを 1 回だけ判定する (ver16 resolve §2.1)。
    # 覚えてある結果が使えれば測らない。失敗しても CPU で続く。
    ffmpeg_runner.prepare_hardware_encode(ffmpeg_cfg, progress_cb=progress_cb)

    cfg = timeline_config(settings)
    load_path = restore_path or project_path
    if restore_path:
        _logger.info("自動保存から復元します: %s", restore_path)
    # 検証は素材の復旧より後に行う (先に走らせると消えた素材のクリップが全部無効になる)
    timeline, meta = project_io.load_project(
        load_path, min_clip_sec=cfg["min_clip_sec"], validate_timeline=False)
    if not is_archive_project(timeline):
        raise InputError(
            tr("アーカイブ切り抜き用のプロジェクトではありません。"
            "クリップ用タブの「編集の続き」から開いてください。"))

    # 保存済みプロジェクトのキャンバスを設定へ書き戻す (resolve3 R2)。
    #
    # **素材から再解決してはならない。** 保存時と違うキャンバスになると
    # 字幕位置・クロップがずれる。プロジェクトファイルが持つ fps/width/height を
    # 唯一の正とし、ffmpeg.output_* を読む既存の全工程がその値を見るようにする。
    # setting.json の保存値は変えない (apply_canvas_to_settings が deepcopy する)。
    settings = output_profile.apply_canvas_to_settings(
        settings, canvas={"width": timeline.width, "height": timeline.height,
                          "fps": _timeline_fps(timeline, settings)})
    ffmpeg_cfg = settings.get("ffmpeg", {})
    _logger.info("保存済みプロジェクトのキャンバスを採用: %dx%d@%dfps",
                 ffmpeg_cfg.get("output_width"), ffmpeg_cfg.get("output_height"),
                 ffmpeg_cfg.get("output_fps"))

    # 元 VOD はここでは確かめない (resolve.md §9-6)。
    # archive_keep_media で保存したプロジェクトは <プロジェクト>.media/ に映像素材を
    # 持っており、元 VOD 無しで開ける (vod_retention がそれを見てゴミ箱へ送る)。
    # 開く前に必須にすると、要らないのに「素材が見つかりません」で止まってしまう。
    # 実際に切り直す素材が出てきた時点で尋ねる (vod_resolver)。
    vod_resolver = make_vod_resolver(timeline, relink_callback)

    media_dir = project_io.media_dir_path(
        project_path, cfg["project_suffix"], cfg["project"]["media_dir_suffix"])

    # Windows では書き出し直後のファイルが一時的にロックされ得るため削除失敗を無視する
    with tempfile.TemporaryDirectory(prefix="archive_clips_",
                                     ignore_cleanup_errors=True) as workdir:
        clip_settings = clip_writer.build_clip_settings(
            settings, workdir, settings.get("archive", {}).get("clip_pipeline", {}))

        # ① 素材の復旧
        stats = {}
        # ver5 resolve6 より前に保存したプロジェクトは、統合で畳まれた素材の
        # 復元情報を失っている。開く前に、穴と尺の突き合わせで拾える範囲を拾う
        # (ver5 resolve6 §3.2)。拾えたぶんは確定後の上書き保存で控えに残る。
        repaired = archive_timeline.repair_archive_media(timeline)
        if repaired:
            _logger.info("素材の復元情報を %d 件補いました: %s",
                         len(repaired), ", ".join(repaired))
        if progress_cb:
            progress_cb(0.0, tr("素材を復元中…"))
        recover_progress = None
        if progress_cb:
            def recover_progress(ratio, label):
                progress_cb(min(max(float(ratio), 0.0), 1.0) * 0.55, label)
        media_recovery.recover(
            timeline, project_path, settings, context=None,
            relink_callback=relink_callback,
            source_recover=make_media_recover(
                timeline, settings, workdir, media_dir=media_dir,
                progress_cb=recover_progress, stats=stats,
                vod_resolver=vod_resolver))
        project_io.validate(timeline, min_clip_sec=cfg["min_clip_sec"])
        _log_recovery(stats)
        if progress_cb:
            progress_cb(0.55, tr("素材の復元が完了しました"))

        # ② 編集画面 (未注入の CLI/テスト経路は全件そのまま採用)
        prepared = rebuild_prepared(timeline, media_dir=media_dir)
        if not prepared:
            raise InputError(tr("復元できたクリップがありません（元 VOD を確認してください）"))
        curve = list(archive_section(timeline).get("curve") or [])
        if result_callback is not None:
            # workdir/clip_settings は編集画面でのセクション追加に要る (ver3 resolve13 §5.6)
            review = result_callback(prepared, curve, timeline,
                                     project_path=project_path,
                                     created_at=meta.get("created_at"),
                                     workdir=workdir, clip_settings=clip_settings)
            if review is None:
                raise PipelineCancelled(tr("再編集がキャンセルされたため中断します"))
            if isinstance(review, dict):
                timeline = review.get("timeline") or timeline
                edited = review.get("clips") or []
                # 画面でセクションが追加されていれば prepared も差し替わる (resolve13 §3-6)
                prepared = review.get("prepared") or prepared
            else:
                edited = review
        else:
            edited = [{"index": p["index"], "theme": p.get("theme", ""), "use": True}
                      for p in prepared]

        # ③ 確定後の上書き保存 (クリップ用 _review_timeline と同じ扱い / 回答 Q6)
        _save_after_confirm(timeline, project_path, meta.get("created_at"))

        # ③' イントロカードの素を補う (ver9 resolve12 §3.3)
        #
        # 元 VOD を手放したプロジェクトでは、テーマを入れてもカードの素が無く、
        # カードだけが黙って省かれていた。テーマが入っているセクションに限り、
        # その区間 ([開始 - buffer_sec, 開始]) だけを取り直して素を作る。
        # 元 VOD が手元にある場合・テーマが無い場合は何も起きない (通信しない)。
        _ensure_intro_sources(prepared, edited, timeline, settings, media_dir,
                              workdir, ffmpeg_cfg, progress_cb)

        # ④ 書き出し (通常の切り抜きと同じ経路)
        try:
            return clip_writer.finish_clips(
                timeline.source.get("input_path", ""), settings, clip_settings, timeline,
                edited, prepared, workdir, ffmpeg_cfg=ffmpeg_cfg,
                progress_cb=progress_cb, watermark_required=watermark_required,
                cancel_cb=cancel_cb)
        finally:
            # 書き出しが終わればモデルは不要 (resolve3 R6)
            subtitle_generator.release_models()


# 元 VOD を「要るときだけ」解決する遅延フックを作る (resolve.md §9-6)
#
# 素材の復旧は ① そのまま在る → ② 相対パスで在る → ③' VOD から切り直す の順で、
# VOD が要るのは ③' だけである。archive_keep_media で保存したプロジェクトは
# <プロジェクト>.media/ に映像素材を持つため ① で終わり、元 VOD は一度も要らない。
# 1 回目の呼び出しで解決して覚え、2 本目以降は同じパスを返す (何度も尋ねない)。
# 解決できなければ従来と同じ InputError を投げる (文言も従来どおり)。
def make_vod_resolver(timeline, relink_callback=None):
    resolved = {}

    def resolve():
        if "path" not in resolved:
            _ensure_vod(timeline, relink_callback)      # 無ければ尋ねる / 駄目なら InputError
            resolved["path"] = _vod_path(timeline.source or {})
        return resolved["path"]

    return resolve


# 元 VOD の実在を確かめ、無ければ差し替えを尋ねる (§5.7 ②)
# 選び直したパスは source.input_path と archive.vod_path の両方へ書き戻す (回答 Q7)。
def _ensure_vod(timeline, relink_callback):
    source = dict(timeline.source or {})
    if _vod_path(source):
        return
    recorded = str(source.get("input_path", "") or "")
    replaced = None
    if relink_callback is not None:
        replaced = relink_callback({
            "media_id": "vod", "path": recorded, "kind": "video",
        })
    if not replaced or not os.path.exists(replaced):
        raise InputError(
            tr("元の配信アーカイブ（VOD）が見つかりません。\n{path}\n"
               "素材を復元できないため開けません。", path=recorded))
    source["input_path"] = replaced
    archive = dict(source.get("archive") or {})
    archive["vod_path"] = replaced
    source["archive"] = archive
    timeline.source = source
    _logger.info("元 VOD を差し替えました: %s", replaced)


# 復旧の内訳をログへ残す (待ち時間の理由を追えるようにする / §5.5)
def _log_recovery(stats):
    if not stats:
        return
    _logger.info(
        "素材の復元: 音声サイドカー %d 件 / 再正規化 %d 件 / 切り出しのまま %d 件",
        stats.get("from_sidecar", 0), stats.get("renormalized", 0), stats.get("raw", 0))
    if stats.get("renormalized"):
        _logger.info(
            "音声サイドカーが無いクリップがありました。"
            "次に保存すると作られ、以後は復元が速くなります。")


# 確定後の状態を上書き保存する (失敗しても書き出しは続ける)
# 書き出しの直前にイントロカードの素を補う (ver9 resolve12 §3.3)。
# 進捗は素材の復元 (〜0.55) と焼き込み (0.6〜) の隙間へ収める。
# 補えなくても書き出しは続ける (カードが出ないだけで本編は出る)。
def _ensure_intro_sources(prepared, edited, timeline, settings, media_dir,
                          workdir, ffmpeg_cfg, progress_cb=None):
    intro_progress = None
    if progress_cb:
        def intro_progress(ratio, label):
            progress_cb(0.55 + min(max(float(ratio), 0.0), 1.0) * 0.05, label)
    try:
        intro_source.ensure_intro_sources(
            prepared, edited, timeline, settings, media_dir=media_dir,
            workdir=workdir, ffmpeg_cfg=ffmpeg_cfg, progress_cb=intro_progress)
    except Exception:  # noqa: BLE001 (補えなくても書き出しは続ける)
        _logger.warning("イントロカードの素を補えませんでした (書き出しは続けます)",
                        exc_info=True)


def _save_after_confirm(timeline, project_path, created_at):
    try:
        project_io.save(timeline, project_path,
                        generator=f"Stretheus {__version__}",
                        created_at=created_at, project_path=project_path)
    except Exception:  # noqa: BLE001 (記録用のため失敗しても続行する)
        _logger.warning("確定後のプロジェクト保存に失敗しました (処理は続行します)")


# 一覧・画面から使う: プロジェクトが指す VOD のパス (存在しなくても記録値を返す)。
# 実体は timeline_builder にある (ver9 resolve12 §3.5)。ここは従来の呼び口を保つための委譲。
def recorded_vod_path(timeline):
    return archive_timeline.recorded_vod_path(timeline)


__all__ = [
    "archive_section",
    "is_archive_project",
    "make_media_recover",
    "make_vod_resolver",
    "rebuild_prepared",
    "recorded_vod_path",
    "run_from_archive_project",
]
