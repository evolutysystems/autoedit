# 設定変更の許可ダイアログ (src/gui/ai_request_settings_dialog.py / ver16 resolve1 §6.2)
# 実行: python -m unittest discover -s tests
#
# 要件:
#   ・鍵の名前は見せない。説明名と「今 → これから」を見せる
#   ・「次回以降も」は既定で**外れている** (回答 Q1 / この実行だけが既定)
#   ・[変えずに続ける] を押したら変更しない (実行は続く)
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtWidgets import QApplication, QDialog, QLabel

    from src.gui.ai_request_dialog import _ask_settings
    from src.gui.ai_request_settings_dialog import AiRequestSettingsDialog
    _QT_AVAILABLE = True
except Exception:  # noqa: BLE001 (PySide6 が無い環境ではスキップする)
    _QT_AVAILABLE = False

from src.ai import config as ai_config
from src.ai import user_request

_SETTINGS = {"ai": {"enabled": True}, "subtitle": {"enabled": True}}


def _changes():
    return [
        user_request.SettingChange(
            user_request.ALLOWED["subtitle.enabled"], False, True),
        user_request.SettingChange(
            user_request.ALLOWED["ai.plan.youtube_long.max_sec"], 900, 1200),
    ]


@unittest.skipUnless(_QT_AVAILABLE, "PySide6 が無い")
class SettingsDialogTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _dialog(self, **kwargs):
        dialog = AiRequestSettingsDialog(_changes(), **kwargs)
        self.addCleanup(dialog.deleteLater)

        return dialog

    def _texts(self, dialog):
        return [label.text() for label in dialog.findChildren(QLabel)]

    # 説明名と「今 → これから」を見せ、鍵の名前は見せない
    def test_rows(self):
        dialog = self._dialog()
        texts = self._texts(dialog)
        self.assertIn("テロップを付ける", texts)
        self.assertIn("完成尺の上限 (YouTube 横)", texts)
        self.assertTrue(any("する → しない" == text for text in texts), texts)
        self.assertTrue(any("1200 秒 → 900 秒" == text for text in texts), texts)
        self.assertFalse(any("subtitle.enabled" in text for text in texts))

    # 「次回以降も」は既定で外れている
    def test_persist_is_off_by_default(self):
        dialog = self._dialog()
        self.assertFalse(dialog.persist_check.isChecked())
        self.assertFalse(dialog.persist())

    def test_persist_checked(self):
        dialog = self._dialog()
        dialog.persist_check.setChecked(True)
        self.assertTrue(dialog.persist())

    # 恒久保存を許していなければチェックそのものを出さない
    def test_persist_not_allowed(self):
        dialog = self._dialog(allow_persist=False)
        self.assertIsNone(dialog.persist_check)
        self.assertFalse(dialog.persist())

    # 既定を「恒久」に寄せる設定も効く
    def test_persist_default(self):
        dialog = self._dialog(persist_default=True)
        self.assertTrue(dialog.persist_check.isChecked())


@unittest.skipUnless(_QT_AVAILABLE, "PySide6 が無い")
class AskSettingsTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.cfg = ai_config.ai_config(_SETTINGS)["request"]
        self.directive = user_request.Directive(text="テロップなしで",
                                                settings=_changes())

    def _run(self, answer, persist=False):
        import src.gui.ai_request_dialog as module

        class _Dialog:

            def __init__(self, *args, **kwargs):
                pass

            def exec(self):
                return answer

            def persist(self):
                return persist

        original = module.AiRequestSettingsDialog
        module.AiRequestSettingsDialog = _Dialog
        try:
            _ask_settings(None, _SETTINGS, self.directive, self.cfg)
        finally:
            module.AiRequestSettingsDialog = original

    # 許可されたら当てる (恒久かどうかはチェック次第)
    def test_allowed(self):
        self._run(QDialog.Accepted)
        self.assertFalse(self.directive.settings_declined)
        self.assertEqual(len(self.directive.applied_settings()), 2)
        self.assertFalse(self.directive.persist)

    def test_allowed_with_persist(self):
        self._run(QDialog.Accepted, persist=True)
        self.assertTrue(self.directive.persist)

    # 断られたら形 C を捨てる (実行は続く)
    def test_declined(self):
        self._run(QDialog.Rejected)
        self.assertTrue(self.directive.settings_declined)
        self.assertEqual(self.directive.applied_settings(), [])
        self.assertFalse(self.directive.persist)


if __name__ == "__main__":
    unittest.main()
