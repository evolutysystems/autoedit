# 置き場を移したあとのパスの張り替えの単体テスト
# (docs/request/ver17/resolve.md §10.1 / §4.4)
# 実行: python -m unittest discover -s tests
#
# 重点:
#   ・履歴 (recent / recent_archive) が新しいパスを指すこと
#     (指さないと「編集の続き」の一覧から消える)
#   ・追加フォルダ (library.extra_dirs) も付いてくること
#   ・プロジェクト JSON 内の素材パスが張り替わること
#   ・配下でないパスは触らないこと
#   ・張り替えに失敗しても path_rel で開けること (移動自体は成功とする)
import json
import os
import tempfile
import unittest
from types import SimpleNamespace

from src.archive import work_dir_move
from src.timeline import media_recovery, project_io


# 素材 1 つぶんの最小プロジェクト JSON を書く。
# path_rel は保存時に併記される「プロジェクトからの相対パス」で、
# プロジェクトと .media/ を**丸ごと**移すかぎり移動後も正しいままになる。
def _write_project(path, media_path, path_rel=None):
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    data = {
        "schema_version": project_io.SCHEMA_VERSION,
        "source": {"media_path": media_path},
        "media_pool": [{
            "media_id": "m1",
            "path": media_path,
            "path_rel": (path_rel if path_rel is not None
                         else os.path.relpath(media_path, folder)),
        }],
    }
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
    return data


def _read(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


class RewritePathsTest(unittest.TestCase):

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.old = os.path.join(self._temp.name, "old")
        self.new = os.path.join(self._temp.name, "new")
        os.makedirs(self.old)
        os.makedirs(self.new)
        # 移動後の姿 (プロジェクトと .media/ は新しい置き場に在る)
        self.project = os.path.join(self.new, "vod_1.timeline.json")
        _write_project(self.project,
                       os.path.join(self.old, "vod_1.media", "clip.mp4"))
        self.settings = {
            "timeline": {
                "project_suffix": ".timeline.json",
                "project": {
                    "recent": [os.path.join(self.old, "other.timeline.json")],
                    "recent_archive": [os.path.join(self.old,
                                                    "vod_1.timeline.json")],
                    "library": {"extra_dirs": [self.old, r"D:\keep_me"]},
                },
            },
        }

    def tearDown(self):
        self._temp.cleanup()

    # 履歴・追加フォルダ・JSON 内の素材パスがまとめて新しい場所を指す
    def test_everything_points_at_the_new_place(self):
        counts = work_dir_move.rewrite_paths(self.settings, self.old, self.new)
        project_cfg = self.settings["timeline"]["project"]
        self.assertEqual(project_cfg["recent"],
                         [os.path.join(self.new, "other.timeline.json")])
        self.assertEqual(project_cfg["recent_archive"],
                         [os.path.join(self.new, "vod_1.timeline.json")])
        self.assertEqual(project_cfg["library"]["extra_dirs"],
                         [self.new, r"D:\keep_me"])
        data = _read(self.project)
        self.assertEqual(data["media_pool"][0]["path"],
                         os.path.join(self.new, "vod_1.media", "clip.mp4"))
        self.assertEqual(data["source"]["media_path"],
                         os.path.join(self.new, "vod_1.media", "clip.mp4"))
        self.assertEqual(counts["recent"], 2)
        self.assertEqual(counts["dirs"], 1)
        self.assertEqual(counts["projects"], 1)

    # 置き場の配下でないものは触らない
    def test_unrelated_paths_are_untouched(self):
        outside = os.path.join(self._temp.name, "elsewhere", "x.timeline.json")
        self.settings["timeline"]["project"]["recent"].append(outside)
        work_dir_move.rewrite_paths(self.settings, self.old, self.new)
        self.assertIn(os.path.normpath(outside),
                      [os.path.normpath(p) for p in
                       self.settings["timeline"]["project"]["recent"]])

    # 設定が空でも落ちない (既定のままの利用者)。
    # 履歴が無いだけで、プロジェクト JSON の張り替えは行う。
    def test_empty_settings(self):
        counts = work_dir_move.rewrite_paths({}, self.old, self.new)
        self.assertEqual(counts["recent"], 0)
        self.assertEqual(counts["dirs"], 0)
        self.assertEqual(counts["projects"], 1)


class RecoveryWithoutRewriteTest(unittest.TestCase):

    # 張り替えに失敗しても path_rel で素材を拾える (移動は成功としてよい根拠)
    def test_relative_path_still_finds_the_media(self):
        with tempfile.TemporaryDirectory() as base:
            new = os.path.join(base, "new")
            media = os.path.join(new, "vod_1.media", "clip.mp4")
            os.makedirs(os.path.dirname(media))
            with open(media, "wb") as handle:
                handle.write(b"x")
            project = os.path.join(new, "vod_1.timeline.json")
            # 絶対パスは古いまま (張り替えに失敗した状態) / path_rel だけが正しい
            _write_project(project,
                           os.path.join(base, "old", "vod_1.media", "clip.mp4"),
                           path_rel=os.path.join("vod_1.media", "clip.mp4"))
            saved = _read(project)["media_pool"][0]
            # media_recovery は素材オブジェクト (path_rel 属性) を見る
            found = media_recovery._by_relative_path(
                SimpleNamespace(path=saved["path"], path_rel=saved["path_rel"]),
                project)
            self.assertEqual(os.path.normpath(found), os.path.normpath(media))


if __name__ == "__main__":
    unittest.main()
