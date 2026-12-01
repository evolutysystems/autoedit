# 語間 (ポーズ) を「実効の間」で測る (R1 / docs/request/ver14/resolve1.md §1)
# 実行: python -m unittest discover -s tests
#
# 実測した症状 (docs/analyze/20261129_editor_fixes.md §4):
#   無音カットで取り除いた無音まで「間」に数えていたため、既定の組み合わせ
#   (最小無音 0.60s / subtitle.split_max_pause_sec 1.0s) では
#   **1 秒以上消したカット境界で必ず torn が立ち**、下限文字数 (16) を飛び越えて
#   語の途中で切れていた。AI 版のテロップ 56 本のうち 35 本 (62%) が下限未満、
#   最短 0.11 秒。編集者はこれを 22 本書き直していた。
#
# ffmpeg も Whisper も呼ばない。
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.modules import subtitle_generator


def _word(start, end, text):
    return {"start": start, "end": end, "text": text}


def _item(words):
    return {"start": words[0]["start"], "end": words[-1]["end"],
            "text": "".join(w["text"] for w in words), "words": list(words)}


class KeptBetweenTest(unittest.TestCase):
    """_kept_between: 2 つの素材時刻の間に残っている時間 (§1.2)"""

    def test_inside_one_segment(self):
        self.assertAlmostEqual(
            1.0, subtitle_generator._kept_between([(0.0, 10.0)], 2.0, 3.0), places=6)

    # 取り除かれた無音のぶんは数えない (ここが本題)
    def test_removed_silence_is_not_counted(self):
        kept = subtitle_generator._kept_between([(0.0, 5.0), (10.0, 15.0)], 4.6, 10.0)
        self.assertAlmostEqual(0.4, kept, places=6, msg="4.6-5.0 だけが残っている")

    def test_across_several_segments(self):
        kept = subtitle_generator._kept_between(
            [(0.0, 1.0), (2.0, 3.0), (4.0, 5.0)], 0.5, 4.5)
        self.assertAlmostEqual(2.0, kept, places=6, msg="0.5-1.0 + 2.0-3.0 + 4.0-4.5")

    def test_reversed_range_is_zero(self):
        self.assertEqual(0.0, subtitle_generator._kept_between([(0.0, 10.0)], 5.0, 4.0))

    def test_no_segments_is_zero(self):
        self.assertEqual(0.0, subtitle_generator._kept_between([], 1.0, 2.0))

    # cursor から走っても同じ値になる (直前語が属したカット番号を渡す)
    def test_cursor_does_not_change_the_result(self):
        segments = [(0.0, 1.0), (2.0, 3.0), (4.0, 5.0)]
        self.assertAlmostEqual(
            subtitle_generator._kept_between(segments, 2.5, 4.5, 0),
            subtitle_generator._kept_between(segments, 2.5, 4.5, 1), places=6)


class PauseBasisTest(unittest.TestCase):
    """regroup_items_by_length の間の基準 (§1.2 / §1.4)"""

    # 素材 30 秒のうち [0,5) と [10,15) を残す = カット境界で 5 秒ぶん消えている
    KEEP = [(0.0, 5.0), (10.0, 15.0)]

    # ① 取り除いた無音を跨ぐ語が torn で切れない (実測の症状そのもの)
    #
    # 素材時間の間は 10.0 - 4.6 = 5.4 秒で、split_max_pause_sec 1.0 を超える。
    # 実効の間は 4.6-5.0 の 0.4 秒しかないため、下限 16 文字が効いて 1 本に残る。
    def test_removed_silence_does_not_tear_the_telop(self):
        words = [_word(4.0, 4.6, "よく見るんだ"), _word(10.0, 10.8, "ゲーム")]
        out, count = subtitle_generator.regroup_items_by_length(
            [_item(words)], self.KEEP, min_chars=16, max_chars=40,
            split_max_pause_sec=1.0)

        self.assertEqual(1, count)
        self.assertEqual("よく見るんだゲーム", out[0]["text"])

    # ③ pause_basis="source" で従来へ戻る (切り戻しの退路 / §1.3)
    def test_source_basis_keeps_the_old_behaviour(self):
        words = [_word(4.0, 4.6, "よく見るんだ"), _word(10.0, 10.8, "ゲーム")]
        out, count = subtitle_generator.regroup_items_by_length(
            [_item(words)], self.KEEP, min_chars=16, max_chars=40,
            split_max_pause_sec=1.0, pause_basis="source")

        self.assertEqual(2, count)
        self.assertEqual(["よく見るんだ", "ゲーム"], [e["text"] for e in out])

    # ② keep_segments が連続していれば実効の間 = 素材の間 (従来と完全に同じ)
    def test_a_continuous_source_is_unchanged(self):
        words = [_word(0.0, 1.0, "あぶねー"), _word(40.0, 41.0, "撃沈")]
        for basis in ("effective", "source"):
            out, count = subtitle_generator.regroup_items_by_length(
                [_item(words)], [(0.0, 60.0)], min_chars=16, max_chars=40,
                split_max_pause_sec=1.0, pause_basis=basis)

            self.assertEqual(2, count, basis)
            self.assertEqual(["あぶねー", "撃沈"], [e["text"] for e in out], basis)

    # keep_segments が無いときは従来どおり全部落ちる (残す区間が 1 つも無い =
    # どのカットにも属さない語しかないため / R6 の _resolve_word_cut)。
    # 実効の間の計算を足しても、ここの挙動は変わらない。
    def test_without_keep_segments_nothing_survives(self):
        words = [_word(0.0, 1.0, "あぶねー"), _word(40.0, 41.0, "撃沈")]
        out, count = subtitle_generator.regroup_items_by_length(
            [_item(words)], [], min_chars=16, max_chars=40, split_max_pause_sec=1.0)

        self.assertEqual(0, count)
        self.assertEqual([], out)

    # ④ far (merge_max_cut_gap_sec) は**素材時間**で判定されたまま (§1.2 の表)
    #
    # 「取り除かれた量がこれを超えたら文脈が切れた」という設定であり、
    # 消えた量を見るのが定義である。実効の間 (0.4 秒) で測ると効かなくなる。
    def test_far_still_uses_source_time(self):
        words = [_word(4.0, 4.6, "まえ"), _word(10.0, 10.8, "あと")]
        out, count = subtitle_generator.regroup_items_by_length(
            [_item(words)], self.KEEP, min_chars=16, max_chars=40,
            max_cut_gap_sec=1.0)

        self.assertEqual(2, count, "消えた無音が 5.4 秒あるので切れる")
        self.assertEqual(["まえ", "あと"], [e["text"] for e in out])

    # 実効の間が本当に空いているなら、これまでどおり切る (G2 の意図は保つ)
    def test_a_real_pause_still_splits(self):
        words = [_word(0.0, 1.0, "あぶねー"), _word(3.0, 4.0, "撃沈")]
        out, count = subtitle_generator.regroup_items_by_length(
            [_item(words)], [(0.0, 5.0), (10.0, 15.0)], min_chars=16, max_chars=40,
            split_max_pause_sec=1.0)

        self.assertEqual(2, count, "カットの中で 2 秒空いている = 視聴者に見える間")

    # 間が無いのに記号・境界で切るのは従来どおり塞ぐ (glued / §1.2 の表)
    def test_glue_uses_the_effective_pause(self):
        first = _item([_word(4.0, 4.6, "あいうえおかきくけこ")])
        second = _item([_word(10.0, 10.8, "さしすせそ")])
        out, count = subtitle_generator.regroup_items_by_length(
            [first, second], self.KEEP, min_chars=5, max_chars=40,
            merge_max_pause_sec=0.60)

        self.assertEqual(1, count, "実効の間 0.4 秒 < 0.60 なので繋ぐ")


class PauseBasisSettingTest(unittest.TestCase):
    """出荷する既定 (§1.3 / §7)"""

    def test_the_shipped_default_is_effective(self):
        import io
        import json

        from src.settings.settings_window import DEFAULT_SETTINGS

        self.assertEqual("effective", DEFAULT_SETTINGS["subtitle"]["pause_basis"])
        self.assertTrue(DEFAULT_SETTINGS["subtitle"]["carry_on_boundary_break"])
        path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "src", "settings", "setting.json")
        with io.open(path, encoding="utf-8") as handle:
            saved = json.load(handle)
        self.assertEqual("effective", saved["subtitle"]["pause_basis"])
        self.assertTrue(saved["subtitle"]["carry_on_boundary_break"])


if __name__ == "__main__":
    unittest.main()
