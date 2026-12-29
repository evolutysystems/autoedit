# 「PC性能判定」の画面 (docs/request/ver16/resolve2.md §3・§4・§9.3) の単体テスト
# 実行: python -m unittest discover -s tests
#
# オフスクリーンの Qt で実際に部品を作って確かめる。重点:
#   ・結果の 2 行が状態ごとに出し分かれること (§3.1)
#   ・「GPU で書き出す」の 3 択が設定値と行き来すること (Q4)
#   ・判定の結果は「保存」ボタンと独立に書かれること (§4)
#   ・中止・失敗で結果が書かれないこと
# 実 FFmpeg は呼ばない (measure_hardware_encode を差し替える)。
import copy
import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.settings import settings_window as sw
from src.utils import hwaccel

try:
    from PySide6.QtWidgets import QApplication
    _QT_AVAILABLE = True
except Exception:  # noqa: BLE001 (PySide6 が無い環境ではスキップする)
    _QT_AVAILABLE = False

if _QT_AVAILABLE:
    from src.gui import hwaccel_probe_dialog


def _probe(**overrides):
    probe = {"fingerprint": "fp", "encoder": "h264_qsv",
             "checked_at": "2026-12-27T14:47:00", "failures": 0,
             "measured": True, "gpu_ms": 1800, "cpu_ms": 5400}
    probe.update(overrides)
    return probe


# 結果の 2 行目 (Qt を使わない純関数 / §3.1)
class ProbeResultTextTest(unittest.TestCase):

    # 速さまで測って GPU が勝った
    def test_gpu_wins(self):
        text = sw._probe_result_text(_probe())
        self.assertIn("h264_qsv", text)
        self.assertIn("GPU を使います", text)

    # 速さまで測って CPU が勝った (cpu_ms が残っているので区別できる)
    def test_cpu_wins(self):
        text = sw._probe_result_text(_probe(encoder="", gpu_ms=5400, cpu_ms=1800))
        self.assertIn("CPU", text)
        self.assertIn("CPU のほうが速く", text)

    # 可否が全滅 (速さは測るまでもない)
    def test_no_encoder(self):
        text = sw._probe_result_text(
            _probe(encoder="", gpu_ms=0, cpu_ms=0))
        self.assertIn("見つかりませんでした", text)

    # 自動判定だけを通った (可否は見たが速さは測っていない)
    def test_not_measured(self):
        text = sw._probe_result_text(_probe(measured=False, gpu_ms=0, cpu_ms=0))
        self.assertIn("h264_qsv", text)
        self.assertIn("速さはまだ測っていません", text)

    # 実ジョブで 2 回失敗して CPU 固定になった
    def test_failure_pinned_to_cpu(self):
        text = sw._probe_result_text(_probe(failures=hwaccel.FAILURE_LIMIT))
        self.assertIn("2 回失敗", text)


@unittest.skipUnless(_QT_AVAILABLE, "PySide6 が無い環境ではスキップ")
class SettingsHardwareBlockTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _window(self, ffmpeg_overrides=None):
        settings = copy.deepcopy(sw.DEFAULT_SETTINGS)
        settings["ffmpeg"] = copy.deepcopy(settings["ffmpeg"])
        settings["ffmpeg"].update(ffmpeg_overrides or {})
        # 追加フォントは Qt へ登録しない (test_settings_migration と同じ理由)。
        # **書き込みは必ず止める**。load_settings() は新しいキーを見つけると
        # その場で保存し直すため、止めないと開発端末の setting.json を
        # ここで作った設定で上書きしてしまう。
        with mock.patch.object(sw, "register_fonts_in_dir"), \
                mock.patch.object(sw, "_write_settings_file"), \
                mock.patch.object(sw, "_read_settings_file", return_value=settings):
            window = sw.SettingsWindow()
        self.addCleanup(window.close)
        return window

    # 判定前は「未判定」と、押せばよいことだけを出す
    def test_unmeasured_state(self):
        window = self._window({"hardware_probe": {
            "fingerprint": "", "encoder": "", "checked_at": "", "failures": 0,
            "measured": False, "gpu_ms": 0, "cpu_ms": 0}})
        self.assertIn("未判定", window.hardware_device_note.text())
        self.assertIn("PC性能判定を実行", window.hardware_result_note.text())
        self.assertEqual(window.hardware_checked_at.text(), "")

    # 判定後は GPU 名と採った側を出す
    def test_measured_state(self):
        with mock.patch.object(sw.hwaccel, "video_adapters",
                               return_value=[("Intel(R) Graphics", "32.0")]):
            window = self._window({"hardware_probe": _probe()})
        self.assertIn("Intel(R) Graphics / 32.0", window.hardware_device_note.text())
        self.assertIn("h264_qsv", window.hardware_result_note.text())
        self.assertIn("2026-12-27 14:47:00", window.hardware_checked_at.text())

    # 画面アダプタを読めなくても断り書きを出して続ける
    def test_adapters_unreadable(self):
        with mock.patch.object(sw.hwaccel, "video_adapters", side_effect=OSError):
            window = self._window({"hardware_probe": _probe()})
        self.assertIn("読み取れませんでした", window.hardware_device_note.text())

    # 3 択: auto / off / 直接指定 を読み書きできる (Q4)
    def test_mode_round_trip(self):
        window = self._window()
        self.assertTrue(window.hardware_auto_radio.isChecked())
        self.assertFalse(window.hardware_encoder_combo.isEnabled())
        self.assertEqual(
            window._collect_settings()["ffmpeg"]["hardware_encode"], "auto")

        window.hardware_off_radio.setChecked(True)
        self.assertEqual(
            window._collect_settings()["ffmpeg"]["hardware_encode"], "off")

        window.hardware_fixed_radio.setChecked(True)
        self.assertTrue(window.hardware_encoder_combo.isEnabled())
        window._set_combo_data(window.hardware_encoder_combo, "h264_nvenc")
        self.assertEqual(
            window._collect_settings()["ffmpeg"]["hardware_encode"], "h264_nvenc")

    # 直接指定で読み込むと「指定する」が選ばれる
    def test_fixed_mode_is_restored(self):
        window = self._window({"hardware_encode": "h264_amf"})
        self.assertTrue(window.hardware_fixed_radio.isChecked())
        self.assertEqual(window.hardware_encoder_combo.currentData(), "h264_amf")

    # 表に無いエンコーダ名を手で書いてあっても選べる (値を壊さない)
    def test_unknown_encoder_is_kept(self):
        window = self._window({"hardware_encode": "h264_vaapi"})
        self.assertTrue(window.hardware_fixed_radio.isChecked())
        self.assertEqual(
            window._collect_settings()["ffmpeg"]["hardware_encode"], "h264_vaapi")

    # 画面は hardware_probe を書かない (判定の出口が別に持つ / §2.4)
    def test_collect_does_not_touch_probe(self):
        window = self._window({"hardware_probe": _probe()})
        collected = window._collect_settings()["ffmpeg"]
        self.assertEqual(collected["hardware_probe"], _probe())

    # 判定を押すと結果行が書き換わる (保存は measure_hardware_encode 側)
    def test_probe_button_updates_notes(self):
        window = self._window()
        result = _probe(encoder="h264_nvenc")
        with mock.patch.object(hwaccel_probe_dialog, "run_probe",
                               return_value=(result, False)) as run:
            window._run_hardware_probe()
        run.assert_called_once()
        self.assertIs(run.call_args[0][1], window._loaded_settings["ffmpeg"])
        self.assertIn("h264_nvenc", window.hardware_result_note.text())
        self.assertTrue(window.hardware_probe_button.isEnabled())

    # 中止したら何も書かない (未判定のまま)
    def test_cancel_keeps_unmeasured(self):
        window = self._window()
        with mock.patch.object(hwaccel_probe_dialog, "run_probe",
                               return_value=(None, True)):
            window._run_hardware_probe()
        self.assertIn("未判定", window.hardware_device_note.text())

    # 失敗は結果行で伝える (画面は壊さない / §4)
    def test_failure_is_shown_in_the_note(self):
        window = self._window()
        with mock.patch.object(hwaccel_probe_dialog, "run_probe",
                               return_value=(None, False)):
            window._run_hardware_probe()
        self.assertIn("判定できませんでした", window.hardware_result_note.text())
        self.assertTrue(window.hardware_probe_button.isEnabled())


@unittest.skipUnless(_QT_AVAILABLE, "PySide6 が無い環境ではスキップ")
class ProbeDialogTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    # ワーカーは測定を呼び、結果をそのまま渡す
    def test_worker_reports_result(self):
        result = _probe()
        seen = []
        worker = hwaccel_probe_dialog.ProbeWorker({"hardware_encode": "auto"})
        worker.done.connect(seen.append)
        with mock.patch.object(hwaccel_probe_dialog.ffmpeg_runner,
                               "measure_hardware_encode", return_value=result):
            worker.run()                      # スレッドは起こさず中身だけ走らせる
        self.assertEqual(seen, [result])

    # 中止を申し込むと cancel_cb が True を返すようになる
    def test_worker_cancel(self):
        worker = hwaccel_probe_dialog.ProbeWorker({})
        captured = {}

        def _measure(_settings, progress_cb=None, cancel_cb=None):
            captured["cancel_cb"] = cancel_cb
            progress_cb(hwaccel.STEP_GPU, 2, 4)
            return None

        steps = []
        worker.step.connect(lambda *args: steps.append(args))
        with mock.patch.object(hwaccel_probe_dialog.ffmpeg_runner,
                               "measure_hardware_encode", _measure):
            worker.run()
        self.assertFalse(captured["cancel_cb"]())
        worker.cancel()
        self.assertTrue(captured["cancel_cb"]())
        self.assertTrue(worker.was_cancelled())
        self.assertEqual(steps, [(hwaccel.STEP_GPU, 2, 4)])

    # 段階の文言を 4 つとも持っている (hwaccel 側と数が合うこと)
    def test_step_labels_cover_all_steps(self):
        for step in hwaccel.MEASURE_STEPS:
            self.assertIn(step, hwaccel_probe_dialog._STEP_LABELS)

    # 結果の知らせは 1 行。倍率は出さない (Q2)
    def test_result_message(self):
        with mock.patch.object(hwaccel_probe_dialog.QMessageBox,
                               "information") as told:
            hwaccel_probe_dialog.show_result_message(None, _probe())
            text = told.call_args[0][2]
        self.assertIn("GPU のほうが速く", text)
        self.assertNotIn("1800", text)
        self.assertNotIn("倍", text)

    # 中止のときは何も出さない
    def test_cancel_is_silent(self):
        with mock.patch.object(hwaccel_probe_dialog.QMessageBox,
                               "information") as told:
            hwaccel_probe_dialog.show_result_message(None, None, cancelled=True)
        told.assert_not_called()

    # 測れなかったときは「測れませんでした」と伝える
    def test_failure_message(self):
        with mock.patch.object(hwaccel_probe_dialog.QMessageBox,
                               "information") as told:
            hwaccel_probe_dialog.show_result_message(None, None)
            text = told.call_args[0][2]
        self.assertIn("測れませんでした", text)


if __name__ == "__main__":
    unittest.main()
