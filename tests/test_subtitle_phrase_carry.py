# 間が無いのに切る区切りでは文節境界まで戻す (R2 / docs/request/ver14/resolve1.md §2)
# 実行: python -m unittest discover -s tests
#
# 実測した症状 (docs/analyze/20261129_editor_fixes.md §4):
#   文節境界への戻し (_phrase_carry) が**上限超過のときだけ**掛かっていたため、
#   下限文字数を満たした長いテロップの末尾がカット頭で割れていた。
#     AI 版  : …表示されるからよく見るんだゲ / ームの指示無視か
#     編集者 : …表示されるからよく見るんだ   / チームの指示無視か
#   編集者はこれを手で直していた (書き直し 22 本の中身はすべてこの修復)。
#
# BudouX を読めない環境では _phrase_carry が 0 を返すため、
# このテストは「戻し先が無ければ従来どおり」で通る。
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.modules import subtitle_generator

# 素材 30 秒のうち [0,5) と [10,15) を残す
_KEEP = [(0.0, 5.0), (10.0, 15.0)]

# カット 0 に入る語 (faster-whisper の word と同じ 1〜3 文字の粒度)
_HEAD = ["目標", "速度", "と", "ライン", "まで", "の", "距離", "が",
         "表示", "される", "から", "よく", "見る", "んだ", "ゲ"]
# カット 1 に入る語。「ゲーム」が語の途中で割れているのが症状
_TAIL = ["ーム", "の", "指示", "無視", "か"]


# カット 0 の末尾が head_end で終わる 1 本の認識セグメントを作る。
# head_end を 5.0 (カットの終端) に近づけると「実効の間が無い」状態になる。
def _item(head_end):
    words = []
    step = head_end / len(_HEAD)
    at = 0.0
    for text in _HEAD:
        words.append({"start": round(at, 4), "end": round(at + step, 4), "text": text})
        at += step
    words[-1]["end"] = head_end
    at = 10.0
    for text in _TAIL:
        words.append({"start": round(at, 4), "end": round(at + 0.3, 4), "text": text})
        at += 0.3

    return {"start": 0.0, "end": words[-1]["end"],
            "text": "".join(w["text"] for w in words), "words": words}


def _regroup(item, **kwargs):
    kwargs.setdefault("min_chars", 16)
    kwargs.setdefault("max_chars", 40)
    kwargs.setdefault("split_min_pause_sec", 0.35)
    kwargs.setdefault("merge_max_pause_sec", 0.20)
    kwargs.setdefault("split_max_pause_sec", 1.0)
    kwargs.setdefault("split_on_phrase_boundary", True)

    return subtitle_generator.regroup_items_by_length([item], _KEEP, **kwargs)


class BoundaryCarryTest(unittest.TestCase):
    """カット頭で切るときの戻し (§2.2)"""

    # 戻し先の文節境界が取れる環境でだけ意味のある確認をする
    def setUp(self):
        try:
            phrases = subtitle_generator._get_budoux_parser().parse(
                "".join(_HEAD))
        except Exception:  # noqa: BLE001 (BudouX が無い環境では飛ばす)
            self.skipTest("BudouX が無いため文節境界へ戻せません")
        if len(phrases) < 2:
            self.skipTest("文節に分かれないため戻し先がありません")

    # ⑤ カット頭の分断が文節境界へ戻る (実測の症状そのもの)
    #
    # 実効の間は 4.75→5.0 の 0.25 秒 (繋ぐ 0.20 以上・間で切る 0.35 未満) =
    # 「間は無いが切る」区切り。ここで戻すと「ゲ」が次のテロップへ繰り越され、
    # 「ゲームの指示無視か」が 1 語として残る。
    def test_a_cut_head_break_returns_to_the_phrase_boundary(self):
        out, count = _regroup(_item(4.75))
        texts = [e["text"] for e in out]

        self.assertEqual(2, count)
        self.assertFalse(texts[0].endswith("ゲ"), "語の途中で切らない")
        self.assertTrue(texts[1].startswith("ゲーム"), "「ゲーム」が 1 語で残る")
        self.assertEqual("".join(_HEAD) + "".join(_TAIL), "".join(texts),
                         "文字は 1 つも失わない")

    # carry_on_boundary_break=False で従来 (上限超過のときだけ戻す) に戻る
    def test_it_can_be_turned_off(self):
        out, _count = _regroup(_item(4.75), carry_on_boundary_break=False)
        texts = [e["text"] for e in out]

        self.assertTrue(texts[0].endswith("ゲ"), "従来は語の途中で切れていた")
        self.assertTrue(texts[1].startswith("ーム"))

    # ⑥ 実効の間がある区切りでは戻さない
    #
    # 戻すと本文が「間」をまたいで移動し、音と合わなくなる。
    # 実効の間 4.5→5.0 の 0.5 秒は「間で切る」0.35 を超えている。
    def test_a_real_pause_is_not_carried(self):
        out, _count = _regroup(_item(4.5))
        texts = [e["text"] for e in out]

        self.assertTrue(texts[0].endswith("ゲ"), "間があるので戻さない")

    # 上限超過での戻しは従来どおり効く (G3 の回帰)
    def test_over_the_limit_still_carries(self):
        out, _count = _regroup(_item(4.75), max_chars=24,
                               carry_on_boundary_break=False)
        texts = [e["text"] for e in out]

        self.assertEqual("".join(_HEAD) + "".join(_TAIL), "".join(texts))
        self.assertFalse(texts[0].endswith("よく"),
                         "上限超過では文節境界まで戻る (従来どおり)")

    # 文節境界への戻し自体を切っていれば何も戻さない (回帰)
    def test_phrase_boundary_off_keeps_the_word_break(self):
        out, _count = _regroup(_item(4.75), split_on_phrase_boundary=False)
        texts = [e["text"] for e in out]

        self.assertTrue(texts[0].endswith("ゲ"))


if __name__ == "__main__":
    unittest.main()
