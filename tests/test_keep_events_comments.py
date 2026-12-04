# コメントの急増と加点 (D2 / src/archive/keep_events)
# 実行: python -m unittest discover -s tests
# 重点 (ver15 resolve1 §11):
#   ・急増は「平均件数/分の ratio 倍」かつ min_count 件以上
#   ・**急増だけでは保護しない** (D1 と重なったときの加点にだけ使う)
#   ・コメントが無い配信・チャットを読まない経路で落ちない
import unittest

from src.archive import config, keep_events


def _comments(offsets):
    return [{"offset_sec": float(at), "user": "u", "text": "草"} for at in offsets]


def _cfg(**spike):
    cfg = config.keep_rules_config({})
    cfg["comment_spike"].update(spike)

    return cfg


class CommentSpikeTest(unittest.TestCase):

    # 平らに流れているだけでは急増にならない
    def test_flat_chat_has_no_spike(self):
        comments = _comments(range(0, 600, 10))       # 10 秒ごとに 1 件

        self.assertEqual([], keep_events.detect_comment_spikes(comments, 600.0, _cfg()))

    # 1 か所へ集まったら急増 (窓は window_sec 刻み)
    def test_burst_is_detected(self):
        comments = _comments(list(range(0, 600, 10)) + [301.0] * 12)
        spikes = keep_events.detect_comment_spikes(comments, 600.0, _cfg())

        self.assertEqual(1, len(spikes))
        self.assertEqual(300.0, spikes[0]["start"])
        self.assertEqual(310.0, spikes[0]["end"])

    # 件数が min_count に届かなければ急増にしない (閑散な配信で誤検出しない)
    def test_min_count_guards_small_chats(self):
        comments = _comments([100.0, 101.0, 102.0])   # 全部で 3 件

        self.assertEqual([], keep_events.detect_comment_spikes(
            comments, 600.0, _cfg(min_count=5)))

    # コメントが無い / 尺が分からないときは何もしない
    def test_no_comment_is_empty(self):
        self.assertEqual([], keep_events.detect_comment_spikes(None, 600.0, _cfg()))
        self.assertEqual([], keep_events.detect_comment_spikes(
            _comments([1.0]), 0.0, _cfg()))

    def test_disabled(self):
        comments = _comments([301.0] * 12)

        self.assertEqual([], keep_events.detect_comment_spikes(
            comments, 600.0, _cfg(enabled=False)))


class CommentBonusTest(unittest.TestCase):

    def _events(self):
        return [{"start": 100.0, "end": 103.0, "at": 101.0, "score": 50.0,
                 "kind": keep_events.KIND_REACTION, "source": "audio"},
                {"start": 300.0, "end": 303.0, "at": 301.0, "score": 50.0,
                 "kind": keep_events.KIND_REACTION, "source": "audio"}]

    # 重なったリアクションだけに加点する
    def test_bonus_only_where_they_overlap(self):
        events = self._events()
        spikes = [{"start": 300.0, "end": 310.0, "count": 12}]

        hit = keep_events.apply_comment_bonus(events, spikes, _cfg(bonus=15))

        self.assertEqual(1, hit)
        self.assertEqual(50.0, events[0]["score"])
        self.assertEqual(65.0, events[1]["score"])
        self.assertTrue(events[1]["comment_spike"])
        self.assertNotIn("comment_spike", events[0])

    # 点は 100 で止まる
    def test_score_is_capped(self):
        events = [{"start": 300.0, "end": 303.0, "at": 301.0, "score": 95.0,
                   "kind": keep_events.KIND_REACTION, "source": "audio"}]

        keep_events.apply_comment_bonus(
            events, [{"start": 300.0, "end": 310.0, "count": 12}], _cfg(bonus=15))

        self.assertEqual(100.0, events[0]["score"])

    # 急増だけでは保護区間にならない (イベントが増えない)
    def test_spike_alone_adds_no_event(self):
        comments = _comments([301.0] * 12)

        events = keep_events.detect(audio_scan=None, comments=comments,
                                    duration_sec=600.0, cfg=_cfg())

        self.assertEqual([], events)


if __name__ == "__main__":
    unittest.main()
