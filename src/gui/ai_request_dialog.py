# AI への指示を受け取るダイアログ (ver16 resolve1 §3)
#
# AI 編集が有効なとき、**実行ボタンの直後**に 1 枚出す。
# コントロールは**入力欄と OK だけ** (要望)。× と Esc は「空」と同じ扱いで、
# 実行は止めない (§3.4)。
#
# 入力された文は ai/user_request.ask() で判定する (AI へ 1 回)。
#   ・受理   → ダイアログを閉じ、Directive を返す
#   ・拒否   → **閉じない。** 理由を見せて書き直させる (回答 Q3)。
#              max_rejects 回続いたら「指示なしで続けます」と出して閉じる
#   ・失敗   → ai.request.on_error が ignore なら指示なしで続行 / stop なら実行しない
#
# 判定は QThread で行い、GUI を止めない。
from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from ..ai import config as ai_config
from ..ai import user_request
from ..i18n import tr
from ..utils.logger import get_logger
from . import theme
from .ai_request_settings_dialog import AiRequestSettingsDialog

_logger = get_logger(__name__)

_DIALOG_MIN_WIDTH = 520
# 入力欄の高さ (行数ぶん)。複数行で受ける (2026-12-03 の回答 Q7)
_INPUT_ROWS = 4


# 判定を 1 回行うだけのワーカー (GUI を止めないため)
class _JudgeWorker(QThread):
    done = Signal(object)

    def __init__(self, judge, text, parent=None):
        super().__init__(parent)
        self._judge = judge
        self._text = text

    def run(self):
        try:
            self.done.emit(self._judge(self._text))
        except Exception as e:  # noqa: BLE001 (判定の失敗で画面を壊さない)
            _logger.exception("指示の判定で例外")
            self.done.emit(user_request.Verdict(
                "", reason=tr("指示を確認できませんでした。"), failed=True))


class AiRequestDialog(QDialog):

    # settings : setting.json
    # judge    : judge(text) -> user_request.Verdict / None。
    #            省略時は ai/user_request.ask() を provider で呼ぶ
    # threaded : 判定を別スレッドで行うか (テストは False で同期に呼ぶ)
    def __init__(self, settings, provider=None, judge=None, context=None,
                 threaded=True, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("AI への指示"))
        self.setMinimumWidth(_DIALOG_MIN_WIDTH)
        self._settings = settings if isinstance(settings, dict) else {}
        self._cfg = ai_config.ai_config(self._settings)["request"]
        self._judge = judge if judge is not None else self._default_judge(
            provider, context)
        self._threaded = bool(threaded)
        self._worker = None
        self._rejects = 0
        # 結果 (閉じたあとに呼び出し側が読む)
        self._directive = None
        self._stopped = False
        theme.install_window_background(self)
        self._build_ui()

    # ---- 画面 ----

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.addWidget(QLabel(tr(
            "この配信をどう編集してほしいか、編集の指示だけを書いてください。\n"
            "空のままでよければ、そのまま OK を押します。")))

        self.input_edit = QPlainTextEdit()
        self.input_edit.setPlaceholderText(
            tr("例: クラッシュした場面を優先して、テロップは少なめで"))
        metrics = self.input_edit.fontMetrics()
        self.input_edit.setFixedHeight(metrics.lineSpacing() * _INPUT_ROWS + 16)
        self.input_edit.textChanged.connect(self._on_text_changed)
        root.addWidget(self.input_edit)

        self.count_label = QLabel("")
        root.addWidget(self.count_label)

        # 拒否の理由・エラーを出す行 (ふだんは空)
        self.message_label = QLabel("")
        self.message_label.setWordWrap(True)
        self.message_label.setVisible(False)
        root.addWidget(self.message_label)

        row = QHBoxLayout()
        row.addStretch(1)
        self.ok_button = QPushButton("OK")
        self.ok_button.setDefault(True)
        self.ok_button.clicked.connect(self._on_ok)
        theme.mark_primary(self.ok_button)
        row.addWidget(self.ok_button)
        root.addLayout(row)

        self._on_text_changed()

    # 文字数を出す。上限を超えたら警告色にする (回答 Q5)
    def _on_text_changed(self):
        length = len(self.input_edit.toPlainText())
        limit = max(int(self._cfg.get("max_chars") or 0), 1)
        self.count_label.setText("{0} / {1}".format(length, limit))
        self.count_label.setStyleSheet(
            "color: #ff6b6b;" if length > limit else "")

    def _show_message(self, text, warn=True):
        self.message_label.setText(text)
        self.message_label.setStyleSheet("color: #ff6b6b;" if warn else "")
        self.message_label.setVisible(bool(text))

    # ひと言だけ知らせる (閉じる直前の断り)。
    # 画面を止めるのはここだけに閉じ込める (テストは差し替える)。
    def _notify(self, text):
        QMessageBox.information(self, tr("AI への指示"), text)

    def _busy(self, busy):
        self.input_edit.setReadOnly(busy)
        self.ok_button.setEnabled(not busy)
        self.ok_button.setText(tr("確認中…") if busy else "OK")

    # ---- 操作 ----

    def _on_ok(self):
        raw = self.input_edit.toPlainText()
        text = user_request.clean(raw)
        if not text:
            # 空は判定しない (AI の呼び出しは 0 回 / §3.4)
            self._directive = None
            self.accept()

            return
        error = user_request.length_error(raw, cfg=self._cfg)
        if error:
            # 上限超過はエラーを出し、**閉じない** (回答 Q5)
            self._show_message(error)

            return
        if self._judge is None:
            # AI へ聞けない (プロバイダーが無い)。指示なしで続ける
            self._directive = None
            self.accept()

            return
        self._show_message("")
        self._busy(True)
        if not self._threaded:
            self._on_verdict(self._judge(text))

            return
        self._worker = _JudgeWorker(self._judge, text, parent=self)
        self._worker.done.connect(self._on_verdict)
        self._worker.start()

    def _on_verdict(self, verdict):
        self._busy(False)
        if verdict is None:
            self._directive = None
            self.accept()

            return
        if verdict.failed:
            self._on_failed(verdict)

            return
        if verdict.accepted:
            self._directive = verdict.directive
            self.accept()

            return
        self._on_rejected(verdict)

    # 判定できなかった (通信・サーバーの失敗 / §9.1)
    def _on_failed(self, verdict):
        if str(self._cfg.get("on_error", "ignore")) == "stop":
            self._stopped = True
            _logger.info("指示を判定できなかったため実行を始めません (on_error=stop)")
            self.reject()

            return
        self._notify(tr("指示を確認できなかったため、指示なしで続けます。"))
        self._directive = None
        self.accept()

    # 編集の指示として受け取れなかった (§4.5)
    def _on_rejected(self, verdict):
        self._rejects += 1
        limit = max(int(self._cfg.get("max_rejects") or 0), 1)
        if self._rejects >= limit:
            self._notify(tr("指示を受け取れなかったため、このまま指示なしで続けます。"))
            self._directive = None
            self.accept()

            return
        self._show_message(tr(
            "編集の指示として受け取れませんでした: {reason}\n"
            "編集してほしいことを書くか、空にして OK を押してください。",
            reason=verdict.reason or tr("編集の指示ではありません。")))
        self.input_edit.setFocus(Qt.OtherFocusReason)

    # ---- 結果 ----

    # 受け取った指示 (無ければ None)
    def result_directive(self):
        return self._directive

    # 実行を始めないか (on_error = stop のときだけ true)
    def stopped(self):
        return self._stopped

    # 既定の判定 (AI へ 1 回聞く)
    def _default_judge(self, provider, context):
        if provider is None:
            return None

        def judge(text):
            return user_request.ask(text, self._settings, provider,
                                    context=context, cfg=self._cfg)

        return judge


# 実行前の問い合わせをまとめて行う (画面側から呼ぶ唯一の入口)。
#
# ① 指示を聞く (このダイアログ)
# ② 設定変更の提案があれば許可を取る (AiRequestSettingsDialog)
#
# 戻り値: (Directive または None, 実行を始めないか)
#   Directive は**まだ設定へ当てていない**。呼び出し側が
#   `directive.apply(settings)` で実行用コピーを作り、
#   `directive.persist` が true のときだけ恒久保存する (§6.3)。
def ask_user_request(parent, settings, provider, context=None, threaded=True):
    cfg = ai_config.ai_config(settings)["request"]
    if not cfg.get("enabled", True):
        return None, False

    dialog = AiRequestDialog(settings, provider=provider, context=context,
                             threaded=threaded, parent=parent)
    if dialog.exec() != QDialog.Accepted:
        # Esc / × は空と同じ (実行は続く)。on_error=stop のときだけ止める
        return None, dialog.stopped()
    directive = dialog.result_directive()
    if directive is None:
        return None, False
    # 形 C (設定変更) と 形 B (必ず残す区間の規則) は許可を取ってから当てる。
    # 形 B も並べるのは「必ず残す区間を作らない」が設定変更と同じ重さを持つため
    # (ver17 resolve1 §5.2)。
    if directive.settings or directive.keep:
        _ask_settings(parent, settings, directive, cfg)

    return directive, False


# 必ず残す区間の規則 (形 B) を 1 行の説明へ直す (ver17 resolve1 §5.2)
def _keep_text(keep):
    action = str((keep or {}).get("action", "") or "")
    kinds = "・".join(str(kind) for kind in (keep or {}).get("kinds") or [])
    if action == "off":
        return tr("必ず残す区間を作らない")
    if action == "drop_kinds":
        return tr("{kinds} は必ず残す区間にしない", kinds=kinds)
    if action == "only_kinds":
        return tr("{kinds} だけを必ず残す区間にする", kinds=kinds)

    return ""


# 設定変更の許可を取る。断られたら形 C と形 B を捨てる (実行は続く)
def _ask_settings(parent, settings, directive, cfg):
    dialog = AiRequestSettingsDialog(
        directive.settings,
        allow_persist=bool(cfg.get("allow_persist", True)),
        persist_default=bool(cfg.get("persist_default", False)),
        parent=parent,
        keep_text=_keep_text(directive.keep))
    if dialog.exec() != QDialog.Accepted:
        directive.settings_declined = True
        if directive.keep:
            directive.keep = None
            _logger.info("必ず残す区間の規則の変更は断られました (従来の規則で続けます)")
        _logger.info("設定の変更は断られました (この実行では変えません)")

        return
    directive.persist = dialog.persist()
    _logger.info("設定の変更が許可されました: %d 件 / 保護の上書き %s / 恒久 %s",
                 len(directive.settings), bool(directive.keep), directive.persist)
