# 設定画面「アーカイブ」タブの取得データの置き場 (docs/request/ver17/resolve.md §3・§4)
# 実行: python -m unittest discover -s tests
#
# 重点:
#   ・欄に**解決後の絶対パス**が出ること (相対値ではどこを指すのか分からない)
#   ・既定のままなら保存値は相対 "archive_work" へ畳むこと
#     (= 更新した既存利用者の置き場が勝手に動かない)
#   ・相対指定・実行中の変更を弾くこと
#   ・「やめる」で保存そのものを中止すること (無断で移さない)
#   ・「移さない」で旧フォルダを覚え、次回起動の回収確認を開き直すこと
#   ・「移す」で張り替えまで行うこと (開けなくなったら移動は失敗と同じ)
import copy
import json
import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.archive import work_dir_move
from src.settings import settings_window as sw

try:
    from PySide6.QtWidgets import QApplication
    _QT_AVAILABLE = True
except Exception:  # noqa: BLE001 (PySide6 が無い環境ではスキップする)
    _QT_AVAILABLE = False


def _app():
    return QApplication.instance() or QApplication([])


@unittest.skipUnless(_QT_AVAILABLE, "PySide6 が無い環境ではスキップ")
class ArchiveWorkDirFieldTest(unittest.TestCase):

    def setUp(self):
        _app()
        # 追加フォントは登録しない (offscreen で以後の描画が壊れるため /
        # test_tutorial_settings_tab と同じ理由)
        fonts = mock.patch.object(sw, "register_fonts_in_dir")
        fonts.start()
        self.addCleanup(fonts.stop)
        # setting.json とフォルダは一時領域へ逃がす
        # (この画面は保存でファイルを書くため、逃がさないとリポジトリを書き換える)
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        settings_path = os.path.join(self._dir.name, "setting.json")
        with open(settings_path, "w", encoding="utf-8") as handle:
            json.dump(copy.deepcopy(sw.DEFAULT_SETTINGS), handle,
                      ensure_ascii=False)
        for name, value in (("SETTINGS_FILE", settings_path),
                            ("SETTINGS_DIR", self._dir.name)):
            patched = mock.patch.object(sw, name, value)
            patched.start()
            self.addCleanup(patched.stop)
        # 取得データの置き場も一時領域の中にする
        self.local = os.path.join(self._dir.name, "localappdata")
        env = mock.patch.dict(os.environ, {"LOCALAPPDATA": self.local})
        env.start()
        self.addCleanup(env.stop)
        self.default_dir = os.path.join(self.local, "Stretheus", "archive_work")
        # 警告・案内のダイアログは出さない (出すと offscreen でも待たされる)
        for name in ("warning", "information"):
            patched = mock.patch.object(sw.QMessageBox, name)
            patched.start()
            self.addCleanup(patched.stop)

    def _window(self, is_busy=None):
        window = sw.SettingsWindow(is_busy=is_busy)
        self.addCleanup(window.close)
        return window

    # 欄には解決後の絶対パスが出る (既定なら %LOCALAPPDATA%\Stretheus\archive_work)
    def test_field_shows_the_resolved_path(self):
        window = self._window()
        self.assertEqual(os.path.normpath(window.archive_work_dir_edit.text()),
                         os.path.normpath(self.default_dir))

    # 触らずに保存すれば、保存値は相対のまま (置き場は動かない)
    def test_saving_without_changes_keeps_the_relative_default(self):
        window = self._window()
        settings = window._collect_settings()
        self.assertEqual(settings["archive"]["download"]["work_dir"],
                         "archive_work")

    # 別の絶対パスを入れればその値で保存される
    def test_absolute_path_is_saved_as_is(self):
        window = self._window()
        target = os.path.join(self._dir.name, "big_drive", "archive_work")
        window.archive_work_dir_edit.setText(target)
        settings = window._collect_settings()
        self.assertEqual(settings["archive"]["download"]["work_dir"],
                         os.path.normpath(target))

    # 相対指定は弾き、保存そのものを中止する
    def test_relative_input_blocks_the_save(self):
        window = self._window()
        window.archive_work_dir_edit.setText("mywork")
        with mock.patch.object(window, "_save_current") as saved:
            window._on_save()
        saved.assert_not_called()
        sw.QMessageBox.warning.assert_called()

    # 実行中は変えられない (書いている途中のファイルが行方不明になる)
    def test_busy_blocks_the_change(self):
        window = self._window(is_busy=lambda: True)
        window.archive_work_dir_edit.setText(
            os.path.join(self._dir.name, "other"))
        with mock.patch.object(window, "_save_current") as saved:
            window._on_save()
        saved.assert_not_called()

    # 旧フォルダが空なら尋ねずに切り替える (移すものが無い)
    def test_empty_source_switches_without_asking(self):
        window = self._window()
        target = os.path.join(self._dir.name, "empty_target")
        window.archive_work_dir_edit.setText(target)
        with mock.patch.object(window, "_ask_work_dir_move") as asked, \
                mock.patch.object(window, "_save_current", return_value=True):
            window._on_save()
        asked.assert_not_called()

    # 中身があるときは必ず尋ね、「やめる」なら保存しない
    def test_cancel_stops_the_save(self):
        self._fill_source()
        window = self._window()
        window.archive_work_dir_edit.setText(os.path.join(self._dir.name, "to"))
        with mock.patch.object(window, "_ask_work_dir_move", return_value="cancel"), \
                mock.patch.object(window, "_save_current") as saved:
            window._on_save()
        saved.assert_not_called()

    # 「移さない」= 旧フォルダを覚え、次回起動で回収を尋ね直す
    def test_keep_remembers_the_previous_folder(self):
        self._fill_source()
        window = self._window()
        target = os.path.join(self._dir.name, "to")
        window.archive_work_dir_edit.setText(target)
        with mock.patch.object(window, "_ask_work_dir_move", return_value="keep"):
            saved = {}
            with mock.patch.object(sw, "save_settings", saved.update):
                window._on_save()
        download = saved["archive"]["download"]
        self.assertEqual(os.path.normpath(download["work_dir_previous"]),
                         os.path.normpath(self.default_dir))
        self.assertFalse(download["legacy_cache_checked"])
        self.assertEqual(download["work_dir"], os.path.normpath(target))
        # ログイン情報だけは引き継ぐ (置き場を変えてもログアウトしない)
        self.assertTrue(os.path.isfile(
            os.path.join(target, work_dir_move.TOKEN_NAME)))

    # 「移す」= 中身を移し、履歴とプロジェクトのパスを張り替える
    def test_move_rewrites_the_paths(self):
        self._fill_source()
        window = self._window()
        target = os.path.join(self._dir.name, "to")
        window.archive_work_dir_edit.setText(target)
        with mock.patch.object(window, "_ask_work_dir_move", return_value="move"), \
                mock.patch.object(window, "_move_archive_work_dir",
                                  return_value={"moved": 1, "bytes": 10,
                                                "failed": [], "cancelled": False,
                                                "left_behind": ""}) as moved, \
                mock.patch.object(work_dir_move, "rewrite_paths",
                                  return_value={"recent": 0, "dirs": 0,
                                                "projects": 0}) as rewritten:
            saved = {}
            with mock.patch.object(sw, "save_settings", saved.update):
                window._on_save()
        moved.assert_called_once()
        rewritten.assert_called_once()
        download = saved["archive"]["download"]
        self.assertEqual(download["work_dir"], os.path.normpath(target))
        self.assertEqual(download["work_dir_previous"], "")

    # 移動を取り消したら保存しない (設定だけ新しい場所を指す事故を防ぐ)
    def test_cancelled_move_stops_the_save(self):
        self._fill_source()
        window = self._window()
        window.archive_work_dir_edit.setText(os.path.join(self._dir.name, "to"))
        with mock.patch.object(window, "_ask_work_dir_move", return_value="move"), \
                mock.patch.object(window, "_move_archive_work_dir",
                                  return_value={"cancelled": True}), \
                mock.patch.object(window, "_save_current") as saved:
            window._on_save()
        saved.assert_not_called()

    # 既定の置き場に取得データとトークンを置く (移動の対象を作る)
    def _fill_source(self):
        os.makedirs(self.default_dir, exist_ok=True)
        for name in ("vod_1.mp4", work_dir_move.TOKEN_NAME):
            with open(os.path.join(self.default_dir, name), "wb") as handle:
                handle.write(b"x" * 10)


if __name__ == "__main__":
    unittest.main()
