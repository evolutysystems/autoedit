# 素材の地図 (segments) の正規化と結合 (ver17 resolve1 §3)
# 実行: python -m unittest discover -s tests
# 重点:
#   ・採点スイープの応答から読む (**同じ呼び出しに同梱** = 費用は増えない)
#   ・チャンクの外は捨てる (見ていない場面の名前を作らせない)
#   ・チャンク境界で切れた同じ見出しは 1 本へ繋ぐ
#   ・地図が取れなくても採点は続く (空の地図で続行 / §3.5)
import unittest

from src.ai import plan_schema as ps
from src.ai import scene_scanner


class NormalizeSegmentsTest(unittest.TestCase):

    def test_basic(self):
        payload = {"segments": [
            {"start": 10.0, "end": 300.0, "label": "FP1", "kind": "MATCH",
             "confidence": 0.9},
        ]}

        out, notes = ps.normalize_segments(payload, 0.0, 600.0)

        self.assertEqual([{"start": 10.0, "end": 300.0, "label": "FP1",
                           "kind": "match", "confidence": 0.9}], out)
        self.assertEqual([], notes)

    # チャンクの外は丸める / 範囲が壊れていたら落とす
    def test_outside_is_clamped(self):
        payload = {"segments": [{"start": 500.0, "end": 900.0, "kind": "match"},
                                {"start": 50.0, "end": 10.0, "kind": "match"}]}

        out, notes = ps.normalize_segments(payload, 0.0, 600.0)

        self.assertEqual([(500.0, 600.0)], [(i["start"], i["end"]) for i in out])
        self.assertTrue(any(note["check"] == "M2" for note in notes))

    # 件数の上限
    def test_max_segments(self):
        payload = {"segments": [{"start": float(i * 10), "end": float(i * 10 + 5),
                                 "kind": "match"} for i in range(10)]}

        out, notes = ps.normalize_segments(payload, 0.0, 600.0, max_segments=3)

        self.assertEqual(3, len(out))
        self.assertTrue(any(note["detail"] == "max_segments" for note in notes))

    # 短すぎる区切りは落とす (刻みすぎを防ぐ)
    def test_min_sec(self):
        payload = {"segments": [{"start": 0.0, "end": 30.0, "kind": "match"},
                                {"start": 100.0, "end": 400.0, "kind": "match"}]}

        out, _ = ps.normalize_segments(payload, 0.0, 600.0, min_sec=60.0)

        self.assertEqual([(100.0, 400.0)], [(i["start"], i["end"]) for i in out])

    # 地図が無い応答でも例外にしない (山だけ返すモデルを許す / §3.5)
    def test_missing_segments_is_not_fatal(self):
        out, notes = ps.normalize_segments({"moments": []}, 0.0, 600.0)

        self.assertEqual(([], []), (out, notes))

    # 見出しが無ければ kind だけ残る (名前を作らせない)
    def test_label_may_be_empty(self):
        out, _ = ps.normalize_segments(
            {"segments": [{"start": 0.0, "end": 100.0, "kind": "unknown"}]},
            0.0, 600.0)

        self.assertEqual("", out[0]["label"])


class JoinSegmentsTest(unittest.TestCase):

    # チャンク境界で切れた同じ見出しは 1 本になる
    def test_same_label_across_chunks(self):
        pieces = [{"start": 0.0, "end": 480.0, "label": "RACE", "kind": "match"},
                  {"start": 480.0, "end": 960.0, "label": "RACE", "kind": "match"}]

        out = scene_scanner.join_segments(pieces)

        self.assertEqual([(0.0, 960.0)], [(i["start"], i["end"]) for i in out])

    # 見出しが違えば繋がない
    def test_different_label_stays(self):
        pieces = [{"start": 0.0, "end": 480.0, "label": "Q1", "kind": "match"},
                  {"start": 480.0, "end": 960.0, "label": "RACE", "kind": "match"}]

        out = scene_scanner.join_segments(pieces)

        self.assertEqual(2, len(out))

    # 件数の上限は**長い区間を優先して残す** (名指しされるのは長いセッション)
    def test_limit_keeps_the_long_ones(self):
        pieces = [{"start": 0.0, "end": 10.0, "label": "a", "kind": "talk"},
                  {"start": 20.0, "end": 500.0, "label": "b", "kind": "match"},
                  {"start": 600.0, "end": 1800.0, "label": "c", "kind": "match"}]

        out = scene_scanner.join_segments(pieces, max_segments=2)

        self.assertEqual(["b", "c"], [i["label"] for i in out])


if __name__ == "__main__":
    unittest.main()
