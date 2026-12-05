# 残り枠で候補を集める (ver17 resolve1 §4.4 / §5.3)
# 実行: python -m unittest discover -s tests
# 重点:
#   ・target_mode="remaining" … 完成尺 - 指示の区間 だけ機械候補を集める
#   ・指示だけで完成尺に足りるなら候補は 0 件 (**top_n へ落とさない**)
#   ・target_mode="absolute" … ver16 と同値 (回帰の本体)
#   ・割り戻しは**保護を除いた残存率** (machine_kept) で行う
#   ・指示の区間と重なる窓は選ばない / 指示の区間の中の保護は作らない
# ffmpeg も AI も呼ばない。
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.archive import category, config, keep_events
from src.archive import pipeline as archive_pipeline
from src.archive import scoring


def _settings(mode="remaining", headroom=1.0, min_sec=1800):
    return {"ai": {"plan": {"targets": ["youtube_long"],
                            "youtube_long": {"min_sec": min_sec}}},
            "archive": {"scoring": {"target_headroom": headroom,
                                    "target_mode": mode}}}


class RemainingTargetTest(unittest.TestCase):

    # 残り枠 = 完成尺 - 指示 (1800 - 600 = 1200 を残存率 0.5 で割り戻す)
    def test_remaining_subtracts_fixed(self):
        self.assertEqual(2400.0, archive_pipeline.candidate_target_sec(
            _settings(), kept=0.5, fixed_sec=600.0))

    # 指示が無ければ従来と同じ (1800 / 0.5)
    def test_without_fixed_it_is_unchanged(self):
        self.assertEqual(3600.0, archive_pipeline.candidate_target_sec(
            _settings(), kept=0.5))

    # 指示だけで完成尺に足りるなら **0 件**。top_n へ落とすと指示が埋もれる
    def test_fixed_covers_the_target(self):
        self.assertEqual(0.0, archive_pipeline.candidate_target_sec(
            _settings(), kept=0.5, fixed_sec=1800.0))
        self.assertEqual(0.0, archive_pipeline.candidate_target_sec(
            _settings(), kept=0.5, fixed_sec=5000.0))

    # absolute は ver16 と同値 (指示があっても引かない)
    def test_absolute_is_the_old_value(self):
        self.assertEqual(3600.0, archive_pipeline.candidate_target_sec(
            _settings(mode="absolute"), kept=0.5, fixed_sec=600.0))
        self.assertEqual(
            archive_pipeline.candidate_target_sec(_settings(mode="absolute"), 0.5),
            archive_pipeline.candidate_target_sec(_settings(mode="absolute"), 0.5,
                                                  fixed_sec=600.0))

    # 割り戻しは保護を除いた残存率で行う (保護で上がった kept を使うと集めすぎる)
    def test_machine_kept_is_used_for_the_division(self):
        self.assertEqual(3600.0, archive_pipeline.candidate_target_sec(
            _settings(), kept=0.9, machine_kept=0.5))

    # 余裕は 1 未満にしない / 指示の秒が負でも壊れない
    def test_junk(self):
        self.assertEqual(3600.0, archive_pipeline.candidate_target_sec(
            _settings(headroom=0.1), kept=0.5, fixed_sec=-10.0))


class AvoidFixedTest(unittest.TestCase):

    def _windows(self):
        return [{"start": 0.0, "end": 60.0, "total": 90.0, "emotion": 50.0,
                 "comment": 10.0},
                {"start": 600.0, "end": 660.0, "total": 80.0, "emotion": 40.0,
                 "comment": 8.0},
                {"start": 1200.0, "end": 1260.0, "total": 70.0, "emotion": 30.0,
                 "comment": 6.0}]

    # 指示の区間と重なる窓は選ばない (同じ素材を二重に取らない)
    def test_overlapping_windows_are_skipped(self):
        clips = scoring.select_top_events(self._windows(), 3, 0.0, 3600.0,
                                          avoid=[(590.0, 700.0)])

        self.assertEqual([(0.0, 60.0), (1200.0, 1260.0)],
                         [(c["start"], c["end"]) for c in clips])

    # avoid を渡さない従来の呼び出しは結果が変わらない
    def test_without_avoid_nothing_changes(self):
        clips = scoring.select_top_events(self._windows(), 3, 0.0, 3600.0)

        self.assertEqual(3, len(clips))

    # 指示の区間は forced として入り、**パディングされない**
    def test_forced_fixed_keeps_its_exact_range(self):
        forced = [{"start": 600.0, "end": 2400.0, "kind": "fixed",
                   "label": "予選"}]
        clips = scoring.select_top_events([], 0, 30.0, 3600.0, forced=forced)

        self.assertEqual([(600.0, 2400.0)], [(c["start"], c["end"]) for c in clips])
        self.assertTrue(clips[0]["fixed"])
        self.assertEqual(["予選"], clips[0]["fixed_labels"])
        # 印は marker ではない (ストリームマーカーと混ぜない)
        self.assertFalse(clips[0].get("marker"))


class ExcludeFixedTest(unittest.TestCase):

    def _cfg(self, **over):
        cfg = config.keep_rules_config({})
        cfg.update(over)

        return cfg

    def _event(self, at, score=50.0):
        return {"kind": "crash", "at": float(at), "start": float(at),
                "end": float(at), "genre": category.GENRE_RACE,
                "score": float(score), "source": "ai",
                "label": keep_events.label_of("crash")}

    # 指示の区間の中の出来事は保護を作らない (もう残るため)
    def test_events_inside_fixed_are_dropped(self):
        events = [self._event(700.0)]
        dropped = keep_events._drop_inside(events,
                                           [{"start": 600.0, "end": 900.0}])

        self.assertEqual(1, dropped)
        self.assertEqual([], events)

    # 区間の外の出来事は残る
    def test_events_outside_fixed_stay(self):
        events = [self._event(100.0)]

        self.assertEqual(0, keep_events._drop_inside(
            events, [{"start": 600.0, "end": 900.0}]))
        self.assertEqual(1, len(events))

    # 総量の上限の母数は「全長 - 指示」 (指示の外へ保護が湧きすぎない)
    def test_limit_base_shrinks_with_exclude_sec(self):
        events = [self._event(600.0 + i * 30.0, score=float(i))
                  for i in range(10)]
        cfg = self._cfg(max_protect_ratio=0.35)

        wide = keep_events.to_protect_ranges(list(events), 1200.0, cfg=cfg)
        narrow = keep_events.to_protect_ranges(list(events), 1200.0, cfg=cfg,
                                               exclude_sec=900.0)
        total = lambda rs: sum(r["end"] - r["start"] for r in rs)  # noqa: E731

        self.assertGreater(total(wide), 0.0)
        self.assertGreater(total(wide), total(narrow))

    # 指示の区間を保護の形へ直す / 出どころで絞れる
    def test_from_fixed_and_by_origin(self):
        ranges = keep_events.from_fixed([{"start": 600.0, "end": 2400.0,
                                          "label": "予選"}])

        self.assertEqual([(600.0, 2400.0)],
                         [(r["start"], r["end"]) for r in ranges])
        self.assertEqual(keep_events.ORIGIN_REQUEST, ranges[0]["source"])
        self.assertEqual(["予選"], ranges[0]["labels"])
        # 出どころの既定は category (従来の要素を request と数えない)
        self.assertEqual(ranges, keep_events.by_origin(
            ranges + [{"start": 0.0, "end": 5.0}], keep_events.ORIGIN_REQUEST))


if __name__ == "__main__":
    unittest.main()
