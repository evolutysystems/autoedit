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
        "hardware_measure": {                        # 速さの実測の条件 (resolve2 §1.3)
            "size": "1920x1080", "rate": 60,
            "duration_sec": 10, "timeout_sec": 180,
        },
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
    #
    # 落ちた候補は 2 回試す (稀な不調と本当に使えない環境を 1 回では見分けられない /
    # resolve2 §1.5)。成功した候補を 2 回試すことはない。
    def test_first_success_wins(self):
        tried = []

        def fake(_exe, encoder, _options):
            tried.append(encoder)
            return encoder == "h264_nvenc", ""

        result = hwaccel.probe("ffmpeg", [], "1.8.7", prober=fake)
        self.assertEqual(result["encoder"], "h264_nvenc")
        self.assertEqual(tried, ["h264_qsv", "h264_qsv", "h264_nvenc"])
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


# 書き出しログへ「実際に使ったエンコーダ」が載ること (§10)
#
# telemetry.export_finished は codec を渡されないと ffmpeg.video_codec
# (= libx264 固定) へ落とすため、GPU で書き出しても CPU と見分けが付かなかった。
# 配布テストの回収はこのログが頼りなので、3 つの書き出し経路すべてで確かめる。
class ExportCodecTest(unittest.TestCase):

    # _log_export が telemetry へ渡した codec を返す
    def _codec_of(self, module, call):
        captured = {}

        def _capture(*args, **kwargs):
            captured.update(kwargs)

        with mock.patch.object(module.telemetry, "export_finished", _capture), \
                mock.patch.object(module.telemetry, "report_error"):
            call()
        return captured.get("codec")

    # アーカイブ切り抜き: 判定済みなら h264_qsv が載る
    def test_clip_writer_reports_encoder(self):
        from src.archive import clip_writer

        settings = {"ffmpeg": _ffmpeg_cfg()}
        codec = self._codec_of(
            clip_writer,
            lambda: clip_writer._log_export("p1", settings, 0.0, True))
        self.assertEqual(codec, "h264_qsv")

    # 再開からの出力
    def test_project_resume_reports_encoder(self):
        from src.archive import project_resume

        settings = {"ffmpeg": _ffmpeg_cfg()}
        codec = self._codec_of(
            project_resume,
            lambda: project_resume._log_export("p1", settings, 0.0, True))
        self.assertEqual(codec, "h264_qsv")

    # 1 本編集のパイプライン
    def test_pipeline_runner_reports_encoder(self):
        from src.pipeline import pipeline_runner

        settings = {"ffmpeg": _ffmpeg_cfg()}
        context = mock.Mock(project_id="p1", output_profile=None)
        codec = self._codec_of(
            pipeline_runner,
            lambda: pipeline_runner._log_export(context, settings, 0.0, True))
        self.assertEqual(codec, "h264_qsv")

    # CPU のままなら "" を渡し、telemetry 側が video_codec へ落とす
    def test_cpu_reports_empty(self):
        from src.archive import clip_writer

        settings = {"ffmpeg": _ffmpeg_cfg(hardware_encode="off")}
        codec = self._codec_of(
            clip_writer,
            lambda: clip_writer._log_export("p1", settings, 0.0, True))
        self.assertEqual(codec, "")


# ------------------------------------------------------------------
# 速さの実測 (docs/request/ver16/resolve2.md §1 / §10 / S1)
#
# 重点:
#   ・CPU と GPU のどちらが速いかで採否が決まること (Q1)
#   ・CPU 側は GPU の所要を超えた時点で打ち切ること (§1.1 の段階 3)
#   ・プロセス初期化を差し引いていること (§1.2。短い素材では初期化が支配的なため)
#   ・中止したら結果を書かないこと (§4)
#   ・稀な不調で「GPU が使えない」と誤判定しないこと (再試行 / §1.5)
# GPU もネットワークも使わない。FFmpeg の実行は差し替えて所要だけを与える。
# ------------------------------------------------------------------

# FFmpeg の実行を差し替える。渡した (状態, 所要 ms) を順に返し、コマンドを控える
class _FakeRunner:

    def __init__(self, *results):
        self.results = list(results)
        self.commands = []
        self.limits = []

    def __call__(self, command, timeout_sec, limit_ms=None, cancel_cb=None):
        self.commands.append(list(command))
        self.limits.append(limit_ms)
        status, elapsed_ms = self.results.pop(0)
        if cancel_cb is not None and cancel_cb():
            return hwaccel.STATUS_CANCELLED, elapsed_ms, ""
        return status, float(elapsed_ms), ""


class MeasureTest(unittest.TestCase):

    # 初期化 (6 フレーム) の所要を本番から差し引く (§1.2)
    def test_initialisation_is_subtracted(self):
        runner = _FakeRunner((hwaccel.STATUS_OK, 700), (hwaccel.STATUS_OK, 2700))
        status, effective_ms, init_ms = hwaccel.measure(
            "ffmpeg.exe", "h264_qsv", ["-global_quality", "20"], runner=runner)
        self.assertEqual(status, hwaccel.STATUS_OK)
        self.assertAlmostEqual(init_ms, 700.0)
        self.assertAlmostEqual(effective_ms, 2000.0)     # 2700 − 700

    # 測るのは出力設定と同じ寸法・フレームレートの testsrc2 (Q7 = (a) 直接流す)
    def test_measure_material(self):
        runner = _FakeRunner((hwaccel.STATUS_OK, 10), (hwaccel.STATUS_OK, 20))
        hwaccel.measure("ffmpeg.exe", "h264_qsv", runner=runner)
        probe_command, main_command = runner.commands
        self.assertIn("color=c=black:s=640x360:r=30:d=0.2", probe_command)
        self.assertIn("testsrc2=s=%s:r=%d:d=%s"
                      % (hwaccel.MEASURE_SIZE, hwaccel.MEASURE_RATE,
                         hwaccel.MEASURE_DURATION_SEC), main_command)
        self.assertEqual(main_command[-2:], ["null", "-"])   # 捨て出力 (ディスクを汚さない)

    # 打ち切りの基準は「相手の実効所要 + 自分の初期化」
    def test_limit_includes_initialisation(self):
        runner = _FakeRunner((hwaccel.STATUS_OK, 120), (hwaccel.STATUS_LIMIT, 2120))
        status, effective_ms, _init = hwaccel.measure(
            "ffmpeg.exe", "libx264", limit_ms=2000, runner=runner)
        self.assertEqual(status, hwaccel.STATUS_LIMIT)
        self.assertIsNone(runner.limits[0])                  # 初期化は打ち切らない
        self.assertAlmostEqual(runner.limits[1], 2120.0)     # 2000 + 120
        self.assertAlmostEqual(effective_ms, 2000.0)

    # 初期化で落ちたら本番は測らない
    def test_failed_initialisation_stops(self):
        runner = _FakeRunner((hwaccel.STATUS_ERROR, 200), (hwaccel.STATUS_ERROR, 200))
        status, effective_ms, _init = hwaccel.measure(
            "ffmpeg.exe", "h264_amf", runner=runner)
        self.assertEqual(status, hwaccel.STATUS_ERROR)
        self.assertEqual(effective_ms, 0.0)
        self.assertEqual(len(runner.commands), 2)            # 再試行の 2 回で終わり


# 測定条件を setting.json から読む (§1.3 / S2)
class MeasureOptionsTest(unittest.TestCase):

    # 設定の値を measure() の引数名へ写す
    def test_reads_settings(self):
        cfg = _ffmpeg_cfg(hardware_measure={
            "size": "1280x720", "rate": 30, "duration_sec": 5, "timeout_sec": 60,
        })
        self.assertEqual(ffmpeg_runner.hardware_measure_options(cfg), {
            "size": "1280x720", "rate": 30, "duration_sec": 5, "timeout_sec": 60,
        })

    # 無い・空・0 以下・型違いは落とし、hwaccel の既定で測らせる
    def test_broken_values_fall_back(self):
        self.assertEqual(ffmpeg_runner.hardware_measure_options({}), {})
        self.assertEqual(ffmpeg_runner.hardware_measure_options(
            {"hardware_measure": "1920x1080"}), {})
        cfg = {"hardware_measure": {
            "size": "  ", "rate": 0, "duration_sec": -1, "timeout_sec": "180",
        }}
        self.assertEqual(ffmpeg_runner.hardware_measure_options(cfg), {})

    # 設定のとおりの素材で測る (hwaccel まで届いていること)
    def test_options_reach_the_command(self):
        runner = _FakeRunner((hwaccel.STATUS_OK, 10), (hwaccel.STATUS_OK, 20))
        options = ffmpeg_runner.hardware_measure_options(_ffmpeg_cfg(hardware_measure={
            "size": "1280x720", "rate": 30, "duration_sec": 5, "timeout_sec": 60,
        }))
        hwaccel.measure("ffmpeg.exe", "h264_qsv", runner=runner, **options)
        self.assertIn("testsrc2=s=1280x720:r=30:d=5", runner.commands[1])


# probe の再試行 (§1.5)
class ProbeRetryTest(unittest.TestCase):

    # 1 回目に落ちても 2 回目で通れば採用する (稀な不調で誤判定しない)
    def test_retry_after_flaky_failure(self):
        calls = []

        def _prober(_exe, encoder, _options):
            calls.append(encoder)
            return len(calls) > 1, "Invalid FrameType:0."

        result = hwaccel.probe("ffmpeg.exe", [("Intel(R) Graphics", "32.0")], "1.0",
                               prober=_prober)
        self.assertEqual(result["encoder"], "h264_qsv")
        self.assertEqual(calls, ["h264_qsv", "h264_qsv"])

    # 2 回とも落ちたら次の候補へ進む (本当に使えない環境)
    def test_gives_up_after_attempts(self):
        calls = []

        def _prober(_exe, encoder, _options):
            calls.append(encoder)
            return encoder == "h264_amf", ""

        adapters = [("Microsoft Basic Display", "10.0")]      # 判別できない = 全候補
        result = hwaccel.probe("ffmpeg.exe", adapters, "1.0", prober=_prober)
        self.assertEqual(result["encoder"], "h264_amf")
        self.assertEqual(calls, ["h264_qsv", "h264_qsv",
                                 "h264_nvenc", "h264_nvenc", "h264_amf"])


# 手で測り直す口と、自動判定の進捗表示 (resolve2 §5 / Q5 / S3)
class ForceAndProgressTest(unittest.TestCase):

    def setUp(self):
        # 指紋が一致している = 本来なら測り直さない状態を作る
        self.cfg = _ffmpeg_cfg()
        self.adapters = [("Intel(R) Graphics", "32.0")]
        patches = [
            mock.patch.object(hwaccel, "video_adapters", return_value=self.adapters),
            mock.patch.object(ffmpeg_runner, "_save_hardware_probe"),
            mock.patch.object(ffmpeg_runner, "get_ffmpeg_exe", return_value="ffmpeg.exe"),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.cfg["hardware_probe"]["fingerprint"] = hwaccel.fingerprint(
            self.adapters, "ffmpeg.exe", ffmpeg_runner._app_version())

    # 覚えてある結果が使えるなら測らない (従来の挙動を変えない)
    def test_valid_probe_is_reused(self):
        with mock.patch.object(hwaccel, "probe") as probe:
            self.assertEqual(ffmpeg_runner.prepare_hardware_encode(self.cfg), "h264_qsv")
        probe.assert_not_called()

    # force=True なら指紋が一致していても測り直す
    def test_force_remeasures(self):
        fresh = dict(self.cfg["hardware_probe"], encoder="h264_nvenc")
        with mock.patch.object(hwaccel, "probe", return_value=fresh) as probe:
            encoder = ffmpeg_runner.prepare_hardware_encode(self.cfg, force=True)
        probe.assert_called_once()
        self.assertEqual(encoder, "h264_nvenc")

    # 2 回失敗して CPU 固定になったあとも、測り直せば GPU へ戻る
    def test_force_clears_failures(self):
        self.cfg["hardware_probe"]["failures"] = hwaccel.FAILURE_LIMIT
        self.assertEqual(ffmpeg_runner.hardware_encoder(self.cfg), "")   # いまは CPU
        fresh = dict(self.cfg["hardware_probe"], encoder="h264_qsv", failures=0)
        with mock.patch.object(hwaccel, "probe", return_value=fresh):
            encoder = ffmpeg_runner.prepare_hardware_encode(self.cfg, force=True)
        self.assertEqual(encoder, "h264_qsv")
        self.assertEqual(self.cfg["hardware_probe"]["failures"], 0)

    # 測りに行くときだけ「出力環境を確認しています」を 1 回出す (Q5)
    def test_progress_is_reported_once(self):
        seen = []
        self.cfg["hardware_probe"]["fingerprint"] = "古い指紋"      # 測り直しになる
        fresh = dict(self.cfg["hardware_probe"], encoder="h264_qsv")
        with mock.patch.object(hwaccel, "probe", return_value=fresh):
            ffmpeg_runner.prepare_hardware_encode(
                self.cfg, progress_cb=lambda ratio, label: seen.append((ratio, label)))
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0][0], 0.0)
        self.assertIn("出力環境", seen[0][1])

    # 覚えてある結果を使うときは進捗を出さない (一瞬だけ入れ替わるのを避ける)
    def test_no_progress_when_reused(self):
        seen = []
        ffmpeg_runner.prepare_hardware_encode(
            self.cfg, progress_cb=lambda ratio, label: seen.append(label))
        self.assertEqual(seen, [])

    # hardware_encode: "off" では判定もせず、進捗も出さない
    def test_off_reports_nothing(self):
        seen = []
        cfg = _ffmpeg_cfg(hardware_encode="off")
        with mock.patch.object(hwaccel, "probe") as probe:
            encoder = ffmpeg_runner.prepare_hardware_encode(
                cfg, force=True, progress_cb=lambda ratio, label: seen.append(label))
        probe.assert_not_called()
        self.assertEqual((encoder, seen), ("", []))

    # 進捗の通知で例外が出ても判定は続ける
    def test_progress_failure_does_not_stop(self):
        self.cfg["hardware_probe"]["fingerprint"] = "古い指紋"

        def _raise(*_args):
            raise RuntimeError("画面が閉じられた")

        fresh = dict(self.cfg["hardware_probe"], encoder="h264_qsv")
        with mock.patch.object(hwaccel, "probe", return_value=fresh):
            self.assertEqual(
                ffmpeg_runner.prepare_hardware_encode(self.cfg, progress_cb=_raise),
                "h264_qsv")


# 「PC性能判定」の入口 (resolve2 §4 / S3)
class MeasureEntryTest(unittest.TestCase):

    def setUp(self):
        self.cfg = _ffmpeg_cfg()
        patches = [
            mock.patch.object(hwaccel, "video_adapters", return_value=[]),
            mock.patch.object(ffmpeg_runner, "get_ffmpeg_exe", return_value="ffmpeg.exe"),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    # 測ったら setting.json へ書き、渡された設定にも書き戻す
    def test_result_is_saved(self):
        result = {"fingerprint": "fp", "encoder": "h264_qsv", "checked_at": "",
                  "failures": 0, "measured": True, "gpu_ms": 1800, "cpu_ms": 5400}
        with mock.patch.object(hwaccel, "probe_and_measure", return_value=result), \
                mock.patch.object(ffmpeg_runner, "_save_hardware_probe") as save:
            returned = ffmpeg_runner.measure_hardware_encode(self.cfg)
        self.assertEqual(returned, result)
        save.assert_called_once_with(result)
        self.assertEqual(self.cfg["hardware_probe"], result)

    # 覚えてある結果は見ない (押した意味が無くなるため / §5)
    def test_always_measures(self):
        self.cfg["hardware_probe"]["fingerprint"] = hwaccel.fingerprint(
            [], "ffmpeg.exe", ffmpeg_runner._app_version())
        with mock.patch.object(hwaccel, "probe_and_measure") as measure, \
                mock.patch.object(ffmpeg_runner, "_save_hardware_probe"):
            ffmpeg_runner.measure_hardware_encode(self.cfg)
        measure.assert_called_once()

    # 比較相手は従来の書き出しと同じ指定 (video_codec / preset / crf)
    def test_cpu_side_matches_current_export(self):
        with mock.patch.object(hwaccel, "probe_and_measure", return_value=None) as measure:
            ffmpeg_runner.measure_hardware_encode(self.cfg)
        kwargs = measure.call_args.kwargs
        self.assertEqual(kwargs["cpu_encoder"], "libx264")
        self.assertEqual(kwargs["cpu_quality_options"], ["-preset", "medium", "-crf", "20"])
        self.assertEqual(kwargs["measure_options"]["duration_sec"],
                         self.cfg["hardware_measure"]["duration_sec"])

    # 中止されたら何も保存しない (未判定のまま残す)
    def test_cancel_saves_nothing(self):
        before = copy.deepcopy(self.cfg["hardware_probe"])
        with mock.patch.object(hwaccel, "probe_and_measure", return_value=None), \
                mock.patch.object(ffmpeg_runner, "_save_hardware_probe") as save:
            self.assertIsNone(ffmpeg_runner.measure_hardware_encode(self.cfg))
        save.assert_not_called()
        self.assertEqual(self.cfg["hardware_probe"], before)

    # 例外が出ても画面を壊さない (None を返す)
    def test_failure_returns_none(self):
        with mock.patch.object(hwaccel, "probe_and_measure",
                               side_effect=OSError("ffmpeg が無い")), \
                mock.patch.object(ffmpeg_runner, "_save_hardware_probe") as save:
            self.assertIsNone(ffmpeg_runner.measure_hardware_encode(self.cfg))
        save.assert_not_called()


class ProbeAndMeasureTest(unittest.TestCase):

    def setUp(self):
        self.adapters = [("Intel(R) Graphics", "32.0")]

    # 可否判定を差し替え、速さは渡した ms をそのまま返す
    def _run(self, gpu=(hwaccel.STATUS_OK, 2000.0), cpu=(hwaccel.STATUS_OK, 5000.0),
             encoder="h264_qsv", progress_cb=None, cancel_cb=None, measure_options=None):
        self.measured = []
        self.conditions = []

        def _prober(_exe, name, _options):
            return name == encoder, ""

        def _measurer(_exe, name, _options=(), limit_ms=None, cancel_cb=None, **kwargs):
            self.measured.append((name, limit_ms))
            self.conditions.append(kwargs)
            status, elapsed = cpu if name == hwaccel.CPU_ENCODER else gpu
            return status, elapsed, 100.0

        return hwaccel.probe_and_measure(
            "ffmpeg.exe", self.adapters, "1.0",
            quality_resolver=lambda name: ["-q", name],
            cpu_quality_options=["-crf", "20"], measure_options=measure_options,
            prober=_prober, measurer=_measurer,
            progress_cb=progress_cb, cancel_cb=cancel_cb)

    # GPU のほうが速い → GPU を使う
    def test_gpu_wins(self):
        result = self._run(gpu=(hwaccel.STATUS_OK, 2000.0), cpu=(hwaccel.STATUS_OK, 5000.0))
        self.assertEqual(result["encoder"], "h264_qsv")
        self.assertTrue(result["measured"])
        self.assertEqual((result["gpu_ms"], result["cpu_ms"]), (2000, 5000))

    # CPU のほうが速い → GPU を使わない (従来どおりの書き出し)
    def test_cpu_wins(self):
        result = self._run(gpu=(hwaccel.STATUS_OK, 5000.0), cpu=(hwaccel.STATUS_OK, 2000.0))
        self.assertEqual(result["encoder"], "")
        self.assertTrue(result["measured"])
        self.assertEqual((result["gpu_ms"], result["cpu_ms"]), (5000, 2000))

    # CPU 側は GPU の実効所要で打ち切る → GPU を採る
    def test_cpu_is_cut_off(self):
        result = self._run(gpu=(hwaccel.STATUS_OK, 2000.0),
                           cpu=(hwaccel.STATUS_LIMIT, 2000.0))
        self.assertEqual(result["encoder"], "h264_qsv")
        self.assertEqual(self.measured, [("h264_qsv", None), ("libx264", 2000.0)])

    # 使える GPU が無ければ速さは測らない
    def test_no_encoder_skips_measurement(self):
        result = self._run(encoder="")
        self.assertEqual(result["encoder"], "")
        self.assertTrue(result["measured"])
        self.assertEqual(self.measured, [])

    # 6 フレームは通ったのに本番で落ちた → CPU で書き出す
    def test_failed_gpu_measurement_falls_back(self):
        result = self._run(gpu=(hwaccel.STATUS_ERROR, 0.0))
        self.assertEqual(result["encoder"], "")
        self.assertTrue(result["measured"])
        self.assertEqual(len(self.measured), 1)              # CPU 側は測らない

    # CPU 側が測れないのは想定外。GPU は通っているので GPU を採る
    def test_failed_cpu_measurement_keeps_gpu(self):
        result = self._run(cpu=(hwaccel.STATUS_TIMEOUT, 0.0))
        self.assertEqual(result["encoder"], "h264_qsv")

    # 中止したら結果を書かない (未判定のまま残す / §4)
    def test_cancel_returns_none(self):
        self.assertIsNone(self._run(gpu=(hwaccel.STATUS_CANCELLED, 0.0)))
        self.assertIsNone(self._run(cpu=(hwaccel.STATUS_CANCELLED, 0.0)))
        self.assertIsNone(self._run(cancel_cb=lambda: True))  # 可否判定の直後に押した

    # 測定条件は GPU 側・CPU 側の両方へ同じものを渡す (同じ素材で比べるため)
    def test_measure_options_are_passed_to_both(self):
        options = {"size": "1280x720", "rate": 30, "duration_sec": 5}
        self._run(measure_options=options)
        self.assertEqual(self.conditions, [options, options])

    # 渡さなければ hwaccel の既定で測る
    def test_measure_options_default_to_module(self):
        self._run()
        self.assertEqual(self.conditions, [{}, {}])

    # 画面へ 4 段階を知らせる (文言は画面側が持つ)
    def test_progress_steps(self):
        steps = []
        self._run(progress_cb=lambda step, index, total: steps.append((step, index, total)))
        self.assertEqual(steps, [
            (hwaccel.STEP_PROBE, 1, 4),
            (hwaccel.STEP_GPU, 2, 4),
            (hwaccel.STEP_CPU, 3, 4),
            (hwaccel.STEP_SUMMARY, 4, 4),
        ])

    # 進捗の通知で例外が出ても判定は続ける
    def test_progress_failure_does_not_stop(self):
        def _raise(*_args):
            raise RuntimeError("画面が閉じられた")

        result = self._run(progress_cb=_raise)
        self.assertEqual(result["encoder"], "h264_qsv")


if __name__ == "__main__":
    unittest.main()
