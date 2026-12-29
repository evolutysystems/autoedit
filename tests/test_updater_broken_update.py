# 中途半端な更新の検知の単体テスト (error 20261229 §6-R5)
# 実行: python -m unittest discover -s tests
#
# 要件:
#   ・本体 exe の __version__ と同梱物 (_internal/src/version.txt) が食い違えば検知する
#   ・そろっていれば何も言わない
#   ・目印が無い版 (本対応より前のビルド) / 非凍結実行では判定しない
#     (判定できないものを «壊れている» と言わない)
import os
import tempfile
import unittest
from unittest import mock

from src.utils import updater


# 凍結配布物のふりをして、同梱物側の version.txt を用意する
class _FrozenBundle:

    def __init__(self, bundled_version):
        self._bundled = bundled_version
        self._dir = None
        self._patches = []

    def __enter__(self):
        self._dir = tempfile.mkdtemp(prefix="stretheus_test_bundle_")
        if self._bundled is not None:
            src_dir = os.path.join(self._dir, "src")
            os.makedirs(src_dir)
            with open(os.path.join(src_dir, "version.txt"), "w", encoding="utf-8") as f:
                f.write(self._bundled)
        self._patches = [
            mock.patch.object(updater.sys, "frozen", True, create=True),
            mock.patch.object(updater.sys, "_MEIPASS", self._dir, create=True),
        ]
        for patch in self._patches:
            patch.start()
        return self

    def __exit__(self, *exc_info):
        for patch in reversed(self._patches):
            patch.stop()
        import shutil
        shutil.rmtree(self._dir, ignore_errors=True)
        return False


class FindBrokenUpdateTest(unittest.TestCase):

    # 本体 (exe) が古いまま残り、同梱物だけ新しい = 展開が中途半端
    def test_detects_stale_executable(self):
        with _FrozenBundle("1.8.9"):
            broken = updater.find_broken_update("1.8.7")
        self.assertEqual(broken, {"code": "1.8.7", "bundled": "1.8.9"})

    # 版がそろっていれば何も言わない (通常の状態)
    def test_quiet_when_versions_match(self):
        with _FrozenBundle("1.8.9"):
            self.assertIsNone(updater.find_broken_update("1.8.9"))

    # 表記ゆれ (v 接頭辞・前後空白) は同じ版とみなす
    def test_tolerates_version_notation(self):
        with _FrozenBundle(" v1.8.9 \n"):
            self.assertIsNone(updater.find_broken_update("1.8.9"))

    # 目印が無い版 (本対応より前のビルド) では判定しない
    def test_skips_when_marker_missing(self):
        with _FrozenBundle(None):
            self.assertIsNone(updater.find_broken_update("1.8.7"))

    # 非凍結 (開発実行) では判定しない
    def test_skips_when_not_frozen(self):
        with mock.patch.object(updater.sys, "frozen", False, create=True):
            self.assertIsNone(updater.find_broken_update("1.8.7"))
            self.assertIsNone(updater.bundled_version())


class HoldAppMutexTest(unittest.TestCase):

    # mutex の名前は installer/AutoEdit.iss の AppMutex と一致していること。
    # ずれるとインストーラが起動中のアプリを検知できず、展開が中途半端に終わる。
    def test_mutex_name_matches_installer(self):
        iss = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "installer", "AutoEdit.iss")
        with open(iss, encoding="utf-8-sig") as f:
            lines = [line.strip() for line in f]
        self.assertIn(f"AppMutex={updater._APP_MUTEX_NAME}", lines)

    # 作成に失敗しても例外にしない (起動を止めない)
    def test_failure_is_quiet(self):
        with mock.patch.object(updater, "_app_mutex_handle", None):
            with mock.patch.object(updater.sys, "platform", "linux"):
                self.assertFalse(updater.hold_app_mutex())


if __name__ == "__main__":
    unittest.main()
