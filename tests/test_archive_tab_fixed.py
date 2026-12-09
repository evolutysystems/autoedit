# 指示の区間を実行前に確認する (src/gui/archive_tab.py / ver17 resolve1 §4.6 / §8)
# 実行: python -m unittest discover -s tests
#
# 要件:
#   ・**何も当たらなければダイアログは出ない** (黙って進む)
#   ・名前が見つからなかったら確認する (ignore ならそのまま / stop なら止める)
#   ・完成尺の上限を超えたら 3 択 (上限を上げる / 尺内に収める / やめる)。
#     分けて出す (形 B) は未対応
#   ・上限を上げるのは**この実行だけ** (setting.json は変えない)
#   ・「尺内に収める」で fixed を外し、呼び名を文の指示へ移す
#   ・ほぼ全部が固定なら確認する
import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtWidgets import QApplication, QMessageBox, QWidget

    from src.gui import archive_tab
    _QT_AVAILABLE = True
except Exception:  # noqa: BLE001 (PySide6 が無い環境ではスキップする)
    _QT_AVAILABLE = False

from src.ai import user_request


def _settings(max_sec=1800, **spans):
    cfg = {"enabled": True, "confirm": True, "on_not_found": "ask",
           "max_fixed_ratio": 0.8, "apply_to": ["youtube_long"]}
    cfg.update(spans)

    return {"ai": {"enabled": True,
                   "plan": {"targets": ["youtube_long"],
                            "youtube_long": {"min_sec": 600, "max_sec": max_sec}},
                   "request": {"spans": cfg}}}


# 画面の入れ物だけを真似る。確認のダイアログは親ウィジェットを要求するため
# QWidget を継承し、採点や Twitch の部品は持たせない。
if _QT_AVAILABLE:

    class _Tab(QWidget):

        _active_settings = archive_tab.ArchiveTabWidget._active_settings
        _confirm_fixed = archive_tab.ArchiveTabWidget._confirm_fixed
        _confirm_fixed_length = archive_tab.ArchiveTabWidget._confirm_fixed_length
        _raise_max_sec = archive_tab.ArchiveTabWidget._raise_max_sec
        # 「残す」と言ったのに区間 0 件のときの注意 (ver18 resolve1 §3.2)
        _warn_no_span = archive_tab.ArchiveTabWidget._warn_no_span

        def __init__(self, settings, directive=None):
            super().__init__()
            self._settings = settings
            self._run_settings = None
            self._run_directive = directive


@unittest.skipUnless(_QT_AVAILABLE, "PySide6 が無い")
class ConfirmFixedTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.questions = []
        self._original = QMessageBox.question
        QMessageBox.question = self._question
        self.answer = QMessageBox.Yes

        def _restore():
            QMessageBox.question = self._original

        self.addCleanup(_restore)

    def _question(self, parent, title, text, *args, **kwargs):
        self.questions.append(text)

        return self.answer

    def _result(self, fixed=(), missing=(), duration=7200.0):
        return {"duration": duration, "fixed": list(fixed),
                "missing": list(missing), "fixed_missing": list(missing),
                "segments": [{"start": 0.0, "end": 600.0, "label": "雑談"}]}

    # 指示が無ければ何も聞かない
    def test_nothing_to_confirm(self):
        tab = _Tab(_settings())

        self.assertTrue(tab._confirm_fixed(self._result()))
        self.assertEqual([], self.questions)

    # 尺に収まる指示だけなら何も聞かない
    def test_fits_the_limit(self):
        tab = _Tab(_settings())
        result = self._result(fixed=[{"start": 0.0, "end": 600.0, "label": "予選"}])

        self.assertTrue(tab._confirm_fixed(result))
        self.assertEqual([], self.questions)

    # 見つからない語は確認する。はい なら続ける
    def test_missing_is_confirmed(self):
        tab = _Tab(_settings())
        result = self._result(missing=[{"value": "スプリント決勝"}])

        self.assertTrue(tab._confirm_fixed(result))
        self.assertEqual(1, len(self.questions))
        self.assertIn("スプリント決勝", self.questions[0])

    # いいえ なら AI 編集を始めない
    def test_missing_declined_stops(self):
        tab = _Tab(_settings())
        self.answer = QMessageBox.No

        self.assertFalse(tab._confirm_fixed(
            self._result(missing=[{"value": "決勝"}])))

    # on_not_found="ignore" は聞かない / "stop" は聞かずに止める
    def test_on_not_found(self):
        result = self._result(missing=[{"value": "決勝"}])

        self.assertTrue(_Tab(_settings(on_not_found="ignore"))
                        ._confirm_fixed(result))
        self.assertEqual([], self.questions)
        self.assertFalse(_Tab(_settings(on_not_found="stop"))
                         ._confirm_fixed(result))

    # confirm=false なら一切聞かない (自動実行向け)
    def test_confirm_off(self):
        tab = _Tab(_settings(confirm=False))

        self.assertTrue(tab._confirm_fixed(
            self._result(missing=[{"value": "決勝"}])))
        self.assertEqual([], self.questions)

    # ほぼ全部が固定なら確認する (全長 7200 の 8 割超)
    def test_almost_everything_is_confirmed(self):
        tab = _Tab(_settings(max_sec=7200))
        result = self._result(fixed=[{"start": 0.0, "end": 6000.0}])

        self.assertTrue(tab._confirm_fixed(result))
        self.assertEqual(1, len(self.questions))


@unittest.skipUnless(_QT_AVAILABLE, "PySide6 が無い")
class ConfirmLengthTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    # 上限を上げる: **この実行だけ** 変える (画面の設定は変わらない)
    def test_raise_max_sec_only_for_this_run(self):
        tab = _Tab(_settings(max_sec=1800))

        tab._raise_max_sec(["youtube_long"], 2880.0)

        self.assertEqual(2880, tab._run_settings["ai"]["plan"]["youtube_long"]
                         ["max_sec"])
        self.assertEqual(1800, tab._settings["ai"]["plan"]["youtube_long"]
                         ["max_sec"])
        # 完成尺の上限 (3600) を超える指示は 3600 で止める
        tab._raise_max_sec(["youtube_long"], 99999.0)
        self.assertEqual(3600, tab._run_settings["ai"]["plan"]["youtube_long"]
                         ["max_sec"])

    # 尺内に収める: fixed を外し、呼び名を文の指示へ移す
    def test_shrink_moves_labels_into_the_rules(self):
        directive = user_request.Directive(text="予選を残して", rules=[])
        tab = _Tab(_settings(max_sec=1800), directive=directive)
        result = {"fixed": [{"start": 0.0, "end": 2880.0, "label": "予選"}]}
        cfg = _settings()["ai"]["request"]["spans"]

        # 「尺内に収める」= 上げるボタン以外が押された場合の経路を直接確かめる
        with mock.patch.object(archive_tab.QMessageBox, "exec",
                                        return_value=0), \
             mock.patch.object(archive_tab.QMessageBox, "clickedButton",
                                        return_value=None):
            self.assertTrue(tab._confirm_fixed_length(2880.0, cfg, result))

        self.assertEqual([], result["fixed"])
        self.assertEqual([{"value": "予選", "why": "length"}],
                         result["fixed_prefer"])
        self.assertTrue(directive.rules)


if __name__ == "__main__":
    unittest.main()
