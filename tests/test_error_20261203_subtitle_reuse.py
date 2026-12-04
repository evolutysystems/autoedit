# AI テロップの再利用判定を subtitle_mode 別にする
# (R3 / docs/error/20261203/resolve.md §5)
# 実行: python -m unittest discover -s tests
#
# 実測した症状 (docs/error/20261203/error.md):
#   既定の subtitle_mode = "key" は**本文を書き換えない**のに、_subtitle_at が
#   「既存テロップが AI の枠に収まっているか」(overlap / have >= 0.6) まで
#   要求していた。既存テロップが長いとこの条件は満たせず、
#   2026-12-02 の実行では AI のテロップ指示 5 件のうち 3 件が落ち、
#   うち 2 件は overlap / want = 1.000 (AI の枠は完全に収まっている) で、
#   have 側だけで落ちていた。落ちたのは山場を光らせる shine / shake だった。
#
#   1.0 秒の AI の枠で have >= 0.6 を満たすには既存テロップが 1.65 秒以下で
#   なければならず、当日の既存テロップ 62 本のうち該当は 3 本だけだった。
#
# 両側で見る決まり (20261125c §1.2) は「長い既存テロップが短い AI テロップを
# 飲む = 本文が壊れる」のを防ぐために入れたものなので、
# **本文を書き換える mode = "full" では残す**。
#
# ffmpeg も AI も呼ばない。
import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.ai import plan_applier

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_ai_plan_applier import ApplierTestBase, _Scene  # noqa: E402
from test_error_20261125c_telop import _ModeRunner  # noqa: E402


class SubtitleAtBothSidesTest(ApplierTestBase):
    """_subtitle_at の both_sides (§5.2)"""

    def _timeline_with(self, start, duration):
        return self.build([_Scene(100.0, [(0.0, 10.0)],
                                  texts=[("既存", start, duration)])])

    # 長い既存テロップ: 本文を書き換えるなら拒む / 見た目だけなら拾う
    def test_a_long_existing_clip_depends_on_both_sides(self):
        timeline = self._timeline_with(0.0, 9.0)

        self.assertIsNone(
            plan_applier._subtitle_at(timeline, 1.0, 1.5, 0.6, both_sides=True),
            "本文を書き換えるときは従来どおり拒む (20261125c §1.2)")
        self.assertIsNotNone(
            plan_applier._subtitle_at(timeline, 1.0, 1.5, 0.6, both_sides=False),
            "見た目だけなら飲む事故が無いので拾う")

    # 既定は従来どおり両側 (引数を渡さない呼び出しの挙動を変えない)
    def test_the_default_is_both_sides(self):
        timeline = self._timeline_with(0.0, 9.0)
        self.assertIsNone(plan_applier._subtitle_at(timeline, 1.0, 1.5, 0.6))

    # AI の枠の側は both_sides に関わらず常に見る
    def test_the_want_side_is_always_checked(self):
        timeline = self._timeline_with(1.0, 0.2)   # 0.2 秒しか重ならない

        for both in (True, False):
            self.assertIsNone(
                plan_applier._subtitle_at(timeline, 1.0, 3.0, 0.6,
                                          both_sides=both),
                "AI の枠が収まっていなければどちらでも拾わない")

    # 比を見ない (0) 設定は従来どおり
    def test_ratio_zero_keeps_the_old_behaviour(self):
        timeline = self._timeline_with(1.0, 0.2)
        for both in (True, False):
            self.assertIsNotNone(
                plan_applier._subtitle_at(timeline, 1.0, 3.0, 0.0,
                                          both_sides=both))

    # 2026-12-02 の実測値をそのまま並べる (どれが救われるか)
    #
    #   指示                        want    have    ov/want  ov/have
    #   ヘルメットマン始動 (shine)  0.992s  7.101s  1.000    0.140  → key で救う
    #   鈴鹿湾に捨てられる (shake)  1.131s  2.563s  1.000    0.441  → key で救う
    #   クラッシュしたら…          1.492s  7.275s  0.591    0.121  → 救わない
    def test_the_measured_cases(self):
        cases = [
            # (既存の開始, 既存の尺, AI の枠の開始, AI の枠の終了, key で拾えるか)
            ("ヘルメットマン始動", 0.500, 7.101, 1.000, 1.992, True),
            ("鈴鹿湾に捨てられる", 0.500, 2.563, 1.000, 2.131, True),
            # AI の枠の 59.1% しか覆っていない = want 側で落ちる
            # (既存は 0.500..7.775 / 重なり 0.882s ÷ 枠 1.492s = 0.591)
            ("クラッシュしたら", 0.500, 7.275, 6.893, 8.385, False),
        ]
        for label, have_start, have_dur, want_start, want_end, saved in cases:
            timeline = self._timeline_with(have_start, have_dur)
            found = plan_applier._subtitle_at(
                timeline, want_start, want_end, 0.6, both_sides=False)
            self.assertEqual(saved, found is not None, label)
            # 本文を書き換えるモードではどの例も拾わない (守りはそのまま)
            self.assertIsNone(
                plan_applier._subtitle_at(timeline, want_start, want_end, 0.6,
                                          both_sides=True), label)


class ModeKeyReuseTest(_ModeRunner):
    """長い既存テロップへ見た目だけ付ける (§5 / 当日の形)"""

    # 当日の形: 既存 7.1 秒 / AI の枠 1.0 秒 → 落ちていたのが当たるようになる
    def test_a_long_existing_clip_gets_the_look(self):
        applied, report = self._run(
            "key", [("もとの文字起こし", 1.0, 7.1)],
            [{"scene_id": "sc1", "source_start": 102.0, "source_end": 103.0,
              "text": "ヘルメットマン始動", "track_role": "own",
              "animation": "shine"}])
        clips = applied.subtitle_clips(only_used=False)
        details = [n.get("detail") for n in report.notes if n["check"] == "A5"]

        self.assertEqual(1, len(clips))
        self.assertEqual("もとの文字起こし", clips[0].text, "本文は文字起こしのまま")
        self.assertEqual("shine", clips[0].animation, "見た目だけ付く")
        self.assertIn("looks", details)
        self.assertNotIn("subtitle_mode key", details,
                         "have 側だけで落ちていたのが当たるようになる")

    # 本文を書き換えるモードでは乗っ取らない (20261125c §1.2 の守りは残る)
    def test_mode_full_still_refuses_a_long_existing_clip(self):
        applied, report = self._run(
            "full", [("もとの文字起こし", 1.0, 7.1)],
            [{"scene_id": "sc1", "source_start": 102.0, "source_end": 103.0,
              "text": "AI が書き直した本文", "track_role": "own"}])
        clips = applied.subtitle_clips(only_used=False)
        details = [n.get("detail") for n in report.notes if n["check"] == "A5"]

        self.assertEqual("もとの文字起こし", clips[0].text,
                         "長い既存テロップの本文を 1 秒ぶんの指示で書き換えない")
        self.assertNotIn("edited", details)
        self.assertIn("no room", details, "空いている所が無いので置かない")

    # 役割・トラックは変わらない (key の決まり)
    def test_the_role_and_track_are_kept(self):
        applied, _ = self._run(
            "key", [("もとの文字起こし", 1.0, 7.1)],
            [{"scene_id": "sc1", "source_start": 102.0, "source_end": 103.0,
              "text": "ヘルメットマン始動", "track_role": "comment",
              "animation": "shine"}])
        clips = applied.subtitle_clips(only_used=False)

        self.assertEqual(1, len(clips))
        self.assertEqual("streamer", clips[0].role)


if __name__ == "__main__":
    unittest.main()
