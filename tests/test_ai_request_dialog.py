# 指示ダイアログ (src/gui/ai_request_dialog.py / ver16 resolve1 §3)
# 実行: python -m unittest discover -s tests
#
# 要件:
#   ・コントロールは入力欄と OK だけ (要望)
#   ・空のまま OK は判定しない (AI を呼ばない) / 実行は続く
#   ・上限超過はエラーを出して**閉じない** (回答 Q5)
#   ・受け取れない指示は理由を出して**閉じない**。max_rejects でやめる (回答 Q3)
#   ・判定に失敗したときは on_error に従う
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtWidgets import QApplication, QDialog, QPlainTextEdit, QPushButton

    from src.gui.ai_request_dialog import AiRequestDialog
    _QT_AVAILABLE = True
except Exception:  # noqa: BLE001 (PySide6 が無い環境ではスキップする)
    _QT_AVAILABLE = False

from src.ai import plan_schema, user_request

_SETTINGS = {"ai": {"enabled": True}}


class _Judge:

    def __init__(self, *verdicts):
        self.calls = []
        self._verdicts = list(verdicts)

    def __call__(self, text):
        self.calls.append(text)
        if not self._verdicts:
            return None
        if len(self._verdicts) > 1:
            return self._verdicts.pop(0)

        return self._verdicts[0]


def _edit(rules=("短くつなぐ",)):
    return user_request.Verdict(
        plan_schema.REQUEST_EDIT, reason="編集の指示です",
        directive=user_request.Directive(text="x", rules=list(rules)))


def _rejected(verdict=plan_schema.REQUEST_QUESTION):
    return user_request.Verdict(verdict, reason="質問です")


@unittest.skipUnless(_QT_AVAILABLE, "PySide6 が無い")
class AiRequestDialogTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    # 画面を止める知らせ (QMessageBox) は控えるだけにする
    def _dialog(self, judge, settings=None):
        dialog = AiRequestDialog(settings or _SETTINGS, judge=judge, threaded=False)
        self.addCleanup(dialog.deleteLater)
        dialog.notices = []
        dialog._notify = dialog.notices.append

        return dialog

    # コントロールは入力欄と OK だけ (取り消しボタンを置かない)
    def test_controls(self):
        dialog = self._dialog(_Judge(_edit()))
        self.assertEqual(len(dialog.findChildren(QPlainTextEdit)), 1)
        buttons = dialog.findChildren(QPushButton)
        self.assertEqual([button.text() for button in buttons], ["OK"])

    # 複数行で入力できる (回答 Q7)
    def test_multiline_input(self):
        dialog = self._dialog(_Judge(_edit()))
        dialog.input_edit.setPlainText("1 行目\n2 行目")
        self.assertEqual(dialog.input_edit.toPlainText(), "1 行目\n2 行目")

    # 空のまま OK: 判定せず閉じる (実行は続く)
    def test_empty_is_accepted_without_asking(self):
        judge = _Judge(_edit())
        dialog = self._dialog(judge)
        dialog._on_ok()
        self.assertEqual(judge.calls, [])
        self.assertIsNone(dialog.result_directive())
        self.assertFalse(dialog.stopped())
        self.assertEqual(dialog.result(), QDialog.Accepted)

    # 受理: 指示を持って閉じる
    def test_accepted(self):
        judge = _Judge(_edit())
        dialog = self._dialog(judge)
        dialog.input_edit.setPlainText("短くつないで")
        dialog._on_ok()
        self.assertEqual(judge.calls, ["短くつないで"])
        self.assertEqual(dialog.result_directive().rules, ["短くつなぐ"])
        self.assertEqual(dialog.result(), QDialog.Accepted)

    # 上限超過: エラーを出し、判定もしないし閉じない
    def test_too_long(self):
        judge = _Judge(_edit())
        dialog = self._dialog(judge)
        dialog.input_edit.setPlainText("あ" * 401)
        dialog._on_ok()
        self.assertEqual(judge.calls, [])
        # 画面そのものは見せていないので、親から見た可視で確かめる
        self.assertTrue(dialog.message_label.isVisibleTo(dialog))
        self.assertIn("400", dialog.message_label.text())
        self.assertEqual(dialog.result(), 0)
        self.assertTrue(dialog.ok_button.isEnabled())

    # 拒否: 理由を出して閉じない (書き直せる)
    def test_rejected_keeps_the_dialog(self):
        judge = _Judge(_rejected())
        dialog = self._dialog(judge)
        dialog.input_edit.setPlainText("この配信は何分ですか")
        dialog._on_ok()
        self.assertEqual(dialog.result(), 0)
        self.assertIn("質問です", dialog.message_label.text())
        self.assertIsNone(dialog.result_directive())

    # 書き直して受理されれば閉じる
    def test_rejected_then_accepted(self):
        judge = _Judge(_rejected(), _edit())
        dialog = self._dialog(judge)
        dialog.input_edit.setPlainText("何分ですか")
        dialog._on_ok()
        dialog.input_edit.setPlainText("短くつないで")
        dialog._on_ok()
        self.assertEqual(len(judge.calls), 2)
        self.assertEqual(dialog.result(), QDialog.Accepted)
        self.assertIsNotNone(dialog.result_directive())

    # max_rejects 回続いたら指示なしで続ける (無限に聞かない)
    def test_max_rejects(self):
        judge = _Judge(_rejected())
        settings = {"ai": {"enabled": True, "request": {"max_rejects": 2}}}
        dialog = self._dialog(judge, settings)
        dialog.input_edit.setPlainText("何分ですか")
        dialog._on_ok()
        self.assertEqual(dialog.result(), 0)
        dialog._on_ok()
        self.assertEqual(dialog.result(), QDialog.Accepted)
        self.assertIsNone(dialog.result_directive())
        self.assertFalse(dialog.stopped())
        self.assertEqual(len(dialog.notices), 1)

    # 判定できなかったとき: ignore なら指示なしで続ける
    def test_failed_ignore(self):
        judge = _Judge(user_request.Verdict("", reason="駄目", failed=True))
        dialog = self._dialog(judge)
        dialog.input_edit.setPlainText("短くつないで")
        dialog._on_ok()
        self.assertEqual(dialog.result(), QDialog.Accepted)
        self.assertIsNone(dialog.result_directive())
        self.assertFalse(dialog.stopped())
        self.assertEqual(len(dialog.notices), 1)

    # stop なら実行を始めない
    def test_failed_stop(self):
        judge = _Judge(user_request.Verdict("", reason="駄目", failed=True))
        settings = {"ai": {"enabled": True, "request": {"on_error": "stop"}}}
        dialog = self._dialog(judge, settings)
        dialog.input_edit.setPlainText("短くつないで")
        dialog._on_ok()
        self.assertEqual(dialog.result(), QDialog.Rejected)
        self.assertTrue(dialog.stopped())

    # 判定できない (プロバイダーが無い) ときは指示なしで続ける
    def test_without_judge(self):
        dialog = AiRequestDialog(_SETTINGS, provider=None, threaded=False)
        self.addCleanup(dialog.deleteLater)
        dialog._notify = lambda text: None
        dialog.input_edit.setPlainText("短くつないで")
        dialog._on_ok()
        self.assertEqual(dialog.result(), QDialog.Accepted)
        self.assertIsNone(dialog.result_directive())

    # 文字数の表示が付いてくる
    def test_counter(self):
        dialog = self._dialog(_Judge(_edit()))
        dialog.input_edit.setPlainText("あいう")
        self.assertEqual(dialog.count_label.text(), "3 / 400")


if __name__ == "__main__":
    unittest.main()
