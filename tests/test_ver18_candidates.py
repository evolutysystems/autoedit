# C1・C2 機械の素材選びを直す (ver18 resolve1 §5 / §6)
# 実行: python -m unittest discover -s tests
#
# 重点:
#   ・C1-1 山が少ない実行で ai_only が blend へ縮退する / 山 0 件では落ちない
#   ・C1-2 覆いの一巡が候補ゼロの区間へ 1 本足す / 予算を超えない /
#          `segments=None` で結果が従来と一致する / banned を避ける
#   ・C2  長い保護は中の山の芯だけを候補にする / cap 以下なら丸ごと /
#         **保護のレンジそのものは変えない**
#   ・C2-2 残存率の補正を候補に入った保護の秒で測る
import unittest

from src.archive import config as archive_config
from src.archive import keep_events, pipeline, scoring


def _window(start, end, total, machine=0.0):
    return {"start": start, "end": end, "total": total,
            "machine_total": machine, "emotion": total, "comment": 0.0}


def _curve():
    # 0-180 が高く、1800 以降 (本編) は低い
    return [_window(0.0, 180.0, 90.0), _window(180.0, 360.0, 80.0),
            _window(1800.0, 1980.0, 5.0), _window(1980.0, 2160.0, 3.0),
            _window(3600.0, 3780.0, 4.0)]


_SEGMENTS = [
    {"start": 0.0, "end": 600.0, "label": "雑談", "kind": "talk"},
    {"start": 1800.0, "end": 2400.0, "label": "RACE 1", "kind": "match"},
    {"start": 3600.0, "end": 4200.0, "label": "RACE 2", "kind": "match"},
    {"start": 5000.0, "end": 5100.0, "label": "短い", "kind": "match"},
]


def _coverage(**over):
    cfg = {"enabled": True, "kinds": ["match"], "min_segment_sec": 180.0,
           "max_ratio": 1.0, "max_total_sec": 1200.0}
    cfg.update(over)

    return cfg


class CoverSegmentsTest(unittest.TestCase):

    # 候補ゼロの本編へ 1 本ずつ足す (長い区間から順に)
    def test_adds_one_window_per_empty_segment(self):
        chosen = [_window(0.0, 180.0, 90.0)]
        added = scoring._cover_segments(_curve(), chosen, _SEGMENTS,
                                        _coverage(), [], 0.0)

        self.assertEqual([(1800.0, 1980.0), (3600.0, 3780.0)],
                         [(row["start"], row["end"]) for row in added])

    # すでに候補がある区間へは足さない
    def test_skips_covered_segments(self):
        chosen = [_window(1800.0, 1980.0, 5.0)]
        added = scoring._cover_segments(_curve(), chosen, _SEGMENTS,
                                        _coverage(), [], 0.0)

        self.assertEqual([(3600.0, 3780.0)],
                         [(row["start"], row["end"]) for row in added])

    # 予算 (目標尺 × max_ratio) を超えない
    def test_budget_is_respected(self):
        added = scoring._cover_segments(_curve(), [], _SEGMENTS,
                                        _coverage(max_ratio=0.1), [], 1800.0)

        self.assertEqual(1, len(added), "予算 180s = 窓 1 本ぶん")

    # 使わないと言われた区間 (banned) は足さない
    def test_banned_is_avoided(self):
        added = scoring._cover_segments(_curve(), [], _SEGMENTS, _coverage(),
                                        [(1800.0, 2000.0)], 0.0)

        self.assertEqual([(3600.0, 3780.0)],
                         [(row["start"], row["end"]) for row in added])

    # min_segment_sec より短い区間は見ない
    def test_short_segment_is_ignored(self):
        added = scoring._cover_segments(_curve(), [], _SEGMENTS,
                                        _coverage(min_segment_sec=1000.0),
                                        [], 0.0)

        self.assertEqual([], added)

    # 地図が空・設定が false なら何もしない (= 従来と同一)
    def test_no_map_or_disabled_does_nothing(self):
        self.assertEqual([], scoring._cover_segments(
            _curve(), [], None, _coverage(), [], 0.0))
        self.assertEqual([], scoring._cover_segments(
            _curve(), [], _SEGMENTS, _coverage(enabled=False), [], 0.0))

    # select_top_events に地図を渡さなければ結果は従来と完全に一致する
    def test_select_without_segments_matches_the_old_result(self):
        before = scoring.select_top_events(_curve(), 2, 0.0, 7200.0)
        after = scoring.select_top_events(_curve(), 2, 0.0, 7200.0,
                                          segments=None, coverage=_coverage())

        self.assertEqual(before, after)

    # 地図を渡すと本編の候補が増える
    def test_select_with_segments_adds_candidates(self):
        before = scoring.select_top_events(_curve(), 2, 0.0, 7200.0)
        after = scoring.select_top_events(_curve(), 2, 0.0, 7200.0,
                                          segments=_SEGMENTS,
                                          coverage=_coverage())

        self.assertLess(len(before), len(after))
        self.assertIn((1800.0, 1980.0),
                      [(row["start"], row["end"]) for row in after])


class DegradeTest(unittest.TestCase):
    """C1-1 山が少ない実行で ai_only をやめる (ver18 resolve1 §5.1)"""

    def _settings(self, floor=3, mode="ai_only"):
        return {"ai": {"scan": {"scoring_mode": mode,
                                "min_moments_for_ai_only": floor}}}

    def test_floor_is_read(self):
        self.assertEqual(3, pipeline.min_moments_for_ai_only(self._settings()))
        self.assertEqual(0, pipeline.min_moments_for_ai_only(
            self._settings(floor=0)))

    # 壊れた値でも落とさず既定へ
    def test_broken_value_falls_back(self):
        self.assertEqual(3, pipeline.min_moments_for_ai_only(
            {"ai": {"scan": {"min_moments_for_ai_only": "many"}}}))
        self.assertEqual(3, pipeline.min_moments_for_ai_only({}))

    # 負の値は 0 へ寄せる (縮退しない)
    def test_negative_becomes_zero(self):
        self.assertEqual(0, pipeline.min_moments_for_ai_only(
            self._settings(floor=-5)))


class ToSectionsTest(unittest.TestCase):
    """C2 保護区間をそのまま候補にしない (ver18 resolve1 §6)"""

    def _keep(self, start, end, parts=None):
        item = {"start": start, "end": end, "score": 0.0, "labels": ["笑い"],
                "kinds": ["reaction"], "count": 1}
        if parts is not None:
            item["parts"] = parts

        return item

    def _cfg(self, **over):
        cfg = {"candidate_from_events": True, "candidate_max_sec": 300.0}
        cfg.update(over)

        return cfg

    # cap 以下なら丸ごと 1 件 (従来どおり)
    def test_short_keep_stays_whole(self):
        out = keep_events.to_sections(
            [self._keep(0.0, 200.0, [{"start": 0.0, "end": 200.0, "score": 5.0}])],
            cfg=self._cfg())

        self.assertEqual([(0.0, 200.0)],
                         [(row["start"], row["end"]) for row in out])

    # 長い保護は点の高い芯だけを候補にする
    def test_long_keep_uses_the_cores(self):
        parts = [{"start": 0.0, "end": 100.0, "score": 1.0},
                 {"start": 400.0, "end": 500.0, "score": 9.0},
                 {"start": 900.0, "end": 1000.0, "score": 5.0}]
        out = keep_events.to_sections([self._keep(0.0, 1000.0, parts)],
                                      cfg=self._cfg(candidate_max_sec=200.0))

        self.assertEqual([(400.0, 500.0), (900.0, 1000.0)],
                         sorted((row["start"], row["end"]) for row in out))

    # 設定を false にすれば従来どおり丸ごと 1 件
    def test_disabled_keeps_the_whole_range(self):
        parts = [{"start": 0.0, "end": 100.0, "score": 1.0},
                 {"start": 900.0, "end": 1000.0, "score": 9.0}]
        out = keep_events.to_sections(
            [self._keep(0.0, 1000.0, parts)],
            cfg=self._cfg(candidate_from_events=False))

        self.assertEqual([(0.0, 1000.0)],
                         [(row["start"], row["end"]) for row in out])

    # cfg を渡さない従来の呼び出しは丸ごと (既存の呼び出しを壊さない)
    def test_without_cfg_keeps_the_whole_range(self):
        out = keep_events.to_sections([self._keep(0.0, 1000.0)])

        self.assertEqual([(0.0, 1000.0)],
                         [(row["start"], row["end"]) for row in out])

    # 芯 1 件が cap を超えるときは、いちばん点の高い芯を 1 本出す
    def test_single_core_larger_than_the_cap(self):
        parts = [{"start": 0.0, "end": 400.0, "score": 1.0},
                 {"start": 500.0, "end": 900.0, "score": 9.0}]
        out = keep_events.to_sections([self._keep(0.0, 1000.0, parts)],
                                      cfg=self._cfg(candidate_max_sec=100.0))

        self.assertEqual([(500.0, 900.0)],
                         [(row["start"], row["end"]) for row in out])

    # 畳んだときに芯が残る (_merge が parts を持ち歩く)
    def test_merge_carries_the_parts(self):
        spans = [{"start": 0.0, "end": 20.0, "score": 1.0, "labels": ["a"],
                  "kinds": ["reaction"], "count": 1},
                 {"start": 22.0, "end": 40.0, "score": 9.0, "labels": ["b"],
                  "kinds": ["reaction"], "count": 1}]
        merged = keep_events._merge(spans, gap=5.0)

        self.assertEqual(1, len(merged), "隙間 2s は 1 本へ畳む")
        self.assertEqual([(0.0, 20.0), (22.0, 40.0)],
                         [(p["start"], p["end"]) for p in merged[0]["parts"]])

    # 設定が 3 か所で読める (archive/config)
    def test_config_defaults(self):
        cfg = archive_config.keep_rules_config({})

        self.assertIs(True, cfg["candidate_from_events"])
        self.assertEqual(300.0, cfg["candidate_max_sec"])


class ClipOverlapTest(unittest.TestCase):
    """C2-2 候補に入った保護の秒だけを数える (ver18 resolve1 §6.4)"""

    def test_only_the_overlap_is_counted(self):
        keeps = [{"start": 0.0, "end": 1000.0}]
        sections = [{"start": 100.0, "end": 200.0},
                    {"start": 400.0, "end": 450.0}]
        out = keep_events.clip_overlap(keeps, sections)

        self.assertEqual([(100.0, 200.0), (400.0, 450.0)],
                         [(row["start"], row["end"]) for row in out])
        self.assertEqual(150.0, keep_events.protected_sec(out))

    # 重なりは畳む (同じ秒を 2 回数えない)
    def test_overlaps_are_merged(self):
        out = keep_events.clip_overlap(
            [{"start": 0.0, "end": 100.0}, {"start": 50.0, "end": 150.0}],
            [{"start": 0.0, "end": 200.0}])

        self.assertEqual([(0.0, 150.0)],
                         [(row["start"], row["end"]) for row in out])

    # 重ならなければ 0
    def test_no_overlap(self):
        self.assertEqual([], keep_events.clip_overlap(
            [{"start": 0.0, "end": 100.0}], [{"start": 500.0, "end": 600.0}]))
        self.assertEqual([], keep_events.clip_overlap(None, None))

    # 対の一覧でも受ける
    def test_pairs_are_accepted(self):
        out = keep_events.clip_overlap([{"start": 0.0, "end": 100.0}],
                                       [(50.0, 80.0)])

        self.assertEqual([(50.0, 80.0)],
                         [(row["start"], row["end"]) for row in out])


class CoverageConfigTest(unittest.TestCase):

    def test_defaults(self):
        cfg = archive_config.coverage_config({})

        self.assertIs(True, cfg["enabled"])
        self.assertEqual(["match"], cfg["kinds"])
        self.assertEqual(180.0, cfg["min_segment_sec"])
        self.assertEqual(0.3, cfg["max_ratio"])
        self.assertEqual(1200.0, cfg["max_total_sec"])

    # 壊れた値でも落とさない
    def test_broken_values(self):
        cfg = archive_config.coverage_config(
            {"archive": {"scoring": {"coverage": {"kinds": [],
                                                  "min_segment_sec": "x",
                                                  "max_ratio": None}}}})

        self.assertEqual(["match"], cfg["kinds"])
        self.assertEqual(180.0, cfg["min_segment_sec"])
        self.assertEqual(0.3, cfg["max_ratio"])


if __name__ == "__main__":
    unittest.main()
