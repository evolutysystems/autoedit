# 初回ウィザード (docs/request/ver15/resolve.md §6 / 見た目は docs/layout/tutorial_wizard.html)
#
# 初めて起動した利用者へ、**決めごと**だけを順に尋ねる別窓である。
#   W1 ようこそ   … 何ができるアプリかと、所要時間とスキップの案内
#   W2 ログイン   … Twitch / Google / あとで (拒否できることを明記する)
#   W3 保存先     … プロジェクト / 動画出力 / 一時保存先 / 取得データの置き場
#   W4 2 つの用途 … クリップ用 と アーカイブ切り抜き用
#   W5 PC 性能判定 … CPU と GPU のどちらが速いかを測る (ver16 resolve2 §9)
#
# 「使い方」は扱わない。それは本物の画面へ当てるコーチマーク (overlay.py) の仕事である。
#
# 守ること (§1.3):
#   ・どの段でもスキップできる (確認を 1 回出し、以降は自動で出さない)
#   ・ログインは断れる。断っても次へ進める
#   ・保存先は空のままでも進める (従来の既定へ倒れるだけ)
#   ・新しい認証経路も新しい設定キーも作らない (既存の LoginWorker と一般タブのキーを使う)
import os
import tempfile

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .. import theme
from . import state
from ...i18n import tr
from ...services import telemetry
from ...archive import work_dir_move
from ...settings.settings_window import save_directory_settings
from ...utils import disk
from ...utils.logger import get_logger

_logger = get_logger(__name__)

# 段の番号 (0 起点)
PAGE_WELCOME = 0
PAGE_LOGIN = 1
PAGE_PATHS = 2
PAGE_USAGE = 3
PAGE_MEASURE = 4                 # W5 PC 性能判定 (ver16 resolve2 §9.1)
PAGE_COUNT = 5


# 窓を閉じても走り続けてよいスレッド (ログインの認可待ち)。
# 参照が無くなると QThread ごと回収されてしまうため、終わるまでここで持つ。
_running = []


# 終わるまでこのモジュールで持つ
def _keep_running(worker):
    _running.append(worker)
    worker.finished.connect(lambda: _forget_running(worker))


def _forget_running(worker):
    try:
        _running.remove(worker)
    except ValueError:
        pass


# 利用者の動画フォルダ (保存先の候補を作る基準 / Q9)
def _videos_dir():
    return os.path.join(os.path.expanduser("~"), "Videos")


# パスとして無理がないか (作れる見込みがあるか / §6.3)
#
# 進行は止めない。赤字で知らせるためだけに使う。
# 「存在する一番近い親」まで遡って、そこが書けるフォルダかどうかで見る。
def _looks_writable(path):
    text = str(path or "").strip()
    if not text:
        return True                      # 空は既定へ倒れるので問題ない
    current = os.path.abspath(text)
    while True:
        if os.path.isdir(current):
            return os.access(current, os.W_OK)
        parent = os.path.dirname(current)
        if not parent or parent == current:
            return False                 # ドライブごと無い
        current = parent


class _PathRow:

    # ウィザードの保存先 1 行 (ラベル / 入力欄 / 参照 / 補足)
    def __init__(self, dialog, title, note, placeholder=""):
        self.edit = QLineEdit()
        self.edit.setPlaceholderText(placeholder)
        self.button = QPushButton(tr("参照…"))
        self.button.setAutoDefault(False)
        self.button.clicked.connect(lambda: dialog.choose_directory(self.edit))
        self.title_label = QLabel(title)
        self.note_label = QLabel(note)
        self.note_label.setWordWrap(True)
        theme.mark_note(self.note_label)

    # 1 行ぶんを縦に積んで返す
    def build(self, parent=None):
        box = QVBoxLayout()
        box.setSpacing(4)
        box.addWidget(self.title_label)
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(self.edit, 1)
        row.addWidget(self.button)
        box.addLayout(row)
        box.addWidget(self.note_label)
        return box

    def text(self):
        return self.edit.text().strip()


class TutorialWizard(QDialog):

    # 最後まで見た (「はじめる」が押された)
    completed = Signal()
    # スキップで降りた
    skipped = Signal()

    # settings: 読み込み済みの設定 (保存先の初期値と、進行状態の保存に使う)
    # points  : 残高・認証のサービス (省略時は共有のものを取りに行く)
    def __init__(self, settings, parent=None, points=None):
        super().__init__(parent)
        self._settings = settings
        self._cfg = state.config(settings)["wizard"]
        self._points = points
        self._billing = None
        self._login_worker = None
        self._google_worker = None
        self._google_available = False
        self._paths_saved = False
        self._asking_skip = False
        self._finished = False
        # 最後まで見たか (スキップ・× と区別する)
        self._completed = False
        self.setWindowTitle(tr("はじめかた"))
        theme.install_window_background(self)
        self.resize(max(int(self._cfg.get("width_px", 720) or 720), 480),
                    max(int(self._cfg.get("height_px", 520) or 520), 360))
        self._build_ui()
        self._load_paths()
        self._prepare_login()
        self._apply_page()

    # ------------------------------------------------------------------
    # 画面
    # ------------------------------------------------------------------

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(12)

        # 進み (●○○○ と 1 / 4)
        head = QHBoxLayout()
        head.setSpacing(6)
        self._dots = QLabel()
        head.addWidget(self._dots)
        head.addStretch(1)
        self._count_label = QLabel()
        theme.mark_note(self._count_label)
        head.addWidget(self._count_label)
        root.addLayout(head)

        # 段の中身 (1 枚ずつ差し替える)
        self._pages = QStackedWidget(self)
        self._pages.addWidget(self._build_welcome_page())
        self._pages.addWidget(self._build_login_page())
        self._pages.addWidget(self._build_paths_page())
        self._pages.addWidget(self._build_usage_page())
        self._pages.addWidget(self._build_measure_page())
        root.addWidget(self._pages, 1)

        # 下段 (戻る / スキップ / 次へ)。W5 だけ「スキップ」を隠して
        # 「あとで測る」を出す (ver16 resolve2 §9.2)
        foot = QHBoxLayout()
        foot.setSpacing(6)
        self.back_button = QPushButton(tr("戻る"))
        self.back_button.setAutoDefault(False)
        self.back_button.clicked.connect(self._on_back)
        foot.addWidget(self.back_button)
        foot.addStretch(1)
        self.skip_button = QPushButton(tr("スキップ"))
        self.skip_button.setAutoDefault(False)
        self.skip_button.clicked.connect(self._on_skip)
        foot.addWidget(self.skip_button)
        # 測らずに終える (W5 のみ)。最後まで見た人なのでスキップ扱いにはしない
        self.measure_later_button = QPushButton(tr("あとで測る"))
        self.measure_later_button.setAutoDefault(False)
        self.measure_later_button.clicked.connect(self._on_measure_later)
        self.measure_later_button.setVisible(False)
        foot.addWidget(self.measure_later_button)
        self.next_button = QPushButton(tr("次へ"))
        self.next_button.setDefault(True)
        theme.mark_primary(self.next_button, solid=True)
        self.next_button.clicked.connect(self._on_next)
        foot.addWidget(self.next_button)
        root.addLayout(foot)

    # 段 1 枚の器 (見出し + 中身)
    def _make_page(self, title):
        page = QWidget()
        theme.mark_panel(page)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(10)
        heading = QLabel(title)
        theme.mark_title(heading)
        layout.addWidget(heading)
        return page, layout

    # 本文 1 段落
    def _paragraph(self, text, note=False):
        label = QLabel(text)
        label.setWordWrap(True)
        if note:
            theme.mark_note(label)
        return label

    # W1 ようこそ
    def _build_welcome_page(self):
        page, layout = self._make_page(tr("Stretheus へようこそ"))
        layout.addWidget(self._paragraph(tr(
            "配信のアーカイブから、フルテロップ入りの切り抜き動画を作るアプリです。")))
        layout.addWidget(self._paragraph(tr(
            "最初に必要な設定と、使い方を学んでいきましょう")))
        layout.addStretch(1)
        layout.addWidget(self._paragraph(tr(
            "いつでも右下の「スキップ」で終了することができます。\n"
            "あとからやり直す場合は、メイン画面右上の歯車 → 設定 → チュートリアル から開けます。"),
            note=True))
        return page

    # W2 ログイン
    def _build_login_page(self):
        page, layout = self._make_page(tr("ログイン"))
        layout.addWidget(self._paragraph(tr(
            "ログインすると、ポイントを端末をまたいで使えます。\n"
            "サブスクリプションに加入している場合も、ログインで反映されます。")))

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.twitch_button = QPushButton(tr("Twitch でログイン"))
        self.twitch_button.setAutoDefault(False)
        theme.mark_primary(self.twitch_button, solid=True)
        self.twitch_button.clicked.connect(lambda: self._start_login("twitch"))
        buttons.addWidget(self.twitch_button)
        self.google_button = QPushButton(tr("Google でログイン"))
        self.google_button.setAutoDefault(False)
        self.google_button.clicked.connect(lambda: self._start_login("google"))
        # 使えると分かるまでは出さない (既存の subscription_window と同じ / §6.2)
        self.google_button.setVisible(False)
        buttons.addWidget(self.google_button)
        self.later_button = QPushButton(tr("あとで"))
        self.later_button.setAutoDefault(False)
        self.later_button.clicked.connect(self._on_next)
        buttons.addWidget(self.later_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)

        self.login_state_label = QLabel("")
        self.login_state_label.setWordWrap(True)
        theme.mark_note(self.login_state_label)
        layout.addWidget(self.login_state_label)

        layout.addStretch(1)
        layout.addWidget(self._paragraph(tr(
            "ログインしなくても編集と書き出しはできます。その場合は出力分のポイントを使います。\n"
            "残高が足りないときは動画に透かしが入り、書き出す前に確認が出ます。"), note=True))
        return page

    # W3 保存先
    def _build_paths_page(self):
        page, layout = self._make_page(tr("保存先を決める"))

        self.project_row = _PathRow(
            self, tr("プロジェクト保存先"),
            tr("編集途中のプロジェクトを保存する場所。「続きから」の一覧にでるのはこのフォルダからです。"))
        self.output_row = _PathRow(
            self, tr("動画の出力先"),
            tr("完成した動画の置き場所です。"))
        self.work_row = _PathRow(
            self, tr("一時保存先 (作業フォルダ)"),
            tr("処理中の中間ファイルの置き場。空欄のままでも進めます。"),
            placeholder=tr("(空欄 = Windows の一時フォルダ)"))
        # 取得データの置き場 (ver17 resolve 追補 / 2026-12-29 の報告)。
        # 1 本 10〜25 GB と**この製品でいちばん大きい**のに、ここに無かったため
        # 「保存先は全部 D: にしたのに VOD だけ C: で容量不足」が起きていた。
        self.archive_row = _PathRow(
            self, tr("取得データの置き場"),
            tr("取得した配信 (VOD)・チャット・Twitch のログイン情報の置き場。"
               "1 本 10〜25 GB になるため、空きの大きいドライブを選んでください。"),
            placeholder=tr("(空欄 = {path})", path=work_dir_move.default_work_dir()))
        for row in (self.project_row, self.output_row, self.work_row,
                    self.archive_row):
            layout.addLayout(row.build(self))
            row.edit.textChanged.connect(self._update_paths_note)

        line = QFrame()
        line.setFrameShape(QFrame.HLine)
        line.setFrameShadow(QFrame.Plain)
        layout.addWidget(line)

        # 空き容量と、作れないパスの注意 (赤字。進行は止めない)
        self.paths_note = QLabel("")
        self.paths_note.setWordWrap(True)
        theme.mark_note(self.paths_note)
        layout.addWidget(self.paths_note)

        layout.addStretch(1)
        # 取得データの置き場は、ここで決めたあとも設定画面から変えられる (§0.3)
        layout.addWidget(self._paragraph(tr(
            "取得した配信 (VOD) は 1 本 10〜25 GB になります。"
            "不要になったら「アーカイブ切り抜き用」タブの「取得データを削除」から"
            "回収してください。\n"
            "あとから変えるときは、設定画面「アーカイブ」タブの「取得データの置き場」です"
            "(そちらは既にある取得データを移せます)。"), note=True))
        return page

    # W4 2 つの用途
    def _build_usage_page(self):
        page, layout = self._make_page(tr("2 つの使い方"))
        layout.addWidget(self._paragraph(
            tr("メイン画面のタブが、そのまま 2 つの使い方に対応しています。")))

        cards = QHBoxLayout()
        cards.setSpacing(10)
        cards.addWidget(self._make_card(
            tr("クリップ用"),
            tr("ローカルにある動画 1 本を仕上げます。\n"
               "既に切り抜いた動画や、録画した 1 本にテロップを付けたいときはこちら。"),
            tr("実行 → カット閾値の確認 → 文字起こし → Timeline 編集 → 書き出し")))
        cards.addWidget(self._make_card(
            tr("アーカイブ切り抜き用"),
            tr("長い配信から盛り上がった区間を探して切り抜きます。\n"
               "Twitch の自分のアーカイブURLをそのまま取り込めます。"),
            tr("URLか動画を選ぶ → 採点開始 → 候補 (既定 10 本) → 切り抜き編集 → クリップごと + まとめて 1 本")))
        layout.addLayout(cards)

        layout.addStretch(1)
        return page

    # W5 PC 性能判定 (ver16 resolve2 §9.2)
    #
    # 書き出しの速さは PC で大きく変わるため、全員がここで一度だけ測る。
    # 測らずに進んでもよく、そのときは最初の書き出しで可否だけの軽い判定が走る。
    def _build_measure_page(self):
        page, layout = self._make_page(tr("PC の性能を測ります"))
        layout.addWidget(self._paragraph(tr(
            "書き出しにかかる時間は、お使いの PC によって大きく変わります。\n"
            "この PC で CPU と GPU のどちらが速く書き出せるかを実際に測って、"
            "速いほうを使うように設定します。")))
        layout.addWidget(self._paragraph(tr(
            "・1 分ほどかかります。測っているあいだ、PC が一時的に重くなることがあります。\n"
            "・結果は保存されるので、測るのはこの 1 回だけです。\n"
            "・あとからでも、設定画面の「一般」→「PC性能判定」で測り直せます。"), note=True))
        layout.addStretch(1)
        # W4 の末尾にあった案内文をここへ移した (最終ページでないと意味が崩れるため)
        layout.addWidget(self._paragraph(tr(
            "続いて、実際の画面の上で使い方を案内します。"), note=True))
        return page

    # W4 のカード 1 枚
    def _make_card(self, title, body, flow):
        card = QWidget()
        theme.mark_panel(card, strong=True)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(6)
        heading = QLabel(title)
        theme.mark_title(heading)
        layout.addWidget(heading)
        layout.addWidget(self._paragraph(body, note=True))
        layout.addStretch(1)
        layout.addWidget(self._paragraph(flow, note=True))
        return card

    # ------------------------------------------------------------------
    # 段の出し入れ
    # ------------------------------------------------------------------

    # いまの段に合わせて下段のボタンと進み表示を整える
    def _apply_page(self):
        index = self._pages.currentIndex()
        self._dots.setText("　".join(
            "●" if number == index else "○" for number in range(PAGE_COUNT)))
        self._count_label.setText("{} / {}".format(index + 1, PAGE_COUNT))
        self.back_button.setEnabled(index > 0)
        # W5 は「測って始める」。W5 では「スキップ」を出さず「あとで測る」に任せる
        # (利用者から見て同じことが 2 つ並ぶため / ver16 resolve2 §9.2)
        measuring = index == PAGE_MEASURE
        self.next_button.setText(tr("測って始める") if measuring else tr("次へ"))
        self.skip_button.setVisible(not measuring)
        self.measure_later_button.setVisible(measuring)
        if index == PAGE_PATHS:
            self._update_paths_note()

    def _on_back(self):
        index = self._pages.currentIndex()
        if index <= 0:
            return
        if index == PAGE_PATHS:
            self._save_paths()
        self._pages.setCurrentIndex(index - 1)
        self._apply_page()

    def _on_next(self):
        index = self._pages.currentIndex()
        if index == PAGE_PATHS:
            self._save_paths()
        if index >= PAGE_COUNT - 1:
            self._measure_hardware()       # W5「測って始める」(ver16 resolve2 §9.2)
            self._finish()
            return
        self._pages.setCurrentIndex(index + 1)
        self._apply_page()

    # W5「あとで測る」— 測らずに終える
    #
    # スキップ扱いにはしない。最終ページまで見た利用者であり、進行状態としては
    # 「最後まで見た」が正しいため (ver16 resolve2 §9.2)。
    def _on_measure_later(self):
        _logger.info("チュートリアル: PC性能判定を見送りました")
        self._finish()

    # PC 性能判定を走らせ、結果を 1 行で伝える (ver16 resolve2 §9.3)
    #
    # 測れなくてもウィザードは必ず終える (書き出しは CPU で続けられる)。
    def _measure_hardware(self):
        from ..hwaccel_probe_dialog import run_probe, show_result_message  # noqa: PLC0415

        ffmpeg_cfg = self._settings.get("ffmpeg")
        if not isinstance(ffmpeg_cfg, dict):
            return
        _logger.info("PC性能判定をチュートリアルから実行しました")
        try:
            result, cancelled = run_probe(self, ffmpeg_cfg)
            show_result_message(self, result, cancelled)
        except Exception:                  # noqa: BLE001 (判定の失敗で初回案内を止めない)
            _logger.warning("チュートリアルからの PC性能判定に失敗しました", exc_info=True)

    # スキップ (確認を 1 回 / §6.1)
    def _on_skip(self):
        if self._asking_skip:
            return
        self._asking_skip = True
        try:
            answer = QMessageBox.question(
                self, tr("チュートリアル"),
                tr("チュートリアルをやめますか?\n"
                   "設定画面の「チュートリアル」からいつでも始められます。"),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        finally:
            self._asking_skip = False
        if answer != QMessageBox.Yes:
            return
        if self._pages.currentIndex() == PAGE_PATHS:
            self._save_paths()
        self._mark_skipped()
        self.reject()

    # スキップとして進行状態へ書く (2 度書かない)
    def _mark_skipped(self):
        if self._finished:
            return
        self._finished = True
        if self._pages.currentIndex() == PAGE_PATHS:
            self._save_paths()
        state.mark_skipped(self._settings)
        telemetry.event("tutorial_wizard_skip")
        _logger.info("チュートリアル: ウィザードをスキップしました")
        self.skipped.emit()

    # 最後まで見た
    def _finish(self):
        self._finished = True
        self._completed = True
        state.mark_wizard_done(self._settings)
        # Timeline / 切り抜き編集の章は、その画面が開いたときに出す (§4.3)
        state.arm_deferred_chapters(self._settings)
        telemetry.event("tutorial_wizard_done")
        self._stop_workers()
        self.completed.emit()
        self.accept()

    # Esc は「スキップ」と同じ (確認を 1 回出す)。
    # QDialog の既定では確認なしに reject() されるため、ここで受け止める。
    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self._on_skip()
            event.accept()
            return
        super().keyPressEvent(event)

    # 窓の × と、プログラムからの reject もスキップ扱いにする (出しっぱなしにしない)
    def reject(self):
        self._mark_skipped()
        self._stop_workers()
        super().reject()

    # ------------------------------------------------------------------
    # W2 ログイン
    # ------------------------------------------------------------------

    # 共有のサービスを用意し、Google を出してよいかを聞きに行く
    def _prepare_login(self):
        if self._points is None:
            try:
                from ...services import config as services_config
                self._points = services_config.shared_points(self._settings)
            except Exception:      # noqa: BLE001 (ログインできなくても先へ進める)
                _logger.exception("チュートリアル: ログインの用意に失敗しました")
                self._points = None
        if self._points is None:
            self.twitch_button.setEnabled(False)
            self.login_state_label.setText(
                tr("現在ログインできません。あとで設定 → アカウントから行えます。"))
            return
        if self._is_logged_in():
            self._show_logged_in()
            return
        try:
            from ..billing_workers import GoogleAvailableWorker
            from ...services.billing import BillingService
            self._billing = BillingService(self._points, self._settings)
            self._google_worker = GoogleAvailableWorker(self._billing, parent=self)
            self._google_worker.loaded.connect(self._on_google_available)
            self._google_worker.start()
        except Exception:          # noqa: BLE001 (判定できなければ出さないだけ)
            _logger.exception("チュートリアル: Google ログインの可否を調べられませんでした")

    def _is_logged_in(self):
        try:
            return bool(self._points is not None and self._points.auth.is_logged_in())
        except Exception:          # noqa: BLE001
            return False

    def _on_google_available(self, available):
        self._google_available = bool(available)
        self.google_button.setVisible(self._google_available
                                      and not self._is_logged_in())

    # ログインを始める (既存の LoginWorker をそのまま使う / §6.2)
    def _start_login(self, provider):
        if self._points is None:
            return
        if self._login_worker is not None and self._login_worker.isRunning():
            return
        from ..points_indicator import LoginWorker
        # 受け口のポートを取り合わないよう、両方のボタンを止める
        self.twitch_button.setEnabled(False)
        self.google_button.setEnabled(False)
        button = self.google_button if provider == "google" else self.twitch_button
        button.setText(tr("ブラウザで許可してください…"))
        self.login_state_label.setText(
            tr("ブラウザが開きます。許可するとこの画面へ戻ります。"))
        timeout = max(int(self._cfg.get("login_timeout_sec", 180) or 180), 10)
        # 親はこの窓にしない。認可は利用者がブラウザで許可するまで終われないため、
        # 待たずに閉じられたときに**走ったままのスレッドを親ごと破棄する**ことになる
        # (Qt が異常終了する)。モジュール側で参照を持ち、終わったら放す。
        self._login_worker = LoginWorker(self._points.auth, timeout=timeout,
                                         parent=None, provider=provider)
        _keep_running(self._login_worker)
        self._login_worker.logged_in.connect(self._on_logged_in)
        self._login_worker.failed.connect(self._on_login_failed)
        self._login_worker.finished.connect(self._reset_login_buttons)
        self._login_worker.start()

    def _on_logged_in(self, user):
        name = (user or {}).get("displayName", "")
        _logger.info("チュートリアル: ログインしました")
        self._show_logged_in(name)

    # ログイン済みの見た目にする
    def _show_logged_in(self, name=""):
        self.twitch_button.setVisible(False)
        self.google_button.setVisible(False)
        self.later_button.setText(tr("次へ"))
        self.login_state_label.setText(
            tr("{name} としてログインしました。", name=name) if name
            else tr("ログインしました。"))

    def _on_login_failed(self, message):
        self.login_state_label.setText(
            tr("ログインできませんでした。あとで設定 → アカウントからやり直せます。\n{message}",
               message=message))

    def _reset_login_buttons(self):
        if self._is_logged_in():
            return
        self.twitch_button.setEnabled(True)
        self.twitch_button.setText(tr("Twitch でログイン"))
        self.google_button.setEnabled(True)
        self.google_button.setText(tr("Google でログイン"))

    # 走っている QThread を置き去りにしない (既存の subscription_window と同じ扱い)
    #
    # Google の可否は HTTP のタイムアウトで必ず終わるため、そのぶんだけ待つ。
    # ログインは待たない。閉じてもログイン自体は完了し、次に開いた画面へ反映される。
    def _stop_workers(self):
        if self._google_worker is not None and self._google_worker.isRunning():
            self._google_worker.wait(5000)

    # ------------------------------------------------------------------
    # W3 保存先
    # ------------------------------------------------------------------

    # 現在値を入れる。空なら候補を**提示する**だけ (フォルダは作らない / Q9)
    def _load_paths(self):
        general = (self._settings or {}).get("general", {})
        timeline = (self._settings or {}).get("timeline", {})
        output_dir = str(general.get("output_directory", "") or "").strip()
        project_dir = str(timeline.get("project_dir", "") or "").strip()
        if not project_dir:
            project_dir = output_dir or os.path.join(
                _videos_dir(),
                *str(self._cfg.get("suggest_project_subdir", "") or "").split("/"))
        self.project_row.edit.setText(project_dir)
        self.output_row.edit.setText(output_dir or _videos_dir())
        # 一時保存先は空のまま見せる (空 = Windows の一時フォルダ / Q10)
        self.work_row.edit.setText(str(general.get("work_directory", "") or "").strip())
        # 取得データの置き場は**いまどこか**を絶対パスで見せる (設定画面と同じ)。
        # 空欄で見せると「C: に 25 GB 置かれる」ことに気づけないためである。
        self.archive_row.edit.setText(
            work_dir_move.current_work_dir(self._settings or {}))

    # 空き容量と、作れないパスの注意を出し直す
    def _update_paths_note(self):
        bad = [row.title_label.text() for row in
               (self.project_row, self.output_row, self.work_row)
               if not _looks_writable(row.text())]
        target = self.work_row.text() or tempfile.gettempdir()
        free = disk.free_bytes(target)
        required = int((self._settings or {}).get("general", {})
                       .get("min_free_space_gb", 20) or 0)
        if free is None:
            note = tr("空き容量を確認できません: {path}", path=target)
        else:
            note = tr("一時保存先の空き: {free} (必要 {required} GB)",
                      free=disk.human(free), required=required)
        # 取得データの置き場は容量がそのまま詰まる所なので、空きを別行で出す
        note = note + "\n" + self._archive_note()
        if bad:
            # 作れないパスは知らせるが、進行は止めない (§6.3)
            note = tr("作れない場所が指定されています: {names}", names="、".join(bad)) \
                + "\n" + note
        self.paths_note.setText(note)

    # 取得データの置き場についての 1 行 (空き / 入力の誤り / 移さない旨)
    #
    # ウィザードでは中身を移さない。10〜25 GB の移動は時間がかかり、
    # 途中で閉じられる画面でやることではないためである (移動は設定画面の仕事)。
    # 代わりに旧フォルダを覚えて、次の起動で回収を尋ねる。
    def _archive_note(self):
        text = self.archive_row.text()
        error = work_dir_move.validate_input(text)
        if error:
            return error
        target = work_dir_move.resolve_input(text)
        free = disk.free_bytes(target)
        if free is None:
            line = tr("空き容量を確認できません: {path}", path=target)
        else:
            line = tr("取得データの置き場の空き: {free}", free=disk.human(free))
        old_dir = work_dir_move.current_work_dir(self._settings or {})
        if work_dir_move.same_path(old_dir, target):
            return line
        plan = work_dir_move.plan_move(old_dir, target)
        total = plan["bytes"] + plan["cache_bytes"]
        if total <= 0:
            return line
        return line + "\n" + tr(
            "いまの置き場に {size} あります。ここでは移しません "
            "(設定画面「アーカイブ」タブから移せます)。", size=disk.human(total))

    # 決めた値をその場で setting.json へ書く (閉じ忘れても残る / §6.3)
    def _save_paths(self):
        project_dir = self.project_row.text()
        output_dir = self.output_row.text()
        work_dir = self.work_row.text()
        archive_dir, archive_previous, recheck = self._archive_work_dir_change()
        save_directory_settings(project_dir=project_dir, output_dir=output_dir,
                                work_dir=work_dir,
                                archive_work_dir=archive_dir,
                                archive_work_dir_previous=archive_previous,
                                legacy_cache_checked=recheck)
        # 開いている画面が古い値を持たないよう、手元の設定へも反映する
        self._settings.setdefault("timeline", {})["project_dir"] = project_dir
        general = self._settings.setdefault("general", {})
        general["output_directory"] = output_dir
        general["work_directory"] = work_dir
        if archive_dir is not None:
            download = self._settings.setdefault("archive", {}) \
                .setdefault("download", {})
            download["work_dir"] = archive_dir
            if archive_previous is not None:
                download["work_dir_previous"] = archive_previous
            if recheck is not None:
                download["legacy_cache_checked"] = recheck
        self._paths_saved = True
        # パスは個人情報を含むため値は記録しない (§10)
        _logger.info("チュートリアル: 保存先を決めました "
                     "(プロジェクト %s / 出力 %s / 一時 %s / 取得データ %s)",
                     "指定" if project_dir else "空", "指定" if output_dir else "空",
                     "指定" if work_dir else "空",
                     "変更" if archive_dir is not None else "そのまま")

    # 取得データの置き場の変更ぶんを決める (ver17 resolve 追補)
    #
    # 戻り値: (保存する値, 旧置き場の記憶, 回収を尋ね直すか)。
    #         変えないときは (None, None, None) で、呼び先は何も触らない。
    #
    # 守ること:
    #   ・入力が壊れていたら**書かない** (ウィザードは進行を止めない / §6.3)
    #   ・中身は移さない。旧フォルダを覚えて次回起動で回収を尋ねる
    #   ・Twitch のログインだけは引き継ぐ (置き場を変えた瞬間にログアウトさせない)
    def _archive_work_dir_change(self):
        text = self.archive_row.text()
        if work_dir_move.validate_input(text):
            return None, None, None
        old_dir = work_dir_move.current_work_dir(self._settings or {})
        new_dir = work_dir_move.resolve_input(text)
        if work_dir_move.same_path(old_dir, new_dir):
            return None, None, None
        if work_dir_move.validate_change(old_dir, new_dir):
            return None, None, None
        try:
            os.makedirs(new_dir, exist_ok=True)
        except OSError:
            _logger.warning("取得データの置き場を作れませんでした (設定は変えません)",
                            exc_info=True)
            return None, None, None
        work_dir_move.copy_token(old_dir, new_dir)
        plan = work_dir_move.plan_move(old_dir, new_dir)
        has_contents = bool(plan["files"] or plan["cache"])
        _logger.info("チュートリアル: 取得データの置き場を変えました (中身は移さない / 残り %s)",
                     "あり" if has_contents else "なし")
        return (work_dir_move.normalize_for_save(text),
                old_dir if has_contents else "",
                False if has_contents else None)

    # 最後まで見たか (呼び出し側が「このあと章を出すか」を決めるために使う)
    def was_completed(self):
        return bool(self._completed)

    # 保存先を書いたか (テストと調査用)
    def paths_saved(self):
        return bool(self._paths_saved)

    # 参照ダイアログ
    def choose_directory(self, line_edit):
        start_dir = line_edit.text().strip() or _videos_dir()
        path = QFileDialog.getExistingDirectory(self, tr("ディレクトリを選択"), start_dir)
        if path:
            line_edit.setText(path)


# ウィザードを開く (初回起動と、設定タブの「いますぐウィザードを開く」から呼ぶ)
#
# on_completed: 最後まで見たときに呼ぶもの (コーチマークへ繋ぐ)
def open_wizard(settings, parent=None, on_completed=None, points=None):
    dialog = TutorialWizard(settings, parent=parent, points=points)
    if on_completed is not None:
        dialog.completed.connect(on_completed)
    telemetry.event("tutorial_wizard_start")
    _logger.info("チュートリアル: ウィザードを開きます")
    dialog.exec()
    return dialog
