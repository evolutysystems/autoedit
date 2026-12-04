# 実行前の指示を画面の流れへ差し込む (src/gui/archive_tab.py / ver16 resolve1 §3.2 / §6.3)
# 実行: python -m unittest discover -s tests
#
# 要件:
#   ・AI 編集が有効なときだけ聞く (無効・同意前は聞かない)
#   ・指示で変えた設定は**この実行だけ**。画面が持つ設定は変わらない
#   ・恒久を選ばれたときだけ保存する
#   ・判定できず on_error=stop なら実行を始めない
import copy
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtWidgets import QApplication

    from src.gui import archive_tab
    _QT_AVAILABLE = True
except Exception:  # noqa: BLE001 (PySide6 が無い環境ではスキップする)
    _QT_AVAILABLE = False

from src.ai import user_request


def _settings(enabled=True, accepted=99):
    return {
        "ai": {"enabled": enabled, "consent": {"accepted_version": accepted}},
        "subtitle": {"enabled": True, "font_size": 44},
        "archive": {"scoring": {"top_n": 12}},
    }


def _directive(keys=()):
    directive = user_request.Directive(text="テロップなしで", rules=["短くつなぐ"])
    directive.settings = [
        user_request.SettingChange(user_request.ALLOWED[key], value, before)
        for key, value, before in keys]

    return directive


# 画面の入れ物だけを真似る (ウィジェットを作らない)。
# 本物の ArchiveTabWidget は Twitch の認証や採点の部品を抱えるため、
# ここでは _ask_ai_request が触る属性だけを持たせて関数を借りる。
class _Tab:

    _active_settings = archive_tab.ArchiveTabWidget._active_settings
    _ask_ai_request = archive_tab.ArchiveTabWidget._ask_ai_request

    def __init__(self, settings, provider=object()):
        self._settings = settings
        self._run_settings = None
        self._run_directive = None
        self._request_tracker = None
        self._provider = provider

    def _request_provider(self):
        return self._provider


@unittest.skipUnless(_QT_AVAILABLE, "PySide6 が無い")
class AskRequestTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.asked = []
        self.saved = []
        self.answer = (None, False)
        self._original_ask = archive_tab.ask_user_request
        self._original_save = archive_tab.save_settings
        archive_tab.ask_user_request = self._ask
        archive_tab.save_settings = self.saved.append

        def _restore():
            archive_tab.ask_user_request = self._original_ask
            archive_tab.save_settings = self._original_save

        self.addCleanup(_restore)

    def _ask(self, parent, settings, provider, context=None):
        self.asked.append({"settings": settings, "provider": provider,
                           "context": context})

        return self.answer

    # 指示なし: 実行用の設定を作らない (従来と同一)
    def test_no_request(self):
        tab = _Tab(_settings())
        self.assertTrue(tab._ask_ai_request())
        self.assertEqual(len(self.asked), 1)
        self.assertIsNone(tab._run_settings)
        self.assertIs(tab._active_settings(), tab._settings)

    # AI 編集が無効なら聞かない
    def test_ai_disabled(self):
        tab = _Tab(_settings(enabled=False))
        self.assertTrue(tab._ask_ai_request())
        self.assertEqual(self.asked, [])

    # 同意前は聞かない (同意の画面が先に出る)
    def test_before_consent(self):
        tab = _Tab(_settings(accepted=0))
        self.assertTrue(tab._ask_ai_request())
        self.assertEqual(self.asked, [])

    # プロバイダーが無ければ聞かない
    def test_without_provider(self):
        tab = _Tab(_settings(), provider=None)
        self.assertTrue(tab._ask_ai_request())
        self.assertEqual(self.asked, [])

    # 指示あり: この実行だけの設定を作り、画面の設定は変えない
    def test_run_only_settings(self):
        tab = _Tab(_settings())
        before = copy.deepcopy(tab._settings)
        self.answer = (_directive([("subtitle.enabled", False, True)]), False)
        self.assertTrue(tab._ask_ai_request())
        self.assertIs(tab._run_settings["subtitle"]["enabled"], False)
        self.assertIs(tab._active_settings(), tab._run_settings)
        self.assertEqual(tab._settings, before)
        self.assertEqual(self.saved, [])
        self.assertEqual(tab._run_settings["subtitle"]["font_size"], 44)

    # 恒久を選ばれたら画面の設定へも当てて保存する
    def test_persist(self):
        tab = _Tab(_settings())
        directive = _directive([("archive.scoring.top_n", 5, 12)])
        directive.persist = True
        self.answer = (directive, False)
        self.assertTrue(tab._ask_ai_request())
        self.assertEqual(tab._settings["archive"]["scoring"]["top_n"], 5)
        self.assertEqual(self.saved, [tab._settings])
        # 隣の鍵は残る (節ごとの代入をしていない)
        self.assertEqual(tab._settings["subtitle"]["font_size"], 44)

    # 文の指示だけなら保存もコピーの書き換えもしない
    def test_text_only(self):
        tab = _Tab(_settings())
        self.answer = (_directive(), False)
        self.assertTrue(tab._ask_ai_request())
        self.assertEqual(tab._run_settings, tab._settings)
        self.assertEqual(self.saved, [])
        self.assertEqual(tab._run_directive.rules, ["短くつなぐ"])

    # 判定できず on_error=stop なら実行を始めない
    def test_stopped(self):
        tab = _Tab(_settings())
        self.answer = (None, True)
        self.assertFalse(tab._ask_ai_request())
        self.assertIsNone(tab._run_directive)

    # 前の実行の指示を持ち越さない
    def test_previous_run_is_cleared(self):
        tab = _Tab(_settings())
        self.answer = (_directive([("subtitle.enabled", False, True)]), False)
        tab._ask_ai_request()
        self.answer = (None, False)
        tab._ask_ai_request()
        self.assertIsNone(tab._run_settings)
        self.assertIsNone(tab._run_directive)

    # 聞くときに送る文脈は出力先だけ (パスや端末の情報を入れない)
    def test_context(self):
        tab = _Tab(_settings())
        tab._ask_ai_request()
        self.assertEqual(sorted(self.asked[0]["context"]), ["targets"])


if __name__ == "__main__":
    unittest.main()
