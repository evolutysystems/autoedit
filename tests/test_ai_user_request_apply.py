# 指示の適用 (src/ai/user_request.py の形 B・形 C / ver16 resolve1 §5.3 / §6.4)
# 実行: python -m unittest discover -s tests
#
# 要件:
#   ・当てるのは**実行用のコピー**。元の設定は 1 つも変わらない
#   ・保護規則は off / 種類を外す / 種類だけ残す の 3 つ
#   ・断られた設定変更は当てない
#   ・読めない設定になったら当てる前へ戻す (実行を止めない)
import copy
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.ai import plan_schema, user_request
from src.archive import config as archive_config
from src.archive import keep_events

_SETTINGS = {
    "ai": {"enabled": True},
    "subtitle": {"enabled": True, "font_size": 48},
    "archive": {"scoring": {"top_n": 10}},
}


def _change(key, value):
    spec = user_request.ALLOWED[key]

    return user_request.SettingChange(spec, value,
                                      user_request._read(_SETTINGS, key))


class ApplyTest(unittest.TestCase):

    # 当てた先はコピーであり、元の設定は変わらない
    def test_original_is_untouched(self):
        before = copy.deepcopy(_SETTINGS)
        directive = user_request.Directive(text="テロップなしで")
        directive.settings = [_change("subtitle.enabled", False)]
        applied = directive.apply(_SETTINGS)
        self.assertIs(applied["subtitle"]["enabled"], False)
        self.assertEqual(_SETTINGS, before)
        self.assertIs(_SETTINGS["subtitle"]["enabled"], True)

    # 同じ節の他の値は残る (節ごと置き換えない)
    def test_siblings_remain(self):
        directive = user_request.Directive(text="テロップなしで")
        directive.settings = [_change("subtitle.enabled", False)]
        applied = directive.apply(_SETTINGS)
        self.assertEqual(applied["subtitle"]["font_size"], 48)

    # 無い節は作る
    def test_missing_branch_is_created(self):
        directive = user_request.Directive(text="効果音なしで")
        directive.settings = [_change("ai.sounds.enabled", False)]
        applied = directive.apply({"ai": {"enabled": True}})
        self.assertIs(applied["ai"]["sounds"]["enabled"], False)

    # 断られた設定変更は当てない (実行は続く)
    def test_declined_is_not_applied(self):
        directive = user_request.Directive(text="テロップなしで")
        directive.settings = [_change("subtitle.enabled", False)]
        directive.settings_declined = True
        applied = directive.apply(_SETTINGS)
        self.assertIs(applied["subtitle"]["enabled"], True)
        self.assertEqual(directive.applied_settings(), [])

    # 指示が文だけなら設定は変わらない
    def test_text_only(self):
        directive = user_request.Directive(text="テンポよく", rules=["短くつなぐ"])
        self.assertEqual(directive.apply(_SETTINGS), _SETTINGS)


class KeepOverrideTest(unittest.TestCase):

    def _rules(self, action, kinds=()):
        directive = user_request.Directive(
            text="x", keep={"action": action, "kinds": list(kinds)})
        applied = directive.apply(_SETTINGS)

        return archive_config.keep_rules_config(applied)

    # off: 保護そのものを止める
    def test_off(self):
        rules = self._rules(plan_schema.KEEP_OFF)
        self.assertIs(rules["enabled"], False)

    # 指定した種類を外す。**ジャンル規則そのものは壊さない**
    def test_drop_kinds(self):
        rules = self._rules(plan_schema.KEEP_DROP_KINDS, ["reaction"])
        self.assertIs(rules["enabled"], True)
        self.assertEqual(rules["drop_kinds"], ["reaction"])
        self.assertIn("reaction", rules["irl"]["events"])
        self.assertIn("kill", rules["fps"]["events"])

    # 指定した種類だけ残す
    def test_only_kinds(self):
        rules = self._rules(plan_schema.KEEP_ONLY_KINDS, ["crash"])
        self.assertEqual(rules["only_kinds"], ["crash"])
        self.assertEqual(rules["drop_kinds"], [])

    # 外した種類は保護区間として出てこない (ver15 の作りへ本当に効く)
    def test_protect_ranges_follow(self):
        events = [
            {"start": 100.0, "end": 104.0, "at": 102.0, "kind": "reaction",
             "genre": "fps", "score": 60.0},
            {"start": 200.0, "end": 204.0, "at": 202.0, "kind": "kill",
             "genre": "fps", "score": 70.0},
        ]
        plain = keep_events.to_protect_ranges(events, 600.0, _SETTINGS)
        self.assertEqual(len(plain), 2)

        dropped = user_request.Directive(
            text="x", keep={"action": plan_schema.KEEP_DROP_KINDS,
                            "kinds": ["reaction"]}).apply(_SETTINGS)
        ranges = keep_events.to_protect_ranges(events, 600.0, dropped)
        self.assertEqual(len(ranges), 1)
        self.assertEqual(ranges[0]["kinds"], ["kill"])

        only = user_request.Directive(
            text="x", keep={"action": plan_schema.KEEP_ONLY_KINDS,
                            "kinds": ["reaction"]}).apply(_SETTINGS)
        ranges = keep_events.to_protect_ranges(events, 600.0, only)
        self.assertEqual([item["kinds"] for item in ranges], [["reaction"]])

    # off はそもそも区間を作らせない (呼び出し側が enabled を見る)
    def test_off_disables(self):
        settings = user_request.Directive(
            text="x", keep={"action": plan_schema.KEEP_OFF}).apply(_SETTINGS)
        cfg = archive_config.keep_rules_config(settings)
        self.assertIs(archive_config.keep_rules_active(cfg, True), False)

    # 種類を書かない drop_kinds は何もしない (全部消さない)
    def test_drop_without_kinds(self):
        rules = self._rules(plan_schema.KEEP_DROP_KINDS, [])
        self.assertEqual(rules["drop_kinds"], [])
        self.assertIn("kill", rules["fps"]["events"])


class BrokenSettingsTest(unittest.TestCase):

    # 当てた結果を設定として読めなければ元へ戻す (実行は止めない)
    def test_unreadable_settings_fall_back(self):
        directive = user_request.Directive(text="x")
        directive.settings = [_change("archive.scoring.top_n", 5)]

        def _boom(_settings):
            raise ValueError("わざと失敗")

        original = user_request.ai_config.ai_config
        user_request.ai_config.ai_config = _boom
        try:
            applied = directive.apply(_SETTINGS)
        finally:
            user_request.ai_config.ai_config = original
        self.assertEqual(applied, _SETTINGS)


if __name__ == "__main__":
    unittest.main()
