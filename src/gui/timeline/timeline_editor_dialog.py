# Timeline 編集画面 (docs/request/ver3/resolve.md §5.2)
# 上部にプレビュー、下部に Timeline を置いたモーダルダイアログ。
# 「決定」で Timeline の内容を反映した動画を書き出し、「キャンセル」で処理を中断する。
#
# 現行の字幕編集画面 (SubtitleEditorDialog) は削除せず残してあり、
# setting.json の timeline.enabled=false でそちらへ戻せる (R2)。
import base64
import os
import shutil
from datetime import datetime

from PySide6.QtCore import QByteArray, QObject, QPoint, Qt, QThread, QTimer, Signal
from PySide6.QtGui import (
    QFont,
    QFontDatabase,
    QGuiApplication,
    QKeySequence,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSlider,
    QSplitter,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ...exceptions import TimelineError
from ...export import resolve_export
from ...modules import subtitle_generator
from ...i18n import tr
from ...services import config as services_config
from ...settings.settings_window import save_settings
from ...timeline import (
    commands,
    compositor,
    crop,
    media_sidecar,
    project_io,
    subtitle_style,
)
from ...ai import edit_log, plan_diff
from ...timeline.builder import recent_path
from ...timeline.model import AudioClip, SoundClip, SubtitleClip
from ...utils.logger import get_logger
from ...version import __version__
from .. import project_thumbnail, theme
from ..color_field import ColorField
from ..points_indicator import WATERMARK_MESSAGE_RESOLVE, watermark_confirm
from . import help_dialog
from .proxy_manager import ProxyManager
from ..subtitle_editor_dialog import RESOLVE_EXPORT_BUTTON_TEXT, run_resolve_export
from .preview_items import native_scale
from .preview_panel import PreviewPanel
from .timeline_controller import TimelineController
from .timeline_view import TimelinePanel, format_time_precise
from ..tutorial import registry as tutorial_registry

_logger = get_logger(__name__)

# 字幕の役割 (既存 subtitle_editor_dialog と同じ選択肢)
_ROLE_CHOICES = [("配信者", "streamer"), ("サブ", "sub"), ("コメント", "comment")]

# 文字寄せの選択肢 (ver9 resolve3 §R1)。並び順がボタンの並び順になる。
_ALIGN_CHOICES = [("left", "左寄せ"), ("center", "中央寄せ"), ("right", "右寄せ")]

# アニメーションの選択肢 (ver12 resolve2 §R4 / resolve2-add §7)。並び順がコンボの並び順になる。
# 値は SubtitleClip.animation と同じ (先頭の空文字 = 動かさない)。
# フェードは種類と併用できるため、コンボではなくチェック 2 つで持つ (§4)。
_ANIMATION_CHOICES = [
    ("", "なし"),
    ("shake", "震える"),
    ("glow_in", "発光登場"),
    ("tsukkomi", "つっこみ"),
    ("glow_blur", "発光ブラー"),
    ("shock1", "衝撃1"),
    ("shock2", "衝撃2"),
    ("shine", "ぴかっと"),
    ("poyon", "ポヨン"),
    ("dive_tsukkomi", "飛び込みツッコミ"),
    ("double_jump", "2回ジャンプ"),
    ("black_blur_zoom_in", "黒ブラー拡大"),
    ("black_blur_zoom_out", "黒ブラー縮小"),
]

# フォント一覧の先頭に置く「指定なし」= setting.json の字幕フォントに従う
_FONT_DEFAULT_LABEL = "(設定のフォント)"
# 一覧の各項目をそのフォント自身で描くときの文字サイズ (字幕編集画面と同じ)
_FONT_PREVIEW_POINT_SIZE = 12


# パスがそのフォルダ直下にあるか (大文字小文字は Windows に合わせて無視する)
def _in_folder(path, folder):
    if not path or not folder:
        return False
    try:
        here = os.path.normcase(os.path.dirname(os.path.abspath(path)))
        there = os.path.normcase(os.path.abspath(folder))
    except OSError:
        return False
    return here == there


class TimelineEditorDialog(QDialog):

    # timeline      : 編集対象 (builder が組んだもの)
    # settings      : setting.json
    # work_dir      : プレビュー用一時ファイルの置き場 (PipelineContext.working_dir)
    # asr_audio_path: 認識用に生成済みの音声 (プレビュー初回再生に再利用する / §6.4-5)
    # project_path  : 保存先のプロジェクトファイル (未保存なら None / resolve7 §5.7)
    # created_at    : 読み込んだプロジェクトの初回作成時刻 (上書き保存で引き継ぐ)
    # mode          : "pipeline" (パイプラインの途中) / "resume" (保存済みを開き直した)
    # asr_audio_builder: 認識用音声を「初回再生で必要になってから」作る関数 (resolve3 R8)
    def __init__(self, timeline, settings, work_dir, asr_audio_path=None, parent=None,
                 project_path=None, created_at=None, mode="pipeline",
                 asr_audio_builder=None):
        super().__init__(parent)
        self.setWindowTitle(tr("Timeline 編集"))
        self._timeline = timeline
        self._settings = settings
        self._project_path = project_path or None
        self._created_at = created_at or None
        # 操作ログを繋いだプロジェクト (二重に繋がないための控え / §15)
        self._logged_project = ""
        self._mode = str(mode or "pipeline")
        # 背景グラデーションを敷く (この上に Timeline の半透明な下地が乗る / resolve3 §3-2)
        theme.install_window_background(self)

        self.controller = TimelineController(timeline, settings, parent=self)
        # テロップトラックを最初から並べる (ver9 resolve13 §3.3 / §4.5)。
        # 保存済みプロジェクトを開き直したときも同じ操作感にするため、
        # 足りないぶんをここで補う。増えるのは空のトラックだけで、履歴へは積まない
        # (Undo で消えない / 保存するまでプロジェクトファイルは変わらない)。
        commands.ensure_initial_subtitle_tracks(
            timeline, self.controller.cfg["subtitle_tracks"],
            sub_color=(settings or {}).get("subtitle", {}).get(
                "sub_subtitle_color", ""))
        # SE (効果音) トラックも同じ考え方で最初から並べる (ver12 resolve1 §15)。
        # 落とす先の行が見えていないと、音声ファイルを D&D できることに気付けない。
        commands.ensure_initial_sound_tracks(
            timeline, self.controller.cfg["sound_tracks"])
        ui_cfg = self.controller.cfg["ui"]
        self._project_cfg = self.controller.cfg["project"]
        # 保存 UI を出すか (アーカイブ用は素材が一時ファイルのため出さない / resolve7 §3-6)
        self._save_enabled = (self._project_save_enabled()
                              and bool(self._project_cfg["save_button"]))
        # 前回閉じたときの大きさ・位置・表示していたモニターで開く
        # (ver8 resolve3 §3-1)。記憶が無ければ setting.json の既定サイズ。
        self._restore_geometry(ui_cfg)

        self._build_ui(work_dir, asr_audio_path, ui_cfg,
                       asr_audio_builder=asr_audio_builder)
        self._register_shortcuts()
        # 自動保存 (timeline.autosave_sec > 0 のときだけ動く / resolve7 §5.9)
        self._autosave_timer = None
        self._start_autosave()

        # 起動用音声の先読みを 1 回だけ行うための印 (resolve6 §5.9)
        self._prefetched = False

        # トラッキングぼかし (ver5 resolve8 §5.12.3)。
        # **画面を開いても追従は走らない。**指定画面で囲んだときにその区切りだけ追う。
        # ここでは手元の追従結果 (あれば) を読むだけで、無くてもぼかしの指定はできる。
        self._blur_tracks = None
        self._blur_cache_path = None
        self._work_dir = work_dir
        self._load_blur_tracks()

        self.controller.selection_changed.connect(self._on_selection_changed)
        self.controller.timeline_changed.connect(self._on_timeline_changed)
        # レンダ済みバー (どこが「出力と同じ絵」か) をルーラーへ出す (ver6 resolve3 §3.5)
        if self.proxy.is_enabled() and self.proxy.coverage_bar_enabled():
            self.proxy.coverage_changed.connect(self._update_coverage)
            self.proxy.tile_ready.connect(lambda _index: self._update_coverage())
            self._update_coverage()
        # 「今出力したら透かしが入るか」をプレビューへ伝える (§4.5)
        self._update_watermark_hint()
        # ぼかし対象の目印をプレビューへ出す (§5.7)。機能 OFF なら何も起きない。
        self.controller.playhead_moved.connect(self._update_blur_markers)
        self.controller.saved_state_changed.connect(self._update_window_title)
        self.preview.playing_changed.connect(self._on_playing_changed)
        # Timeline 側で実行できなかった操作の案内をプレビュー下へ出す
        self.timeline_panel.view.status_message.connect(self.preview.set_status)
        self._on_selection_changed(None)
        self._update_window_title()

    # ------------------------------------------------------------------
    # 画面構築 (§5.2)
    # ------------------------------------------------------------------

    def _build_ui(self, work_dir, asr_audio_path, ui_cfg, asr_audio_builder=None):
        root = QVBoxLayout(self)

        # 上部: プレビュー + インスペクタ
        upper = QSplitter(Qt.Horizontal)
        self.preview = PreviewPanel(self.controller, work_dir, asr_audio_path, parent=self,
                                    asr_audio_builder=asr_audio_builder)
        upper.addWidget(self.preview)
        # プロキシ (ver6 resolve3)。設定が "off" / 作れない環境なら
        # ProxyManager 側が縮退し、従来の近似プレビューのまま動く (§7)。
        self.proxy = ProxyManager(self.controller, work_dir, parent=self)
        self.preview.set_proxy_manager(self.proxy)
        self.inspector = _InspectorPanel(self.controller, parent=self)
        # 役割変更の結果 (トラック移動の可否) をプレビュー下へ出す (ver3 resolve11 §5.8)
        self.inspector.status_message.connect(self.preview.set_status)
        upper.addWidget(self.inspector)
        upper.setStretchFactor(0, 4)
        upper.setStretchFactor(1, 1)
        # 分割位置を覚えるため手元に持つ (ver8 resolve4 §3-1)
        self._upper_splitter = upper

        # 下部: Timeline
        self.timeline_panel = TimelinePanel(self.controller, parent=self)

        self._splitter = QSplitter(Qt.Vertical)
        self._splitter.addWidget(upper)
        self._splitter.addWidget(self.timeline_panel)
        ratio = float(ui_cfg["split_ratio"])
        self._splitter.setStretchFactor(0, max(int(ratio * 100), 1))
        self._splitter.setStretchFactor(1, max(int((1 - ratio) * 100), 1))
        # 前回の分割位置 (プレビュー / Timeline・プレビュー / インスペクタ) を戻す。
        # 記憶が無ければ split_ratio から組んだ既定のまま (ver8 resolve4 §3-1)。
        self._restore_splitters(ui_cfg)

        # 主要部 (プレビュー・インスペクタ・Timeline) を 1 つの器へまとめてから置く。
        # 派生画面がこの器を包んだり (_wrap_content)、上へ行を足したり
        # (content.layout().insertWidget(0, …)) できるようにするため (resolve5 §5.5)。
        self.content = QWidget()
        content_layout = QVBoxLayout(self.content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.addWidget(self._splitter, 1)
        root.addWidget(self._wrap_content(self.content), 1)

        # 下部ボタン
        button_row = QHBoxLayout()

        # 取り扱い説明 (ver9 resolve19 §3.2)。
        # 置き場所は「元に戻す」の左 (要望 R2) なので、**undo より先に置く**。
        # help.enabled が False、または説明画像が 1 枚も見つからないときは
        # 何も置かない (押しても何も起きないボタンを残さないため)。
        self.help_button = help_dialog.install_button(
            button_row, self.controller.cfg["help"], self._open_help, parent=self)

        self.undo_button = QPushButton(tr("元に戻す"))
        self.undo_button.setToolTip("Ctrl+Z")
        self.undo_button.clicked.connect(self._undo)
        self.redo_button = QPushButton(tr("やり直す"))
        self.redo_button.setToolTip("Ctrl+Y")
        self.redo_button.clicked.connect(self._redo)
        button_row.addWidget(self.undo_button)
        button_row.addWidget(self.redo_button)
        button_row.addStretch(1)

        # プロジェクトの保存 (resolve7 §5.7)。保存できる画面 = 開ける画面に限る。
        self.save_button = None
        self.save_as_button = None
        if self._save_enabled:
            self.save_button = QPushButton(tr("保存"))
            self.save_button.setAutoDefault(False)
            self.save_button.setToolTip(
                tr("現在の Timeline をプロジェクトファイルへ保存します (Ctrl+S)\n"
                "保存したものは main_window の「編集の続き」から開き直せます"))
            self.save_button.clicked.connect(lambda: self.save_project())
            button_row.addWidget(self.save_button)

            self.save_as_button = QPushButton(tr("名前を付けて保存..."))
            self.save_as_button.setAutoDefault(False)
            self.save_as_button.setToolTip(tr("保存先を選んで保存します (Ctrl+Shift+S)"))
            self.save_as_button.clicked.connect(lambda: self.save_project(ask=True))
            button_row.addWidget(self.save_as_button)

        # ぼかし (ver5 resolve8 §5.12.3)。
        # blur.enabled が False のときは**ボタンを出さない** (R14)。
        # blur.ui_enabled が False のときも出さない。こちらは「機能 (焼き込み) は
        # 生かしたまま、利用者には触らせない」ための口で、出力のぼかしには影響しない。
        # このボタンは画面のぼかし UI 全体の元栓でもあり (blur_button is None で
        # 右クリックの項目・プレビューの目印も出なくなる)、入口がボタンと
        # 右クリックの 2 つに分かれて片方だけ残ることがない。
        self.blur_button = None
        if self._blur_ui_enabled():
            self.blur_button = QPushButton(tr("ぼかし..."))
            self.blur_button.setAutoDefault(False)
            self.blur_button.setToolTip(
                tr("選んだクリップのぼかしを編集します。\n"
                "画面をドラッグで囲み、「ボカす / ボカさない」を選ぶだけです。"))
            self.blur_button.clicked.connect(self._open_blur_spec)
            button_row.addWidget(self.blur_button)

        # DaVinci Resolve 出力 (既存ボタンをそのまま流用する / resolve20)
        self.export_button = None
        if resolve_export.is_enabled(self._settings):
            self.export_button = QPushButton(RESOLVE_EXPORT_BUTTON_TEXT)
            self.export_button.setToolTip(
                tr("現在の Timeline を DaVinci Resolve 用プロジェクトファイル (.fcpxml) "
                "として出力します。"))
            self.export_button.clicked.connect(self._on_export_resolve)
            button_row.addWidget(self.export_button)

        # 「決定」は主要動作 (アクセント塗り)、「キャンセル」は処理を中断する破壊的動作
        # として輪郭ボタンにする (resolve3 §5.2-2 / §5.2-3)
        self.decide_button = QPushButton(self._decide_button_text())
        # 既定ボタンにしない: Enter / Space の取りこぼしで書き出しが始まると
        # 長い処理が意図せず走ってしまうため、必ずクリックで実行させる。
        self.decide_button.setAutoDefault(False)
        self.decide_button.setToolTip(tr("Timeline の内容を反映した動画を書き出します"))
        self.decide_button.clicked.connect(self.accept)
        theme.mark_primary(self.decide_button)
        self.cancel_button = QPushButton(tr("キャンセル"))
        self.cancel_button.setAutoDefault(False)
        self.cancel_button.clicked.connect(self.reject)
        theme.mark_danger(self.cancel_button)
        button_row.addWidget(self.decide_button)
        button_row.addWidget(self.cancel_button)
        root.addLayout(button_row)

        self._update_history_buttons()

        # チュートリアルが指し示す部品を名前で登録する (ver15 resolve §3.1 / S2)。
        # 登録するだけで見た目も挙動も変わらない。章 (C4) は予約で出すため、
        # この画面が初めて開いたときに overlay がこの表を引く。
        tutorial_registry.register_targets({
            "timeline.window": self,
            "timeline.preview": self.preview,
            "timeline.inspector": self.inspector,
            "timeline.panel": self.timeline_panel,
            "timeline.view": self.timeline_panel.view,
            "timeline.track_header": self.timeline_panel.header,
            "timeline.ruler": self.timeline_panel.ruler,
            "timeline.zoom_out_button": self.timeline_panel.zoom_out_button,
            "timeline.zoom_in_button": self.timeline_panel.zoom_in_button,
            "timeline.zoom_fit_button": self.timeline_panel.zoom_fit_button,
            "timeline.hint_label": self.timeline_panel.hint_label,
            "timeline.help_button": self.help_button,
            "timeline.undo_button": self.undo_button,
            "timeline.save_button": self.save_button,
            "timeline.decide_button": self.decide_button,
        })

    # ------------------------------------------------------------------
    # 派生画面向けのフック (resolve5 §5.5)
    # 既定は現行の画面と完全に同じ結果になる値を返す。
    # ------------------------------------------------------------------

    # 主要部を包む器を返す。アーカイブ用はここで QMainWindow に包み、
    # 採点グラフをドックとして載せる (resolve5 §3-7)。
    def _wrap_content(self, content):
        return content

    # 決定ボタンの文言。アーカイブ用は「完了（切り抜き＋字幕焼き込み）」にする。
    def _decide_button_text(self):
        return tr("決定")

    # プロジェクトの保存 UI を出すか。
    # resolve7 §3-6 ではアーカイブ用を False にしていたが、resolve9 で素材の復旧
    # (VOD からの切り直し + 音声サイドカー) を用意したため両方 True になった。
    def _project_save_enabled(self):
        return True

    # プロジェクトの種別 ("clip" / "archive" / resolve9 §3-4)。
    # 履歴の積み先 (recent / recent_archive) と一覧の絞り込みに使う。
    def _project_kind(self):
        return project_io.KIND_CLIP

    # 保存先の既定パス。アーカイブ用は元動画名の後ろへ ".archive" を挟み、
    # 同じ元動画から作ったクリップ用と名前が衝突しないようにする (resolve9 §3-5)。
    def _default_project_path(self):
        return project_io.default_project_path(
            self._settings,
            (self.controller.timeline.source or {}).get("input_path", ""))

    # ウィンドウタイトルの見出し (保存対応の画面はこの後ろへプロジェクト名を出す)
    def _title_base(self):
        return tr("Timeline 編集")

    # keep_media / keep_audio の対象になる素材を返す (resolve9 §5.4)。
    # 既定は本編素材 1 件。アーカイブ用は V1 が参照する全メディアを返す。
    def _media_to_copy(self):
        timeline = self.controller.timeline
        source = timeline.source or {}
        media = timeline.media_by_id(str(source.get("media_id", "") or ""))
        return [media] if media is not None else []

    # 派生画面だけで使うショートカットを足すフック (ver8 resolve2 §3-3)。
    # bind(action, handler) は setting.json の timeline.shortcuts から
    # キー割り当てを引いて登録する (未割り当て・不正値なら何もしない)。
    def _register_extra_shortcuts(self, bind):
        return None

    # ------------------------------------------------------------------
    # ショートカット (§6.6 / §6.7)
    # ------------------------------------------------------------------

    # キー割り当ては setting.json (timeline.shortcuts) から読む (resolve2 §5.5-2)
    # 登録したショートカットは文字入力欄にフォーカスがある間すべて無効化する
    # (回答 Q6 / _ShortcutGuard)。Backspace・Delete・矢印・Ctrl+Z なども対象で、
    # 入力欄では本来の文字編集として働く。
    def _register_shortcuts(self):
        keys = self.controller.cfg["shortcuts"]
        registered = []
        used = {}

        def bind(action, handler):
            sequence = keys.get(action, "")
            if not sequence:
                return None          # 空文字は「割り当てなし」(S など)
            key = QKeySequence(sequence)
            if key.isEmpty():
                _logger.warning(
                    "ショートカットのキー指定が不正です: timeline.shortcuts.%s=%r",
                    action, sequence)
                return None
            if sequence in used:
                _logger.warning(
                    "ショートカットのキーが重複しています: %r (%s と %s)",
                    sequence, used[sequence], action)
            used[sequence] = action
            shortcut = QShortcut(key, self)
            shortcut.activated.connect(handler)
            registered.append(shortcut)
            return shortcut

        # 編集
        bind("split", lambda: self.controller.split_at_playhead())
        bind("split_alt", lambda: self.controller.split_at_playhead())
        # 選択した字幕を 1 本へ結合する (G4 / docs/quality/resolve1.md §3.4 G4)
        bind("merge_subtitles", self._merge_subtitles)
        bind("ripple_trim_before", self._ripple_trim_before)
        bind("ripple_trim_after", self._ripple_trim_after)
        # 削除 (3 種)
        bind("delete", self._delete_default)
        bind("delete_alternate", self._delete_alternate)
        bind("delete_plain", self._delete_plain)
        # 再生
        bind("play_pause", self.preview.toggle_play)
        bind("play_fast_forward", self._play_fast_forward)
        bind("play_fast_backward", self._play_fast_backward)
        # コピー＆ペースト (ver3 resolve10 §5.5)
        # 貼り付けは 1 種類だけ。Ctrl+Shift+V は割り当てない (rev2 R-1)。
        # bind() 経由で登録するため、字幕テキスト欄にフォーカスがある間は
        # _ShortcutGuard が無効化し、本来の文字コピー＆ペーストとして働く。
        bind("copy", self._copy)
        bind("paste", self._paste)
        # 字幕の開始をカット頭へ揃える (ver8 resolve6 R5)
        bind("align_subtitles", self._align_subtitles)
        # 履歴・移動・ズーム
        bind("undo", self._undo)
        bind("redo", self._redo)
        bind("redo_alt", self._redo)
        bind("step_backward", lambda: self.controller.step_playhead(-1))
        bind("step_forward", lambda: self.controller.step_playhead(1))
        bind("go_start", lambda: self.controller.set_playhead(0.0))
        bind("go_end", lambda: self.controller.set_playhead(
            self.controller.timeline.duration_sec()))
        bind("zoom_in", lambda: self.controller.zoom_by(1.25))
        bind("zoom_in_alt", lambda: self.controller.zoom_by(1.25))
        bind("zoom_out", lambda: self.controller.zoom_by(1 / 1.25))
        # 保存 (resolve7 §5.7)。保存 UI を出さない画面では割り当てない。
        if self._save_enabled:
            bind("save", lambda: self.save_project())
            bind("save_as", lambda: self.save_project(ask=True))

        # 派生画面が足すショートカット (アーカイブ用の採点グラフ切替など)。
        # guard を作る前に通すことで、文字入力中の無効化も同じ扱いになる。
        self._register_extra_shortcuts(bind)

        self._shortcut_guard = _ShortcutGuard(registered, self)

    # Delete キー単独: 設定 (timeline.ripple_delete) に従う (既定 = リップル削除)
    def _delete_default(self):
        self.controller.delete_selected(ripple=self.controller.cfg["ripple_delete"])

    # Shift+Delete: 常にもう一方
    def _delete_alternate(self):
        self.controller.delete_selected(
            ripple=not self.controller.cfg["ripple_delete"])

    # BackSpace: 設定に関わらず「選択中のノードを削除するだけ」(R12)
    # 後続を詰めない = 跡は空白として残る。
    def _delete_plain(self):
        self.controller.delete_selected(ripple=False)

    # A: 再生ヘッドより前をリップル削除
    # 選択した字幕を 1 本へ結合する (G4)
    # 字幕以外や 1 件だけの選択では何もしない (状態表示で知らせる)。
    def _merge_subtitles(self):
        from ...timeline.model import SubtitleClip  # noqa: PLC0415 (循環 import 回避)

        timeline = self.controller.timeline
        ids = [clip_id for clip_id in self.controller.selected_ids()
               if isinstance(timeline.clip_by_id(clip_id), SubtitleClip)]
        if len(ids) < 2:
            self.preview.set_status(tr("結合できるテロップが 2 件以上必要です"))
            return
        if self.controller.merge_subtitles(ids):
            self.preview.set_status(
                tr("{count} 件のテロップを結合しました", count=len(ids)))

    def _ripple_trim_before(self):
        self._run_ripple_trim("before")

    # D: 再生ヘッドより後ろをリップル削除
    def _ripple_trim_after(self):
        self._run_ripple_trim("after")

    # 対象が無ければ画面へ案内を出す (エラーにはしない / resolve2 §7)
    def _run_ripple_trim(self, side):
        if not self.controller.ripple_trim_to_playhead(side):
            self.preview.set_status(tr("再生ヘッド上にクリップがありません"))

    # Ctrl+C: 選択中のノードをコピーする (ver3 resolve10 §5.5)
    def _copy(self):
        count = self.controller.copy_selected()
        self.preview.set_status(
            tr("{count} 件のノードをコピーしました", count=count) if count
            else tr("コピーするノードが選択されていません"))

    # Ctrl+V: 再生ヘッド位置へ貼り付ける (干渉した既存ノードは右へずれる)
    def _paste(self):
        result = self.controller.paste()
        if result["empty"]:
            self.preview.set_status(tr("コピーされたノードがありません"))
            return
        if result["pasted"] == 0:
            self.preview.set_status(
                tr("貼り付けできませんでした (トラックのロックや素材の欠落を確認してください)"))
            return
        message = tr("{count} 件を貼り付けました", count=result["pasted"])
        if result["shifted"] > 0:
            message += tr(" (既存ノードを {sec:.2f} 秒ぶん右へ移動)",
                          sec=result["shifted"])
        if result["skipped"]:
            message += tr(" ({count} 件は貼れませんでした)", count=result["skipped"])
        self.preview.set_status(message)

    # Ctrl+Shift+A: 字幕の開始を V1 クリップ (カット) の頭へ揃える (ver8 resolve6 R5)
    # 字幕を選んでいればその字幕だけ、選んでいなければ全字幕が対象。
    def _align_subtitles(self):
        timeline = self.controller.timeline
        ids = [
            clip_id for clip_id in self.controller.selected_ids()
            if isinstance(timeline.clip_by_id(clip_id), SubtitleClip)
        ]
        result = self.controller.align_subtitles_to_cut_heads(ids or None)
        self.preview.set_status(
            tr("{count} 件の字幕をカット頭へ揃えました", count=result["aligned"])
            if result["changed"] else tr("カット頭へ揃える字幕はありませんでした"))

    # E: 倍速再生 (トグル)
    def _play_fast_forward(self):
        self.preview.toggle_rate(+self.controller.cfg["preview"]["playback_rate"])

    # Q: 倍速逆再生 (トグル・音声なし)
    def _play_fast_backward(self):
        self.preview.toggle_rate(-self.controller.cfg["preview"]["playback_rate"])

    def _undo(self):
        self.controller.undo()
        self._update_history_buttons()

    def _redo(self):
        self.controller.redo()
        self._update_history_buttons()

    def _update_history_buttons(self):
        self.undo_button.setEnabled(self.controller.can_undo())
        self.redo_button.setEnabled(self.controller.can_redo())
        undo_label = self.controller.undo_label()
        redo_label = self.controller.redo_label()
        self.undo_button.setText(
            tr("元に戻す: {label}", label=tr(undo_label)) if undo_label
            else tr("元に戻す"))
        self.redo_button.setText(
            tr("やり直す: {label}", label=tr(redo_label)) if redo_label
            else tr("やり直す"))

    # ------------------------------------------------------------------
    # 状態変化
    # ------------------------------------------------------------------

    # 画面が出た直後に先頭の音声を先読みしておく (resolve6 §5.9)。
    # 認識用音声を再利用できるクリップ用では何も起きない (既に手元にあるため)。
    # アーカイブ用は再利用が効かないので、ここで作っておくと ▶ の待ちが消える。
    def showEvent(self, event):
        super().showEvent(event)
        if self._prefetched:
            return
        self._prefetched = True
        try:
            self.preview.prefetch_initial()
        except Exception:  # noqa: BLE001 (先読みの失敗で画面を開けなくしない)
            _logger.exception("プレビュー音声の先読みに失敗しました (再生時に作り直します)")
        # 予約してあるチュートリアルの章を出す (ver15 resolve §4.3 / S8)。
        # 画面が出てからシングルショットで呼ぶ。長い処理の直後に開く画面なので、
        # 先読みや初回描画の前に割り込まない。
        QTimer.singleShot(0, self._start_pending_tutorial)

    # この画面に割り当てられた章 ID (派生画面向けのフック / ver15 §4.3)
    def _tutorial_chapter(self):
        from ..tutorial import state as tutorial_state    # noqa: PLC0415
        return tutorial_state.CHAPTER_TIMELINE

    # 予約してある章があれば出す (無ければ何もしない)
    def _start_pending_tutorial(self):
        if not self.isVisible():
            return
        try:
            from ..tutorial import run_pending    # noqa: PLC0415 (開くときだけ読む)
            run_pending(self._settings, self._tutorial_chapter(), window=self)
        except Exception:  # noqa: BLE001 (チュートリアルの失敗で編集を止めない)
            _logger.exception("チュートリアルを開始できませんでした")

    # ------------------------------------------------------------------
    # トラッキングぼかし (ver5 resolve2 §5.6.1)
    # ------------------------------------------------------------------

    # ぼかしの編集 UI を出すか (blur.enabled かつ blur.ui_enabled / 設定だけを見る。
    # モデルの有無は解析を始めるときに確かめる)。
    # 焼き込みは renderer が blur.enabled だけを見るため、ここが False でも
    # 出力のぼかしは従来どおり掛かる。
    def _blur_ui_enabled(self):
        from ...blur.config import is_ui_enabled    # noqa: PLC0415 (機能 OFF なら読まない)

        return is_ui_enabled(self._settings)

    # 手元の追従結果を読むだけ (ver5 resolve8 §5.12.3)。
    #
    # **追従は走らせない。**画面を開いた瞬間に動画全体を解析していたのをやめ、
    # 指定画面で囲んだときだけ、その区切りを追うようにした。
    # ここで読めた結果があれば、プレビューの目印と実際のぼかしにすぐ使える。
    def _load_blur_tracks(self):
        if self.blur_button is None:
            return
        from ...blur import store                   # noqa: PLC0415 (機能 OFF なら読まない)
        from ...blur.config import config           # noqa: PLC0415

        cfg = config(self._settings)
        self._blur_cache_path = self._find_blur_cache(store)
        self._blur_tracks = store.load(
            self._blur_cache_path, store.settings_key(cfg, self.controller.timeline))
        self._refresh_blur_preview()
        self._update_blur_markers()
        self._update_blur_button()

    # ボタンの表示を指定の状態に合わせる
    def _update_blur_button(self):
        if self.blur_button is None:
            return
        from ...blur import decisions as blur_decisions   # noqa: PLC0415

        decisions = blur_decisions.load(self.controller.timeline)
        count = sum(1 for s in decisions["specs"] if s.get("mode") == blur_decisions.BLUR)
        self.blur_button.setText(
            tr("ぼかし... ({count})", count=count) if count else tr("ぼかし..."))

    # 追従結果の置き場を決める。mask_builder._cache_candidates と同じ順で探す。
    #   1. 指定に書かれた相対パス (プロジェクトごと移しても効く)
    #   2. 解析したときの絶対パス
    #   3. 既定の置き場 (プロジェクトの隣 / 一時フォルダ)
    # 見つからなければ 3 を返す (そこへ新しく書く)。
    def _find_blur_cache(self, store):
        from ...blur import decisions as blur_decisions   # noqa: PLC0415

        decisions = blur_decisions.load(self.controller.timeline)
        default = store.cache_path_for(self._project_path, self._work_dir)
        base = (os.path.dirname(self._project_path) if self._project_path else self._work_dir)
        candidates = []
        cached = decisions.get("cache")
        if cached:
            candidates.append(cached if os.path.isabs(cached)
                              else os.path.join(base or "", cached))
        if decisions.get("cache_abs"):
            candidates.append(decisions["cache_abs"])
        candidates.append(default)
        for candidate in candidates:
            if candidate and os.path.isfile(candidate):
                return candidate
        return default

    # ------------------------------------------------------------------
    # クリップ単位のぼかし (ver5 resolve8 §5.12.3)
    # ------------------------------------------------------------------

    # 選択中 (無ければ再生位置) のベースクリップ一覧
    def _blur_target_clips(self):
        timeline = self.controller.timeline
        clips = [timeline.clip_by_id(clip_id) for clip_id in self.controller.selected_ids()]
        clips = [c for c in clips if c is not None and not c.is_opening_or_ending()
                 and getattr(c, "media_id", "")]
        if clips:
            return clips
        clip = self.controller.clip_at_playhead()
        return [clip] if clip is not None and not clip.is_opening_or_ending() else []

    # 選んだクリップに「画面全体をぼかす」指定を足す (§10 #9)。
    # クリップ 1 本につき 1 件。1 回のコマンドで積むため Ctrl+Z 1 回で戻る。
    def _blur_selected_clips(self):
        from ...blur import decisions as blur_decisions   # noqa: PLC0415

        clips = self._blur_target_clips()
        if not clips:
            self.preview.set_status(tr("ぼかすクリップを選んでください。"))
            return
        timeline = self.controller.timeline
        specs = []
        for clip in clips:
            middle = (float(clip.source_in) + float(clip.source_out)) / 2.0
            if blur_decisions.frame_spec_at(blur_decisions.load(timeline),
                                            str(clip.media_id), middle) is not None:
                continue                        # 既に全面ぼかしが掛かっている
            specs.append(blur_decisions.make_frame_spec(
                "", str(clip.media_id), blur_decisions.span_for(timeline, clip)))
        if not specs:
            self.preview.set_status(tr("このクリップにはすでにぼかしが掛かっています。"))
            return
        if self.controller.execute(commands.AddBlurSpecs(specs)):
            self.preview.set_status(
                tr("{count} 件のぼかしを追加しました。"
                   "見せたい場所があるときは「ぼかし...」から囲んでください。",
                   count=len(specs)))
        self._after_blur_change()

    # 選んだクリップに掛かっているぼかしの指定をすべて消す
    def _unblur_selected_clips(self):
        from ...blur import decisions as blur_decisions   # noqa: PLC0415

        clips = self._blur_target_clips()
        if not clips:
            return
        decisions = blur_decisions.load(self.controller.timeline)
        targets = []
        for clip in clips:
            for spec in blur_decisions.specs_in_clip(decisions, clip):
                if str(spec.get("id")) not in targets:
                    targets.append(str(spec.get("id")))
        if not targets:
            self.preview.set_status(tr("このクリップにはぼかしが掛かっていません。"))
            return
        if self.controller.execute(commands.RemoveBlurSpecs(targets)):
            self.preview.set_status(
                tr("ぼかしの指定を {count} 件消しました。", count=len(targets)))
        self._after_blur_change()

    # そのクリップにぼかしの指定があるか (メニューの出し分け用)
    def _clips_have_blur(self, clips):
        from ...blur import decisions as blur_decisions   # noqa: PLC0415

        decisions = blur_decisions.load(self.controller.timeline)
        return any(blur_decisions.specs_in_clip(decisions, clip) for clip in clips)

    # クリップの右クリックメニューへ足す項目 (timeline_view から呼ばれる)
    def blur_menu_actions(self, menu):
        if self.blur_button is None:
            return
        clips = self._blur_target_clips()
        if not clips:
            return
        menu.addSeparator()
        count = len(clips)
        label = (tr("このクリップを全部ぼかす") if count == 1
                 else tr("選んだ {count} クリップを全部ぼかす", count=count))
        menu.addAction(label, self._blur_selected_clips)
        if self._clips_have_blur(clips):
            menu.addAction(tr("このクリップのぼかしを消す"), self._unblur_selected_clips)
        menu.addAction(tr("ぼかし..."), self._open_blur_spec)

    # ------------------------------------------------------------------
    # 縦動画プロジェクト (ver5 resolve9 §5.9)
    # ------------------------------------------------------------------

    # 右クリックメニューへ項目を足す (timeline_view から呼ばれる)
    #
    # 作れない理由があるときは**押せない項目として出す** (ver9 resolve14 §3.3)。
    # 黙って項目ごと消すと「前はあったのに」が分からない (セクション追加で
    # 同じ失敗をして ver9 resolve5 §4.6 で直した経緯がある)。
    def vertical_menu_actions(self, menu):
        if not self._can_make_vertical():
            return              # そもそも対象外の画面 (既に縦・種別違い)
        clips = self._vertical_target_clips()
        if not clips:
            return              # 選んでいないだけ (操作の問題なので出さない)

        menu.addSeparator()
        count = len(clips)
        label = (tr("このクリップから縦動画プロジェクトを作成...") if count == 1
                 else tr("選んだ {count} クリップから縦動画プロジェクトを作成...",
                         count=count))
        reason = self._vertical_blocked_reason(clips)
        action = menu.addAction(label + reason, self._open_vertical_project)
        if reason:
            action.setEnabled(False)

    # 作れない理由 (空文字なら作れる / ver9 resolve14 §3.3)。
    # 既定は「対象クリップの素材がすべて見つからない」場合だけ。
    def _vertical_blocked_reason(self, clips):
        if clips and not any(self._clip_media_exists(clip) for clip in clips):
            return tr("（素材が見つかりません）")
        return ""

    # そのクリップの素材が実在するか
    def _clip_media_exists(self, clip):
        media = self.controller.timeline.media_by_id(
            str(getattr(clip, "media_id", "") or ""))
        return bool(media is not None and media.path and os.path.exists(media.path))

    # 縦動画にできる Timeline か。既に縦のものは対象外 (§10 #10)。
    #
    # アーカイブ切り抜き用も対象にする (ver5 resolve10 §5.4)。
    # 参照している中間ファイルは実行の終わりに消えるが、作成時に素材を
    # 元 VOD へ張り替えるため、保存した縦プロジェクトは後からでも開ける。
    def _can_make_vertical(self):
        timeline = self.controller.timeline
        if timeline.orientation == "portrait" or timeline.height >= timeline.width:
            return False
        # 画面の種別と Timeline の中身が食い違っていたら出さない。
        # アーカイブ用の画面は _project_kind() が "archive" を返す。
        return self._project_kind() == project_io.project_kind(timeline)

    # 素材の張り替え指定 (ver5 resolve10 §3.1)。
    # クリップ用は素材がそのまま残るため張り替えない。
    def _vertical_rebase(self, clips):
        return None

    # 対象クリップ (ぼかしと同じ規約。選択が無ければ再生ヘッド上のもの)
    def _vertical_target_clips(self):
        from ...timeline import vertical_builder      # noqa: PLC0415

        timeline = self.controller.timeline
        clips = vertical_builder.target_clips(timeline, self.controller.selected_ids())
        if clips:
            return clips
        clip = self.controller.clip_at_playhead()
        if clip is None:
            return []
        return vertical_builder.target_clips(timeline, [clip.id])

    def _open_vertical_project(self):
        from .vertical_project_dialog import VerticalProjectDialog   # noqa: PLC0415

        clips = self._vertical_target_clips()
        if not clips:
            self.preview.set_status(tr("縦動画にするクリップを選んでください。"))
            return

        dialog = VerticalProjectDialog(
            self.controller, clips, self._settings, parent=self,
            make_rebase=lambda: self._vertical_rebase(clips))
        dialog.exec()
        if dialog.saved_path():
            # 「続きから」で開き直せるよう履歴へ積む (ver9 resolve14 追補)。
            # 一覧が見るのは履歴と走査フォルダで、project_dir / 出力先が
            # 空の設定では走査フォルダが無い。積まないと、元動画の隣へ出来た
            # プロジェクトを画面から開けない (D&D だけになる)。
            # 積み先はこの画面の種別ではなく常に recent: 作られるのは
            # 縦の**クリップ用**プロジェクトで、アーカイブ用の画面から作っても
            # 開くのはクリップ用タブの「続きから」だからである。
            self._remember_recent(dialog.saved_path(), kind=project_io.KIND_CLIP)
            self.preview.set_status(
                tr("縦動画プロジェクトを作成しました: {name}",
                   name=os.path.basename(dialog.saved_path())))

    # 指定が変わったあとの共通処理
    def _after_blur_change(self):
        self._update_history_buttons()
        self._refresh_blur_preview()
        self._update_blur_markers()
        self._update_blur_button()
        self.timeline_panel.view.viewport().update()

    # 取り扱い説明の画面を開く (ver9 resolve19 §3.3)。
    # この画面自体がモーダルなため、非モーダルで開くと親の背後へ隠れて
    # 行方不明になりやすい。そのため exec() で前面に留める。
    def _open_help(self):
        dialog = help_dialog.TimelineHelpDialog(
            self.controller.cfg["help"], parent=self)
        dialog.exec()

    # ぼかしの画面を開く (R1)。
    # 追従はこの画面の中で囲んだときに走るため、**ここでは待たない** (§5.10.7)。
    def _open_blur_spec(self):
        from .blur_spec_dialog import BlurSpecDialog     # noqa: PLC0415

        clips = self._blur_target_clips()
        if not clips:
            # 対象が決まらないまま開くと「どのクリップを触っているか」が分からなくなる
            self.preview.set_status(tr("ぼかすクリップを選んでください。"))
            return
        dialog = BlurSpecDialog(
            self.controller, self._blur_tracks, parent=self,
            cache_path=self._blur_cache_path, settings=self._settings, clip=clips[0])
        dialog.exec()
        # 指定画面で追った結果を引き取る (次に開いたときに追い直さない)
        self._blur_tracks = dialog.tracks()
        if self._blur_tracks is not None and self._blur_cache_path:
            self.controller.execute(commands.SetBlurCache(
                self._blur_cache_path, project_path=self._project_path))
        self._after_blur_change()

    # プレビューへぼかしを反映する (ver5 resolve4 §5.8 / ver5 resolve7 §5.9)。
    #
    #   停止中 + blur.preview_blur … **実際にぼかした絵**を出す (目印は出さない)
    #   再生中 / 反映 OFF          … 目印を出す
    #
    # 目印は「**ぼかしを外した所**」を示す。クリップ全体をぼかす方式では
    # 「ぼかす所」を示しても画面全体になり、何も分からないため (resolve7 §5.9)。
    def _update_blur_markers(self, _timeline_sec=None):
        if self.blur_button is None or not hasattr(self.preview, "set_blur_markers"):
            return
        from ...blur import contour                       # noqa: PLC0415
        from ...blur import decisions as blur_decisions   # noqa: PLC0415
        from ...blur.config import config                 # noqa: PLC0415
        from ...blur.plan import BlurPlan                 # noqa: PLC0415

        cfg = config(self._settings)
        # ぼかしを絵で反映しているあいだは目印を重ねない (二重に見えるため)
        if self.preview.blur_preview_active() or not cfg["preview_marker"]:
            self.preview.set_blur_markers([])
            return

        resolved = self.controller.source_at_playhead()
        if resolved is None:
            self.preview.set_blur_markers([])
            return
        media, source_sec = resolved

        timeline = self.controller.timeline
        plan = BlurPlan(timeline, self._blur_tracks, blur_decisions.load(timeline), cfg)
        markers = []
        for layer in plan.layers_at(media.id, source_sec):
            shape = layer["shape"]
            if layer["mode"] != blur_decisions.KEEP:
                continue                    # ぼかす所ではなく、外した所を示す
            relative = shape["outline"]
            markers.append({
                "rect": shape["rect"],
                "polygon": (contour.to_absolute(relative, shape["rect"])
                            if relative is not None else None),
                "label": shape["label"],
            })
        self.preview.set_blur_markers(markers)

    # プレビューのぼかし反映器を作り直して渡す (解析後・指定を変えた後)
    def _refresh_blur_preview(self):
        if not hasattr(self.preview, "set_blur_preview"):
            return
        from ...blur import decisions as blur_decisions   # noqa: PLC0415
        from ...blur import preview as blur_preview      # noqa: PLC0415
        from ...blur.config import config                # noqa: PLC0415

        cfg = config(self._settings)
        timeline = self.controller.timeline
        decisions = blur_decisions.load(timeline)
        # 追従結果が無くても全面ぼかしは反映できるため、指定があれば作る
        if (not blur_decisions.needs_mask(decisions) or not cfg["preview_blur"]
                or not blur_preview.is_available()):
            self.preview.set_blur_preview(None)
            return
        self.preview.set_blur_preview(blur_preview.BlurPreview(
            timeline, self._blur_tracks, decisions, cfg))

    def _on_timeline_changed(self):
        self._update_history_buttons()
        self.inspector.refresh()
        self._update_window_title()

    def _on_selection_changed(self, clip):
        self.inspector.show_clip(clip)

    # 再生中は編集操作を受け付けない (状態の競合を避ける / §4-8)
    def _on_playing_changed(self, playing):
        # 止めた瞬間に「実際のぼかし」へ、再生を始めた瞬間に目印へ切り替える
        # (ver5 resolve4 §5.8)
        self._update_blur_markers()
        self.timeline_panel.setEnabled(not playing)
        self.inspector.setEnabled(not playing)
        self.undo_button.setEnabled(not playing and self.controller.can_undo())
        self.redo_button.setEnabled(not playing and self.controller.can_redo())

    # ------------------------------------------------------------------
    # プロジェクトの保存 (resolve7 §5.7)
    # ------------------------------------------------------------------

    # 画面のタイトル。保存対応の画面だけ「プロジェクト名 + 未保存の印」を出す。
    def _update_window_title(self):
        if not self._save_enabled:
            return
        name = (os.path.basename(self._project_path) if self._project_path
                else tr("未保存のプロジェクト"))
        mark = "*" if self.controller.is_modified() else ""
        self.setWindowTitle(f"{self._title_base()} — {name}{mark}")

    # 現在の Timeline をプロジェクトファイルへ書き出す
    # path 省略時は現在のプロジェクトパス、それも無ければ既定のパスを使う。
    # 戻り値: 保存できたら True (失敗しても画面は閉じない / 閉じる確認からも使うため)
    # AI の学習の口 (docs/AiEditor/resolve1.md §14.1 / §15)
    #
    #   ・<project>.ai-base.json (AI 版) と保存した本体の差分を端末内へ残す
    #   ・操作ログが有効なら、ここから先の操作を <project>.editlog.jsonl へ追記する
    # AI が作ったプロジェクトでなければ比べる相手が無いため何も起きない。
    # 失敗しても保存は成功のままにする (学習は編集の邪魔をしない)。
    def _record_ai_learning(self, project_path):
        try:
            rows, path = plan_diff.record_for_project(project_path, self._settings)
            if rows:
                _logger.info("AI 版との差分を %d 件記録しました: %s", len(rows), path)
        except Exception as e:  # noqa: BLE001 (学習の失敗で保存を壊さない)
            _logger.warning("AI 版との差分を記録できませんでした: %s", e)
        try:
            if self._logged_project == project_path:
                return
            observer = edit_log.observer(self._settings, project_path)
            if observer is not None:
                self.controller.set_command_observer(observer)
                self._logged_project = project_path
                _logger.info("操作ログを記録します: %s",
                             edit_log.log_path_for(project_path))
        except Exception as e:  # noqa: BLE001 (記録の失敗で保存を壊さない)
            _logger.warning("操作ログを繋げませんでした: %s", e)

    def save_project(self, path=None, ask=False):
        target = path or self._project_path or self._default_project_path()
        if ask:
            suffix = self.controller.cfg["project_suffix"]
            target, _ = QFileDialog.getSaveFileName(
                self, tr("Timeline を保存"), target,
                tr("Timeline プロジェクト (*{suffix});;すべてのファイル (*)",
                   suffix=suffix))
            if not target:
                return False
        # QFileDialog は Windows でも "/" 区切りで返すため、ここで書き方をそろえる
        # (そのまま覚えると履歴に "/" 版と "\" 版の 2 行が並ぶ / resolve.md §9-8)
        target = recent_path(target)
        if self._created_at is None:
            # 初回保存の時刻を覚え、2 回目以降の上書きで作成時刻が動かないようにする
            self._created_at = datetime.now().isoformat(timespec="seconds")
        if self._keep_media_for_kind():
            # 素材の複製は JSON を書く前に行う (複製先を指した状態で書き出すため)
            self._copy_media_beside_project(target)
        elif self._project_cfg["keep_audio"]:
            # 正規化済みの音声だけ残す (resolve9 §3-1 案D)。映像は開くときに
            # 元動画から切り直すため、これだけで復元が数分から数十秒になる。
            self._export_audio_sidecars(target)
        if self._project_cfg["keep_blur_cache"]:
            # ぼかしの解析結果をプロジェクトの隣へ移す (ver5 resolve4 §5.12.3)。
            # JSON を書く前に行う = 更新した置き場 (cache / cache_abs) を保存に載せるため。
            self._keep_blur_cache_beside_project(target)
        # 種別ごとの追加の控え (アーカイブ用はイントロカードの素 / ver9 resolve12 §3.1)
        self._keep_extra_beside_project(target)
        try:
            # 初回作成時刻は引き継ぐ (上書きのたびに created_at が変わらないように)
            project_io.save(self.controller.timeline, target,
                            generator=f"Stretheus {__version__}",
                            created_at=self._created_at, project_path=target)
        except (TimelineError, OSError) as e:
            QMessageBox.warning(self, tr("保存できません"), str(e))
            return False
        self._project_path = target
        self.controller.mark_saved()
        # AI の学習 (§14.1 / §15)。差分は**保存の瞬間**に取る (編集中は取らない)。
        self._record_ai_learning(target)
        self._update_window_title()
        self._remember_recent(target)
        # 本体へ保存できた時点で自動保存ファイルは役目を終える
        self._discard_autosave()
        # 一覧に出すサムネイル (失敗しても保存は成功扱い / resolve9 §5.15)
        project_thumbnail.ensure(target, self._settings, timeline=self.controller.timeline)
        self.preview.set_status(
            tr("保存しました: {name}", name=os.path.basename(target)))
        return True

    # ぼかしの解析結果をプロジェクトの隣へ置く (ver5 resolve4 §5.12.3)
    #
    # 追従結果の置き場は画面を開いた時点で決まるため、**未保存のまま追うと
    # 一時フォルダに置かれる**。そのまま保存しても隣へは来ず、一時フォルダは
    # 実行の終わりに消えるので、次に開いたときに追従をやり直すことになる
    # (ver5 resolve4 §2.8 (b))。保存のたびにここで隣へ引き取る。
    # 既に隣にあれば何もしない (2 回目以降の上書き保存では起きない)。
    # 失敗しても保存そのものは続ける。
    def _keep_blur_cache_beside_project(self, project_path):
        source = self._blur_cache_path
        if not source or not os.path.isfile(source):
            return
        dest = project_io.blur_cache_path(project_path)
        if not dest:
            return
        if os.path.normcase(os.path.abspath(source)) == os.path.normcase(
                os.path.abspath(dest)):
            self._update_blur_cache_location(dest, project_path)
            return
        try:
            # 元は消さない。元のプロジェクトを開き直したときにも使えるようにする
            shutil.copy2(source, dest)
        except OSError as error:
            _logger.warning("ぼかしの追従結果をプロジェクトの隣へ置けませんでした: %s (%s)",
                            dest, error)
            return
        _logger.info("ぼかしの追従結果をプロジェクトの隣へ置きました: %s",
                     os.path.basename(dest))
        self._blur_cache_path = dest
        self._update_blur_cache_location(dest, project_path)

    # 指定 (source["blur"]) の置き場を書き換える。保存する JSON へ載せるため保存前に呼ぶ。
    #
    # ver5 resolve7 で SetBlurAnalysis の引数から fingerprint を外したのに、
    # ここだけ 3 引数で呼んでいて保存が TypeError になっていた (resolve8 §2.8)。
    def _update_blur_cache_location(self, cache_path, project_path):
        if not self._blur_tracks:
            return
        self.controller.execute(commands.SetBlurCache(cache_path, project_path=project_path))

    # 種別ごとに「素材・音声・ぼかし以外で保存の隣へ残すもの」を控えるためのフック
    # (ver9 resolve12 §3.1)
    #
    # クリップ用は残すものが無いため既定では何もしない。アーカイブ用だけが
    # イントロカードの素を控える (archive_timeline_dialog で上書きする)。
    # 自動保存からは呼ばない: 数秒とはいえ ffmpeg が走るため、60 秒ごとの
    # 自動保存に載せると編集中に引っかかる。本体の保存のときだけでよい。
    def _keep_extra_beside_project(self, project_path):
        return

    # 正規化済み素材から音声だけを <プロジェクト名>.media/ へ残す (resolve9 §5.5-a)
    # 映像は -c:v copy で作られているため保存する必要が無く、音声だけで復元できる。
    # 失敗しても保存そのものは続ける (次に開くときは正規化のやり直しになるだけ)。
    def _export_audio_sidecars(self, project_path):
        media_list = [m for m in self._media_to_copy()
                      if m is not None and m.path and os.path.exists(m.path)]
        if not media_list:
            return
        folder = self._media_dir(project_path)
        ffmpeg_cfg = self._settings.get("ffmpeg", {})
        saved = 0
        try:
            os.makedirs(folder, exist_ok=True)
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                self.preview.set_status(tr("音声を保存しています…"))
                for media in media_list:
                    dest = media_sidecar.sidecar_path(folder, media.id, ffmpeg_cfg)
                    # 既に同じ素材から作ったものがあれば作り直さない
                    if os.path.exists(dest) and os.path.getsize(dest) > 0:
                        saved += 1
                        continue
                    if media_sidecar.export_audio(media.path, dest, ffmpeg_cfg):
                        saved += 1
            finally:
                QApplication.restoreOverrideCursor()
        except OSError:
            _logger.exception("音声サイドカーの保存に失敗しました (保存は続行します)")
            return
        if saved:
            _logger.info("音声サイドカーを %d 件保存しました: %s", saved, folder)

    # この種別で素材の映像をプロジェクトの隣へ置くか
    # (docs/error/fromUser/resolve.md §6-6)
    #
    # アーカイブ切り抜き用は別の既定を持つ。クリップ用は元動画が利用者のファイルで
    # 消えないため複製しなくてよいが、アーカイブ用の元 VOD は**アプリが取得した
    # 一時的なもの**で、残し続ける前提に置くと置き場が無限に膨らむ (45 GB の滞留)。
    # 映像まで持たせてプロジェクトを自己完結させ、元 VOD を捨てられるようにする。
    def _keep_media_for_kind(self):
        if self._project_kind() == project_io.KIND_ARCHIVE:
            return bool(self._project_cfg["archive_keep_media"])
        return bool(self._project_cfg["keep_media"])

    # 本編素材 (正規化後の中間ファイル) をプロジェクトの隣へ複製する
    # (resolve7 §3-5 案B / timeline.project.keep_media)
    # 中間ファイルは実行の終わりに消えるため、複製しておくと次に開くときに
    # 作り直し (1 パスぶんの待ち時間) が要らなくなる。動画 1 本ぶんのディスクを使う。
    # 元動画・OP/ED・追加画像は利用者のファイルで消えないため複製しない。
    def _copy_media_beside_project(self, project_path):
        timeline = self.controller.timeline
        source = dict(timeline.source or {})
        input_path = str(source.get("input_path", "") or "")
        folder = self._media_dir(project_path)
        body_id = str(source.get("media_id", "") or "")

        for media in self._media_to_copy():
            if media is None or not media.path or not os.path.exists(media.path):
                continue
            if input_path and os.path.abspath(media.path) == os.path.abspath(input_path):
                continue        # 元動画そのもの = 消えないため複製しない
            if _in_folder(media.path, folder):
                # 既に複製先フォルダの中を指している (前回の保存で複製済み)。
                # ここで名前を組み直すと m1_m1_normalized.mp4 のように接頭辞が
                # 積み重なり、保存のたびに同じ素材が増えてしまう。
                dest = media.path
            else:
                # 複製先の名前にメディア ID を付ける (アーカイブ用は全クリップが
                # normalized.mp4 という同名のため、そのままでは衝突する / resolve9 §5.4)
                dest = os.path.join(folder, f"{media.id}_{os.path.basename(media.path)}")
                try:
                    os.makedirs(folder, exist_ok=True)
                    # 同じ内容が既にあるなら複製し直さない (保存のたびに数百 MB を書かない)
                    if not (os.path.exists(dest)
                            and os.path.getsize(dest) == os.path.getsize(media.path)):
                        QApplication.setOverrideCursor(Qt.WaitCursor)
                        try:
                            self.preview.set_status(tr("素材を複製しています…"))
                            shutil.copy2(media.path, dest)
                        finally:
                            QApplication.restoreOverrideCursor()
                        _logger.info("素材をプロジェクトの隣へ複製しました: %s", dest)
                except OSError:
                    # 複製に失敗しても保存そのものは続ける (元のパスを指したまま書き出す)
                    _logger.exception("素材の複製に失敗しました (保存は続行します)")
                    continue
            media.path = dest
            if media.id == body_id:
                source["media_path"] = dest
                timeline.source = source

    # 複製先フォルダ (<プロジェクト名> + timeline.project.media_dir_suffix)
    def _media_dir(self, project_path):
        return project_io.media_dir_path(
            project_path, self.controller.cfg["project_suffix"],
            self._project_cfg["media_dir_suffix"])

    # ------------------------------------------------------------------
    # 自動保存 (resolve7 §5.9 / timeline.autosave_sec)
    # ------------------------------------------------------------------
    # 既定で有効 (60 秒 / resolve.md §8-2 7-3)。0 にすると止まる。
    # 書き先は本体とは別ファイルのため、本体を勝手に書き換えることはない。
    # 書き先は本体とは別ファイル (<プロジェクト>.autosave.json) で、本体は上書きしない。
    # 次に開くとき本体より新しい autosave があれば main_window が復元を尋ねる。

    def _start_autosave(self):
        interval = int(self.controller.cfg["autosave_sec"] or 0)
        if not self._save_enabled or interval <= 0:
            return
        self._autosave_timer = QTimer(self)
        self._autosave_timer.setInterval(interval * 1000)
        self._autosave_timer.timeout.connect(self._on_autosave)
        self._autosave_timer.start()
        _logger.info("Timeline の自動保存を %d 秒ごとに行います", interval)

    # 自動保存ファイルのパス (保存先が決まっていなければ既定のパスから組む)
    def _autosave_path(self):
        base = self._project_path or project_io.default_project_path(
            self._settings, (self.controller.timeline.source or {}).get("input_path", ""))
        return project_io.autosave_path(base, self._project_cfg["autosave_suffix"])

    # 未保存の編集があるときだけ書く
    def _on_autosave(self):
        if not self.controller.is_modified():
            return
        path = self._autosave_path()
        if not path:
            return
        try:
            project_io.save(self.controller.timeline, path,
                            generator=f"Stretheus {__version__}",
                            created_at=self._created_at,
                            project_path=self._project_path or path)
        except (TimelineError, OSError):
            # 自動保存の失敗で編集を止めない (次の周期で作り直す)
            _logger.warning("Timeline の自動保存に失敗しました (編集は続行します)")

    # 自動保存ファイルを片づける (本体へ保存できた / 決定した時点で役目が終わる)
    def _discard_autosave(self):
        path = self._autosave_path()
        if not path or not os.path.exists(path):
            return
        try:
            os.remove(path)
        except OSError:
            _logger.warning("自動保存ファイルを削除できませんでした: %s", path)

    # 最近使ったプロジェクトを setting.json へ積む (main_window の「編集の続き」に出す)
    # 種別ごとに積み先を分ける (クリップ用 = recent / アーカイブ用 = recent_archive)。
    # タブごとの一覧・コンボにその種別のものだけを並べるため (resolve9 §3-4)。
    # 積み方そのものは project_io.remember_recent にある (縦動画プロジェクトの
    # 作成画面からも同じ積み方で呼ぶため / ver9 resolve14 追補)。
    def _remember_recent(self, path, kind=None):
        try:
            project_io.remember_recent(self._settings, path,
                                       kind or self._project_kind())
            save_settings(self._settings)
        except Exception:  # noqa: BLE001 (履歴の保存に失敗しても編集は続けられる)
            _logger.warning("最近使ったプロジェクトの記録に失敗しました (処理は続行します)")

    # ------------------------------------------------------------------
    # 画面の大きさ・位置・分割位置の記憶 (ver8 resolve3 / resolve4)
    # ------------------------------------------------------------------

    # 記憶を分ける鍵。クリップ用とアーカイブ用では要る広さが違うため
    # (アーカイブ用は採点グラフのドックを載せる)、種別ごとに別で覚える。
    def _geometry_key(self):
        return self._project_kind()

    # 前回の大きさ・位置・モニターを復元する (§3-1)。
    #
    # saveGeometry() の控えにはどのモニターに居たか・最大化していたかも
    # 入るため、マルチディスプレイでも開いていた側へ戻る。
    # 記憶が無い・読めない・復元できないときは既定サイズで開く。
    def _restore_geometry(self, ui_cfg):
        self.resize(ui_cfg["window_width"], ui_cfg["window_height"])
        if not bool(ui_cfg["remember_window_geometry"]):
            return
        state = str((ui_cfg["window_geometry"] or {}).get(
            self._geometry_key(), "") or "")
        if not state:
            return
        try:
            raw = QByteArray(base64.b64decode(state.encode("ascii")))
        except (ValueError, UnicodeEncodeError):
            _logger.warning("保存された画面の大きさを読めないため既定で開きます")
            return
        if not self.restoreGeometry(raw):
            _logger.info("画面の大きさを復元できなかったため既定で開きます")
            self.resize(ui_cfg["window_width"], ui_cfg["window_height"])
            return
        self._pull_into_screen(ui_cfg)

    # 復元した位置が今あるモニターから外れていたら主モニターの中央へ戻す。
    #
    # 外部モニターを外した・解像度を変えた後に画面外へ開くと、窓を掴めず
    # 編集できなくなるため。端が少しかかっているだけでも掴めないので、
    # 「見えている幅と高さ」で判定する。
    def _pull_into_screen(self, ui_cfg):
        margin = max(int(ui_cfg["window_min_visible_px"]), 1)
        frame = self.frameGeometry()
        for screen in QGuiApplication.screens():
            shown = screen.availableGeometry().intersected(frame)
            if shown.width() >= margin and shown.height() >= margin:
                return
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        available = screen.availableGeometry()
        self.resize(self.size().boundedTo(available.size()))
        size = self.frameGeometry().size()
        self.move(available.center()
                  - QPoint(size.width() // 2, size.height() // 2))
        _logger.info(
            "前回の画面位置が今のモニター構成から外れているため主モニターで開きます")

    # 閉じるときに覚える画面の状態を 1 回の保存でまとめて書く (§3-3)。
    #
    # 大きさ・位置 (この画面) とドック配置 (アーカイブ用) は同じ setting.json へ
    # 書くため、閉じるたびに 2 度書かないよう 1 つにまとめる。
    def _save_window_state(self):
        try:
            store = self._settings.setdefault("timeline", {}).setdefault("ui", {})
            changed = self._collect_geometry(store)
            if self._collect_splitters(store):
                changed = True
            if self._collect_window_state(store):
                changed = True
            if changed:
                save_settings(self._settings)
        except Exception:  # noqa: BLE001 (記憶に失敗しても画面は閉じる)
            _logger.exception("画面の状態の保存に失敗しました (処理は続行します)")

    # 大きさ・位置・モニターを base64 で控える。書き換えたら True。
    def _collect_geometry(self, store):
        if not bool(self.controller.cfg["ui"]["remember_window_geometry"]):
            return False
        state = base64.b64encode(bytes(self.saveGeometry())).decode("ascii")
        saved = store.get("window_geometry")
        saved = dict(saved) if isinstance(saved, dict) else {}
        if saved.get(self._geometry_key()) == state:
            return False
        saved[self._geometry_key()] = state
        store["window_geometry"] = saved
        return True

    # 覚える分割 ("main" = プレビュー / Timeline, "upper" = プレビュー / インスペクタ)
    def _splitters(self):
        return {"main": self._splitter, "upper": self._upper_splitter}

    # 前回の分割位置を戻す (ver8 resolve4 §3-1)。
    #
    # 窓の大きさを先に復元してあるため (resolve3 §3-1)、控えたピクセル幅が
    # そのまま同じ見た目になる。読めない控えは捨てて既定の比率のままにする。
    def _restore_splitters(self, ui_cfg):
        if not bool(ui_cfg["remember_window_geometry"]):
            return
        saved = (ui_cfg["splitter_state"] or {}).get(self._geometry_key()) or {}
        for name, splitter in self._splitters().items():
            state = str(saved.get(name, "") or "")
            if not state:
                continue
            try:
                raw = QByteArray(base64.b64decode(state.encode("ascii")))
            except (ValueError, UnicodeEncodeError):
                _logger.warning(
                    "保存された分割位置を読めないため既定にします: %s", name)
                continue
            if not splitter.restoreState(raw):
                _logger.info("分割位置を復元できなかったため既定にします: %s", name)

    # 分割位置を base64 で控える。書き換えたら True。
    def _collect_splitters(self, store):
        if not bool(self.controller.cfg["ui"]["remember_window_geometry"]):
            return False
        saved = store.get("splitter_state")
        saved = dict(saved) if isinstance(saved, dict) else {}
        mine = saved.get(self._geometry_key())
        mine = dict(mine) if isinstance(mine, dict) else {}
        changed = False
        for name, splitter in self._splitters().items():
            state = base64.b64encode(
                bytes(splitter.saveState())).decode("ascii")
            if mine.get(name) == state:
                continue
            mine[name] = state
            changed = True
        if not changed:
            return False
        saved[self._geometry_key()] = mine
        store["splitter_state"] = saved
        return True

    # 派生画面が覚えたい状態を store (timeline.ui) へ足すフック。
    # 書き換えたら True を返す (保存は _save_window_state が 1 回で行う)。
    def _collect_window_state(self, store):
        return False

    # ------------------------------------------------------------------
    # プロキシ (ver6 resolve3)
    # ------------------------------------------------------------------

    # レンダ済みバーを塗り直す
    def _update_coverage(self):
        try:
            self.timeline_panel.ruler.set_coverage(
                self.proxy.coverage(), self.proxy.rendering_span())
        except Exception:  # noqa: BLE001 (表示の更新で編集を止めない)
            _logger.debug("レンダ済みバーを更新できませんでした")

    # 「今出力したら透かしが入るか」を先読みしてプレビューへ伝える (§4.5)
    #
    # 出力時の判定はサーバーの予約応答で決まる (ver5 resolve §5.4) が、編集画面の
    # 時点ではまだ予約していない。予約はポイントを消費するためプレビューでは行えない。
    # **分からないときは必ず「入る」側に倒す。** 「入らないと思っていたら入っていた」が
    # 最も損害の大きい失敗であり、renderer._confirm_blur_failure と同じ方針に揃える。
    def _update_watermark_hint(self):
        required = _watermark_hint(services_config.current_points())
        self.preview.set_watermark_required(required)
        if self.proxy.is_enabled():
            self.proxy.set_watermark_required(required)

    # ------------------------------------------------------------------
    # DaVinci Resolve 出力
    # ------------------------------------------------------------------

    def _on_export_resolve(self):
        # テロップの動きは FCPXML へ書けない (ver12 resolve2 §12 ①)。
        # <caption>/<title> に単語ごとの動きを書く仕様が無いため、
        # 黙って落とさず先に知らせる (SE と同じ扱い)。
        animated = [c for c in self.controller.timeline.subtitle_clips()
                    if c.has_animation()]
        if animated:
            answer = QMessageBox.question(
                self, tr("テロップの動きは引き継がれません"),
                tr("この Timeline には動き (アニメーション・フェード) を付けた"
                   "テロップが {count} 件ありますが、"
                   "DaVinci Resolve への書き出し (FCPXML) には含まれません。\n"
                   "動きを付けた動画が必要な場合は「決定」から出力してください。\n\n"
                   "このまま書き出しますか？", count=len(animated)),
                QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Yes)
            if answer != QMessageBox.Yes:
                return
        # SE は FCPXML へ書き出せない (ver12 resolve1 §16)。
        # 黙って落とすと Resolve 側で「音が無い」理由が分からないため先に知らせる。
        sounds = self.controller.timeline.sound_clips()
        if sounds:
            answer = QMessageBox.question(
                self, tr("SE は引き継がれません"),
                tr("この Timeline には SE が {count} 件ありますが、"
                   "DaVinci Resolve への書き出し (FCPXML) には含まれません。\n"
                   "SE を入れた動画が必要な場合は「決定」から出力してください。\n\n"
                   "このまま書き出しますか？", count=len(sounds)),
                QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Yes)
            if answer != QMessageBox.Yes:
                return
        run_resolve_export(
            self,
            lambda confirm: resolve_export.export_timeline(
                self.controller.timeline, self._settings, overwrite_confirm=confirm,
                points=services_config.current_points(),
                watermark_confirm_callback=watermark_confirm(
                    self, WATERMARK_MESSAGE_RESOLVE)),
        )

    # ------------------------------------------------------------------
    # 終了
    # ------------------------------------------------------------------

    # 編集結果の Timeline を返す
    def result_timeline(self):
        return self.controller.timeline

    # 編集結果と保存先をまとめて返す (resolve7 §5.10)。
    # 「名前を付けて保存」で保存先を変えていた場合、確定後の保存もそちらへ行かせる。
    def result_payload(self):
        return {"timeline": self.controller.timeline,
                "project_path": self._project_path}

    def accept(self):
        timeline = self.controller.timeline
        if not timeline.base_clips():
            QMessageBox.warning(
                self, tr("書き出せません"),
                tr("映像クリップが 1 つもありません。クリップを残してから決定してください。"))
            return
        _logger.info(
            "Timeline 編集確定: V %d クリップ / オーバーレイ %d 件 / 字幕 %d 件"
            "（使用 %d 件）/ ギャップ %d 件",
            len(timeline.base_clips()),
            len([e for e in timeline.overlay_elements()
                 if not isinstance(e, SubtitleClip)]),
            len(timeline.subtitle_clips(only_used=False)),
            len(timeline.subtitle_clips()),
            len(timeline.base_gaps()),
        )
        # 決定後はパイプラインが本体を上書き保存するため、自動保存は不要になる
        if self._save_enabled:
            self._discard_autosave()
        super().accept()

    # 編集済みのまま閉じようとしたら確認する (誤操作でパイプラインを中断させない)
    # × ボタンも QDialog の既定で reject() に落ちるため同じ経路を通る。
    def reject(self):
        if not self._confirm_close():
            return
        super().reject()

    # 閉じてよければ True。保存できる画面では 3 択で確認する (resolve7 §5.7 / C5)。
    def _confirm_close(self):
        if not self._save_enabled:
            # 保存できない画面は従来どおりの 2 択 (破棄しますか)
            if not self.controller.is_dirty():
                return True
            answer = QMessageBox.question(
                self, tr("編集を破棄しますか"),
                tr("Timeline の編集内容が破棄され、処理も中断されます。よろしいですか?"),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            return answer == QMessageBox.Yes
        if not self._project_cfg["confirm_on_close"] or not self.controller.is_modified():
            return True

        box = QMessageBox(self)
        box.setWindowTitle(tr("保存していない編集があります"))
        box.setText(tr("Timeline に保存していない編集があります。"))
        # パイプライン実行中は閉じると処理も止まる。再編集中は保存済みファイルが残る。
        box.setInformativeText(
            tr("閉じると編集内容は失われ、処理も中断されます。")
            if self._mode == "pipeline"
            else tr("閉じると保存していない編集は失われます。"))
        save = box.addButton(tr("保存して閉じる"), QMessageBox.AcceptRole)
        box.addButton(tr("保存せずに閉じる"), QMessageBox.DestructiveRole)
        cancel = box.addButton(tr("編集に戻る"), QMessageBox.RejectRole)
        box.setDefaultButton(cancel)      # 誤操作で消えないよう既定は「戻る」
        box.exec()
        clicked = box.clickedButton()
        if clicked is cancel:
            return False
        if clicked is save:
            return self.save_project()    # 保存に失敗したら閉じない
        # 「保存せずに閉じる」= 利用者が編集を捨てると決めた。
        # 自動保存は**異常終了に備えるもの**なので、意図して捨てたものを
        # 次に開くとき「復元しますか」と差し出すのはおかしいし、
        # 誰も使わないファイルが置き場に残り続ける (resolve.md §8-2 7-3)。
        self._discard_autosave()
        return True

    # 終了時に再生を止め、スレッドと一時ファイルを片づける (§10)
    def done(self, code):
        if self._autosave_timer is not None:
            self._autosave_timer.stop()
        # 窓を閉じる前に大きさ・位置を控える (ver8 resolve3 §3-3)
        self._save_window_state()
        try:
            self.preview.shutdown()
        except Exception:  # noqa: BLE001 (後片付けの失敗で終了を妨げない)
            _logger.exception("プレビューの後片付けに失敗しました")
        try:
            self.timeline_panel.shutdown()
        except Exception:  # noqa: BLE001 (同上)
            _logger.exception("Timeline の後片付けに失敗しました")
        try:
            self.proxy.shutdown()
        except Exception:  # noqa: BLE001 (同上)
            _logger.exception("プロキシの後片付けに失敗しました")
        super().done(code)


# プレビューで透かしを出すかを残高から先読みする (ver6 resolve3 §4.5)
#
# **ここは「予約の代わり」ではない。** 出力の可否はサーバーの応答だけで決める規約
# (services/points.py の冒頭 R9) を崩さないよう、判定結果をプレビューの表示にだけ使う。
#   ・ポイント機能が無い / 残高を一度も取れていない → True (安全側に倒す)
#   ・サブスク (無制限) → False
#   ・残高 0 → True
#
# 【限界】1 回ぶんの消費量はサーバーが予約時に決めるため、クライアントは知らない。
#   そのため「残高は残っているが 1 件ぶんには足りない」場合だけは先読みを外し、
#   プレビューに透かしが出ない。残高が 0 になった時点で必ず出る。
#   通信はしない (last_balance = 最後に取れた値) ので編集画面を開くのを遅らせない。
def _watermark_hint(points):
    if points is None:
        return True
    try:
        balance = points.last_balance()
    except Exception:  # noqa: BLE001 (先読みの失敗で編集を止めない)
        _logger.debug("透かしの先読みに失敗しました (安全側に倒します)")
        return True
    if not balance:
        return True
    if balance.get("unlimited"):
        return False
    available = balance.get("available")
    if available is None:
        available = balance.get("balance")
    if available is None:
        return True
    try:
        return int(available) <= 0
    except (TypeError, ValueError):
        return True


# 文字入力欄にフォーカスがある間、登録済みショートカットをすべて無効化する
# (resolve2 §5.5-3 / 回答 Q6:「入力欄にフォーカスがあるときはショートカットキーとしての
#  役割を果たさないようにしてほしい」)
# 防ぐ事故の例:
#   ・「わ」と打とうとして W でクリップが分割される
#   ・Space が打てない
#   ・BackSpace / Delete で文字ではなくクリップが消える
#   ・矢印キーで文字カーソルではなく再生ヘッドが動く
#   ・Ctrl+Z で入力ではなくタイムライン編集が取り消される
class _ShortcutGuard(QObject):

    _EDITORS = (QLineEdit, QPlainTextEdit, QTextEdit, QAbstractSpinBox)

    def __init__(self, shortcuts, parent=None):
        super().__init__(parent)
        self._shortcuts = list(shortcuts)
        application = QApplication.instance()
        if application is not None:
            application.focusChanged.connect(self._on_focus_changed)

    # キー入力を本来の意味で使う欄かどうか
    # コンボボックスは編集不可のものも含める。一覧から選ぶ操作では頭文字で
    # 項目を手繰るのが普通で (フォントは 400 件近くある)、W や A がショートカットへ
    # 吸われるとその文字で始まるフォントを選べなくなるため。
    def _is_editor(self, widget):
        return isinstance(widget, self._EDITORS) or isinstance(widget, QComboBox)

    def _on_focus_changed(self, _old, new):
        editing = self._is_editor(new)
        for shortcut in self._shortcuts:
            shortcut.setEnabled(not editing)


# フォーカスが外れたときにだけ確定を通知する複数行入力欄
# (1 打鍵ごとに編集コマンドを積んで Undo 履歴を埋め尽くさないため)
class _CommitOnFocusOutEdit(QPlainTextEdit):

    editing_finished = Signal()

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.editing_finished.emit()


# ==================================================================
# インスペクタ (選択要素の詳細編集)
# ==================================================================

class _InspectorPanel(QWidget):

    # 操作の結果をプレビュー下のステータスへ出す (Timeline の view と同じ規約)
    status_message = Signal(str)

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self._controller = controller
        self._clip = None
        self._updating = False
        self.setMinimumWidth(220)
        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)

        # インスペクタは文字と入力欄を載せる面のため濃いめのガラスにする (resolve3 §3-4)。
        # 分割ウィンドウの一区画として周囲と接するため角丸は付けない (resolve4 E1)。
        theme.mark_panel(self, strong=True, rounded=False)

        self.title_label = QLabel(tr("選択なし"))
        # 太字は QSS ではなくフォントで指定する (インライン指定の撤去 / §5.3)
        title_font = QFont(self.title_label.font())
        title_font.setBold(True)
        self.title_label.setFont(title_font)
        root.addWidget(self.title_label)

        self.info_label = QLabel("")
        self.info_label.setWordWrap(True)
        theme.mark_note(self.info_label)
        root.addWidget(self.info_label)

        # 字幕用の編集欄
        self.subtitle_widget = QWidget()
        form = QFormLayout(self.subtitle_widget)
        # 上の余白は情報欄 (番号・開始・尺) と離すためのものだった。
        # 字幕では情報欄を出さなくなったため 0 にして見出しの直下へ詰める。
        form.setContentsMargins(0, 0, 0, 0)
        self.text_edit = _CommitOnFocusOutEdit()
        self.text_edit.setPlaceholderText(tr("字幕テキスト (改行できます)"))
        self.text_edit.setFixedHeight(80)
        # 1 文字ごとにコマンドを積むと Undo 履歴が使い物にならなくなるため、
        # 入力欄からフォーカスが外れたときにまとめて確定する。
        self.text_edit.editing_finished.connect(self._on_text_changed)
        form.addRow(tr("字幕"), self.text_edit)

        # 役割はトラックが決める (ver9 resolve13 §3.6)。
        # 「役割をサブへ変えて色を変えて別トラックへ移す」3 手をやめ、
        # 「そのトラックへ置く」だけで済むようにするため、既定では出さない。
        # 設定 role_control_enabled=true で従来の操作へ戻せる。
        self.role_combo = None
        self.track_label = None
        if self._controller.cfg["subtitle_tracks"]["role_control_enabled"]:
            self.role_combo = QComboBox()
            for label, value in ((tr(t), v) for t, v in _ROLE_CHOICES):
                self.role_combo.addItem(label, value)
            # activated = 利用者が選び直したときだけ (フォントコンボと同じ流儀)。
            # currentIndexChanged だと、インスペクタの上でホイールを回した・
            # 矢印キーを押しただけで役割変更コマンドが飛び、テロップが移動して
            # しまう (ver9 resolve10 §2.4)。
            self.role_combo.activated.connect(self._on_role_changed)
            form.addRow(tr("役割"), self.role_combo)
        else:
            # 代わりに「どのトラックに載っているか」を見せる。文字色と見た目の
            # 出どころがここで分かるようにするため (読み取り専用)。
            self.track_label = QLabel("")
            theme.mark_note(self.track_label)
            form.addRow(tr("トラック"), self.track_label)

        # フォントは名前の直接入力ではなく一覧から選ぶ (設定画面・字幕編集画面と同じ形式)。
        # 先頭の空項目は「設定のフォントに従う」= font 未指定を表す。
        self.font_combo = QComboBox()
        self.font_combo.addItem(tr(_FONT_DEFAULT_LABEL), "")
        for family in QFontDatabase.families():
            self.font_combo.addItem(family, family)
            # 各項目を自フォントで描画してプレビュー代わりにする (resolve16 §4.1)
            self.font_combo.setItemData(
                self.font_combo.count() - 1,
                QFont(family, _FONT_PREVIEW_POINT_SIZE), Qt.FontRole)
        # activated = 利用者が選び直したときだけ。currentIndexChanged だと
        # 一覧を矢印キーで見て回るだけで Undo 履歴が埋まってしまう。
        self.font_combo.activated.connect(self._on_font_changed)
        form.addRow(tr("フォント"), self.font_combo)

        self.size_spin = QDoubleSpinBox()
        self.size_spin.setDecimals(0)
        self.size_spin.setRange(0, 999)
        self.size_spin.setSpecialValueText(tr("既定"))
        self.size_spin.editingFinished.connect(self._on_size_changed)
        form.addRow(tr("サイズ"), self.size_spin)

        # テロップ 1 本ごとの文字寄せ (ver9 resolve3 §R1)。
        # コンボではなく 3 つ並んだ排他ボタン (エクセルの配置ボタンと同じ操作感)。
        # 既定 (未指定) は設定の表示位置から求めたボタンを押した状態で見せる (§R3)。
        self.align_buttons = {}
        self._align_group = None
        if self._controller.cfg["subtitle_align"]["enabled"]:
            align_width = int(
                self._controller.cfg["ui"]["subtitle_align_button_width_px"])
            align_row = QWidget()
            align_layout = QHBoxLayout(align_row)
            align_layout.setContentsMargins(0, 0, 0, 0)
            align_layout.setSpacing(0)          # 隙間 0 で 1 つの帯に見せる
            self._align_group = QButtonGroup(self)
            self._align_group.setExclusive(True)    # 常に 1 つだけ選択される (要望)
            for value, label in _ALIGN_CHOICES:
                button = QPushButton(tr(label))
                button.setCheckable(True)
                button.setFixedWidth(align_width)
                # clicked = 利用者が押したときだけ。show_clip の流し込みでは発火しない
                button.clicked.connect(
                    lambda _checked=False, v=value: self._on_align_clicked(v))
                self._align_group.addButton(button)
                align_layout.addWidget(button)
                self.align_buttons[value] = button
            align_layout.addStretch(1)
            form.addRow(tr("文字寄せ"), align_row)

        # テロップ 1 本ごとのアニメーション (ver12 resolve2 §R4 / resolve2-add §7)。
        # 本文と同じ欄で設定できるようにする、が要望の条件 (request2 §1 B)。
        #   アニメーション : 種類 (なし / 震える / … / 黒ブラー縮小 の 12 種)
        #   フェード       : イン / アウト (種類と併用できる)
        # 廃止した Word Pop 用の「強調する語」の欄は出さない (resolve2-add §1)。
        self.animation_combo = None
        self.fade_in_check = None
        self.fade_out_check = None
        self.animation_note_label = None
        if self._controller.cfg["subtitle_animation"]["enabled"]:
            self.animation_combo = QComboBox()
            for value, label in _ANIMATION_CHOICES:
                self.animation_combo.addItem(tr(label), value)
            # activated = 利用者が選び直したときだけ (フォント・役割と同じ流儀)。
            # currentIndexChanged だと、欄の上でホイールを回しただけで
            # 動きが付いて Undo 履歴が埋まる (ver9 resolve10 §2.4)。
            self.animation_combo.activated.connect(self._on_animation_changed)
            form.addRow(tr("アニメーション"), self.animation_combo)

            fade_row = QWidget()
            fade_layout = QHBoxLayout(fade_row)
            fade_layout.setContentsMargins(0, 0, 0, 0)
            self.fade_in_check = QCheckBox(tr("イン"))
            self.fade_in_check.setToolTip(
                tr("表示のはじめにテロップを浮かび上がらせます\n"
                   "時間は setting.json の subtitle.animation.fade_in_ms で変わります"))
            self.fade_in_check.clicked.connect(self._on_fade_changed)
            fade_layout.addWidget(self.fade_in_check)
            self.fade_out_check = QCheckBox(tr("アウト"))
            self.fade_out_check.setToolTip(
                tr("表示の終わりにテロップを消していきます\n"
                   "時間は setting.json の subtitle.animation.fade_out_ms で変わります"))
            self.fade_out_check.clicked.connect(self._on_fade_changed)
            fade_layout.addWidget(self.fade_out_check)
            fade_layout.addStretch(1)
            form.addRow(tr("フェード"), fade_row)

            self.animation_note_label = QLabel("")
            self.animation_note_label.setWordWrap(True)
            theme.mark_note(self.animation_note_label)
            form.addRow("", self.animation_note_label)

        # 文字色・縁の色は「このクリップだけの上書き」(resolve6 §3-1)。
        # 空欄なら設定の役割色 (配信者/サブ/コメント) に従う。
        # 複数選択しているときは選択中の字幕すべてへ適用する (resolve6 §3-10)。
        swatch_width = int(self._controller.cfg["ui"]["subtitle_color_swatch_width_px"])
        self.color_field = ColorField(with_alpha=False, swatch_width_px=swatch_width)
        self.color_field.setToolTip(
            tr("選択中の字幕の文字色です。空欄にすると設定の役割色に戻ります\n"
            "複数選択しているときは選択中すべてに適用されます"))
        self.color_field.color_committed.connect(self._on_color_changed)
        form.addRow(tr("文字色"), self.color_field)

        # 縁は ASS 形式 (&HAABBGGRR) のため透明度も指定できる
        self.outline_color_field = ColorField(
            with_alpha=True, swatch_width_px=swatch_width)
        self.outline_color_field.setToolTip(
            tr("選択中の字幕の縁 (アウトライン) の色です。空欄にすると設定の役割色に戻ります\n"
            "複数選択しているときは選択中すべてに適用されます"))
        self.outline_color_field.color_committed.connect(self._on_outline_color_changed)
        form.addRow(tr("縁の色"), self.outline_color_field)

        # 複数選択のときだけ出す案内 (単一選択の見た目を変えないため既定は非表示)
        self.multi_note_label = QLabel("")
        self.multi_note_label.setWordWrap(True)
        theme.mark_note(self.multi_note_label)
        self.multi_note_label.setVisible(False)
        form.addRow("", self.multi_note_label)
        root.addWidget(self.subtitle_widget)

        # オーバーレイ (画像・動画) 用の編集欄 (resolve7 §5.5)。
        # 字幕用と同じ作りの「もう 1 つの器」として持ち、表示・非表示を切り替える。
        overlay_cfg = self._controller.cfg["overlay"]
        self.overlay_widget = QWidget()
        overlay_form = QFormLayout(self.overlay_widget)
        overlay_form.setContentsMargins(0, 6, 0, 0)

        self.scale_spin = QDoubleSpinBox()
        self.scale_spin.setDecimals(1)
        self.scale_spin.setRange(float(overlay_cfg["min_scale"]) * 100.0,
                                 float(overlay_cfg["max_scale"]) * 100.0)
        self.scale_spin.setSingleStep(float(overlay_cfg["scale_step_percent"]))
        self.scale_spin.setSuffix(" %")
        self.scale_spin.setToolTip(
            tr("キャンバス幅に対する大きさです (100% = 画面の横幅いっぱい)\n"
            "縦横比は常に保たれます"))
        # 1 打鍵ごとにコマンドを積まないよう、確定したときだけ反映する
        self.scale_spin.editingFinished.connect(self._on_scale_changed)
        overlay_form.addRow(tr("大きさ"), self.scale_spin)

        self.scale_note_label = QLabel("")
        theme.mark_note(self.scale_note_label)
        overlay_form.addRow("", self.scale_note_label)

        scale_buttons = QWidget()
        scale_row = QHBoxLayout(scale_buttons)
        scale_row.setContentsMargins(0, 0, 0, 0)
        self.native_size_button = QPushButton(tr("原寸"))
        self.native_size_button.setToolTip(tr("素材のピクセル数どおりの大きさにします"))
        self.native_size_button.clicked.connect(self._apply_native_scale)
        scale_row.addWidget(self.native_size_button)
        self.fit_width_button = QPushButton(tr("画面幅に合わせる"))
        self.fit_width_button.setToolTip(tr("キャンバスの横幅いっぱい (100%) にします"))
        self.fit_width_button.clicked.connect(
            lambda: self._apply_scale(1.0))
        scale_row.addWidget(self.fit_width_button)
        overlay_form.addRow("", scale_buttons)
        root.addWidget(self.overlay_widget)

        # V1 (ベース映像) 用の編集欄 (ver9 resolve6 §4.4)。
        # 字幕用・オーバーレイ用と同じ場所に置き、選択に応じて出し分ける。
        #
        # **倍率の基準がオーバーレイと違う。** オーバーレイの「大きさ」は
        # キャンバス幅に対する比率だが、V1 の「拡大率」はキャンバスへ収めた状態に
        # 対する倍率で、100% が「今の見た目」になる (§3.1)。
        # 取り違えを防ぐため、ラベルも言葉を分けている (大きさ / 拡大率)。
        self.base_widget = QWidget()
        base_form = QFormLayout(self.base_widget)
        base_form.setContentsMargins(0, 6, 0, 0)

        base_cfg = self._controller.cfg["base_zoom"]
        self.zoom_spin = QDoubleSpinBox()
        self.zoom_spin.setDecimals(1)
        self.zoom_spin.setRange(float(base_cfg["min"]) * 100.0,
                                float(base_cfg["max"]) * 100.0)
        self.zoom_spin.setSingleStep(float(base_cfg["step_percent"]))
        self.zoom_spin.setSuffix(" %")
        self.zoom_spin.setToolTip(
            tr("映像の拡大率です (100% = 画面に収めた元の大きさ)\n"
            "縦横比は常に保たれます。100% 以外のときはプレビューを"
            "ドラッグして位置を変えられます"))
        # 1 打鍵ごとにコマンドを積まないよう、確定したときだけ反映する
        self.zoom_spin.editingFinished.connect(self._on_zoom_changed)
        base_form.addRow(tr("拡大率"), self.zoom_spin)

        self.zoom_note_label = QLabel("")
        self.zoom_note_label.setWordWrap(True)
        theme.mark_note(self.zoom_note_label)
        base_form.addRow("", self.zoom_note_label)

        self.reset_zoom_button = QPushButton(tr("等倍に戻す"))
        self.reset_zoom_button.setToolTip(
            tr("拡大率を 100% に戻します (位置も中央へ戻ります)"))
        self.reset_zoom_button.clicked.connect(lambda: self._apply_zoom(1.0))
        base_form.addRow("", self.reset_zoom_button)
        root.addWidget(self.base_widget)

        # SE (効果音) 用の編集欄 (ver12 resolve1 §8)。
        # 右クリックの刻み (+6/+3/0/-3/-6 dB) では足りない追い込みを、
        # 再生しながらスライダで合わせられるようにする。
        self.sound_widget = QWidget()
        sound_form = QFormLayout(self.sound_widget)
        sound_form.setContentsMargins(0, 6, 0, 0)

        sound_cfg = self._controller.cfg["sound_tracks"]
        self._sound_step_db = float(sound_cfg["gain_step_db"])
        gain_row = QWidget()
        gain_layout = QHBoxLayout(gain_row)
        gain_layout.setContentsMargins(0, 0, 0, 0)
        self.gain_slider = QSlider(Qt.Horizontal)
        # スライダは整数しか持てないため「刻み何個ぶんか」で持つ
        self.gain_slider.setRange(
            int(round(float(sound_cfg["gain_min_db"]) / self._sound_step_db)),
            int(round(float(sound_cfg["gain_max_db"]) / self._sound_step_db)))
        self.gain_slider.setToolTip(
            tr("SE の音量です (0 dB = 素材のまま)\n"
               "動かしている間は表示だけが変わり、離したときに確定します"))
        # 動かしている間は数値だけ更新し、離したときに 1 回だけコマンドを積む。
        # 1 px ごとに積むと Undo 履歴が使い物にならなくなる (resolve1 §6.3)。
        self.gain_slider.valueChanged.connect(self._on_gain_slider_moved)
        self.gain_slider.sliderReleased.connect(self._on_gain_committed)
        gain_layout.addWidget(self.gain_slider, 1)
        self.gain_value_label = QLabel("0.0 dB")
        self.gain_value_label.setMinimumWidth(64)
        self.gain_value_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        gain_layout.addWidget(self.gain_value_label)
        sound_form.addRow(tr("音量"), gain_row)

        sound_buttons = QWidget()
        sound_button_layout = QHBoxLayout(sound_buttons)
        sound_button_layout.setContentsMargins(0, 0, 0, 0)
        self.sound_mute_check = QCheckBox(tr("ミュート"))
        self.sound_mute_check.toggled.connect(self._on_sound_mute_toggled)
        sound_button_layout.addWidget(self.sound_mute_check)
        self.reset_gain_button = QPushButton(tr("0 dB に戻す"))
        self.reset_gain_button.setToolTip(tr("音量を素材のまま (0 dB) に戻します"))
        self.reset_gain_button.clicked.connect(lambda: self._apply_gain(0.0))
        sound_button_layout.addWidget(self.reset_gain_button)
        sound_form.addRow("", sound_buttons)

        self.sound_note_label = QLabel("")
        self.sound_note_label.setWordWrap(True)
        theme.mark_note(self.sound_note_label)
        sound_form.addRow("", self.sound_note_label)
        root.addWidget(self.sound_widget)

        self.reset_position_button = QPushButton(tr("位置を既定へ戻す"))
        self.reset_position_button.setToolTip(
            tr("ドラッグで動かした位置を捨てて、設定の配置・余白に従わせます"))
        self.reset_position_button.clicked.connect(self._reset_position)
        root.addWidget(self.reset_position_button)

        root.addStretch(1)
        self.subtitle_widget.setVisible(False)
        self.overlay_widget.setVisible(False)
        self.base_widget.setVisible(False)
        self.reset_position_button.setVisible(False)

    # 選択要素を表示する
    def show_clip(self, clip):
        self._clip = clip
        self._updating = True
        try:
            if clip is None:
                self.title_label.setText(tr("選択なし"))
                self.info_label.setText(
                    tr("Timeline のクリップ、またはプレビュー上の画像・字幕を選ぶと"
                    "ここに詳細が出ます。"))
                self.info_label.setVisible(True)
                self.subtitle_widget.setVisible(False)
                self.overlay_widget.setVisible(False)
                self.base_widget.setVisible(False)
                self.sound_widget.setVisible(False)
                self.reset_position_button.setVisible(False)
                return
            is_subtitle = isinstance(clip, SubtitleClip)
            self.subtitle_widget.setVisible(is_subtitle)
            # SE (効果音) の音量欄 (ver12 resolve1 §8)
            is_sound = isinstance(clip, SoundClip)
            self.sound_widget.setVisible(is_sound)
            if is_sound:
                self._show_sound(clip)
            is_overlay = self._is_overlay_clip(clip)
            self.overlay_widget.setVisible(is_overlay)
            if is_overlay:
                self._show_overlay_scale(clip)
            # V1 (ベース映像) の拡大率 (ver9 resolve6)
            is_base = self._is_base_video_clip(clip)
            self.base_widget.setVisible(is_base)
            if is_base:
                self._show_base_zoom(clip)
            # SE は映像を持たないため「位置を既定へ戻す」は出さない
            self.reset_position_button.setVisible(not is_sound)
            self.title_label.setText(self._title_for(clip))
            info = self._info_for(clip)
            self.info_label.setText(info)
            # 出す内容が無いときは欄ごと隠す。空の QLabel を残すと
            # レイアウトに高さだけが残り、下の編集欄との間に隙間ができる。
            self.info_label.setVisible(bool(info))
            if is_subtitle:
                self.text_edit.setPlainText(clip.text.replace("\\N", "\n"))
                if self.role_combo is not None:
                    index = self.role_combo.findData(clip.role)
                    self.role_combo.setCurrentIndex(max(index, 0))
                if self.track_label is not None:
                    self.track_label.setText(self._track_note(clip))
                self._set_font(clip.font or "")
                self.size_spin.setValue(float(clip.font_size or 0))
                # 色は先頭 1 件の値を出す (複数選択で値が違っても「複数値」は持たない)
                self.color_field.set_value(clip.color)
                self.outline_color_field.set_value(clip.outline_color)
                self._show_align(clip)
                # アニメーション (ver12 resolve2 §R4)。本文と同じ欄に出す。
                self._show_animation(clip)
                self._update_multi_note()
        finally:
            self._updating = False

    # インスペクタへ出す「どのトラックに載っているか」(ver9 resolve13 §3.6)
    #
    # 役割コントロールを外した代わりに、見た目の出どころをここで見せる。
    # 文字色は 個別 → トラック → 設定 の順で決まるため、どれが効いているかを添える。
    def _track_note(self, clip):
        track = self._controller.timeline.track_of_clip(clip.id)
        if track is None:
            return ""
        if clip.color:
            return tr("{track}（このテロップだけの色）", track=track.id)
        color = subtitle_style.track_color(track)
        if color:
            return tr("{track}（文字色 {color}）", track=track.id, color=color)
        return tr("{track}（文字色は設定に従う）", track=track.id)

    # フォントを選択状態にする。一覧に無い指定 (別 PC で作った案件・未導入のフォント)
    # は項目を足してから選ぶ。黙って「設定のフォント」へ戻すと指定が失われるため。
    def _set_font(self, family):
        if not family:
            self.font_combo.setCurrentIndex(0)
            return
        index = self.font_combo.findData(family)
        if index < 0:
            self.font_combo.addItem(family, family)
            index = self.font_combo.count() - 1
        self.font_combo.setCurrentIndex(index)

    # 表示を作り直す (編集後)
    def refresh(self):
        clip_id = getattr(self._clip, "id", None)
        if clip_id is None:
            return
        self.show_clip(self._controller.timeline.clip_by_id(clip_id))

    # 選択中の字幕クリップ ID を返す (色の一括適用の対象 / resolve6 §3-10)
    # 字幕以外 (映像・音声クリップ) が混ざっていてもここで振り分ける。
    def _selected_subtitle_ids(self):
        timeline = self._controller.timeline
        ids = [i for i in self._controller.selected_ids()
               if isinstance(timeline.clip_by_id(i), SubtitleClip)]
        # 選択が空のまま表示だけしている場合 (プレビュー側の選択など) に備える
        if not ids and isinstance(self._clip, SubtitleClip):
            ids = [self._clip.id]
        return ids

    # 複数選択のときだけ「色は選択中すべてに効く」ことを案内する
    def _update_multi_note(self):
        count = len(self._selected_subtitle_ids())
        self.multi_note_label.setVisible(count > 1)
        if count > 1:
            self.multi_note_label.setText(
                tr("※ 文字色・縁の色・文字寄せ・アニメーションは選択中の {count} 件"
                   "すべてに適用されます"
                   "（字幕・役割・フォント・サイズはこの 1 件のみ）", count=count))

    # 文字寄せボタンの表示を現在の値に合わせる (ver9 resolve3 §R3 / §R5)
    # 未指定のときは設定の表示位置 (縦動画なら縦の値) から求めた寄せを押しておく。
    def _show_align(self, clip):
        if self._align_group is None:
            return
        allowed = self._align_allowed(clip)
        current = (subtitle_generator.normalize_align(clip.align)
                   or subtitle_generator.align_of_alignment(
                       self._role_alignment(clip.role)))
        tooltip = self._align_tooltip(allowed)
        for value, button in self.align_buttons.items():
            button.setChecked(value == current)
            button.setEnabled(allowed)
            button.setToolTip(tooltip)

    # この字幕の文字寄せを変えられるか (コメントはアイコン・背景の配置が決まっている)
    def _align_allowed(self, clip):
        if clip.role != "comment":
            return True
        return bool(self._controller.cfg["subtitle_align"]["allow_comment_role"])

    # 役割に対応する設定の表示位置 (コメントは comment_alignment / 他は alignment)
    # 参照するのはプレビューと同じ実効設定 (縦動画では縦の値)。
    def _role_alignment(self, role):
        eff_cfg = self._controller.effective_subtitle_cfg()
        if role == "comment" and eff_cfg.get("comment_alignment") is not None:
            return eff_cfg.get("comment_alignment")
        return eff_cfg.get("alignment", 2)

    def _align_tooltip(self, allowed):
        if not allowed:
            return tr("コメントはアイコンと背景の配置が決まっているため、"
                      "文字寄せを変えられません")
        return tr("複数行になったテロップの行の揃えです\n"
                  "テロップの表示位置 (左右・上下) は動きません。"
                  "1 行のテロップでは見た目は変わりません")

    # 文字寄せボタン。選択中の字幕すべてへ 1 コマンドで適用する (§R7 / Undo 1 手)
    def _on_align_clicked(self, value):
        if self._updating or not isinstance(self._clip, SubtitleClip):
            return
        cfg = self._controller.cfg["subtitle_align"]
        # 既に効いている値をもう一度押したら「設定に従う」へ戻す (§R4)
        if (cfg["clear_on_reclick"]
                and subtitle_generator.normalize_align(self._clip.align) == value):
            value = ""
        ids = (self._selected_subtitle_ids() if cfg["apply_to_selection"]
               else [self._clip.id])
        targets, skipped = self._align_targets(ids)
        if not targets:
            self.status_message.emit(tr("文字寄せを変えられるテロップがありません"))
            self._show_align(self._clip)        # 押された見た目を元へ戻す
            return
        self._controller.edit_subtitles(targets, align=value)
        # 「設定に従う」へ戻したときは押されているボタンが変わるため、ここで引き直す
        # (排他ボタンは押し直しただけでは checked が外れない)
        self._show_align(self._clip)
        self.status_message.emit(self._align_message(value, len(targets), skipped))

    # 寄せを変えられる字幕だけを選び出す (戻り値 (対象 ID, 除外した件数))
    def _align_targets(self, clip_ids):
        timeline = self._controller.timeline
        targets = []
        skipped = 0
        for clip_id in clip_ids:
            clip = timeline.clip_by_id(clip_id)
            if not isinstance(clip, SubtitleClip):
                continue
            if self._align_allowed(clip):
                targets.append(clip_id)
            else:
                skipped += 1
        return targets, skipped

    def _align_message(self, value, count, skipped):
        label = dict(_ALIGN_CHOICES).get(value, "")
        if not value:
            message = (tr("文字寄せを設定に戻しました") if count <= 1
                       else tr("{count} 件の文字寄せを設定に戻しました", count=count))
        elif count <= 1:
            message = tr("文字寄せを「{align}」にしました", align=tr(label))
        else:
            message = tr("{count} 件の文字寄せを「{align}」にしました",
                         count=count, align=tr(label))
        if skipped:
            message += tr(" ({count} 件はコメントのため変えていません)", count=skipped)
        return message

    # ------------------------------------------------------------------
    # テロップアニメーション (ver12 resolve2 §R4)
    # ------------------------------------------------------------------

    # 欄の表示を現在の値に合わせる (文字寄せの _show_align と同じ役割)
    def _show_animation(self, clip):
        if self.animation_combo is None:
            return
        allowed = self._animation_allowed(clip)
        index = self.animation_combo.findData(clip.animation or "")
        self.animation_combo.setCurrentIndex(max(index, 0))
        self.animation_combo.setEnabled(allowed)
        self.animation_combo.setToolTip(self._animation_tooltip(allowed))
        self.fade_in_check.setChecked(bool(clip.fade_in))
        self.fade_out_check.setChecked(bool(clip.fade_out))
        note = self._animation_note(clip, allowed)
        self.animation_note_label.setText(note)
        self.animation_note_label.setVisible(bool(note))

    # 動きを付けられるテロップか (コメントは背景とアイコンが追従できない / §12 ②)
    def _animation_allowed(self, clip):
        return str(getattr(clip, "role", "")) != "comment"

    def _animation_tooltip(self, allowed):
        if not allowed:
            return tr("コメントは背景の箱とアイコンが動きに追従できないため、"
                      "フェードだけ使えます")
        return tr("選択中のテロップに動きを付けます\n"
                  "動きの量 (時間・大きさ・ぼかし) は setting.json の "
                  "subtitle.animation で変わります")

    # 欄の下に出す注意書き (黙って崩さず、効き方が変わることを先に知らせる)
    def _animation_note(self, clip, allowed):
        if not allowed:
            return tr("※ コメントはフェードのみ使えます（背景とアイコンが"
                      "動きに追従できないため）")
        return ""

    # 動きの種類。選択中のテロップすべてへ 1 コマンドで適用する (Undo 1 手)
    def _on_animation_changed(self, _index=0):
        if self._updating or not isinstance(self._clip, SubtitleClip):
            return
        value = str(self.animation_combo.currentData() or "")
        targets, skipped = self._animation_targets()
        if not targets:
            self.status_message.emit(tr("動きを付けられるテロップがありません"))
            self._show_animation(self._clip)
            return
        self._controller.edit_subtitles(targets, animation=value)
        self._show_animation(self._clip)
        label = dict(_ANIMATION_CHOICES).get(value, "")
        if not value:
            message = (tr("動きを外しました") if len(targets) <= 1
                       else tr("{count} 件の動きを外しました", count=len(targets)))
        elif len(targets) <= 1:
            message = tr("動きを「{name}」にしました", name=tr(label))
        else:
            message = tr("{count} 件の動きを「{name}」にしました",
                         count=len(targets), name=tr(label))
        if skipped:
            message += tr(" ({count} 件はコメントのため変えていません)", count=skipped)
        self.status_message.emit(message)

    # フェード (イン / アウト)。コメントにも掛けられるため対象を絞らない。
    def _on_fade_changed(self, _checked=False):
        if self._updating or not isinstance(self._clip, SubtitleClip):
            return
        ids = self._animation_target_ids()
        if not ids:
            return
        self._controller.edit_subtitles(
            ids, fade_in=bool(self.fade_in_check.isChecked()),
            fade_out=bool(self.fade_out_check.isChecked()))
        self._show_animation(self._clip)
        if len(ids) > 1:
            self.status_message.emit(
                tr("{count} 件のフェードを変えました", count=len(ids)))

    # 適用先の ID (設定で「選択中すべて」か「この 1 件」かが変わる)
    def _animation_target_ids(self):
        if self._controller.cfg["subtitle_animation"]["apply_to_selection"]:
            return self._selected_subtitle_ids()
        return [self._clip.id] if isinstance(self._clip, SubtitleClip) else []

    # 動きを付けられるテロップだけを選び出す (戻り値 (対象 ID, 除外した件数))
    def _animation_targets(self):
        timeline = self._controller.timeline
        targets = []
        skipped = 0
        for clip_id in self._animation_target_ids():
            clip = timeline.clip_by_id(clip_id)
            if not isinstance(clip, SubtitleClip):
                continue
            if self._animation_allowed(clip):
                targets.append(clip_id)
            else:
                skipped += 1
        return targets, skipped

    def _title_for(self, clip):
        if isinstance(clip, SubtitleClip):
            count = len(self._selected_subtitle_ids())
            return (tr("字幕クリップ") if count <= 1
                    else tr("字幕クリップ（{count} 件選択）", count=count))
        if isinstance(clip, AudioClip):
            return tr("音声クリップ")
        if isinstance(clip, SoundClip):
            return tr("SE (効果音)")
        origin = clip.origin_type()
        return tr({"opening": "オープニング", "ending": "エンディング",
                   "silence_cut": "本編クリップ",
                   "user_media": "追加メディア"}.get(origin, "クリップ"))

    # インスペクタ上部の情報行を組む。
    # 字幕 (テロップ) は番号・開始・尺を出さない (利用者要望 / 2026-11-01)。
    # 空文字を返すと show_clip が情報欄ごと隠し、下の編集欄が上へ詰まる。
    def _info_for(self, clip):
        timeline = self._controller.timeline
        if isinstance(clip, SubtitleClip):
            return ""
        if isinstance(clip, AudioClip):
            start = clip.timeline_start(timeline)
            return tr("{id} / リンク: {link}\n"
                      "開始 {start}\n"
                      "※ 時刻は映像クリップから導出されます",
                      id=clip.id, link=clip.link_clip,
                      start=format_time_precise(start or 0))
        lines = [
            f"{clip.id}",
            tr("開始 {start}", start=format_time_precise(clip.timeline_start)),
            tr("尺 {sec:.2f} 秒", sec=clip.duration),
        ]
        if not isinstance(clip, SubtitleClip):
            media = timeline.media_by_id(clip.media_id)
            if media is not None:
                lines.append(tr("素材 {name}",
                                name=os.path.basename(media.path)))
            lines.append(tr("素材内 {start:.2f}〜{end:.2f} 秒",
                            start=clip.source_in, end=clip.source_out))
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # 大きさ (オーバーレイ / resolve7 §5.5)
    # ------------------------------------------------------------------

    # 「大きさ」欄を出す対象か。
    # 対象は オーバーレイの映像・画像クリップ だけで、
    #   ・字幕      … 大きさはフォントサイズで表す (二重の指定手段を作らない)
    #   ・音声      … 見た目を持たない
    #   ・ベース映像 (本編・OP・ED) … 倍率の基準が違うため「拡大率」欄で扱う
    #                                 (ver9 resolve6 §3.1 / _is_base_video_clip)
    # は出さない。
    def _is_overlay_clip(self, clip):
        if clip is None or isinstance(clip, (SubtitleClip, AudioClip)):
            return False
        if not hasattr(clip, "transform"):
            return False
        timeline = self._controller.timeline
        track = timeline.track_of_clip(clip.id)
        base = timeline.base_video_track()
        if track is None:
            return False
        return base is None or track.id != base.id

    # 現在の拡大率を欄へ出し、実寸の目安を添える
    def _show_overlay_scale(self, clip):
        scale = float(clip.transform.scale or 1.0)
        self.scale_spin.setValue(scale * 100.0)
        timeline = self._controller.timeline
        media = timeline.media_by_id(clip.media_id)
        width_px = int(round(timeline.width * scale))
        if media is not None and media.width and media.height:
            height_px = int(round(width_px * float(media.height) / float(media.width)))
            self.scale_note_label.setText(
                tr("{width} × {height} px 相当", width=width_px, height=height_px))
        else:
            self.scale_note_label.setText(tr("幅 {width} px 相当", width=width_px))
        self.native_size_button.setEnabled(native_scale(timeline, clip) is not None)

    # ------------------------------------------------------------------
    # 拡大率 (V1 / ver9 resolve6 §4.4)
    # ------------------------------------------------------------------

    # 「拡大率」欄を出す対象か。
    # ベース映像トラックの映像クリップだけが対象。字幕・音声・オーバーレイは出さない。
    def _is_base_video_clip(self, clip):
        if not self._controller.cfg["base_zoom"]["enabled"]:
            return False
        return commands.is_base_video_clip(self._controller.timeline, clip)

    # 縦動画の切り抜き指定があるか (ver9 resolve6 §3.6)。
    # 切り抜きは「どこを切ってどこへ置くか」を既に決めているため拡大率と併用しない。
    def _has_crop_layout(self):
        timeline = self._controller.timeline
        layout = crop.load(timeline)
        if layout is None:
            return False
        media = timeline.media_by_id(str(layout.get("media_id") or ""))
        return crop.is_valid(layout, media, timeline.width, timeline.height)

    # 現在の拡大率を欄へ出し、実寸の目安と操作の案内を添える
    def _show_base_zoom(self, clip):
        zoom = float(clip.transform.scale or 1.0)
        self.zoom_spin.setValue(zoom * 100.0)
        timeline = self._controller.timeline
        media = timeline.media_by_id(clip.media_id)

        # 切り抜き指定があるときは触らせない (理由を書いて無効にする)
        cropped = self._has_crop_layout()
        self.zoom_spin.setEnabled(not cropped)
        self.reset_zoom_button.setEnabled(not cropped and abs(zoom - 1.0) > 1e-4)
        if cropped:
            self.zoom_note_label.setText(
                tr("縦動画の切り抜きで位置と大きさを指定しているため、"
                   "拡大率は使えません"))
            return

        fit_w, fit_h = compositor.fit_size_px(
            getattr(media, "width", 0), getattr(media, "height", 0),
            timeline.width, timeline.height)
        lines = []
        if fit_w > 0 and fit_h > 0:
            lines.append(tr("{width} × {height} px 相当",
                            width=int(round(fit_w * zoom)),
                            height=int(round(fit_h * zoom))))
        if abs(zoom - 1.0) <= 1e-4:
            lines.append(tr("100% 以外にすると、プレビューをドラッグして"
                            "位置を変えられます"))
        else:
            lines.append(tr("プレビューをドラッグすると位置を変えられます"))
        self.zoom_note_label.setText("\n".join(lines))

    # ------------------------------------------------------------------
    # SE (効果音) の音量 (ver12 resolve1 §8)
    # ------------------------------------------------------------------

    # 選択中の SE の音量・ミュートを欄へ出す
    def _show_sound(self, clip):
        locked = self._is_locked(clip)
        self.gain_slider.setValue(self._gain_to_slider(clip.gain_db))
        self.gain_value_label.setText(self._gain_text(clip.gain_db))
        self.gain_slider.setEnabled(not locked and not clip.muted)
        self.sound_mute_check.setChecked(bool(clip.muted))
        self.sound_mute_check.setEnabled(not locked)
        self.reset_gain_button.setEnabled(
            not locked and abs(clip.gain_db) > 1e-6)

        count = len(self._selected_sound_ids())
        lines = []
        if clip.muted:
            lines.append(tr("ミュート中のため、この SE は鳴りません"))
        if count > 1:
            lines.append(tr("※ 音量・ミュートは選択中の {count} 件すべてに適用されます",
                            count=count))
        if locked:
            lines.append(tr("トラックがロックされているため変更できません"))
        self.sound_note_label.setText("\n".join(lines))
        self.sound_note_label.setVisible(bool(lines))

    # 選択中の SE の ID (音量の一括適用の対象)
    def _selected_sound_ids(self):
        timeline = self._controller.timeline
        ids = [i for i in self._controller.selected_ids()
               if isinstance(timeline.clip_by_id(i), SoundClip)]
        if not ids and isinstance(self._clip, SoundClip):
            ids = [self._clip.id]
        return ids

    # そのクリップの載っているトラックがロックされているか
    def _is_locked(self, clip):
        track = self._controller.timeline.track_of_clip(clip.id)
        return bool(track is not None and track.locked)

    def _gain_to_slider(self, gain_db):
        return int(round(float(gain_db) / self._sound_step_db))

    def _slider_to_gain(self, value):
        return float(value) * self._sound_step_db

    def _gain_text(self, gain_db):
        return f"{float(gain_db):+.1f} dB" if abs(float(gain_db)) > 1e-6 else "0.0 dB"

    # ドラッグ中: 数値表示だけ更新する (コマンドは積まない)
    def _on_gain_slider_moved(self, value):
        self.gain_value_label.setText(self._gain_text(self._slider_to_gain(value)))
        if self._updating or self.gain_slider.isSliderDown():
            return
        # キーボード操作・ホイールではここで確定する (離す操作が無いため)
        self._apply_gain(self._slider_to_gain(value))

    # スライダを離した: ここで 1 回だけコマンドを積む
    def _on_gain_committed(self):
        if self._updating:
            return
        self._apply_gain(self._slider_to_gain(self.gain_slider.value()))

    # 選択中の SE すべてへ音量を適用する
    def _apply_gain(self, gain_db):
        ids = self._selected_sound_ids()
        if not ids:
            return
        changed = 0
        for clip_id in ids:
            if self._controller.set_audio_gain(clip_id, gain_db):
                changed += 1
        if not changed:
            return
        if len(ids) > 1:
            self.status_message.emit(
                tr("{count} 件の SE の音量を {gain} にしました",
                   count=changed, gain=self._gain_text(gain_db)))
        else:
            self.status_message.emit(
                tr("SE の音量を {gain} にしました", gain=self._gain_text(gain_db)))

    # ミュートの切り替え (選択中すべて)
    def _on_sound_mute_toggled(self, muted):
        if self._updating:
            return
        for clip_id in self._selected_sound_ids():
            self._controller.set_audio_muted(clip_id, bool(muted))

    def _on_zoom_changed(self):
        if self._updating or not self._is_base_video_clip(self._clip):
            return
        self._apply_zoom(self.zoom_spin.value() / 100.0)

    def _apply_zoom(self, zoom):
        if self._clip is None or zoom is None:
            return
        if not self._is_base_video_clip(self._clip) or self._has_crop_layout():
            return
        self._controller.zoom_base_clip(self._clip.id, zoom)

    def _on_scale_changed(self):
        if self._updating or not self._is_overlay_clip(self._clip):
            return
        self._apply_scale(self.scale_spin.value() / 100.0)

    def _apply_scale(self, scale):
        if self._clip is None or scale is None:
            return
        self._controller.resize_overlay(self._clip.id, scale)

    # 素材のピクセル数どおりの大きさへ戻す
    def _apply_native_scale(self):
        if self._clip is None:
            return
        self._apply_scale(native_scale(self._controller.timeline, self._clip))

    # ------------------------------------------------------------------
    # 編集
    # ------------------------------------------------------------------

    def _on_text_changed(self):
        if self._updating or not isinstance(self._clip, SubtitleClip):
            return
        text = self.text_edit.toPlainText().replace("\n", "\\N")
        self._controller.edit_subtitle(self._clip.id, text=text)

    # 役割を変えるとコメント用トラック (S2) への移動も一緒に行う (ver3 resolve11 §5.8)。
    # 移動できなくても役割の変更は通る (出力は役割が決めるため見た目は正しく出る)。
    # 移動するのは S1 / コメント用トラックに居るテロップだけで、利用者が増やした
    # トラック (S3 以降) へ置いたテロップはその場に残る (ver9 resolve10 §3.2)。
    def _on_role_changed(self):
        if (self._updating or self.role_combo is None
                or not isinstance(self._clip, SubtitleClip)):
            return
        result = self._controller.change_subtitle_role(
            self._clip.id, self.role_combo.currentData())
        if not result["changed"]:
            return
        if result["moved"]:
            track = self._controller.timeline.track_of_clip(self._clip.id)
            self.status_message.emit(
                tr("コメントトラック({track})へ移しました", track=track.id) if track
                else tr("コメントトラックへ移しました"))
        elif result["blocked"]:
            self.status_message.emit(
                tr("同じ時間にコメントがあるため、役割だけ変更しました"))
        elif result["skipped"]:
            # 増やしたトラックへ置いたテロップは動かさない (ver9 resolve10 §3.5)
            self.status_message.emit(
                tr("テロップの置き場所はそのままで役割だけ変更しました"))

    def _on_font_changed(self):
        if self._updating or not isinstance(self._clip, SubtitleClip):
            return
        self._controller.edit_subtitle(
            self._clip.id, font=self.font_combo.currentData() or "")

    def _on_size_changed(self):
        if self._updating or not isinstance(self._clip, SubtitleClip):
            return
        value = int(self.size_spin.value())
        self._controller.edit_subtitle(
            self._clip.id, font_size=value if value > 0 else None)

    # 色は選択中の字幕すべてへ適用する (1 コマンド = Undo 1 手 / resolve6 §3-10)
    def _on_color_changed(self, value):
        if self._updating:
            return
        ids = self._selected_subtitle_ids()
        if ids:
            self._controller.edit_subtitles(ids, color=value)

    def _on_outline_color_changed(self, value):
        if self._updating:
            return
        ids = self._selected_subtitle_ids()
        if ids:
            self._controller.edit_subtitles(ids, outline_color=value)

    # ドラッグで付いた位置指定を捨てる (字幕は設定の配置へ戻る)
    def _reset_position(self):
        if self._clip is None:
            return
        self._controller.move_overlay(self._clip.id, None, None)
