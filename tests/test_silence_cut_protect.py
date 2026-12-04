# 無音カットの保護区間 (src/modules/silence_cutter.build_keep_segments)
# 実行: python -m unittest discover -s tests
# 重点 (ver15 resolve1 §7.2 / §11):
#   ・**protect を渡さない呼び出しは従来と完全一致** (回帰の本体)
#   ・protect を渡すと残す区間との和集合になり、その区間は消えない
#   ・min_segment_sec (短すぎる区間を捨てる規則) は保護区間へ掛からない
#   ・素材の外を指す保護区間は丸める
import unittest

from src.modules import silence_cutter


class WithoutProtectTest(unittest.TestCase):

    # 従来の呼び出し (protect 無し) の結果が変わっていないこと
    def test_behaviour_is_unchanged(self):
        silence = [(10.0, 20.0), (40.0, 50.0)]

        kept = silence_cutter.build_keep_segments(silence, 100.0)

        self.assertEqual([(0.0, 10.0), (20.0, 40.0), (50.0, 100.0)], kept)

    # 空の protect は「渡さない」と同じ (呼び出し側が [] を渡しても変わらない)
    def test_empty_protect_is_identical(self):
        silence = [(10.0, 20.0), (40.0, 50.0)]

        self.assertEqual(silence_cutter.build_keep_segments(silence, 100.0),
                         silence_cutter.build_keep_segments(silence, 100.0, protect=[]))

    # 短すぎる区間は従来どおり捨てる
    def test_short_segments_are_still_dropped(self):
        silence = [(0.1, 10.0), (10.1, 20.0)]

        kept = silence_cutter.build_keep_segments(silence, 20.0, min_segment_sec=0.5)

        self.assertEqual([], kept)


class WithProtectTest(unittest.TestCase):

    # 保護区間は無音の中でも残る (要望の中心)
    def test_protected_silence_survives(self):
        silence = [(10.0, 20.0), (40.0, 50.0)]

        kept = silence_cutter.build_keep_segments(silence, 100.0,
                                                  protect=[(12.0, 18.0)])

        self.assertEqual([(0.0, 10.0), (12.0, 18.0), (20.0, 40.0), (50.0, 100.0)],
                         kept)

    # 残す区間と地続きなら 1 つへ繋がる (区間が増えない)
    def test_touching_ranges_are_merged(self):
        silence = [(10.0, 20.0)]

        kept = silence_cutter.build_keep_segments(silence, 100.0,
                                                  protect=[(5.0, 25.0)])

        self.assertEqual([(0.0, 100.0)], kept)

    # min_segment_sec は保護区間へ掛からない (1 秒の保護でも残る)
    def test_min_segment_does_not_apply_to_protect(self):
        silence = [(0.0, 50.0)]

        kept = silence_cutter.build_keep_segments(silence, 50.0, min_segment_sec=5.0,
                                                  protect=[(20.0, 21.0)])

        self.assertEqual([(20.0, 21.0)], kept)

    # 素材の外を指す保護区間は丸める (VOD 絶対秒の引き算でずれた場合の保険)
    def test_out_of_range_protect_is_clamped(self):
        silence = [(0.0, 30.0)]

        kept = silence_cutter.build_keep_segments(silence, 30.0,
                                                  protect=[(-10.0, 5.0), (25.0, 999.0)])

        self.assertEqual([(0.0, 5.0), (25.0, 30.0)], kept)

    # 逆向き・長さ 0 の指定は捨てる
    def test_broken_protect_is_ignored(self):
        silence = [(10.0, 20.0)]

        kept = silence_cutter.build_keep_segments(silence, 100.0,
                                                  protect=[(18.0, 12.0), (15.0, 15.0)])

        self.assertEqual([(0.0, 10.0), (20.0, 100.0)], kept)


class HelperTest(unittest.TestCase):

    def test_union_ranges(self):
        self.assertEqual([(0.0, 10.0), (20.0, 30.0)],
                         silence_cutter.union_ranges([(20.0, 25.0), (0.0, 5.0),
                                                      (3.0, 10.0), (24.0, 30.0)]))

    def test_clamp_ranges(self):
        self.assertEqual([(0.0, 5.0)],
                         silence_cutter.clamp_ranges([(-5.0, 5.0), (60.0, 70.0)], 50.0))


if __name__ == "__main__":
    unittest.main()
