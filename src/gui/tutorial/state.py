# 初回起動チュートリアルの進行状態 (docs/request/ver15/resolve.md §2)
#
# 状態は setting.json の tutorial.state に持つ (別ファイルは作らない)。
#   wizard_done     : ウィザードを最後まで見たか
#   skipped         : スキップで降りたか (真のあいだ自動では出さない)
#   done_chapters   : 完了した章 ID
#   pending_chapters: 予約した章 ID (その画面が開いたら出す)
#   seen_version    : 最後に見た章立ての版
#
# このモジュールは **dict を受けて dict を返す純ロジック**に寄せてある
# (PySide6 を import しない)。保存だけは settings_window の
# save_tutorial_state() へ委ね、setting.json の読み書きを 1 か所に保つ。
import copy
import os

from ...settings.settings_window import (
    DEFAULT_SETTINGS,
    save_tutorial_option,
    save_tutorial_state,
)
from ...utils.logger import get_logger

_logger = get_logger(__name__)

# 章 ID (chapters.py と設定の tutorial.chapters のキーに合わせる)
CHAPTER_CLIP = "clip"
CHAPTER_ARCHIVE = "archive"
CHAPTER_SETTINGS = "settings"
CHAPTER_TIMELINE = "timeline"
CHAPTER_ARCHIVE_TIMELINE = "archive_timeline"

# 予約で出す章 (本物の画面が初めて開いたときに出す / resolve §4.3)
PENDING_CHAPTERS = (CHAPTER_TIMELINE, CHAPTER_ARCHIVE_TIMELINE)


# tutorial 節を取り出す (既定で埋めた複製を返す。設定を書き換えない)
def config(settings):
    default = copy.deepcopy(DEFAULT_SETTINGS["tutorial"])
    section = (settings or {}).get("tutorial")
    if not isinstance(section, dict):
        return default
    merged = default
    for key, value in section.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = dict(merged[key], **value)
        else:
            merged[key] = value
    return merged


# 進行状態を取り出す (欠けたキーは既定で補う)
def load_state(settings):
    return config(settings)["state"]


# 機能ごと有効か (false なら自動起動も設定タブも出さない)
def is_enabled(settings):
    return bool(config(settings)["enabled"])


# その章を出してよいか (章ごとの ON/OFF)
def is_chapter_enabled(settings, chapter):
    chapters = config(settings)["chapters"]
    return bool(chapters.get(chapter, True))


# 初回起動か (= ウィザードを自動で開くか / resolve §2.2・§11)
#
# 「まだ見ていない」だけでは足りない。更新で入った既存利用者にも
# tutorial.state が新規キーとして足されるため、**使った痕跡**があれば初回と見なさない
# (ver15 Q3: 既存利用者には自動で出さない)。
def is_first_run(settings):
    cfg = config(settings)
    if not cfg["enabled"] or not cfg["auto_start"]:
        return False
    state = cfg["state"]
    if state.get("wizard_done") or state.get("skipped"):
        return False
    return not has_usage_traces(settings)


# このアプリを既に使った痕跡があるか (resolve §11)
#   ・保存したプロジェクトの履歴がある (クリップ用 / アーカイブ用のどちらでも)
#   ・出力先を自分で変えている (インストーラの既定 = 利用者の動画フォルダ以外)
def has_usage_traces(settings):
    project = (settings or {}).get("timeline", {}).get("project", {})
    for key in ("recent", "recent_archive"):
        if [path for path in (project.get(key) or []) if str(path).strip()]:
            return True
    output_dir = str((settings or {}).get("general", {})
                     .get("output_directory", "") or "").strip()
    if output_dir and not _is_default_video_dir(output_dir):
        return True
    return False


# 利用者の動画フォルダ (インストーラが既定で入れる場所) かどうか
def _is_default_video_dir(path):
    home = os.path.expanduser("~")
    default = os.path.join(home, "Videos")
    try:
        return os.path.normcase(os.path.abspath(path)) == os.path.normcase(default)
    except (OSError, ValueError):
        return False


# ------------------------------------------------------------------
# 状態の更新 (どれも「新しい state」を作って保存し、その state を返す)
# ------------------------------------------------------------------

# 保存した state を settings へも反映する (開いている画面が古い値を持たないように)
def _commit(settings, state):
    save_tutorial_state(state)
    section = (settings or {}).get("tutorial")
    if isinstance(section, dict):
        section["state"] = copy.deepcopy(state)
    return state


# ウィザードを最後まで見た
def mark_wizard_done(settings):
    state = load_state(settings)
    state["wizard_done"] = True
    state["seen_version"] = int(config(settings)["version"])
    _logger.info("チュートリアル: ウィザードを完了しました")
    return _commit(settings, state)


# スキップで降りた (以降は自動で出さない)
def mark_skipped(settings):
    state = load_state(settings)
    state["skipped"] = True
    _logger.info("チュートリアル: スキップされました")
    return _commit(settings, state)


# 章を完了にする (予約が残っていれば外す)
def mark_chapter_done(settings, chapter):
    state = load_state(settings)
    done = [c for c in state.get("done_chapters") or [] if c != chapter]
    done.append(chapter)
    state["done_chapters"] = done
    state["pending_chapters"] = [c for c in state.get("pending_chapters") or []
                                 if c != chapter]
    _logger.info("チュートリアル: 章を完了しました (%s)", chapter)
    return _commit(settings, state)


# 章を予約する (その画面が次に開いたときに出す)。既に完了していても予約できる
# (設定タブの「もう一度」がこれを使う)。
def arm_chapter(settings, chapter):
    state = load_state(settings)
    pending = [c for c in state.get("pending_chapters") or [] if c != chapter]
    pending.append(chapter)
    state["pending_chapters"] = pending
    _logger.info("チュートリアル: 章を予約しました (%s)", chapter)
    return _commit(settings, state)


# 予約を取り消す
def disarm_chapter(settings, chapter):
    state = load_state(settings)
    pending = [c for c in state.get("pending_chapters") or [] if c != chapter]
    if pending == list(state.get("pending_chapters") or []):
        return state
    state["pending_chapters"] = pending
    _logger.info("チュートリアル: 章の予約を取り消しました (%s)", chapter)
    return _commit(settings, state)


# 予約されているか
def is_armed(settings, chapter):
    return chapter in (load_state(settings).get("pending_chapters") or [])


# 章が完了しているか
def is_done(settings, chapter):
    return chapter in (load_state(settings).get("done_chapters") or [])


# 予約を 1 つ取り出す (取り出したら予約から外す)。無ければ None。
# 章が無効 (tutorial.chapters.* = false) になっていたら黙って捨てる。
def take_pending(settings, chapter):
    if not is_enabled(settings) or not is_armed(settings, chapter):
        return None
    pending = [c for c in load_state(settings).get("pending_chapters") or []
               if c != chapter]
    state = load_state(settings)
    state["pending_chapters"] = pending
    _commit(settings, state)
    if not is_chapter_enabled(settings, chapter):
        _logger.info("チュートリアル: 無効な章の予約を捨てました (%s)", chapter)
        return None
    return chapter


# 予約で出す章をまとめて予約する (ウィザードの終わりに呼ぶ)
def arm_deferred_chapters(settings):
    for chapter in PENDING_CHAPTERS:
        if is_chapter_enabled(settings, chapter):
            arm_chapter(settings, chapter)
    return load_state(settings)


# 最初からやり直す (設定タブの「最初からやり直す」)
def reset(settings):
    state = copy.deepcopy(DEFAULT_SETTINGS["tutorial"]["state"])
    _logger.info("チュートリアル: 進行状態を初期化しました")
    return _commit(settings, state)


# 初回の自動表示を切り替える (設定タブのチェック / resolve §7)
#
# 画面の「保存」を待たずにその場で書く。手元の settings へも反映して、
# 同じ設定を見ている他の画面と食い違わないようにする。
def set_auto_start(settings, enabled):
    value = bool(enabled)
    save_tutorial_option("auto_start", value)
    section = (settings or {}).get("tutorial")
    if isinstance(section, dict):
        section["auto_start"] = value
    _logger.info("チュートリアル: 自動表示を %s にしました", "ON" if value else "OFF")
    return value


# 章の表示状態を返す ("done" / "pending" / "todo")。設定タブの一覧で使う。
def chapter_status(settings, chapter):
    if is_armed(settings, chapter):
        return "pending"
    if is_done(settings, chapter):
        return "done"
    return "todo"
