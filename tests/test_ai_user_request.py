# 実行前に入力した指示の判定 (src/ai/user_request.py / ver16 resolve1 §4)
# 実行: python -m unittest discover -s tests
#
# 要件:
#   ・空は AI へ聞かない / 上限超過は前段で弾く
#   ・編集の指示だけ受け取る。質問・無関係は受け取らない (要望)
#   ・設定は**許可リストの外へ出ない**。範囲外・型違いは落とす
#   ・送るのは文と選択肢だけ (パス・端末の情報は送らない)
#   ・失敗しても例外を投げず、failed の答えを返す (実行を止めない)
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.ai import config as ai_config
from src.ai import plan_schema, user_request
from src.ai.provider import AiCompletion, AiProvider
from src.exceptions import AiError

_SETTINGS = {"ai": {"enabled": True, "max_output_tokens": 8192}}


class _Provider(AiProvider):

    name = "fake"

    def __init__(self, answer=None, fail=False, roles=None):
        self.requests = []
        self._answer = answer
        self._fail = fail
        self._roles = roles

    def complete_json(self, request):
        self.requests.append(request)
        if self._fail:
            raise AiError("わざと失敗")

        return AiCompletion(result=self._answer or {})

    def count_tokens(self, request):
        return None

    def server_config(self):
        if self._roles is None:
            return None

        class _Config:
            roles = {name: {} for name in self._roles}

        return _Config()


def _edit(text_rules=(), keep=None, settings=()):
    answer = {"verdict": "edit", "reason": "編集の指示です",
              "text_rules": list(text_rules)}
    if keep:
        answer["keep"] = keep
    if settings:
        answer["settings"] = list(settings)

    return answer


class PrecheckTest(unittest.TestCase):

    # 制御文字は落とし、前後の空白は詰める。改行は残す (複数行で受ける)
    def test_clean(self):
        self.assertEqual(user_request.clean("  テロップは\x07少なめで \n2 行目  "),
                         "テロップは少なめで \n2 行目")

    # 空は判定しない (AI を 1 回も呼ばない)
    def test_empty_is_not_asked(self):
        provider = _Provider(_edit())
        self.assertIsNone(user_request.ask("   ", _SETTINGS, provider))
        self.assertEqual(provider.requests, [])

    # 上限超過は前段で弾く (回答 Q5)
    def test_length_error(self):
        self.assertEqual(user_request.length_error("あ" * 400, _SETTINGS), "")
        message = user_request.length_error("あ" * 401, _SETTINGS)
        self.assertIn("400", message)
        self.assertIn("401", message)


class AskTest(unittest.TestCase):

    def test_edit_is_accepted(self):
        provider = _Provider(_edit(["クラッシュを優先して選ぶ"]))
        verdict = user_request.ask("クラッシュ優先で", _SETTINGS, provider)
        self.assertTrue(verdict.accepted)
        self.assertEqual(verdict.directive.rules, ["クラッシュを優先して選ぶ"])
        self.assertEqual(verdict.directive.text, "クラッシュ優先で")

    # 質問は受け取らない (要望)
    def test_question_is_rejected(self):
        provider = _Provider({"verdict": "question", "reason": "質問です"})
        verdict = user_request.ask("この配信は何分ですか", _SETTINGS, provider)
        self.assertFalse(verdict.accepted)
        self.assertIsNone(verdict.directive)
        self.assertEqual(verdict.verdict, plan_schema.REQUEST_QUESTION)

    # 無関係は拒否する (要望)
    def test_unrelated_is_rejected(self):
        provider = _Provider({"verdict": "unrelated", "reason": "編集ではありません"})
        verdict = user_request.ask("サムネを作って", _SETTINGS, provider)
        self.assertFalse(verdict.accepted)
        self.assertIsNone(verdict.directive)

    # 受理したが当てるものが無ければ、原文を 1 件の規則として渡す
    def test_accepted_without_directive_keeps_the_text(self):
        provider = _Provider(_edit())
        verdict = user_request.ask("テンポよく", _SETTINGS, provider)
        self.assertTrue(verdict.accepted)
        self.assertEqual(verdict.directive.rules, ["テンポよく"])

    # 送るのは文と選択肢だけ。パスや端末の情報は入れない
    def test_payload_has_no_private_data(self):
        provider = _Provider(_edit(["a"]))
        user_request.ask("短めで", _SETTINGS, provider,
                         context={"genre": "race", "duration_sec": 3600.0,
                                  "targets": ["youtube_long"], "path": "D:/x.mp4"})
        payload = provider.requests[0].payload
        self.assertEqual(sorted(payload), ["context", "keep_kinds", "request",
                                           "settable"])
        self.assertEqual(payload["request"], "短めで")
        self.assertEqual(sorted(payload["context"]),
                         ["duration_sec", "genre", "targets"])
        self.assertNotIn("path", payload["context"])

    # 前置きは使い回す (cache_prefix_id を付ける)
    def test_cache_prefix(self):
        provider = _Provider(_edit(["a"]))
        user_request.ask("短めで", _SETTINGS, provider)
        # v2 = 形 D (区間の名指し) を前置きへ足したときに上げた (ver17 §4.1)
        self.assertEqual(provider.requests[0].cache_prefix_id, "user_request-v2")

    # サーバーが request を受け付けない間は classify として送る
    def test_role_falls_back(self):
        provider = _Provider(_edit(["a"]), roles=["classify", "plan"])
        user_request.ask("短めで", _SETTINGS, provider)
        self.assertEqual(provider.requests[0].role, ai_config.ROLE_CLASSIFY)

    def test_role_is_used_when_allowed(self):
        provider = _Provider(_edit(["a"]), roles=["classify", "request"])
        user_request.ask("短めで", _SETTINGS, provider)
        self.assertEqual(provider.requests[0].role, ai_config.ROLE_REQUEST)

    # 失敗しても例外を投げない (実行を止めるかは画面側が決める)
    def test_failure_is_reported(self):
        verdict = user_request.ask("短めで", _SETTINGS, _Provider(fail=True))
        self.assertTrue(verdict.failed)
        self.assertIsNone(verdict.directive)

    # プロバイダーが無ければ聞けない
    def test_without_provider(self):
        verdict = user_request.ask("短めで", _SETTINGS, None)
        self.assertTrue(verdict.failed)


class SettingsAllowlistTest(unittest.TestCase):

    def _changes(self, rows, settings=None):
        provider = _Provider(_edit(settings=rows))
        verdict = user_request.ask("設定を変えて", settings or _SETTINGS, provider)

        return verdict.directive.settings

    # 許可リストにある鍵だけ採る
    def test_allowed_key(self):
        changes = self._changes([{"key": "subtitle.enabled", "value": "false"}])
        self.assertEqual([change.key for change in changes], ["subtitle.enabled"])
        self.assertIs(changes[0].value, False)
        self.assertIs(changes[0].before, True)

    # 許可リストの外は落とす (モデルが何を書いても出られない)
    def test_unknown_key_is_dropped(self):
        rows = [{"key": "ai.enabled", "value": "false"},
                {"key": "archive.download.vod_format", "value": "720p"},
                {"key": "ai.models.plan", "value": "x"},
                {"key": "output.dir", "value": "C:/x"}]
        self.assertEqual(self._changes(rows), [])

    # 範囲外は落とす
    def test_out_of_range_is_dropped(self):
        rows = [{"key": "archive.scoring.top_n", "value": "999"},
                {"key": "ai.plan.youtube_shorts.max_sec", "value": "900"}]
        self.assertEqual(self._changes(rows), [])

    # 型違いは落とす
    def test_wrong_type_is_dropped(self):
        rows = [{"key": "subtitle.enabled", "value": "ときどき"},
                {"key": "archive.scoring.top_n", "value": "たくさん"},
                {"key": "ai.plan.subtitle_mode", "value": "hogehoge"}]
        self.assertEqual(self._changes(rows), [])

    # 今と同じ値は見せない (許可を取る意味が無い)
    def test_same_value_is_dropped(self):
        settings = {"ai": {"enabled": True}, "subtitle": {"enabled": True}}
        self.assertEqual(
            self._changes([{"key": "subtitle.enabled", "value": "true"}], settings),
            [])

    # 下限が上限を超える組は両方落とす
    def test_broken_pair_is_dropped(self):
        rows = [{"key": "ai.plan.youtube_long.min_sec", "value": "1500"},
                {"key": "ai.plan.youtube_long.max_sec", "value": "300"}]
        self.assertEqual(self._changes(rows), [])

    # 片方だけ変える指示は、変えない側を**今の値**で見る。
    # 既定の下限は 840 秒なので、900 秒は通り、300 秒は落ちる。
    def test_one_side_against_current(self):
        changes = self._changes(
            [{"key": "ai.plan.youtube_long.max_sec", "value": "900"}])
        self.assertEqual([change.key for change in changes],
                         ["ai.plan.youtube_long.max_sec"])
        self.assertEqual(
            self._changes([{"key": "ai.plan.youtube_long.max_sec", "value": "300"}]),
            [])

    # 出力先は選択肢の中だけ
    def test_targets(self):
        changes = self._changes([{"key": "ai.plan.targets",
                                  "value": "youtube_shorts, tiktok, vimeo"}])
        self.assertEqual(changes[0].value, ["youtube_shorts", "tiktok"])

    # 設定を使わせない設定なら、見せもしない
    def test_allow_settings_off(self):
        settings = {"ai": {"enabled": True, "request": {"allow_settings": False}}}
        provider = _Provider(_edit(settings=[{"key": "subtitle.enabled",
                                              "value": "false"}]))
        verdict = user_request.ask("テロップを消して", settings, provider)
        self.assertEqual(verdict.directive.settings, [])
        self.assertEqual(provider.requests[0].payload["settable"], [])

    # 見せる一覧は許可リストと同じ鍵で、今の値が入っている
    def test_settable_rows(self):
        rows = {row["key"]: row for row in user_request.settable(_SETTINGS)}
        self.assertEqual(sorted(rows), sorted(user_request.ALLOWED))
        self.assertIs(rows["subtitle.enabled"]["value"], True)
        self.assertEqual(rows["archive.scoring.top_n"]["range"], [1, 30])

    # 保護の種類はジャンル規則から集める
    def test_keep_kinds(self):
        kinds = user_request.keep_kinds(_SETTINGS)
        for kind in ("kill", "crash", "reaction"):
            self.assertIn(kind, kinds)


if __name__ == "__main__":
    unittest.main()
