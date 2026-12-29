# GUI 専用ランチャ (字幕編集画面を伴うパイプライン実行)
# resolve3 §7.3・§10-1 に対応
# 入力動画の選択 / 実行ボタン / 進捗表示 / 字幕編集画面の橋渡しを担う。
# パイプラインはワーカースレッドで実行し、フルテロップ後にメインスレッドで
# 字幕編集画面 (モーダル) を開く。
#
# request17 / flow17 R0: メイン画面をタブ化した。現行のクリップ機能は ClipTabWidget へ
# 無改変で移設し、アーカイブ切り抜き用タブ (ArchiveTabWidget) を「準備中」で追加する。
# MainWindow は QTabWidget のホスト兼アプリ級の自動更新チェックを担う。
import os
import sys
import tempfile
import threading
import time
from datetime import datetime

# パッケージ実行・単独スクリプト実行の両対応 (main.py と同方針)
if __package__ is None or __package__ == "":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    from src.exceptions import PipelineCancelled
    from src.gui.archive_tab import ArchiveTabWidget
    from src.gui.failure_message import format_failure_message
    from src.gui.file_drop_area import FileDropArea
    from src.gui.project_library_dialog import ProjectLibraryDialog
    from src.gui.project_resume_row import (
        PROJECT_FILE_FILTER,
        confirm_project_kind,
    )
    from src.gui.subtitle_editor_dialog import SubtitleEditorDialog
    from src.gui.timeline.missing_media_dialog import MediaRelinkBridge
    from src.gui.timeline.timeline_editor_dialog import TimelineEditorDialog
    from src.gui.volume_threshold_dialog import VolumeThresholdDialog
    from src.gui.points_indicator import PointsIndicator, WatermarkConfirmBridge
    from src.gui import tutorial
    from src.gui.tutorial import registry as tutorial_registry
    from src.gui.subscription_window import SubscriptionWindow
    from src.pipeline.pipeline_runner import (
        is_timeline_mode,
        run_from_project,
        run_pipeline,
    )
    from src.ai import store as ai_store
    from src.archive import legacy_cache
    from src.services import config as services_config
    from src.services import telemetry
    from src.services.billing import BillingService
    from src.gui.billing_workers import ActivationWorker
    from src.gui.log_workers import LogFlushWorker
    from src.settings.settings_window import (
        SettingsWindow,
        load_settings,
        register_fonts_in_dir,
        resolve_fonts_dir,
        save_settings,
    )
    from src import i18n
    from src.i18n import tr
    from src.timeline import project_io
    from src.timeline.builder import timeline_config
    from src.gui import theme
    from src.utils import disk, updater, workspace
    from src.utils.logger import get_logger
    from src.version import __version__
else:
    from ..exceptions import PipelineCancelled
    from ..pipeline.pipeline_runner import (
        is_timeline_mode,
        run_from_project,
        run_pipeline,
    )
    from ..ai import store as ai_store
    from ..archive import legacy_cache
    from ..services import config as services_config
    from ..services import telemetry
    from ..settings.settings_window import (
        SettingsWindow,
        load_settings,
        register_fonts_in_dir,
        resolve_fonts_dir,
        save_settings,
    )
    from .. import i18n
    from ..i18n import tr
    from ..timeline import project_io
    from ..timeline.builder import timeline_config
    from ..utils import disk, updater, workspace
    from ..utils.logger import get_logger
    from ..version import __version__
    from . import theme
    from ..services.billing import BillingService
    from .archive_tab import ArchiveTabWidget
    from .billing_workers import ActivationWorker
    from .failure_message import format_failure_message
    from .file_drop_area import FileDropArea
    from .log_workers import LogFlushWorker
    from .points_indicator import PointsIndicator, WatermarkConfirmBridge
    from . import tutorial
    from .tutorial import registry as tutorial_registry
    from .project_library_dialog import ProjectLibraryDialog
    from .project_resume_row import PROJECT_FILE_FILTER, confirm_project_kind
    from .subscription_window import SubscriptionWindow
    from .subtitle_editor_dialog import SubtitleEditorDialog
    from .timeline.missing_media_dialog import MediaRelinkBridge
    from .timeline.timeline_editor_dialog import TimelineEditorDialog
    from .volume_threshold_dialog import VolumeThresholdDialog

from PySide6.QtCore import QObject, QSize, Qt, QThread, QTimer, Signal
# 終了処理中に解放済みのウィジェットを触らないための判定
# (points_indicator.py と同じ作法 / ver9 resolve17 §4.2)
from shiboken6 import isValid
from PySide6.QtGui import QFontDatabase, QIcon, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QProgressDialog,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

_logger = get_logger(__name__)

# twitch-dl 子プロセス (multi-call) の終了コードと通知行
# (docs/error/fromUser/resolve.md §6-1)
#
# 凍結配布では本体 exe を `Stretheus.exe __twitchdl__ download …` として再起動し、
# twitch-dl を動かしている。この子プロセスは**コンソールもログも持たない**ため、
# 例外がそのまま抜けると PyInstaller が「Unhandled exception in script」の
# モーダルダイアログを出し、親は利用者が閉じるまで待たされる (2026-10-22 の報告)。
# click は EPIPE 以外の OSError を再送出する (click/core.py) ため、ENOSPC は素通りする。
# そこで子側で必ず受け、親が読んでいる stdout へ 1 行出して終了コードで種別を伝える。
_EXIT_DISK_FULL = 28            # 容量不足 (errno.ENOSPC に合わせる)
_EXIT_CHILD_ERROR = 90          # その他の想定外 (click の 1/2 と衝突しない値)
_TWITCHDL_ERROR_MARK = "__TWITCHDL_ERROR__"

# 動画ファイルフィルタ (settings_window と整合)
_VIDEO_FILE_FILTER = "動画ファイル (*.mp4 *.mov *.avi *.mkv *.flv *.wmv);;すべてのファイル (*)"

# ドロップ受理対象の動画拡張子 (resolve12)。_VIDEO_FILE_FILTER と整合させる。
_VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi", ".mkv", ".flv", ".wmv"}

# 保存済みプロジェクトのファイルフィルタ・一覧の特殊項目は
# 共有ウィジェット側 (gui/project_resume_row.py) へ移した (ver3 resolve9 §5.9)

# クリップ用タブで選べるものの種別 (ver3 resolve15 §5.6-3)。
# 選択は 1 つだけで、動画かプロジェクトのどちらかしか入らない。
# 文言・× ボタン・実行ボタンはすべてこの選択を見る。
_KIND_VIDEO = "video"
_KIND_PROJECT = "project"

# ログ送信を始めるまでの待ち (ミリ秒 / request1 / resolve1 §6.2)。
# 起動直後と出力直後は利用者が次の操作をしている最中なので、少し待ってから始める。
_LOG_FLUSH_DELAY_MS = 3000

# D&D 領域の案内文と補足 (ver3 resolve15 C1 / C4)
_DROP_PLACEHOLDER = "ドラッグ＆ドロップでファイルを選択"
_DROP_HINT = "動画ファイル / 保存した Timeline プロジェクト"
_DROP_HINT_VIDEO = "実行すると無音カットからはじまります"
_DROP_HINT_PROJECT = "実行すると編集の続きから書き出します"


# 文言の貼り替えを子画面へ伝える (ver8 resolve §5)。
# retranslate を持たない画面・まだ開いていない画面 (None) は黙って飛ばす。
# 1 画面の失敗でほかの画面の貼り替えを止めない。
def _retranslate_widget(widget):
    if widget is None:
        return
    handler = getattr(widget, "retranslate", None)
    if handler is None:
        return
    try:
        handler()
    except Exception:  # noqa: BLE001 (文言の貼り替え失敗で操作を止めない)
        _logger.exception("文言の貼り替えに失敗しました: %s", type(widget).__name__)


# ボタン 1 個を画面中央に置く行を作る (ver3 resolve15 §5.6-1)。
# 両側に伸縮を入れるだけ。ボタン自身の幅は固定のため広がらない。
def _centered(widget):
    row = QHBoxLayout()
    row.addStretch(1)
    row.addWidget(widget)
    row.addStretch(1)
    return row

# 稼働証明スピナーのコマ (Claude Code 風の回転記号) と更新間隔
# 表示崩れ環境向けに ASCII 版 ["|", "/", "-", "\\"] へ差し替え可能
_SPINNER_FRAMES = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
_SPINNER_INTERVAL_MS = 120

# ボタンのアイコン化 (設定/実行を文言ではなくアイコン表示にする)
# 画像素材を追加せず Unicode 記号を描画して QIcon 化する。
# 記号・サイズ・描画処理は theme へ移した (ver3 resolve4 §3-5)。
# アーカイブ用タブからも同じ再生アイコンを使うため、双方から import できる場所に置く必要がある
# (archive_tab から main_window は import できない = 循環するため)。


# ワーカースレッドとメインスレッドの橋渡し (字幕編集画面の表示)
# ワーカースレッドから callable として呼ばれ、メインスレッドでダイアログを開く。
# resolve3 §7.3 の SubtitleReviewBridge に対応。
class SubtitleReviewBridge(QObject):

    # メインスレッドへダイアログ表示を依頼するシグナル (items を渡す)
    review_requested = Signal(list)

    def __init__(self, parent_window=None, default_font="", default_size=None,
                 font_families=None, show_theme_field=False, theme_placeholder=""):
        super().__init__()
        self._parent_window = parent_window
        # テロップ個別フォント/サイズの既定値・選択肢 (resolve16 §4.4)
        self._default_font = default_font or ""
        self._default_size = default_size
        self._font_families = font_families
        # テーマ欄 (resolve19)。アーカイブ切り抜き経路のみ show_theme_field=True。
        # 通常クリップ用は既定 False のためテーマ欄も consume_theme も使わず従来同一。
        self._show_theme_field = bool(show_theme_field)
        self._theme_placeholder = theme_placeholder or ""
        self._last_theme = ""  # 直近クリップで入力されたテーマ (consume_theme で1回消費)
        # Resolve 出力用の付随情報 (元入力パス・編集点・設定 / resolve20 §5.3)。
        # subtitle_generator が set_export_context で注入し、ダイアログ終了時に破棄する。
        self._export_context = None
        # 動画プレビュー用の付随情報 (無音カット後動画・実効字幕設定 / resolve23 §5.3)。
        # subtitle_generator が set_preview_context で注入し、ダイアログ終了時に破棄する。
        self._preview_context = None
        # ワーカースレッドを待機させるためのイベントと結果共有領域
        self._event = threading.Event()
        self._result = None
        # メインスレッドのスロットでダイアログを開く (キュー接続で必ずメインスレッド実行)
        self.review_requested.connect(self._on_review_requested, Qt.QueuedConnection)

    # ワーカースレッドから呼ばれる (run_pipeline の subtitle_review_callback)
    # items: [{"start","end","text","use"}] / 戻り値: 編集結果 or None(キャンセル)
    def __call__(self, items):
        self._event.clear()
        self._result = None
        # メインスレッドへ表示依頼 (キュー接続のため呼び出しは即時返る)
        self.review_requested.emit(items)
        # ユーザー操作が終わるまでワーカースレッドをブロックする
        self._event.wait()
        return self._result

    # Resolve 出力用の付随情報を受け取る (subtitle_generator._attach_export_context から)
    def set_export_context(self, payload):
        self._export_context = payload

    # 動画プレビュー用の付随情報を受け取る (subtitle_generator._attach_preview_context から)
    def set_preview_context(self, payload):
        self._preview_context = payload

    # メインスレッドで実行されるスロット: ダイアログを開いて結果を共有領域へ格納
    def _on_review_requested(self, items):
        try:
            dialog = SubtitleEditorDialog(
                items, parent=self._parent_window,
                default_font=self._default_font,
                default_size=self._default_size,
                font_families=self._font_families,
                # テーマ欄はアーカイブ経路のみ表示 (resolve19)
                show_theme_field=self._show_theme_field,
                theme_placeholder=self._theme_placeholder,
                # DaVinci Resolve 出力の材料 (未注入なら出力ボタン非表示 / resolve20 §5.3)
                export_context=self._export_context,
                # 動画プレビューの材料 (未注入ならプレビュー欄非表示 / resolve23 §5.3)
                preview_context=self._preview_context,
            )
            if dialog.exec() == SubtitleEditorDialog.Accepted:
                self._result = dialog.result_items()
                # 入力テーマを保存 (clip_writer が consume_theme で取り出す / resolve19)
                self._last_theme = dialog.theme_value()
            else:
                # キャンセル / × クローズ → None (中断扱い)
                self._result = None
                self._last_theme = ""  # キャンセル時はテーマ無効
        finally:
            # ダイアログ終了時に編集点・元パスを破棄する (resolve20 §5.3 寿命管理)
            self._export_context = None
            # プレビュー材料も同じ寿命で破棄する (中間動画パスを持ち越さない / resolve23)
            self._preview_context = None
            # 例外有無に関わらずワーカーを再開させる (デッドロック防止)
            self._event.set()

    # 直近クリップのテーマを返して空にする (1回消費 / resolve19)。
    # run_pipeline は 1 クリップずつ同期実行のため、必ず「直前に処理したクリップ」の値を返す。
    def consume_theme(self):
        theme = self._last_theme
        self._last_theme = ""
        return theme


# ぼかしを掛けられなかったときの確認をワーカースレッド→メインスレッドで橋渡しする
# (ver5 resolve2 §5.9)。TimelineReviewBridge と同じ機構。
#
# 「ぼかすと指定したのに素で出た」が最も損害の大きい失敗のため、**黙って続行しない**。
# 利用者に「ぼかしを入れずに出力 / 中止」を選ばせる。
class BlurFailureBridge(QObject):

    confirm_requested = Signal(str)

    def __init__(self, parent_window=None):
        super().__init__()
        self._parent_window = parent_window
        self._event = threading.Event()
        self._result = False
        self.confirm_requested.connect(self._on_confirm_requested, Qt.QueuedConnection)

    # ワーカースレッドから呼ばれる。True = ぼかし無しで続ける / False = 中止
    def __call__(self, reason):
        self._event.clear()
        self._result = False
        self.confirm_requested.emit(str(reason))
        self._event.wait()
        return self._result

    def _on_confirm_requested(self, reason):
        try:
            answer = QMessageBox.question(
                self._parent_window, tr("ぼかしを掛けられません"),
                reason, QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            # 既定は「中止」。取りこぼしの損害の方が大きいため安全側へ倒す。
            self._result = answer == QMessageBox.Yes
        finally:
            self._event.set()


# Timeline 編集画面をワーカースレッド→メインスレッドで橋渡しする (ver3)
# SubtitleReviewBridge と同じ機構 (threading.Event によるブロッキング同期)。
# 既存の SubtitleReviewBridge は無改変で併存し、timeline.enabled=false のときは
# 従来どおりそちらが使われる (R2)。
class TimelineReviewBridge(QObject):

    # メインスレッドへ画面表示を依頼するシグナル (payload dict を渡す)
    review_requested = Signal(object)

    def __init__(self, parent_window=None):
        super().__init__()
        self._parent_window = parent_window
        self._event = threading.Event()
        self._result = None
        self.review_requested.connect(self._on_review_requested, Qt.QueuedConnection)

    # ワーカースレッドから呼ばれる (run_pipeline の timeline_review_callback)
    # payload: {"timeline","settings","project_path","asr_audio_path"}
    # 戻り値: 編集後の Timeline / None (キャンセル)
    def __call__(self, payload):
        self._event.clear()
        self._result = None
        self.review_requested.emit(payload)
        # ユーザー操作が終わるまでワーカースレッドをブロックする
        self._event.wait()
        return self._result

    # メインスレッドで実行されるスロット
    def _on_review_requested(self, payload):
        try:
            timeline = payload["timeline"]
            # プレビュー用一時ファイルは中間ファイルと同じ作業ディレクトリへ置き、
            # パイプライン終了時の cleanup で一緒に消えるようにする (回答 Q10)
            work_dir = payload.get("working_dir") or tempfile.gettempdir()
            dialog = TimelineEditorDialog(
                timeline, payload["settings"], work_dir,
                asr_audio_path=payload.get("asr_audio_path"),
                # 初回再生まで作らない場合の作り方 (resolve3 R8)
                asr_audio_builder=payload.get("asr_audio_builder"),
                parent=self._parent_window,
                # 保存・再編集 (ver3 resolve7 §5.7 / §5.10)
                project_path=payload.get("project_path"),
                created_at=payload.get("created_at"),
                mode=payload.get("mode", "pipeline"),
            )
            if dialog.exec() == TimelineEditorDialog.Accepted:
                # Timeline と保存先をまとめて返す (「名前を付けて保存」で変えた先を伝える)
                self._result = dialog.result_payload()
            else:
                self._result = None  # キャンセル / × クローズ → 中断扱い
        except Exception:  # noqa: BLE001 (画面生成の失敗でワーカーを固めない)
            _logger.exception("Timeline 編集画面の表示に失敗しました")
            self._result = None
        finally:
            # 例外有無に関わらずワーカーを再開させる (デッドロック防止)
            self._event.set()


# 音量解析の閾値確認ダイアログをワーカースレッド→メインスレッドで橋渡しする
# resolve7 §5.3 に対応。SubtitleReviewBridge と同じ機構。
class VolumeThresholdBridge(QObject):

    # メインスレッドへダイアログ表示を依頼するシグナル (解析情報 dict を渡す)
    analysis_requested = Signal(object)

    def __init__(self, parent_window=None):
        super().__init__()
        self._parent_window = parent_window
        # ワーカースレッドを待機させるためのイベントと結果共有領域
        self._event = threading.Event()
        self._result = None
        self.analysis_requested.connect(self._on_requested, Qt.QueuedConnection)

    # ワーカースレッドから呼ばれる (run_pipeline の volume_analysis_callback)
    # info: {"initial_db", "measured_db", "region_count"}
    # 戻り値: 確定dB(int) / None(変更しない)
    def __call__(self, info):
        self._event.clear()
        self._result = None
        self.analysis_requested.emit(info)
        # ユーザー操作が終わるまでワーカースレッドをブロックする
        self._event.wait()
        return self._result

    # メインスレッドで実行されるスロット: ダイアログを開いて結果を共有領域へ格納
    def _on_requested(self, info):
        try:
            dialog = VolumeThresholdDialog(
                initial_db=info.get("initial_db", 0),
                measured_db=info.get("measured_db"),
                region_count=info.get("region_count", 0),
                parent=self._parent_window,
            )
            if dialog.exec() == VolumeThresholdDialog.Accepted:
                self._result = dialog.result_value()  # 確定dB(int)
            else:
                # 変更しない / × クローズ → None (既定値で続行)
                self._result = None
        finally:
            # 例外有無に関わらずワーカーを再開させる (デッドロック防止)
            self._event.set()


# 失敗メッセージを整形する (resolve 20260630 対策C)。
# FFmpegError 等が stderr 末尾 (stderr_tail) を持つ場合は実エラー行の要点を併記し、
# 「returncode だけ見えて原因が分からない」状況を避けて切り分けを容易にする。
def _format_failure_message(error):
    return format_failure_message(error)


# パイプラインをワーカースレッドで実行する
class PipelineWorker(QThread):

    # 進捗 (0.0-1.0, ラベル)
    progress = Signal(float, str)
    # 正常終了 (出力パス)
    finished_ok = Signal(str)
    # ユーザーキャンセルによる中断
    cancelled = Signal()
    # 異常終了 (メッセージ)
    failed = Signal(str)

    def __init__(self, input_path, settings, review_callback,
                 volume_callback=None, timeline_callback=None, parent=None,
                 blur_failure_callback=None, points=None,
                 watermark_confirm_callback=None):
        super().__init__(parent)
        self._input_path = input_path
        self._settings = settings
        self._review_callback = review_callback
        self._volume_callback = volume_callback
        self._timeline_callback = timeline_callback
        self._blur_failure_callback = blur_failure_callback
        # ポイント (ver5 resolve §5.4)。未注入なら従来どおり消費も透かしも無い。
        self._points = points
        self._watermark_confirm_callback = watermark_confirm_callback

    # スレッド本体
    def run(self):
        try:
            output = run_pipeline(
                self._input_path,
                self._settings,
                progress_cb=self._emit_progress,
                subtitle_review_callback=self._review_callback,
                volume_analysis_callback=self._volume_callback,
                timeline_review_callback=self._timeline_callback,
                blur_failure_callback=self._blur_failure_callback,
                points=self._points,
                watermark_confirm_callback=self._watermark_confirm_callback,
            )
            self.finished_ok.emit(output)
        except PipelineCancelled:
            self.cancelled.emit()
        except Exception as e:  # noqa: BLE001 (GUI へ集約通知するため広く捕捉)
            _logger.exception("パイプライン実行に失敗")
            self.failed.emit(_format_failure_message(e))

    # run_pipeline からの進捗コールバック (ワーカースレッド) をシグナルへ橋渡し
    def _emit_progress(self, ratio, label):
        self.progress.emit(float(ratio), str(label))


# 保存済みプロジェクトからの再編集をワーカースレッドで実行する (ver3 resolve7 §5.11)
# 進捗・完了・キャンセル・失敗の通知は PipelineWorker と同じ形にして、
# 画面側の受け口をそのまま共通で使えるようにする。
class ProjectResumeWorker(QThread):

    progress = Signal(float, str)
    finished_ok = Signal(str)
    cancelled = Signal()
    failed = Signal(str)

    def __init__(self, project_path, settings, timeline_callback,
                 relink_callback=None, restore_path=None, parent=None,
                 blur_failure_callback=None, points=None,
                 watermark_confirm_callback=None):
        super().__init__(parent)
        self._project_path = project_path
        self._settings = settings
        self._timeline_callback = timeline_callback
        self._relink_callback = relink_callback
        # 自動保存から復元する場合の読み込み元 (保存先は project_path のまま)
        self._restore_path = restore_path
        self._blur_failure_callback = blur_failure_callback
        self._points = points
        self._watermark_confirm_callback = watermark_confirm_callback

    def run(self):
        try:
            output = run_from_project(
                self._project_path,
                self._settings,
                progress_cb=self._emit_progress,
                timeline_review_callback=self._timeline_callback,
                media_relink_callback=self._relink_callback,
                restore_path=self._restore_path,
                blur_failure_callback=self._blur_failure_callback,
                points=self._points,
                watermark_confirm_callback=self._watermark_confirm_callback,
            )
            self.finished_ok.emit(output)
        except PipelineCancelled:
            self.cancelled.emit()
        except Exception as e:  # noqa: BLE001 (GUI へ集約通知するため広く捕捉)
            _logger.exception("保存済みプロジェクトの再編集に失敗")
            self.failed.emit(_format_failure_message(e))

    def _emit_progress(self, ratio, label):
        self.progress.emit(float(ratio), str(label))


# 起動時の更新チェックをワーカースレッドで行う (request_autoupdate.md §6.1)
# UI をブロックしないよう GitHub Releases 問い合わせを別スレッドで実行する。
class UpdateCheckWorker(QThread):

    # 新版検知時のみ latest 情報 {"tag","installer_url"} を通知する
    update_available = Signal(object)

    def __init__(self, current_version, parent=None):
        super().__init__(parent)
        self._current_version = current_version

    def run(self):
        try:
            latest = updater.find_update(self._current_version)
        except Exception as e:  # noqa: BLE001 (更新チェック失敗は致命ではない)
            _logger.info("更新チェックに失敗 (無視して続行): %s", e)
            return
        if latest:
            self.update_available.emit(latest)


# インストーラのダウンロードをワーカースレッドで行う
class UpdateDownloadWorker(QThread):

    progress = Signal(int)       # 0-100 (総サイズ不明時は -1 を通知)
    finished_ok = Signal(str)    # DL 済みインストーラのパス
    failed = Signal(str)

    # sha256 は check_latest が返す期待ハッシュ (sec2 S1)。
    # これと一致しない取得物は download_installer が例外にする。
    def __init__(self, url, sha256, parent=None):
        super().__init__(parent)
        self._url = url
        self._sha256 = sha256

    def run(self):
        try:
            path = updater.download_installer(
                self._url, self._sha256, on_progress=self._on_progress)
            self.finished_ok.emit(path)
        except Exception as e:  # noqa: BLE001 (DL 失敗は GUI へ通知)
            _logger.exception("更新のダウンロードに失敗")
            self.failed.emit(str(e))

    # download_installer の進捗: (取得済みバイト数, 総バイト数。不明なら 0)
    def _on_progress(self, done_bytes, total_bytes):
        if total_bytes and total_bytes > 0:
            percent = int(min(done_bytes * 100 // total_bytes, 100))
            self.progress.emit(percent)
        else:
            self.progress.emit(-1)  # 総サイズ不明 → 不確定表示


# クリップ用タブ (現行のクリップ自動編集フロー一式)
# request17 / flow17 R0: 旧 MainWindow の本体 (入力選択・実行・進捗・スピナー・
# ドラッグ&ドロップ・字幕編集/音量解析の橋渡し) をそのまま移設したもの。挙動は不変。
class ClipTabWidget(QWidget):

    # 実行状態の変化を親へ通知する (ver3 resolve4 §5.7-4 / 回答 Q1)
    # タブ外へ移した設定ボタンを無効化するために使う。タブ自身の無効化は従来どおり。
    running_changed = Signal(bool)
    # 種別違いのプロジェクトが選ばれた → 親にタブを切り替えてもらう (ver3 resolve9 §3-4)
    switch_tab_requested = Signal(str, str)      # (kind, project_path)

    def __init__(self, parent=None, points=None):
        super().__init__(parent)
        self._settings = load_settings()
        # ポイント (ver5 resolve §5.4)。親から共有の実体を受け取る。
        self._points = points
        # 透かし入りでの出力の確認の橋渡し参照 (R12)
        self._watermark_bridge = None
        self._worker = None
        self._bridge = None
        # 音量解析ダイアログの橋渡し参照 (resolve7)
        self._volume_bridge = None
        # Timeline 編集画面の橋渡し参照 (ver3)
        self._timeline_bridge = None
        # 素材の再リンク画面の橋渡し参照 (ver3 resolve7 Phase 5)
        self._relink_bridge = None
        # ぼかしを掛けられなかったときの確認の橋渡し参照 (ver5 resolve2 §5.9)
        self._blur_failure_bridge = None
        # 選択は 1 つだけ (ver3 resolve15 §5.6-3)。(種別, パス) か (None, "")。
        self._selection = (None, "")
        self._build_ui()
        # このタブ上で動画ファイルのドロップを受け付ける (resolve12)
        self.setAcceptDrops(True)

    # 画面構築 (ver3 resolve15 §5.6-1)
    # 上から D&D 領域 (上部 40%) → 続きから → 実行 → 進捗バー → 実行状況ラベル。
    def _build_ui(self):
        root = QVBoxLayout(self)

        # ① ドラッグ&ドロップ領域 (resolve15 C1 / C4)。
        # 画面の主役。落としたファイル名をここへ出し、× で取り消す。
        self.drop_area = FileDropArea(tr(_DROP_PLACEHOLDER), tr(_DROP_HINT))
        self.drop_area.cleared.connect(self._clear_selection)
        root.addWidget(self.drop_area)

        # 入力動画選択 (resolve15 C2 で既定は非表示)。
        # 消さずに残すのは、設定 ui.main_window.show_file_row で従来の行へ戻せるように
        # するため。値の正は _selection 側にあり、この欄は表示用の控え。
        input_row = QHBoxLayout()
        self.input_edit = QLineEdit()
        # 動画ファイルを直接ドラッグ&ドロップできる旨を案内する (resolve12)
        self.input_edit.setPlaceholderText(
            tr("動画ファイルをここにドラッグ&ドロップ、または「参照...」"))
        self.input_edit.editingFinished.connect(self._on_input_edited)
        input_row.addWidget(self.input_edit)
        self.browse_button = QPushButton(tr("参照..."))
        self.browse_button.clicked.connect(self._on_browse)
        input_row.addWidget(self.browse_button)
        root.addLayout(input_row)
        show_file_row = theme.main_window_config(self._settings)["show_file_row"]
        self.input_edit.setVisible(show_file_row)
        self.browse_button.setVisible(show_file_row)

        # ② 続きから (resolve15 C6)。押すと一覧を開く = 従来の「一覧...」と同じ動作。
        # 幅は実行ボタンと同じにする (C8)。中央に縦へ 2 つ積むため、幅が違うと
        # 左右の端が揃わない。塗りは付けない (主要動作は実行ボタンだけ)。
        self.resume_button = QPushButton(tr("続きから"))
        self.resume_button.setToolTip(
            tr("保存した Timeline プロジェクトを一覧から選び、編集の続きを開きます"))
        self.resume_button.setFixedWidth(theme.PRIMARY_ACTION_BUTTON_WIDTH_PX)
        self.resume_button.clicked.connect(self._open_library)
        root.addLayout(_centered(self.resume_button))

        # ③ 実行ボタン (文言ではなく再生アイコン。用途はツールチップで示す)
        # アプリの主要動作のためアクセント塗り (primaryButton) にする (resolve3 §5.2-2)。
        # デザインは従来のままで、位置だけ画面中央へ移した (resolve15 C7)。
        self.run_button = QPushButton()
        self.run_button.clicked.connect(self._on_run)
        theme.setup_primary_action_button(self.run_button, theme.RUN_GLYPH, tr("実行"))
        root.addLayout(_centered(self.run_button))

        # ④ 進捗バー + ⑤ ステータス (デザインは従来のまま / resolve15 C7)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        root.addWidget(self.progress_bar)
        self.status_label = QLabel(tr("待機中"))
        root.addWidget(self.status_label)
        # 余った縦の空きは最後にまとめて捨てる (ver3 resolve15 §5.6-1)。
        # これが無いと空きが部品の間へ均等に配られ、ラベルが宙に浮いて見える。
        # D&D 領域は固定高のため、この伸縮に吸われることはない。
        root.addStretch(1)

        # 稼働証明スピナー: 実行中のみ status_label 先頭で回転させる
        # 進捗率が出ない工程 (音声認識等) でも「動いている」ことを示す
        self._spinner_index = 0
        self._spinner_message = tr("待機中")
        self._spinner_timer = QTimer(self)
        self._spinner_timer.setInterval(_SPINNER_INTERVAL_MS)
        self._spinner_timer.timeout.connect(self._tick_spinner)

        # チュートリアルが指し示す部品を名前で登録する (ver15 resolve §3.1 / S2)。
        # 登録するだけで見た目も挙動も変わらない。章の定義 (chapters.py) は
        # ここで付けた名前しか知らないため、部品を差し替えてもこの表だけ直せばよい。
        tutorial_registry.register_targets({
            "clip.drop_area": self.drop_area,
            "clip.input_edit": self.input_edit,
            "clip.browse_button": self.browse_button,
            "clip.resume_button": self.resume_button,
            "clip.run_button": self.run_button,
            "clip.progress_bar": self.progress_bar,
            "clip.status_label": self.status_label,
        })

    # アイコンをテーマの色で描き直す (resolve3 §5.10-2)
    # ボタンアイコンは QPixmap へ焼き込むため、OS の明暗が切り替わったら作り直す必要がある。
    def refresh_theme(self):
        theme.refresh_primary_action_icon(self.run_button, theme.RUN_GLYPH)
        # D&D 領域のアイコン (⬇ / ✕) も同じ理由で描き直す (ver3 resolve15)
        self.drop_area.refresh_theme()

    # 文言を現在の言語へ貼り替える (ver8 resolve §5)。
    # 画面を作り直さないため、選択中のファイルも進捗も失われない。
    # 実行中のステータス表示はワーカーが次の進捗で上書きするため触らない
    # (訳したそばから元の文言へ戻るのを避ける)。
    def retranslate(self):
        self.drop_area.set_texts(tr(_DROP_PLACEHOLDER), tr(_DROP_HINT))
        # 選択中なら種別ごとの補足を出し直す (set_texts は未選択時しか貼り替えない)
        kind, _path = self._selection
        if kind == _KIND_VIDEO:
            self.drop_area.set_hint(tr(_DROP_HINT_VIDEO))
        elif kind == _KIND_PROJECT:
            self.drop_area.set_hint(tr(_DROP_HINT_PROJECT))
        self.input_edit.setPlaceholderText(
            tr("動画ファイルをここにドラッグ&ドロップ、または「参照...」"))
        self.browse_button.setText(tr("参照..."))
        self.resume_button.setText(tr("続きから"))
        self.resume_button.setToolTip(
            tr("保存した Timeline プロジェクトを一覧から選び、編集の続きを開きます"))
        self.run_button.setToolTip(tr("実行"))
        if not self._spinner_timer.isActive():
            self._spinner_message = tr("待機中")
            self.status_label.setText(tr("待機中"))

    # ===== 上部 40% の追従 (ver3 resolve15 §5.6-2) =====

    # D&D 領域を「タブページの高さ × 比率」に合わせる。
    # 子の固定高を変えるだけなので親の大きさは変わらず、再帰しない。
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_drop_zone_height()

    # D&D 領域の高さを決める。
    # 40% を守るより「下の部品 (続きから・実行・進捗・ラベル) が消えない」を優先する。
    # 実行ボタンが見えなくなる方が実害が大きいため (resolve15 §3-4 / Q3)。
    def _apply_drop_zone_height(self):
        cfg = theme.main_window_config(self._settings)
        minimum = cfg["drop_zone_min_height_px"]
        target = max(minimum, int(self.height() * cfg["drop_zone_ratio"]))
        layout = self.layout()
        if layout is not None:
            # 残りの部品が要る高さ = レイアウトの最小高 - D&D 領域が主張している高さ
            rest = layout.minimumSize().height() - self.drop_area.minimumHeight()
            if self.height() - target < rest:
                target = max(minimum, self.height() - rest)
        self.drop_area.setFixedHeight(target)

    # ===== 選択 (動画 / プロジェクトのどちらか 1 つ / ver3 resolve15 §5.6-3) =====

    # 入力動画を選択状態にする (相手側 = プロジェクトの選択は消える)
    def _select_video(self, path):
        self._selection = (_KIND_VIDEO, path)
        self.input_edit.setText(path)
        self.drop_area.set_selection(
            os.path.basename(path), path, tr(_DROP_HINT_VIDEO))

    # 保存済みプロジェクトを選択状態にする (種別を確かめてから / resolve15 §5.6-5)。
    # MainWindow からも呼ぶため公開名にしている (種別違いの受け渡し / §5.7)。
    # ここは選択するだけで実行はしない (種別違いで相手のタブから回ってきた場合など)。
    # 戻り値: このタブで選択状態にできたか
    def select_project(self, path):
        if not path:
            return False
        ok, kind = confirm_project_kind(self, path, project_io.KIND_CLIP)
        if not ok:
            if kind:
                # 相手のタブへ回す (選択状態にするところまで。実行はしない)
                self.switch_tab_requested.emit(kind, path)
            return False
        self._selection = (_KIND_PROJECT, path)
        self.input_edit.clear()
        self.drop_area.set_selection(
            os.path.basename(path), path, tr(_DROP_HINT_PROJECT))
        return True

    # 一覧の「開く」(ダブルクリック) で選ばれたプロジェクトをそのまま再開する
    # (ver12 resolve2-add §12)。以前は選択状態にするだけで、続けて「実行」を
    # 押す必要があった。アーカイブ用タブ (_on_library_open) と同じ流れにそろえる。
    # 種別違いで相手のタブへ回したときは、そちらで選択するだけにとどめる。
    def _open_project(self, path):
        if self.select_project(path):
            self._on_run()

    # 選択を取り消して案内文へ戻す (× ボタン / resolve15 C4)
    def _clear_selection(self):
        self._selection = (None, "")
        self.input_edit.clear()
        self.drop_area.clear()
        self.status_label.setText(tr("待機中"))

    # 隠した入力欄が直接編集されたとき (show_file_row = true のときだけ起きる)
    def _on_input_edited(self):
        path = self.input_edit.text().strip()
        if path:
            self._select_video(path)
        elif self._selection[0] == _KIND_VIDEO:
            self._clear_selection()

    # スピナーを1コマ進めて status_label を更新する (QTimer 駆動)
    def _tick_spinner(self):
        frame = _SPINNER_FRAMES[self._spinner_index % len(_SPINNER_FRAMES)]
        self._spinner_index += 1
        self.status_label.setText(f"{frame} {self._spinner_message}")

    # 入力動画をファイルダイアログで選択する (show_file_row = true のときだけ押せる)
    def _on_browse(self):
        start_dir = self._settings.get("general", {}).get("video_directory", "")
        path, _ = QFileDialog.getOpenFileName(
            self, tr("入力動画を選択"), start_dir, tr(_VIDEO_FILE_FILTER)
        )
        if path:
            self._select_video(path)

    # ===== ドラッグ&ドロップによる入力動画選択 (resolve12) =====

    # ドラッグされたものが単一のローカル動画ファイルのときのみ受理を通知する
    # 受理できるあいだは D&D 領域の枠をアクセント色にする (ver3 resolve15 C3)
    def dragEnterEvent(self, event):
        if self._is_acceptable_drop(event):
            self.drop_area.set_drop_active(True)
            event.acceptProposedAction()
        else:
            event.ignore()

    # ドラッグが領域から出たら枠を戻す
    def dragLeaveEvent(self, event):
        self.drop_area.set_drop_active(False)
        super().dragLeaveEvent(event)

    # ドロップされたファイルを受け取る
    # 動画もプロジェクトも「選ぶだけ」。長い処理は実行ボタンで明示的に始めさせる
    # (ver3 resolve15 §5.6-5)。
    def dropEvent(self, event):
        self.drop_area.set_drop_active(False)
        project = self._dropped_project_path(event)
        if project:
            self.select_project(project)
            event.acceptProposedAction()
            return
        path = self._dropped_video_path(event)
        if path:
            self._select_video(path)
            event.acceptProposedAction()
        else:
            event.ignore()

    # ドロップ内容が受理可能か判定する (実行中でないこと・拡張子)
    def _is_acceptable_drop(self, event):
        # 実行中は入力書き換えを避けるためドロップを受け付けない
        if self._worker is not None and self._worker.isRunning():
            return False
        return (self._dropped_video_path(event) is not None
                or self._dropped_project_path(event) is not None)

    # MIME からローカル動画ファイルパスを1件取り出す (非対応なら None)
    def _dropped_video_path(self, event):
        mime = event.mimeData()
        if not mime.hasUrls():
            return None
        for url in mime.urls():
            local = url.toLocalFile()
            if local and os.path.splitext(local)[1].lower() in _VIDEO_EXTENSIONS:
                return local
        return None

    # ===== 編集の続き (保存済みプロジェクトの再編集 / ver3 resolve7 §5.11) =====

    # 履歴を読み直す (setting.json timeline.project.recent)。
    # 「編集の続き」行は無くなった (ver3 resolve15 C5) ため画面には出さないが、
    # 一覧画面へ最新の履歴を渡すために設定そのものは読み直す必要がある。
    def _refresh_recent_projects(self):
        self._settings = load_settings()

    # 一覧画面を開く (ver3 resolve9 §5.12 / ver3 resolve15 C6 で「続きから」の動作)。
    # 「開く」(ダブルクリック) で選ばれたら、そのまま再開する (ver12 resolve2-add §12)。
    # 以前は選択状態にするだけ (resolve15 §3-6) で、続けて「実行」を押す必要があった。
    def _open_library(self):
        self._refresh_recent_projects()
        if not timeline_config(self._settings)["project"]["library"]["enabled"]:
            # 一覧を無効にしている設定でもボタンが死ににならないよう、
            # ファイル選択ダイアログへ落とす (選んだら一覧の「開く」と同じく再開する)
            path = self._browse_project()
            if path:
                self._open_project(path)
            return
        dialog = ProjectLibraryDialog(project_io.KIND_CLIP, self._settings, parent=self)
        # 再開は一覧画面を閉じきってから始める。開いたまま始めると、自動保存の確認や
        # 編集画面が閉じかけの一覧画面と重なる。
        chosen = []
        dialog.open_requested.connect(chosen.append)
        dialog.changed.connect(self._refresh_recent_projects)
        dialog.exec()
        self._refresh_recent_projects()
        if chosen:
            self._open_project(chosen[-1])

    # プロジェクトファイルを直接選ぶ (初期フォルダ: project_dir → 出力先)
    def _browse_project(self):
        timeline_cfg = self._settings.get("timeline", {}) or {}
        start_dir = (timeline_cfg.get("project_dir", "")
                     or (self._settings.get("general", {}) or {}).get(
                         "output_directory", ""))
        path, _ = QFileDialog.getOpenFileName(
            self, tr("Timeline プロジェクトを選択"), start_dir, PROJECT_FILE_FILTER)
        return path

    # 自動保存が本体より新しければ、そちらから復元するか尋ねる (ver3 resolve7 §5.9)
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
    def _start_resume(self, project_path):
        # 設定を最新化 (settings_window で変更された可能性に備える)
        self._settings = load_settings()
        register_fonts_in_dir(resolve_fonts_dir(self._settings))

        # 自動保存が残っていれば復元するか尋ねる (自動保存が無効なら何も起きない)
        restore_path = self._resolve_autosave(project_path)

        # Timeline 編集画面フック (再編集は Timeline モード専用の経路)
        self._timeline_bridge = TimelineReviewBridge(parent_window=self)
        # 見つからない素材の再リンク画面フック
        self._relink_bridge = MediaRelinkBridge(self._settings, parent_window=self)
        # ぼかしを掛けられなかったときの確認フック (ver5 resolve2 §5.9)
        self._blur_failure_bridge = BlurFailureBridge(parent_window=self)
        self._watermark_bridge = WatermarkConfirmBridge(parent_window=self)
        self._worker = ProjectResumeWorker(
            project_path, self._settings, self._timeline_bridge,
            relink_callback=self._relink_bridge, restore_path=restore_path,
            parent=self, blur_failure_callback=self._blur_failure_bridge,
            points=self._points,
            watermark_confirm_callback=self._watermark_bridge)
        self._worker.progress.connect(self._on_progress)
        self._worker.finished_ok.connect(self._on_finished_ok)
        self._worker.cancelled.connect(self._on_cancelled)
        self._worker.failed.connect(self._on_failed)

        self._spinner_message = tr("プロジェクトを読み込み中...")
        self._set_running(True)
        self._worker.start()

    # MIME から保存済み Timeline プロジェクトのパスを1件取り出す (非対応なら None)
    # 判定は setting.json の接尾辞 (timeline.project_suffix) に一致すること。
    def _dropped_project_path(self, event):
        mime = event.mimeData()
        if not mime.hasUrls():
            return None
        suffix = timeline_config(self._settings)["project_suffix"].lower()
        for url in mime.urls():
            local = url.toLocalFile()
            if local and local.lower().endswith(suffix) and os.path.exists(local):
                return local
        return None

    # 実行ボタン押下: 選ばれているものに応じて経路を分ける (ver3 resolve15 §5.6-4)。
    # 動画なら従来のパイプライン、プロジェクトなら「編集の続き」。
    def _on_run(self):
        kind, path = self._selection
        if kind is None:
            QMessageBox.warning(
                self, tr("入力エラー"),
                tr("動画ファイルをドラッグ&ドロップするか、"
                   "「続きから」でプロジェクトを選んでください。"))
            return
        if kind == _KIND_PROJECT:
            if not os.path.exists(path):
                QMessageBox.warning(
                    self, tr("開けません"),
                    tr("プロジェクトファイルが見つかりません。\n{path}", path=path))
                return
            self._start_resume(path)
            return
        if not os.path.exists(path):
            QMessageBox.warning(self, tr("入力エラー"),
                                tr("存在する入力動画を指定してください。"))
            return
        self._run_pipeline(path)

    # 入力動画からのパイプラインをワーカースレッドで起動する
    # (旧 _on_run の入力チェック以降をそのまま移したもの / resolve15 §5.6-4)
    def _run_pipeline(self, input_path):
        # 設定を最新化 (settings_window で変更された可能性に備える)
        self._settings = load_settings()

        # 追加フォント(settings/fonts)を Qt へ登録し、編集画面の一覧へ反映する (resolve16 §4.2)
        register_fonts_in_dir(resolve_fonts_dir(self._settings))
        subtitle_cfg = self._settings.get("subtitle", {})

        # 字幕編集画面フック (メインスレッドでダイアログを開く橋渡し)
        # テロップ個別フォント/サイズの既定値・選択肢を渡す (resolve16 §4.4)
        self._bridge = SubtitleReviewBridge(
            parent_window=self,
            default_font=subtitle_cfg.get("font_family", ""),
            default_size=subtitle_cfg.get("font_size", None),
            font_families=list(QFontDatabase.families()),
        )
        # 音量解析・カット閾値確認フック (resolve7)
        self._volume_bridge = VolumeThresholdBridge(parent_window=self)

        # Timeline 編集画面フック (ver3)。Timeline モードのときだけ注入する。
        # 従来モードでは注入せず、既存の字幕編集画面がそのまま使われる (R2)。
        self._timeline_bridge = (
            TimelineReviewBridge(parent_window=self)
            if is_timeline_mode(self._settings) else None
        )
        # ぼかしを掛けられなかったときの確認フック (ver5 resolve2 §5.9)。
        # 注入しないと「ぼかせないまま出力」を止める手段が無くなるため常に渡す。
        self._blur_failure_bridge = BlurFailureBridge(parent_window=self)
        # ポイント不足で透かしが入るときの確認フック (ver5 resolve §5.6 R12)
        self._watermark_bridge = WatermarkConfirmBridge(parent_window=self)

        self._worker = PipelineWorker(
            input_path, self._settings, self._bridge,
            volume_callback=self._volume_bridge,
            timeline_callback=self._timeline_bridge, parent=self,
            blur_failure_callback=self._blur_failure_bridge,
            points=self._points,
            watermark_confirm_callback=self._watermark_bridge,
        )
        self._worker.progress.connect(self._on_progress)
        self._worker.finished_ok.connect(self._on_finished_ok)
        self._worker.cancelled.connect(self._on_cancelled)
        self._worker.failed.connect(self._on_failed)

        self._spinner_message = tr("処理開始...")
        self._set_running(True)
        self._worker.start()

    # 実行中の UI 状態を切り替える
    def _set_running(self, running):
        self.run_button.setEnabled(not running)
        # 隠している行も状態は揃えておく (show_file_row = true で出したときのため)
        self.browse_button.setEnabled(not running)
        self.input_edit.setEnabled(not running)
        # 続きから / D&D 領域の × (ver3 resolve15)。実行中は選択を変えさせない。
        self.resume_button.setEnabled(not running)
        self.drop_area.set_busy(running)
        if not running:
            # 編集画面で保存されていれば履歴が増えているため作り直す
            self._refresh_recent_projects()
        # 実行中のみスピナーを回す
        if running:
            self._spinner_timer.start()
        else:
            self._spinner_timer.stop()
        # タブ外の設定ボタンを無効化するため親へ通知する (resolve4 §5.7-4)
        self.running_changed.emit(running)

    # 進捗更新 (メインスレッド)
    # ラベルはスピナーが描画するためメッセージ更新のみ行う (ちらつき防止)
    def _on_progress(self, ratio, label):
        self.progress_bar.setValue(int(ratio * 100))
        self._spinner_message = label

    # 正常終了
    def _on_finished_ok(self, output_path):
        self._set_running(False)
        self.progress_bar.setValue(100)
        self.status_label.setText(tr("完了: {path}", path=output_path))
        QMessageBox.information(self, tr("完了"),
                                tr("処理が完了しました。\n{path}", path=output_path))

    # ユーザーキャンセルによる中断 (異常終了ではない)
    def _on_cancelled(self):
        self._set_running(False)
        self.status_label.setText(tr("中断しました (字幕編集をキャンセル)"))
        QMessageBox.information(self, tr("中断"),
                                tr("字幕編集がキャンセルされたため処理を中断しました。"))

    # 異常終了
    def _on_failed(self, message):
        self._set_running(False)
        self.status_label.setText(tr("エラーで停止しました"))
        QMessageBox.critical(self, tr("エラー"),
                             tr("処理に失敗しました。\n{message}", message=message))


# GUI ランチャ本体 (タブホスト)
# request17 / flow17 R0: メイン画面を QTabWidget 化し、クリップ用/アーカイブ切り抜き用を
# タブで切り分ける。アプリ級の自動更新チェックは本ウィンドウが担う。
class MainWindow(QWidget):

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Stretheus")
        # 自動更新チェックの ON/OFF 判定に使用する設定
        self._settings = load_settings()
        # 自動更新ワーカー参照 (GC 防止)
        self._update_check_worker = None
        self._update_download_worker = None
        self._update_progress = None
        # ネイティブ背景効果は表示後 (winId() が有効になってから) に 1 度だけ要求する
        self._backdrop_requested = False
        # 設定画面の参照を保持する (ガベージコレクトによる即時クローズを防ぐ / resolve4 M3)
        self._settings_window = None
        # サブスクリプション画面の参照 (同上 / ver6 resolve2 §4.2)
        self._subscription_window = None
        # 支払いの反映待ち (ver9 resolve17 §4.2)。最大 180 秒走るため、
        # サブスクリプション画面ではなくメイン画面が持つ。
        self._activation_worker = None
        # 実行中のタブ (resolve4 §5.7-4)。空でないあいだ設定ボタンを無効化する。
        self._running_tabs = set()
        # 加入済みの印の種類 ("twitch" / "stripe" / 未加入は "")。
        # テーマ貼り替え時に描き直すため保持する (ver6 resolve2 §4.2)。
        self._subscription_kind = ""
        # ポイント (ver5 resolve §5.4)。プロセス全体で 1 つだけ持ち、
        # 出力処理・残高表示・アカウントタブで共有する (§6.4 のリフレッシュ直列化)。
        self._points = services_config.shared_points(self._settings)
        # ログ送信 (request1 / resolve1 §6)。停止要求を 1 箇所で受けるため、
        # 画面と出力処理が同じ実体を見る。
        self._log_sender = services_config.shared_log_sender(self._settings)
        self._log_worker = None
        # 起動時の 1 回目を 1 度だけ走らせるための印 (§13 Q1)
        self._log_flush_started = False
        self._build_ui()
        # 言語切替の通知を購読する (ver8 resolve §5)。
        # メイン画面は起動中ずっと生きているため解除は要らない。
        i18n.subscribe(self._retranslate)
        # 初期サイズ (ver3 resolve15 §5.7)。
        # 従来は中身に合わせて開いていたが、クリップ用タブの D&D 領域を
        # 「タブページの高さの 40%」にするには基準になる高さが要る。
        window_cfg = theme.main_window_config(self._settings)
        self.resize(window_cfg["width_px"], window_cfg["height_px"])
        # タブの中身の外 (タブバーの帯など) へ落とされたぶんを拾う (resolve15 C3)
        self.setAcceptDrops(True)

        # ガラスモーフィズム (ver3 resolve3 §5.9)
        # 背景のグラデーションを描き、OS の明暗切り替えに追随する。
        theme.install_window_background(self)
        theme.watch_color_scheme(QApplication.instance(), self._on_theme_changed,
                                 self._settings)

    # OS のライト/ダーク設定が切り替わったときの貼り替え (R8 / resolve3 §5.10-2)
    # QSS・パレット・自前描画の色キャッシュを作り直して再描画するだけで、
    # 編集中の状態 (Timeline の内容・選択・Undo 履歴) は一切失われない。
    def _on_theme_changed(self):
        app = QApplication.instance()
        before = theme.mode(self._settings)
        theme.invalidate_cache()
        after = theme.mode(self._settings)
        _logger.info("OS の配色が変わったためテーマを貼り替えます: %s → %s",
                     "ライト" if before == "light" else "ダーク",
                     "ライト" if after == "light" else "ダーク")
        theme.apply(app, self._settings)
        # タイトルバーの明暗も追随させる
        self._backdrop_requested = False
        self._apply_native_backdrop()
        # QPixmap へ焼き込んだアイコンはテーマ追随しないため描き直す (resolve4 §5.10-3)
        self.clip_tab.refresh_theme()
        self.archive_tab.refresh_theme()
        self._refresh_settings_icon()
        self._sync_language_combo_height()
        # 加入済みの印も QPixmap へ焼き込むため描き直す (ver6 resolve2 §4.2)。
        # Twitch のブランド色は変わらないが、Stripe の success はテーマに追随する。
        if self._subscription_kind:
            self.subscription_button.setIcon(
                theme.check_icon(self._subscription_kind, self._settings))
        theme.refresh_all_windows(app)

    # 表示後にネイティブのすりガラスを要求する (resolve3 §5.4)
    # winId() が有効になってからでないと DWM へ渡せないため showEvent で行う。
    def showEvent(self, event):
        super().showEvent(event)
        self._apply_native_backdrop()
        self._sync_language_combo_height()

    # 言語ドロップダウンの高さを設定ボタンへ揃える (ver8 resolve §5)。
    # QSS が当たる前 (_build_ui の時点) はボタンの sizeHint が本来より大きいため、
    # 表示後に測り直す。テーマ貼り替えで余白が変わったときも呼び直す。
    def _sync_language_combo_height(self):
        height = self.settings_button.height() or self.settings_button.sizeHint().height()
        if height > 0:
            self.language_combo.setFixedHeight(height)

    # ネイティブ背景効果を 1 度だけ要求する (失敗してもグラデーション背景で成立する)
    def _apply_native_backdrop(self):
        if self._backdrop_requested:
            return
        self._backdrop_requested = True
        theme.apply_native_backdrop(self, self._settings)

    # タブを構築する (現行クリップ機能 + アーカイブ切り抜き)
    def _build_ui(self):
        root = QVBoxLayout(self)
        self.tabs = QTabWidget()
        # クリップ用タブ (現行機能を無改変移設)
        self.clip_tab = ClipTabWidget(points=self._points)
        self.tabs.addTab(self.clip_tab, tr("クリップ用"))
        # アーカイブ切り抜き用タブ (R0: 準備中)
        self.archive_tab = ArchiveTabWidget(points=self._points)
        self.tabs.addTab(self.archive_tab, tr("アーカイブ切り抜き用"))
        # 先頭 (クリップ用) タブ選択時のみペイン左上を四角にする (resolve4 M1)
        theme.bind_tab_pane_corner(self.tabs)

        # 設定ボタンはタブの外 (右上) へ置く (resolve4 M3)。
        # タブ内に置くとそのタブを選んでいる間しか設定を開けないため、
        # どのタブを選んでいても開けるようコーナーウィジェットにする。
        self.settings_button = QPushButton()
        self.settings_button.setIconSize(QSize(theme.BUTTON_ICON_PX, theme.BUTTON_ICON_PX))
        self.settings_button.setToolTip(tr("設定"))
        theme.mark_icon_button(self.settings_button)
        self.settings_button.clicked.connect(self._on_open_settings)
        # サブスクリプション画面を開くボタン (ver6 resolve2 §2.1 / 要望 A)。
        # 設定ボタンの左へ置く。加入済みなら押せなくし、文言の左へチェックマークを出す。
        self.subscription_button = QPushButton(tr("サブスクリプション"))
        self.subscription_button.setIconSize(
            QSize(theme.BUTTON_ICON_PX, theme.BUTTON_ICON_PX))
        self.subscription_button.setToolTip(tr("サブスクリプションの登録"))
        self.subscription_button.clicked.connect(self._on_open_subscription)
        # 残高インジケータ (ver5 resolve §5.6 R11)。設定ボタンの左へ並べる。
        self.points_indicator = PointsIndicator(self._points, self._settings)
        # 加入状態は残高の応答 (GET /api/points) だけで分かる。読む場所を増やさず、
        # インジケータが取った値を購読する (ver6 resolve2 §4.2)。
        self.points_indicator.balance_changed.connect(self._refresh_subscription_button)
        # 起動時のログ送信は残高取得 (BalanceWorker) の後へ回す (resolve1 §13 Q1)。
        # 起動直後に HTTP を 2 本並べない。
        self.points_indicator.balance_changed.connect(self._on_balance_for_log_flush)

        # 表示言語の切替 (ver8 resolve §5)。設定ボタンと同じ帯の左端へ置く。
        # タブバーと同じ高さの左コーナーへ入れるため、設定ボタンと高さが揃う。
        self.language_combo = QComboBox()
        self.language_combo.setToolTip(tr("表示言語"))
        for code in i18n.SUPPORTED_LANGUAGES:
            self.language_combo.addItem(i18n.LANGUAGE_NAMES[code], code)
        self.language_combo.setCurrentIndex(
            self.language_combo.findData(i18n.language()))
        # 選んだ項目で幅が動かないよう、最も長い表示名に合わせた幅を確保する。
        # 高さは QSS が当たってから設定ボタンへ揃える (_sync_language_combo_height)。
        self.language_combo.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.language_combo.currentIndexChanged.connect(self._on_language_changed)

        # コーナーへ直接置くとボタンの下辺がペインへ接するため、
        # 余白付きの入れ物で包んでから渡す (ver3 resolve15 D1)。
        theme.install_tab_corner(
            self.tabs,
            [self.points_indicator, self.subscription_button, self.settings_button],
            spacing=theme.BUTTON_ICON_PX // 2)
        # 左コーナー (タブバーの左) へ言語ドロップダウンを置く。
        # 右コーナーと同じ入れ物で包むので、下辺の余白も揃う。
        theme.install_tab_corner(
            self.tabs, self.language_combo, corner=Qt.TopLeftCorner,
            spacing=theme.BUTTON_ICON_PX // 2)
        self._refresh_settings_icon()
        # インジケータの生成中に流れた 1 回目は購読前のため取りこぼす。
        # 手元に残っている値で初期状態を作っておく (通信はしない)。
        self._refresh_subscription_button(self._points.last_balance())

        # どちらかのタブが実行中なら設定ボタンを無効化する (resolve4 §5.7-4 / 回答 Q1)
        self.clip_tab.running_changed.connect(
            lambda running: self._on_tab_running_changed("clip", running))
        self.archive_tab.running_changed.connect(
            lambda running: self._on_tab_running_changed("archive", running))

        # 種別違いのプロジェクトを選んだら相手のタブへ回す (ver3 resolve9 §3-4)
        self.clip_tab.switch_tab_requested.connect(self._switch_to_kind)
        self.archive_tab.switch_tab_requested.connect(self._switch_to_kind)

        root.addWidget(self.tabs)

        # チュートリアルが指し示す部品 (ver15 resolve §3.1 / S2)。
        # タブ 1 枚ぶんの矩形はタブバーから採るため、タブバー自体も登録する
        # (QTabWidget はタブごとのウィジェットを持たない)。
        tutorial_registry.register_targets({
            "main.window": self,
            "main.tabs": self.tabs,
            "main.tab_bar": self.tabs.tabBar(),
            "main.settings_button": self.settings_button,
            "main.subscription_button": self.subscription_button,
            "main.points_indicator": self.points_indicator,
            "main.language_combo": self.language_combo,
        })

    # 種別違いのプロジェクトを、その種別のタブの選択状態へ移す (ver3 resolve9 §3-4)
    # 実行はしない (選択状態にするところまで)。長い処理は各タブで明示的に始めさせる。
    # クリップ用タブは「編集の続き」行を持たなくなったため、タブ共通の受け口
    # select_project を呼ぶ (ver3 resolve15 §5.7)。
    def _switch_to_kind(self, kind, project_path):
        tab = (self.archive_tab if kind == project_io.KIND_ARCHIVE else self.clip_tab)
        selector = getattr(tab, "select_project", None)
        if selector is None:
            return
        self.tabs.setCurrentWidget(tab)
        selector(project_path)

    # ===== 画面のどこへ落としても受け取る (ver3 resolve15 C3) =====
    #
    # タブの中身 (ClipTabWidget) が受理したものはここまで来ない。
    # ここへ来るのはタブバーの帯など「タブの外側」へ落とされたぶんだけで、
    # それを現在のタブへ回す。受け口を持たないタブ (アーカイブ用) では無視される。

    def dragEnterEvent(self, event):
        self._forward_drag("dragEnterEvent", event)

    def dropEvent(self, event):
        self._forward_drag("dropEvent", event)

    # 現在のタブの同名ハンドラへ渡す (無ければ受け取らない)
    def _forward_drag(self, handler_name, event):
        handler = getattr(self.tabs.currentWidget(), handler_name, None)
        if handler is None:
            event.ignore()
            return
        handler(event)

    # 設定画面を開く (別ウィンドウとして表示する)
    # resolve4 M3: ClipTabWidget から移設。どのタブを選んでいても開ける。
    def _on_open_settings(self):
        # 既に開いている場合は前面に出すだけ
        if self._settings_window is not None and self._settings_window.isVisible():
            self._settings_window.raise_()
            self._settings_window.activateWindow()
            return
        # 取得データの置き場は実行中に変えさせない (ver17 resolve §4.6)。
        # 設定画面は実行中かどうかを自分では知らないため、ここから教える。
        # 設定ボタン自体は実行中は無効だが、開いたままにして実行を始めることはできる。
        self._settings_window = SettingsWindow(
            is_busy=lambda: bool(self._running_tabs))
        # アカウントタブでログイン / ログアウトされた可能性があるため、
        # 閉じたら残高インジケータを作り直す (ver5 resolve §5.6)。
        #
        # destroyed ではなく closed を使う (ver9 resolve17 §1.6)。
        # この画面は WA_DeleteOnClose を設定しておらず、上の参照が生き続けるため
        # destroyed は閉じた時点では飛ばない (飛ぶのは次回オープン時か終了時)。
        self._settings_window.closed.connect(
            lambda: self.points_indicator.reload())
        self._settings_window.show()

    # サブスクリプション画面を開く (ver6 resolve2 §4.2 / 要望 A)
    # 設定画面と同じ流儀。既に開いていれば前面に出すだけ。
    def _on_open_subscription(self):
        if self._subscription_window is not None and self._subscription_window.isVisible():
            self._subscription_window.raise_()
            self._subscription_window.activateWindow()
            return
        self._subscription_window = SubscriptionWindow(self._points, self._settings)
        # 画面を開いたままログインで加入が判明した場合にも印を付ける。
        self._subscription_window.subscription_changed.connect(
            lambda: self.points_indicator.refresh(force=True))
        # 支払いの反映待ちはメイン画面が引き取る (ver9 resolve17 §4.2)。
        # 画面側で待つと、閉じた時点で待ち合わせが消えてしまう。
        self._subscription_window.checkout_started.connect(self._start_activation_wait)
        # 「main_window に戻ってきた際に」加入状態を反映する (要望 ①後 / ②後)。
        # ログイン / 支払いはブラウザ側で進むため、閉じた時点で取り直す。
        #
        # destroyed ではなく closed を使う (ver9 resolve17 §1.2)。
        # destroyed は閉じた時点では飛ばないため、ここが長らく機能していなかった。
        self._subscription_window.closed.connect(
            lambda: self.points_indicator.reload())
        self._subscription_window.show()

    # ---- 支払いの反映待ち (ver9 resolve17 §4.2) ---------------------------
    # サブスクリプション画面ではなく**メイン画面が持つ**。
    # 親をメイン画面にすることで、画面を閉じてもスレッドが道連れにならず、
    # 支払いの反映を最後まで待てる。
    def _start_activation_wait(self):
        if self._activation_worker is not None and self._activation_worker.isRunning():
            return
        # BillingService は PointsService を共有するため、画面側と状態が分かれない
        # (持つのは契約情報のキャッシュだけで、加入判定は残高を見る)。
        # 画面が閉じたあとも使うため、画面の属性へは依存させない。
        billing = BillingService(self._points, self._settings)
        self._activation_worker = ActivationWorker(billing, parent=self)
        self._activation_worker.done.connect(self._on_activation_done)
        self._activation_worker.start()

    def _on_activation_done(self, activated):
        # 画面が開いたままなら結果を渡す (注記と手続き中フラグを戻す)。
        window = self._subscription_window
        if window is not None and isValid(window) and window.isVisible():
            window.apply_activation(activated)

        if not activated:
            # 支払いを取りやめた場合もここへ来る。失敗とは書かない。
            return
        # 残高を取り直す。ボタンの印と可否は balance_changed 経由で付く。
        self.points_indicator.refresh(force=True)

    # 加入状態をサブスクリプションボタンへ反映する (ver6 resolve2 §4.2 / 要望 ①後 ②後)
    #
    # 加入済みなら押せなくし、文言の左へ種別ごとの色のチェックマークを出す。
    #   Twitch サブ … #9147FF (Twitch のブランド色)
    #   Stripe      … テーマの success
    # 残高が取れていない (未ログイン・オフライン) ときは印を出さず押せるままにする。
    # この画面のボタンは入口であって関門ではなく、加入済みかどうかの正しい判断は
    # サブスクリプション画面が契約情報と加入種別をそろえてから行う。
    def _refresh_subscription_button(self, balance):
        self._subscription_kind = theme.subscription_check_kind(balance)
        subscribed = bool(self._subscription_kind)
        self.subscription_button.setIcon(
            theme.check_icon(self._subscription_kind, self._settings)
            if subscribed else QIcon())
        self.subscription_button.setEnabled(not subscribed and not self._running_tabs)
        self.subscription_button.setToolTip(
            tr("サブスクリプションに加入済みです") if subscribed
            else tr("サブスクリプションの登録"))

    # タブの実行状態が変わったときに設定ボタンの可否を更新する (resolve4 §5.7-4)
    # 実行中のタブを集合で持つのは、一方が終わってももう一方が実行中なら
    # 有効化してはいけないため (bool 1 個だと取りこぼす)。
    def _on_tab_running_changed(self, tab_key, running):
        if running:
            self._running_tabs.add(tab_key)
            # 利用者の操作を優先する (request1 R3)。送信フェーズを打ち切り、
            # sending に残った分は waiting へ戻る。
            self._log_sender.request_stop()
        else:
            self._running_tabs.discard(tab_key)
            # 出力が終わると残高が動くため取り直す (ver5 resolve §5.6)
            self.points_indicator.refresh(force=True)
            # 出力が終わって操作可能に戻ったのでログを送る (resolve1 §6.2 T2)
            self._log_sender.allow()
            if self._telemetry_config().get("flush_after_export", True):
                QTimer.singleShot(_LOG_FLUSH_DELAY_MS, self._start_log_flush)
        self.settings_button.setEnabled(not self._running_tabs)
        # 実行中は加入状態を変えさせない (ver6 resolve2 §2.1)。
        # 走っている予約の透かし判定は予約時にサーバーが決めた値で固定されるため、
        # 途中で加入されると画面の表示と実際の出力が食い違う。
        self.subscription_button.setEnabled(
            not self._running_tabs and not self._subscription_kind)

    # ===== ログ送信 (request1 / resolve1 §6) =====

    def _telemetry_config(self):
        config = self._settings.get("telemetry", {})
        return config if isinstance(config, dict) else {}

    # 残高が取れた (= 起動直後の通信が終わった) ので 1 回目を予約する。
    # 残高は定期更新でも飛んでくるため、起動時の 1 回だけに絞る。
    def _on_balance_for_log_flush(self, _balance):
        if self._log_flush_started:
            return
        self._log_flush_started = True
        if self._telemetry_config().get("flush_on_startup", True):
            QTimer.singleShot(_LOG_FLUSH_DELAY_MS, self._start_log_flush)

    # 送信ワーカーを最低優先度で起動する。
    # 利用者が何か実行中なら始めない (始めても 1 件目で打ち切られる)。
    def _start_log_flush(self):
        if self._running_tabs or not self._log_sender.enabled:
            return
        if self._log_worker is not None and self._log_worker.isRunning():
            return

        self._log_sender.allow()
        self._log_worker = LogFlushWorker(self._log_sender, parent=self)
        self._log_worker.finished_with.connect(self._on_log_flush_finished)
        self._log_worker.start_low()

    # 送信結果は画面へ出さない。ログ送信の失敗は利用者の問題ではない。
    def _on_log_flush_finished(self, result):
        if result is not None and (result.sent or result.failed):
            _logger.info("ログ送信: %s", result)

    # ===== 表示言語の切替 (ver8 resolve §5) =====

    # ドロップダウンで言語が変わったとき。
    # setting.json へ保存してから i18n へ反映し、開いている画面の文言を貼り替える。
    # テーマ貼り替え (_on_theme_changed) と同じ方針で、編集中の状態は失わない。
    def _on_language_changed(self, index):
        code = self.language_combo.itemData(index)
        if not code or code == i18n.language():
            return
        # 保存に失敗しても表示だけは切り替える (次回起動で戻るだけで操作は妨げない)
        try:
            self._settings.setdefault("ui", {})["language"] = code
            save_settings(self._settings)
        except OSError:
            _logger.exception("表示言語の保存に失敗しました: %s", code)
        # theme の設定キャッシュも言語を持っているため作り直す
        theme.invalidate_cache()
        # i18n.set_language が購読者 (各画面の retranslate) へ通知する
        i18n.set_language(code)

    # 文言を現在の言語へ貼り替える (i18n.subscribe で呼ばれる)。
    # 画面を作り直さないため、選択中のファイル・Timeline の内容・Undo 履歴は保たれる。
    # その場で開いていないダイアログは、次に開いたときに新しい言語で作られる。
    def _retranslate(self):
        self.tabs.setTabText(0, tr("クリップ用"))
        self.tabs.setTabText(1, tr("アーカイブ切り抜き用"))
        self.settings_button.setToolTip(tr("設定"))
        self.subscription_button.setText(tr("サブスクリプション"))
        self.language_combo.setToolTip(tr("表示言語"))
        # 加入状態によって文言が変わるため、専用の更新経路へ任せる
        self._refresh_subscription_button(self._points.last_balance())
        _retranslate_widget(self.clip_tab)
        _retranslate_widget(self.archive_tab)
        _retranslate_widget(self.points_indicator)
        # 開いたままの別ウィンドウも追従させる
        _retranslate_widget(self._settings_window)
        _retranslate_widget(self._subscription_window)

    # 設定ボタンのアイコンを現在のテーマ色で描き直す (resolve3 §5.10-2)
    def _refresh_settings_icon(self):
        if theme.is_enabled():
            icon_color = theme.color("text.primary")
        else:
            # ui.theme = "system" では従来どおりパレットのボタン文字色を使う
            icon_color = self.settings_button.palette().color(QPalette.ButtonText)
        self.settings_button.setIcon(theme.glyph_icon(theme.SETTINGS_GLYPH, icon_color))

    # ===== 自動更新 (request_autoupdate.md §6) =====

    # 起動時の更新チェックを開始する (設定 ON 時のみ / 非ブロッキング)
    def start_update_check(self):
        if not self._settings.get("general", {}).get("auto_update_check", True):
            return
        # 前回の更新が中途半端に終わっていないか先に確かめる (error 20261229 §6-R5)。
        # 食い違っているときは更新チェックをしない。同じダイアログを押し続けても
        # 直らない (本体 exe が置き換わらない) ため、やることを案内して終える。
        if self._warn_broken_update():
            return
        self._update_check_worker = UpdateCheckWorker(__version__, parent=self)
        self._update_check_worker.update_available.connect(self._on_update_available)
        self._update_check_worker.start()

    # 更新が中途半端に終わっていれば案内する (error 20261229 §6-R5)。
    #
    # 本体 exe (コード) と _internal (同梱データ) の版が食い違っている状態で、
    # 起動中に展開された痕跡である。この状態では直したはずの不具合が直っておらず、
    # 更新チェックも毎回「新版あり」と言い続けるため、原因と対処を伝える。
    # 案内したときは True を返す (呼び出し側は更新チェックを行わない)。
    def _warn_broken_update(self):
        broken = updater.find_broken_update(__version__)
        if not broken:
            return False
        QMessageBox.warning(
            self, tr("更新"),
            tr("前回の更新が完了していません（本体 {code} / 同梱物 {bundled}）。\n"
               "Stretheus をすべて終了してから、インストーラをもう一度実行してください。",
               code=broken["code"], bundled=broken["bundled"]),
        )
        return True

    # 新版検知: 確認ダイアログを表示し、同意時にダウンロードを開始する
    def _on_update_available(self, latest):
        tag = latest.get("tag", "")
        answer = QMessageBox.question(
            self, tr("更新の確認"),
            tr("新しいバージョン {tag} が公開されています。\n"
               "今すぐ更新しますか？（更新中はアプリが再起動されます）", tag=tag),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if answer != QMessageBox.Yes:
            return

        # ダウンロード進捗ダイアログ (キャンセル不可: 途中中断で不整合を避ける)
        self._update_progress = QProgressDialog(
            tr("更新プログラムをダウンロードしています..."), None, 0, 100, self
        )
        self._update_progress.setWindowTitle(tr("更新"))
        self._update_progress.setWindowModality(Qt.WindowModal)
        self._update_progress.setAutoClose(False)
        self._update_progress.setValue(0)
        self._update_progress.show()

        self._update_download_worker = UpdateDownloadWorker(
            latest["installer_url"], latest.get("sha256"), parent=self
        )
        self._update_download_worker.progress.connect(self._on_update_progress)
        self._update_download_worker.finished_ok.connect(self._on_update_downloaded)
        self._update_download_worker.failed.connect(self._on_update_download_failed)
        self._update_download_worker.start()

    # ダウンロード進捗 (百分率。-1 は総サイズ不明=不確定バー)
    def _on_update_progress(self, percent):
        if self._update_progress is None:
            return
        if percent < 0:
            self._update_progress.setRange(0, 0)  # 不確定 (ビジー) 表示
        else:
            self._update_progress.setRange(0, 100)
            self._update_progress.setValue(percent)

    # ダウンロード完了: インストーラを起動しアプリを終了する
    def _on_update_downloaded(self, installer_path):
        if self._update_progress is not None:
            self._update_progress.close()
        # 更新中にアプリを開き直されると、実行中の exe を置き換えられず更新が
        # 中途半端に終わる (error 20261229)。ここで必ず伝える。
        QMessageBox.information(
            self, tr("更新"),
            tr("更新プログラムを起動します。アプリを終了します。\n"
               "更新が終わるまで Stretheus を開かないでください。"),
        )
        try:
            updater.launch_installer(installer_path)
        except Exception as e:  # noqa: BLE001 (起動失敗も GUI へ通知)
            _logger.exception("更新プログラムの起動に失敗")
            QMessageBox.warning(
                self, tr("更新"),
                tr("更新プログラムの起動に失敗しました。\n{error}", error=e))
            return
        # インストーラが本体 exe を置き換えられるよう、確実に終了する
        # (error 20261229 §6-R4)。ウィンドウを閉じて closeEvent の後始末
        # (支払い待ちワーカーの停止) を通してから event loop を抜ける。
        # quit() だけでは残ったワーカー次第でプロセスが居座り、exe を掴み続けうる。
        self.close()
        QApplication.quit()

    # ダウンロード失敗: 通常起動を継続 (更新は次回に持ち越し)
    def _on_update_download_failed(self, message):
        if self._update_progress is not None:
            self._update_progress.close()
        QMessageBox.warning(
            self, tr("更新"),
            tr("更新のダウンロードに失敗しました。次回起動時に再試行します。\n{message}",
               message=message),
        )

    # 終了時の後始末 (ver9 resolve17 §4.2)
    #
    # 支払いの反映待ちは最大 180 秒走る。走ったままのスレッドを親ごと破棄すると
    # Qt が異常終了するため、中断を要求してから待ち合わせる。
    # ポーリングの 1 周 (既定 3 秒) で抜けるので、ここで長く待たされることはない。
    def closeEvent(self, event):
        worker = self._activation_worker
        if worker is not None and worker.isRunning():
            worker.requestInterruption()
            worker.wait(5000)
        super().closeEvent(event)


# アプリアイコン(app.ico)の実体パスを凍結/非凍結の双方で解決する
# 非凍結: このファイル(src/gui/main_window.py)と同階層の app.ico。
# 凍結(PyInstaller): datas で同梱した _internal/src/gui/app.ico を sys._MEIPASS 基準で解決する
#   (ffmpeg 同梱と同じ sys._MEIPASS 方式 / HowToRelease §3.2)。未配置なら None を返す。
def _resolve_app_icon_path():
    if getattr(sys, "frozen", False):
        base = os.path.join(getattr(sys, "_MEIPASS", ""), "src", "gui")
    else:
        base = os.path.dirname(os.path.abspath(__file__))
    icon_path = os.path.join(base, "app.ico")
    return icon_path if os.path.exists(icon_path) else None


# 旧版が残した取得データの回収を 1 度だけ尋ねる
# (docs/error/fromUser/resolve.md §6-6-6 / §8-2 7-7)
#
# 置き場を変えたため、旧版が溜めた分は使われないまま残る (開発端末では計 94 GB)。
# 自動では消さない。他ツールと共用しうる場所を含むうえ、
# 「気づいたら消えていた」は取得に何時間もかかる素材では許されないためである。
# 一度答えてもらったら覚えておき、二度と尋ねない。
def _offer_legacy_cleanup(settings, parent=None):
    download = settings.setdefault("archive", {}).setdefault("download", {})
    if download.get("legacy_cache_checked"):
        return
    try:
        items = legacy_cache.find_reclaimable(settings)
    except OSError:
        _logger.warning("旧データの確認に失敗しました (処理は続行します)")
        return
    if not items:
        # 無ければ黙って覚えるだけ (以後この確認は走らない)
        download["legacy_cache_checked"] = True
        download["work_dir_previous"] = ""
        _save_settings_quietly(settings)
        return

    total = sum(item["bytes"] for item in items)
    detail = "\n".join(
        f"  {item['label']} : {disk.human(item['bytes'])}\n    {item['path']}"
        for item in items)
    answer = QMessageBox.question(
        parent, tr("使われていないデータがあります"),
        tr("以前のバージョンが残した {size} のデータが見つかりました。\n"
           "現在は使っていないため、ゴミ箱へ送って空き容量を取り戻せます。\n\n"
           "{detail}\n\n"
           "ゴミ箱へ送りますか?", size=disk.human(total), detail=detail),
        QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
    # 「いいえ」でも覚える。毎回の起動で尋ねられる方が煩わしい。
    download["legacy_cache_checked"] = True
    # 直前の置き場も忘れる (ver17 resolve §4.5)。
    # 「いいえ」= 残すと決めた、「はい」= 回収した。どちらでも二度と尋ねない。
    download["work_dir_previous"] = ""
    if answer == QMessageBox.Yes:
        freed = legacy_cache.reclaim(items)
        QMessageBox.information(
            parent, tr("回収しました"),
            tr("{size} の空き容量を取り戻しました (ゴミ箱に入っています)。",
               size=disk.human(freed)))
    _save_settings_quietly(settings)


# 設定の保存に失敗しても起動を止めない (次回また尋ねるだけで済む)
def _save_settings_quietly(settings):
    try:
        save_settings(settings)
    except OSError:
        _logger.warning("設定を保存できませんでした (処理は続行します)")


# 致命的な例外を必ず記録し、分かる言葉で見せる (resolve.md §6-11)
#
# PyInstaller の windowed ビルドでは sys.stderr が None のため、
# 受けそこねた例外はログにもコンソールにも残らない。
# ここを通していれば、少なくとも「何が起きたか」は必ず残る。
def _log_fatal(error):
    try:
        _logger.critical("致命的なエラーで終了します", exc_info=error)
    except Exception:       # noqa: BLE001 (記録の失敗で二次被害を出さない)
        pass


# 起動を続けられない例外を利用者へ見せる。
# 容量不足だけは原因が明確なので、素の [Errno 28] ではなく対処の分かる文言にする。
# 受けそこねた例外を見せる。
#
# fatal : True  = このあとアプリが終わる (起動処理の失敗 / main の最後の砦)
#         False = 画面の操作中に出た例外。**アプリは動き続ける**
# PySide6 はスロット内の例外を exec() の外へ出さず、処理は続く。
# そこで「終了します」と出すのは嘘になるため、文言を分ける
# (2026-10-22 のセクション追加の報告で実際に誤った案内を出した)。
def _show_error_dialog(error, fatal):
    _log_fatal(error)
    if disk.is_no_space(error):
        message = disk.shortage_message(
            os.path.abspath(os.sep), disk.free_bytes(os.path.abspath(os.sep)), None)
    elif fatal:
        message = tr("予期しないエラーで終了します。\n{error}", error=error)
    else:
        message = tr("予期しないエラーが発生しました。\n"
                     "この操作は完了できませんでしたが、作業は続けられます。\n{error}",
                     error=error)
    try:
        QMessageBox.critical(None, tr("エラー"), message)
    except Exception:       # noqa: BLE001 (GUI を出せない状況でも落ちない)
        pass


# sys.excepthook 用 (スロット内などで受けそこねた例外。アプリは動き続ける)
def _show_fatal_error(_exc_type, error, _traceback):
    _show_error_dialog(error, fatal=False)


# twitch-dl を子プロセスとして動かす (multi-call / flow17 R3)
# 例外を**絶対に外へ出さない**のがこの関数の役目である (resolve.md §6-1)。
# 外へ出すと PyInstaller のクラッシュダイアログになり、
#   ・利用者には原因の分からない英語の窓が出る
#   ・モーダルなので閉じるまで親 (GUI) が待たされる
#   ・子にはロガーが無いため記録も残らない
# という三重の損をする。ここで受けて stdout と終了コードで親へ伝える。
def _run_twitchdl_child():
    from twitchdl.cli import cli

    sys.argv = ["twitch-dl", *sys.argv[2:]]  # `python -m twitchdl` 相当に整える
    _logger.info("twitch-dl 子プロセス開始: %s", " ".join(sys.argv[1:3]))
    try:
        cli()  # click グループ (standalone_mode=True で内部 sys.exit する)
    except SystemExit:
        # click の正常な終了経路 (ctx.exit / ClickException)。従来どおり素通りさせる。
        raise
    except BaseException as error:      # noqa: BLE001 (ダイアログを出さないため広く捕捉)
        no_space = disk.is_no_space(error)
        _logger.exception("twitch-dl 子プロセスが異常終了しました (容量不足=%s)", no_space)
        # 親は stdout を 1 行ずつ読んでいる (twitch_source._run)。
        # 人が読む行としても、親が種別を判定する行としても使えるようにする。
        try:
            sys.stdout.write(
                f"{_TWITCHDL_ERROR_MARK} {type(error).__name__}: {error}\n")
            sys.stdout.flush()
        except (OSError, AttributeError, ValueError):
            pass    # 書けなくても終了コードで伝わる
        sys.exit(_EXIT_DISK_FULL if no_space else _EXIT_CHILD_ERROR)
    return None


# 起動処理の本体 (例外の受けは main が行う)
def _main():
    started_at = time.monotonic()
    # 凍結配布物では twitch-dl を別バイナリにせず、本体exeを multi-call で twitchdl CLI として動かす。
    # これによりアップデート/インストール時に本体と一緒に twitch-dl も展開される (追加バイナリ不要 /
    # flow17 R3)。twitch_source が凍結時に [sys.executable, "__twitchdl__", ...] を起動する。
    if len(sys.argv) > 1 and sys.argv[1] == "__twitchdl__":
        return _run_twitchdl_child()

    # 起動中であることをインストーラへ知らせる (error 20261229 §6-R3)。
    # インストーラ (AppMutex) はこれを見て「終了してください」を出す。起動中のまま
    # 展開されると実行中の exe を置き換えられず、更新が中途半端に終わるためである。
    # **twitch-dl 子プロセスより後に置くこと** (子は本体 exe の multi-call 起動であり、
    # ここで mutex を作ると「アプリ起動中」と誤検知される)。
    updater.hold_app_mutex()

    # 受けそこねた例外を必ず記録する (resolve.md §6-11)。
    # PySide6 はスロット内の例外を exec() の外へ出さず、windowed ビルドでは
    # sys.stderr も None のため、ここを設定しないと**痕跡が何も残らない**。
    sys.excepthook = _show_fatal_error
    threading.excepthook = lambda args: _log_fatal(args.exc_value)

    app = QApplication(sys.argv)
    # 実行中ウィンドウ/タスクバーのアイコンを設定する (exe 埋め込みアイコンとは別管理)。
    # QApplication へ設定すると全トップレベルウィンドウの既定アイコンになる。
    # 未配置(None)なら従来どおり Qt 既定アイコンで起動する (後方互換)。
    icon_path = _resolve_app_icon_path()
    if icon_path:
        app.setWindowIcon(QIcon(icon_path))
    # 表示言語を反映する (ver8 resolve §4)。
    # 画面を 1 つも作る前に当てることで、起動時から選ばれている言語で表示される。
    settings = load_settings()
    # ログ送信 (request1 / resolve1 §6.2 T1)。画面を作る前にキューを用意し、
    # 前回がクラッシュで終わっていればそれも記録する。送信はまだ行わない。
    telemetry.configure(settings)
    i18n.apply(settings)
    # ガラスモーフィズムのテーマを適用する (ver3 resolve3 §5.9)。
    # QApplication へ 1 回当てるだけで、以後に作られるダイアログにも自動で効く。
    # ui.theme = "system" のときは何も当てず従来の Qt 既定で起動する。
    theme.apply(app, settings)
    # 前回が異常終了していれば中間ファイルが残っている。画面を作る前に引き取る
    # (resolve.md §6-10)。失敗しても起動は続ける。
    workspace.sweep_stale(
        max_age_hours=settings.get("general", {}).get("cleanup_stale_work_hours", 24))
    # AI の学習データの掃除 (docs/AiEditor/resolve1.md §13.4)。
    # ai.learning.keep_days (既定 180 日) より古い**差分だけ**を片付ける。
    # プロファイル本体と更新履歴は捨てない。失敗しても起動は続ける。
    try:
        ai_store.cleanup(settings)
    except Exception:  # noqa: BLE001 (掃除の失敗で起動を止めない)
        _logger.exception("AI の学習データの掃除に失敗しました")
    window = MainWindow()
    window.show()
    # 旧版が残した取得データの回収 (§6-6-6)。画面が出てから 1 度だけ尋ねる。
    _offer_legacy_cleanup(settings, window)
    # 初回だけチュートリアル (ウィザード → 本物の画面への案内) を出す
    # (ver15 resolve §4.3)。初回でなければ何もしない。更新で入った既存利用者にも
    # 出さない (使った痕跡で判定する)。失敗しても起動は続ける。
    try:
        tutorial.start_if_first_run(settings, window)
    except Exception:  # noqa: BLE001 (チュートリアルの失敗でアプリを止めない)
        _logger.exception("チュートリアルを開始できませんでした")
    # 起動の記録 (セッション開始 + AppStart)。画面が出てから積む。
    telemetry.app_started(startup_ms=(time.monotonic() - started_at) * 1000.0)
    # 正常終了を記録する。ここを通らずに落ちた場合は、次回起動時に
    # session.json が残っていることで crash として記録される (resolve1 §7.1)。
    app.aboutToQuit.connect(telemetry.app_closing)
    # 起動時の更新チェック (設定 ON かつ凍結ビルド時のみ実際に走る)
    window.start_update_check()
    sys.exit(app.exec())


# エントリーポイント (起動処理ごと例外から守る / resolve.md §6-11)
#
# 2026-10-22 の報告では main() 内の例外がそのまま抜けて
# PyInstaller の「Unhandled exception in script」ダイアログになった。
# 利用者には意味の分からない英語の窓しか残らないため、必ずここで受ける。
def main():
    try:
        return _main()
    except SystemExit:
        raise
    except BaseException as error:      # noqa: BLE001 (最後の砦)
        _show_error_dialog(error, fatal=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
