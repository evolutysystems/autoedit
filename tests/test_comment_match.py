# 配信者が読み上げたチャットの判定 (R4 / docs/request/ver14/resolve1.md §4)
# 実行: python -m unittest discover -s tests
#
# 根拠 (docs/analyze/20261129_editor_fixes.md §5):
#   完成版のコメント枠 14 本は**全部**取得済みの chat_<id>.json に在る文で、
#   13 本は配信者のテロップ (S1) を移して本文を打ち直したものだった。
#   チャットは採点と AI の文脈では使っているのに、テロップには使っていなかった。
#
# 固定データは実測から採っている (VOD 2938816056 / チャット 94 件)。
# 外部依存なし (difflib / unicodedata だけ)。
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.archive import comment_match, comment_source


def _comment(offset, text, user="viewer", emotes=None, plain=None):
    row = {"offset_sec": offset, "user": user, "text": text, "emotes": emotes or []}
    if plain is not None:
        row["text_plain"] = plain

    return row


def _item(start, text, end=None):
    return {"start": start, "end": start + 2.0 if end is None else end,
            "text": text, "use": True, "role": "streamer"}


class CompareKeyTest(unittest.TestCase):
    """比較キーの作り方 (§4.2)"""

    # 全角英数は半角へ、大文字は小文字へ寄せる
    def test_nfkc_and_lowercase(self):
        self.assertEqual(comment_match.compare_key("Ｆ１"),
                         comment_match.compare_key("f1"))

    # 笑いの表記はチャット側にだけ付くため落とす
    def test_laughter_is_dropped(self):
        self.assertEqual(comment_match.compare_key("リトモにかってよｗｗｗ"),
                         comment_match.compare_key("リトモにかってよ"))

    # ASS の改行と空白・句読点は落とす
    def test_newlines_and_punctuation_are_dropped(self):
        self.assertEqual(
            comment_match.compare_key("シャラップ" + chr(92) + "Nって、言った。"),
            comment_match.compare_key("シャラップって言った"))

    # 本文そのものは書き換えない (キーを作るだけ)
    def test_it_does_not_touch_the_body(self):
        row = _comment(10.0, "あいうえおｗ")
        comment_match.compare_key(comment_match.comment_body(row))
        self.assertEqual("あいうえおｗ", row["text"])


class ContainedRatioTest(unittest.TestCase):
    """一致度の測り方 (§4.2)"""

    # 読み上げの前後に地の発話が付いていても下がらない (ここが ratio() との違い)
    def test_trailing_speech_does_not_lower_the_score(self):
        telop = comment_match.compare_key("メニュー曲が映画のやつなんですね多分ねそれね")
        chat = comment_match.compare_key("てか、メニュー曲が映画のやつなんですね")

        self.assertGreater(comment_match.contained_ratio(telop, chat), 0.85)

    def test_nothing_in_common_is_zero(self):
        self.assertEqual(0.0, comment_match.contained_ratio("あいうえお", ""))
        self.assertEqual(0.0, comment_match.contained_ratio("", "あいうえお"))


class FindReadAloudTest(unittest.TestCase):
    """読み上げの判定 (§4.2)"""

    # ⑩ 実測の読み上げを拾う。
    # チャットは読み上げより前に流れる (ここでは 11 秒前)。
    def test_the_measured_case_is_found(self):
        comments = [_comment(851.0, "チームの指示無視か"),
                    _comment(3263.0, "だってもうパーツなくてチームメイトの使ってるもん笑")]
        items = [_item(886.0, "ームの指示無視か"),
                 _item(3285.0, "だってもうパーツなくてチームメイトの使ってる")]

        found = comment_match.find_read_aloud(items, comments)

        self.assertEqual([0, 1], [row["index"] for row in found])
        self.assertEqual("チームの指示無視か", found[0]["text"])
        self.assertGreater(found[0]["ratio"], 0.8)
        self.assertEqual("viewer", found[0]["user"])

    # ⑪ 配信者自身の短い発話は min_chars で落ちる。
    # 完成版に残る「あ」「あと5秒」はチャットと同文だが配信者の発話である。
    def test_short_texts_are_refused(self):
        comments = [_comment(2655.0, "あと5秒！？"), _comment(2650.0, "あ")]
        items = [_item(2663.0, "あと5秒"), _item(2660.0, "あ")]

        self.assertEqual([], comment_match.find_read_aloud(items, comments))

    # ⑫ 時刻窓の外は拾わない (同じ定型文が別の場面で流れても当てない)
    def test_outside_the_time_window(self):
        comments = [_comment(100.0, "リトモにかってよお願いします")]
        far = comment_match.find_read_aloud(
            [_item(1000.0, "リトモにかってよお願いします")], comments)
        near = comment_match.find_read_aloud(
            [_item(150.0, "リトモにかってよお願いします")], comments)

        self.assertEqual([], far, "180 秒より前のチャットは当てない")
        self.assertEqual(1, len(near))

    # チャットが発話より後ろに流れすぎている場合も当てない
    def test_chat_too_far_after_the_speech(self):
        comments = [_comment(300.0, "リトモにかってよお願いします")]

        self.assertEqual([], comment_match.find_read_aloud(
            [_item(100.0, "リトモにかってよお願いします")], comments))

    # ⑬ 1 つのチャットを 2 本のテロップへ当てない
    def test_one_comment_is_used_once(self):
        comments = [_comment(100.0, "メニュー曲が映画のやつなんですね")]
        items = [_item(110.0, "メニュー曲が映画のやつなんですね"),
                 _item(120.0, "メニュー曲が映画のやつなんですね")]

        found = comment_match.find_read_aloud(items, comments)

        self.assertEqual(1, len(found))

    # ⑭ エモートだけのコメントは候補にならない (text_plain が空になる)
    def test_an_emote_only_comment_is_not_a_candidate(self):
        comments = [_comment(100.0, "Kappa", emotes=["25"], plain="")]

        self.assertEqual([], comment_match.find_read_aloud(
            [_item(110.0, "カッパカッパカッパ")], comments))

    # 素材の原点を足して VOD の秒へ直す (§4.4)
    def test_the_origin_shifts_the_speech_time(self):
        comments = [_comment(851.0, "チームの指示無視か")]
        items = [_item(35.0, "ームの指示無視か")]

        self.assertEqual([], comment_match.find_read_aloud(items, comments),
                         "原点なしでは窓の外")
        self.assertEqual(1, len(comment_match.find_read_aloud(
            items, comments, origin_sec=851.0)))

    # Timeline の軸へ写した items でも、呼び出し側の変換で合わせられる (§4.4)
    def test_a_custom_mapping_is_used(self):
        comments = [_comment(851.0, "チームの指示無視か")]
        items = [_item(10.0, "ームの指示無視か")]

        found = comment_match.find_read_aloud(
            items, comments, to_vod=lambda sec: 876.0 + float(sec))

        self.assertEqual(1, len(found))

    # mode="off" では何もしない (従来と完全に同一)
    def test_off_does_nothing(self):
        comments = [_comment(851.0, "チームの指示無視か")]
        items = [_item(886.0, "ームの指示無視か")]

        self.assertEqual([], comment_match.find_read_aloud(
            items, comments, cfg={"comment_match": {"mode": "off"}}))

    def test_no_comments_is_no_candidate(self):
        self.assertEqual([], comment_match.find_read_aloud(
            [_item(10.0, "あいうえおかきくけこ")], []))


class AttachTest(unittest.TestCase):
    """候補の当て方 (§4.3)"""

    def setUp(self):
        self.comments = [_comment(851.0, "チームの指示無視か", user="みっく")]
        self.items = [_item(886.0, "ームの指示無視か")]
        self.found = comment_match.find_read_aloud(self.items, self.comments)
        self.assertEqual(1, len(self.found))

    # 既定 (mark) は印だけ。本文も役割も触らない。
    # 誤検出 1 本で配信者の発言がコメント枠になるため、確定は利用者に任せる。
    def test_mark_only_adds_a_candidate(self):
        marked, applied = comment_match.attach(self.items, self.found)

        self.assertEqual((1, 0), (marked, applied))
        self.assertEqual("ームの指示無視か", self.items[0]["text"], "本文は触らない")
        self.assertEqual("streamer", self.items[0]["role"], "役割も触らない")
        candidate = self.items[0]["comment_candidate"]
        self.assertEqual("チームの指示無視か", candidate["text"])
        self.assertEqual(851.0, candidate["offset_sec"])
        self.assertEqual("みっく", candidate["user"])

    # apply は本文をチャット原文へ差し替え、コメント枠へ移す
    def test_apply_replaces_the_body(self):
        cfg = comment_match.config({"comment_match": {"mode": "apply"}})
        marked, applied = comment_match.attach(self.items, self.found, cfg)

        self.assertEqual((1, 1), (marked, applied))
        self.assertEqual("チームの指示無視か", self.items[0]["text"])
        self.assertEqual(comment_match.ROLE_COMMENT, self.items[0]["role"])

    # apply は別のしきい値で見る (自動で当てるほうが厳しい)
    def test_apply_respects_its_own_threshold(self):
        cfg = comment_match.config(
            {"comment_match": {"mode": "apply", "apply_min_ratio": 0.99}})
        marked, applied = comment_match.attach(self.items, self.found, cfg)

        self.assertEqual((1, 0), (marked, applied))
        self.assertEqual("ームの指示無視か", self.items[0]["text"])

    def test_off_attaches_nothing(self):
        cfg = comment_match.config({"comment_match": {"mode": "off"}})

        self.assertEqual((0, 0), comment_match.attach(self.items, self.found, cfg))
        self.assertNotIn("comment_candidate", self.items[0])


class OriginTest(unittest.TestCase):
    """候補が保存プロジェクトまで残ること (§4.3 / §11.1)

    印だけ付ける既定 (mark) では本文も役割も変えないため、候補のデータが
    保存に残らないと編集画面が何も示せない。origin は word_confidence と同じ
    経路で JSON へ書かれ、開き直しても消えない。
    """

    def test_the_candidate_reaches_the_subtitle_clip(self):
        from src.archive import timeline_builder
        from src.timeline.model import TRACK_SUBTITLE, Timeline, Track

        timeline = Timeline(fps=60)
        track = Track("S1", TRACK_SUBTITLE, 1, name="Subtitle 1")
        items = [_item(1.0, "ームの指示無視か")]
        items[0]["comment_candidate"] = {"text": "チームの指示無視か",
                                        "offset_sec": 851.0, "ratio": 0.89,
                                        "user": "みっく"}

        timeline_builder.append_subtitles(
            timeline, track, items, 0.0, 10.0, [(0.0, 10.0)], "m1", 1)

        self.assertEqual(1, len(track.clips))
        candidate = track.clips[0].origin["comment_candidate"]
        self.assertEqual("チームの指示無視か", candidate["text"])
        self.assertEqual(851.0, candidate["offset_sec"])
        # 本文と役割はそのまま (mark は印だけ)
        self.assertEqual("ームの指示無視か", track.clips[0].text)
        self.assertEqual("streamer", track.clips[0].role)
        # 保存の形 (to_dict) にも残る
        self.assertIn("comment_candidate",
                      track.clips[0].to_dict()["origin"])

    # 候補が無いときは origin へ余計なキーを足さない (従来と同一)
    def test_without_a_candidate_the_origin_is_unchanged(self):
        from src.archive import timeline_builder
        from src.timeline.model import TRACK_SUBTITLE, Timeline, Track

        timeline = Timeline(fps=60)
        track = Track("S1", TRACK_SUBTITLE, 1, name="Subtitle 1")
        timeline_builder.append_subtitles(
            timeline, track, [_item(1.0, "あいうえお")], 0.0, 10.0,
            [(0.0, 10.0)], "m1", 1)

        self.assertNotIn("comment_candidate", track.clips[0].origin)


class MarkReadAloudTest(unittest.TestCase):
    """clip_writer._mark_read_aloud の時間軸の戻し (R4 / docs/error/20261203/resolve.md §6)

    items の時刻は**無音カット後の軸**、チャットの offset_sec は **VOD の秒**。
    突き合わせには「カット後の秒 → 素材内の秒 (keep_segments) → VOD の秒」の
    2 段の戻しが要る。TimeMap.to_source は **(media_id, 秒) のタプル**を返すため、
    float() へ直接渡すと TypeError になり、_mark_read_aloud の except が握って
    **候補が 1 件も出ないまま処理が続いていた** (2026-12-02 の実行で
    8 クリップ × 3 プリセット = 16 回すべて失敗)。
    """

    # 素材 20 秒のうち [0,5) と [15,20) を残す = カット後の 5.0s は素材の 15.0s
    KEEP = [(0.0, 5.0), (15.0, 20.0)]
    SETTINGS = {"comment_match": {"mode": "mark", "min_ratio": 0.6,
                                  "min_chars": 8,
                                  "window_before_sec": 180,
                                  "window_after_sec": 20}}

    def _mark(self, items, comments, keep=None, media_vod_start=1000.0):
        from src.archive import clip_writer

        clip_writer._mark_read_aloud(
            items, comments, self.SETTINGS,
            self.KEEP if keep is None else keep, media_vod_start, 0)

        return items

    # カットを跨いだ側のテロップでも候補が付く (タプルの取り違えの回帰)
    def test_the_candidate_is_found_after_the_cut(self):
        # カット後 5.0s = 素材 15.0s = VOD 1015.0s。チャットはその少し前。
        items = [_item(5.0, "ームの指示無視か")]
        comments = [_comment(1010.0, "チームの指示無視か")]
        self._mark(items, comments)

        self.assertIn("comment_candidate", items[0],
                      "to_source のタプルを取り違えると候補が 0 件になる")
        self.assertEqual("チームの指示無視か",
                         items[0]["comment_candidate"]["text"])

    # 窓の外のチャットは拾わない (= 時刻の戻しが本当に効いている)
    #
    # 戻しが壊れて「カット後の秒 + 原点」(= VOD 1005.0s) で測ると、
    # VOD 1200.0s のチャットは窓 (前 180s / 後 20s) の外なので拾えない。
    # 正しく素材時間へ戻せば 1015.0s になり、1200.0s はやはり窓の外。
    # 逆に 1190.0s のチャットは正しい戻しでも窓の外である。
    def test_a_comment_outside_the_window_is_ignored(self):
        items = [_item(5.0, "ームの指示無視か")]
        self._mark(items, [_comment(1200.0, "チームの指示無視か")])

        self.assertNotIn("comment_candidate", items[0])

    # 戻しの値そのものを確かめる (カット前後で 10 秒ぶん消えている)
    def test_the_two_step_conversion(self):
        from src.archive import clip_writer
        from src.timeline.timemap import TimeMap

        time_map = TimeMap.from_segments(self.KEEP)
        self.assertEqual((None, 2.0), time_map.to_source(2.0), "カット 0 の中")
        self.assertEqual((None, 16.0), time_map.to_source(6.0),
                         "カット後 6.0s = 素材 16.0s (10 秒ぶん消えている)")
        # 写せない時刻 (残す区間の外) では None が返り、to_vod も None を返す
        self.assertIsNone(time_map.to_source(99.0))
        self.assertTrue(hasattr(clip_writer, "_mark_read_aloud"))

    # keep_segments が無い (無音カット OFF) ときは原点を足すだけ = 従来と同一
    def test_without_keep_segments_only_the_origin_is_added(self):
        items = [_item(5.0, "ームの指示無視か")]
        self._mark(items, [_comment(1004.0, "チームの指示無視か")], keep=[])

        self.assertIn("comment_candidate", items[0])

    # 写せない時刻のテロップが混ざっても落ちない (None を飛ばす)
    def test_an_unmappable_item_is_skipped(self):
        items = [_item(99.0, "のせられない時刻のテロップ"),
                 _item(5.0, "ームの指示無視か")]
        self._mark(items, [_comment(1010.0, "チームの指示無視か")])

        self.assertNotIn("comment_candidate", items[0])
        self.assertIn("comment_candidate", items[1])


class ConfigTest(unittest.TestCase):
    """設定の読み方と出荷する既定 (§7)"""

    def test_defaults(self):
        cfg = comment_match.config({})

        self.assertEqual(comment_match.MODE_MARK, cfg["mode"])
        self.assertEqual(8, cfg["min_chars"])
        self.assertEqual(180.0, cfg["window_before_sec"])

    # 知らない語は既定 (mark) へ落ちる。自動適用へ勝手に上がらないこと。
    def test_an_unknown_mode_falls_back_to_mark(self):
        for value in ("", "ぜんぶ", None):
            self.assertEqual(comment_match.MODE_MARK,
                             comment_match.config({"comment_match": {"mode": value}})["mode"])

    def test_the_shipped_defaults_match(self):
        import io
        import json

        from src.settings.settings_window import DEFAULT_SETTINGS

        path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "src", "settings", "setting.json")
        with io.open(path, encoding="utf-8") as handle:
            saved = json.load(handle)

        self.assertEqual(DEFAULT_SETTINGS["comment_match"]["mode"],
                         saved["comment_match"]["mode"])
        self.assertEqual(comment_match.MODE_MARK,
                         DEFAULT_SETTINGS["comment_match"]["mode"])
        for key, value in comment_match.DEFAULTS.items():
            self.assertEqual(value, DEFAULT_SETTINGS["comment_match"][key], key)
            self.assertEqual(value, saved["comment_match"][key], key)


class CommentSourceTest(unittest.TestCase):
    """比較用の本文 text_plain (§4.2) とチャットの置き場 (§4.4)"""

    # エモートの断片は比較用の本文から外す。採点が見る text は変えない。
    def test_emote_fragments_are_excluded_from_text_plain(self):
        raw = [{"contentOffsetSeconds": 12.5,
                "commenter": {"displayName": "u"},
                "message": {"fragments": [
                    {"text": "すごい"},
                    {"text": "Kappa", "emote": {"emoteID": "25"}},
                    {"text": "ね"}]}}]

        rows = comment_source.normalize_comments(raw)

        self.assertEqual("すごいKappaね", rows[0]["text"], "採点の集計は従来どおり")
        self.assertEqual("すごいね", rows[0]["text_plain"])
        self.assertEqual(["25"], rows[0]["emotes"])

    # 古いデータ (内部形式) では text をそのまま使う
    def test_the_internal_format_falls_back_to_text(self):
        rows = comment_source.normalize_comments(
            [{"offset_sec": 1.0, "user": "u", "text": "あいうえお"}])

        self.assertEqual("あいうえお", rows[0]["text_plain"])

    # チャット JSON は素材 (VOD) の隣の chat_<id>.json
    def test_chat_path_is_next_to_the_vod(self):
        path = comment_source.chat_path_for(os.path.join("work", "v123.mp4"), "123")

        self.assertEqual(os.path.join(os.path.abspath("work"), "chat_123.json"), path)

    def test_chat_path_needs_both(self):
        self.assertEqual("", comment_source.chat_path_for("work/v.mp4", ""))
        self.assertEqual("", comment_source.chat_path_for("", "123"))

    # 読めなければ空配列 = 候補なしで続ける (採点と同じ方針)
    def test_a_missing_chat_is_an_empty_list(self):
        self.assertEqual([], comment_source.load_for_vod("nope/v.mp4", "123"))


if __name__ == "__main__":
    unittest.main()
