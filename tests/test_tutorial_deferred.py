# 予約したチュートリアルの章を、編集画面が出たときに取り出す部分の単体テスト
# 実行: python -m unittest discover -s tests
# 重点 (docs/request/ver15/resolve.md §4.3 / S8):
#   ・Timeline 編集画面は C4、切り抜き編集画面は C5 を出すこと
#   ・画面が出ていなければ何もしないこと
#   ・チュートリアルが失敗しても編集画面を止めないこと
#   ・予約は 1 回で消え、2 度目に開いても出ないこと (take_pending)
import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.gui import tutorial
from src.gui.timeline import archive_timeline_dialog as archive_module
from src.gui.timeline import timeline_editor_dialog as module
from src.gui.tutorial import state
from src.settings.settings_window import DEFAULT_SETTINGS


# 画面の代わり (束縛していないメソッドへ渡す)
class _FakeDialog:

    def __init__(self, visible=True, settings=None):
        self._visible = visible
        self._settings = settings if settings is not None else {}

    def isVisible(self):
        return self._visible

    # 本物のフックを借りる (章の決め方まで含めて試すため)
    _tutorial_chapter = module.TimelineEditorDialog._tutorial_chapter


class TutorialChapterHookTest(unittest.TestCase):

    # 画面ごとに出す章が違う
    def test_each_editor_has_its_own_chapter(self):
        self.assertEqual(
            module.TimelineEditorDialog._tutorial_chapter(_FakeDialog()),
            state.CHAPTER_TIMELINE)
        self.assertEqual(
            archive_module.ArchiveTimelineDialog._tutorial_chapter(_FakeDialog()),
            state.CHAPTER_ARCHIVE_TIMELINE)

    # 予約があれば、その画面を親にして章を出す
    def test_pending_chapter_starts_with_the_dialog(self):
        dialog = _FakeDialog(settings={"tutorial": {}})
        with mock.patch.object(tutorial, "run_pending") as run:
            module.TimelineEditorDialog._start_pending_tutorial(dialog)
        run.assert_called_once_with(dialog._settings, state.CHAPTER_TIMELINE,
                                    window=dialog)

    # 画面が出ていなければ何もしない (閉じた直後のシングルショット)
    def test_hidden_dialog_does_nothing(self):
        dialog = _FakeDialog(visible=False)
        with mock.patch.object(tutorial, "run_pending") as run:
            module.TimelineEditorDialog._start_pending_tutorial(dialog)
        self.assertFalse(run.called)

    # チュートリアル側が落ちても、編集画面は開いたまま
    def test_failure_does_not_escape(self):
        dialog = _FakeDialog()
        with mock.patch.object(tutorial, "run_pending",
                               side_effect=RuntimeError("壊れた")):
            module.TimelineEditorDialog._start_pending_tutorial(dialog)


class TakePendingTest(unittest.TestCase):

    def setUp(self):
        self.settings = {"tutorial": dict(DEFAULT_SETTINGS["tutorial"])}
        self.settings["tutorial"]["state"] = {
            "wizard_done": True,
            "skipped": False,
            "done_chapters": [],
            "pending_chapters": [state.CHAPTER_TIMELINE,
                                 state.CHAPTER_ARCHIVE_TIMELINE],
            "seen_version": 1,
        }
        saver = mock.patch.object(state, "save_tutorial_state")
        self.saved = saver.start()
        self.addCleanup(saver.stop)

    # 予約は取り出した時点で消える (2 度目に開いても出ない / §4.3)
    def test_pending_is_taken_once(self):
        self.assertIsNotNone(state.take_pending(self.settings,
                                                state.CHAPTER_TIMELINE))
        self.assertIsNone(state.take_pending(self.settings,
                                             state.CHAPTER_TIMELINE))
        # もう一方の予約は残る
        self.assertIn(state.CHAPTER_ARCHIVE_TIMELINE,
                      state.load_state(self.settings)["pending_chapters"])

    # 予約していない章は取り出せない (勝手に出さない)
    def test_unarmed_chapter_is_not_taken(self):
        self.assertIsNone(state.take_pending(self.settings, state.CHAPTER_CLIP))


if __name__ == "__main__":
    unittest.main()
