# カット境界を「取り除いた無音の量」で区切る (R1/R2 / docs/error/20261203/resolve.md)
# 実行: python -m unittest discover -s tests
#
# 実測した症状 (docs/error/20261203/error.md):
#   ver14 R1 で語間を実効の間へ移した結果、カット境界の実効の間は構造的に 0 へ寄り
#   (取り除いた無音は定義上数えない)、glued が必ず立って crossed / ended / boundary を
#   すべて打ち消していた。カット境界に残る区切りは上限超過 (over) だけになり、
#   **1 本のテロップが平均 3 個・最大 8 個のカット (= 別々の発話) を束ねていた**
#   (表示 中央値 5.09 秒 / 最大 11.02 秒 / 1 本の中で消えた無音 最大 16.98 秒)。
#   先頭語の時刻で出るので「発話でテロップが開始する」が、画面が次のカットへ
#   切り替わっても本文が変わらないため「正しいテロップが表示されない」。
#
# ffmpeg も Whisper も呼ばない。
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.modules import subtitle_generator

# 下限文字数 (出荷の既定と同じ 16 文字) をまたぐ長さの語
_LONG = "あいうえおかきくけこさしすせそた"   # 16 文字
_ALSO = "なにぬねのはひふへほ"               # 10 文字

# カット境界のテストでは、カット 0 側の語の終わりを**区間の終端に合わせる**。
# 実機では _clamp_word_to_cut が語を残す区間の中へ収めるため、
# カット境界の実効の間は 0 になる (これが本件の条件)。
# 区間の中に余りを残すと、その余りが実効の間として数えられて
# paused / glued の向きが変わり、カット境界の判定を確かめられない。


def _word(start, end, text):
    return {"start": start, "end": end, "text": text}


def _item(words):
    return {"start": words[0]["start"], "end": words[-1]["end"],
            "text": "".join(w["text"] for w in words), "words": list(words)}


def _regroup(words, keep, **kwargs):
    kwargs.setdefault("min_chars", 16)
    kwargs.setdefault("max_chars", 200)
    kwargs.setdefault("merge_max_pause_sec", 0.20)
    kwargs.setdefault("split_min_pause_sec", 0.35)
    kwargs.setdefault("split_max_pause_sec", 1.0)
    kwargs.setdefault("cut_break_min_removed_sec", 1.0)

    return subtitle_generator.regroup_items_by_length(
        [_item(words)], keep, **kwargs)


class CutBreakTest(unittest.TestCase):
    """カット境界の区切り (§3.2)"""

    # 残す区間の間で 3.0 秒ぶん取り除いてある ([5.0, 8.0) が消えている)
    FAR = [(0.0, 5.0), (8.0, 13.0)]
    # 残す区間の間で 0.7 秒しか取り除いていない (最小無音 0.60s 際の浅い切れ目)
    NEAR = [(0.0, 5.0), (5.7, 10.7)]

    # ① 大きく切った所は別のテロップになる (本件の修正そのもの)
    def test_a_long_removal_breaks_the_telop(self):
        out, count = _regroup(
            [_word(4.0, 5.0, _LONG), _word(8.0, 8.8, _ALSO)], self.FAR)

        self.assertEqual(2, count, "3.0 秒ぶん消えている = 本物の発話の切れ目")
        self.assertEqual([_LONG, _ALSO], [e["text"] for e in out])

    # ② 浅く切った所はまだ発話中とみて同じテロップに残る
    def test_a_short_removal_keeps_one_telop(self):
        out, count = _regroup(
            [_word(4.0, 5.0, _LONG), _word(5.7, 6.5, _ALSO)], self.NEAR)

        self.assertEqual(1, count, "0.7 秒 < 1.0 秒 = まだ発話中")
        self.assertEqual(_LONG + _ALSO, out[0]["text"])

    # ③ 下限文字数に達していなければ大きく切った所でも繋ぐ (ver14 R1 の成果を保つ)
    #
    # ここで下限を掛けるのが 2026-10-23 の torn との違いである。
    # torn は下限を無視したため 1〜4 文字のテロップを作っていた (下限未満 62%)。
    def test_below_the_minimum_still_merges(self):
        out, count = _regroup(
            [_word(4.0, 5.0, "あいうえお"), _word(8.0, 8.8, _ALSO)], self.FAR)

        self.assertEqual(1, count, "5 文字 < 下限 16 文字なので繋ぐ")
        self.assertEqual("あいうえお" + _ALSO, out[0]["text"])

    # ④ 上限 (max_chars) は従来どおり絶対である
    def test_the_upper_limit_still_wins(self):
        out, count = _regroup(
            [_word(4.0, 5.0, _LONG), _word(5.7, 6.5, _ALSO)], self.NEAR,
            max_chars=20)

        self.assertEqual(2, count, "繋ぐと 26 文字で上限 20 を超える")

    # ⑤ カットしていない素材では何も変わらない (回帰の範囲 / §10)
    def test_a_continuous_source_is_unchanged(self):
        words = [_word(0.0, 1.0, _LONG), _word(4.0, 5.0, _ALSO)]
        for basis in ("effective", "source"):
            out, count = _regroup(words, [(0.0, 20.0)], pause_basis=basis)

            self.assertEqual(2, count, basis)
            self.assertEqual([_LONG, _ALSO], [e["text"] for e in out], basis)

    # ⑥ 0 で ver14 (2026-11-30〜12-02) の挙動へ戻せる (切り戻しの退路)
    def test_zero_restores_the_ver14_behaviour(self):
        out, count = _regroup(
            [_word(4.0, 5.0, _LONG), _word(8.0, 8.8, _ALSO)], self.FAR,
            cut_break_min_removed_sec=0.0)

        self.assertEqual(1, count, "無効にすると glued が立って 1 本に繋がる")

    # ⑦ カット境界だけ別の下限文字数を使える (§3.2)
    def test_cut_break_min_chars_overrides_the_minimum(self):
        words = [_word(4.0, 5.0, "あいうえお"), _word(8.0, 8.8, _ALSO)]
        out, count = _regroup(words, self.FAR, cut_break_min_chars=5)

        self.assertEqual(2, count, "カット境界の下限を 5 文字へ下げた")
        self.assertEqual(["あいうえお", _ALSO], [e["text"] for e in out])

        out, count = _regroup(words, self.FAR, cut_break_min_chars="")
        self.assertEqual(1, count, "未指定なら min_chars (16) と同じ")

    # ⑧ ログで効果を数えるための件数 (§8)
    def test_stats_counts_the_cut_breaks(self):
        stats = {}
        _regroup([_word(4.0, 5.0, _LONG), _word(8.0, 8.8, _ALSO)], self.FAR,
                 stats=stats)
        self.assertEqual(1, stats["cut_breaks"])

        stats = {}
        _regroup([_word(4.0, 5.0, _LONG), _word(5.7, 6.5, _ALSO)], self.NEAR,
                 stats=stats)
        self.assertEqual(0, stats["cut_breaks"])

    # 実効の間の計算そのものは変えていない (ver14 R1 はそのまま効く)
    def test_the_removed_amount_ignores_the_pause_basis(self):
        words = [_word(4.0, 5.0, _LONG), _word(8.0, 8.8, _ALSO)]
        for basis in ("effective", "source"):
            _out, count = _regroup(words, self.FAR, pause_basis=basis)

            self.assertEqual(2, count, basis)


class CutBreakCarryTest(unittest.TestCase):
    """カット境界では文節境界へ戻さない (R2 / §4)"""

    FAR = [(0.0, 5.0), (8.0, 13.0)]
    # カット 0 に入る語。末尾の「ゲ」は「ゲーム」が語の途中で割れた形
    _HEAD = ["目標", "速度", "と", "ライン", "まで", "の", "距離", "が",
             "表示", "される", "から", "よく", "見る", "んだ", "ゲ"]
    # カット 1 に入る語
    _TAIL = ["ーム", "の", "指示", "無視", "か"]

    def setUp(self):
        try:
            phrases = subtitle_generator._get_budoux_parser().parse(
                "".join(self._HEAD))
        except Exception:  # noqa: BLE001 (BudouX が無い環境では飛ばす)
            self.skipTest("BudouX が無いため文節境界へ戻せません")
        if len(phrases) < 2:
            self.skipTest("文節境界が取れません")

    def _words(self, head_end=5.0, tail_start=8.0):
        words = []
        at = 0.0
        step = head_end / len(self._HEAD)
        for text in self._HEAD:
            words.append(_word(round(at, 4), round(at + step, 4), text))
            at += step
        words[-1]["end"] = head_end
        at = tail_start
        for text in self._TAIL:
            words.append(_word(round(at, 4), round(at + 0.3, 4), text))
            at += 0.3

        return words

    # 2 本目の開始が**次のカットの頭以降**であること。
    # 文節境界へ戻すと繰り越した語 (直前のカットの語) が 2 本目の先頭になり、
    # 開始が 8.0 より前へ戻って「前のカットの途中から流れる」
    # (ver8 resolve6 §2-1) が再発する。
    def test_the_second_telop_never_starts_before_the_cut_head(self):
        out, count = _regroup(
            self._words(), self.FAR,
            split_on_phrase_boundary=True, carry_on_boundary_break=True)

        self.assertEqual(2, count)
        self.assertGreaterEqual(
            out[1]["start"], 8.0,
            "繰り越しで 2 本目の開始が前のカットへ戻ってはいけない")
        self.assertLessEqual(out[0]["end"], 5.0, "1 本目はカット 0 で終わる")

    # 浅い切れ目では従来どおり文節境界へ戻す (ver14 R2 の成果は保つ)
    def test_a_shallow_cut_head_still_carries_the_phrase(self):
        out, count = _regroup(
            self._words(tail_start=5.7), [(0.0, 5.0), (5.7, 10.7)],
            min_chars=16, max_chars=30,
            split_on_phrase_boundary=True, carry_on_boundary_break=True)

        self.assertEqual(2, count, "繋いだ結果 上限 30 文字で切れる")
        self.assertFalse(out[0]["text"].replace(chr(92) + "N", "").endswith("ゲ"),
                         "語の途中 (「ゲ」) で切らず文節境界まで戻す")


class CutBreakSettingTest(unittest.TestCase):
    """出荷する既定 (§7)"""

    def test_the_shipped_default(self):
        import io
        import json

        from src.settings.settings_window import DEFAULT_SETTINGS

        self.assertEqual(
            1.0, DEFAULT_SETTINGS["subtitle"]["cut_break_min_removed_sec"])
        self.assertEqual("", DEFAULT_SETTINGS["subtitle"]["cut_break_min_chars"])
        path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "src", "settings", "setting.json")
        with io.open(path, encoding="utf-8") as handle:
            saved = json.load(handle)
        self.assertEqual(1.0, saved["subtitle"]["cut_break_min_removed_sec"])
        self.assertEqual("", saved["subtitle"]["cut_break_min_chars"])

    # 設定が無い古い setting.json でも既定 1.0 で動く (後方互換)
    def test_a_missing_key_falls_back_to_the_default(self):
        self.assertEqual(
            1.0, subtitle_generator._DEFAULT_CUT_BREAK_MIN_REMOVED_SEC)


if __name__ == "__main__":
    unittest.main()
