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
