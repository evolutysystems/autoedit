# 指示の運び方 (payload と記録 / ver16 resolve1 §5.2 / §7)
# 実行: python -m unittest discover -s tests
#
# 要件:
#   ・前置き (system) は指示の有無で**1 バイトも変わらない** (使い回しを壊さない)
#   ・利用者の文は payload にだけ入る
#   ・指示が無い実行の payload は従来と完全に同一 (鍵そのものを足さない)
#   ・原文は plan とプロジェクトへ控える
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.ai import context_builder, planner, prompts, user_request
from src.ai.scene_finder import RankedScene
from src.archive import timeline_builder

_SETTINGS = {"ai": {"enabled": True}}
_ANALYSIS = {
    "duration": 600.0,
    "clips": [{"index": 1, "start": 0.0, "end": 60.0, "score": 70.0},
              {"index": 2, "start": 120.0, "end": 180.0, "score": 60.0}],
}


def _bundle(request=None):
    return context_builder.build(_ANALYSIS, _SETTINGS, source={"video_id": "v1"},
                                 request=request)


def _directive():
    return user_request.Directive(text="クラッシュ優先で",
                                  rules=["クラッシュの場面を優先して選ぶ"])


class PromptTest(unittest.TestCase):

    # 優先順位の 1 文は**常に**前置きへ入る (指示の有無で変わらない)
    def test_prefix_is_stable(self):
        for name in ("SCENE_EVAL", "PLAN", "EDIT_PLAN"):
            template = getattr(prompts, name)
            rendered = prompts.render(template, language="日本語", genre="fps",
                                      event_kinds="kill", event_guide="",
                                      max_reason_chars=60, max_rules=5,
                                      target="youtube_long", min_sec=840,
                                      max_sec=1200, max_scenes=12,
                                      subtitle_mode="key")
            self.assertIn("user_request", rendered)

    # 利用者の文は前置きへ連結しない (差し込み口そのものが無い)
    def test_user_text_is_not_in_the_prefix(self):
        rendered = prompts.render(prompts.PLAN, language="日本語",
                                  max_reason_chars=60, target="youtube_long",
                                  min_sec=840, max_sec=1200, max_scenes=12)
        self.assertNotIn("クラッシュ", rendered)


class BundleTest(unittest.TestCase):

    def test_payload(self):
        bundle = _bundle(_directive())
        self.assertEqual(bundle.request_payload(),
                         {"text": "クラッシュ優先で",
                          "rules": ["クラッシュの場面を優先して選ぶ"]})

    def test_without_request(self):
        self.assertIsNone(_bundle().request_payload())


class ScenePayloadTest(unittest.TestCase):

    def _payload(self, request=None):
        return context_builder.for_prompt(_bundle(request), _SETTINGS)

    # 指示があるときだけ user_request が付く
    def test_scene_eval(self):
        self.assertIn("user_request", self._payload(_directive()))
        self.assertNotIn("user_request", self._payload())

    # 指示を足しても他の鍵は増減しない
    def test_other_keys_are_same(self):
        plain = sorted(self._payload())
        withed = sorted(key for key in self._payload(_directive())
                        if key != "user_request")
        self.assertEqual(plain, withed)


_LIMITS = {"min_sec": 840, "max_sec": 1200, "max_scenes": 12}


def _scenes():
    return [RankedScene(index=1, start=0.0, end=60.0, scores={"funny": 70.0},
                        summary="要約", reason="理由", base_score=5.0,
                        evaluated=True)]


class PlanPayloadTest(unittest.TestCase):

    def test_plan(self):
        payload = planner._plan_payload(_bundle(_directive()), _scenes(), _LIMITS,
                                        "youtube_long")
        self.assertEqual(payload["user_request"]["text"], "クラッシュ優先で")
        plain = planner._plan_payload(_bundle(), _scenes(), _LIMITS, "youtube_long")
        self.assertNotIn("user_request", plain)
        # 指示を足しても他の鍵は増減しない
        self.assertEqual(sorted(plain),
                         sorted(key for key in payload if key != "user_request"))

    def test_edit(self):
        video_plan = {"title": "t", "concept": "c", "direction": {},
                      "sections": [{"scene_ref": 1, "start": 0.0, "end": 60.0,
                                    "reason": "r"}]}
        payload = planner._edit_payload(_bundle(_directive()), _scenes(), video_plan,
                                        "youtube_long")
        self.assertEqual(payload["user_request"]["text"], "クラッシュ優先で")
        self.assertNotIn("user_request",
                         planner._edit_payload(_bundle(), _scenes(), video_plan,
                                               "youtube_long"))


class RecordTest(unittest.TestCase):

    # plan へ原文を控える (構成の理由を後から読めるように)
    def test_plan_keeps_the_text(self):
        bundle = _bundle(_directive())
        plan = planner.fallback_edit_plan(
            bundle, [], {"title": "t", "concept": "c",
                         "sections": [{"start": 0.0, "end": 60.0}]},
            _SETTINGS, "youtube_long")
        self.assertEqual(plan["generated"]["user_request"], "クラッシュ優先で")

    def test_plan_without_request(self):
        plan = planner.fallback_edit_plan(
            _bundle(), [], {"title": "t", "concept": "c",
                            "sections": [{"start": 0.0, "end": 60.0}]},
            _SETTINGS, "youtube_long")
        self.assertNotIn("user_request", plan["generated"])

    # プロジェクトへ控える (原文と当てた設定の鍵だけ)
    def test_project_source(self):
        directive = _directive()
        directive.settings = [user_request.SettingChange(
            user_request.ALLOWED["subtitle.enabled"], False, True)]
        directive.persist = True
        trimmed = timeline_builder._trim_request(directive)
        self.assertEqual(trimmed["text"], "クラッシュ優先で")
        self.assertEqual(trimmed["settings"],
                         [{"key": "subtitle.enabled", "value": False}])
        self.assertIs(trimmed["persisted"], True)

    def test_project_source_without_request(self):
        self.assertEqual(timeline_builder._trim_request(None), {})
        self.assertEqual(
            timeline_builder._trim_request(user_request.Directive(text="")), {})

    # 断られた設定変更はプロジェクトへ残さない
    def test_project_source_declined(self):
        directive = _directive()
        directive.settings = [user_request.SettingChange(
            user_request.ALLOWED["subtitle.enabled"], False, True)]
        directive.settings_declined = True
        self.assertNotIn("settings", timeline_builder._trim_request(directive))


if __name__ == "__main__":
    unittest.main()
