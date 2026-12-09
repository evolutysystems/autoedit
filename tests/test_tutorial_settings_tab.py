# 設定画面の「チュートリアル」タブ (docs/request/ver15/resolve.md §7) の単体テスト
# 実行: python -m unittest discover -s tests
#
# 重点:
#   ・一覧に「最初の設定 (ウィザード)」と実装済みの章が並び、状態が出ること
#   ・「もう一度」は、その画面が開いていれば即実行・開いていなければ予約すること
#   ・自動表示の切り替えが**その場で**保存され、画面の「保存」で巻き戻らないこと (D3)
#   ・tutorial.enabled が false ならタブごと出ないこと (機能の元栓)
import copy
import json
import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.gui.tutorial import chapters, registry, state
from src.settings import settings_window as sw

try:
    from PySide6.QtWidgets import QApplication, QMessageBox, QWidget
    _QT_AVAILABLE = True
except Exception:  # noqa: BLE001 (PySide6 が無い環境ではスキップする)
    _QT_AVAILABLE = False

if _QT_AVAILABLE:
    from src.gui.tutorial import settings_tab as tab_module


def _app():
    return QApplication.instance() or QApplication([])


@unittest.skipUnless(_QT_AVAILABLE, "PySide6 が無い環境ではスキップ")
class TutorialSettingsTabTest(unittest.TestCase):

    def setUp(self):
        _app()
        self.settings = copy.deepcopy(sw.DEFAULT_SETTINGS)
        # 既定値そのものを当てにしない。load_settings() は設定ファイルに無い節を
        # DEFAULT_SETTINGS と**同じ辞書**で返すため、同じプロセスで先に動いた
        # テストの書き込みが既定値へ残ることがある (この製品の従来からの作り)。
        self.settings["tutorial"]["enabled"] = True
        self.settings["tutorial"]["auto_start"] = True
        saved = mock.patch.object(state, "save_tutorial_state")
        self.saved = saved.start()
        self.addCleanup(saved.stop)
        option = mock.patch.object(state, "save_tutorial_option")
        self.option = option.start()
        self.addCleanup(option.stop)
        registry.clear()
        self.addCleanup(registry.clear)

    def _tab(self):
        tab = tab_module.TutorialSettingsTab(self.settings)
        self.addCleanup(tab.deleteLater)
        return tab

    # 一覧にウィザードと実装済みの章が並ぶ
    def test_rows_list_wizard_and_chapters(self):
        tab = self._tab()
        self.assertEqual(len(tab._rows), 1 + len(chapters.CHAPTERS))
        names = [row[0].text() for row in tab._rows]
        self.assertIn(chapters.title_of(state.CHAPTER_CLIP), names)

    # 状態は 完了 / 未 / 予約中 の 3 つ
    def test_status_text_follows_state(self):
        tab = self._tab()
        done = tab._status_text("done")
        pending = tab._status_text("pending")
        todo = tab._status_text("todo")
        self.assertEqual(len({done, pending, todo}), 3)

    # 完了した章は「完了」で出る
    def test_done_chapter_shows_done(self):
        self.settings["tutorial"]["state"]["done_chapters"] = [state.CHAPTER_CLIP]
        tab = self._tab()
        texts = [row[1].text() for row in tab._rows]
        self.assertIn(tab._status_text("done"), texts)

    # 予約中の章はボタンが「取り消す」になり、押すと予約が外れる
    def test_pending_chapter_can_be_disarmed(self):
        self.settings["tutorial"]["state"]["pending_chapters"] = [state.CHAPTER_CLIP]
        tab = self._tab()
        button = tab._rows[1][2]
        self.assertEqual(button.text(), "取り消す")
        button.click()
        self.assertEqual(
            self.saved.call_args[0][0]["pending_chapters"], [])

    # 「もう一度」: その画面が開いていれば即実行する
    def test_run_starts_when_window_is_open(self):
        window = QWidget()
        window.show()
        QApplication.processEvents()
        self.addCleanup(window.close)
        registry.register("main.window", window)
        tab = self._tab()
        with mock.patch("src.gui.tutorial.overlay.start_chapter") as started:
            tab._run_chapter(state.CHAPTER_CLIP)
            QApplication.processEvents()
        self.assertTrue(started.called)
        self.assertEqual(started.call_args[0][1], state.CHAPTER_CLIP)

    # 「もう一度」: その画面が無ければ予約して知らせる
    def test_run_arms_when_window_is_closed(self):
        tab = self._tab()
        with mock.patch.object(QMessageBox, "information") as told, \
                mock.patch("src.gui.tutorial.overlay.start_chapter") as started:
            tab._run_chapter(state.CHAPTER_CLIP)
        self.assertTrue(told.called)
        self.assertFalse(started.called)
        self.assertIn(state.CHAPTER_CLIP,
                      self.saved.call_args[0][0]["pending_chapters"])

    # 自動表示の切り替えはその場で保存する (画面の「保存」を待たない)
    def test_auto_start_saves_immediately(self):
        tab = self._tab()
        tab.auto_start_check.setChecked(False)
        self.option.assert_called_with("auto_start", False)
        self.assertFalse(self.settings["tutorial"]["auto_start"])

    # 「最初からやり直す」は確認を 1 回出し、「はい」で初期へ戻す
    def test_reset_asks_once(self):
        self.settings["tutorial"]["state"]["done_chapters"] = [state.CHAPTER_CLIP]
        tab = self._tab()
        with mock.patch.object(QMessageBox, "question",
                               return_value=QMessageBox.No):
            tab._on_reset()
        self.assertFalse(self.saved.called)
        with mock.patch.object(QMessageBox, "question",
                               return_value=QMessageBox.Yes):
            tab._on_reset()
        self.assertEqual(self.saved.call_args[0][0]["done_chapters"], [])

    # 取説の URL が空のあいだはリンクを出さない (ver15 Q13)
    def test_manual_link_hidden_until_url(self):
        tab = self._tab()
        self.assertFalse(tab.manual_button.isVisible())
        self.settings["tutorial"]["manual_url"] = "https://example.invalid/howto"
        tab.reload()
        self.assertTrue(tab.manual_button.isVisibleTo(tab))


@unittest.skipUnless(_QT_AVAILABLE, "PySide6 が無い環境ではスキップ")
class SettingsWindowTabTest(unittest.TestCase):

    def setUp(self):
        _app()
        # 追加フォントは登録しない (offscreen で以後の描画が壊れるため /
        # test_settings_migration と同じ理由)
        fonts = mock.patch.object(sw, "register_fonts_in_dir")
        fonts.start()
        self.addCleanup(fonts.stop)
        # setting.json は一時ファイルへ逃がす。
        # この画面はチェックを変えた時点で保存するため、逃がさないと
        # **リポジトリの setting.json を書き換えてしまう**。
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        # 既定値そのままの設定ファイルを置いてから読ませる。
        # 設定ファイルに**無い**節は DEFAULT_SETTINGS と同じ辞書のまま返るため、
        # 置かずに読ませるとこの画面の書き込みが既定値を書き換え、
        # 同じプロセスの後続テストまで巻き添えにする (この製品の従来からの作り)。
        settings_path = os.path.join(self._dir.name, "setting.json")
        with open(settings_path, "w", encoding="utf-8") as handle:
            json.dump(copy.deepcopy(sw.DEFAULT_SETTINGS), handle, ensure_ascii=False)
        path = mock.patch.object(sw, "SETTINGS_FILE", settings_path)
        path.start()
        self.addCleanup(path.stop)
        folder = mock.patch.object(sw, "SETTINGS_DIR", self._dir.name)
        folder.start()
        self.addCleanup(folder.stop)

    # 既定ではアカウントの次に「チュートリアル」タブが並ぶ
    def test_tab_is_added_after_account(self):
        window = sw.SettingsWindow()
        self.addCleanup(window.close)
        names = [window.tabs.tabText(i) for i in range(window.tabs.count())]
        self.assertEqual(names[-1], "チュートリアル")
        self.assertEqual(names[-2], "アカウント")
        self.assertIsNotNone(window._tutorial_tab)

    # 機能ごと無効ならタブを出さない
    def test_tab_is_hidden_when_disabled(self):
        disabled = copy.deepcopy(sw.DEFAULT_SETTINGS)
        disabled["tutorial"]["enabled"] = False
        with mock.patch.object(sw, "load_settings", return_value=disabled):
            window = sw.SettingsWindow()
        self.addCleanup(window.close)
        self.assertIsNone(window._tutorial_tab)

    # 画面の「保存」でチェックが巻き戻らない (タブ側の現在値を採る)
    def test_save_keeps_the_checkbox(self):
        window = sw.SettingsWindow()
        self.addCleanup(window.close)
        window._tutorial_tab.auto_start_check.setChecked(False)
        collected = window._collect_settings()
        self.assertFalse(collected["tutorial"]["auto_start"])


if __name__ == "__main__":
    unittest.main()
