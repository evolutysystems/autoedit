# 音のリアクション検出 (D1 / src/archive/keep_events.detect_reactions)
# 実行: python -m unittest discover -s tests
# 重点 (ver15 resolve1 §11):
#   ・同じ入力なら必ず同じ件数・同じ時刻 (乱数なし・ffmpeg を呼ばない)
#   ・立ち上がりは**直近の中央値との差**で測る (絶対音量ではない)
#   ・min_sec 未満は捨て、cooldown_sec 以内の再立ち上がりは 1 件へ畳む
#   ・rms が None の穴 (無音・解析漏れ) で落ちない
import unittest

from src.archive import config, keep_events


# 1 秒値を組む。rises = {秒: その秒の rms} で base から上げる
def _scan(length, base=-30.0, rises=None, holes=()):
    per_sec = []
    for index in range(length):
        if index in holes:
            per_sec.append({"rms": None, "peak": None})
            continue
        value = (rises or {}).get(index, base)
        per_sec.append({"rms": value, "peak": value + 3.0})

    return {"per_sec": per_sec, "duration": float(length)}


def _cfg(**reaction):
    cfg = config.keep_rules_config({})
    cfg["reaction"].update(reaction)

    return cfg


class DetectReactionsTest(unittest.TestCase):

    # 2 秒続く +10dB の立ち上がり → 1 件
    def test_one_rise_is_one_event(self):
        scan = _scan(200, rises={100: -20.0, 101: -20.0})

        events = keep_events.detect_reactions(scan, _cfg())

        self.assertEqual(1, len(events))
        self.assertEqual(keep_events.KIND_REACTION, events[0]["kind"])
        self.assertEqual("audio", events[0]["source"])
        self.assertEqual(100.0, events[0]["start"])
        self.assertEqual(102.0, events[0]["end"])
        self.assertEqual(101.0, events[0]["at"])

    # 同じ入力なら何度でも同じ結果 (乱数を使っていないこと)
    def test_is_deterministic(self):
        scan = _scan(300, rises={50: -18.0, 51: -18.0, 200: -15.0, 201: -15.0})
        cfg = _cfg()

        first = keep_events.detect_reactions(scan, cfg)
        second = keep_events.detect_reactions(scan, cfg)

        self.assertEqual(first, second)
        self.assertEqual(2, len(first))

    # min_sec に届かない一瞬の立ち上がり (1 秒) は捨てる
    def test_too_short_is_dropped(self):
        scan = _scan(200, rises={100: -20.0})

        self.assertEqual([], keep_events.detect_reactions(scan, _cfg(min_sec=2.0)))

    # 立ち上がりが足りなければ 0 件 (rise_db 未満)
    def test_small_rise_is_ignored(self):
        scan = _scan(200, rises={100: -27.0, 101: -27.0})

        self.assertEqual([], keep_events.detect_reactions(scan, _cfg(rise_db=6.0)))

    # cooldown_sec 以内に再び上がったら 1 件へ畳む (連打で件数が増えない)
    def test_cooldown_folds_events(self):
        scan = _scan(300, rises={100: -20.0, 101: -20.0,
                                 105: -20.0, 106: -20.0,
                                 160: -20.0, 161: -20.0})

        events = keep_events.detect_reactions(scan, _cfg(cooldown_sec=10))

        self.assertEqual(2, len(events))
        self.assertEqual(100.0, events[0]["start"])
        self.assertEqual(107.0, events[0]["end"])     # 畳んだぶん伸びる
        self.assertEqual(160.0, events[1]["start"])

    # 点は立ち上がりの大きさで決まる (0..100)。大きいほうが高い
    def test_score_follows_the_rise(self):
        small = keep_events.detect_reactions(
            _scan(200, rises={100: -23.0, 101: -23.0}), _cfg())
        large = keep_events.detect_reactions(
            _scan(200, rises={100: -10.0, 101: -10.0}), _cfg())

        self.assertLess(small[0]["score"], large[0]["score"])
        self.assertLessEqual(large[0]["score"], 100.0)
        self.assertGreaterEqual(small[0]["score"], 0.0)

    # rms が None の穴があっても落ちない (無音区間・解析漏れ)
    def test_holes_do_not_crash(self):
        scan = _scan(200, rises={100: -20.0, 101: -20.0}, holes=(50, 51, 52))

        events = keep_events.detect_reactions(scan, _cfg())

        self.assertEqual(1, len(events))

    # 上限件数を超えたら点の高い順に残す (時刻順で返る)
    def test_max_events_keeps_the_loudest(self):
        rises = {}
        for position in range(10):
            at = 100 + position * 30
            rises[at] = -30.0 + 8.0 + position      # だんだん大きくする
            rises[at + 1] = rises[at]
        scan = _scan(500, rises=rises)

        events = keep_events.detect_reactions(scan, _cfg(max_events=3))

        self.assertEqual(3, len(events))
        self.assertEqual(sorted(e["start"] for e in events),
                         [e["start"] for e in events])
        # 残ったのは後ろ (立ち上がりの大きい) 3 件
        self.assertEqual([370.0, 340.0, 310.0], sorted((e["start"] for e in events),
                                                       reverse=True))

    # 1 秒値が無ければ何もしない (ローカル動画で解析を省いた経路)
    def test_without_per_sec_it_is_empty(self):
        self.assertEqual([], keep_events.detect_reactions(None, _cfg()))
        self.assertEqual([], keep_events.detect_reactions({"per_sec": []}, _cfg()))

    # 設定で切れる
    def test_disabled(self):
        scan = _scan(200, rises={100: -20.0, 101: -20.0})

        self.assertEqual([], keep_events.detect_reactions(scan, _cfg(enabled=False)))


if __name__ == "__main__":
    unittest.main()
