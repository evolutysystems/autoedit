# 残存率の補正 (src/archive/pipeline.adjust_kept_ratio / ver15 resolve1 §7.3)
# 実行: python -m unittest discover -s tests
#
# 残存率は「無音を除いて残る割合」であり、構成が**出力尺**から素材尺を割り戻すのに使う。
# 保護区間は無音カットで減らないため、保護を足した実行では残存率が上がる。
# 補正しないと素材を集めすぎて尺が伸びる。
#   kept' = (保護秒 + (素材尺 - 保護秒) * kept) / 素材尺
# 重点: **保護 0 秒で従来式と完全に一致すること** (回帰の本体)
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.archive import pipeline as archive_pipeline

_adjust = archive_pipeline.adjust_kept_ratio


class AdjustKeptRatioTest(unittest.TestCase):

    # 保護 0 秒なら手を入れない (従来の値がそのまま返る)
    def test_no_protection_is_identical(self):
        for kept in (0.1, 0.5, 0.73, 1.0):
            self.assertEqual(kept, _adjust(kept, 0.0, 3600.0))
            self.assertEqual(kept, _adjust(kept, None, 3600.0))

    # 素材尺が分からないときも手を入れない
    def test_without_duration_it_is_identical(self):
        self.assertEqual(0.5, _adjust(0.5, 600.0, 0.0))

    # 補正式どおりの値になる
    def test_formula(self):
        # 素材 1000s / 保護 200s / 残存率 0.5
        #   → (200 + 800 * 0.5) / 1000 = 0.6
        self.assertAlmostEqual(0.6, _adjust(0.5, 200.0, 1000.0), places=6)

    # 保護が素材の全部なら 1.0 (何も消えない)
    def test_full_protection_is_one(self):
        self.assertEqual(1.0, _adjust(0.3, 1000.0, 1000.0))

    # 保護が増えるほど上がる (単調)
    def test_monotonic(self):
        values = [_adjust(0.4, protect, 1000.0) for protect in (0.0, 100.0, 500.0)]

        self.assertEqual(values, sorted(values))

    # 素材尺より長い保護はクランプする (座標変換のずれの保険)
    def test_protection_is_clamped(self):
        self.assertEqual(1.0, _adjust(0.4, 5000.0, 1000.0))

    # 残存率が 1.0 (無音なし) なら保護があっても 1.0
    def test_already_one(self):
        self.assertEqual(1.0, _adjust(1.0, 300.0, 1000.0))

    # 下限 (_MIN_KEPT_RATIO) を割らない
    def test_lower_bound(self):
        self.assertGreater(_adjust(0.0, 1.0, 1000.0), 0.0)


if __name__ == "__main__":
    unittest.main()
