# 利用者が名指しした区間の割り付け (src/ai/request_spans.py / ver17 resolve1 §4)
# 実行: python -m unittest discover -s tests
# 重点:
#   ・名前の正規化 (全角・半角・括弧・大文字小文字) と別名表 (「予選」= qualifying)
#   ・部分一致 (「予選」⊂「予選 (Q1)」)。**時刻は作らない** (地図の秒だけを使う)
#   ・重なる / 接する要求は 1 本へ畳む。離れている要求は繋がない
#   ・action="drop" は banned へ、"prefer" は枠を取らない
#   ・当たらなかった語は missing で返す (捨てない = 確認の材料 / §4.6)
import unittest

from src.ai import request_spans as rs

_SEGMENTS = [
    {"start": 0.0, "end": 600.0, "label": "雑談", "kind": "talk"},
    {"start": 600.0, "end": 2400.0, "label": "フリー走行 (FP1)", "kind": "match"},
    {"start": 2400.0, "end": 4200.0, "label": "予選 Q1", "kind": "match"},
    {"start": 5000.0, "end": 7200.0, "label": "ＳＰＲＩＮＴ", "kind": "match"},
]
_ALIASES = {"予選": ["qualifying", "q1", "q2", "q3"],
            "スプリント": ["sprint"],
            "フリー走行": ["practice", "fp1"]}


def _span(action, by, value="", start=None, end=None):
    match = {"by": by, "value": value}
    if start is not None:
        match["start"] = start
    if end is not None:
        match["end"] = end

    return {"action": action, "match": match}


class NormalizeTest(unittest.TestCase):

    # 全角・半角・大文字小文字・括弧・空白をそろえる
    def test_folding(self):
        self.assertEqual(rs.normalize("ＳＰＲＩＮＴ"), "sprint")
        self.assertEqual(rs.normalize("予選 (Q1)"), "予選q1")
        self.assertEqual(rs.normalize(" フリー走行・FP1 "), "フリー走行fp1")


class MatchTest(unittest.TestCase):

    # 日本語の呼び名が画面の語 (英語) へ別名表で当たる
    def test_alias_matches_english_label(self):
        out = rs.resolve_spans([_span("keep_full", "name", "スプリント")],
                               _SEGMENTS, 7200.0, _ALIASES)

        self.assertEqual([(5000.0, 7200.0)],
                         [(item["start"], item["end"]) for item in out["fixed"]])
        self.assertEqual([], out["missing"])

    # 部分一致: 「予選」は「予選 Q1」に当たる
    def test_partial_match(self):
        out = rs.resolve_spans([_span("keep_full", "name", "予選")],
                               _SEGMENTS, 7200.0, _ALIASES)

        self.assertEqual([(2400.0, 4200.0)],
                         [(item["start"], item["end"]) for item in out["fixed"]])

    # 当たらない語は missing (**止めない / 捨てない**)
    def test_unmatched_goes_to_missing(self):
        out = rs.resolve_spans([_span("keep_full", "name", "フィーチャーレース決勝")],
                               _SEGMENTS, 7200.0, _ALIASES)

        self.assertEqual([], out["fixed"])
        self.assertEqual(["フィーチャーレース決勝"],
                         [item["value"] for item in out["missing"]])
        self.assertEqual(["フィーチャーレース決勝"],
                         rs.unmatched_values([_span("keep_full", "name",
                                                    "フィーチャーレース決勝")],
                                             _SEGMENTS, _ALIASES))

    # 種類で指す (kind="talk" をまとめて落とす)
    def test_kind_match(self):
        out = rs.resolve_spans([_span("drop", "kind", "talk")],
                               _SEGMENTS, 7200.0, _ALIASES)

        self.assertEqual([(0.0, 600.0)],
                         [(item["start"], item["end"]) for item in out["banned"]])
        self.assertEqual([], out["fixed"])

    # 時刻で指す。**全長の外は丸める**
    def test_time_match_is_clamped(self):
        out = rs.resolve_spans([_span("keep_full", "time", start=100.0, end=99999.0)],
                               _SEGMENTS, 7200.0, _ALIASES)

        self.assertEqual([(100.0, 7200.0)],
                         [(item["start"], item["end"]) for item in out["fixed"]])

    # 地図が空でも時刻の指示は効く (§3.5)
    def test_time_works_without_a_map(self):
        out = rs.resolve_spans([_span("keep_full", "time", start=10.0, end=20.0)],
                               [], 7200.0, _ALIASES)

        self.assertEqual(1, len(out["fixed"]))

    # 地図が空だと名前の指示は missing (時刻を作らない)
    def test_name_without_a_map_is_missing(self):
        out = rs.resolve_spans([_span("keep_full", "name", "予選")], [], 7200.0,
                               _ALIASES)

        self.assertEqual([], out["fixed"])
        self.assertEqual(1, len(out["missing"]))

    # prefer は枠を取らない (尺で削ってよい = 優先度は ① ではない)
    def test_prefer_does_not_take_a_slot(self):
        out = rs.resolve_spans([_span("prefer", "name", "予選")],
                               _SEGMENTS, 7200.0, _ALIASES)

        self.assertEqual([], out["fixed"])
        self.assertEqual(["予選"], [item["value"] for item in out["prefer"]])


class MergeTest(unittest.TestCase):

    # 接する要求は 1 本へ (フリー走行 600-2400 + 予選 2400-4200)
    def test_touching_ranges_merge(self):
        out = rs.resolve_spans([_span("keep_full", "name", "フリー走行"),
                                _span("keep_full", "name", "予選")],
                               _SEGMENTS, 7200.0, _ALIASES)

        self.assertEqual([(600.0, 4200.0)],
                         [(item["start"], item["end"]) for item in out["fixed"]])

    # 離れている要求は繋がない (間の素材まで残さない)
    def test_far_ranges_stay_apart(self):
        out = rs.resolve_spans([_span("keep_full", "name", "フリー走行"),
                                _span("keep_full", "name", "スプリント")],
                               _SEGMENTS, 7200.0, _ALIASES)

        self.assertEqual([(600.0, 2400.0), (5000.0, 7200.0)],
                         [(item["start"], item["end"]) for item in out["fixed"]])

    def test_total_sec(self):
        self.assertEqual(300.0, rs.total_sec([{"start": 0.0, "end": 100.0},
                                              {"start": 200.0, "end": 400.0}]))


class AchievementTest(unittest.TestCase):

    # 実現度の 6 つの数 (§11)
    def test_counts(self):
        fixed = [{"start": 0.0, "end": 100.0}, {"start": 200.0, "end": 400.0}]
        scenes = [{"source_start": 0.0, "source_end": 100.0},
                  {"source_start": 200.0, "source_end": 300.0}]

        stats = rs.achievement(spans=[1, 2], fixed=fixed, scenes=scenes, restored=2)

        self.assertEqual(2, stats["wanted"])
        self.assertEqual(2, stats["matched"])
        self.assertEqual(300.0, stats["matched_sec"])
        self.assertEqual(200.0, stats["planned_sec"])
        self.assertEqual(round(200.0 / 300.0, 3), stats["rate"])
        self.assertEqual(2, stats["restored"])

    # 要求が無ければ実現率 0 (0 除算しない)
    def test_empty(self):
        stats = rs.achievement()

        self.assertEqual(0, stats["wanted"])
        self.assertEqual(0.0, stats["rate"])
        self.assertIn("指示の実現", rs.achievement_line(stats))


if __name__ == "__main__":
    unittest.main()
