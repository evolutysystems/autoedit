# ゲーム名からジャンルを当てる (src/ai/genre_classify.py / ver15 resolve1 §4.3)
# 実行: python -m unittest discover -s tests
#
# 要件:
#   ・送るのは**ゲーム名と選択肢だけ** (VOD ID・タイトル・パスは送らない)
#   ・1 本あたり最大 1 回。控えがあれば聞かない
#   ・選択肢の外・unknown の答えは採らない
#   ・失敗しても None を返すだけ (採点を止めない)
#   ・プロバイダーが無ければ関数そのものを作らない
# 通信しない (provider を差し替える)。控えはテンポラリへ逃がす。
import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.ai import genre_classify
from src.ai.provider import AiCompletion, AiProvider
from src.archive import category, config as archive_config
from src.exceptions import AiError

_SETTINGS = {"ai": {"enabled": True, "max_output_tokens": 8192}}


class _Provider(AiProvider):

    name = "fake"

    def __init__(self, answer=None, fail=False):
        self.requests = []
        self._answer = answer
        self._fail = fail

    def complete_json(self, request):
        self.requests.append(request)
        if self._fail:
            raise AiError("わざと失敗")

        return AiCompletion(result=self._answer or {})

    def count_tokens(self, request):
        return None

    def server_config(self):
        return None


class ClassifierTest(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.cache = {}

    def _classifier(self, provider):
        return genre_classify.classifier(_SETTINGS, provider, cache=self.cache)

    # 基本: ゲーム名を送り、ジャンルと確信度が返る
    def test_asks_and_returns(self):
        provider = _Provider({"genre": "race", "confidence": 0.9})

        answer = self._classifier(provider)("F1 25", "93798731")

        self.assertEqual("race", answer["genre"])
        self.assertEqual(0.9, answer["confidence"])
        self.assertEqual(1, len(provider.requests))

    # 送るのはゲーム名と選択肢だけ
    def test_payload_has_only_the_game_name(self):
        provider = _Provider({"genre": "race", "confidence": 0.9})

        self._classifier(provider)("F1 25", "93798731")

        payload = provider.requests[0].payload
        self.assertEqual({"game", "genres"}, set(payload))
        self.assertEqual("F1 25", payload["game"])
        self.assertEqual(["fps", "race", "moba", "irl"], payload["genres"])
        self.assertNotIn("93798731", repr(payload))

    # 控えがあれば聞かない (同じゲームで毎回払わない)
    def test_cache_prevents_a_second_call(self):
        provider = _Provider({"genre": "race", "confidence": 0.9})
        classify = self._classifier(provider)

        classify("F1 25", "93798731")
        again = genre_classify.classifier(_SETTINGS, provider,
                                          cache=self.cache)("F1 25", "93798731")

        self.assertEqual("race", again["genre"])
        self.assertEqual(1, len(provider.requests))

    # 1 本あたり 1 回まで (知らないゲームが続いても増えない)
    def test_only_one_call_per_run(self):
        provider = _Provider({"genre": "race", "confidence": 0.9})
        classify = self._classifier(provider)

        classify("知らないゲーム A")
        second = classify("知らないゲーム B")

        self.assertIsNone(second)
        self.assertEqual(1, len(provider.requests))

    # 選択肢の外の答えは採らない
    def test_unknown_answer_is_rejected(self):
        provider = _Provider({"genre": "rpg", "confidence": 0.9})

        self.assertIsNone(self._classifier(provider)("Stardew Valley"))

    # 失敗しても None (呼び出し側は表の判定で続ける)
    def test_failure_returns_none(self):
        provider = _Provider(fail=True)

        self.assertIsNone(self._classifier(provider)("F1 25"))

    # プロバイダーが無ければ関数を作らない
    def test_without_provider_there_is_no_classifier(self):
        self.assertIsNone(genre_classify.classifier(_SETTINGS, None))

    # 名前が空なら聞かない
    def test_empty_name_is_not_asked(self):
        provider = _Provider({"genre": "race", "confidence": 0.9})

        self.assertIsNone(self._classifier(provider)("", ""))
        self.assertEqual([], provider.requests)


class WithCategoryTest(unittest.TestCase):

    # category 側の鍵 (classify_with_ai) が false なら呼ばれない (既定)
    def test_disabled_by_default(self):
        provider = _Provider({"genre": "race", "confidence": 0.9})
        classify = genre_classify.classifier(_SETTINGS, provider, cache={})

        genre, how = category.genre_of("知らないゲーム",
                                       cfg=archive_config.category_config({}),
                                       classify=classify)

        self.assertEqual((category.GENRE_UNKNOWN, category.BY_DEFAULT), (genre, how))
        self.assertEqual([], provider.requests)

    # 鍵を開けると AI の答えが使われる (確信度が下限以上のとき)
    def test_enabled_uses_the_answer(self):
        provider = _Provider({"genre": "race", "confidence": 0.9})
        classify = genre_classify.classifier(_SETTINGS, provider, cache={})
        cfg = archive_config.category_config(
            {"archive": {"category": {"classify_with_ai": True}}})

        genre, how = category.genre_of("知らないゲーム", cfg=cfg, classify=classify)

        self.assertEqual((category.GENRE_RACE, category.BY_AI), (genre, how))

    # 確信度が下限未満なら採らない (誤判定は規則ごと入れ替わる)
    def test_low_confidence_is_rejected(self):
        provider = _Provider({"genre": "race", "confidence": 0.3})
        classify = genre_classify.classifier(_SETTINGS, provider, cache={})
        cfg = archive_config.category_config(
            {"archive": {"category": {"classify_with_ai": True}}})

        genre, how = category.genre_of("知らないゲーム", cfg=cfg, classify=classify)

        self.assertEqual((category.GENRE_UNKNOWN, category.BY_DEFAULT), (genre, how))


if __name__ == "__main__":
    unittest.main()
