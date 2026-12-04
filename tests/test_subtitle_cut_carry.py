# カット境界でも文節境界まで戻す (R5 / docs/error/20261203b/resolve.md)
# 実行: python -m unittest discover -s tests
#
# 実測した症状 (docs/error/20261203b/error.md):
#   20261203 R1 でカット境界が区切りとして働くようになった結果、同 R2 が
#   `cut_break` を文節境界への戻しから外していた分が表に出た。
#   faster-whisper は 1 語をトークンで分けて返す (「眠たくて」= ["眠","たくて"])
#   ため、戻しが掛からない区切りはトークン境界でそのまま割れ、
#   **次のテロップの頭 1〜2 文字が前のテロップの末尾に残る**。
#     104.19..107.07  俺は100%睡眠欲だねガシ眠くなる眠   ← 末尾の「眠」が余る
#     107.07..111.76  たくて眠たくてたまらない…
#   実測 (youtube_long): 60 境界のうち 34 箇所 (R1 前は 45 境界のうち 10 箇所)。
#   読めない 1〜2 文字の破片は 6 → 19 箇所。
#
#   20261203 R2 が外した理由も正しい。語ごと繰り越すと、その語 (= 直前のカットの語)
#   が 2 本目の先頭になり開始がカット頭より前へ戻る (ver8 resolve6 §2-1 の再発)。
#   R5 は繰り越した語を **_clamp_word_to_cut() で次のカット頭へ寄せる**ことで
#   両方を満たす (本文だけ移り、時刻は動かない)。
#
# BudouX を読めない環境では _phrase_carry が 0 を返すため setUp で飛ばす。
# ffmpeg も Whisper も呼ばない。
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.modules import subtitle_generator

_BR = chr(92) + "N"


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
    kwargs.setdefault("split_on_phrase_boundary", True)
    kwargs.setdefault("carry_on_boundary_break", True)
    kwargs.setdefault("cut_carry_max_sec", 0.4)

    return subtitle_generator.regroup_items_by_length(
        [_item(words)], keep, **kwargs)


def _plain(item):
    return str(item["text"]).replace(_BR, "")


class CutCarryTest(unittest.TestCase):
    """カット境界での繰り越し (§3.1 / §3.2)"""

    # [5.0, 8.0) の 3.0 秒を取り除いてある = カット頭は本物の発話の切れ目
    FAR = [(0.0, 5.0), (8.0, 13.0)]
    # カット 0 に入る語。末尾の「眠」は「眠たくて」が語の途中で割れた形
    _HEAD = ["俺は", "100%", "睡眠", "欲", "だね", "ガシ", "眠く", "なる", "眠"]
    # カット 1 に入る語
    _TAIL = ["たくて", "眠たくて", "たまらない"]

    def setUp(self):
        try:
            phrases = subtitle_generator._get_budoux_parser().parse(
                "".join(self._HEAD))
        except Exception:  # noqa: BLE001 (BudouX が無い環境では飛ばす)
            self.skipTest("BudouX が無いため文節境界へ戻せません")
        if len(phrases) < 2:
            self.skipTest("文節境界が取れません")

    # カット 0 の語は区間の終端で終わらせる (実機の _clamp_word_to_cut と同じ)。
    # 区間の中に余りを残すと、その余りが実効の間として数えられて
    # paused / glued の向きが変わり、cut_break の判定を確かめられない。
    #
    # tail_len: 末尾 1 語の長さ (秒)。置いていく音の長さの上限を試すために使う。
    def _words(self, tail_len=0.2):
        words = []
        at = 0.0
        step = (5.0 - tail_len) / (len(self._HEAD) - 1)
        for text in self._HEAD[:-1]:
            words.append(_word(round(at, 4), round(at + step, 4), text))
            at += step
        words.append(_word(round(5.0 - tail_len, 4), 5.0, self._HEAD[-1]))
        at = 8.0
        for text in self._TAIL:
            words.append(_word(round(at, 4), round(at + 0.4, 4), text))
            at += 0.4
        return words

    # ① 本件の修正そのもの: 末尾が語の途中 (「眠」) で終わらない
    def test_the_first_telop_does_not_end_mid_word(self):
        out, count = _regroup(self._words(), self.FAR)

        self.assertEqual(2, count)
        self.assertFalse(_plain(out[0]).endswith("眠"),
                         "次のテロップの頭文字が前の末尾に残ってはいけない")
        self.assertTrue(_plain(out[1]).startswith("眠たくて"),
                        "繰り越した文字は次のテロップの先頭へ付く")

    # ② R5 の要: 戻した後も 2 本目の開始がカット頭と一致する
    #    (ver8 resolve6 §2-1 / 20261203 R2 が避けた回帰)
    def test_the_second_telop_still_starts_at_the_cut_head(self):
        out, _count = _regroup(self._words(), self.FAR)

        self.assertAlmostEqual(8.0, out[1]["start"], places=3,
                               msg="繰り越した語はカット頭へ寄せる")
        self.assertLessEqual(out[0]["end"], 5.0, "1 本目はカット 0 で終わる")

    # ⑧ 繰り越した語の時刻がカット区間の中に収まっている
    def test_the_carried_word_is_clamped_into_the_cut(self):
        out, _count = _regroup(self._words(), self.FAR)
        first = out[1]["words"][0]

        self.assertEqual("眠", first["text"])
        self.assertGreaterEqual(float(first["start"]), 8.0)
        self.assertLessEqual(float(first["end"]), 13.0)

    # 文字を落とさない (本文を繋ぐと元の全文に戻る)
    def test_no_character_is_lost(self):
        words = self._words()
        out, _count = _regroup(words, self.FAR)

        self.assertEqual("".join(w["text"] for w in words),
                         "".join(_plain(item) for item in out))

    # ③ 上限を超える繰り越しは行わない (本文が変わらない)
    def test_a_long_carry_is_skipped(self):
        out, _count = _regroup(self._words(tail_len=1.2), self.FAR,
                               cut_carry_max_sec=0.4)

        self.assertTrue(_plain(out[0]).endswith("眠"),
                        "1.2 秒ぶんの音を置いていく繰り越しは見送る")

    # ④ 0 で 2026-12-03 午前 (20261203 R2) と同一
    def test_zero_restores_the_morning_behaviour(self):
        out, count = _regroup(self._words(), self.FAR, cut_carry_max_sec=0.0)

        self.assertEqual(2, count)
        self.assertTrue(_plain(out[0]).endswith("眠"))

    # 関数の既定は無効 (設定値は recognize_for_timeline が渡す / §4)
    def test_the_function_default_is_off(self):
        out, _count = subtitle_generator.regroup_items_by_length(
            [_item(self._words())], self.FAR,
            min_chars=16, max_chars=200,
            merge_max_pause_sec=0.20, split_min_pause_sec=0.35,
            split_max_pause_sec=1.0, cut_break_min_removed_sec=1.0,
            split_on_phrase_boundary=True, carry_on_boundary_break=True)

        self.assertTrue(_plain(out[0]).endswith("眠"),
                        "渡さなければ従来どおり (既存のテストを変えない)")

    # ⑤ carry_on_boundary_break = false では R5 も働かない (戻し自体を切っている)
    def test_it_follows_carry_on_boundary_break(self):
        out, _count = _regroup(self._words(), self.FAR,
                               carry_on_boundary_break=False)

        self.assertTrue(_plain(out[0]).endswith("眠"))

    # 文節境界が取れなければ従来どおり語境界で切る (安全側)
    def test_without_a_phrase_boundary_it_breaks_at_the_word(self):
        out, _count = _regroup(self._words(), self.FAR,
                               split_on_phrase_boundary=False)

        self.assertTrue(_plain(out[0]).endswith("眠"))

    # 戻した件数と見送った件数を数える (ログ用 / §5)
    def test_stats_counts_the_carries(self):
        stats = {}
        _out, _count = _regroup(self._words(), self.FAR, stats=stats)
        self.assertEqual(1, stats["phrase_carries"])
        self.assertEqual(0, stats["carry_skipped"])

        stats = {}
        _out, _count = _regroup(self._words(tail_len=1.2), self.FAR,
                                stats=stats)
        self.assertEqual(0, stats["phrase_carries"])
        self.assertEqual(1, stats["carry_skipped"])


class CutCarryRegressionTest(unittest.TestCase):
    """既存の戻しを壊していないこと (§6 の ⑥⑦)"""

    FAR = [(0.0, 5.0), (8.0, 13.0)]
    _HEAD = ["目標", "速度", "と", "ライン", "まで", "の", "距離", "が",
             "表示", "される", "から", "よく", "見る", "んだ", "ゲ"]
    _TAIL = ["ーム", "の", "指示", "無視", "か"]

    def setUp(self):
        try:
            subtitle_generator._get_budoux_parser()
        except Exception:  # noqa: BLE001
            self.skipTest("BudouX が無いため文節境界へ戻せません")

    def _words(self, keep_segments, tail_start):
        head_end = float(keep_segments[0][1])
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

    # ⑥ 実効の間がある区切り (paused / torn) では戻さない (ver14 §2.2 の回帰)
    def test_a_real_pause_is_not_carried(self):
        # 取り除いた無音は 0.1 秒だけ (= cut_break は立たない)。
        # 残す区間の中に 1.2 秒の余りを残し、実効の間を作る。
        keep = [(0.0, 6.2), (6.3, 11.3)]
        words = self._words(keep, 7.5)
        words[len(self._HEAD) - 1]["end"] = 5.0  # カット 0 の中で 1.2 秒空ける
        out, count = _regroup(words, keep)

        self.assertEqual(2, count)
        self.assertTrue(_plain(out[0]).endswith("ゲ"),
                        "実効の間がある区切りでは本文を動かさない")

    # ⑦ 上限超過 (over) の戻しは従来どおり (G3 の回帰)
    def test_over_the_limit_still_carries(self):
        keep = [(0.0, 13.0)]   # カットが 1 つ = cut_break は立たない
        words = self._words(keep, 5.0)
        out, count = _regroup(words, keep, max_chars=30)

        self.assertGreaterEqual(count, 2)
        self.assertFalse(_plain(out[0]).endswith("ゲ"),
                         "上限超過の戻しは R5 と無関係に効く")

    # 浅いカット頭の戻しも従来どおり (ver14 R2 の成果を保つ)
    def test_a_shallow_cut_head_still_carries(self):
        keep = [(0.0, 5.0), (5.7, 10.7)]
        out, count = _regroup(self._words(keep, 5.7), keep, max_chars=30)

        self.assertEqual(2, count)
        self.assertFalse(_plain(out[0]).endswith("ゲ"))


class CutCarryKeepsNodePositionsTest(unittest.TestCase):
    """既存のノード開始位置を動かさない (§12.2 / 利用者の要件)"""

    # 「繰り越した 1〜2 文字を次のテロップの文字数へ数えると、後ろの区切りが
    #  1 語ぶん前へ動く」ことを実際に起こす素材 (無作為探索で見つけたもの)。
    #  数えなければ R5 の有無で開始位置が完全に一致する。
    CUTS = [(0.0, 3.817), (5.371, 8.531), (10.622, 12.651)]
    WORDS = [
        ("ね", 0.2, 0.5487), ("出", 0.5487, 0.8497), ("全", 0.8497, 1.141),
        ("けど", 1.141, 1.6378), ("無理", 1.6378, 1.8733), ("が", 1.8733, 2.2174),
        ("から", 2.2174, 2.4309), ("無理", 2.4309, 2.7579), ("か", 2.7579, 3.1448),
        ("か", 3.1448, 3.5525), ("タイム", 3.5525, 3.7528),
        ("無視", 5.3708, 5.8324), ("タイム", 5.8324, 6.2009), ("全", 6.2009, 6.5673),
        ("か", 6.5673, 6.8879), ("が", 6.8879, 7.3463), ("が", 7.3463, 7.7587),
        ("たぶん", 7.7587, 8.053), ("無理", 8.053, 8.2967),
        ("よ", 10.8224, 11.2722), ("の", 11.2722, 11.6618),
        ("思う", 11.6618, 12.0515), ("眠", 12.0515, 12.4332),
    ]

    def setUp(self):
        try:
            subtitle_generator._get_budoux_parser()
        except Exception:  # noqa: BLE001
            self.skipTest("BudouX が無いため文節境界へ戻せません")

    def _run(self, sec):
        words = [_word(s, e, t) for t, s, e in self.WORDS]
        stats = {}
        items, _count = subtitle_generator.regroup_items_by_length(
            [_item(words)], self.CUTS,
            min_chars=16, max_chars=40,
            merge_max_pause_sec=0.20, split_min_pause_sec=0.35,
            split_max_pause_sec=1.0, cut_break_min_removed_sec=1.0,
            split_on_phrase_boundary=True, carry_on_boundary_break=True,
            pause_basis="effective", cut_carry_max_sec=sec, stats=stats)
        return items, stats

    # この素材で R5 が実際に働いていること (働かなければ下の比較に意味が無い)
    def test_the_material_actually_carries(self):
        _items, stats = self._run(0.4)

        self.assertGreaterEqual(stats["phrase_carries"], 1)

    # R5 の有無でノード数と開始位置が完全に一致すること。
    # 繰り越した文字を長さの予算へ数えると 2 本 → 3 本に増える
    # (開始 10.8224 のノードが増える)。
    def test_the_node_starts_are_unchanged(self):
        before, _s = self._run(0.0)
        after, _s = self._run(0.4)

        self.assertEqual(len(before), len(after), "ノード数を変えてはいけない")
        self.assertEqual([round(i["start"], 4) for i in before],
                         [round(i["start"], 4) for i in after],
                         "既存のノード開始位置を変えてはいけない")

    # 動いたのは本文だけ (= R5 の目的)
    def test_only_the_text_moves(self):
        before, _s = self._run(0.0)
        after, _s = self._run(0.4)

        self.assertNotEqual([_plain(i) for i in before],
                            [_plain(i) for i in after])
        self.assertEqual("".join(_plain(i) for i in before),
                         "".join(_plain(i) for i in after))

    # 繰り越し分は下限文字数にも数えない。
    # 2 本目は「繰り越した分 + R5 なしのときの本文」になるので、
    # 繰り越した分を引いた長さが R5 なしのときと同じになる。
    def test_the_carried_text_is_not_counted_towards_the_minimum(self):
        before, _s = self._run(0.0)
        after, _s = self._run(0.4)
        plain_before = _plain(before[1])
        plain_after = _plain(after[1])

        self.assertTrue(plain_after.endswith(plain_before),
                        "2 本目は繰り越した分が頭に付いただけ: %s / %s"
                        % (plain_after, plain_before))
        carried = len(plain_after) - len(plain_before)
        self.assertGreater(carried, 0, "この素材では繰り越しが起きる")
        # 予算に数えているのは繰り越し分を除いた本文だけ
        self.assertEqual(len(plain_before), len(plain_after) - carried)


class CutCarrySettingTest(unittest.TestCase):
    """出荷する既定 (§4)"""

    def test_the_shipped_default(self):
        import io
        import json

        from src.settings.settings_window import DEFAULT_SETTINGS

        self.assertEqual(0.4, DEFAULT_SETTINGS["subtitle"]["cut_carry_max_sec"])
        path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "src", "settings", "setting.json")
        with io.open(path, encoding="utf-8") as handle:
            saved = json.load(handle)
        self.assertEqual(0.4, saved["subtitle"]["cut_carry_max_sec"])

    # 設定が無い古い setting.json でも既定で動く (後方互換)
    def test_a_missing_key_falls_back_to_the_default(self):
        self.assertEqual(0.4, subtitle_generator._DEFAULT_CUT_CARRY_MAX_SEC)


class LimitCutCarryTest(unittest.TestCase):
    """_limit_cut_carry 単体 (§3.3)"""

    def test_it_measures_the_sound_left_behind(self):
        buf = [_word(0.0, 1.0, "あ"), _word(1.0, 1.3, "い"),
               _word(1.3, 1.5, "う")]

        # 末尾 2 語 (1.0〜1.5 = 0.5 秒) を置いていく
        self.assertEqual(0, subtitle_generator._limit_cut_carry(buf, 2, 0.4))
        self.assertEqual(2, subtitle_generator._limit_cut_carry(buf, 2, 0.5))
        # 末尾 1 語 (1.3〜1.5 = 0.2 秒)
        self.assertEqual(1, subtitle_generator._limit_cut_carry(buf, 1, 0.4))

    def test_zero_or_no_carry_is_off(self):
        buf = [_word(0.0, 1.0, "あ"), _word(1.0, 1.2, "い")]

        self.assertEqual(0, subtitle_generator._limit_cut_carry(buf, 1, 0.0))
        self.assertEqual(0, subtitle_generator._limit_cut_carry(buf, 0, 0.4))


if __name__ == "__main__":
    unittest.main()
