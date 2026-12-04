# 指示で変えた設定の恒久保存 (src/ai/user_request.persist_into / ver16 resolve1 §6.3)
# 実行: python -m unittest discover -s tests
#
# 要件 (2026-12-03 の回答 Q1):
#   ・恒久を選んだときだけ保存する。既定は「この実行だけ」
#   ・**鍵を 1 つずつ**当てる。節ごとの代入はしない (生きた値が既定へ戻るため)
#   ・許可リストの外は保存しない (二重の守り)
#   ・断られた変更は保存しない
import copy
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.ai import user_request


def _live():
    # 利用者が触った値が入った「生きた設定」を模す
    return {
        "ai": {"enabled": True, "max_output_tokens": 16000,
               "consent": {"accepted_version": 2},
               "plan": {"youtube_long": {"min_sec": 840, "max_sec": 1200}}},
        "subtitle": {"enabled": True, "font_size": 44, "font_family": "Meiryo"},
        "archive": {"scoring": {"top_n": 12, "window_sec": 90}},
    }


def _directive(pairs, persist=True, declined=False):
    changes = []
    settings = _live()
    for key, value in pairs:
        changes.append(user_request.SettingChange(
            user_request.ALLOWED[key], value, user_request._read(settings, key)))
    directive = user_request.Directive(text="x", settings=changes)
    directive.persist = persist
    directive.settings_declined = declined

    return directive


class PersistTest(unittest.TestCase):

    def test_applies_key_by_key(self):
        settings = _live()
        applied = user_request.persist_into(
            settings, _directive([("subtitle.enabled", False),
                                  ("archive.scoring.top_n", 5)]))
        self.assertEqual(sorted(applied),
                         ["archive.scoring.top_n", "subtitle.enabled"])
        self.assertIs(settings["subtitle"]["enabled"], False)
        self.assertEqual(settings["archive"]["scoring"]["top_n"], 5)

    # **隣の鍵は 1 つも変わらない** (節ごとの代入をしていない証拠)
    def test_siblings_are_untouched(self):
        settings = _live()
        before = copy.deepcopy(settings)
        user_request.persist_into(settings,
                                  _directive([("subtitle.enabled", False)]))
        self.assertEqual(settings["subtitle"]["font_size"], 44)
        self.assertEqual(settings["subtitle"]["font_family"], "Meiryo")
        self.assertEqual(settings["ai"], before["ai"])
        self.assertEqual(settings["archive"], before["archive"])

    # 入れ子の鍵でも、同じ節の他の値は残る
    def test_nested_key(self):
        settings = _live()
        user_request.persist_into(
            settings, _directive([("ai.plan.youtube_long.max_sec", 900)]))
        self.assertEqual(settings["ai"]["plan"]["youtube_long"]["max_sec"], 900)
        self.assertEqual(settings["ai"]["plan"]["youtube_long"]["min_sec"], 840)
        self.assertEqual(settings["ai"]["max_output_tokens"], 16000)
        self.assertEqual(settings["ai"]["consent"]["accepted_version"], 2)

    # 恒久を選んでいなければ何も書かない (既定はこちら)
    def test_without_persist(self):
        settings = _live()
        before = copy.deepcopy(settings)
        self.assertEqual(
            user_request.persist_into(
                settings, _directive([("subtitle.enabled", False)], persist=False)),
            [])
        self.assertEqual(settings, before)

    # 断られた変更は保存しない
    def test_declined(self):
        settings = _live()
        before = copy.deepcopy(settings)
        self.assertEqual(
            user_request.persist_into(
                settings, _directive([("subtitle.enabled", False)], declined=True)),
            [])
        self.assertEqual(settings, before)

    # 許可リストの外は保存しない (二重の守り)
    def test_unknown_key_is_not_saved(self):
        settings = _live()
        spec = user_request.SettingSpec("ai.enabled", user_request.TYPE_BOOL, "x")
        directive = user_request.Directive(
            text="x", settings=[user_request.SettingChange(spec, False, True)])
        directive.persist = True
        self.assertEqual(user_request.persist_into(settings, directive), [])
        self.assertIs(settings["ai"]["enabled"], True)

    # 指示が無ければ何もしない
    def test_without_directive(self):
        settings = _live()
        before = copy.deepcopy(settings)
        self.assertEqual(user_request.persist_into(settings, None), [])
        self.assertEqual(settings, before)


if __name__ == "__main__":
    unittest.main()
