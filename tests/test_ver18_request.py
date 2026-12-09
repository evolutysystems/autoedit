# A2・A3 指示の読み替えと実現度 (ver18 resolve1 §3 / §4)
# 実行: python -m unittest discover -s tests
#
# 重点:
#   ・A3-1 状態語で kind へ当たる / 見出しが先に当たる / 章の名前は落とさない /
#          `state_words={}` で従来どおり missing / `resolved` (AI の答え) が最優先
#   ・A3-2 2 段目の応答が正規化される (聞いた語以外・範囲外の番号を捨てる)
#   ・A2-2 「残す」系の語を含むのに区間 0 件かを**文字だけ**で見当を付ける
#   ・A2-3 実現度の行に 規則 / 見つからない / 無音カットなし が出る
import unittest

from src.ai import plan_schema, request_spans as rs, user_request

_SEGMENTS = [
    {"start": 0.0, "end": 600.0, "label": "雑談", "kind": "talk"},
    {"start": 600.0, "end": 2400.0, "label": "フリー走行 (FP1)", "kind": "match"},
    {"start": 2400.0, "end": 4200.0, "label": "予選 Q1", "kind": "match"},
    {"start": 4200.0, "end": 5000.0, "label": "メニュー", "kind": "menu"},
    {"start": 5000.0, "end": 7200.0, "label": "ＳＰＲＩＮＴ", "kind": "match"},
]
_ALIASES = {"予選": ["qualifying", "q1"], "決勝": ["race", "final"],
            "スプリント": ["sprint"], "フリー走行": ["practice", "fp1"]}


def _span(value, action="keep_full", by="name"):
    return {"action": action, "match": {"by": by, "value": value}}


def _ranges(result):
    return [(item["start"], item["end"]) for item in result["fixed"]]


class StateWordTest(unittest.TestCase):

    # 2026-12-07 の指示「運転シーン」が kind=match の区間へ当たる
    def test_driving_matches_the_match_kind(self):
        out = rs.resolve_spans([_span("運転シーン")], _SEGMENTS, 7200.0, _ALIASES)

        self.assertEqual([(600.0, 4200.0), (5000.0, 7200.0)], _ranges(out))
        self.assertEqual(["state"], sorted({i["by"] for i in out["fixed"]}))
        self.assertEqual([], out["missing"])

    # 2026-12-05 の指示「車が走っているシーン」も当たる
    def test_running_phrase_matches(self):
        out = rs.resolve_spans([_span("車が走っているシーン")], _SEGMENTS, 7200.0,
                               _ALIASES)

        self.assertEqual([(600.0, 4200.0), (5000.0, 7200.0)], _ranges(out))

    # 2026-12-08 02:17 の指示「車のコクピットのシーン」も当たる
    # (この語が当たらなかったのが 12-08 の実行の直接の原因 / resolve1 §17.1)
    def test_cockpit_matches(self):
        for value in ("車のコクピットのシーンは残して", "コクピット視点",
                      "車載視点", "走行シーン", "走行しているシーン"):
            out = rs.resolve_spans([_span(value)], _SEGMENTS, 7200.0, _ALIASES)
            self.assertEqual([(600.0, 4200.0), (5000.0, 7200.0)], _ranges(out),
                             value)

    # 「走行」を表へ戻しても「フリー走行」は章の名前として扱う
    # (別名表に載っているため状態語より先に見出しへ当たる)
    def test_free_practice_still_goes_to_the_label(self):
        out = rs.resolve_spans([_span("フリー走行")], _SEGMENTS, 7200.0, _ALIASES)

        self.assertEqual([(600.0, 2400.0)], _ranges(out))
        self.assertEqual(["name"], [i["by"] for i in out["fixed"]])

    # 雑談・メニューも状態語で引ける
    def test_other_kinds(self):
        self.assertEqual([(0.0, 600.0)], _ranges(rs.resolve_spans(
            [_span("雑談しているところ")], _SEGMENTS, 7200.0, _ALIASES)))
        self.assertEqual([(4200.0, 5000.0)], _ranges(rs.resolve_spans(
            [_span("待機中")], _SEGMENTS, 7200.0, _ALIASES)))

    # **見出しが先に当たる** (状態語で上書きしない)
    def test_label_wins_over_the_state_word(self):
        out = rs.resolve_spans([_span("予選")], _SEGMENTS, 7200.0, _ALIASES)

        self.assertEqual([(2400.0, 4200.0)], _ranges(out))
        self.assertEqual(["name"], [i["by"] for i in out["fixed"]])

    # **章の名前は状態語へ落とさない** (「フィーチャーレース決勝」が
    # 「レース」で全プレイ区間に当たってしまうのを防ぐ)
    def test_chapter_name_is_not_a_state(self):
        out = rs.resolve_spans([_span("フィーチャーレース決勝")], _SEGMENTS, 7200.0,
                               _ALIASES)

        self.assertEqual([], out["fixed"])
        self.assertEqual(["フィーチャーレース決勝"],
                         [i["value"] for i in out["missing"]])

    # state_words={} で従来どおり missing (切り戻し)
    def test_empty_table_falls_back_to_missing(self):
        out = rs.resolve_spans([_span("運転シーン")], _SEGMENTS, 7200.0, _ALIASES,
                               state_words={})

        self.assertEqual([], out["fixed"])
        self.assertEqual(["運転シーン"], [i["value"] for i in out["missing"]])

    # 設定の表で差し替えられる
    def test_table_can_be_replaced(self):
        out = rs.resolve_spans([_span("ドライブ")], _SEGMENTS, 7200.0, _ALIASES,
                               state_words={"match": ["ドライブ"]})

        self.assertEqual([(600.0, 4200.0), (5000.0, 7200.0)], _ranges(out))

    # 表に無い語は missing のまま
    def test_unknown_word_is_missing(self):
        out = rs.resolve_spans([_span("ぜんぜん違う語")], _SEGMENTS, 7200.0,
                               _ALIASES)

        self.assertEqual([], out["fixed"])

    # state_kind は当たった kind を返す / 当たらなければ ""
    def test_state_kind(self):
        self.assertEqual("match", rs.state_kind("運転シーン"))
        self.assertEqual("talk", rs.state_kind("雑談"))
        self.assertEqual("", rs.state_kind("ぜんぜん違う語"))
        self.assertEqual("", rs.state_kind(""))

    # AI の答え (resolved) が状態語より先に効く
    def test_resolved_wins(self):
        out = rs.resolve_spans([_span("運転シーン")], _SEGMENTS, 7200.0, _ALIASES,
                               resolved={"運転シーン": [4]})

        self.assertEqual([(5000.0, 7200.0)], _ranges(out))
        self.assertEqual(["ai"], [i["by"] for i in out["fixed"]])

    # AI の答えは**複数の区間**を指してよい
    def test_resolved_can_point_to_many(self):
        out = rs.resolve_spans([_span("本編")], _SEGMENTS, 7200.0, _ALIASES,
                               resolved={"本編": [1, 2]})

        self.assertEqual([(600.0, 4200.0)], _ranges(out))

    # 範囲外の番号は捨てる (新しい秒を作らせない)
    def test_resolved_out_of_range_is_dropped(self):
        out = rs.resolve_spans([_span("ぜんぜん違う語")], _SEGMENTS, 7200.0,
                               _ALIASES, resolved={"ぜんぜん違う語": [99, -1]})

        self.assertEqual([], out["fixed"])

    # 状態語で当たる語は AI へ聞かない (2 段目の相手から外れる)
    def test_state_word_is_not_asked_to_the_ai(self):
        self.assertEqual([], rs.unmatched_values([_span("運転シーン")],
                                                 _SEGMENTS, _ALIASES))
        self.assertEqual(["フィーチャーレース決勝"],
                         rs.unmatched_values([_span("フィーチャーレース決勝")],
                                             _SEGMENTS, _ALIASES))


class ResolvedSchemaTest(unittest.TestCase):
    """A3-2 2 段目の応答の正規化 (ver18 resolve1 §4.2)"""

    def test_normalized(self):
        out = plan_schema.normalize_resolved_spans(
            {"matches": [{"value": "決勝", "indexes": [1, 2]}]},
            values=["決勝"], count=5)

        self.assertEqual({"決勝": [1, 2]}, out)

    # 聞いていない語は捨てる (AI に語を作らせない)
    def test_unknown_value_is_dropped(self):
        out = plan_schema.normalize_resolved_spans(
            {"matches": [{"value": "勝手に足した語", "indexes": [0]}]},
            values=["決勝"], count=5)

        self.assertEqual({}, out)

    # 地図の件数の外を指す番号は捨てる
    def test_out_of_range_index_is_dropped(self):
        out = plan_schema.normalize_resolved_spans(
            {"matches": [{"value": "決勝", "indexes": [0, 99, -1, "x"]}]},
            values=["決勝"], count=5)

        self.assertEqual({"決勝": [0]}, out)

    # 当てはまりが空の語は鍵ごと落とす
    def test_empty_match_is_dropped(self):
        out = plan_schema.normalize_resolved_spans(
            {"matches": [{"value": "決勝", "indexes": []}]},
            values=["決勝"], count=5)

        self.assertEqual({}, out)

    # 壊れた応答で落ちない
    def test_broken_payload(self):
        self.assertEqual({}, plan_schema.normalize_resolved_spans(None))
        self.assertEqual({}, plan_schema.normalize_resolved_spans({"matches": "x"}))
        self.assertEqual({}, plan_schema.normalize_resolved_spans(
            {"matches": [None, 1, {}]}))

    # スキーマが読める形で出る
    def test_schema_shape(self):
        schema = plan_schema.resolve_spans_schema()
        item = schema["properties"]["matches"]["items"]

        self.assertEqual(["matches"], schema["required"])
        self.assertEqual({"value", "indexes"}, set(item["properties"]))


class SpanRequestHintTest(unittest.TestCase):
    """A2-2 「残す」と言ったのに区間 0 件 (ver18 resolve1 §3.2)"""

    # 「残す」系の語を含み、区間が 0 件なら True
    def test_keep_words_without_spans(self):
        for text in ("運転シーンはカットせず残して", "全部使ってほしい",
                     "そのままでいい", "ノーカットで", "切らないで"):
            self.assertIs(True, user_request.looks_like_span_request(text, []),
                          text)

    # 区間が取れていれば False (出す理由が無い)
    def test_with_spans_is_false(self):
        self.assertIs(False, user_request.looks_like_span_request(
            "運転シーンは残して", [_span("運転シーン")]))

    # 「残す」系の語が無ければ False
    def test_other_text_is_false(self):
        for text in ("テロップを大きくして", "縦動画も作って", ""):
            self.assertIs(False, user_request.looks_like_span_request(text, []),
                          text)

    # 見せる 1 行がある (画面とログで同じ文を使う)
    def test_hint_is_not_empty(self):
        self.assertTrue(user_request.span_request_hint())


class AchievementTest(unittest.TestCase):
    """A2-3 実現度を必ず残す (ver18 resolve1 §3.3)"""

    def test_new_counters(self):
        stats = rs.achievement(spans=[_span("運転シーン")], fixed=[], scenes=[],
                               rules=2, missing=1, no_cut_sec=120.0)

        self.assertEqual(2, stats["rules"])
        self.assertEqual(1, stats["missing"])
        self.assertEqual(120.0, stats["no_cut_sec"])
        self.assertEqual(1, stats["wanted"])
        self.assertEqual(0.0, stats["rate"])

    # 省略時は 0 (ver17 の呼び出しをそのまま通す)
    def test_defaults_are_zero(self):
        stats = rs.achievement(spans=[], fixed=[], scenes=[])

        self.assertEqual(0, stats["rules"])
        self.assertEqual(0, stats["missing"])
        self.assertEqual(0.0, stats["no_cut_sec"])

    # 1 行の文に新しい数が入る
    def test_line_has_the_new_counters(self):
        line = rs.achievement_line(
            rs.achievement(spans=[], fixed=[], scenes=[], rules=2, missing=1,
                           no_cut_sec=120.0))

        self.assertIn("規則 2 件", line)
        self.assertIn("見つからない 1 件", line)
        self.assertIn("無音カットなし 120s", line)

    # 古い形 (ver17 の 8 鍵) でも落ちない
    def test_old_stats_do_not_break_the_line(self):
        line = rs.achievement_line({
            "wanted": 1, "matched": 1, "matched_sec": 10.0, "planned": 1,
            "planned_sec": 10.0, "output_sec": 10.0, "rate": 1.0, "restored": 0})

        self.assertIn("規則 0 件", line)


if __name__ == "__main__":
    unittest.main()
