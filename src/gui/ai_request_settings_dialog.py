# 設定変更の許可ダイアログ (ver16 resolve1 §6.2)
#
# 利用者の指示が「設定を変えれば済む」内容だったときに出す 2 枚目。
# **鍵の名前は見せない。** 説明名と「今の値 → 変える値」で見せる。
#
# チェックで「この実行だけ」と「恒久」を選ぶ (2026-12-03 の回答 Q1)。
# 既定は**外した状態** = この実行だけ。押し間違いで恒久保存にならないようにする。
#
# 戻り値の読み方 (呼び出し側):
#   exec() == QDialog.Accepted → 許可された。persist() で恒久かどうかを見る
#   それ以外                    → 変えずに続ける (形 C を捨てて実行は続く)
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from ..i18n import tr
from . import theme

_DIALOG_MIN_WIDTH = 460


class AiRequestSettingsDialog(QDialog):

    # changes      : ai/user_request.SettingChange の一覧 (0 件でもよい)
    # allow_persist: 「次回以降も」を出すか (ai.request.allow_persist)
    # persist_default: そのチェックの初期状態 (ai.request.persist_default)
    # keep_text    : 「必ず残す区間」の規則を変える指示 (形 B) の説明文
    #                (ver17 resolve1 §5.2)。利用者から見ると設定変更と同じ重さが
    #                あるため、形 C と同じ 1 枚に並べて許可を取る。
    def __init__(self, changes, allow_persist=True, persist_default=False,
                 parent=None, keep_text=""):
        super().__init__(parent)
        self.setWindowTitle(tr("設定を変更します"))
        self.setMinimumWidth(_DIALOG_MIN_WIDTH)
        self._changes = list(changes or [])
        self._keep_text = str(keep_text or "")
        self.persist_check = None
        theme.install_window_background(self)
        self._build_ui(bool(allow_persist), bool(persist_default))

    def _build_ui(self, allow_persist, persist_default):
        root = QVBoxLayout(self)
        root.addWidget(QLabel(tr(
            "ご指示は設定の変更で実現できます。\n次のとおり変更してよろしいですか。")))

        # 変更の一覧 (説明名 / 今 → これから)
        table = QGridLayout()
        table.setHorizontalSpacing(12)
        for row, change in enumerate(self._changes):
            table.addWidget(QLabel(change.label), row, 0)
            table.addWidget(QLabel(tr("{before} → {after}",
                                      before=change.before_text(),
                                      after=change.after_text())), row, 1)
        # 形 B (必ず残す区間の規則) も同じ表へ並べる (ver17 resolve1 §5.2)
        if self._keep_text:
            table.addWidget(QLabel(tr("必ず残す区間")), len(self._changes), 0)
            table.addWidget(QLabel(self._keep_text), len(self._changes), 1)
        root.addLayout(table)

        if allow_persist:
            self.persist_check = QCheckBox(
                tr("次回以降もこの設定のままにする (設定を保存します)"))
            self.persist_check.setChecked(persist_default)
            self.persist_check.setToolTip(
                tr("チェックを入れなければ、この実行のあいだだけ変更します。"))
            root.addWidget(self.persist_check)
        else:
            root.addWidget(QLabel(tr("※ この実行のあいだだけ変更します。")))

        row = QHBoxLayout()
        row.addStretch(1)
        self.keep_button = QPushButton(tr("変えずに続ける"))
        self.keep_button.setAutoDefault(False)
        self.keep_button.clicked.connect(self.reject)
        self.allow_button = QPushButton(tr("許可する"))
        self.allow_button.setDefault(True)
        self.allow_button.clicked.connect(self.accept)
        theme.mark_primary(self.allow_button)
        row.addWidget(self.keep_button)
        row.addWidget(self.allow_button)
        root.addLayout(row)

    # 恒久保存を選んだか (チェックを出していないときは常に False)
    def persist(self):
        return bool(self.persist_check is not None and self.persist_check.isChecked())
