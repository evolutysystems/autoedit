# 取得データの置き場 (archive.download.work_dir) の変更の単体テスト
# (docs/request/ver17/resolve.md §10.1)
# 実行: python -m unittest discover -s tests
#
# 重点:
#   ・欄の値 → 保存値の正規化 (空 / 既定と同じ / 別の絶対 / 相対)
#   ・検証 (相対・入れ子・空き不足・書けない場所)
#   ・同一ドライブ (os.replace) と別ドライブ (コピー → 照合 → ゴミ箱) の移動
#   ・コピーに失敗したら**元を残す** (元を先に消さない)
#   ・cache/ は移さずゴミ箱へ送る (取り直せる断片)
#   ・中止したら巻き戻す
import os
import tempfile
import unittest
from unittest import mock

from src.archive import config, work_dir_move


# ゴミ箱を使ったことにする差し替え (実際のシェル API は呼ばない)。
# 送られたパスを記録し、実体も消して「ゴミ箱へ入った」状態を作る。
class _FakeTrash:

    def __init__(self):
        self.sent = []

    def send_to_trash(self, paths):
        import shutil

        trashed, failed = [], []
        for path in paths:
            self.sent.append(path)
            try:
                if os.path.isdir(path):
                    shutil.rmtree(path)
                else:
                    os.remove(path)
            except OSError as e:
                failed.append({"path": path, "reason": str(e)})
                continue
            trashed.append(path)
        return {"trashed": trashed, "failed": failed}


def _write(path, size=16):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(b"x" * size)


class NormalizeForSaveTest(unittest.TestCase):

    # 空欄は既定 (相対 "archive_work") へ戻す
    def test_empty_falls_back_to_the_default(self):
        self.assertEqual(work_dir_move.normalize_for_save(""), "archive_work")
        self.assertEqual(work_dir_move.normalize_for_save("   "), "archive_work")

    # 既定の解決先そのものを指す絶対パスは相対へ畳む
    # (%LOCALAPPDATA% が変わっても追従させるため)
    def test_default_location_is_folded_back_to_a_relative_value(self):
        with tempfile.TemporaryDirectory() as base:
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": base}):
                default = work_dir_move.default_work_dir()
                self.assertEqual(work_dir_move.normalize_for_save(default),
                                 "archive_work")

    # それ以外の絶対パスはそのまま保存する
    def test_absolute_path_is_kept(self):
        self.assertEqual(work_dir_move.normalize_for_save(r"D:\stretheus\archive_work"),
                         os.path.normpath(r"D:\stretheus\archive_work"))

    # 相対パスは検証で弾く (保存値としては受け付けない)
    def test_relative_path_is_rejected(self):
        self.assertNotEqual(work_dir_move.validate_input("mywork"), "")
        self.assertEqual(work_dir_move.resolve_input("mywork"), "")


class CurrentWorkDirTest(unittest.TestCase):

    # 相対値は %LOCALAPPDATA%\Stretheus 基準で解決する
    def test_relative_value_resolves_under_the_user_data_folder(self):
        with tempfile.TemporaryDirectory() as base:
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": base}):
                self.assertEqual(
                    work_dir_move.current_work_dir({}),
                    os.path.join(base, "Stretheus", "archive_work"))

    # 解決するだけでフォルダは作らない (config.resolve_work_dir との違い)
    def test_does_not_create_the_folder(self):
        with tempfile.TemporaryDirectory() as base:
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": base}):
                path = work_dir_move.current_work_dir({})
            self.assertFalse(os.path.exists(path))

    # 絶対値はそのまま
    def test_absolute_value_is_used_as_is(self):
        settings = {"archive": {"download": {"work_dir": r"D:\mywork"}}}
        self.assertEqual(work_dir_move.current_work_dir(settings),
                         os.path.normpath(r"D:\mywork"))


class ValidateTest(unittest.TestCase):

    def test_relative_input(self):
        self.assertIn("絶対パス", work_dir_move.validate_input("archive_work"))

    def test_empty_input_is_allowed(self):
        self.assertEqual(work_dir_move.validate_input(""), "")

    # 作れない場所 (存在しないドライブ) は弾く
    def test_unwritable_place(self):
        self.assertNotEqual(work_dir_move.validate_input(r"\\?\nosuchdrive\x"), "")

    # 入れ子 (移動が自分自身を飲み込む) は弾く
    def test_nested_is_rejected(self):
        with tempfile.TemporaryDirectory() as base:
            inner = os.path.join(base, "inner")
            self.assertNotEqual(work_dir_move.validate_change(base, inner), "")
            self.assertNotEqual(work_dir_move.validate_change(inner, base), "")

    # 同じ場所は「変更なし」として扱う (尋ねない)
    def test_same_path_ignores_separator_and_case(self):
        self.assertTrue(work_dir_move.same_path(r"D:\A\b", r"d:/a/B"))

    # 移動に必要な空きが無ければ、不足を具体的に出して弾く (別ドライブのとき)
    def test_not_enough_free_space(self):
        with tempfile.TemporaryDirectory() as base:
            old = os.path.join(base, "old")
            new = os.path.join(base, "new")
            os.makedirs(old)
            with mock.patch("src.utils.disk.free_bytes", return_value=10), \
                    mock.patch.object(work_dir_move, "same_drive",
                                      return_value=False):
                message = work_dir_move.validate_change(old, new,
                                                        required_bytes=1024)
        self.assertIn("空き容量が足りません", message)

    # 同じドライブ内の移動では空きを要求しない (os.replace で済むため)。
    # 「C: が手狭だから C: 内の広い場所へ移す」操作を自分で塞がない。
    def test_same_drive_does_not_need_free_space(self):
        with tempfile.TemporaryDirectory() as base:
            old = os.path.join(base, "old")
            new = os.path.join(base, "new")
            os.makedirs(old)
            with mock.patch("src.utils.disk.free_bytes", return_value=10):
                self.assertEqual(
                    work_dir_move.validate_change(old, new, required_bytes=1024),
                    "")

    # 空きを測れない環境では止めない (測れないことを理由に機能を奪わない)
    def test_unmeasurable_free_space_does_not_block(self):
        with tempfile.TemporaryDirectory() as base:
            old = os.path.join(base, "old")
            new = os.path.join(base, "new")
            with mock.patch("src.utils.disk.free_bytes", return_value=None):
                self.assertEqual(
                    work_dir_move.validate_change(old, new, required_bytes=1024), "")


class PlanMoveTest(unittest.TestCase):

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.old = os.path.join(self._temp.name, "old")
        self.new = os.path.join(self._temp.name, "new")
        _write(os.path.join(self.old, "vod_1.mp4"), 100)
        _write(os.path.join(self.old, "chat_1.json"), 20)
        _write(os.path.join(self.old, "vod_1.media", "clip.mp4"), 30)
        _write(os.path.join(self.old, "cache", "1", "source", "0.ts"), 500)

    def tearDown(self):
        self._temp.cleanup()

    # 中身は丸ごと数える。cache/ だけは別扱い (移さずゴミ箱へ)
    def test_counts_everything_but_the_cache(self):
        plan = work_dir_move.plan_move(self.old, self.new)
        rels = sorted(item["rel"] for item in plan["files"])
        self.assertEqual(rels, sorted(["chat_1.json", "vod_1.mp4",
                                       os.path.join("vod_1.media", "clip.mp4")]))
        self.assertEqual(plan["bytes"], 150)
        self.assertEqual(plan["cache_bytes"], 500)
        self.assertEqual(len(plan["cache"]), 1)

    # 旧フォルダが無ければ空の計画 (尋ねずに切り替えられる)
    def test_missing_source_is_empty(self):
        plan = work_dir_move.plan_move(os.path.join(self._temp.name, "nope"), self.new)
        self.assertEqual(plan["files"], [])
        self.assertEqual(plan["bytes"], 0)


class MoveContentsTest(unittest.TestCase):

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.old = os.path.join(self._temp.name, "old")
        self.new = os.path.join(self._temp.name, "new")
        _write(os.path.join(self.old, "vod_1.mp4"), 100)
        _write(os.path.join(self.old, "vod_1.media", "clip.mp4"), 30)
        _write(os.path.join(self.old, "cache", "1", "0.ts"), 500)

    def tearDown(self):
        self._temp.cleanup()

    # 同一ドライブ: os.replace で移り、cache/ はゴミ箱へ送られる
    def test_same_drive_moves_and_discards_the_cache(self):
        fake = _FakeTrash()
        with mock.patch("src.utils.trash.is_available", return_value=True), \
                mock.patch("src.utils.trash.send_to_trash", fake.send_to_trash):
            result = work_dir_move.move_contents(self.old, self.new)
        self.assertEqual(result["moved"], 2)
        self.assertEqual(result["bytes"], 130)
        self.assertEqual(result["failed"], [])
        self.assertTrue(os.path.isfile(os.path.join(self.new, "vod_1.mp4")))
        self.assertTrue(os.path.isfile(
            os.path.join(self.new, "vod_1.media", "clip.mp4")))
        self.assertEqual([os.path.basename(p) for p in fake.sent], ["cache"])
        # 空になった元フォルダは畳む
        self.assertFalse(os.path.exists(self.old))

    # 別ドライブ: コピー → 照合 → 元をゴミ箱 (元を先に消さない)
    def test_cross_drive_copies_then_trashes_the_source(self):
        plan = work_dir_move.plan_move(self.old, self.new)
        plan["same_drive"] = False
        fake = _FakeTrash()
        with mock.patch("src.utils.trash.is_available", return_value=True), \
                mock.patch("src.utils.trash.send_to_trash", fake.send_to_trash):
            result = work_dir_move.move_contents(self.old, self.new, plan=plan)
        self.assertEqual(result["moved"], 2)
        self.assertEqual(result["left_behind"], "")
        self.assertTrue(os.path.isfile(os.path.join(self.new, "vod_1.mp4")))
        # 元はフォルダごとゴミ箱 (cache/ も一緒に片付く)
        self.assertEqual([os.path.abspath(p) for p in fake.sent],
                         [os.path.abspath(self.old)])

    # コピーに失敗したら、そのファイルの元は残す
    def test_failed_copy_keeps_the_original(self):
        plan = work_dir_move.plan_move(self.old, self.new)
        plan["same_drive"] = False
        fake = _FakeTrash()
        real_copy = work_dir_move.shutil.copy2

        def flaky(src, dst):
            if os.path.basename(src) == "vod_1.mp4":
                raise OSError("コピーできません")
            return real_copy(src, dst)

        with mock.patch("src.utils.trash.is_available", return_value=True), \
                mock.patch("src.utils.trash.send_to_trash", fake.send_to_trash), \
                mock.patch("shutil.copy2", flaky):
            result = work_dir_move.move_contents(self.old, self.new, plan=plan)
        self.assertEqual(len(result["failed"]), 1)
        self.assertEqual(result["moved"], 1)
        self.assertTrue(os.path.isfile(os.path.join(self.old, "vod_1.mp4")))
        self.assertEqual(result["left_behind"], os.path.abspath(self.old))

    # 照合に失敗 (大きさ違い) したものも元を残す
    def test_size_mismatch_is_a_failure(self):
        plan = work_dir_move.plan_move(self.old, self.new)
        plan["same_drive"] = False

        def truncating(src, dst):
            with open(dst, "wb") as handle:
                handle.write(b"x")          # わざと短く書く

        with mock.patch("src.utils.trash.is_available", return_value=True), \
                mock.patch("src.utils.trash.send_to_trash", _FakeTrash().send_to_trash), \
                mock.patch("shutil.copy2", truncating):
            result = work_dir_move.move_contents(self.old, self.new, plan=plan)
        self.assertEqual(result["moved"], 0)
        self.assertEqual(len(result["failed"]), 2)
        self.assertTrue(os.path.isfile(os.path.join(self.old, "vod_1.mp4")))

    # ゴミ箱を使えない環境では元を消さずに残す (黙って完全削除はしない)
    def test_without_trash_the_source_is_left_behind(self):
        plan = work_dir_move.plan_move(self.old, self.new)
        plan["same_drive"] = False
        with mock.patch("src.utils.trash.is_available", return_value=False):
            result = work_dir_move.move_contents(self.old, self.new, plan=plan)
        self.assertEqual(result["left_behind"], os.path.abspath(self.old))
        self.assertTrue(os.path.isfile(os.path.join(self.old, "vod_1.mp4")))
        self.assertTrue(os.path.isfile(os.path.join(self.new, "vod_1.mp4")))

    # 中止したら巻き戻す (同一ドライブ: 元の場所へ戻す)
    def test_cancel_rolls_back_on_the_same_drive(self):
        calls = {"n": 0}

        def cancelled():
            calls["n"] += 1
            return calls["n"] > 1           # 1 件目だけ処理させてから中止する

        with mock.patch("src.utils.trash.is_available", return_value=True), \
                mock.patch("src.utils.trash.send_to_trash", _FakeTrash().send_to_trash):
            result = work_dir_move.move_contents(self.old, self.new,
                                                 is_cancelled=cancelled)
        self.assertTrue(result["cancelled"])
        self.assertTrue(os.path.isfile(os.path.join(self.old, "vod_1.mp4")))
        self.assertTrue(os.path.isfile(
            os.path.join(self.old, "vod_1.media", "clip.mp4")))

    # 中止したら巻き戻す (別ドライブ: 新側に書いた分を消して元を残す)
    def test_cancel_removes_the_copies(self):
        plan = work_dir_move.plan_move(self.old, self.new)
        plan["same_drive"] = False
        calls = {"n": 0}

        def cancelled():
            calls["n"] += 1
            return calls["n"] > 1

        result = work_dir_move.move_contents(self.old, self.new,
                                            is_cancelled=cancelled, plan=plan)
        self.assertTrue(result["cancelled"])
        self.assertTrue(os.path.isfile(os.path.join(self.old, "vod_1.mp4")))
        self.assertFalse(os.path.isfile(os.path.join(self.new, "vod_1.mp4")))

    # 進捗は百分率を組み立てられる形で渡ってくる
    def test_progress_is_reported(self):
        seen = []
        with mock.patch("src.utils.trash.is_available", return_value=True), \
                mock.patch("src.utils.trash.send_to_trash", _FakeTrash().send_to_trash):
            work_dir_move.move_contents(
                self.old, self.new,
                progress=lambda done, total, name: seen.append((done, total)))
        self.assertEqual(seen[-1][0], seen[-1][1])      # 最後は 100%


class CopyTokenTest(unittest.TestCase):

    # 「移さない」を選んでもログイン情報だけは引き継ぐ
    def test_token_is_carried_over(self):
        with tempfile.TemporaryDirectory() as base:
            old = os.path.join(base, "old")
            new = os.path.join(base, "new")
            _write(os.path.join(old, work_dir_move.TOKEN_NAME), 8)
            self.assertTrue(work_dir_move.copy_token(old, new))
            self.assertTrue(os.path.isfile(
                os.path.join(new, work_dir_move.TOKEN_NAME)))

    # 新しい置き場に既にあるなら上書きしない
    def test_existing_token_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as base:
            old = os.path.join(base, "old")
            new = os.path.join(base, "new")
            _write(os.path.join(old, work_dir_move.TOKEN_NAME), 8)
            _write(os.path.join(new, work_dir_move.TOKEN_NAME), 4)
            self.assertFalse(work_dir_move.copy_token(old, new))
            self.assertEqual(
                os.path.getsize(os.path.join(new, work_dir_move.TOKEN_NAME)), 4)


class MigrateTokenTest(unittest.TestCase):

    # 置き場を変えてもログアウトしない (直前の置き場から引き継ぐ / resolve §6)
    def test_previous_work_dir_is_searched_first(self):
        with tempfile.TemporaryDirectory() as base:
            previous = os.path.join(base, "previous")
            current = os.path.join(base, "current")
            _write(os.path.join(previous, "twitch_token.json"), 8)
            os.makedirs(current, exist_ok=True)
            settings = {"archive": {"download": {
                "work_dir": current, "work_dir_previous": previous}}}
            resolved = config.resolve_work_dir(settings)
            self.assertEqual(os.path.normpath(resolved), os.path.normpath(current))
            self.assertTrue(os.path.isfile(
                os.path.join(current, "twitch_token.json")))


class SourceUsageInTest(unittest.TestCase):

    # 取得物だけを数える (プロジェクトや素材フォルダは数えない)
    def test_counts_only_downloaded_sources(self):
        with tempfile.TemporaryDirectory() as base:
            _write(os.path.join(base, "vod_1.mp4"), 100)
            _write(os.path.join(base, "chat_1.json"), 20)
            _write(os.path.join(base, "vod_1.ai_youtube_long.timeline.json"), 50)
            usage = config.source_usage_in(base)
        self.assertEqual(usage["bytes"], 120)
        self.assertEqual(usage["files"], 2)

    # 無いフォルダでも落ちない (まだ作っていない置き場を測るため)
    def test_missing_folder_is_zero(self):
        usage = config.source_usage_in(os.path.join(tempfile.gettempdir(), "nope_xyz"))
        self.assertEqual(usage, {"bytes": 0, "files": 0, "paths": []})


if __name__ == "__main__":
    unittest.main()
