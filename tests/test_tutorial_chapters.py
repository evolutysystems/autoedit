# チュートリアルの章と段の定義 (docs/request/ver15/resolve.md §4 / §12.1) の単体テスト
# 実行: python -m unittest discover -s tests
#
# chapters.py は Qt を知らないデータのため、画面を起こさずに回せる。
# 重点:
#   ・設定で章ごと切れること (tutorial.enabled / tutorial.chapters.*)
#   ・段が指す registry キーが、実際に画面が登録しているキーと食い違っていないこと
#     (食い違うと段が黙って飛ばされ、気付けないまま配布されてしまう)
#   ・文言が lambda で持たれていること (言語切替で貼り替えられる / §5.4)
import copy
import os
import re
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.gui.tutorial import chapters, state
from src.settings import settings_window as sw

# 画面側が register_targets で登録しているキーを集める正規表現 (S2 の実装)
_KEY_PATTERN = re.compile(r'"([a-z_]+(?:\.[a-z_0-9]+)+)"\s*:')

# register_targets を呼んでいるファイル (resolve §3.1)
_TARGET_FILES = (
    "src/gui/main_window.py",
    "src/gui/archive_tab.py",
    "src/settings/settings_window.py",
    "src/gui/timeline/timeline_editor_dialog.py",
    "src/gui/timeline/archive_timeline_dialog.py",
)


# 既定の設定 (tutorial 節だけを使う)
def _settings():
    return copy.deepcopy(sw.DEFAULT_SETTINGS)


# 画面側が登録しているキーの一覧をソースから集める
def _registered_keys():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    keys = set()
    for name in _TARGET_FILES:
        path = os.path.join(root, *name.split("/"))
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        for match in re.finditer(r"register_targets\(\{(.*?)\}\)", text, re.S):
            keys.update(_KEY_PATTERN.findall(match.group(1)))
    return keys


class ChapterDefinitionTest(unittest.TestCase):

    # 章 ID は state 側の定数と設定のキーに揃っていること
    def test_chapter_ids_match_settings(self):
        allowed = set(sw.DEFAULT_SETTINGS["tutorial"]["chapters"])
        self.assertTrue(chapters.CHAPTERS)
        for chapter_id in chapters.CHAPTERS:
            self.assertIn(chapter_id, allowed)

    # 章名と段の文言は呼ぶたびに作られること (lambda で持つ / §5.4)
    def test_texts_are_callables(self):
        for chapter_id in chapters.CHAPTERS:
            chapter = chapters.chapter(chapter_id)
            self.assertTrue(chapter.title())
            for step in chapter.steps:
                self.assertTrue(step.title(), chapter_id)
                self.assertTrue(step.body(), chapter_id)

    # 段が指すキーは、画面側が実際に登録しているキーであること
    def test_step_keys_are_registered_by_screens(self):
        registered = _registered_keys()
        self.assertIn("clip.run_button", registered)     # 集め方そのものの確認
        for chapter_id in chapters.CHAPTERS:
            for index, step in enumerate(chapters.chapter(chapter_id).steps, 1):
                for key in step.keys:
                    self.assertIn(key, registered,
                                  "{} 段 {} のキーが未登録".format(chapter_id, index))

    # タブ番号を指す段は、タブバーを対象にしていること
    def test_tab_index_targets_tab_bar(self):
        for chapter_id in chapters.CHAPTERS:
            for step in chapters.chapter(chapter_id).steps:
                if step.tab_index is None:
                    continue
                self.assertTrue(all(key.endswith("tab_bar") for key in step.keys))

    # 本人の操作を待つ段は「次へ」を出さない = advance が click であること
    def test_click_steps_declare_advance(self):
        for chapter_id in chapters.CHAPTERS:
            for step in chapters.chapter(chapter_id).steps:
                self.assertIn(step.advance,
                              (chapters.ADVANCE_MANUAL, chapters.ADVANCE_CLICK))


class StepsForTest(unittest.TestCase):

    # 既定の設定では C1 (クリップ用) が 5 段出る
    def test_clip_chapter_has_five_steps(self):
        steps = chapters.steps_for(state.CHAPTER_CLIP, _settings())
        self.assertEqual(len(steps), 5)

    # 機能ごと無効なら 1 段も出ない
    def test_disabled_feature_hides_all(self):
        settings = _settings()
        settings["tutorial"]["enabled"] = False
        self.assertEqual(chapters.steps_for(state.CHAPTER_CLIP, settings), [])

    # 章だけ無効にすればその章が出ない (配布後に困った章を切る口 / §8)
    def test_disabled_chapter_hides_chapter(self):
        settings = _settings()
        settings["tutorial"]["chapters"]["clip"] = False
        self.assertEqual(chapters.steps_for(state.CHAPTER_CLIP, settings), [])

    # 未定義の章 ID を渡しても落ちない (まだ実装していない章 / S7・S8)
    def test_unknown_chapter_is_empty(self):
        self.assertEqual(chapters.steps_for("not_a_chapter", _settings()), [])
        self.assertEqual(chapters.steps_for(state.CHAPTER_TIMELINE, _settings()), [])
        self.assertEqual(chapters.title_of(state.CHAPTER_TIMELINE), "")

    # 段の require が偽なら、その段だけ落ちる
    def test_step_require_filters_single_step(self):
        settings = _settings()
        chapter = chapters.Chapter("tmp", lambda: "t", (
            chapters.Step(keys=("a.b",), title=lambda: "1", body=lambda: "x"),
            chapters.Step(keys=("a.c",), title=lambda: "2", body=lambda: "x",
                          require=lambda _s: False),
        ))
        chapters.CHAPTERS["tmp"] = chapter
        settings["tutorial"]["chapters"]["tmp"] = True
        try:
            steps = chapters.steps_for("tmp", settings)
        finally:
            del chapters.CHAPTERS["tmp"]
        self.assertEqual([step.title() for step in steps], ["1"])

    # require が例外を投げても段を出さないだけで、章は壊れない
    def test_step_require_error_is_safe(self):
        step = chapters.Step(keys=("a.b",), title=lambda: "1", body=lambda: "x",
                             require=lambda _s: 1 / 0)
        self.assertFalse(step.allowed(_settings()))

    # 章の並びは自動で出す順 → 予約で出す順 (§4.3)
    def test_chapter_ids_order(self):
        order = chapters.chapter_ids()
        self.assertEqual(order[0], state.CHAPTER_CLIP)


if __name__ == "__main__":
    unittest.main()
