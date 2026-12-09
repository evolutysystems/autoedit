# C3-2 完成尺の下限を機械が埋める (ver18 resolve1 §7.2)
# C4 ラウドネス警告の文面 (同 §8)
# 実行: python -m unittest discover -s tests
#
# 重点 (C3-2):
#   ・下限へ届くまで候補から足す / 届いたら止める
#   ・`max_scenes` と `max_sec` を守る
#   ・候補が尽きたら届かないまま返す (無い物は足せない / 実行は止めない)
#   ・**新しい秒を作らない** (足すのは候補の区間そのもの)
#   ・すでに使われている区間とは重ねない
# 重点 (C4):
#   ・予測 TP が 0 dBTP を超えるときは target_tp の助言を書かない
import unittest

from src.ai import planner
from src.modules import loudness_normalizer


class _Candidate:
    """scene_finder.RankedScene の形だけを真似る"""

    def __init__(self, start, end, score):
        self.start = start
        self.end = end
        self.rank_score = score
        self.base_score = score

    @property
    def duration_sec(self):
        return max(self.end - self.start, 0.0)


def _settings(min_sec=840, max_sec=1200, max_scenes=12):
    return {"ai": {"plan": {"youtube_long": {"min_sec": min_sec,
                                             "max_sec": max_sec,
                                             "max_scenes": max_scenes}}}}


def _plan(scenes):
    return {"scenes": list(scenes), "subtitles": [], "sounds": []}


def _scene(index, start, end):
    return {"id": "s{0}".format(index), "source_start": start,
            "source_end": end, "role": "body", "order": index, "reason": ""}


class FillToMinTest(unittest.TestCase):

    # 下限へ届くまで足す (残存率 1.0 で測る = 出力秒 = 素材秒)
    def test_fills_until_the_minimum(self):
        plan = _plan([_scene(1, 0.0, 400.0)])
        candidates = [_Candidate(1000.0, 1300.0, 9.0),
                      _Candidate(2000.0, 2300.0, 5.0),
                      _Candidate(3000.0, 3300.0, 1.0)]
        out, notes = planner.fill_to_min(plan, candidates, _settings(),
                                         "youtube_long", kept_ratio=1.0)

        self.assertEqual(2, len(notes), "400 + 300 + 300 = 1000s で下限 840s を超える")
        self.assertEqual([(0.0, 400.0), (1000.0, 1300.0), (2000.0, 2300.0)],
                         [(s["source_start"], s["source_end"])
                          for s in out["scenes"]])
        # 点の高い順に足し、**時間順に並べ直す**
        self.assertEqual([1, 2, 3], [s["order"] for s in out["scenes"]])

    # すでに下限を満たしていれば何もしない
    def test_long_enough_plan_is_untouched(self):
        plan = _plan([_scene(1, 0.0, 900.0)])
        out, notes = planner.fill_to_min(plan, [_Candidate(1000.0, 1300.0, 9.0)],
                                         _settings(), "youtube_long",
                                         kept_ratio=1.0)

        self.assertEqual([], notes)
        self.assertEqual(1, len(out["scenes"]))

    # max_sec を超えるものは足さない
    def test_max_sec_is_respected(self):
        plan = _plan([_scene(1, 0.0, 800.0)])
        out, notes = planner.fill_to_min(
            plan, [_Candidate(1000.0, 1600.0, 9.0),  # +600 → 1400 > 1200 なので外す
                   _Candidate(2000.0, 2100.0, 5.0)],  # +100 → 900 なので足す
            _settings(), "youtube_long", kept_ratio=1.0)

        self.assertEqual(1, len(notes))
        self.assertEqual([(0.0, 800.0), (2000.0, 2100.0)],
                         [(s["source_start"], s["source_end"])
                          for s in out["scenes"]])

    # max_scenes を超えない
    def test_max_scenes_is_respected(self):
        plan = _plan([_scene(1, 0.0, 100.0), _scene(2, 200.0, 300.0)])
        out, notes = planner.fill_to_min(
            plan, [_Candidate(1000.0, 1100.0, 9.0),
                   _Candidate(2000.0, 2100.0, 5.0)],
            _settings(max_scenes=3), "youtube_long", kept_ratio=1.0)

        self.assertEqual(1, len(notes))
        self.assertEqual(3, len(out["scenes"]))

    # 候補が尽きたら届かないまま返す (実行を失敗させない)
    def test_runs_out_of_candidates(self):
        plan = _plan([_scene(1, 0.0, 100.0)])
        out, notes = planner.fill_to_min(plan, [_Candidate(1000.0, 1100.0, 9.0)],
                                         _settings(), "youtube_long",
                                         kept_ratio=1.0)

        self.assertEqual(1, len(notes))
        self.assertEqual(2, len(out["scenes"]), "足せるものは足して終わる")

    # 候補が無くても落ちない
    def test_no_candidates(self):
        plan = _plan([_scene(1, 0.0, 100.0)])
        out, notes = planner.fill_to_min(plan, [], _settings(), "youtube_long",
                                         kept_ratio=1.0)

        self.assertEqual([], notes)
        self.assertEqual(1, len(out["scenes"]))

    # すでに使われている区間とは重ねない (同じ素材を 2 回出さない)
    def test_overlapping_candidate_is_skipped(self):
        plan = _plan([_scene(1, 0.0, 400.0)])
        out, notes = planner.fill_to_min(
            plan, [_Candidate(300.0, 700.0, 9.0),     # 重なるので外す
                   _Candidate(1000.0, 1500.0, 5.0)],
            _settings(), "youtube_long", kept_ratio=1.0)

        self.assertEqual(1, len(notes))
        self.assertEqual([(0.0, 400.0), (1000.0, 1500.0)],
                         [(s["source_start"], s["source_end"])
                          for s in out["scenes"]])

    # **新しい秒を作らない** (足した区間は候補そのもの)
    def test_does_not_invent_new_seconds(self):
        plan = _plan([_scene(1, 0.0, 100.0)])
        out, _notes = planner.fill_to_min(
            plan, [_Candidate(1234.5, 1500.5, 9.0)], _settings(),
            "youtube_long", kept_ratio=1.0)
        added = out["scenes"][-1]

        self.assertEqual((1234.5, 1500.5),
                         (added["source_start"], added["source_end"]))

    # 足したシーンは記録と読み物で見分けられる
    def test_added_scene_is_marked(self):
        plan = _plan([_scene(1, 0.0, 100.0)])
        out, _notes = planner.fill_to_min(
            plan, [_Candidate(1000.0, 1500.0, 9.0)], _settings(),
            "youtube_long", kept_ratio=1.0)
        added = out["scenes"][-1]

        self.assertEqual(planner.ORIGIN_FILL, added["origin"])
        self.assertIn("機械", added["reason"])
        self.assertIs(False, added["no_cut"])

    # 残存率を見て埋める (素材 400s × 0.5 = 出力 200s なので下限に遠い)
    def test_kept_ratio_is_used(self):
        plan = _plan([_scene(1, 0.0, 400.0)])
        out, notes = planner.fill_to_min(
            plan, [_Candidate(1000.0, 1600.0, 9.0)], _settings(min_sec=300),
            "youtube_long", kept_ratio=0.5)

        self.assertEqual(1, len(notes), "出力 200s では下限 300s に届かない")
        self.assertEqual(2, len(out["scenes"]))

    # 下限 0 なら何もしない (設定で切った状態)
    def test_zero_minimum_does_nothing(self):
        plan = _plan([_scene(1, 0.0, 100.0)])
        out, notes = planner.fill_to_min(
            plan, [_Candidate(1000.0, 1500.0, 9.0)], _settings(min_sec=0),
            "youtube_long", kept_ratio=1.0)

        self.assertEqual([], notes)
        self.assertEqual(1, len(out["scenes"]))


class LoudnessAdviceTest(unittest.TestCase):
    """C4 助言の向き (ver18 resolve1 §8)"""

    def _advice(self, input_i, input_tp, target_i=-14.0, target_tp=-1.5):
        return loudness_normalizer._dynamic_advice(
            "dynamic", {"input_i": input_i, "input_tp": input_tp},
            {"target_i": target_i, "target_tp": target_tp})

    # 予測 TP が 0 dBTP を超えるときは target_tp の助言を書かない
    # (2026-12-06 の実測: I=-15.0 / TP=+1.4 → ゲイン +1.0 → 予測 TP +2.4)
    def test_above_zero_does_not_suggest_target_tp(self):
        text = self._advice(-15.0, 1.4)

        self.assertIn("+1.0 dB", text)
        self.assertIn("+2.4 dBTP", text)
        self.assertIn("target_i", text)
        self.assertNotIn("target_tp を 0 へ近づける", text)

    # 予測 TP が 0 以下なら target_tp を 0 へ近づける道がある
    def test_below_zero_suggests_target_tp(self):
        text = self._advice(-20.0, -8.0)

        self.assertIn("target_tp を 0 へ近づける", text)

    # **「target_tp を下げる」とは書かない** (ver17 までの文面は向きが逆だった)
    def test_never_tells_to_lower_target_tp(self):
        for args in ((-15.0, 1.4), (-20.0, -8.0)):
            self.assertNotIn("target_tp を下げる", self._advice(*args))

    # 測定値が無い実行でも落ちない
    def test_missing_measurement(self):
        text = loudness_normalizer._dynamic_advice("dynamic", None, {})

        self.assertIn("ダイナミック処理", text)


if __name__ == "__main__":
    unittest.main()
