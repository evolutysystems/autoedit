# 配信カテゴリーの取得と判定 (src/archive/category.py・twitch_source.video_meta)
# 実行: python -m unittest discover -s tests
# 重点 (ver15 resolve1 §11):
#   ・twitch-dl の応答 (実測した形) から title / game / chapters を読めること
#   ・章 (ゲーム切替) の ms → 秒の変換と並び
#   ・判定の順序 ids → names → keywords → AI → default
#   ・未知のゲームは推測で寄せず default_genre になること
#   ・章の隙間が配信全体のゲームで埋まること
import unittest

from src.archive import category, config, twitch_source

# 実測した twitch-dl info --json の抜粋 (2026-12-03 / F1 25 の配信)。
# 余計な鍵は落としてある。game.id は文字列で来る。
_INFO = {
    "id": "2600000001",
    "title": "F1 25 ランク戦",
    "lengthSeconds": 7200,
    "broadcastType": "ARCHIVE",
    "game": {"id": "93798731", "name": "F1 25"},
    "chapters": [
        {"positionMilliseconds": 0, "durationMilliseconds": 3600000,
         "description": "F1 25", "game": {"id": "93798731", "name": "F1 25"}},
        {"positionMilliseconds": 3600000, "durationMilliseconds": 1800000,
         "description": "Just Chatting",
         "game": {"id": "509658", "name": "Just Chatting"}},
    ],
}


class VideoMetaTest(unittest.TestCase):

    # data を渡すと通信しない (download_vod は画質一覧と同じ 1 応答を使い回す)
    def test_reads_the_measured_response(self):
        meta = twitch_source.video_meta("2600000001", data=_INFO)

        self.assertEqual("2600000001", meta["video_id"])
        self.assertEqual("F1 25 ランク戦", meta["title"])
        self.assertEqual("F1 25", meta["game"])
        self.assertEqual("93798731", meta["game_id"])
        self.assertEqual(7200.0, meta["length_sec"])
        self.assertEqual("ARCHIVE", meta["broadcast_type"])

    # ms → 秒。尺でクランプし、start 昇順で返す
    def test_chapters_are_seconds(self):
        meta = twitch_source.video_meta("v", data=_INFO)

        self.assertEqual([(0.0, 3600.0, "F1 25"), (3600.0, 5400.0, "Just Chatting")],
                         [(c["start"], c["end"], c["game"]) for c in meta["chapters"]])
        self.assertEqual(["93798731", "509658"],
                         [c["game_id"] for c in meta["chapters"]])

    # 壊れた応答で落ちない (カテゴリーが無い配信もある)
    def test_broken_response_is_empty(self):
        meta = twitch_source.video_meta("v", data={"id": "v"})
        self.assertEqual("", meta["game"])
        self.assertEqual([], meta["chapters"])


class GenreOfTest(unittest.TestCase):

    def setUp(self):
        self.cfg = config.category_config({})

    # ids が最優先 (同じ名前のゲームが複数あっても id で決まる)
    def test_id_wins(self):
        genre, how = category.genre_of("まったく知らないゲーム", "93798731", cfg=self.cfg)

        self.assertEqual((category.GENRE_RACE, category.BY_ID), (genre, how))

    # 名前は完全一致 (大小・前後の空白・全角は normalize_name が吸収する)
    def test_name_match(self):
        self.assertEqual((category.GENRE_FPS, category.BY_NAME),
                         category.genre_of(" apex legends ", cfg=self.cfg))
        self.assertEqual((category.GENRE_MOBA, category.BY_NAME),
                         category.genre_of("League of Legends", cfg=self.cfg))
        self.assertEqual((category.GENRE_IRL, category.BY_NAME),
                         category.genre_of("Just Chatting", cfg=self.cfg))

    # 名前に無ければ部分一致 (毎年出る続編を拾う)
    def test_keyword_match(self):
        self.assertEqual((category.GENRE_FPS, category.BY_KEYWORD),
                         category.genre_of("Call of Duty: Black Ops 7", cfg=self.cfg))
        self.assertEqual((category.GENRE_RACE, category.BY_KEYWORD),
                         category.genre_of("Forza Horizon 6", cfg=self.cfg))

    # 未知は推測で寄せない (default_genre)
    def test_unknown_falls_back(self):
        genre, how = category.genre_of("Stardew Valley", cfg=self.cfg)

        self.assertEqual((category.GENRE_UNKNOWN, category.BY_DEFAULT), (genre, how))

    # AI へ聞くのは keywords で決まらなかったときだけ (既定は呼ばない)
    def test_ai_is_asked_last(self):
        asked = []

        def classify(name, game_id=""):
            asked.append(name)

            return {"genre": category.GENRE_FPS, "confidence": 0.9}

        cfg = config.category_config(
            {"archive": {"category": {"classify_with_ai": True}}})
        genre, how = category.genre_of("Apex Legends", cfg=cfg, classify=classify)
        self.assertEqual((category.GENRE_FPS, category.BY_NAME), (genre, how))
        self.assertEqual([], asked)

        genre, how = category.genre_of("知らないゲーム", cfg=cfg, classify=classify)
        self.assertEqual((category.GENRE_FPS, category.BY_AI), (genre, how))
        self.assertEqual(["知らないゲーム"], asked)

    # 確信度が足りない AI の答えは採らない
    def test_ai_low_confidence_is_rejected(self):
        cfg = config.category_config(
            {"archive": {"category": {"classify_with_ai": True}}})
        genre, how = category.genre_of(
            "知らないゲーム", cfg=cfg,
            classify=lambda name, game_id="": {"genre": "fps",
                                               "confidence": 0.2})

        self.assertEqual((category.GENRE_UNKNOWN, category.BY_DEFAULT), (genre, how))


class GenreTimelineTest(unittest.TestCase):

    def setUp(self):
        self.cfg = config.category_config({})
        self.meta = twitch_source.video_meta("v", data=_INFO)

    # 章がそのまま区間になる
    def test_chapters_become_spans(self):
        spans = category.genre_timeline(self.meta, 7200.0, cfg=self.cfg)

        self.assertEqual([(0.0, 3600.0, category.GENRE_RACE),
                          (3600.0, 5400.0, category.GENRE_IRL),
                          (5400.0, 7200.0, category.GENRE_RACE)],
                         [(s["start"], s["end"], s["genre"]) for s in spans])

    # 章の隙間は配信全体のゲームで埋まる (末尾の 5400-7200 も同じ規約)
    def test_gaps_use_the_whole_vod_game(self):
        self.assertEqual(category.GENRE_RACE,
                         category.genre_at(
                             category.genre_timeline(self.meta, 7200.0, cfg=self.cfg),
                             6000.0))

    # 章を使わない設定では 1 区間 (全長) になる
    def test_chapters_can_be_turned_off(self):
        cfg = config.category_config(
            {"archive": {"category": {"use_chapters": False}}})
        spans = category.genre_timeline(self.meta, 7200.0, cfg=cfg)

        self.assertEqual(1, len(spans))
        self.assertEqual(category.GENRE_RACE, spans[0]["genre"])

    # 章が無い配信は全長 1 区間
    def test_no_chapter_is_one_span(self):
        spans = category.genre_timeline({"game": "Apex Legends"}, 600.0, cfg=self.cfg)

        self.assertEqual([(0.0, 600.0, category.GENRE_FPS)],
                         [(s["start"], s["end"], s["genre"]) for s in spans])

    # 時刻からジャンルを引く (区間の外は default)
    def test_genre_at(self):
        spans = category.genre_timeline(self.meta, 7200.0, cfg=self.cfg)

        self.assertEqual(category.GENRE_RACE, category.genre_at(spans, 10.0))
        self.assertEqual(category.GENRE_IRL, category.genre_at(spans, 3700.0))
        self.assertEqual(category.GENRE_UNKNOWN, category.genre_at([], 10.0))

    # プロジェクトへ残す控え (§3.3)
    def test_to_project(self):
        spans = category.genre_timeline(self.meta, 7200.0, cfg=self.cfg)
        saved = category.to_project(self.meta, spans)

        self.assertEqual("F1 25", saved["game"])
        self.assertEqual("93798731", saved["game_id"])
        self.assertEqual(category.GENRE_RACE, saved["genre"])
        self.assertEqual(3, len(saved["spans"]))


class DefaultsAgreeTest(unittest.TestCase):

    # 設定画面の既定と archive/config.py の保険が同じ値であること
    def test_settings_window_defaults_match(self):
        from src.settings.settings_window import DEFAULT_SETTINGS

        archive = DEFAULT_SETTINGS["archive"]
        self.assertEqual(config.DEFAULT_CATEGORY, archive["category"])
        self.assertEqual(config.DEFAULT_KEEP_RULES, archive["keep_rules"])


if __name__ == "__main__":
    unittest.main()
