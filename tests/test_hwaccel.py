# GPU (ハードウェアエンコード) の判定とオプション読み替えの単体テスト
# 実行: python -m unittest discover -s tests
#
# 重点 (docs/request/ver16/resolve.md §12):
#   ・候補の並びが GPU のベンダーで決まること
#   ・判定は最初に成功した候補を採り、残りを試さないこと
#   ・指紋が変わったら測り直すこと
#   ・品質の読み替えで -crf が出ないこと (libx264 専用のため / §3.1)
#   ・CPU のときは**従来と完全に同一のオプション列**を返すこと (切り戻し経路)
#   ・GPU で落ちたら CPU で 1 回やり直し、2 回で CPU 固定になること (§5)
import copy
import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.exceptions import FFmpegError
from src.modules import ffmpeg_runner
from src.utils import hwaccel

# 判定済み (h264_qsv が使える) の ffmpeg 設定
_QSV_PROBE = {
    "fingerprint": "fp", "encoder": "h264_qsv", "checked_at": "", "failures": 0,
}


def _ffmpeg_cfg(**overrides):
    cfg = {
        "video_codec": "libx264",
        "audio_codec": "aac",
        "preset": "medium",
        "crf": 20,
        "audio_bitrate": "256k",
        "intermediate_preset": "",
        "intermediate_crf": "",
        "hardware_encode": "auto",
        "hardware_scope": "all",
        "hardware_probe": copy.deepcopy(_QSV_PROBE),
        "hardware_quality": {
            "h264_qsv": {
                "quality_opt": "-global_quality", "quality": 20,
                "intermediate_quality": 18, "preset": "medium", "extra": [],
            },
            "h264_nvenc": {
                "quality_opt": "-cq", "quality": 23,
                "intermediate_quality": 20, "preset": "p4", "extra": ["-rc", "vbr"],
            },
        },
    }
    cfg.update(overrides)
    return cfg


class CandidateTest(unittest.TestCase):

    # ベンダーごとに試す順が決まる
    def test_vendor_order(self):
        self.assertEqual(hwaccel.candidates_for([("Intel(R) Graphics", "32.0")]),
                         ["h264_qsv"])
        self.assertEqual(hwaccel.candidates_for([("NVIDIA GeForce RTX 4070", "551.1")]),
                         ["h264_nvenc"])
        self.assertEqual(hwaccel.candidates_for([("AMD Radeon RX 7800 XT", "24.1")]),
                         ["h264_amf"])

    # 判別できないときは全部試す
    def test_unknown_tries_all(self):
        self.assertEqual(hwaccel.candidates_for([("Microsoft Basic Display", "10.0")]),
                         ["h264_qsv", "h264_nvenc", "h264_amf"])
        self.assertEqual(hwaccel.candidates_for([]),
                         ["h264_qsv", "h264_nvenc", "h264_amf"])

    # 2 枚積んでいる PC では両方の候補が並ぶ (重複はしない)
    def test_multiple_adapters(self):
        adapters = [("Intel(R) Graphics", "32.0"), ("NVIDIA GeForce RTX 4070", "551.1")]
        self.assertEqual(hwaccel.candidates_for(adapters), ["h264_qsv", "h264_nvenc"])

    # h264_mf は候補に入れない (ver16 Q4)
    def test_media_foundation_is_not_a_candidate(self):
        for adapters in ([], [("Intel(R) Graphics", "32.0")]):
            self.assertNotIn("h264_mf", hwaccel.candidates_for(adapters))


class ProbeTest(unittest.TestCase):

    # 最初に成功した候補を採り、残りは試さない
    def test_first_success_wins(self):
        tried = []

        def fake(_exe, encoder, _options):
            tried.append(encoder)
            return encoder == "h264_nvenc", ""

        result = hwaccel.probe("ffmpeg", [], "1.8.7", prober=fake)
        self.assertEqual(result["encoder"], "h264_nvenc")
        self.assertEqual(tried, ["h264_qsv", "h264_nvenc"])
        self.assertEqual(result["failures"], 0)

    # 全部失敗したら CPU (encoder が空)
    def test_all_failed_means_cpu(self):
        result = hwaccel.probe("ffmpeg", [], "1.8.7",
                               prober=lambda *_a: (False, "no device"))
        self.assertEqual(result["encoder"], "")

    # 判定に渡す品質オプションは読み替え済みのものを使う (品質指定ごと確かめる)
    def test_quality_options_are_probed(self):
        seen = {}

        def fake(_exe, encoder, options):
            seen[encoder] = list(options)
            return encoder == "h264_qsv", ""

        hwaccel.probe("ffmpeg", [("Intel(R) Graphics", "32.0")], "1.8.7",
                      quality_resolver=lambda name: ["-global_quality", "20"],
                      prober=fake)
        self.assertEqual(seen["h264_qsv"], ["-global_quality", "20"])


class FingerprintTest(unittest.TestCase):

    # GPU 名・ドライバ版・アプリ版のどれが変わっても別の指紋になる
    def test_changes_with_each_part(self):
        base = hwaccel.fingerprint([("Intel(R) Graphics", "32.0")], "ffmpeg.exe", "1.8.7")
        self.assertNotEqual(base, hwaccel.fingerprint(
            [("Intel(R) Arc", "32.0")], "ffmpeg.exe", "1.8.7"))
        self.assertNotEqual(base, hwaccel.fingerprint(
            [("Intel(R) Graphics", "32.1")], "ffmpeg.exe", "1.8.7"))
        self.assertNotEqual(base, hwaccel.fingerprint(
            [("Intel(R) Graphics", "32.0")], "ffmpeg.exe", "1.8.8"))
        self.assertEqual(base, hwaccel.fingerprint(
            [("Intel(R) Graphics", "32.0")], "ffmpeg.exe", "1.8.7"))

    # 指紋が一致していれば覚えてある結果を使い回す
    def test_valid_when_fingerprint_matches(self):
        adapters = [("Intel(R) Graphics", "32.0")]
        probe = {
            "fingerprint": hwaccel.fingerprint(adapters, "ffmpeg.exe", "1.8.7"),
            "encoder": "h264_qsv", "failures": 0,
        }
        self.assertTrue(hwaccel.is_probe_valid(probe, adapters, "ffmpeg.exe", "1.8.7"))
        self.assertFalse(hwaccel.is_probe_valid(probe, adapters, "ffmpeg.exe", "1.8.8"))

    # 失敗が上限に達していたら測り直す
    def test_invalid_after_failures(self):
        adapters = []
        probe = {
            "fingerprint": hwaccel.fingerprint(adapters, "ffmpeg.exe", "1.8.7"),
            "encoder": "h264_qsv", "failures": hwaccel.FAILURE_LIMIT,
        }
        self.assertFalse(hwaccel.is_probe_valid(probe, adapters, "ffmpeg.exe", "1.8.7"))


class EncodeOptionTest(unittest.TestCase):

    # CPU のときは従来と完全に同一の列 (切り戻し経路)
    def test_cpu_options_are_unchanged(self):
        cfg = _ffmpeg_cfg(hardware_encode="off")
        self.assertEqual(
            ffmpeg_runner.build_encode_options(cfg),
            ["-c:v", "libx264", "-preset", "medium", "-crf", "20",
             "-c:a", "aac", "-b:a", "256k"])

    # 判定結果が無ければ (まだ測っていない) CPU のまま
    def test_without_probe_is_cpu(self):
        cfg = _ffmpeg_cfg(hardware_probe={"fingerprint": "", "encoder": "", "failures": 0})
        self.assertIn("libx264", ffmpeg_runner.build_encode_options(cfg))

    # GPU のときは -crf を出さず、読み替えたオプションを出す (§3.1)
    def test_hardware_options(self):
        options = ffmpeg_runner.build_encode_options(_ffmpeg_cfg())
        self.assertEqual(
            options,
            ["-c:v", "h264_qsv", "-preset", "medium", "-global_quality", "20",
             "-c:a", "aac", "-b:a", "256k"])
        self.assertNotIn("-crf", options)

    # 中間ファイルは中間用の品質値を使う (最終より締める / §3.3)
    def test_intermediate_uses_its_own_quality(self):
        options = ffmpeg_runner.build_intermediate_encode_options(_ffmpeg_cfg(), "pcm_s16le")
        self.assertEqual(
            options,
            ["-c:v", "h264_qsv", "-preset", "medium", "-global_quality", "18",
             "-c:a", "pcm_s16le"])

    # extra (レート制御) は常に付く
    def test_extra_options(self):
        cfg = _ffmpeg_cfg(hardware_probe=dict(_QSV_PROBE, encoder="h264_nvenc"))
        self.assertEqual(
            ffmpeg_runner.build_encode_options(cfg),
            ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "23", "-rc", "vbr",
             "-c:a", "aac", "-b:a", "256k"])

    # hardware_scope で中間だけ / 最終だけに絞れる
    def test_scope(self):
        cfg = _ffmpeg_cfg(hardware_scope="intermediate_only")
        self.assertIn("libx264", ffmpeg_runner.build_encode_options(cfg))
        self.assertIn(
            "h264_qsv",
            ffmpeg_runner.build_intermediate_encode_options(cfg, "pcm_s16le"))
        cfg = _ffmpeg_cfg(hardware_scope="final_only")
        self.assertIn("h264_qsv", ffmpeg_runner.build_encode_options(cfg))
        self.assertIn(
            "libx264",
            ffmpeg_runner.build_intermediate_encode_options(cfg, "pcm_s16le"))

    # エンコーダ名を直接指定できる (切り分け用)。判定結果より優先する
    def test_explicit_encoder(self):
        cfg = _ffmpeg_cfg(hardware_encode="h264_nvenc")
        self.assertIn("h264_nvenc", ffmpeg_runner.build_encode_options(cfg))

    # 品質の読み替え表に無いエンコーダは使わない (画質指定が効かないため)
    def test_unknown_encoder_falls_back_to_cpu(self):
        cfg = _ffmpeg_cfg(hardware_encode="h264_unknown")
        self.assertIn("libx264", ffmpeg_runner.build_encode_options(cfg))

    # 失敗が上限に達していたら CPU
    def test_failure_limit_means_cpu(self):
        cfg = _ffmpeg_cfg(
            hardware_probe=dict(_QSV_PROBE, failures=hwaccel.FAILURE_LIMIT))
        self.assertIn("libx264", ffmpeg_runner.build_encode_options(cfg))


class AbsentKeyTest(unittest.TestCase):

    # hardware_encode キーを持たない設定では GPU を使わない (§4)。
    # ffmpeg 設定を部分的にしか持たない呼び出しで、勝手に判定が走らないようにする。
    def test_absent_key_is_off(self):
        cfg = {"video_codec": "libx264", "audio_codec": "aac",
               "preset": "medium", "crf": 20}
        self.assertEqual(ffmpeg_runner.hardware_encoder(cfg), "")
        self.assertEqual(
            ffmpeg_runner.build_encode_options(cfg),
            ["-c:v", "libx264", "-preset", "medium", "-crf", "20", "-c:a", "aac"])

    # キーが無ければ判定 (ffmpeg の起動と setting.json への書き込み) も起こさない
    def test_absent_key_does_not_probe(self):
        with mock.patch.object(hwaccel, "probe") as probe, \
                mock.patch.object(ffmpeg_runner, "_save_hardware_probe") as saved:
            self.assertEqual(ffmpeg_runner.prepare_hardware_encode({"crf": 20}), "")
        self.assertFalse(probe.called)
        self.assertFalse(saved.called)


class FallbackTest(unittest.TestCase):

    def _command(self, cfg, intermediate=False, audio_codec=None):
        if intermediate:
            options = ffmpeg_runner.build_intermediate_encode_options(cfg, audio_codec)
        else:
            options = ffmpeg_runner.build_encode_options(cfg)
        return ["ffmpeg", "-y", "-i", "in.mp4", *options, "out.mp4"]

    # GPU のコマンドを CPU のコマンドへ差し替える
    def test_cpu_fallback_command(self):
        cfg = _ffmpeg_cfg()
        retry = ffmpeg_runner.cpu_fallback_command(self._command(cfg), cfg)
        self.assertEqual(
            retry,
            ["ffmpeg", "-y", "-i", "in.mp4",
             "-c:v", "libx264", "-preset", "medium", "-crf", "20",
             "-c:a", "aac", "-b:a", "256k", "out.mp4"])

    # 中間ファイルのコマンドは中間用の CPU 設定へ戻す
    def test_cpu_fallback_for_intermediate(self):
        cfg = _ffmpeg_cfg(intermediate_crf="23")
        command = self._command(cfg, intermediate=True, audio_codec="pcm_s16le")
        retry = ffmpeg_runner.cpu_fallback_command(command, cfg, "pcm_s16le")
        self.assertIn("-crf", retry)
        self.assertEqual(retry[retry.index("-crf") + 1], "23")
        self.assertNotIn("h264_qsv", retry)

    # GPU を使っていないコマンドはやり直さない
    def test_no_fallback_for_cpu_command(self):
        cfg = _ffmpeg_cfg(hardware_encode="off")
        self.assertIsNone(
            ffmpeg_runner.cpu_fallback_command(self._command(cfg), cfg))

    # 1 回目の失敗で CPU でやり直し、失敗回数が増える
    def test_execute_retries_once(self):
        cfg = _ffmpeg_cfg()
        command = self._command(cfg)
        calls = []

        def fake(cmd, **_kwargs):
            calls.append(list(cmd))
            if len(calls) == 1:
                return 1, "qsv error"
            return 0, ""

        with mock.patch.object(ffmpeg_runner, "run_ffmpeg_progress", fake), \
                mock.patch.object(ffmpeg_runner, "_save_hardware_probe"):
            ffmpeg_runner.execute(command, ffmpeg_settings=cfg)
        self.assertEqual(len(calls), 2)
        self.assertIn("h264_qsv", calls[0])
        self.assertIn("libx264", calls[1])
        self.assertEqual(cfg["hardware_probe"]["failures"], 1)

    # 設定を渡さなければ従来どおり 1 回で諦める
    def test_execute_without_settings_does_not_retry(self):
        calls = []

        def fake(cmd, **_kwargs):
            calls.append(list(cmd))
            return 1, "error"

        with mock.patch.object(ffmpeg_runner, "run_ffmpeg_progress", fake):
            with self.assertRaises(FFmpegError):
                ffmpeg_runner.execute(["ffmpeg", "out.mp4"])
        self.assertEqual(len(calls), 1)

    # 2 回失敗したら以後は CPU で動く
    def test_second_failure_disables_hardware(self):
        cfg = _ffmpeg_cfg(hardware_probe=dict(_QSV_PROBE, failures=1))
        with mock.patch.object(ffmpeg_runner, "_save_hardware_probe"):
            ffmpeg_runner.note_hardware_failure(cfg)
        self.assertEqual(cfg["hardware_probe"]["encoder"], "")
        self.assertIn("libx264", ffmpeg_runner.build_encode_options(cfg))


class PrepareTest(unittest.TestCase):

    # off のときは測りに行かない
    def test_off_does_not_probe(self):
        cfg = _ffmpeg_cfg(hardware_encode="off")
        with mock.patch.object(hwaccel, "probe") as probe:
            self.assertEqual(ffmpeg_runner.prepare_hardware_encode(cfg), "")
        self.assertFalse(probe.called)

    # 覚えてある結果が使えるなら測り直さない
    def test_valid_probe_is_reused(self):
        adapters = [("Intel(R) Graphics", "32.0")]
        cfg = _ffmpeg_cfg()
        with mock.patch.object(hwaccel, "video_adapters", return_value=adapters), \
                mock.patch.object(ffmpeg_runner, "get_ffmpeg_exe", return_value="ffmpeg"), \
                mock.patch.object(ffmpeg_runner, "_app_version", return_value="1.8.7"), \
                mock.patch.object(hwaccel, "is_probe_valid", return_value=True), \
                mock.patch.object(hwaccel, "probe") as probe:
            self.assertEqual(ffmpeg_runner.prepare_hardware_encode(cfg), "h264_qsv")
        self.assertFalse(probe.called)

    # 指紋が合わなければ測り直し、結果を設定へ書き戻して保存する
    def test_probe_result_is_stored(self):
        cfg = _ffmpeg_cfg(hardware_probe={"fingerprint": "", "encoder": "", "failures": 0})
        result = {"fingerprint": "new", "encoder": "h264_qsv",
                  "checked_at": "", "failures": 0}
        with mock.patch.object(hwaccel, "video_adapters", return_value=[]), \
                mock.patch.object(ffmpeg_runner, "get_ffmpeg_exe", return_value="ffmpeg"), \
                mock.patch.object(hwaccel, "probe", return_value=result), \
                mock.patch.object(ffmpeg_runner, "_save_hardware_probe") as saved:
            self.assertEqual(ffmpeg_runner.prepare_hardware_encode(cfg), "h264_qsv")
        self.assertEqual(cfg["hardware_probe"], result)
        self.assertTrue(saved.called)

    # 判定が例外で落ちても書き出しは続けられる (CPU)
    def test_probe_error_is_swallowed(self):
        cfg = _ffmpeg_cfg(hardware_probe={"fingerprint": "", "encoder": "", "failures": 0})
        with mock.patch.object(hwaccel, "video_adapters", return_value=[]), \
                mock.patch.object(ffmpeg_runner, "get_ffmpeg_exe", return_value="ffmpeg"), \
                mock.patch.object(hwaccel, "probe", side_effect=OSError("boom")):
            self.assertEqual(ffmpeg_runner.prepare_hardware_encode(cfg), "")


if __name__ == "__main__":
    unittest.main()
