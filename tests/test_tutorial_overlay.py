# コーチマーク (docs/request/ver15/resolve.md §5 / §12.1) の単体テスト
# 実行: python -m unittest discover -s tests
#
# オフスクリーンの Qt で実際にオーバーレイを出して確かめる。重点:
#   ・穴が対象の矩形 + 余白になること
#   ・**穴の内側がマスクの外** = クリックが下の部品へ届くこと (§5.2 / 操作を奪わない)
#   ・対象が無い段は黙って飛ばし、章は続けること (§5.3)
#   ・本人の操作を待つ段は「次へ」を出さず、対象を押したら進むこと (§5.4)
#   ・スキップ・窓を閉じたときに進行状態へ正しく書くこと (§5.2 / §5.3)
import copy
import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.gui.tutorial import chapters, registry, state
from src.settings import settings_window as sw

try:
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import (
        QApplication,
        QMessageBox,
        QPushButton,
        QVBoxLayout,
        QWidget,
    )
    _QT_AVAILABLE = True
except Exception:  # noqa: BLE001 (PySide6 が無い環境ではスキップする)
    _QT_AVAILABLE = False

if _QT_AVAILABLE:
    from src.gui.tutorial import overlay


# テスト中だけ QApplication を 1 つ共有する
def _app():
    return QApplication.instance() or QApplication([])


# 試験用の章を 1 つ作る (本物の C1 に依存しないようにする)
def _chapter(steps, chapter_id="test_chapter"):
    return chapters.Chapter(chapter_id, lambda: "テスト章", steps)


@unittest.skipUnless(_QT_AVAILABLE, "PySide6 が無い環境ではスキップ")
class CoachOverlayTest(unittest.TestCase):

    def setUp(self):
        _app()
        self.settings = copy.deepcopy(sw.DEFAULT_SETTINGS)
        self.settings["tutorial"]["chapters"]["test_chapter"] = True
        # 進行状態は setting.json へ書かせない (保存の呼ばれ方だけを見る)
        patcher = mock.patch.object(state, "save_tutorial_state")
        self.saved = patcher.start()
        self.addCleanup(patcher.stop)
        # ログ送信もしない
        telemetry_patcher = mock.patch.object(overlay.telemetry, "event")
        telemetry_patcher.start()
        self.addCleanup(telemetry_patcher.stop)
        registry.clear()
        self.addCleanup(registry.clear)
        self.addCleanup(overlay.stop)
        # 章の表へ試験用の章を入れ、後片付けで必ず戻す
        self.addCleanup(lambda: chapters.CHAPTERS.pop("test_chapter", None))

        # 対象の部品を 2 つ持つ窓
        self.window = QWidget()
        self.window.resize(800, 600)
        root = QVBoxLayout(self.window)
        self.first = QPushButton("1 つめ", self.window)
        self.second = QPushButton("2 つめ", self.window)
        root.addWidget(self.first)
        root.addStretch(1)
        root.addWidget(self.second)
        self.window.show()
        QApplication.processEvents()
        self.addCleanup(self.window.close)
        registry.register_targets({"t.first": self.first, "t.second": self.second})

    # 試験用の章を仕込んで開始する
    def _start(self, steps):
        chapters.CHAPTERS["test_chapter"] = _chapter(steps)
        runner = overlay.start_chapter(self.settings, "test_chapter",
                                       fallback_window=self.window)
        QApplication.processEvents()
        return runner

    def _step(self, key, advance=chapters.ADVANCE_MANUAL, title="見出し"):
        return chapters.Step(keys=(key,) if key else (), title=lambda: title,
                             body=lambda: "本文", advance=advance)

    # 穴は対象の矩形 + 余白 (hole_padding_px) になる
    def test_hole_covers_target_with_padding(self):
        runner = self._start([self._step("t.first")])
        self.assertIsNotNone(runner)
        padding = self.settings["tutorial"]["overlay"]["hole_padding_px"]
        expected = self.first.rect()
        top_left = self.first.mapTo(self.window, expected.topLeft())
        from PySide6.QtCore import QRect
        expected = QRect(top_left, expected.size()).adjusted(
            -padding, -padding, padding, padding)
        self.assertEqual(runner._overlay.hole(), expected)

    # 穴の内側はマスクの外 = クリックが下の本物の部品へ届く (§5.2)
    def test_hole_is_outside_mask(self):
        runner = self._start([self._step("t.first")])
        mask = runner._overlay.mask()
        self.assertFalse(mask.isEmpty())
        center = runner._overlay.hole().center()
        self.assertFalse(mask.contains(QPoint(center.x(), center.y())))
        # 暗転している側はオーバーレイが受け取る (誤操作を防ぐ)
        self.assertTrue(mask.contains(QPoint(runner._overlay.width() - 2,
                                             runner._overlay.height() - 2)))
        # 吹き出しは押せる (マスクに含まれる)
        self.assertTrue(mask.contains(runner._overlay.bubble.geometry().center()))

    # 「次へ」で段が進み、最後の段の後で章が完了する
    def test_advance_completes_chapter(self):
        done = []
        runner = self._start([self._step("t.first"), self._step("t.second")])
        runner.finished.connect(lambda cid, ok: done.append((cid, ok)))
        self.assertEqual(runner.index(), 0)
        runner.advance()
        self.assertEqual(runner.index(), 1)
        runner.advance()
        self.assertEqual(done, [("test_chapter", True)])
        self.assertFalse(runner.is_active())
        # 完了は進行状態へ書かれる
        self.assertTrue(self.saved.called)
        self.assertIn("test_chapter",
                      self.saved.call_args[0][0]["done_chapters"])

    # 対象が画面に無い段は黙って飛ばし、章は続ける (§5.3)
    def test_missing_target_step_is_skipped(self):
        runner = self._start([self._step("t.nothing"), self._step("t.second")])
        self.assertIsNotNone(runner)
        self.assertEqual(runner.index(), 1)

    # 隠れている部品も「無い」と見なす (別タブにある段 / §5.3)
    def test_hidden_target_is_skipped(self):
        self.first.hide()
        QApplication.processEvents()
        runner = self._start([self._step("t.first"), self._step("t.second")])
        self.assertEqual(runner.index(), 1)

    # 対象が 1 つも無ければ章を出さず、完了にもしない (§5.3)
    def test_no_target_at_all_does_not_start(self):
        runner = self._start([self._step("t.nothing")])
        self.assertIsNone(runner)
        self.assertFalse(overlay.is_running())
        self.assertFalse(self.saved.called)

    # 本人の操作を待つ段は「次へ」を押せない状態で出し、押されたら進む (§5.4)
    def test_click_step_waits_for_the_real_click(self):
        runner = self._start([
            self._step("t.first", advance=chapters.ADVANCE_CLICK),
            self._step("t.second"),
        ])
        self.assertFalse(runner._overlay.bubble.next_button.isEnabled())
        runner.advance()        # キーでも「次へ」でも進まない段
        self.assertEqual(runner.index(), 0)
        self.first.click()      # 本物の部品を押す
        QApplication.processEvents()
        self.assertEqual(runner.index(), 1)
        self.assertTrue(runner._overlay.bubble.next_button.isEnabled())

    # タブを押させる段: **もうそのタブが開いている**なら「次へ」で進める
    # (2026-12-09 の報告。押しても何も変わらないので待ち続けてしまっていた)
    def test_tab_step_already_open_can_advance(self):
        from PySide6.QtWidgets import QTabWidget
        tabs = QTabWidget(self.window)
        tabs.addTab(QWidget(), "1 枚目")
        tabs.addTab(QWidget(), "2 枚目")
        tabs.setCurrentIndex(1)
        tabs.show()
        QApplication.processEvents()
        registry.register("t.tab_bar", tabs.tabBar())
        runner = self._start([
            chapters.Step(keys=("t.tab_bar",), title=lambda: "タブ",
                          body=lambda: "本文", tab_index=1,
                          advance=chapters.ADVANCE_CLICK),
            self._step("t.second"),
        ])
        self.assertTrue(runner._overlay.bubble.next_button.isEnabled())
        runner.advance()
        self.assertEqual(runner.index(), 1)

    # タブを押させる段: **別のタブ**へ切り替えただけでは進まない
    def test_tab_step_waits_for_the_right_tab(self):
        from PySide6.QtWidgets import QTabWidget
        tabs = QTabWidget(self.window)
        tabs.addTab(QWidget(), "1 枚目")
        tabs.addTab(QWidget(), "2 枚目")
        tabs.addTab(QWidget(), "3 枚目")
        tabs.show()
        QApplication.processEvents()
        registry.register("t.tab_bar", tabs.tabBar())
        runner = self._start([
            chapters.Step(keys=("t.tab_bar",), title=lambda: "タブ",
                          body=lambda: "本文", tab_index=1,
                          advance=chapters.ADVANCE_CLICK),
            self._step("t.second"),
        ])
        self.assertFalse(runner._overlay.bubble.next_button.isEnabled())
        tabs.setCurrentIndex(2)         # 関係ないタブ
        QTest.qWait(50)
        self.assertEqual(runner.index(), 0)
        tabs.setCurrentIndex(1)         # 案内しているタブ
        QTest.qWait(50)
        self.assertEqual(runner.index(), 1)

    # スキップは確認を 1 回出し、「はい」なら以降は自動で出さない (§5.2 / Q7)
    def test_skip_marks_skipped(self):
        runner = self._start([self._step("t.first")])
        with mock.patch.object(QMessageBox, "question",
                               return_value=QMessageBox.Yes) as ask:
            runner.skip()
        self.assertTrue(ask.called)
        self.assertFalse(runner.is_active())
        self.assertTrue(self.saved.call_args[0][0]["skipped"])

    # 「いいえ」なら案内を続ける
    def test_skip_cancelled_keeps_running(self):
        runner = self._start([self._step("t.first")])
        with mock.patch.object(QMessageBox, "question",
                               return_value=QMessageBox.No):
            runner.skip()
        self.assertTrue(runner.is_active())
        self.assertFalse(self.saved.called)

    # 窓が閉じたら残りを予約へ戻す (§5.3)
    def test_window_closed_rearms_chapter(self):
        runner = self._start([self._step("t.first"), self._step("t.second")])
        self.window.hide()
        QApplication.processEvents()
        runner._follow()
        self.assertFalse(runner.is_active())
        self.assertIn("test_chapter",
                      self.saved.call_args[0][0]["pending_chapters"])

    # 案内は同時に 1 枚だけ (resolve §11)
    def test_only_one_overlay_at_a_time(self):
        first = self._start([self._step("t.first")])
        self.assertIsNotNone(first)
        second = overlay.start_chapter(self.settings, "test_chapter",
                                       fallback_window=self.window)
        self.assertIsNone(second)
        self.assertTrue(first.is_active())

    # 対象を持たない段は吹き出しだけを出す (§5.4 / key 空)
    def test_step_without_target_shows_bubble_only(self):
        runner = self._start([self._step("")])
        self.assertIsNotNone(runner)
        self.assertFalse(runner._overlay.hole().isValid())
        self.assertTrue(runner._overlay.bubble.isVisible())

    # これから現れる対象は少しだけ待つ (設定画面のように後から開く画面 / §5.3)
    def test_wait_step_waits_for_a_late_target(self):
        late = QPushButton("あとから", self.window)
        late.hide()
        runner = self._start([
            self._step("t.first"),
            chapters.Step(keys=("t.late",), title=lambda: "待つ段",
                          body=lambda: "本文", wait=True),
        ])
        runner.advance()
        # まだ対象が無いので段は出ていない (待っている)
        self.assertEqual(runner.index(), 0)
        registry.register("t.late", late)
        late.show()
        QTest.qWait(500)
        self.assertEqual(runner.index(), 1)
        self.assertTrue(runner.is_active())

    # 待っても現れなければ、その段を飛ばして章を終える
    def test_wait_step_gives_up(self):
        settings = self.settings
        settings["tutorial"]["overlay"]["target_wait_ms"] = 300
        runner = self._start([
            self._step("t.first"),
            chapters.Step(keys=("t.never",), title=lambda: "来ない段",
                          body=lambda: "本文", wait=True),
        ])
        runner.advance()
        QTest.qWait(800)
        self.assertFalse(runner.is_active())
        self.assertIn("test_chapter", self.saved.call_args[0][0]["done_chapters"])

    # タブ番号は「タブバーを受けて番号を返すもの」でも指せる (§5.4)
    def test_callable_tab_index(self):
        from PySide6.QtWidgets import QTabWidget
        tabs = QTabWidget(self.window)
        tabs.addTab(QWidget(), "1 枚目")
        tabs.addTab(QWidget(), "2 枚目")
        tabs.show()
        QApplication.processEvents()
        registry.register("t.tab_bar", tabs.tabBar())
        runner = self._start([
            chapters.Step(keys=("t.tab_bar",), title=lambda: "タブ",
                          body=lambda: "本文", tab_index=lambda bar: 1),
        ])
        expected = tabs.tabBar().tabRect(1)
        self.assertEqual(runner._overlay.hole().width(),
                         expected.width() + 2 * self.settings["tutorial"]["overlay"]["hole_padding_px"])

    # 窓の大きさが変わってもオーバーレイが窓いっぱいに追う (§5.3)
    def test_overlay_follows_window_resize(self):
        runner = self._start([self._step("t.first")])
        self.window.resize(900, 700)
        QApplication.processEvents()
        runner._follow()
        self.assertEqual(runner._overlay.size(), self.window.size())


if __name__ == "__main__":
    unittest.main()
