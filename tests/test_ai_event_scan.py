# 映像イベント検出 (D3 / src/ai/event_scan.py / ver15 resolve1 §6.3)
# 実行: python -m unittest discover -s tests
#
# 要件:
#   ・**前置き (system) はジャンルごとに変えない** (キャッシュの前方一致 / §6.4)。
#     ジャンル・拾う種類・説明は payload へ入れる
#   ・アンカー (音の山) の周りだけを見る。アンカーが無ければ呼ばない
#   ・リアクションしか規則が無いジャンル (irl) は呼ばない (費用だけ増える)
#   ・min_confidence 未満・範囲外の at は捨てる
#   ・max_calls で打ち切る / プロバイダー None で空
#   ・1 区間が失敗しても残りで続ける
# AI も ffmpeg も呼ばない (provider と frames を差し替える)。
import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.ai import event_scan
from src.ai.provider import AiCompletion, AiProvider
from src.ai.vision import ScanFrame
from src.archive import config as archive_config
from src.exceptions import AiError


def _settings(**over):
    cfg = {"enabled": True, "frame_interval_sec": 2, "anchor_span_sec": 12,
           "max_anchors": 14, "images_per_request": 16, "max_calls": 12,
           "min_confidence": 0.6, "frame_edge_px": 512, "fast_decode": True,
           "max_reason_chars": 60}
    cfg.update(over)

    return {"ffmpeg": {}, "subtitle": {"language": "ja"},
            "ai": {"enabled": True, "event_scan": cfg,
                   "max_output_tokens": 8192}}


def _anchor(at, genre="race", score=50.0):
    return {"at": float(at), "start": float(at) - 1.0, "end": float(at) + 1.0,
            "kind": "reaction", "genre": genre, "score": float(score),
            "source": "audio"}


# 区間ごとに決まった応答を返すプロバイダー
class _Provider(AiProvider):

    name = "fake"

    def __init__(self, answers=None, fail_at=None):
        self.requests = []
        self._answers = answers or {}
        self._fail_at = set(fail_at or [])

    def complete_json(self, request):
        self.requests.append(request)
        start = request.payload["range"]["start"]
        if start in self._fail_at:
            raise AiError("わざと失敗")

        return AiCompletion(result={"events": self._answers.get(start, [])})

    def count_tokens(self, request):
        return None

    def server_config(self):
        return None


class EventScanTest(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.frame_calls = []

    # ranges ごとに「中身のある」フレームを作る (送信は base64 で読む)
    def _frames(self, interval=2.0):
        def make(input_path, workdir, settings, ranges, **kwargs):
            self.frame_calls.append((list(ranges), kwargs))
            frames = []
            for position, (start, end) in enumerate(ranges):
                at = float(start)
                index = 0
                while at <= float(end):
                    path = os.path.join(self.dir.name,
                                        "f{0}_{1}.jpg".format(position, index))
                    with open(path, "wb") as handle:
                        handle.write(b"\xff\xd8jpeg")
                    frames.append(ScanFrame(at, path))
                    at += interval
                    index += 1

            return frames

        return make

    def _scan(self, provider, anchors, settings=None, **kwargs):
        return event_scan.scan("vod.mp4", settings or _settings(), provider,
                               anchors=anchors, duration_sec=1200.0,
                               workdir=self.dir.name, frames=self._frames(),
                               **kwargs)

    # 基本: アンカー 1 件 → 1 回の呼び出しで出来事が返る
    def test_one_anchor_one_call(self):
        provider = _Provider({288.0: [{"kind": "crash", "at": 300.0,
                                       "confidence": 0.9, "why": "壁に接触"}]})

        found = self._scan(provider, [_anchor(300.0)])

        self.assertEqual(1, len(provider.requests))
        self.assertEqual([{"kind": "crash", "at": 300.0, "start": 300.0,
                           "end": 300.0, "confidence": 0.9, "why": "壁に接触"}],
                         found)

    # 見るのはアンカーの前後 anchor_span_sec だけ (全長を見ない)
    def test_only_the_anchor_window_is_decoded(self):
        provider = _Provider()

        self._scan(provider, [_anchor(300.0)])

        self.assertEqual([(288.0, 312.0)], self.frame_calls[0][0])
        self.assertEqual(2.0, self.frame_calls[0][1]["interval_sec"])

    # **前置きはジャンルで変わらない** (キャッシュの前方一致を壊さない)
    def test_system_prompt_does_not_depend_on_the_genre(self):
        race = _Provider()
        moba = _Provider()

        self._scan(race, [_anchor(300.0, genre="race")])
        self._scan(moba, [_anchor(300.0, genre="moba")])

        self.assertEqual(race.requests[0].system, moba.requests[0].system)
        self.assertEqual(race.requests[0].cache_prefix_id,
                         moba.requests[0].cache_prefix_id)
        # ジャンルと拾う種類は payload 側に出る
        self.assertEqual("race", race.requests[0].payload["genre"])
        self.assertEqual("moba", moba.requests[0].payload["genre"])
        self.assertEqual(["crash", "danger", "goal", "start"],
                         race.requests[0].payload["event_kinds"])
        self.assertEqual(["death", "fight", "kill"],
                         moba.requests[0].payload["event_kinds"])

    # payload へ入るのは時刻と絵だけ。VOD ID・タイトル・パスは送らない
    def test_payload_has_no_identity(self):
        provider = _Provider()

        self._scan(provider, [_anchor(300.0)])

        payload = provider.requests[0].payload
        self.assertEqual({"genre", "event_kinds", "event_guide", "range",
                          "frames", "levels"}, set(payload))
        self.assertNotIn("vod.mp4", repr(payload))

    # 確信度が足りない出来事は捨てる
    def test_low_confidence_is_dropped(self):
        provider = _Provider({288.0: [{"kind": "crash", "at": 300.0,
                                       "confidence": 0.2}]})

        self.assertEqual([], self._scan(provider, [_anchor(300.0)]))

    # 区間の外の時刻は捨てる (AI に新しい時刻を作らせない)
    def test_out_of_range_is_dropped(self):
        provider = _Provider({288.0: [{"kind": "crash", "at": 900.0,
                                       "confidence": 0.9}]})

        self.assertEqual([], self._scan(provider, [_anchor(300.0)]))

    # ジャンルの規則に無い種類は捨てる (レースに kill は無い)
    def test_kind_outside_the_genre_is_dropped(self):
        provider = _Provider({288.0: [{"kind": "kill", "at": 300.0,
                                       "confidence": 0.9}]})

        self.assertEqual([], self._scan(provider, [_anchor(300.0)]))

    # 近いアンカーは 1 区間へ繋ぐ (同じ絵を 2 回送らない)
    def test_near_anchors_share_one_call(self):
        provider = _Provider()

        self._scan(provider, [_anchor(300.0), _anchor(310.0)])

        self.assertEqual(1, len(provider.requests))
        self.assertEqual((288.0, 322.0),
                         (provider.requests[0].payload["range"]["start"],
                          provider.requests[0].payload["range"]["end"]))

    # max_anchors は点の高い順に残す
    def test_max_anchors_keeps_the_loudest(self):
        provider = _Provider()
        anchors = [_anchor(100.0, score=10.0), _anchor(400.0, score=90.0),
                   _anchor(700.0, score=50.0)]

        self._scan(provider, anchors, settings=_settings(max_anchors=2))

        self.assertEqual([(388.0, 412.0), (688.0, 712.0)], self.frame_calls[0][0])

    # max_calls で打ち切る (費用の上限 / §6.3.4)
    def test_max_calls_stops_the_run(self):
        provider = _Provider()
        anchors = [_anchor(100.0 * (position + 1)) for position in range(6)]

        self._scan(provider, anchors, settings=_settings(max_calls=2))

        self.assertEqual(2, len(provider.requests))

    # 雑談系は映像から拾う出来事が無いため呼ばない
    def test_irl_anchor_is_skipped(self):
        provider = _Provider()

        found = self._scan(provider, [_anchor(300.0, genre="irl")])

        self.assertEqual([], found)
        self.assertEqual([], provider.requests)

    # アンカーが無ければ呼ばない (D1 が 0 件の配信)
    def test_without_anchor_it_is_empty(self):
        provider = _Provider()

        self.assertEqual([], self._scan(provider, []))
        self.assertEqual([], provider.requests)

    # プロバイダーが無ければ空 (AI を使わない実行)
    def test_without_provider_it_is_empty(self):
        self.assertEqual([], event_scan.scan("vod.mp4", _settings(), None,
                                             anchors=[_anchor(300.0)]))

    # 設定で切れる
    def test_disabled(self):
        provider = _Provider()

        found = event_scan.scan("vod.mp4", _settings(enabled=False), provider,
                                anchors=[_anchor(300.0)])

        self.assertEqual([], found)
        self.assertEqual([], provider.requests)

    # 1 区間が失敗しても残りで続ける
    def test_one_failed_range_is_survivable(self):
        provider = _Provider(
            answers={688.0: [{"kind": "crash", "at": 700.0, "confidence": 0.9}]},
            fail_at=[288.0])

        found = self._scan(provider, [_anchor(300.0), _anchor(700.0)])

        self.assertEqual(1, len(found))
        self.assertEqual(700.0, found[0]["at"])

    # フレームが 1 枚も抜けなければ、文字だけで送らない (画面を見るのが目的)
    def test_without_frames_nothing_is_sent(self):
        provider = _Provider()

        found = event_scan.scan("vod.mp4", _settings(), provider,
                                anchors=[_anchor(300.0)], duration_sec=1200.0,
                                workdir=self.dir.name,
                                frames=lambda *a, **k: [])

        self.assertEqual([], found)
        self.assertEqual([], provider.requests)

    # 画像の枚数は images_per_request で切る (超えると 400 になる)
    def test_images_are_capped(self):
        provider = _Provider()

        self._scan(provider, [_anchor(300.0)], settings=_settings(
            images_per_request=4, anchor_span_sec=30))

        self.assertEqual(4, len(provider.requests[0].images))

    # 音量の 1 秒値を渡すと payload へ添える (無ければ空)
    def test_levels_are_attached(self):
        provider = _Provider()
        per_sec = [{"rms": -30.0, "peak": -10.0} for _ in range(1200)]

        self._scan(provider, [_anchor(300.0)], per_sec=per_sec)

        levels = provider.requests[0].payload["levels"]
        self.assertEqual(25, len(levels))
        self.assertEqual({"at": 288, "rms": -30.0}, levels[0])

    # 送ったフレームは消す (作業フォルダへ溜めない)
    def test_frames_are_cleaned_up(self):
        provider = _Provider()

        self._scan(provider, [_anchor(300.0)])

        self.assertEqual([], [name for name in os.listdir(self.dir.name)
                              if name.endswith(".jpg")])


class KindsForTest(unittest.TestCase):

    # 映像から拾う種類にリアクション (音で拾う) は入らない
    def test_reaction_is_not_a_video_event(self):
        rules = archive_config.keep_rules_config({})

        self.assertEqual(["death", "kill"], event_scan.kinds_for("fps", rules))
        self.assertEqual([], event_scan.kinds_for("irl", rules))
        self.assertEqual([], event_scan.kinds_for("unknown", rules))
        self.assertEqual([], event_scan.kinds_for("知らない", rules))


if __name__ == "__main__":
    unittest.main()
