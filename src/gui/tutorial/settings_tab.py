# 設定画面の「チュートリアル」タブ (docs/request/ver15/resolve.md §7)
#
# 要望「設定画面に配置するチュートリアル画面から再度チュートリアルを行える」に対応する。
#   ・はじめて使うときに自動で表示する (tutorial.auto_start) の切り替え
#   ・章ごとの一覧 (章名 / 対象画面 / 状態 / ボタン)
#   ・最初からやり直す (state.reset)
#
# 状態は**画面の「保存」を待たずにその場で書く** (resolve §2.4 D3)。
# 設定画面を開いたままチュートリアルが進んでも消えないよう、書き込みは
# state.py (= setting.json を読み直して差し替える) に寄せてある。
#
# 一覧に出すのは**実装済みの章だけ**である (chapters.CHAPTERS にある章)。
# 章が増えればここは何も変えずに行が増える。
from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from PySide6.QtCore import QUrl

from .. import theme
from . import chapters, registry, state
from ...i18n import tr
from ...utils.logger import get_logger

_logger = get_logger(__name__)

# 一覧の列
_COL_NAME = 0
_COL_STATE = 1
_COL_BUTTON = 2


class TutorialSettingsTab(QWidget):

    # settings: 設定画面が読み込んだ設定 (同じ実体を使い、食い違わせない)
    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self._settings = settings
        self._rows = []
        self._build_ui()
        self.reload()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        title = QLabel(tr("チュートリアル"))
        theme.mark_title(title)
        root.addWidget(title)

        note = QLabel(tr(
            "章ごとに、実際の画面の上で使い方を案内します。\n"
            "「もう一度」を押すと、その画面を次に開いたときに案内が出ます。"))
        note.setWordWrap(True)
        theme.mark_note(note)
        root.addWidget(note)

        self.auto_start_check = QCheckBox(tr("はじめて使うときに自動で表示する"))
        self.auto_start_check.toggled.connect(self._on_auto_start_toggled)
        root.addWidget(self.auto_start_check)

        line = QFrame()
        line.setFrameShape(QFrame.HLine)
        line.setFrameShadow(QFrame.Plain)
        root.addWidget(line)

        # 章の一覧 (章名 + 対象画面 / 状態 / ボタン)
        self._grid = QGridLayout()
        self._grid.setHorizontalSpacing(12)
        self._grid.setVerticalSpacing(8)
        self._grid.setColumnStretch(_COL_NAME, 1)
        root.addLayout(self._grid)

        root.addStretch(1)

        # 最初からやり直す
        foot = QHBoxLayout()
        self.reset_button = QPushButton(tr("最初からやり直す"))
        self.reset_button.setAutoDefault(False)
        self.reset_button.clicked.connect(self._on_reset)
        foot.addWidget(self.reset_button)
        foot.addStretch(1)
        root.addLayout(foot)

        self.reset_note = QLabel(tr("やり直すと、次の起動で最初のウィザードから出ます。"))
        self.reset_note.setWordWrap(True)
        theme.mark_note(self.reset_note)
        root.addWidget(self.reset_note)

        # 取説への導線 (ver15 Q13)。URL が決まるまでは行ごと出さない。
        self.manual_button = QPushButton(tr("使い方のページを開く"))
        self.manual_button.setAutoDefault(False)
        self.manual_button.clicked.connect(self._on_manual)
        self.manual_button.hide()
        root.addWidget(self.manual_button)

    # 設定画面が読み直した設定を受け取る (同じ実体を見るため / §7)
    def set_settings(self, settings):
        if settings is None:
            return
        self._settings = settings
        self.reload()

    # ------------------------------------------------------------------
    # 一覧
    # ------------------------------------------------------------------

    # 進行状態を読み直して貼り替える (章が終わるたび・この画面を開くたび)
    def reload(self):
        cfg = state.config(self._settings)
        self.auto_start_check.blockSignals(True)
        self.auto_start_check.setChecked(bool(cfg.get("auto_start", True)))
        self.auto_start_check.blockSignals(False)
        url = str(cfg.get("manual_url", "") or "").strip()
        self.manual_button.setVisible(bool(url))
        self._rebuild_rows()

    # 行をすべて作り直す (章の数は増減しないが、状態と文言は毎回変わる)
    def _rebuild_rows(self):
        while self._grid.count():
            item = self._grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
        self._rows = []

        row = 0
        # 最初の段 (ウィザード)。章ではないので手で 1 行置く
        self._add_row(
            row,
            tr("最初の設定 (ログイン・保存先・2 つの用途)"),
            tr("ウィザード"),
            self._wizard_status(),
            tr("開く"),
            self._on_open_wizard)
        row += 1

        for chapter_id in chapters.chapter_ids():
            chapter = chapters.chapter(chapter_id)
            if chapter is None:
                continue
            status = state.chapter_status(self._settings, chapter_id)
            screen = chapter.screen()
            if status == "pending":
                screen = tr("{screen} — 次に開いたときに出ます", screen=screen)
                label = tr("取り消す")
                handler = self._make_disarm_handler(chapter_id)
            else:
                label = tr("もう一度")
                handler = self._make_run_handler(chapter_id)
            self._add_row(row, chapter.title(), screen, status, label, handler)
            row += 1

    # 1 行 (章名 + 対象画面 / 状態 / ボタン)
    def _add_row(self, row, name, screen, status, button_text, handler):
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        name_label = QLabel(name)
        name_label.setWordWrap(True)
        layout.addWidget(name_label)
        screen_label = QLabel(screen)
        screen_label.setWordWrap(True)
        theme.mark_note(screen_label)
        layout.addWidget(screen_label)
        self._grid.addWidget(box, row, _COL_NAME)

        state_label = QLabel(self._status_text(status))
        state_label.setAlignment(Qt.AlignCenter)
        self._grid.addWidget(state_label, row, _COL_STATE)

        button = QPushButton(button_text)
        button.setAutoDefault(False)
        button.clicked.connect(handler)
        self._grid.addWidget(button, row, _COL_BUTTON)
        self._rows.append((name_label, state_label, button))

    # 状態の文言 (完了 / 未 / 予約中)
    def _status_text(self, status):
        if status == "done":
            return tr("完了")
        if status == "pending":
            return tr("予約中")
        return tr("未")

    # ウィザードの状態
    def _wizard_status(self):
        return "done" if state.load_state(self._settings).get("wizard_done") else "todo"

    # ------------------------------------------------------------------
    # 操作
    # ------------------------------------------------------------------

    # 自動表示の切り替え (その場で保存する / §7)
    def _on_auto_start_toggled(self, checked):
        state.set_auto_start(self._settings, checked)

    # ウィザードを開く
    def _on_open_wizard(self):
        from . import wizard
        wizard.open_wizard(self._settings, parent=self.window())
        self.reload()

    # 「もう一度」: その画面が開いていれば即実行、開いていなければ予約する
    def _make_run_handler(self, chapter_id):
        return lambda: self._run_chapter(chapter_id)

    def _run_chapter(self, chapter_id):
        from . import overlay
        chapter = chapters.chapter(chapter_id)
        if chapter is None:
            return
        target_window = (registry.visible_target(chapter.window_key)
                         if chapter.window_key else None)
        if target_window is None:
            # その画面がまだ無い → 次に開いたときに出す (予約)
            state.arm_chapter(self._settings, chapter_id)
            QMessageBox.information(
                self.window(), tr("チュートリアル"),
                tr("「{name}」は、その画面を次に開いたときに案内します。",
                   name=chapter.title()))
            self.reload()
            return
        settings_window = self.window()
        if target_window is not settings_window and settings_window is not None:
            # 案内が設定画面の裏に隠れないように、こちらを閉じてから始める
            settings_window.close()
        # 閉じ終わってから始める (オーバーレイの位置を測るのは画面が落ち着いてから)
        QTimer.singleShot(0, lambda: overlay.start_chapter(
            self._settings, chapter_id, fallback_window=target_window))

    # 「取り消す」: 予約をやめる
    def _make_disarm_handler(self, chapter_id):
        return lambda: self._disarm_chapter(chapter_id)

    def _disarm_chapter(self, chapter_id):
        state.disarm_chapter(self._settings, chapter_id)
        self.reload()

    # 最初からやり直す (確認を 1 回)
    def _on_reset(self):
        answer = QMessageBox.question(
            self.window(), tr("チュートリアル"),
            tr("チュートリアルの進み具合を消して、最初からやり直しますか?\n"
               "次の起動で最初のウィザードから出ます。"),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        state.reset(self._settings)
        self.reload()

    # 使い方のページ (tutorial.manual_url が入っているときだけ出す)
    def _on_manual(self):
        url = str(state.config(self._settings).get("manual_url", "") or "").strip()
        if not url:
            return
        QDesktopServices.openUrl(QUrl(url))
