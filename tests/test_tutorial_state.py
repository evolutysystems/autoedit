# 初回起動チュートリアルの土台 (docs/request/ver15/resolve.md §2 / §12.1) の単体テスト
# 実行: python -m unittest discover -s tests
#
# 重点:
#   ・初回判定: 既存利用者 (更新で入った人) には自動で出さないこと (ver15 Q3)
#   ・進行状態の保存が setting.json の他の節を壊さないこと
#   ・設定画面など「settings を丸ごと保存する画面」で進行状態が巻き戻らないこと
#     (ver11 resolve2 の出力キャンバス焼き付きと同じ形の事故 / ver15 D3)
#   ・入れ子キーの補完 (tutorial.state は入れ子のため _merge_with_defaults では届かない)
import copy
import json
import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.gui.tutorial import registry, state
from src.settings import settings_window as sw

try:
    from PySide6.QtWidgets import QApplication, QPushButton
    _QT_AVAILABLE = True
except Exception:  # noqa: BLE001 (PySide6 が無い環境ではスキップする)
    _QT_AVAILABLE = False


# テスト中だけ QApplication を 1 つ共有する (ウィジェットの生成に必要)
def _app():
    return QApplication.instance() or QApplication([])


# setting.json を一時ファイルへ差し替えるテストの土台
class _SettingsFileCase(unittest.TestCase):

    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.path = os.path.join(self._dir.name, "setting.json")
        patcher = mock.patch.object(sw, "SETTINGS_FILE", self.path)
        patcher.start()
        self.addCleanup(patcher.stop)
        dir_patcher = mock.patch.object(sw, "SETTINGS_DIR", self._dir.name)
        dir_patcher.start()
        self.addCleanup(dir_patcher.stop)

    def write(self, data):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=4)

    def read(self):
        with open(self.path, "r", encoding="utf-8") as f:
            return json.load(f)


# 既定値そのままの設定 (まっさらな初回起動に相当)
def _fresh():
    return copy.deepcopy(sw.DEFAULT_SETTINGS)


class DefaultsTest(unittest.TestCase):

    # 配布物に tutorial 節があること (無いと何も始まらない)
    def test_default_settings_has_tutorial(self):
        tutorial = sw.DEFAULT_SETTINGS["tutorial"]
        self.assertTrue(tutorial["enabled"])
        self.assertTrue(tutorial["auto_start"])
        self.assertFalse(tutorial["state"]["wizard_done"])
        self.assertEqual(tutorial["state"]["done_chapters"], [])

    # 入れ子 (state / chapters / overlay / wizard) の欠落キーが補完されること。
    # _merge_with_defaults はセクション単位の浅いマージのため、ここが無いと
    # 章が増えても古い setting.json には現れない (resolve §2.3)。
    def test_nested_keys_are_filled(self):
        data = _fresh()
        data["tutorial"] = {"enabled": True, "state": {"wizard_done": True}}
        merged = sw._merge_with_defaults(data)
        # マージだけでは入れ子の欠落キーが埋まらない
        self.assertNotIn("done_chapters", merged["tutorial"]["state"])
        changed = sw._fill_tutorial_nested_defaults(merged)
        self.assertTrue(changed, "補完したら永続化のため True を返すこと")
        self.assertEqual(merged["tutorial"]["state"]["done_chapters"], [])
        self.assertTrue(merged["tutorial"]["state"]["wizard_done"],
                        "既存値は上書きしないこと")
        self.assertIn("dim_opacity", merged["tutorial"]["overlay"])

    # 既定どおりの設定では何も補完しない (無駄な保存を起こさない)
    def test_complete_settings_are_untouched(self):
        merged = sw._merge_with_defaults(_fresh())
        self.assertFalse(sw._fill_tutorial_nested_defaults(merged))


class FirstRunTest(unittest.TestCase):

    # まっさらな設定は初回 (ウィザードを自動で開く)
    def test_fresh_settings_is_first_run(self):
        self.assertTrue(state.is_first_run(_fresh()))

    # 一度見たら出さない
    def test_done_is_not_first_run(self):
        data = _fresh()
        data["tutorial"]["state"]["wizard_done"] = True
        self.assertFalse(state.is_first_run(data))

    # スキップした人にも出さない (ver15 Q7)
    def test_skipped_is_not_first_run(self):
        data = _fresh()
        data["tutorial"]["state"]["skipped"] = True
        self.assertFalse(state.is_first_run(data))

    # 機能 OFF / 自動表示 OFF では出さない
    def test_disabled_is_not_first_run(self):
        data = _fresh()
        data["tutorial"]["enabled"] = False
        self.assertFalse(state.is_first_run(data))
        data = _fresh()
        data["tutorial"]["auto_start"] = False
        self.assertFalse(state.is_first_run(data))

    # 保存したプロジェクトの履歴がある人は「既存利用者」なので出さない (ver15 Q3)
    def test_recent_projects_count_as_usage(self):
        for key in ("recent", "recent_archive"):
            data = _fresh()
            data["timeline"]["project"][key] = ["D:/videos/a.timeline.json"]
            self.assertTrue(state.has_usage_traces(data), key)
            self.assertFalse(state.is_first_run(data), key)

    # 空文字だけの履歴は痕跡とみなさない
    def test_blank_recent_is_not_usage(self):
        data = _fresh()
        data["timeline"]["project"]["recent"] = ["", "   "]
        self.assertFalse(state.has_usage_traces(data))
        self.assertTrue(state.is_first_run(data))

    # 出力先を自分で変えている人も既存利用者とみなす
    def test_custom_output_dir_counts_as_usage(self):
        data = _fresh()
        data["general"]["output_directory"] = "E:/exports"
        self.assertTrue(state.has_usage_traces(data))

    # インストーラが入れる既定 (利用者の動画フォルダ) は痕跡ではない
    def test_default_video_dir_is_not_usage(self):
        data = _fresh()
        data["general"]["output_directory"] = os.path.join(
            os.path.expanduser("~"), "Videos")
        self.assertFalse(state.has_usage_traces(data))
        self.assertTrue(state.is_first_run(data))


class StateUpdateTest(_SettingsFileCase):

    # 章の完了が setting.json へ残り、他の節を壊さないこと
    def test_mark_chapter_done_persists(self):
        data = _fresh()
        data["general"]["output_directory"] = "E:/exports"
        self.write(data)

        settings = copy.deepcopy(data)
        state.mark_chapter_done(settings, state.CHAPTER_CLIP)

        stored = self.read()
        self.assertEqual(stored["tutorial"]["state"]["done_chapters"],
                         [state.CHAPTER_CLIP])
        self.assertEqual(stored["general"]["output_directory"], "E:/exports",
                         "他の節を書き換えないこと")
        # 手元の settings へも反映して、開いている画面が古い値を持たないこと
        self.assertEqual(settings["tutorial"]["state"]["done_chapters"],
                         [state.CHAPTER_CLIP])

    # 同じ章を 2 回完了にしても重複しない
    def test_mark_chapter_done_is_idempotent(self):
        self.write(_fresh())
        settings = _fresh()
        state.mark_chapter_done(settings, state.CHAPTER_CLIP)
        state.mark_chapter_done(settings, state.CHAPTER_CLIP)
        self.assertEqual(self.read()["tutorial"]["state"]["done_chapters"],
                         [state.CHAPTER_CLIP])

    # 予約 → 取り出しで消える (出すのは 1 回だけ)
    def test_arm_and_take_pending(self):
        self.write(_fresh())
        settings = _fresh()
        state.arm_chapter(settings, state.CHAPTER_TIMELINE)
        self.assertTrue(state.is_armed(settings, state.CHAPTER_TIMELINE))

        self.assertEqual(state.take_pending(settings, state.CHAPTER_TIMELINE),
                         state.CHAPTER_TIMELINE)
        self.assertFalse(state.is_armed(settings, state.CHAPTER_TIMELINE))
        # 2 回目は出ない
        self.assertIsNone(state.take_pending(settings, state.CHAPTER_TIMELINE))

    # 無効にした章の予約は取り出さずに捨てる
    def test_take_pending_skips_disabled_chapter(self):
        self.write(_fresh())
        settings = _fresh()
        state.arm_chapter(settings, state.CHAPTER_TIMELINE)
        settings["tutorial"]["chapters"]["timeline"] = False
        self.assertIsNone(state.take_pending(settings, state.CHAPTER_TIMELINE))
        self.assertFalse(state.is_armed(settings, state.CHAPTER_TIMELINE))

    # 機能 OFF では予約があっても取り出さない (予約は残す)
    def test_take_pending_respects_enabled(self):
        self.write(_fresh())
        settings = _fresh()
        state.arm_chapter(settings, state.CHAPTER_TIMELINE)
        settings["tutorial"]["enabled"] = False
        self.assertIsNone(state.take_pending(settings, state.CHAPTER_TIMELINE))
        self.assertTrue(state.is_armed(settings, state.CHAPTER_TIMELINE))

    # ウィザードの終わりに予約で出す章がまとめて積まれる
    def test_arm_deferred_chapters(self):
        self.write(_fresh())
        settings = _fresh()
        state.arm_deferred_chapters(settings)
        self.assertEqual(self.read()["tutorial"]["state"]["pending_chapters"],
                         list(state.PENDING_CHAPTERS))

    # 完了にすると予約は外れる
    def test_done_clears_pending(self):
        self.write(_fresh())
        settings = _fresh()
        state.arm_chapter(settings, state.CHAPTER_TIMELINE)
        state.mark_chapter_done(settings, state.CHAPTER_TIMELINE)
        stored = self.read()["tutorial"]["state"]
        self.assertEqual(stored["pending_chapters"], [])
        self.assertEqual(stored["done_chapters"], [state.CHAPTER_TIMELINE])

    # 最初からやり直すと 3 つのフラグが初期へ戻る
    def test_reset(self):
        self.write(_fresh())
        settings = _fresh()
        state.mark_wizard_done(settings)
        state.mark_chapter_done(settings, state.CHAPTER_CLIP)
        state.mark_skipped(settings)
        state.reset(settings)
        stored = self.read()["tutorial"]["state"]
        self.assertFalse(stored["wizard_done"])
        self.assertFalse(stored["skipped"])
        self.assertEqual(stored["done_chapters"], [])
        self.assertEqual(stored["pending_chapters"], [])

    # 一覧表示用の状態 ("done" / "pending" / "todo")
    def test_chapter_status(self):
        self.write(_fresh())
        settings = _fresh()
        self.assertEqual(state.chapter_status(settings, state.CHAPTER_CLIP), "todo")
        state.mark_chapter_done(settings, state.CHAPTER_CLIP)
        self.assertEqual(state.chapter_status(settings, state.CHAPTER_CLIP), "done")
        state.arm_chapter(settings, state.CHAPTER_CLIP)
        self.assertEqual(state.chapter_status(settings, state.CHAPTER_CLIP), "pending")

    # tutorial 節がまったく無い setting.json でも保存できる (旧版からの更新)
    def test_save_into_settings_without_tutorial_section(self):
        data = _fresh()
        del data["tutorial"]
        self.write(data)
        state.mark_chapter_done(_fresh(), state.CHAPTER_CLIP)
        self.assertEqual(self.read()["tutorial"]["state"]["done_chapters"],
                         [state.CHAPTER_CLIP])


class SaveGuardTest(_SettingsFileCase):

    # 設定画面などが古い settings を丸ごと保存しても、進行状態は巻き戻らない
    # (ver15 D3: 守りを保存の出口 1 か所へ寄せる)
    def test_save_settings_keeps_progress(self):
        self.write(_fresh())
        # 画面が開いた時点の設定 (進行状態は空)
        opened = _fresh()
        # そのあいだにチュートリアルが進む
        state.mark_chapter_done(_fresh(), state.CHAPTER_CLIP)
        # 画面が「保存」を押す
        opened["general"]["output_directory"] = "E:/exports"
        sw.save_settings(opened)

        stored = self.read()
        self.assertEqual(stored["tutorial"]["state"]["done_chapters"],
                         [state.CHAPTER_CLIP], "進行状態が巻き戻っている")
        self.assertEqual(stored["general"]["output_directory"], "E:/exports",
                         "画面が変えた値は保存されること")

    # 進行状態以外の tutorial の値 (自動表示の ON/OFF) は通常どおり保存される
    def test_save_settings_stores_auto_start(self):
        self.write(_fresh())
        settings = _fresh()
        settings["tutorial"]["auto_start"] = False
        sw.save_settings(settings)
        self.assertFalse(self.read()["tutorial"]["auto_start"])

    # setting.json が無い初回でも保存できる
    def test_save_settings_without_existing_file(self):
        settings = _fresh()
        sw.save_settings(settings)
        self.assertTrue(os.path.exists(self.path))
        self.assertIn("tutorial", self.read())


@unittest.skipUnless(_QT_AVAILABLE, "PySide6 が利用できないためスキップ")
class RegistryTest(unittest.TestCase):

    def setUp(self):
        _app()
        registry.clear()
        self.addCleanup(registry.clear)

    # 登録したものを名前で引ける
    def test_register_and_target(self):
        button = QPushButton()
        self.addCleanup(button.deleteLater)
        registry.register_targets({"clip.run_button": button})
        self.assertIs(registry.target("clip.run_button"), button)
        self.assertEqual(registry.keys(), ["clip.run_button"])

    # None や空のキーは黙って無視する (画面の構築を妨げない)
    def test_invalid_registration_is_ignored(self):
        self.assertFalse(registry.register("clip.run_button", None))
        self.assertFalse(registry.register("", object()))
        registry.register_targets(None)
        self.assertEqual(registry.keys(), [])

    # 登録の無いキーは None (その段は飛ばされる)
    def test_missing_target(self):
        self.assertIsNone(registry.target("nothing.here"))
        self.assertIsNone(registry.visible_target("nothing.here"))

    # 隠れている部品は visible_target では返さない
    def test_hidden_target_is_not_visible(self):
        button = QPushButton()
        self.addCleanup(button.deleteLater)
        registry.register("clip.run_button", button)
        self.assertIsNone(registry.visible_target("clip.run_button"),
                          "表示されていない部品は対象にしない")


if __name__ == "__main__":
    unittest.main()
