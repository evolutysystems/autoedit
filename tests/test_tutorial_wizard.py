# 初回ウィザード (docs/request/ver15/resolve.md §6 / §12.1) の単体テスト
# 実行: python -m unittest discover -s tests
#
# オフスクリーンの Qt で実際にウィザードを作って確かめる。重点:
#   ・4 段を行き来でき、最後の段だけボタンが「はじめる」になること
#   ・ログインを断っても先へ進めること (要望「拒否も可能」)
#   ・保存先が設定画面と**同じキー**へ書かれること (D1 / 隠し設定を作らない)
#   ・空のままでも進めること。作れないパスは知らせるが止めないこと (§6.3)
#   ・最後まで見た / スキップ / × の区別が進行状態へ正しく出ること (Q7)
import copy
import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.gui.tutorial import state
from src.settings import settings_window as sw

try:
    from PySide6.QtWidgets import QApplication, QMessageBox
    _QT_AVAILABLE = True
except Exception:  # noqa: BLE001 (PySide6 が無い環境ではスキップする)
    _QT_AVAILABLE = False

if _QT_AVAILABLE:
    from src.gui.tutorial import wizard


# テスト中だけ QApplication を 1 つ共有する
def _app():
    return QApplication.instance() or QApplication([])


# ログインの用意だけ満たす差し替え (通信はしない)
class _StubAuth:

    def __init__(self, logged_in=False):
        self._logged_in = logged_in

    def is_logged_in(self):
        return self._logged_in


class _StubPoints:

    def __init__(self, logged_in=False):
        self.auth = _StubAuth(logged_in)


@unittest.skipUnless(_QT_AVAILABLE, "PySide6 が無い環境ではスキップ")
class WizardTest(unittest.TestCase):

    def setUp(self):
        _app()
        self.settings = copy.deepcopy(sw.DEFAULT_SETTINGS)
        # 進行状態と保存先は setting.json へ書かせない (呼ばれ方だけを見る)
        saved = mock.patch.object(state, "save_tutorial_state")
        self.saved = saved.start()
        self.addCleanup(saved.stop)
        paths = mock.patch.object(wizard, "save_directory_settings")
        self.save_paths = paths.start()
        self.addCleanup(paths.stop)
        telemetry = mock.patch.object(wizard.telemetry, "event")
        telemetry.start()
        self.addCleanup(telemetry.stop)
        # Google ログインの可否は通信で決まるため、聞きに行かせない
        google = mock.patch("src.gui.billing_workers.GoogleAvailableWorker")
        google.start()
        self.addCleanup(google.stop)
        billing = mock.patch("src.services.billing.BillingService")
        billing.start()
        self.addCleanup(billing.stop)

    def _wizard(self, logged_in=False):
        dialog = wizard.TutorialWizard(self.settings, points=_StubPoints(logged_in))
        self.addCleanup(dialog.deleteLater)
        return dialog

    # 4 段あり、行き来できる
    def test_pages_move_back_and_forth(self):
        dialog = self._wizard()
        self.assertEqual(dialog._pages.count(), wizard.PAGE_COUNT)
        self.assertEqual(dialog._pages.currentIndex(), wizard.PAGE_WELCOME)
        self.assertFalse(dialog.back_button.isEnabled())
        dialog._on_next()
        self.assertEqual(dialog._pages.currentIndex(), wizard.PAGE_LOGIN)
        self.assertTrue(dialog.back_button.isEnabled())
        dialog._on_back()
        self.assertEqual(dialog._pages.currentIndex(), wizard.PAGE_WELCOME)

    # 最後の段だけボタンが「測って始める」になる (ver16 resolve2 §9.2)
    def test_last_page_button_text(self):
        dialog = self._wizard()
        first = dialog.next_button.text()
        for _ in range(wizard.PAGE_COUNT - 1):
            dialog._on_next()
        self.assertEqual(dialog._pages.currentIndex(), wizard.PAGE_MEASURE)
        self.assertNotEqual(dialog.next_button.text(), first)

    # 「あとで」でログインを断っても先へ進める (要望「拒否も可能」)
    def test_login_can_be_refused(self):
        dialog = self._wizard()
        dialog._on_next()
        self.assertEqual(dialog._pages.currentIndex(), wizard.PAGE_LOGIN)
        dialog.later_button.click()
        self.assertEqual(dialog._pages.currentIndex(), wizard.PAGE_PATHS)

    # Google は使えると分かるまで出さない (§6.2)
    def test_google_button_hidden_until_available(self):
        dialog = self._wizard()
        self.assertFalse(dialog.google_button.isVisible())
        dialog._on_google_available(True)
        dialog._pages.setCurrentIndex(wizard.PAGE_LOGIN)
        self.assertTrue(dialog._google_available)

    # ログイン済みならログインボタンを出さない
    def test_logged_in_hides_login_buttons(self):
        dialog = self._wizard(logged_in=True)
        self.assertFalse(dialog.twitch_button.isVisible())
        self.assertTrue(dialog.login_state_label.text())

    # 保存先は空なら候補を提示する (作りはしない / Q9)
    def test_paths_suggest_defaults(self):
        dialog = self._wizard()
        videos = os.path.join(os.path.expanduser("~"), "Videos")
        self.assertEqual(dialog.output_row.text(), videos)
        self.assertTrue(dialog.project_row.text().startswith(videos))
        self.assertEqual(dialog.work_row.text(), "")     # 空 = Windows の一時フォルダ
        self.assertFalse(os.path.isdir(dialog.project_row.text()))

    # 現在値があればそれを出す (勝手に書き換えない)
    def test_paths_keep_current_values(self):
        self.settings["general"]["output_directory"] = r"D:\out"
        self.settings["timeline"]["project_dir"] = r"D:\proj"
        self.settings["general"]["work_directory"] = r"D:\work"
        dialog = self._wizard()
        self.assertEqual(dialog.project_row.text(), r"D:\proj")
        self.assertEqual(dialog.output_row.text(), r"D:\out")
        self.assertEqual(dialog.work_row.text(), r"D:\work")

    # 段を出るときに setting.json へ書く (設定画面と同じキー / D1)
    def test_paths_are_saved_on_leaving_the_page(self):
        dialog = self._wizard()
        dialog._pages.setCurrentIndex(wizard.PAGE_PATHS)
        dialog.project_row.edit.setText(r"D:\projects")
        dialog.output_row.edit.setText(r"D:\videos")
        dialog.work_row.edit.setText("")
        dialog._on_next()
        self.save_paths.assert_called_once_with(
            project_dir=r"D:\projects", output_dir=r"D:\videos", work_dir="")
        # 開いている画面が古い値を持たないよう、手元の設定にも入る
        self.assertEqual(self.settings["timeline"]["project_dir"], r"D:\projects")
        self.assertEqual(self.settings["general"]["output_directory"], r"D:\videos")

    # 作れないパスは知らせるが、進行は止めない (§6.3)
    def test_bad_path_warns_but_does_not_block(self):
        dialog = self._wizard()
        dialog._pages.setCurrentIndex(wizard.PAGE_PATHS)
        dialog.project_row.edit.setText("ZZ:/nowhere/projects")
        self.assertTrue(dialog.paths_note.text())
        dialog._on_next()
        self.assertEqual(dialog._pages.currentIndex(), wizard.PAGE_USAGE)
        self.assertTrue(self.save_paths.called)

    # 空のままでも進める (既定へ倒れるだけ / Q10)
    def test_empty_paths_are_allowed(self):
        dialog = self._wizard()
        dialog._pages.setCurrentIndex(wizard.PAGE_PATHS)
        for row in (dialog.project_row, dialog.output_row, dialog.work_row):
            row.edit.setText("")
        dialog._on_next()
        self.save_paths.assert_called_once_with(
            project_dir="", output_dir="", work_dir="")

    # 最後まで見たら、ウィザード完了と予約の章が進行状態へ書かれる (§4.3)
    def test_finish_marks_done_and_arms_deferred(self):
        dialog = self._wizard()
        dialog._pages.setCurrentIndex(wizard.PAGE_MEASURE)
        with mock.patch.object(dialog, "_measure_hardware"):
            dialog._on_next()
        self.assertTrue(dialog.was_completed())
        states = [call[0][0] for call in self.saved.call_args_list]
        self.assertTrue(states[0]["wizard_done"])
        self.assertIn(state.CHAPTER_TIMELINE, states[-1]["pending_chapters"])
        self.assertIn(state.CHAPTER_ARCHIVE_TIMELINE, states[-1]["pending_chapters"])

    # スキップは確認を 1 回出し、「はい」なら以降は自動で出さない (Q7)
    def test_skip_marks_skipped(self):
        dialog = self._wizard()
        with mock.patch.object(QMessageBox, "question",
                               return_value=QMessageBox.Yes) as ask:
            dialog._on_skip()
        self.assertTrue(ask.called)
        self.assertFalse(dialog.was_completed())
        self.assertTrue(self.saved.call_args[0][0]["skipped"])

    # 「いいえ」なら続ける
    def test_skip_cancelled_keeps_the_wizard(self):
        dialog = self._wizard()
        with mock.patch.object(QMessageBox, "question",
                               return_value=QMessageBox.No):
            dialog._on_skip()
        self.assertFalse(self.saved.called)
        self.assertFalse(dialog._finished)

    # × で閉じてもスキップと同じ扱いにする (出しっぱなしにしない)
    def test_reject_marks_skipped(self):
        dialog = self._wizard()
        dialog.reject()
        self.assertFalse(dialog.was_completed())
        self.assertTrue(self.saved.call_args[0][0]["skipped"])

    # 一度見た人には開かない (見た後・スキップ後は出さない)
    def test_start_if_first_run_skips_seen_user(self):
        from src.gui import tutorial
        for flag in ("wizard_done", "skipped"):
            self.settings["tutorial"]["state"] = dict(
                self.settings["tutorial"]["state"], **{flag: True})
            with mock.patch.object(wizard, "open_wizard") as opened:
                started = tutorial.start_if_first_run(self.settings, None)
            self.assertFalse(started, flag)
            self.assertFalse(opened.called, flag)

    # 更新で入った既存利用者にも一度だけ開く (2026-12-14 に Q3 を変更)
    def test_start_if_first_run_opens_for_existing_user(self):
        from src.gui import tutorial
        self.settings["timeline"]["project"]["recent"] = [r"D:\a.timeline.json"]
        opened = mock.Mock()
        opened.return_value.was_completed.return_value = False
        with mock.patch.object(wizard, "open_wizard", opened):
            started = tutorial.start_if_first_run(self.settings, None)
        self.assertTrue(started)
        self.assertTrue(opened.called)

    # 初回なら開き、最後まで見たら章の案内へ繋ぐ
    def test_start_if_first_run_opens_and_chains(self):
        from src.gui import tutorial
        opened = mock.Mock()
        opened.return_value.was_completed.return_value = True
        with mock.patch.object(wizard, "open_wizard", opened), \
                mock.patch.object(tutorial, "start_auto_chapters") as chain:
            started = tutorial.start_if_first_run(self.settings, None)
        self.assertTrue(started)
        self.assertTrue(opened.called)
        self.assertTrue(chain.called)

    # ===== W5 PC性能判定 (docs/request/ver16/resolve2.md §9) =====

    # W5 では「スキップ」を出さず「あとで測る」を出す (§9.2)
    def test_measure_page_swaps_skip_button(self):
        dialog = self._wizard()
        # 窓を開いていないため isVisible() は常に False。隠されたかどうかで見る
        dialog._pages.setCurrentIndex(wizard.PAGE_USAGE)
        dialog._apply_page()
        self.assertFalse(dialog.skip_button.isHidden())
        self.assertTrue(dialog.measure_later_button.isHidden())
        dialog._pages.setCurrentIndex(wizard.PAGE_MEASURE)
        dialog._apply_page()
        self.assertTrue(dialog.skip_button.isHidden())
        self.assertFalse(dialog.measure_later_button.isHidden())

    # 「測って始める」で判定を走らせ、そのまま終える
    def test_measure_then_finish(self):
        dialog = self._wizard()
        dialog._pages.setCurrentIndex(wizard.PAGE_MEASURE)
        with mock.patch.object(dialog, "_measure_hardware") as measure:
            dialog._on_next()
        self.assertTrue(measure.called)
        self.assertTrue(dialog.was_completed())

    # 「あとで測る」は測らずに終える。**スキップ扱いにはしない** (§9.2)
    def test_measure_later_finishes_without_measuring(self):
        dialog = self._wizard()
        dialog._pages.setCurrentIndex(wizard.PAGE_MEASURE)
        dialog._apply_page()
        with mock.patch.object(dialog, "_measure_hardware") as measure:
            dialog.measure_later_button.click()
        self.assertFalse(measure.called)
        self.assertTrue(dialog.was_completed())
        self.assertTrue(self.saved.call_args_list[0][0][0]["wizard_done"])
        self.assertFalse(self.saved.call_args_list[0][0][0]["skipped"])

    # 判定が例外で終わってもウィザードは閉じられる (書き出しは CPU で続く)
    def test_measure_failure_does_not_block(self):
        dialog = self._wizard()
        dialog._pages.setCurrentIndex(wizard.PAGE_MEASURE)
        with mock.patch("src.gui.hwaccel_probe_dialog.run_probe",
                        side_effect=OSError("ffmpeg が無い")):
            dialog._on_next()
        self.assertTrue(dialog.was_completed())

    # 測った結果は 1 行で伝える (中止のときは何も出さない / §9.3)
    def test_measure_reports_result(self):
        dialog = self._wizard()
        dialog._pages.setCurrentIndex(wizard.PAGE_MEASURE)
        probe = {"encoder": "h264_qsv", "measured": True, "gpu_ms": 1, "cpu_ms": 2}
        with mock.patch("src.gui.hwaccel_probe_dialog.run_probe",
                        return_value=(probe, False)), \
                mock.patch("src.gui.hwaccel_probe_dialog.show_result_message") as told:
            dialog._on_next()
        told.assert_called_once()
        self.assertEqual(told.call_args[0][1], probe)
        self.assertFalse(told.call_args[0][2])

    # スキップで降りたら章の案内へは繋がない (§1.3)
    def test_skipped_wizard_does_not_chain(self):
        from src.gui import tutorial
        opened = mock.Mock()
        opened.return_value.was_completed.return_value = False
        with mock.patch.object(wizard, "open_wizard", opened), \
                mock.patch.object(tutorial, "start_auto_chapters") as chain:
            tutorial.start_if_first_run(self.settings, None)
        self.assertFalse(chain.called)


if __name__ == "__main__":
    unittest.main()
