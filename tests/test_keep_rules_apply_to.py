# 保護区間の適用条件 (src/archive/pipeline.analyze / ver15 resolve1 §7.0)
# 実行: python -m unittest discover -s tests
#
# 要件 (利用者の指示 2026-12-03):
#   ・**機械式採点だけの実行では保護しない** (scan=None なら従来と完全に同一)
#   ・AI の採点が走った実行 (scan あり) では保護が乗る
#   ・apply_to = all / off の 3 値が効くこと
# ffmpeg も AI も呼ばない (features.extract_cells を差し替える)。
import copy
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.archive import config
from src.archive import pipeline as archive_pipeline

_CELL_SEC = 45
_CELLS = 12


# セル (方式 A の特徴量)。内容は一定で、採点の比較の土台にする
def _cells():
    rows = []
    for index in range(_CELLS):
        rows.append({
            "start": index * _CELL_SEC, "end": (index + 1) * _CELL_SEC,
            "rms_db": -30.0 + (index % 3) * 4.0, "peak_db": -10.0,
            "loud_sec": 5.0, "silence_ratio": 0.2, "w_count": 0,
            "comment_count": 0,
        })

    return rows


# 1 秒値。300 秒あたりで大きく立ち上がらせ、音のリアクション (D1) を 1 件作る
def _audio_scan(duration):
    per_sec = []
    for index in range(int(duration)):
        rms = -30.0
        if 300 <= index <= 302:
            rms = -14.0
        per_sec.append({"rms": rms, "peak": rms + 3.0})

    return {"per_sec": per_sec, "duration": float(duration)}


_META = {"video_id": "v", "title": "F1 25 ランク戦", "game": "F1 25",
         "game_id": "93798731", "length_sec": _CELL_SEC * _CELLS, "chapters": []}


def _settings(**keep_rules):
    settings = {"archive": {"scoring": {"window_sec": 180, "slide_sec": _CELL_SEC,
                                        "top_n": 5}},
                "ai": {"scan": {}}}
    if keep_rules:
        settings["archive"]["keep_rules"] = keep_rules

    return settings


class ApplyToTest(unittest.TestCase):

    def setUp(self):
        self.duration = float(_CELL_SEC * _CELLS)
        self.scan = _audio_scan(self.duration)
        self.addCleanup(setattr, archive_pipeline.features, "extract_cells",
                        archive_pipeline.features.extract_cells)
        self.addCleanup(setattr, archive_pipeline.ffmpeg_runner, "ensure_available",
                        archive_pipeline.ffmpeg_runner.ensure_available)
        archive_pipeline.features.extract_cells = (
            lambda path, settings, cell_sec, progress_cb=None:
            (self.duration, _cells(), copy.deepcopy(self.scan)))
        archive_pipeline.ffmpeg_runner.ensure_available = lambda cfg: None

    def _analyze(self, settings, scan=None, meta=_META):
        return archive_pipeline.analyze("vod.mp4", settings, scan=scan, meta=meta)

    # 機械採点だけの実行 (scan=None) では保護が 0 件で、clips が従来と同一
    def test_machine_only_run_is_unchanged(self):
        base = self._analyze(_settings(), meta=None)
        with_meta = self._analyze(_settings())

        self.assertEqual([], with_meta["keeps"])
        self.assertEqual(base["clips"], with_meta["clips"])
        self.assertEqual(base["kept_ratio"], with_meta["kept_ratio"])

    # AI の採点が走った実行では保護が乗る (音のリアクションから作る)
    def test_ai_scan_run_protects(self):
        result = self._analyze(_settings(), scan=lambda *a: [])

        self.assertTrue(result["keeps"])
        start, end = result["keeps"][0]["start"], result["keeps"][0]["end"]
        self.assertLessEqual(start, 300.0)
        self.assertGreaterEqual(end, 303.0)
        # レース系と判定され、リアクションは前後 60 秒
        self.assertEqual("race", result["category"]["genre"])

    # 保護が乗ると残存率が上がる (保護区間は無音カットで減らないため / §7.3)
    def test_kept_ratio_is_corrected(self):
        machine = self._analyze(_settings())
        protected = self._analyze(_settings(), scan=lambda *a: [])

        self.assertGreater(protected["kept_ratio"], machine["kept_ratio"])

    # 保護区間は必ず候補に入る (forced) が、マーカー扱いにはしない
    def test_protected_range_becomes_a_candidate(self):
        result = self._analyze(_settings(), scan=lambda *a: [])

        keep_clips = [clip for clip in result["clips"] if clip.get("keep")]
        self.assertTrue(keep_clips)
        self.assertFalse(any(clip.get("marker") for clip in keep_clips))
        self.assertIn("リアクション", keep_clips[0]["keep_labels"])

    # apply_to = all なら機械採点だけの実行でも保護する
    def test_apply_to_all(self):
        result = self._analyze(_settings(apply_to=config.APPLY_ALL))

        self.assertTrue(result["keeps"])

    # apply_to = off なら AI 採点の実行でも保護しない (切り戻し)
    def test_apply_to_off(self):
        result = self._analyze(_settings(apply_to=config.APPLY_OFF),
                               scan=lambda *a: [])

        self.assertEqual([], result["keeps"])

    # enabled = false も切り戻し
    def test_disabled(self):
        result = self._analyze(_settings(enabled=False), scan=lambda *a: [])

        self.assertEqual([], result["keeps"])

    # カテゴリーが取れない実行 (ローカル動画) でも落ちない。
    # ジャンルは unknown で、音の山だけ守る
    def test_without_meta_it_still_runs(self):
        result = self._analyze(_settings(), scan=lambda *a: [], meta=None)

        self.assertEqual("unknown", result["category"]["genre"])
        self.assertTrue(result["keeps"])

    # 映像イベント検出 (D3) の結果が保護区間へ混ざる
    def test_ai_events_are_merged(self):
        found = [{"kind": "crash", "at": 450.0, "confidence": 0.9, "why": "壁に接触"}]

        result = self._analyze(_settings(), scan=lambda *a: [],
                               meta=_META)
        base = len(result["keeps"])

        with_events = archive_pipeline.analyze(
            "vod.mp4", _settings(), scan=lambda *a: [], meta=_META,
            event_scan=lambda *a: found)

        self.assertGreater(len(with_events["keeps"]), base - 1)
        self.assertTrue(any("crash" in item["kinds"] for item in with_events["keeps"]))

    # D3 が落ちても保護は作られる (音の山だけで続ける)
    def test_ai_event_failure_is_survivable(self):
        def broken(*args):
            raise RuntimeError("boom")

        result = archive_pipeline.analyze("vod.mp4", _settings(),
                                          scan=lambda *a: [], meta=_META,
                                          event_scan=broken)

        self.assertTrue(result["keeps"])


if __name__ == "__main__":
    unittest.main()
