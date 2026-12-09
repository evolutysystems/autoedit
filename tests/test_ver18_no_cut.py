# A1 シーン単位の「無音カットしない」(ver18 resolve1 §2)
# 実行: python -m unittest discover -s tests
#
# 重点:
#   ・`scenes[].no_cut` が真偽で正規化される / 書かれなければ false (従来と同一)
#   ・`edit_plan_schema` / `video_plan_schema` に鍵があり、required には入らない
#   ・`keep_events.from_scenes` が no_cut のシーンだけを保護区間の形で返す
#   ・V20 が指示 (fixed) 由来の印を書き戻し、上限超えは長いシーンから外す。
#     **シーンは落とさない** (落とすのは印だけ = 尺が縮むだけ)
import unittest

from src.ai import config as ai_config
from src.ai import plan_schema, plan_validator
from src.archive import keep_events


def _plan(scenes):
    return {
        "plan_version": plan_schema.PLAN_VERSION,
        "project": {"target": "youtube_long",
                    "source": {"kind": "twitch_vod", "video_id": "1"},
                    "canvas": {"orientation": "landscape"},
                    "duration_sec": 7200.0},
        "scenes": scenes, "subtitles": [], "sounds": [],
        "editing": {"subtitle": True, "vertical_crop": False,
                    "sound_effects": False},
        "notes": "",
    }


def _scene(index, start, end, no_cut=None, role="body"):
    scene = {"id": "s{0}".format(index), "source_start": start,
             "source_end": end, "role": role, "order": index, "reason": ""}
    if no_cut is not None:
        scene["no_cut"] = no_cut

    return scene


def _settings(max_total_sec=0, enabled=True, by_plan=True, max_sec=1200):
    return {"ai": {"plan": {
        "youtube_long": {"min_sec": 0, "max_sec": max_sec, "max_scenes": 12},
        "no_cut": {"enabled": enabled, "by_plan": by_plan,
                   "max_total_sec": max_total_sec}}}}


class SchemaTest(unittest.TestCase):

    # 書かれなければ false (ver17 までの plan をそのまま読める)
    def test_absent_no_cut_is_false(self):
        out, _notes = plan_schema.normalize(_plan([_scene(1, 0.0, 60.0)]),
                                            target="youtube_long")

        self.assertIs(False, out["scenes"][0]["no_cut"])

    # 真偽へ寄せる (文字列や数値で来ても落とさない)
    def test_no_cut_is_coerced_to_bool(self):
        for raw, wanted in ((True, True), (1, True), ("yes", True),
                            (False, False), (0, False), (None, False)):
            out, _notes = plan_schema.normalize(
                _plan([_scene(1, 0.0, 60.0, no_cut=raw)]), target="youtube_long")
            self.assertIs(wanted, out["scenes"][0]["no_cut"], repr(raw))

    # スキーマに鍵があり、**required には入らない**
    def test_schema_has_no_cut_but_not_required(self):
        scene = plan_schema.edit_plan_schema()["properties"]["scenes"]["items"]
        self.assertIn("no_cut", scene["properties"])
        self.assertNotIn("no_cut", scene.get("required") or [])

        section = (plan_schema.video_plan_schema()["properties"]["sections"]
                   ["items"])
        self.assertIn("no_cut", section["properties"])
        self.assertNotIn("no_cut", section.get("required") or [])

    # 構成 (section) の no_cut も正規化される (EditPlan へ引き継ぐ材料)
    def test_section_no_cut_is_normalized(self):
        payload = {"target": "youtube_long", "title": "t", "concept": "c",
                   "duration_sec": 60.0,
                   "sections": [{"role": "body", "scene_ref": 1, "start": 0.0,
                                 "end": 60.0, "reason": "", "no_cut": True},
                                {"role": "body", "scene_ref": 2, "start": 70.0,
                                 "end": 90.0, "reason": ""}],
                   "direction": {"subtitle": "full", "emphasis_scenes": [],
                                 "sound_effects": "light", "bgm": "none",
                                 "vertical_crop": False}}
        out, _notes = plan_schema.normalize_video_plan(payload, "youtube_long")

        self.assertEqual([True, False],
                         [row["no_cut"] for row in out["sections"]])


class FromScenesTest(unittest.TestCase):

    # no_cut のシーンだけを保護区間の形で返す
    def test_only_no_cut_scenes(self):
        out = keep_events.from_scenes([
            _scene(1, 0.0, 60.0, no_cut=True),
            _scene(2, 100.0, 160.0, no_cut=False),
            _scene(3, 200.0, 260.0, no_cut=True),
        ])

        self.assertEqual([(0.0, 60.0), (200.0, 260.0)],
                         [(row["start"], row["end"]) for row in out])
        self.assertEqual(["plan", "plan"], [row["source"] for row in out])

    # 印が無い plan では空 = 従来と完全に同一
    def test_no_marks_returns_empty(self):
        self.assertEqual([], keep_events.from_scenes([_scene(1, 0.0, 60.0)]))
        self.assertEqual([], keep_events.from_scenes(None))

    # 極短の区間は作らない
    def test_zero_length_is_skipped(self):
        self.assertEqual([], keep_events.from_scenes(
            [_scene(1, 10.0, 10.0, no_cut=True)]))

    # 出どころが編集画面で読める見出しになる (§2.7)
    def test_origin_has_a_label(self):
        self.assertEqual("構成", keep_events.label_of(keep_events.ORIGIN_PLAN))
        self.assertEqual("指示", keep_events.label_of(keep_events.ORIGIN_REQUEST))


class ValidatorTest(unittest.TestCase):

    def _validate(self, scenes, settings=None, fixed=None):
        return plan_validator.validate(
            _plan(scenes), duration_sec=7200.0,
            settings=settings or _settings(), target="youtube_long",
            fixed=fixed)

    # 上限を超えたら**長いシーンから**印を外す。シーンは落とさない
    def test_over_the_cap_drops_the_mark_not_the_scene(self):
        scenes = [_scene(1, 0.0, 300.0, no_cut=True),
                  _scene(2, 1000.0, 1100.0, no_cut=True)]
        out, report = self._validate(scenes, _settings(max_total_sec=200))

        self.assertEqual(2, len(out["scenes"]), "シーンは落とさない")
        self.assertEqual([False, True], [s["no_cut"] for s in out["scenes"]])
        self.assertIn("V20", [note["check"] for note in report.notes])

    # 指示 (fixed) に覆われたシーンは上限の対象外 (ver17 の決定)
    def test_fixed_origin_survives_the_cap(self):
        scenes = [_scene(1, 0.0, 300.0), _scene(2, 1000.0, 1100.0, no_cut=True)]
        out, _report = self._validate(
            scenes, _settings(max_total_sec=100),
            fixed=[{"start": 0.0, "end": 300.0, "label": "予選"}])
        marks = {s["id"]: s["no_cut"] for s in out["scenes"]}

        self.assertIs(True, marks["s1"], "指示由来は外さない")
        self.assertIs(False, marks["s2"], "構成由来は上限で外れる")

    # 指示に覆われたシーンへは印を**書き戻す** (§2.3 の ①)
    def test_fixed_scene_gets_the_mark(self):
        out, _report = self._validate(
            [_scene(1, 0.0, 300.0)], _settings(),
            fixed=[{"start": 0.0, "end": 300.0, "label": "予選"}])

        self.assertIs(True, out["scenes"][0]["no_cut"])

    # by_plan=false なら構成が立てた印を外す (A1 の効果を ① に限定する)
    def test_by_plan_false_drops_the_plan_mark(self):
        out, _report = self._validate([_scene(1, 0.0, 300.0, no_cut=True)],
                                      _settings(by_plan=False))

        self.assertIs(False, out["scenes"][0]["no_cut"])

    # enabled=false なら印を丸ごと無視する (切り戻し)
    def test_disabled_ignores_every_mark(self):
        out, _report = self._validate([_scene(1, 0.0, 300.0, no_cut=True)],
                                      _settings(enabled=False))

        self.assertIs(False, out["scenes"][0]["no_cut"])

    # 上限 0 = その出力先の max_sec を使う (§2.4)
    def test_zero_cap_falls_back_to_max_sec(self):
        self.assertEqual(
            1200.0, ai_config.no_cut_max_total_sec(_settings(max_total_sec=0),
                                                   "youtube_long"))
        self.assertEqual(
            600.0, ai_config.no_cut_max_total_sec(_settings(max_total_sec=600),
                                                  "youtube_long"))


class PlanOutputSecTest(unittest.TestCase):
    """C3-1 出力尺の見積もり (ver18 resolve1 §7.1)"""

    # 印の無いシーンは残存率で縮む
    def test_plain_scene_shrinks(self):
        self.assertEqual(50.0, ai_config.plan_output_sec(
            [_scene(1, 0.0, 100.0)], kept_ratio=0.5))

    # no_cut のシーンは素材の秒がそのまま出る
    def test_no_cut_scene_is_full(self):
        self.assertEqual(100.0, ai_config.plan_output_sec(
            [_scene(1, 0.0, 100.0, no_cut=True)], kept_ratio=0.5))

    # 保護に覆われた部分も縮まない
    def test_protected_part_is_full(self):
        self.assertEqual(100.0, ai_config.plan_output_sec(
            [_scene(1, 0.0, 100.0)], keeps=[{"start": 0.0, "end": 100.0}],
            kept_ratio=0.5))

    # 半分だけ覆われていれば半分だけ縮む (100 = 50 + 50 * 0.5)
    def test_partly_protected(self):
        self.assertEqual(75.0, ai_config.plan_output_sec(
            [_scene(1, 0.0, 100.0)], keeps=[(0.0, 50.0)], kept_ratio=0.5))

    # 残存率 1.0 では素材秒と同じ (従来の見方へ落ちる)
    def test_full_ratio_equals_source(self):
        self.assertEqual(100.0, ai_config.plan_output_sec(
            [_scene(1, 0.0, 100.0)], kept_ratio=1.0))

    # 空の plan は 0 (0 除算しない)
    def test_empty(self):
        self.assertEqual(0.0, ai_config.plan_output_sec([], kept_ratio=0.5))
        self.assertEqual(0.0, ai_config.plan_output_sec(None))


if __name__ == "__main__":
    unittest.main()
