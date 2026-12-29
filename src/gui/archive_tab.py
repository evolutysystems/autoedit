# アーカイブ切り抜き用タブ (flow17 R3: Twitch ログイン+twitch-dl 取得+コメント採点)
# 入力: ローカル mp4 (+任意 chat json) または Twitch VOD URL (ログインして自分のVODを自動取得)。
# → 採点開始 → 全クリップ文字起こし → 結果画面(採点グラフ+字幕編集+プレビュー) で一括編集
# → 完了で切り抜き+字幕焼き込み+結合。
# コメント採点(ｗ数・急増ボーナス)は chat 取得時に有効化される (resolve17 §4.4.1)。
import copy
import os
from datetime import datetime

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..archive import (
    clip_writer,
    comment_source,
    config,
    pipeline,
    project_resume,
    twitch_source,
    vod_retention,
)
from ..ai import config as ai_config
from ..ai import consent as ai_consent
from ..ai import provider as ai_provider
from ..ai import usage_log as ai_usage_log
from ..ai import user_request as ai_user_request
from ..archive.twitch_auth import MARKER_SCOPE, TwitchAuth
from ..exceptions import PipelineCancelled, TwitchError
from ..i18n import tr
from ..pipeline import ai_runner
from ..services import config as services_config
from ..timeline import project_io
from ..timeline.builder import timeline_config
from ..settings.settings_window import (
    load_settings,
    register_fonts_in_dir,
    resolve_fonts_dir,
    save_settings,
)
from ..utils import disk, trash
from ..utils.logger import get_logger
from . import ai_report, theme
from .failure_message import format_failure_message
from .archive_result_window import ArchiveResultBridge
from .ai_request_dialog import ask_user_request
from .points_indicator import WatermarkConfirmBridge
from .project_library_dialog import ProjectLibraryDialog
from .project_resume_row import ProjectResumeRow
from .tutorial import registry as tutorial_registry
from .timeline.missing_media_dialog import MediaRelinkBridge

_logger = get_logger(__name__)

# 稼働証明スピナー (main_window と同種。循環 import を避けるため本ファイルで定義)
_SPINNER_FRAMES = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
_SPINNER_INTERVAL_MS = 120

# 入力に使う動画フィルタ (main_window と整合)
_VIDEO_FILE_FILTER = "動画ファイル (*.mp4 *.mov *.avi *.mkv *.flv *.wmv);;すべてのファイル (*)"
_CHAT_FILE_FILTER = "チャットJSON (*.json);;すべてのファイル (*)"

# テーマ欄のプレースホルダ (resolve19 / request19 指定の固定文言。設定項目にはしない)
_THEME_PLACEHOLDER = "(任意)テーマを決めてください"

# 入力モード
_MODE_LOCAL = "local"
_MODE_TWITCH = "twitch"

# 「まだ作っていない」を表す印 (None は「作ったが使えない」と区別する)
_UNSET = object()


# Twitch ログイン(OAuth)をワーカースレッドで実行する (ブラウザ認可待ちで UI を固めない)
class TwitchLoginWorker(QThread):
    finished_ok = Signal(object)   # get_self() の戻り (ユーザー情報 dict)
    failed = Signal(str)

    def __init__(self, auth, parent=None):
        super().__init__(parent)
        self._auth = auth

    def run(self):
        try:
            self._auth.login()
            self.finished_ok.emit(self._auth.get_self())
        except Exception as e:  # noqa: BLE001 (GUI へ集約通知)
            _logger.exception("Twitch ログインに失敗")
            self.failed.emit(format_failure_message(e))


# 保存済みトークンでのログイン状態の復元をワーカースレッドで行う。
#
# 起動時に GUI スレッドで Helix を呼ぶと、回線が遅いときに画面が最大 20 秒止まる。
# 自分情報と自 VOD 一覧をここでまとめて引き、結果だけを画面へ返す。
class TwitchRestoreWorker(QThread):
    finished_ok = Signal(object, object)   # (ユーザー情報 dict, VOD 一覧 list)
    failed = Signal(str)

    def __init__(self, auth, parent=None):
        super().__init__(parent)
        self._auth = auth

    def run(self):
        try:
            me = self._auth.get_self()
        except Exception as e:  # noqa: BLE001 (失効・回線断は未ログイン扱い)
            self.failed.emit(format_failure_message(e))
            return

        videos = []
        try:
            videos = self._auth.list_own_videos(first=20)
        except Exception as e:  # noqa: BLE001 (一覧取得の失敗は致命でない)
            _logger.warning("自VOD一覧の取得に失敗: %s", e)
        self.finished_ok.emit(me, videos)


# 完成尺の上限として受付が許す最大 (ver17 resolve1 §8.1)。
# ai/user_request._specs() の max_sec の範囲 (60〜3600) と同じ値にしてある。
_MAX_OUTPUT_SEC = 3600.0


# 取得(Twitch)+採点(analyze)をワーカースレッドで実行する
# job: {"mode","input_path","url","chat_path"}。twitch モードは VOD/コメントを取得してから採点する。
# 秒を「約 n 分」の形へ整える (resolve3 R13)
# 1 分未満は秒で出す (「約 0 分」にならないようにする)。
def _fmt_minutes(seconds):
    total = max(float(seconds or 0.0), 0.0)
    if total < 60.0:
        return tr("{sec} 秒", sec=int(round(total)))
    return tr("{min} 分", min=int(round(total / 60.0)))


class ArchiveAnalyzeWorker(QThread):
    progress = Signal(float, str)
    finished_ok = Signal(object)   # {"result": analyze結果, "input_path": ローカル実体パス}
    failed = Signal(str)

    # use_ai_scan: AI の採点スイープ (①' / resolve3.md §3.4) を回すか。
    #   False なら scan を渡さず、**従来と完全に同じ**採点になる。
    #   同意の確認は呼び出し側 (GUI スレッド) が済ませてから True を渡す。
    # request_spans: 利用者が名指しした区間 (形 D / ver17 resolve1 §4.1)。
    #   採点の中で秒へ割り付け、候補の積み上げより先に枠を取る。
    #   None なら ver16 と完全に同じ採点になる。
    def __init__(self, job, settings, auth=None, use_ai_scan=False, parent=None,
                 request_spans=None):
        super().__init__(parent)
        self._job = job
        self._settings = settings
        self._auth = auth
        self._use_ai_scan = bool(use_ai_scan)
        self._request_spans = list(request_spans or [])
        # 利用量の記録はスイープを回すときだけ持つ (§17.2 と同じ作法)
        self._tracker = (ai_usage_log.UsageTracker(settings)
                         if self._use_ai_scan else None)
        # プロバイダーは 1 回だけ作って採点スイープと映像イベント検出で共有する
        self._provider_cache = _UNSET

    def run(self):
        try:
            input_path, comments, markers, vod_source = self._prepare_source()
            # 配信カテゴリー (ver15 resolve1 §3.2)。取得時の控えから組む
            # (ここで通信は起きない)。ローカル動画経路では空のまま。
            meta = self._meta_of(vod_source)
            result = pipeline.analyze(input_path, self._settings,
                                      progress_cb=self._emit,
                                      comments=comments, markers=markers,
                                      scan=self._scan(),
                                      meta=meta,
                                      event_scan=self._event_scan(),
                                      classify=self._classify(),
                                      # 利用者が名指しした区間 (ver17 §4)
                                      request_spans=self._request_spans,
                                      # 当たらない語を AI へ 1 回聞く 2 段目
                                      # (ver18 resolve1 §4.2)
                                      resolve_missing=self._resolve_missing())
            # vod_source は「元 VOD を手放したあとに区間だけ取り直す」ための控え
            # (ver9 resolve5 §4.3)。ローカル動画経路では None になる。
            self.finished_ok.emit({"result": result, "input_path": input_path,
                                   "vod_source": vod_source,
                                   # 配信タイトル・カテゴリー (ver15 resolve1 §3.2)
                                   "meta": meta,
                                   # 経路 D (AI) がコメントも材料に使う (§5.1)。
                                   # 採点済みの結果を渡し直すため一緒に返す。
                                   "comments": comments})
        except Exception as e:  # noqa: BLE001 (GUI へ集約通知)
            _logger.exception("アーカイブ採点に失敗")
            self.failed.emit(format_failure_message(e))
        finally:
            # 失敗でも残す (そこまでに使った分は実費として出ている)。
            if self._tracker is not None:
                try:
                    self._tracker.log_summary()
                except Exception as e:  # noqa: BLE001 - 記録で本処理を壊さない
                    _logger.debug("AI の利用量の記録に失敗しました: %s", e)

    # AI の採点スイープを pipeline へ渡す形で返す (resolve3.md §3.4)。
    #
    # 使わないとき・AI が使えないときは None。**None なら従来と完全に同じ**であり、
    # 経路 B (AI 無効) では課金も通信も発生しない。
    def _scan(self):
        provider = self._provider()
        if provider is None:
            return None

        return ai_runner.scan_runner(self._settings, provider)

    # AI の映像イベント検出 (D3 / ver15 resolve1 §6.3) を pipeline へ渡す形で返す。
    #
    # 使わないとき・AI が使えないときは None。**None なら音のリアクション (D1) と
    # コメント (D2) だけで保護区間を作る**。保護そのものを行うかの判定は
    # archive/pipeline が「AI の採点が走ったか」で決める (§7.0)。
    def _event_scan(self):
        provider = self._provider()
        if provider is None:
            return None

        return ai_runner.event_scan_runner(self._settings, provider)

    # 未知のゲーム名を AI へ聞く関数 (ver15 resolve1 §4.3)。
    # 既定では archive.category.classify_with_ai が false のため呼ばれない。
    def _classify(self):
        provider = self._provider()
        if provider is None:
            return None

        return ai_runner.classify_runner(self._settings, provider)

    # 文字で当たらなかった名指しの語を AI へ 1 回聞く関数 (ver18 resolve1 §4.2)。
    #
    # 名指しが無い実行では呼ばれない (pipeline が missing のときだけ使う)。
    # AI が使えない・`ask_ai=false` のときは None = 従来どおり missing のまま。
    def _resolve_missing(self):
        if not self._request_spans:
            return None
        provider = self._provider()
        if provider is None:
            return None

        return ai_runner.span_resolver(self._settings, provider)

    # AI のプロバイダーを 1 つだけ作って使い回す (採点スイープと映像イベントで共有)。
    # 同意していない・AI が無効なときは None。
    def _provider(self):
        if not self._use_ai_scan:
            return None
        if self._provider_cache is _UNSET:
            self._provider_cache = ai_provider.create_provider(
                self._settings, services_config.shared_auth(self._settings),
                self._tracker)
            if self._provider_cache is None:
                _logger.info("AI を使えないため採点スイープを行いません (機械採点で続けます)")

        return self._provider_cache

    # 取得時の控え (details) から配信タイトル・カテゴリーを組む (ver15 resolve1 §3.2)
    def _meta_of(self, vod_source):
        source = vod_source if isinstance(vod_source, dict) else {}
        if not source.get("game") and not source.get("title"):
            return {}

        return {"video_id": str(source.get("video_id", "") or ""),
                "title": str(source.get("title", "") or ""),
                "game": str(source.get("game", "") or ""),
                "game_id": str(source.get("game_id", "") or ""),
                "length_sec": float(source.get("vod_duration_sec", 0.0) or 0.0),
                "chapters": list(source.get("chapters") or [])}

    # モードに応じて
    # (ローカル動画パス, 正規化コメント or None, マーカー or None, 取得元の控え or None)
    # を用意する
    def _prepare_source(self):
        if self._job.get("mode") == _MODE_TWITCH:
            return self._fetch_twitch()
        # ローカル: 任意で chat json を読み込みコメント採点を有効化
        # (マーカーは VOD ID が要るため Twitch モード限定 / ver3 resolve16 §9 Q4)
        input_path = self._job["input_path"]
        comments = None
        chat_path = self._job.get("chat_path")
        if chat_path:
            comments = comment_source.load_comments(chat_path)
        return input_path, comments, None, None

    # Twitch VOD/コメントを取得する (所有判定 → download → chat json)
    def _fetch_twitch(self):
        from ..modules import ffmpeg_runner
        dl = config.download_config(self._settings)
        auth_cfg = config.auth_config(self._settings)
        work_dir = config.resolve_work_dir(self._settings)
        video_id = twitch_source.extract_video_id(self._job["url"])
        # 同梱 ffmpeg のディレクトリ (twitch-dl の VOD 結合に PATH で渡す)
        ffmpeg_dir = os.path.dirname(
            ffmpeg_runner.get_ffmpeg_exe(self._settings.get("ffmpeg", {})))

        # 所有判定 (owner_only): 自分の VOD のみ許可 (resolve17 §8-1)
        if auth_cfg["owner_only"]:
            if not (self._auth and self._auth.is_logged_in()):
                raise TwitchError(
                    tr("Twitch にログインしてください (自分のVOD判定に必要です)。"))
            if not self._auth.is_own_video(video_id):
                raise TwitchError(
                    tr("自分が所有する VOD のみ切り抜けます。"
                       "他者の VOD は実行できません。"))

        # VOD 取得。注: twitch-dl の --auth-token は Web クッキー系で Helix トークンとは別物のため、
        # ここでは付与しない (公開VODは不要)。sub-only 自VODはトークン貼付で補完 (resolve17 §4.3.0/§8-3b)。
        self.progress.emit(0.0, tr("VOD取得中…"))
        # 取得前の空き容量確認・壊れた取得物の検出・断片キャッシュの後始末を
        # download_vod 側で行うため、判断材料を渡す (resolve.md §6-3・§6-4)。
        general = self._settings.get("general", {})
        # details には取得元の控え (video_id / 実際の画質 / 全長) が入る。
        # プロジェクトへ残し、元 VOD を手放したあとの区間取り直しに使う
        # (ver9 resolve5 §4.3)。
        vod_source = {}
        input_path = twitch_source.download_vod(
            video_id, work_dir, dl["twitch_dl_path"], dl["vod_format"],
            progress_cb=lambda m: self.progress.emit(0.0, m), ffmpeg_dir=ffmpeg_dir,
            quality_fallback=dl["vod_quality_fallback"],
            ffmpeg_cfg=self._settings.get("ffmpeg", {}),
            min_free_bytes=disk.required_from_gb(general.get("min_free_space_gb", 20)),
            keep_cache_on_error=dl["keep_cache_on_error"], details=vod_source,
            # 配信カテゴリーも控える (ver15 resolve1 §3.2)。
            # 画質一覧と同じ 1 応答から読むため**追加の通信は起きない**。
            fetch_meta=config.category_config(self._settings)["enabled"])

        # コメント取得。失敗してもコメント無しで採点続行 (resolve17 §5)
        comments = None
        try:
            chat_path = twitch_source.download_chat(
                video_id, work_dir, dl["twitch_dl_path"],
                progress_cb=lambda m: self.progress.emit(0.0, m), ffmpeg_dir=ffmpeg_dir)
            comments = comment_source.load_comments(chat_path)
        except TwitchError as e:
            _logger.warning("コメント取得に失敗 (コメント無しで継続): %s", e)
            comments = None

        # ストリームマーカー取得 (ver3 resolve16)。失敗してもマーカー無しで続行する
        # (コメント取得と同じ規約)。旧トークンはスコープが無いため事前に判定する。
        markers = self._fetch_markers(video_id)
        return input_path, comments, markers, vod_source

    # VOD のストリームマーカーを取得する (取得できなければ None / ver3 resolve16 §5.6)
    def _fetch_markers(self, video_id):
        marker_cfg = config.marker_config(self._settings)
        if not marker_cfg["enabled"]:
            return None
        if not (self._auth and self._auth.is_logged_in()):
            _logger.info("未ログインのためストリームマーカーは使いません")
            return None
        if not self._auth.has_scope(MARKER_SCOPE):
            _logger.warning(
                "ストリームマーカーの権限がありません。一度ログアウトして"
                "再ログインすると使えるようになります (%s)", MARKER_SCOPE)
            return None
        self.progress.emit(0.0, tr("マーカー取得中…"))
        try:
            markers = self._auth.get_video_markers(video_id)
        except TwitchError as e:
            _logger.warning("マーカー取得に失敗 (マーカー無しで継続): %s", e)
            return None
        _logger.info("ストリームマーカー取得: %d件", len(markers))
        return markers

    def _emit(self, ratio, label):
        self.progress.emit(float(ratio), str(label))


# 準備(文字起こし)+一括レビュー+切り抜き+字幕焼き込みをワーカースレッドで実行する (R2)
class ArchiveClipWorker(QThread):
    progress = Signal(float, str)
    finished_ok = Signal(object)   # 出力パスのリスト
    failed = Signal(str)

    def __init__(self, input_path, settings, clips, result_callback=None,
                 curve=None, parent=None, points=None,
                 watermark_confirm_callback=None, vod_source=None, vod_scan=None,
                 comments=None, keeps=None, vod_meta=None):
        super().__init__(parent)
        self._input_path = input_path
        self._settings = settings
        self._clips = clips
        # 採点で読み込んだチャット (R4 / ver14 resolve1 §4.4)。渡すと配信者が
        # 読み上げた所を探し、テロップへコメント枠の候補を印として付ける。
        self._comments = comments
        # 採点で測った全長 1 パス解析 (resolve3 R5)。渡すと書き出しで測り直さない。
        self._vod_scan = vod_scan
        # 中止の要求 (resolve3 R9-5)。フラグを立てるだけで、
        # 実際の打ち切りは ffmpeg の進捗 1 行ごと・工程の境目で行われる。
        self._cancel_requested = False
        self._result_callback = result_callback
        self._curve = curve or []
        # ポイント (ver5 resolve §5.4)。未注入なら従来どおり消費も透かしも無い。
        self._points = points
        self._watermark_confirm_callback = watermark_confirm_callback
        # 取得元の控え (ver9 resolve5 §4.3)。プロジェクトへ残し、元 VOD を
        # 手放したあとに区間だけ取り直すために使う。
        self._vod_source = vod_source
        # カテゴリー規則の保護区間 (ver15 resolve1 §7.2)。渡すとその区間へ
        # 無音カットを掛けない。経路 B では既定で空 (§7.0)。
        self._keeps = keeps or []
        # 配信タイトル・カテゴリー (文字起こしの initial_prompt / §3.4)
        self._vod_meta = vod_meta or {}

    def run(self):
        try:
            # prepare(全クリップ文字起こし) → 一括結果画面(result_callback) → burn → 結合
            outputs = clip_writer.write_clips(
                self._input_path, self._settings, self._clips,
                progress_cb=self._emit, result_callback=self._result_callback,
                curve=self._curve, points=self._points,
                watermark_confirm_callback=self._watermark_confirm_callback,
                vod_source=self._vod_source, vod_scan=self._vod_scan,
                cancel_cb=self._is_cancelled, comments=self._comments,
                # 保護区間と配信カテゴリー (ver15 resolve1 §7.2 / §3.4)
                keeps=self._keeps, vod_meta=self._vod_meta)
            self.finished_ok.emit(outputs)
        except Exception as e:  # noqa: BLE001 (GUI へ集約通知)
            _logger.exception("切り抜き+焼き込みに失敗")
            self.failed.emit(format_failure_message(e))

    def _emit(self, ratio, label):
        self.progress.emit(float(ratio), str(label))

    # 中止を要求する (resolve3 R9-5)。GUI スレッドから呼ぶ。
    # スレッドを強制終了はせず、問い合わせに True を返すだけにする
    # (途中のファイルを壊さず、一時フォルダの後始末も通る)。
    def cancel(self):
        self._cancel_requested = True

    # 中止が要求されているか (write_clips が進捗 1 行ごとに呼ぶ)
    def _is_cancelled(self):
        return self._cancel_requested


# 保存済みアーカイブ用プロジェクトの再編集をワーカースレッドで実行する
# (ver3 resolve9 §5.8)。素材の復元 → 編集画面 → 書き出しまでを一気に通す。
class ArchiveResumeWorker(QThread):
    progress = Signal(float, str)
    finished_ok = Signal(object)   # 出力パスのリスト
    cancelled = Signal()
    failed = Signal(str)

    def __init__(self, project_path, settings, result_callback=None,
                 relink_callback=None, restore_path=None, parent=None, points=None,
                 watermark_confirm_callback=None):
        super().__init__(parent)
        self._project_path = project_path
        self._settings = settings
        self._result_callback = result_callback
        self._relink_callback = relink_callback
        self._restore_path = restore_path
        self._points = points
        self._watermark_confirm_callback = watermark_confirm_callback
        # 中止の要求 (resolve3 R9-5)
        self._cancel_requested = False

    def run(self):
        try:
            outputs = project_resume.run_from_archive_project(
                self._project_path, self._settings, progress_cb=self._emit,
                result_callback=self._result_callback,
                relink_callback=self._relink_callback,
                restore_path=self._restore_path, points=self._points,
                watermark_confirm_callback=self._watermark_confirm_callback,
                cancel_cb=self._is_cancelled)
            if not outputs and self._cancel_requested:
                # 中止で 0 件になった場合はキャンセルとして扱う (resolve3 R9-5)
                self.cancelled.emit()
                return
            self.finished_ok.emit(outputs)
        except PipelineCancelled:
            self.cancelled.emit()
        except Exception as e:  # noqa: BLE001 (GUI へ集約通知)
            _logger.exception("保存済みプロジェクトの再編集に失敗")
            self.failed.emit(format_failure_message(e))

    def _emit(self, ratio, label):
        self.progress.emit(float(ratio), str(label))

    # 中止を要求する (resolve3 R9-5)。GUI スレッドから呼ぶ。
    def cancel(self):
        self._cancel_requested = True

    # 中止が要求されているか (書き出しが進捗 1 行ごとに呼ぶ)
    def _is_cancelled(self):
        return self._cancel_requested


# アーカイブ切り抜き用タブ
# 経路 D (AI 編集) をワーカースレッドで実行する (docs/AiEditor/resolve1.md §11.2 / §18.1)
#
# 採点までは既存のまま。ここから先は AI がシーンと構成を決め、
# **既存コマンド経由で編集したプロジェクト**を保存する。
# 出力は保存したプロジェクトを既存の「編集の続き」経路が開いて行う (§18.1)。
class ArchiveAiWorker(QThread):
    progress = Signal(float, str)
    finished_ok = Signal(object)   # ai_runner.AiAutoResult
    cancelled = Signal()
    failed = Signal(str)

    def __init__(self, input_path, settings, analysis, comments=None, source=None,
                 vod_source=None, parent=None, meta=None, request=None):
        super().__init__(parent)
        self._input_path = input_path
        self._settings = settings
        self._analysis = analysis
        self._comments = comments
        self._source = source
        # 配信タイトル・カテゴリー (ver15 resolve1 §3.2)。
        # 採点済みの結果を渡すため、ここでは文字起こしの種としてだけ使う。
        self._meta = meta or {}
        # 利用者の指示 (ver16 resolve1 §5.2)。設定と保護規則への適用は
        # 画面側で済んでおり、ここでは文の指示を payload へ運ぶだけ。
        self._request = request
        self._vod_source = vod_source
        # 中止の要求 (resolve3 R9-5 と同じ作法)
        self._cancel_requested = False
        # 利用量の記録はこのワーカーが 1 本持つ (VOD 1 本 = 1 プロジェクト分 / §17.2)。
        # 走り終えたら必ず集計をログへ残す。これが実測の一次資料になる (§22 T1)。
        self._tracker = ai_usage_log.UsageTracker(settings)

    def run(self):
        try:
            result = ai_runner.run_ai(
                self._input_path, self._settings, self._provider(),
                analysis=self._analysis, comments=self._comments,
                source=self._source, vod_source=self._vod_source,
                progress_cb=self._emit, cancel_cb=self._is_cancelled,
                meta=self._meta, request=self._request)
            self.finished_ok.emit(result)
        except PipelineCancelled:
            self.cancelled.emit()
        except Exception as e:  # noqa: BLE001 (GUI へ集約通知)
            _logger.exception("AI の編集に失敗")
            self.failed.emit(format_failure_message(e))
        finally:
            # 中止・失敗でも残す (そこまでに使った分は実費として出ている)。
            try:
                self._tracker.log_summary()
            except Exception as e:  # noqa: BLE001 - 記録で本処理を壊さない
                _logger.debug("AI の利用量の記録に失敗しました: %s", e)

    # 認証はアプリ全体で 1 つを持ち回る (services/config §6.4)。
    # ai.enabled=false のときは create_provider が None を返し、
    # 既存の採点だけで構成する (経路 B 相当まで縮退 / §11.2)。
    def _provider(self):
        return ai_provider.create_provider(
            self._settings, services_config.shared_auth(self._settings),
            self._tracker)

    def _emit(self, ratio, label):
        self.progress.emit(float(ratio), str(label))

    def cancel(self):
        self._cancel_requested = True

    def _is_cancelled(self):
        return self._cancel_requested


class ArchiveTabWidget(QWidget):

    # 実行状態の変化を親へ通知する (ver3 resolve4 §5.7-4 / 回答 Q1)
    # タブ外へ移した設定ボタンを無効化するために使う。
    running_changed = Signal(bool)
    # 種別違いのプロジェクトが選ばれた → 親にタブを切り替えてもらう (ver3 resolve9 §3-4)
    switch_tab_requested = Signal(str, str)      # (kind, project_path)

    def __init__(self, parent=None, points=None):
        super().__init__(parent)
        # ポイント (ver5 resolve §5.4)。親から共有の実体を受け取る。
        self._points = points
        # 透かし入りでの出力の確認の橋渡し参照 (R12)
        self._watermark_bridge = None
        # 機能無効時は _build_disabled_ui() を通るため採点開始ボタンを持たない
        self.analyze_button = None
        self._settings = load_settings()
        self._enabled = bool(self._settings.get("archive", {}).get("enabled", False))
        self._analyze_worker = None
        self._clip_worker = None
        self._login_worker = None
        # この 1 回の実行だけに使う設定と、利用者の指示 (ver16 resolve1 §3.2)。
        # self._settings は**画面が持つ設定**であり、指示では書き換えない
        # (指示で変えた値が次の本へ残らないようにする。恒久保存を選んだときだけ別)。
        self._run_settings = None
        self._run_directive = None
        # 指示の判定 1 回ぶんの利用量を数える (工程ごとに別インスタンス / §9.3)
        self._request_tracker = None
        self._review_bridge = None  # テロップ編集画面の橋渡し (GC 防止のため保持)
        self._pending_input = None  # 採点対象の入力パス (採点→切り抜きで引き継ぐ)
        self._auth = None           # TwitchAuth (ログイン状態を保持)
        # 無音カット可否チェック (resolve20 §5.8)。機能無効時は UI を作らないため None。
        self.silence_cut_check = None
        # 編集の続きの行 (ver3 resolve9 §5.8)。機能無効時は作らないため None。
        self.resume_row = None
        self._resume_worker = None
        self._relink_bridge = None
        # 保存済みトークンからのログイン状態の復元 (GC 防止のため保持)
        self._restore_worker = None
        # このセッションで Twitch との疎通を確認できたか (ログインボタンの可否に使う)
        self._session_ok = False
        # 取得物の使用量表示 (機能無効時は UI を作らないため None / resolve.md §6-6)
        self.source_usage_label = None
        self.clear_sources_button = None
        if self._enabled:
            self._build_ui()
            self._init_auth()
            # 保持日数を過ぎた取得物を引き取る (docs/error/fromUser/resolve.md §6-6)。
            # 取得物は 1 本 10〜25 GB あり、従来は一度も消えなかった。
            # パイプラインの最後ではなくここで消すのは、「続きから」で
            # 同じ VOD を使い直す運用があるため。
            self._sweep_old_sources()
        else:
            self._build_disabled_ui()

    # 取得物の掃除と使用量表示の更新 (resolve.md §6-6)
    # 失敗しても画面は開く (掃除は付加機能であり、止める理由にならない)。
    def _sweep_old_sources(self):
        try:
            # ① 役目を終えた元 VOD (= プロジェクトが自己完結したもの) を片づける。
            #    「続きから編集するのに要るものはプロジェクトのフォルダに揃っている」
            #    状態を作ったうえで、元 VOD を手放す (resolve.md §6-6)。
            vod_retention.sweep_unneeded(self._settings)
            # ② 保持日数での掃除 (既定は無期限 = 何もしない)
            config.sweep_old_sources(self._settings)
        except OSError:
            _logger.warning("取得物の掃除に失敗しました (処理は続行します)")
        self._refresh_source_usage()

    # 取得物が今いくら使っているかをラベルへ出す (resolve.md §6-6)
    def _refresh_source_usage(self):
        if getattr(self, "source_usage_label", None) is None:
            return
        try:
            usage = config.source_usage(self._settings)
        except OSError:
            self.source_usage_label.setText("")
            return
        if not usage["files"]:
            self.source_usage_label.setText(tr("取得した配信データはありません"))
            self.clear_sources_button.setEnabled(False)
            return
        self.source_usage_label.setText(
            tr("取得した配信データ: {size} / {count} 件",
               size=disk.human(usage["bytes"]), count=usage["files"]))
        self.clear_sources_button.setEnabled(True)

    # 取得した配信データをまとめて削除する (resolve.md §6-6)
    # 利用者が自分で回収できる唯一の手段になるため、必ず確認してから消す。
    def _on_clear_sources(self):
        usage = config.source_usage(self._settings)
        if not usage["files"]:
            return
        answer = QMessageBox.question(
            self, tr("取得した配信データの削除"),
            tr("取得した配信データ {count} 件 ({size}) をゴミ箱へ送ります。\n"
               "元の配信は Twitch に残るため、必要になれば取得し直せます。\n"
               "よろしいですか?",
               count=usage["files"], size=disk.human(usage["bytes"])),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        # 完全削除ではなくゴミ箱へ送る (ver3 resolve9 §3-7 と同方針)。
        # 取得に何時間もかかる素材のため、取り消せる形で消す。
        sizes = {path: self._size_or_zero(path) for path in usage["paths"]}
        result = trash.send_to_trash(usage["paths"])
        freed = sum(sizes.get(path, 0) for path in result["trashed"])
        for item in result["failed"]:
            _logger.warning("取得物をゴミ箱へ送れませんでした: %s (%s)",
                            item["path"], item["reason"])
        _logger.info("取得物をゴミ箱へ送りました (%s 回収)", disk.human(freed))
        if result["failed"]:
            QMessageBox.warning(
                self, tr("一部を削除できませんでした"),
                tr("{size} を回収しましたが、{count} 件は削除できませんでした。",
                   size=disk.human(freed), count=len(result["failed"])))
        else:
            QMessageBox.information(
                self, tr("削除しました"),
                tr("{size} の空き容量を回収しました (ゴミ箱に入っています)。",
                   size=disk.human(freed)))
        self._refresh_source_usage()

    @staticmethod
    def _size_or_zero(path):
        try:
            return os.path.getsize(path)
        except OSError:
            return 0

    # アイコンをテーマの色で描き直す (ver3 resolve4 §5.10-3)
    # QPixmap へ焼き込むため、OS の明暗が切り替わったら作り直す必要がある。
    # 機能無効時は採点開始ボタンが存在しないため何もしない。
    def refresh_theme(self):
        if self.analyze_button is not None:
            theme.refresh_primary_action_icon(self.analyze_button, theme.RUN_GLYPH)

    # 文言を現在の言語へ貼り替える (ver8 resolve §5)。
    # 機能無効時 (archive.enabled=false) は部品が無いため何もしない。
    # ログイン状態・VOD 一覧・進捗は通信や実行の結果で決まるため触らず、
    # 画面に固定で出している文言だけを入れ替える。
    def retranslate(self):
        if not self._enabled:
            return
        self.description_label.setText(tr(
            "動画を採点し、上位の見どころを切り抜いて字幕を焼き込みます。\n"
            "入力はローカル動画、または Twitch VOD "
            "(ログインして自分のアーカイブを自動取得) が選べます。"
        ))
        self.mode_caption.setText(tr("入力ソース:"))
        self.mode_combo.setItemText(0, tr("ローカル動画"))
        self.input_edit.setPlaceholderText(
            tr("採点する動画ファイルを選択、または「参照...」"))
        self.browse_button.setText(tr("参照..."))
        self.chat_edit.setPlaceholderText(
            tr("(任意) コメントJSONを指定するとコメント採点が有効に"))
        self.chat_browse_button.setText(tr("参照..."))
        self.login_button.setText(tr("Twitch ログイン"))
        self.silence_cut_check.setText(tr("無音カット"))
        self.silence_cut_check.setToolTip(tr(
            "各クリップから無音区間を除去します。"
            "外すと切り抜き区間をそのまま使用します。"
        ))
        self.analyze_button.setToolTip(tr("採点開始"))
        self.resume_row.retranslate()
        # ログインボタンのツールチップは状態で文言が変わるため専用の経路へ任せる
        self._refresh_login_button()
        if not self._spinner_timer.isActive():
            self._spinner_message = tr("待機中")
            self.status_label.setText(tr("待機中"))

    # 無効時 (archive.enabled=false) は準備中表示にする
    def _build_disabled_ui(self):
        root = QVBoxLayout(self)
        root.addStretch(1)
        note = QLabel(tr("アーカイブ切り抜きは無効です (設定で有効化してください)。"))
        note.setAlignment(Qt.AlignCenter)
        theme.mark_note(note)
        root.addWidget(note)
        root.addStretch(1)

    # 機能 UI を構築する
    def _build_ui(self):
        root = QVBoxLayout(self)

        self.description_label = QLabel(tr(
            "動画を採点し、上位の見どころを切り抜いて字幕を焼き込みます。\n"
            "入力はローカル動画、または Twitch VOD "
            "(ログインして自分のアーカイブを自動取得) が選べます。"
        ))
        root.addWidget(self.description_label)

        # 入力モード選択 (ローカル / Twitch)
        mode_row = QHBoxLayout()
        self.mode_caption = QLabel(tr("入力ソース:"))
        mode_row.addWidget(self.mode_caption)
        self.mode_combo = QComboBox()
        self.mode_combo.addItem(tr("ローカル動画"), _MODE_LOCAL)
        self.mode_combo.addItem("Twitch VOD", _MODE_TWITCH)
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        mode_row.addWidget(self.mode_combo)
        mode_row.addStretch(1)
        root.addLayout(mode_row)

        # --- ローカル入力グループ ---
        self.local_group = QWidget()
        local_layout = QVBoxLayout(self.local_group)
        local_layout.setContentsMargins(0, 0, 0, 0)
        input_row = QHBoxLayout()
        self.input_edit = QLineEdit()
        self.input_edit.setPlaceholderText(
            tr("採点する動画ファイルを選択、または「参照...」"))
        input_row.addWidget(self.input_edit)
        self.browse_button = QPushButton(tr("参照..."))
        self.browse_button.clicked.connect(self._on_browse)
        input_row.addWidget(self.browse_button)
        local_layout.addLayout(input_row)
        # 任意: ローカル chat json (コメント採点を Twitch 未連携でも試せる)
        chat_row = QHBoxLayout()
        self.chat_edit = QLineEdit()
        self.chat_edit.setPlaceholderText(
            tr("(任意) コメントJSONを指定するとコメント採点が有効に"))
        chat_row.addWidget(self.chat_edit)
        self.chat_browse_button = QPushButton(tr("参照..."))
        self.chat_browse_button.clicked.connect(self._on_browse_chat)
        chat_row.addWidget(self.chat_browse_button)
        local_layout.addLayout(chat_row)
        root.addWidget(self.local_group)

        # --- Twitch 入力グループ ---
        self.twitch_group = QWidget()
        twitch_layout = QVBoxLayout(self.twitch_group)
        twitch_layout.setContentsMargins(0, 0, 0, 0)
        login_row = QHBoxLayout()
        self.login_button = QPushButton(tr("Twitch ログイン"))
        self.login_button.clicked.connect(self._on_login)
        self._refresh_login_button()
        login_row.addWidget(self.login_button)
        self.login_status = QLabel(tr("未ログイン"))
        login_row.addWidget(self.login_status)
        login_row.addStretch(1)
        twitch_layout.addLayout(login_row)
        # 自分の VOD 一覧 (ログイン後に populate。選択で URL 自動入力)
        self.vod_combo = QComboBox()
        self.vod_combo.addItem(tr("(ログイン後に自分のVODを選択)"), "")
        self.vod_combo.currentIndexChanged.connect(self._on_vod_selected)
        twitch_layout.addWidget(self.vod_combo)
        # VOD URL 入力
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("https://www.twitch.tv/videos/xxxxxxxxx")
        twitch_layout.addWidget(self.url_edit)
        root.addWidget(self.twitch_group)

        # 実行オプション: 無音カットの可否 (resolve20 §5.8 / R7)
        # 初期値は setting.json (archive.clip_pipeline.silence_cut) に従う。
        option_row = QHBoxLayout()
        self.silence_cut_check = QCheckBox(tr("無音カット"))
        self.silence_cut_check.setToolTip(tr(
            "各クリップから無音区間を除去します。"
            "外すと切り抜き区間をそのまま使用します。"
        ))
        self.silence_cut_check.setChecked(self._silence_cut_default())
        option_row.addWidget(self.silence_cut_check)
        option_row.addStretch(1)
        root.addLayout(option_row)

        # 採点開始 (このタブの主要動作 / resolve3 §5.2-2)。
        # クリップ用タブの「実行」と同じ再生アイコン・同じ幅・同じ左寄せに揃える
        # (ver3 resolve4 M2 / 回答 Q3)。用途はツールチップで示す。
        button_row = QHBoxLayout()
        self.analyze_button = QPushButton()
        self.analyze_button.clicked.connect(self._on_analyze)
        theme.setup_primary_action_button(
            self.analyze_button, theme.RUN_GLYPH, tr("採点開始"))
        button_row.addWidget(self.analyze_button)
        # 中止 (resolve3 R9-5)。書き出しは数十分かかるため、やめる手段を必ず置く。
        # 処理を破壊的に止める動作のため輪郭ボタンにする (resolve3 §5.2-2/3 の規約)。
        self.cancel_button = QPushButton(tr("中止"))
        self.cancel_button.clicked.connect(self._on_cancel)
        self.cancel_button.setEnabled(False)
        button_row.addWidget(self.cancel_button)
        button_row.addStretch(1)
        root.addLayout(button_row)

        # 編集の続き (保存済みアーカイブ用プロジェクトの再編集 / ver3 resolve9 §5.8)
        # 採点・切り出し・文字起こしを飛ばし、保存した編集の続きから書き出す。
        self.resume_row = ProjectResumeRow(project_io.KIND_ARCHIVE, self._settings)
        self.resume_row.resume_requested.connect(self._start_resume)
        self.resume_row.library_requested.connect(self._open_library)
        self.resume_row.wrong_kind_selected.connect(
            lambda path, kind: self.switch_tab_requested.emit(kind, path))
        root.addWidget(self.resume_row)

        # 取得した配信データの使用量と回収手段 (docs/error/fromUser/resolve.md §6-6)
        #
        # 取得物は 1 本 10〜25 GB あり、従来は削除する手段がどこにも無かった。
        # 「今いくら使っているか」を見せ、その場で回収できるようにする。
        usage_row = QHBoxLayout()
        self.source_usage_label = QLabel("")
        usage_row.addWidget(self.source_usage_label)
        usage_row.addStretch(1)
        self.clear_sources_button = QPushButton(tr("取得データを削除"))
        self.clear_sources_button.clicked.connect(self._on_clear_sources)
        usage_row.addWidget(self.clear_sources_button)
        root.addLayout(usage_row)

        # 進捗 + ステータス
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        root.addWidget(self.progress_bar)
        self.status_label = QLabel(tr("待機中"))
        root.addWidget(self.status_label)

        # 稼働スピナー
        self._spinner_index = 0
        self._spinner_message = tr("待機中")
        self._spinner_timer = QTimer(self)
        self._spinner_timer.setInterval(_SPINNER_INTERVAL_MS)
        self._spinner_timer.timeout.connect(self._tick_spinner)

        # チュートリアルが指し示す部品を名前で登録する (ver15 resolve §3.1 / S2)。
        # 登録するだけで見た目も挙動も変わらない。
        # 無効時 (_build_disabled_ui) は何も登録しないため、章はまるごと飛ばされる。
        tutorial_registry.register_targets({
            "archive.mode_combo": self.mode_combo,
            "archive.input_edit": self.input_edit,
            "archive.browse_button": self.browse_button,
            "archive.chat_browse_button": self.chat_browse_button,
            "archive.login_button": self.login_button,
            "archive.vod_combo": self.vod_combo,
            "archive.silence_cut_check": self.silence_cut_check,
            "archive.analyze_button": self.analyze_button,
            "archive.resume_row": self.resume_row,
            "archive.clear_sources_button": self.clear_sources_button,
            "archive.progress_bar": self.progress_bar,
            "archive.status_label": self.status_label,
        })

        # 初期モード反映 (既定はローカル)
        self._on_mode_changed()

    # 無音カットチェックの初期値を設定から取得する (resolve20 §5.8)
    # 参照先は既存キー archive.clip_pipeline.silence_cut (既定 True)。新規キーは追加しない。
    def _silence_cut_default(self):
        clip_pipe = self._settings.get("archive", {}).get("clip_pipeline", {})
        return bool(clip_pipe.get("silence_cut", True))

    # チェック状態を「その実行の設定」へ反映する (resolve20 §5.8 / §10-10)
    # setting.json へは書き戻さない (初期値は毎回設定から復元する)。
    def _apply_silence_cut_option(self):
        if self.silence_cut_check is None:
            return
        enabled = bool(self.silence_cut_check.isChecked())
        clip_pipe = self._settings.setdefault("archive", {}).setdefault("clip_pipeline", {})
        clip_pipe["silence_cut"] = enabled
        _logger.info("無音カット: %s (アーカイブタブの選択)", "ON" if enabled else "OFF")

    # 設定から TwitchAuth を用意する (保存済みトークンがあればログイン状態を復元)
    def _init_auth(self):
        self._build_auth()
        self._restore_session()

    # 設定から TwitchAuth を作り直す (復元は行わない)。
    # ログイン直前にも呼ぶため、ここで問い合わせを始めないこと。
    def _build_auth(self):
        # 作り直した直後は未確認に戻す (接続先や client_id が変わっている可能性がある)
        self._session_ok = False
        auth_cfg = config.auth_config(self._settings)
        self._auth = TwitchAuth(
            client_id=auth_cfg["client_id"],
            client_secret=auth_cfg["client_secret"],
            redirect_port=auth_cfg["redirect_port"],
            token_path=config.twitch_token_path(self._settings),
            # ストリームマーカー取得に user:read:broadcast が要る (ver3 resolve16 §5.7)。
            # 保存済みトークンはスコープ無しのため、再ログインで初めて有効になる。
            scopes=auth_cfg["scopes"],
        )

    # 保存済みトークンでログイン状態を復元する (タブを開いたときだけ)
    def _restore_session(self):
        if not self._auth.is_logged_in():
            self._refresh_login_button()
            return

        # 保存済みトークンでログイン状態を復元する。
        # 自 VOD 一覧もここで埋める。埋めないとプルダウンが「(ログイン後に…)」のままで、
        # ログイン済みなのに毎回ログインし直すことになる。
        if self._restore_worker is not None and self._restore_worker.isRunning():
            return

        self.login_status.setText(tr("ログイン状態を確認中…"))
        # 確認中に押されると二重にログインしてしまうため、ここでも押せなくする
        self._refresh_login_button(checking=True)
        self._restore_worker = TwitchRestoreWorker(self._auth, parent=self)
        self._restore_worker.finished_ok.connect(self._on_restored)
        self._restore_worker.failed.connect(self._on_restore_failed)
        # 起動直後に閉じられたとき、走ったままのスレッドを破棄すると Qt が異常終了する。
        # 終了時に少しだけ待ち合わせる (回線断でも問い合わせは 20 秒で必ず終わる)。
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._wait_restore)
        self._restore_worker.start()

    # 復元の問い合わせが走っていれば終わるまで待つ (終了時の後始末)
    def _wait_restore(self):
        worker = self._restore_worker
        if worker is not None and worker.isRunning():
            worker.wait(3000)

    # 復元できた: ログイン表示にして自 VOD 一覧を入れる
    def _on_restored(self, me, videos):
        self._session_ok = True
        self._set_logged_in(me)
        self._fill_own_vods(videos)
        # セッションが生きているのでログインボタンは押せないままにする
        self._refresh_login_button()

    # 復元できなかった: 未ログイン表示にする。
    # トークンが失効していれば TwitchAuth 側で破棄済み (401)。回線断なら保存されたまま残り、
    # 次回の起動でまた試す。
    def _on_restore_failed(self, message):
        _logger.info("Twitch のログイン状態を復元できませんでした: %s", message)
        self._session_ok = False
        self.login_status.setText(tr("未ログイン"))
        self._refresh_login_button()

    def _current_mode(self):
        return self.mode_combo.currentData() if hasattr(self, "mode_combo") else _MODE_LOCAL

    def _on_mode_changed(self, *args):
        is_twitch = self._current_mode() == _MODE_TWITCH
        self.local_group.setVisible(not is_twitch)
        self.twitch_group.setVisible(is_twitch)

    def _tick_spinner(self):
        frame = _SPINNER_FRAMES[self._spinner_index % len(_SPINNER_FRAMES)]
        self._spinner_index += 1
        self.status_label.setText(f"{frame} {self._spinner_message}")

    def _on_browse(self):
        start_dir = self._settings.get("general", {}).get("video_directory", "")
        path, _ = QFileDialog.getOpenFileName(
            self, tr("採点する動画を選択"), start_dir, tr(_VIDEO_FILE_FILTER))
        if path:
            self.input_edit.setText(path)

    def _on_browse_chat(self):
        start_dir = self._settings.get("general", {}).get("video_directory", "")
        path, _ = QFileDialog.getOpenFileName(
            self, tr("コメントJSONを選択"), start_dir, tr(_CHAT_FILE_FILTER))
        if path:
            self.chat_edit.setText(path)

    # ---- Twitch ログイン --------------------------------------------------
    # ログインボタンの可否をログイン状態から決め直す。
    #
    # セッションが生きているあいだは**押せないようにする**。押せると、ログイン済みでも
    # 毎回押してしまい、そのたびに Twitch の許可画面が出るため。
    # ただしストリームマーカーの権限が無い古いトークンのときは、再ログインが唯一の
    # 直し方なので押せるままにする (ver3 resolve16 §5.6)。
    def _refresh_login_button(self, checking=False):
        # 機能無効時 (_build_disabled_ui) はボタン自体が無い
        if getattr(self, "login_button", None) is None:
            return

        if checking:
            self.login_button.setEnabled(False)
            self.login_button.setToolTip(tr("ログイン状態を確認しています…"))
            return

        # 「このセッションで疎通を確認できた」ときだけ押せなくする。
        # 回線断で確認できなかった場合はトークンが残っていても押せるままにする
        # (押す以外に直す手段が無くなるため)。
        alive = bool(self._session_ok and self._auth is not None
                     and self._auth.is_logged_in())
        has_marker = bool(alive and self._auth.has_scope(MARKER_SCOPE))
        self.login_button.setEnabled(not (alive and has_marker))
        if alive and has_marker:
            self.login_button.setToolTip(
                tr("ログイン済みです。ログインし直す必要はありません。"))
        elif alive:
            self.login_button.setToolTip(
                tr("再ログインすると、ストリームマーカーを採点に使えるようになります。"))
        else:
            self.login_button.setToolTip("")

    def _on_login(self):
        self._settings = load_settings()  # 最新の設定(client_id 等)を反映
        auth_cfg = config.auth_config(self._settings)
        if not auth_cfg["client_id"]:
            QMessageBox.warning(
                self, tr("設定が必要"),
                tr("Twitch の Client-ID が未設定です。\n"
                   "dev.twitch.tv でアプリを登録し、setting.json の "
                   "archive.auth.client_id に\n"
                   "設定してください (Client-Secret は不要です)。\n"
                   "リダイレクトURL には http://localhost:{port} を登録します。",
                   port=auth_cfg["redirect_port"]))
            return
        # ログイン前に最新設定で auth を作り直す (復元は走らせない)
        self._build_auth()
        self.login_status.setText(tr("ブラウザで認可してください…"))
        self.login_button.setEnabled(False)
        self._login_worker = TwitchLoginWorker(self._auth, parent=self)
        self._login_worker.finished_ok.connect(self._on_login_ok)
        self._login_worker.failed.connect(self._on_login_failed)
        self._login_worker.start()

    def _on_login_ok(self, me):
        self._session_ok = True
        self._set_logged_in(me)
        self._populate_own_vods()
        self._refresh_login_button()

    def _on_login_failed(self, message):
        self._session_ok = False
        self._refresh_login_button()
        self.login_status.setText(tr("ログイン失敗"))
        QMessageBox.critical(
            self, tr("ログイン失敗"),
            tr("Twitch ログインに失敗しました。\n{message}", message=message))

    def _set_logged_in(self, me):
        name = (me or {}).get("display_name") or (me or {}).get("login") or "?"
        # 旧トークンはスコープが空でストリームマーカーを取れない (ver3 resolve16 §5.6)。
        # ログアウトはさせず、再ログインで直せることを表示とヒントで伝える。
        has_marker = bool(self._auth and self._auth.has_scope(MARKER_SCOPE))
        suffix = "" if has_marker else tr("（マーカー未許可）")
        self.login_status.setText(
            tr("ログイン中: {name}{suffix}", name=name, suffix=suffix))
        self.login_status.setToolTip(
            "" if has_marker
            else tr("一度ログアウトして再ログインすると、"
                    "ストリームマーカーを採点に使えます。"))

    def _populate_own_vods(self):
        try:
            videos = self._auth.list_own_videos(first=20)
        except Exception as e:  # noqa: BLE001 (一覧取得失敗は致命でない)
            _logger.warning("自VOD一覧の取得に失敗: %s", e)
            return
        self._fill_own_vods(videos)

    # 取得済みの一覧をプルダウンへ入れる (ログイン直後と復元時で共有する)
    def _fill_own_vods(self, videos):
        if not videos:
            return
        self.vod_combo.blockSignals(True)
        self.vod_combo.clear()
        self.vod_combo.addItem(tr("(自分のVODを選択)"), "")
        for v in videos:
            label = f"{v.get('created_at', '')[:10]}  {v.get('title', '')}".strip()
            self.vod_combo.addItem(label or v.get("url", ""), v.get("url", ""))
        self.vod_combo.blockSignals(False)

    def _on_vod_selected(self, *args):
        url = self.vod_combo.currentData()
        if url:
            self.url_edit.setText(url)

    # ---- 採点開始 --------------------------------------------------------
    def _on_analyze(self):
        self._settings = load_settings()  # 最新化
        # 無音カット可否 (チェックボックス) を当該実行の設定へ反映する (resolve20 §5.8)
        self._apply_silence_cut_option()
        mode = self._current_mode()

        if mode == _MODE_TWITCH:
            url = self.url_edit.text().strip()
            if not url:
                QMessageBox.warning(self, tr("入力エラー"),
                                    tr("Twitch VOD の URL を入力してください。"))
                return
            job = {"mode": _MODE_TWITCH, "url": url}
            self._spinner_message = tr("VOD取得中…")
        else:
            input_path = self.input_edit.text().strip()
            if not input_path or not os.path.exists(input_path):
                QMessageBox.warning(self, tr("入力エラー"),
                                    tr("存在する動画ファイルを指定してください。"))
                return
            chat_path = self.chat_edit.text().strip() or None
            if chat_path and not os.path.exists(chat_path):
                QMessageBox.warning(self, tr("入力エラー"),
                                    tr("指定したコメントJSONが見つかりません。"))
                return
            job = {"mode": _MODE_LOCAL, "input_path": input_path, "chat_path": chat_path}
            self._pending_input = input_path
            self._spinner_message = tr("採点準備中…")

        # AI の採点スイープ (①') を回すか決める (resolve3.md §3.4)。
        # ダイアログは **GUI スレッドのここで**出す (ワーカーからは出さない)。
        # 同意しなければスイープを使わず、方式 A のまま採点を続ける (止めない)。
        use_ai_scan = False
        if ai_config.is_enabled(self._settings) and self._ai_scan_enabled():
            use_ai_scan = self._ensure_ai_consent()

        # 利用者の指示 (ver16 resolve1 §3.2)。**ここで聞かないと間に合わない**
        # (保護区間は採点中に作られ、尺と出力先は候補の積み上げに効く)。
        # 空で OK / Esc は指示なしで続行。on_error=stop のときだけ実行しない。
        if not self._ask_ai_request():
            return

        self._analyze_worker = ArchiveAnalyzeWorker(
            job, self._active_settings(), auth=self._auth, use_ai_scan=use_ai_scan,
            parent=self,
            # 利用者が名指しした区間 (形 D / ver17 resolve1 §4.1)。
            # 採点が始まる前に決まっているため、ここで渡せる。
            request_spans=(self._run_directive.spans
                           if self._run_directive is not None else None))
        self._analyze_worker.progress.connect(self._on_progress)
        self._analyze_worker.finished_ok.connect(self._on_analyze_done)
        self._analyze_worker.failed.connect(self._on_failed)

        self._set_running(True)
        self._analyze_worker.start()

    # 採点完了 → 全クリップ準備(文字起こし) → 1つの結果画面で一括編集 → 完了で切り抜き (R2)
    def _on_analyze_done(self, payload):
        self._set_running(False)
        result = payload.get("result", {}) if isinstance(payload, dict) else {}
        # twitch モードで取得したローカル実体パスを以降の切り抜きに使う
        self._pending_input = payload.get("input_path") if isinstance(payload, dict) else self._pending_input
        clips = result.get("clips", []) if isinstance(result, dict) else []
        curve = result.get("curve", []) if isinstance(result, dict) else []
        if not clips:
            QMessageBox.information(self, tr("採点結果"),
                                    tr("切り抜き候補が見つかりませんでした。"))
            self.status_label.setText(tr("候補なし"))
            return

        # 書き出し対象の尺と想定時間を見せる (resolve3 R13)。
        # 対象の尺は top_n x window_sec で固定され VOD の長さに依存しないため、
        # セクション数だけでは「何分ぶん書き出すのか」が分からなかった。
        total_sec = sum(max(float(c.get("end", 0)) - float(c.get("start", 0)), 0.0)
                        for c in clips)
        estimate_sec = config.estimate_export_sec(self._active_settings(), total_sec,
                                                  len(clips))
        self.status_label.setText(
            tr("{n} セクション / 合計 {length} / 想定 約 {estimate}",
               n=len(clips), length=_fmt_minutes(total_sec),
               estimate=_fmt_minutes(estimate_sec)))
        _logger.info("書き出し対象: %d セクション / 合計 %.0fs / 想定 %.0fs (R13)",
                     len(clips), total_sec, estimate_sec)

        # 経路 D: AI が有効なときは AI にシーンと構成を決めさせる (§18.1)。
        # 画面の流れは変えない (この後、既存の編集画面が開く)。
        # 同意が無ければ AI は使わず、そのまま従来の経路へ落ちる (§5.5)。
        if ai_config.is_enabled(self._active_settings()) and self._ensure_ai_consent():
            self._start_ai(payload, result)
            return

        # 追加フォント(settings/fonts)を Qt へ登録し編集画面の一覧へ反映する (resolve16 §4.2)
        register_fonts_in_dir(resolve_fonts_dir(self._active_settings()))
        subtitle_cfg = self._active_settings().get("subtitle", {})

        # 一括結果画面 (採点グラフ+字幕編集+プレビュー) をメインスレッドで開く橋渡し (R2)。
        self._review_bridge = ArchiveResultBridge(
            parent_window=self,
            settings=self._active_settings(),
            source_path=self._pending_input,
            default_font=subtitle_cfg.get("font_family", ""),
            default_size=subtitle_cfg.get("font_size", None),
            font_families=list(QFontDatabase.families()),
            theme_placeholder=tr(_THEME_PLACEHOLDER),
            # Timeline 編集画面のプレビュー一時ファイル置き場 (ver3 resolve5)
            work_dir=config.resolve_work_dir(self._active_settings()),
        )

        # 準備+一括編集+切り抜き+焼き込み+結合を開始
        self._watermark_bridge = WatermarkConfirmBridge(parent_window=self)
        self._clip_worker = ArchiveClipWorker(
            self._pending_input, self._active_settings(), clips,
            result_callback=self._review_bridge, curve=curve, parent=self,
            points=self._points, watermark_confirm_callback=self._watermark_bridge,
            vod_source=(payload.get("vod_source")
                        if isinstance(payload, dict) else None),
            # 採点で測った全長 1 パス解析を書き出しへ引き継ぐ (resolve3 R5)
            vod_scan=result.get("audio_scan") if isinstance(result, dict) else None,
            # 読み上げコメントの判定にチャットを引き継ぐ (R4 / ver14 resolve1 §4.4)
            comments=(payload.get("comments")
                      if isinstance(payload, dict) else None),
            # カテゴリー規則の保護区間 (ver15 resolve1 §7.2)。
            # 既定 (apply_to="ai_scan") では経路 B は空で返るため従来と同一。
            keeps=result.get("keeps") if isinstance(result, dict) else None,
            # 配信タイトル・カテゴリー (文字起こしの initial_prompt / §3.4)
            vod_meta=(payload.get("meta") if isinstance(payload, dict) else None))
        self._clip_worker.progress.connect(self._on_progress)
        self._clip_worker.finished_ok.connect(self._on_clip_done)
        self._clip_worker.failed.connect(self._on_failed)
        self._spinner_message = tr("文字起こし中…")
        self._set_running(True)
        self._clip_worker.start()

    # 中止ボタン (resolve3 R9-5)
    #
    # ワーカーへフラグを立てるだけにする。スレッドを強制終了すると書きかけの
    # ファイルや一時フォルダが残るため、工程の境目と ffmpeg の進捗 1 行ごとに
    # ワーカー側が自分で止まるのを待つ。
    # AI を使う前の同意 (§5.5 / §13.4)
    #
    # 初回 (と文面が新しくなったとき) に 1 度だけ尋ねる。同意しなければ AI を使わず、
    # **従来どおりの切り抜きで続行する** (機能ごと止めない)。
    # この 1 回の実行に使う設定 (ver16 resolve1 §3.2)。
    #
    # 利用者の指示で値を変えた実行では**その実行だけのコピー**を返す。
    # 指示が無ければ画面が持つ設定をそのまま返す (従来と完全に同一)。
    def _active_settings(self):
        return self._run_settings if self._run_settings is not None else self._settings

    # 実行前に利用者の指示を聞く (ver16 resolve1 §3)。
    #
    # 戻り値: 実行を続けるか (False = 始めない)。
    # 指示があれば実行用の設定コピーを作り、恒久保存を選ばれていれば保存する。
    # AI が無効・同意なし・プロバイダーが無いときは何もしない (ダイアログも出ない)。
    def _ask_ai_request(self):
        self._run_settings = None
        self._run_directive = None
        if not ai_config.is_enabled(self._settings):
            return True
        if ai_consent.needs_consent(self._settings):
            return True            # 同意していない = AI を使わないため聞かない
        provider = self._request_provider()
        if provider is None:
            return True            # 判定できないので聞かない (§9.2)

        directive, stopped = ask_user_request(
            self, self._settings, provider,
            context={"targets": list(
                ai_config.ai_config(self._settings)["plan"]["targets"])})
        if stopped:
            _logger.info("利用者の指示を判定できなかったため実行しません")

            return False
        if directive is None:
            return True            # 指示なし = 従来の AI 編集

        self._run_directive = directive
        self._run_settings = directive.apply(self._settings)
        # 恒久保存を選ばれたときだけ、画面が持つ設定へも当てて保存する (§6.3)。
        # **鍵を 1 つずつ**当てる (節ごとの代入はしない)。
        applied = ai_user_request.persist_into(self._settings, directive)
        if applied:
            try:
                save_settings(self._settings)
            except OSError as e:
                _logger.warning("設定を保存できませんでした: %s", e)

        return True

    # 判定に使うプロバイダー (利用量はこの画面のトラッカーで数える / §9.3)
    def _request_provider(self):
        if self._request_tracker is None:
            self._request_tracker = ai_usage_log.UsageTracker(self._settings)

        return ai_provider.create_provider(
            self._settings, services_config.shared_auth(self._settings),
            self._request_tracker)

    # 同意は setting.json へ残す (ai.consent.accepted_version)。
    def _ensure_ai_consent(self):
        if not ai_consent.needs_consent(self._settings):
            return True
        answer = QMessageBox.question(
            self, ai_consent.title(), ai_consent.text(self._settings),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            _logger.info("AI の利用に同意されなかったため従来の経路で続行します")
            self.status_label.setText(tr("AI を使わずに切り抜きます"))

            return False
        ai_consent.accept(self._settings)
        try:
            save_settings(self._settings)
        except Exception as e:  # noqa: BLE001 (保存できなくても今回は使える)
            _logger.warning("同意を保存できませんでした (次回また尋ねます): %s", e)

        return True

    # 採点スイープ (①') が設定で有効か (ai.scan.enabled / resolve3.md §3.4)。
    # 鍵が無い古い設定では ai/config.py の既定と同じく有効として扱う。
    def _ai_scan_enabled(self):
        scan = ai_config.ai_config(self._settings)["scan"]

        return bool(scan.get("enabled", True))

    # ===== 経路 D (AI 編集 / §18.1) =====

    def _start_ai(self, payload, result):
        # 指示の区間の確認 (ver17 resolve1 §4.6 / §8)。
        # 見つからない語・尺の超過・ほぼ全部が固定のときだけ 1 枚出す。
        # やめる を選ばれたら AI 編集へ進まない (採点結果は残る)。
        if not self._confirm_fixed(result):
            self.status_label.setText(tr("AI の編集を始めませんでした"))

            return
        register_fonts_in_dir(resolve_fonts_dir(self._active_settings()))
        vod_source = payload.get("vod_source") if isinstance(payload, dict) else None
        meta = payload.get("meta") if isinstance(payload, dict) else None
        meta = meta if isinstance(meta, dict) else {}
        # 配信タイトル・カテゴリーを AI へ渡す (ver15 resolve1 §3.2)。
        # ここが空だと prompts の source.game も空のままになる (従来の状態)。
        source = {"video_id": str((vod_source or {}).get("video_id", "") or ""),
                  "title": str(meta.get("title", "") or ""),
                  "game": str(meta.get("game", "") or "")}
        self._ai_worker = ArchiveAiWorker(
            self._pending_input, self._active_settings(), result,
            comments=payload.get("comments") if isinstance(payload, dict) else None,
            source=source, vod_source=vod_source, meta=meta, parent=self,
            # 利用者の指示 (ver16 resolve1 §5.2)。文の指示を構成へ運ぶ
            request=self._run_directive)
        self._ai_worker.progress.connect(self._on_progress)
        self._ai_worker.finished_ok.connect(self._on_ai_done)
        self._ai_worker.cancelled.connect(self._on_resume_cancelled)
        self._ai_worker.failed.connect(self._on_failed)
        self._spinner_message = tr("AI が編集しています…")
        self._set_running(True)
        self._ai_worker.start()

    # 指示の区間を実行前に確認する (ver17 resolve1 §4.6 / §8.3)。
    #
    # **何も当たらなければダイアログは出ない** (黙って進む)。出すのは 3 つだけ:
    #   ① 名前が見つからなかった      → 続ける / やめる
    #   ② 固定の合計が完成尺の上限超え → 上限を上げる / 尺内に収める / やめる
    #   ③ 固定が全長のほとんど         → 続ける / やめる
    # 戻り値: AI 編集へ進むか。
    def _confirm_fixed(self, result):
        if not isinstance(result, dict):
            return True
        cfg = ai_config.ai_config(self._active_settings())["request"].get("spans") or {}
        if not cfg.get("enabled", True) or not cfg.get("confirm", True):
            return True
        fixed = list(result.get("fixed") or [])
        missing = list(result.get("fixed_missing") or [])
        # 「残す」と言ったのに区間が 1 つも立たなかった実行 (ver18 resolve1 §3.2)。
        # ver17 はここを黙って通していたため、受付が文や設定へ寄せたことに
        # 利用者が気付けないまま長い工程が回った (2026-12-05 / 12-07)。
        if not fixed and not missing:
            if not self._warn_no_span(result):
                return False

            return True
        fixed_sec = sum(max(float(item.get("end", 0.0)) - float(item.get("start", 0.0)),
                            0.0) for item in fixed)
        duration = float(result.get("duration") or 0.0)

        # ① 見つからなかった語
        if missing and str(cfg.get("on_not_found", "ask")) != "ignore":
            if str(cfg.get("on_not_found", "ask")) == "stop":
                return False
            names = "・".join(str(item.get("value", "")) for item in missing)
            labels = [str(piece.get("label", "")) for piece in
                      (result.get("segments") or []) if piece.get("label")]
            text = tr("指示のうち次が見つかりませんでした: {names}", names=names)
            if labels:
                text += "\n" + tr("この配信にあった場面: {labels}",
                                   labels=" / ".join(labels[:12]))
            text += "\n\n" + tr("見つかった区間だけで編集を続けますか？")
            if QMessageBox.question(
                    self, tr("指示の確認"), text,
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.Yes) != QMessageBox.Yes:
                return False

        if not fixed:
            return True

        # ② 完成尺の上限を超える (§8.2 の A と C。B = 分けて出すのは未対応)
        if not self._confirm_fixed_length(fixed_sec, cfg, result):
            return False

        # ③ ほぼ全部を残す指示
        ratio_limit = float(cfg.get("max_fixed_ratio", 0.8) or 0.0)
        if duration > 0 and ratio_limit > 0 and fixed_sec > duration * ratio_limit:
            if QMessageBox.question(
                    self, tr("指示の確認"),
                    tr("指示の区間は {length} で、配信のほぼ全部です。続けますか？",
                       length=_fmt_minutes(fixed_sec)),
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.Yes) != QMessageBox.Yes:
                return False

        return True

    # 「残す」と言ったのに区間が 0 件のときの注意 (ver18 resolve1 §3.2)。
    #
    # **AI は呼ばない。** 原文の文字だけで見当を付け、当たったときだけ 1 枚出す。
    # 文面は ① 見つからなかった語の分岐と同じ作りにする (場面の一覧を添える)。
    # 戻り値: 続けるか。
    def _warn_no_span(self, result):
        directive = self._run_directive
        if directive is None:
            return True
        if not ai_user_request.looks_like_span_request(
                getattr(directive, "text", ""), getattr(directive, "spans", None)):
            return True
        text = ai_user_request.span_request_hint()
        labels = [str(piece.get("label", "")) for piece in
                  (result.get("segments") or []) if piece.get("label")]
        if labels:
            text += "\n\n" + tr("この配信にあった場面: {labels}",
                                labels=" / ".join(labels[:12]))
        text += "\n\n" + tr("このまま編集を続けますか？")
        _logger.warning("%s", ai_user_request.span_request_hint())

        return QMessageBox.question(
            self, tr("指示の確認"), text,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes) == QMessageBox.Yes

    # 指示の合計が完成尺の上限を超えるときの 3 択 (ver17 resolve1 §8.2 / §8.3)。
    #
    # A 上限を上げる (fixed が 60 分以内のときの既定)
    # C 尺内に収める (指示を「優先」へ落とす。fixed を外す)
    # B 分けて出す … **未対応** (次の ver / §13)
    def _confirm_fixed_length(self, fixed_sec, cfg, result):
        targets = [str(name) for name in (cfg.get("apply_to") or [])]
        if not targets:
            targets = [str(name) for name in
                       (ai_config.ai_config(self._active_settings())["plan"]
                        .get("targets") or [])]
        settings = self._active_settings()
        plan_cfg = ai_config.ai_config(settings)["plan"]
        limit = 0.0
        for name in targets:
            values = plan_cfg.get(name) or {}
            limit = max(limit, float(values.get("max_sec") or 0.0))
        if limit <= 0 or fixed_sec <= limit:
            return True

        raisable = fixed_sec <= _MAX_OUTPUT_SEC
        box = QMessageBox(self)
        box.setWindowTitle(tr("尺の確認"))
        box.setText(tr("指示の区間は {length} です。いまの上限は {limit} です。",
                       length=_fmt_minutes(fixed_sec), limit=_fmt_minutes(limit)))
        box.setInformativeText(
            tr("分けて出すのは未対応です (1 本にまとめます)。")
            if raisable else
            tr("上限は {max} までしか上げられません。分けて出すのは未対応です。",
               max=_fmt_minutes(_MAX_OUTPUT_SEC)))
        raise_btn = box.addButton(
            tr("上限を {length} へ上げる", length=_fmt_minutes(fixed_sec)),
            QMessageBox.AcceptRole) if raisable else None
        shrink_btn = box.addButton(tr("尺内に収める (指示は優先として扱う)"),
                                   QMessageBox.DestructiveRole)
        cancel_btn = box.addButton(tr("やめる"), QMessageBox.RejectRole)
        box.setDefaultButton(raise_btn or shrink_btn)
        box.exec()
        clicked = box.clickedButton()
        if clicked is cancel_btn:
            return False
        if raise_btn is not None and clicked is raise_btn:
            self._raise_max_sec(targets, fixed_sec)

            return True

        # C: fixed を外し、呼び名を文の指示へ移す (尺の中で優先してもらう)
        labels = [str(item.get("label", "")) for item in (result.get("fixed") or [])
                  if item.get("label")]
        result["fixed"] = []
        result["fixed_prefer"] = list(result.get("fixed_prefer") or []) + [
            {"value": label, "why": "length"} for label in labels]
        if labels and self._run_directive is not None:
            self._run_directive.rules = list(self._run_directive.rules) + [
                tr("{labels} を優先して長めに残す", labels="・".join(labels[:3]))]
        _logger.info("指示の区間を優先扱いへ落としました (尺の上限 %.0fs を超過)",
                     fixed_sec)

        return True

    # この実行だけ完成尺の上限を上げる (§8.2 の A)。setting.json は変えない。
    def _raise_max_sec(self, targets, fixed_sec):
        wanted = int(min(float(fixed_sec), _MAX_OUTPUT_SEC))
        base = self._run_settings if self._run_settings is not None else self._settings
        copied = copy.deepcopy(base)
        for name in targets:
            plan = copied.setdefault("ai", {}).setdefault("plan", {})
            values = plan.setdefault(name, {})
            # **鍵を 1 つずつ当てる** (節ごとの代入はしない)
            values["max_sec"] = wanted
        self._run_settings = copied
        _logger.info("この実行だけ完成尺の上限を %ds へ上げました (%s)",
                     wanted, " / ".join(targets))

    # AI が組んだプロジェクトを**既存の編集画面**で開く (§18.1)。
    # ターゲットが複数のときは最初の 1 本を開き、残りは「編集の続き」から開ける。
    def _on_ai_done(self, outcome):
        self._set_running(False)
        self._write_ai_reports(outcome)
        paths = list(getattr(outcome, "project_paths", []) or [])
        if not paths:
            self.status_label.setText(tr("AI の編集結果がありません"))
            QMessageBox.information(self, tr("完了"),
                                    tr("AI が編集できるシーンがありませんでした。"))
            return
        message = getattr(outcome.report, "message", lambda: "")()
        if message:
            _logger.info("AI の編集: %s", message)
        if len(paths) > 1:
            self.status_label.setText(
                tr("AI の編集を {n} 本作りました。1 本目を開きます", n=len(paths)))
        # 作ったものを履歴へ積む。開くのは 1 本目だけなので、積まないと
        # 2 本目以降 (shorts / tiktok) をどこからも開けない
        # (docs/error/20261125/resolve.md §4 R2)。
        self._remember_ai_projects(
            *self._ai_history_targets(getattr(outcome, "runs", [])))
        self._start_resume(paths[0])

    # 履歴へ積むものを出力先ごとに選ぶ。
    # 縦を作った出力先 (shorts / tiktok) は**縦が仕上がり**なので縦だけを積む。
    # 横はその縦が参照する素材 (<横>.media) の持ち主として残るが、一覧へ出す
    # 必要はない。縦を作れなかったときだけ横を積む (どこからも開けない結果を
    # 作らないため / docs/error/20261125/resolve.md §4 R2)。
    # 戻り値: (recent_archive へ積む横の一覧, recent へ積む縦の一覧)
    @staticmethod
    def _ai_history_targets(runs):
        runs = list(runs or [])
        archive_paths = [run.project_path for run in runs
                         if not getattr(run, "vertical_path", "")]
        clip_paths = [run.vertical_path for run in runs
                      if getattr(run, "vertical_path", "")]

        return archive_paths, clip_paths

    # AI が作ったプロジェクトを履歴へ積む。
    # 手編集は保存時に timeline_editor_dialog._remember_recent が積んでおり、
    # 「作った側が積む」のが既存の約束である (ver9 resolve14 追補)。経路 D だけが
    # 積んでおらず、走査フォルダが空の設定では一覧・コンボの元が履歴だけになるため
    # そのまま「どこからも開けない」になっていた。
    #
    # 積み先は 2 つに分かれる (docs/error/20261125/resolve.md §4 R2)。
    #   archive_paths 横のプロジェクト (source.archive を持つ) → recent_archive
    #   clip_paths    縦のプロジェクト (shorts / tiktok 用。切り抜きの指定を持つ
    #                 **クリップ用**プロジェクト) → recent
    # 縦を recent へ積むのは、縦動画プロジェクト作成画面と同じ判断である
    # (timeline_editor_dialog: アーカイブ用の画面から作っても、開くのは
    #  クリップ用タブの「続きから」だから)。
    # 1 本目が先頭へ来るよう、後ろの出力先から積む。
    def _remember_ai_projects(self, archive_paths, clip_paths=()):
        changed = False
        for paths, kind in ((archive_paths, project_io.KIND_ARCHIVE),
                            (clip_paths, project_io.KIND_CLIP)):
            for path in reversed(list(paths or [])):
                if project_io.remember_recent(self._settings, path, kind):
                    changed = True
        if not changed:
            return
        try:
            save_settings(self._settings)
        except Exception:  # noqa: BLE001 (履歴が残らなくても編集結果は残る)
            _logger.warning("最近使ったプロジェクトの記録に失敗しました "
                            "(処理は続行します)")
            return
        # 「続きから」のコンボを積んだ内容で作り直す
        if self.resume_row is not None:
            self.resume_row.set_settings(self._settings)

    # レビューの読み物を PDF へ (§12.6)。PDF 化は Qt が要るためここで行う。
    def _write_ai_reports(self, outcome):
        for run in getattr(outcome, "runs", []) or []:
            if not getattr(run, "report_html", ""):
                continue
            try:
                ai_report.write(self._settings, run.report_html, run.project_path)
            except Exception as e:  # noqa: BLE001 (読み物が出なくても編集結果は残る)
                _logger.warning("レビューの読み物を書き出せませんでした: %s", e)

    def _on_cancel(self):
        requested = False
        for name in ("_clip_worker", "_resume_worker", "_analyze_worker",
                     "_ai_worker"):
            worker = getattr(self, name, None)
            if worker is None or not worker.isRunning():
                continue
            canceller = getattr(worker, "cancel", None)
            if callable(canceller):
                canceller()
                requested = True
        if not requested:
            return
        self.cancel_button.setEnabled(False)
        self._spinner_message = tr("中止しています…")
        self.status_label.setText(tr("中止しています…"))
        _logger.info("利用者の操作により書き出しの中止を要求しました")

    # 切り抜き完了 (結合1本を出力)
    def _on_clip_done(self, outputs):
        self._set_running(False)
        self.progress_bar.setValue(100)
        if not outputs:
            # 中止したときも出力 0 件で返る (resolve3 R9-5)。
            # 利用者の操作で止めた場合はエラーダイアログを出さない。
            if self._cancel_was_requested():
                self.status_label.setText(tr("中止しました"))
                self.progress_bar.setValue(0)
                return
            self.status_label.setText(tr("出力なし (全てスキップ)"))
            QMessageBox.information(self, tr("完了"),
                                    tr("出力するクリップがありませんでした。"))
            return
        self.status_label.setText(tr("完了: {path}", path=outputs[-1]))
        joined = "\n".join(outputs)
        message = tr("動画を出力しました。\n{paths}", paths=joined)
        # 書き出しが最後に渡してきたラベルが「完了」以外なら注意として添える。
        # テーマを入れたのにイントロカードを作れなかった場合がこれにあたる
        # (黙って省くと成果物を見るまで気づけない / ver9 resolve12 §3.7)。
        if self._spinner_message and self._spinner_message != tr("完了"):
            message = f"{message}\n\n{self._spinner_message}"
        QMessageBox.information(self, tr("完了"), message)

    # 異常終了
    def _on_failed(self, message):
        self._set_running(False)
        self.status_label.setText(tr("エラーで停止しました"))
        QMessageBox.critical(self, tr("エラー"),
                             tr("処理に失敗しました。\n{message}", message=message))

    # ===== 編集の続き (保存済みプロジェクトの再編集 / ver3 resolve9 §5.8) =====

    # プロジェクトを選択状態にする (タブ共通の受け口 / ver3 resolve15 §5.7)。
    # MainWindow が種別違いのプロジェクトを回してくるときに呼ばれる。
    # 実行はしない (選択状態にするところまで)。
    def select_project(self, path):
        if self.resume_row is not None:
            self.resume_row.select(path)

    # 一覧画面を開く (開いたものは自分のタブで再開する)
    def _open_library(self):
        dialog = ProjectLibraryDialog(
            project_io.KIND_ARCHIVE, self._settings, parent=self)
        dialog.open_requested.connect(self._on_library_open)
        dialog.changed.connect(lambda: self.resume_row.set_settings(self._settings))
        dialog.exec()
        self.resume_row.set_settings(self._settings)

    def _on_library_open(self, path):
        self.resume_row.select(path)
        self._start_resume(path)

    # 自動保存が本体より新しければ、そちらから復元するか尋ねる (resolve7 §5.9 と同じ扱い)
    # 戻り値: 読み込みに使うパス (復元しないなら None = 本体をそのまま開く)
    def _resolve_autosave(self, project_path):
        cfg = timeline_config(self._settings)["project"]
        autosave = project_io.autosave_path(project_path, cfg["autosave_suffix"])
        try:
            if not os.path.exists(autosave):
                return None
            if os.path.getmtime(autosave) <= os.path.getmtime(project_path):
                return None    # 本体の方が新しい = 保存済み。自動保存は使わない
            stamp = datetime.fromtimestamp(
                os.path.getmtime(autosave)).strftime("%Y-%m-%d %H:%M:%S")
        except OSError:
            return None
        answer = QMessageBox.question(
            self, tr("自動保存が見つかりました"),
            tr("保存されていない編集が自動保存に残っています（{stamp}）。\n"
               "こちらから編集を再開しますか?\n\n"
               "「いいえ」を選ぶと、最後に保存した内容を開きます"
               "（自動保存はそのまま残ります）。", stamp=stamp),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
        )
        return autosave if answer == QMessageBox.Yes else None

    # 保存済みプロジェクトからの再編集をワーカースレッドで起動する
    # 素材は VOD から切り直し、音声はサイドカーを貼り直して復元する (§3-1 案D)。
    def _start_resume(self, project_path):
        # 設定を最新化 (settings_window で変更された可能性に備える)
        self._settings = load_settings()
        register_fonts_in_dir(resolve_fonts_dir(self._settings))
        self.resume_row.set_settings(self._settings)

        # 自動保存が残っていれば復元するか尋ねる (自動保存が無効なら何も起きない)
        restore_path = self._resolve_autosave(project_path)

        # 元 VOD は Timeline に記録されている (Resolve 出力とテーマ演出に使う)
        source_path = ""
        try:
            timeline = project_io.load(project_path, validate_timeline=False)
            source_path = project_resume.recorded_vod_path(timeline)
        except Exception:  # noqa: BLE001 (読めない場合はワーカー側で通知する)
            source_path = ""

        subtitle_cfg = self._settings.get("subtitle", {})
        self._review_bridge = ArchiveResultBridge(
            parent_window=self,
            settings=self._settings,
            source_path=source_path,
            default_font=subtitle_cfg.get("font_family", ""),
            default_size=subtitle_cfg.get("font_size", None),
            font_families=list(QFontDatabase.families()),
            theme_placeholder=tr(_THEME_PLACEHOLDER),
            work_dir=config.resolve_work_dir(self._settings),
        )
        self._relink_bridge = MediaRelinkBridge(self._settings, parent_window=self)

        self._watermark_bridge = WatermarkConfirmBridge(parent_window=self)
        self._resume_worker = ArchiveResumeWorker(
            project_path, self._settings, result_callback=self._review_bridge,
            relink_callback=self._relink_bridge, restore_path=restore_path,
            parent=self, points=self._points,
            watermark_confirm_callback=self._watermark_bridge)
        self._resume_worker.progress.connect(self._on_progress)
        self._resume_worker.finished_ok.connect(self._on_clip_done)
        self._resume_worker.cancelled.connect(self._on_resume_cancelled)
        self._resume_worker.failed.connect(self._on_failed)
        self._spinner_message = tr("プロジェクトを読み込み中...")
        self._set_running(True)
        self._resume_worker.start()

    # 編集画面でキャンセルされた (出力なしで終わる)
    def _on_resume_cancelled(self):
        self._set_running(False)
        self.progress_bar.setValue(0)
        self.status_label.setText(tr("中断しました"))

    def _on_progress(self, ratio, label):
        self.progress_bar.setValue(int(ratio * 100))
        self._spinner_message = label

    # 直前の実行で中止が要求されていたか (resolve3 R9-5)
    def _cancel_was_requested(self):
        for name in ("_clip_worker", "_resume_worker", "_ai_worker"):
            worker = getattr(self, name, None)
            if worker is not None and getattr(worker, "_cancel_requested", False):
                return True
        return False

    def _set_running(self, running):
        # タブ外の設定ボタンを無効化するため親へ通知する (ver3 resolve4 §5.7-4)
        self.running_changed.emit(running)
        self.analyze_button.setEnabled(not running)
        # 中止は実行中だけ押せる (resolve3 R9-5)
        if getattr(self, "cancel_button", None) is not None:
            self.cancel_button.setEnabled(running)
        self.browse_button.setEnabled(not running)
        self.input_edit.setEnabled(not running)
        self.chat_browse_button.setEnabled(not running)
        self.chat_edit.setEnabled(not running)
        self.mode_combo.setEnabled(not running)
        self.url_edit.setEnabled(not running)
        self.vod_combo.setEnabled(not running)
        if running:
            self.login_button.setEnabled(False)
        else:
            # 実行後は一律で戻さない。ログイン中なら押せないままにする。
            self._refresh_login_button()
        # 実行中は無音カットの可否を変更できないようにする (resolve20 §5.8)
        if self.silence_cut_check is not None:
            self.silence_cut_check.setEnabled(not running)
        # 編集の続き (ver3 resolve9 §5.8)
        if self.resume_row is not None:
            self.resume_row.set_busy(running)
            if not running:
                # 編集画面で保存されていれば履歴が増えているため作り直す
                self.resume_row.set_settings(self._settings)
        if running:
            self._spinner_timer.start()
        else:
            self._spinner_timer.stop()
