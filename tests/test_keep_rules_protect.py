# 保護区間の組み立て (src/archive/keep_events.to_protect_ranges)
# 実行: python -m unittest discover -s tests
# 重点 (ver15 resolve1 §5.1 / §5.1.1 / §5.3):
#   ・点イベントは前後 10 秒、リアクション / 交戦は前後 60 秒 (利用者の指示)
#   ・**連続発生は重ねる**: 100/115/128s のクラッシュ 3 件 → 90-138s の 1 区間
#   ・max_protect_sec は 1 件に掛かり、**繋いだ結果には掛からない**
#   ・max_protect_ratio を超えたら点の低いイベントから落とす
import unittest

from src.archive import category, config, keep_events


def _event(kind, at, genre=category.GENRE_RACE, score=50.0):
    return {"kind": kind, "at": float(at), "start": float(at), "end": float(at),
            "genre": genre, "score": float(score), "source": "ai",
            "label": keep_events.label_of(kind)}


def _cfg(**over):
    cfg = config.keep_rules_config({})
    cfg.update(over)

    return cfg


class PaddingTest(unittest.TestCase):

    # 点イベント (クラッシュ) は前後 10 秒
    def test_point_event_pads_ten_seconds(self):
        ranges = keep_events.to_protect_ranges([_event("crash", 100.0)], 600.0, cfg=_cfg())

        self.assertEqual([(90.0, 110.0)], [(r["start"], r["end"]) for r in ranges])
        self.assertEqual(["crash"], ranges[0]["kinds"])

    # リアクションは前後 60 秒 (要望「前後 1 分」)
    def test_reaction_pads_one_minute(self):
        ranges = keep_events.to_protect_ranges(
            [_event("reaction", 300.0, genre=category.GENRE_FPS)], 1200.0, cfg=_cfg())

        self.assertEqual([(240.0, 360.0)], [(r["start"], r["end"]) for r in ranges])

    # 雑談系は「周辺 2 分」= 前後 60 秒
    def test_irl_reaction_is_two_minutes_wide(self):
        ranges = keep_events.to_protect_ranges(
            [_event("reaction", 300.0, genre=category.GENRE_IRL)], 1200.0, cfg=_cfg())

        self.assertEqual(120.0, ranges[0]["end"] - ranges[0]["start"])

    # 素材の端で切る (負の開始・尺超えを作らない)
    def test_clamped_to_the_material(self):
        ranges = keep_events.to_protect_ranges(
            [_event("crash", 3.0), _event("crash", 598.0)], 600.0, cfg=_cfg())

        self.assertEqual(0.0, ranges[0]["start"])
        self.assertEqual(600.0, ranges[-1]["end"])

    # ジャンルの規則に無い種類は保護しない (FPS に crash は無い)
    def test_kind_outside_the_genre_is_ignored(self):
        ranges = keep_events.to_protect_ranges(
            [_event("crash", 100.0, genre=category.GENRE_FPS)], 600.0, cfg=_cfg())

        self.assertEqual([], ranges)


class OverlapTest(unittest.TestCase):

    # §5.1.1 の例: 連続したクラッシュ 3 件 (100 / 115 / 128s) は 1 区間へ重なる
    def test_consecutive_crashes_become_one_range(self):
        events = [_event("crash", 100.0), _event("crash", 115.0),
                  _event("crash", 128.0)]

        ranges = keep_events.to_protect_ranges(events, 600.0, cfg=_cfg())

        self.assertEqual(1, len(ranges))
        self.assertEqual((90.0, 138.0), (ranges[0]["start"], ranges[0]["end"]))
        # 同じ種類はラベルを 1 つにまとめ、畳んだ件数は count で残す
        self.assertEqual(["crash"], ranges[0]["kinds"])
        self.assertEqual(3, ranges[0]["count"])

    # 離れていれば別の区間 (隙間 merge_gap_sec 超)
    def test_far_events_stay_apart(self):
        events = [_event("crash", 100.0), _event("crash", 300.0)]

        ranges = keep_events.to_protect_ranges(events, 600.0, cfg=_cfg())

        self.assertEqual([(90.0, 110.0), (290.0, 310.0)],
                         [(r["start"], r["end"]) for r in ranges])

    # merge_gap_sec 以内の隙間は 1 つへ繋ぐ (細切れを作らない)
    def test_small_gap_is_merged(self):
        events = [_event("crash", 100.0), _event("crash", 124.0)]   # 隙間 4 秒

        ranges = keep_events.to_protect_ranges(events, 600.0,
                                               cfg=_cfg(merge_gap_sec=5.0))

        self.assertEqual([(90.0, 134.0)], [(r["start"], r["end"]) for r in ranges])

    # 種類が違っても重なれば 1 区間 (ラベルは両方並ぶ)
    def test_labels_of_both_kinds_are_kept(self):
        events = [_event("crash", 100.0), _event("danger", 105.0)]

        ranges = keep_events.to_protect_ranges(events, 600.0, cfg=_cfg())

        self.assertEqual(1, len(ranges))
        self.assertEqual(["crash", "danger"], sorted(ranges[0]["kinds"]))
        self.assertEqual(sorted([keep_events.label_of("crash"),
                                 keep_events.label_of("danger")]),
                         sorted(ranges[0]["labels"]))


# 繋いだ結果が大きすぎるときの警告 (docs/error/20261204/resolve.md R4)。
# 落とさずに気づけるようにするだけ。
class WarnTest(unittest.TestCase):

    # 素材の 25% 以上・300 秒以上の 1 本は WARNING を出す
    def test_large_merged_range_warns(self):
        events = [_event("reaction", 600.0 + position * 30,
                         genre=category.GENRE_IRL) for position in range(10)]

        with self.assertLogs("src.archive.keep_events", level="WARNING") as logs:
            keep_events.to_protect_ranges(events, 2040.0,
                                          cfg=_cfg(max_protect_ratio=1.0))

        self.assertTrue(any("保護区間 1 本が" in line for line in logs.output))

    # ふつうの大きさでは出さない
    def test_small_range_is_quiet(self):
        with self.assertNoLogs("src.archive.keep_events", level="WARNING"):
            keep_events.to_protect_ranges([_event("crash", 100.0)], 3600.0,
                                          cfg=_cfg())


class LimitTest(unittest.TestCase):

    # max_protect_sec は 1 件の長さに掛かる
    def test_one_event_is_capped(self):
        ranges = keep_events.to_protect_ranges(
            [_event("reaction", 600.0, genre=category.GENRE_IRL)], 3600.0,
            cfg=_cfg(max_protect_sec=30))

        self.assertEqual(30.0, ranges[0]["end"] - ranges[0]["start"])

    # 繋いだ結果には掛からない (連続発生をぶつ切りにしない / §5.1.1)
    def test_merged_range_may_exceed_the_cap(self):
        events = [_event("crash", 100.0 + position * 15) for position in range(6)]

        ranges = keep_events.to_protect_ranges(events, 3600.0,
                                               cfg=_cfg(max_protect_sec=30))

        self.assertEqual(1, len(ranges))
        self.assertGreater(ranges[0]["end"] - ranges[0]["start"], 30.0)

    # 合計が max_protect_ratio を超えたら点の低いイベントから落とす
    def test_ratio_drops_the_lowest_score(self):
        events = [_event("crash", 100.0, score=10.0),
                  _event("crash", 300.0, score=90.0),
                  _event("crash", 500.0, score=50.0)]

        ranges = keep_events.to_protect_ranges(events, 600.0,
                                               cfg=_cfg(max_protect_ratio=0.07))

        # 上限 42 秒 → 20 秒 2 件まで。残るのは点の高い 2 件
        self.assertEqual([(290.0, 310.0), (490.0, 510.0)],
                         [(r["start"], r["end"]) for r in ranges])

    # 上限 0 (= 無制限) では落とさない
    def test_ratio_zero_keeps_everything(self):
        events = [_event("crash", 100.0 + position * 100) for position in range(5)]

        ranges = keep_events.to_protect_ranges(events, 600.0,
                                               cfg=_cfg(max_protect_ratio=0))

        self.assertEqual(5, len(ranges))

    # 尺が分からない / イベントが無いときは空
    def test_empty_inputs(self):
        self.assertEqual([], keep_events.to_protect_ranges([], 600.0, cfg=_cfg()))
        self.assertEqual([], keep_events.to_protect_ranges(
            [_event("crash", 100.0)], 0.0, cfg=_cfg()))


class SectionTest(unittest.TestCase):

    # 採点へ渡す「必ず候補にする区間」の形 (scoring.select_top_events の forced)
    def test_to_sections(self):
        ranges = keep_events.to_protect_ranges([_event("crash", 100.0)], 600.0,
                                               cfg=_cfg())

        sections = keep_events.to_sections(ranges)

        self.assertEqual(1, len(sections))
        self.assertEqual("keep", sections[0]["kind"])
        self.assertEqual((90.0, 110.0), (sections[0]["start"], sections[0]["end"]))

    # 無音カットへ渡す対の形
    def test_to_pairs(self):
        ranges = keep_events.to_protect_ranges([_event("crash", 100.0)], 600.0,
                                               cfg=_cfg())

        self.assertEqual([(90.0, 110.0)], keep_events.to_pairs(ranges))
        self.assertEqual(20.0, keep_events.protected_sec(ranges))


if __name__ == "__main__":
    unittest.main()
