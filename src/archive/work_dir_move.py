# 取得データの置き場 (archive.download.work_dir) の変更 (docs/request/ver17/resolve.md §4)
#
# 背景: 置き場は setting.json を手で書くしか変更手段が無く、設定画面の
# 「作業フォルダ」(general.work_directory) とは別物だった。500GB 空きの
# ドライブを指定しているのに C: の空き不足で止まる、という報告の原因である
# (docs/request/ver17/request.md)。
#
# ここは **Qt に依存しない純ロジック**だけを置く (resolve §12 S2)。
# 10〜25 GB を扱うため、画面に繋ぐ前にここを unittest で固める。
#
# 決め事:
#   ・元を先に消さない。別ドライブはコピー → 照合 → 元をゴミ箱 の順
#   ・取り消せる (キャンセルしたら新側に書いた分を消して元を残す)
#   ・断片キャッシュ (cache/) は移さずゴミ箱へ送る (取り直せる・48 GB 級になりうる)
#   ・ゴミ箱を使えない環境では元を消さずに残す (黙って完全削除はしない)
import os
import shutil
import time

from ..i18n import tr
from ..utils import disk, trash
from ..utils.logger import get_logger
from . import config

_logger = get_logger(__name__)

# 取得途中の断片 (.ts) の置き場。移さずゴミ箱へ送る対象
# (twitch_source が --cache-dir で work_dir 配下に指す名前と同じ)。
CACHE_DIR_NAME = "cache"

# Twitch のログイン情報。「移さない」を選んでもこれだけは引き継ぐ (resolve §6)。
TOKEN_NAME = "twitch_token.json"


# 既定の置き場 (絶対パス)。
# 既定値そのものは download_config に持たせ、ここでは二重に持たない。
def default_work_dir():
    name = config.download_config({})["work_dir"]
    if os.path.isabs(name):
        return os.path.normpath(name)
    return os.path.normpath(os.path.join(config.work_base_dir(), name))


# いま有効な置き場を絶対パスで返す。
# config.resolve_work_dir と違い**フォルダを作らない / トークンを引き継がない**
# (設定画面が「今どこか」を知るためだけに使うため、副作用を持たせない)。
def current_work_dir(settings):
    value = config.download_config(settings)["work_dir"]
    if not os.path.isabs(value):
        value = os.path.join(config.work_base_dir(), value)
    return os.path.normpath(value)


# 直前の置き場 (中身を移さずに切り替えたときに覚えておく絶対パス)。
# 覚えていないときは空文字。
def previous_work_dir(settings):
    dl = (settings or {}).get("archive", {}).get("download", {})
    value = str((dl or {}).get("work_dir_previous", "") or "").strip()
    return os.path.normpath(value) if value else ""


# 2 つのパスが同じ場所を指すか (区切り・大文字小文字の違いを無視する)
def same_path(left, right):
    if not left or not right:
        return False
    return (os.path.normcase(os.path.normpath(os.path.abspath(str(left))))
            == os.path.normcase(os.path.normpath(os.path.abspath(str(right)))))


# child が parent の配下か (parent 自身は含めない)
def is_inside(child, parent):
    if not child or not parent:
        return False
    parent_abs = os.path.normcase(os.path.normpath(os.path.abspath(str(parent))))
    child_abs = os.path.normcase(os.path.normpath(os.path.abspath(str(child))))
    if parent_abs == child_abs:
        return False
    return child_abs.startswith(parent_abs.rstrip(os.sep) + os.sep)


# 入力欄の値 → setting.json へ保存する値 (resolve §2.3)
#
#   空                      → "archive_work" (既定へ戻す)
#   既定の解決先と同じ絶対  → "archive_work" (相対へ畳む。%LOCALAPPDATA% の
#                             変化に追従させるため)
#   それ以外の絶対          → その絶対パス
#   相対                    → そのまま返す (保存前に validate_input で弾く)
def normalize_for_save(text):
    value = str(text or "").strip()
    default_name = config.download_config({})["work_dir"]
    if not value:
        return default_name
    if not os.path.isabs(value):
        return value
    full = os.path.normpath(os.path.abspath(value))
    if same_path(full, default_work_dir()):
        return default_name
    return full


# 入力欄の値を絶対パスへ直す (空なら既定の置き場)。表示と比較に使う。
def resolve_input(text):
    value = str(text or "").strip()
    if not value:
        return default_work_dir()
    if not os.path.isabs(value):
        return ""                       # 相対は受け付けない (validate_input で弾く)
    return os.path.normpath(os.path.abspath(value))


# 書ける見込みがあるか (実在する一番近い親まで遡って判定する)。
# wizard._looks_writable と同じ考え方だが、こちらは Qt 非依存の側に持つ。
def looks_writable(path):
    text = str(path or "").strip()
    if not text:
        return True                     # 空は既定へ倒れる
    current = os.path.abspath(text)
    while True:
        if os.path.isdir(current):
            return os.access(current, os.W_OK)
        parent = os.path.dirname(current)
        if not parent or parent == current:
            return False                # ドライブごと無い
        current = parent


# 入力欄そのものの検証 (resolve §4.2)。問題なければ空文字を返す。
def validate_input(text):
    value = str(text or "").strip()
    if not value:
        return ""                       # 空 = 既定へ戻す (常に有効)
    if not os.path.isabs(value):
        return tr("絶対パスで指定してください。")
    if not looks_writable(value):
        return tr("その場所にはフォルダを作れません: {path}", path=value)
    return ""


# 新旧の組み合わせの検証 (resolve §4.2)。問題なければ空文字を返す。
# required_bytes には移動に必要な容量 (plan_move の bytes) を渡す。
def validate_change(old_dir, new_dir, required_bytes=0):
    if is_inside(new_dir, old_dir) or is_inside(old_dir, new_dir):
        return tr("入れ子になった場所は指定できません。")
    # MAX_PATH を超えると移動後の後始末 (ゴミ箱送り) ができない
    if trash.reject_reason_for_length(new_dir):
        return tr("パスが長すぎます。移動したあとの後始末ができないため、"
                  "短い場所を指定してください: {path}", path=new_dir)
    # 空きの確認は**別ドライブへコピーするときだけ**行う。
    # 同じドライブ内は os.replace (名前の付け替え) で済み、余分な空きは要らない
    # ため、ここで測ると「C: が手狭だから C: 内の広い場所へ移す」操作を
    # 自分で塞いでしまう。
    required = int(required_bytes or 0)
    if required > 0 and not same_drive(old_dir, new_dir):
        free = disk.free_bytes(new_dir)
        if free is not None and free < required:
            return tr("移動先の空き容量が足りません。\n"
                      "  場所 : {path}\n"
                      "  空き : {free}\n"
                      "  必要 : {required}",
                      path=new_dir, free=disk.human(free),
                      required=disk.human(required))
    return ""


# 同じドライブ (同じボリューム) か。判定できないときは False (= コピー扱い)。
# 別ドライブと誤って判断しても「コピー → 照合 → 元をゴミ箱」になるだけで、
# 元が先に消えることはない。安全側へ倒す。
def same_drive(old_dir, new_dir):
    try:
        left = os.path.splitdrive(os.path.abspath(str(old_dir)))[0]
        right = os.path.splitdrive(os.path.abspath(str(new_dir)))[0]
    except (TypeError, ValueError):
        return False
    if not left or not right:
        return False
    return os.path.normcase(left) == os.path.normcase(right)


# 移す対象を数える (resolve §4.3)。
#
# フォルダの中身を**丸ごと**移す。プロジェクト・.media/・_review・.plan.json は
# 互いに名前で結び付いており、一部だけ移すと対応が崩れるためである。
# 断片キャッシュ (cache/) だけは例外で、移さずゴミ箱へ送る。
#
# 戻り値:
#   {"files": [{"rel", "src", "bytes"}…],  # 移すファイル (相対パス順)
#    "bytes": int, "cache": [パス…], "cache_bytes": int, "same_drive": bool}
def plan_move(old_dir, new_dir):
    files, total = [], 0
    cache, cache_bytes = [], 0
    old_abs = os.path.abspath(str(old_dir))
    if os.path.isdir(old_abs):
        for root, dirs, names in os.walk(old_abs):
            rel_root = os.path.relpath(root, old_abs)
            if rel_root == ".":
                # 直下の cache/ は移さない (取り直せる断片。48 GB 級になりうる)
                for name in list(dirs):
                    if os.path.normcase(name) == os.path.normcase(CACHE_DIR_NAME):
                        dirs.remove(name)
                        path = os.path.join(root, name)
                        cache.append(path)
                        cache_bytes += _folder_size(path)
                rel_root = ""
            for name in sorted(names):
                src = os.path.join(root, name)
                try:
                    size = os.path.getsize(src)
                except OSError:
                    size = 0
                files.append({"rel": os.path.join(rel_root, name) if rel_root else name,
                              "src": src, "bytes": size})
                total += size
    return {"files": files, "bytes": total,
            "cache": cache, "cache_bytes": cache_bytes,
            "same_drive": same_drive(old_abs, new_dir)}


# フォルダの合計サイズ (バイト)。測れないものは数えない。
def _folder_size(path):
    total = 0
    for root, _dirs, names in os.walk(path):
        for name in names:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                continue
    return total


# 中身を新しい置き場へ移す (resolve §4.3)。
#
# progress(done_bytes, total_bytes, name) : 1 ファイルごとに呼ばれる (任意)
# is_cancelled()                          : True を返したら巻き戻して中止 (任意)
#
# 戻り値:
#   {"moved": 件数, "bytes": 移したバイト数, "failed": [{"path","reason"}…],
#    "cancelled": bool, "left_behind": "" または元フォルダのパス,
#    "cache_freed": バイト数, "seconds": 所要秒}
#
# left_behind は「元を消せなかった (ゴミ箱を使えない等)」ときに元フォルダを入れる。
# 呼び出し側はこれを利用者へ知らせる。
def move_contents(old_dir, new_dir, progress=None, is_cancelled=None, plan=None):
    started = time.time()
    old_abs = os.path.abspath(str(old_dir))
    new_abs = os.path.abspath(str(new_dir))
    plan = plan if plan is not None else plan_move(old_abs, new_abs)
    result = {"moved": 0, "bytes": 0, "failed": [], "cancelled": False,
              "left_behind": "", "cache_freed": 0, "seconds": 0.0}

    os.makedirs(new_abs, exist_ok=True)
    instant = bool(plan["same_drive"])
    total = plan["bytes"]
    done = 0
    undo = []           # 巻き戻し用: (新側, 元側) / コピーのときは (新側, "")
    verified = []       # 照合まで済んだ元側のパス (ゴミ箱へ送ってよいもの)

    for item in plan["files"]:
        if is_cancelled is not None and is_cancelled():
            result["cancelled"] = True
            _rollback(undo)
            result["seconds"] = time.time() - started
            _logger.info("取得データの移動を取り消しました (元の場所に残しました)")
            return result
        dst = os.path.join(new_abs, item["rel"])
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if instant:
                os.replace(item["src"], dst)
                undo.append((dst, item["src"]))
            else:
                shutil.copy2(item["src"], dst)
                undo.append((dst, ""))
                # 照合 (サイズ)。合わなければ元を残したまま失敗として数える
                if os.path.getsize(dst) != item["bytes"]:
                    raise OSError(tr("コピーの大きさが元と違います"))
                verified.append(item["src"])
        except OSError as e:
            result["failed"].append({"path": item["src"], "reason": str(e)})
            _logger.warning("取得データを移せませんでした: %s (%s)", item["src"], e)
            continue
        result["moved"] += 1
        result["bytes"] += item["bytes"]
        done += item["bytes"]
        if progress is not None:
            progress(done, total, item["rel"])

    # 元の後始末 (照合できたものだけを消す / 元を先に消さない)
    if instant:
        result["cache_freed"] = _discard_cache(plan["cache"], result)
        _prune_empty_dirs(old_abs)
        if os.path.isdir(old_abs) and os.listdir(old_abs):
            result["left_behind"] = old_abs
    else:
        result["left_behind"] = _discard_sources(
            old_abs, verified, plan, bool(result["failed"]), result)

    result["seconds"] = time.time() - started
    _logger.info("取得データを移しました: %s → %s (%d 件 / %s / %.1f 秒)",
                 old_abs, new_abs, result["moved"],
                 disk.human(result["bytes"]), result["seconds"])
    if result["cache_freed"]:
        _logger.info("取得途中の断片 %s をゴミ箱へ送りました",
                     disk.human(result["cache_freed"]))
    return result


# コピーで移したときの元の後始末。
# 失敗が無ければ元フォルダごとゴミ箱へ送る (cache/ もまとめて片付く)。
# 失敗があるときは照合できたファイルと cache/ だけを送り、残りは残す。
# 戻り値: 元が残ったときそのパス (消せたら空文字)。
def _discard_sources(old_abs, verified, plan, had_failure, result):
    if not trash.is_available():
        _logger.info("ゴミ箱を使えないため元のフォルダは残します: %s", old_abs)
        return old_abs
    if not had_failure:
        outcome = trash.send_to_trash([old_abs])
        if outcome["trashed"]:
            result["cache_freed"] = plan["cache_bytes"]
            return ""
        for item in outcome["failed"]:
            _logger.warning("元のフォルダをゴミ箱へ送れませんでした: %s (%s)",
                            item["path"], item["reason"])
        return old_abs
    targets = list(verified) + list(plan["cache"])
    if targets:
        outcome = trash.send_to_trash(targets)
        for item in outcome["failed"]:
            _logger.warning("元の取得データをゴミ箱へ送れませんでした: %s (%s)",
                            item["path"], item["reason"])
    return old_abs


# 断片キャッシュをゴミ箱へ送る (同一ドライブで移したときの後始末)。
# 戻り値: 回収したバイト数。
def _discard_cache(paths, result):
    targets = [p for p in (paths or []) if os.path.exists(p)]
    if not targets:
        return 0
    if not trash.is_available():
        _logger.info("ゴミ箱を使えないため取得途中の断片は残します")
        result["left_behind"] = result["left_behind"] or os.path.dirname(targets[0])
        return 0
    outcome = trash.send_to_trash(targets)
    for item in outcome["failed"]:
        _logger.warning("取得途中の断片をゴミ箱へ送れませんでした: %s (%s)",
                        item["path"], item["reason"])
    return sum(_folder_size(p) for p in outcome["trashed"]) if outcome["trashed"] else 0


# 中止時の巻き戻し。
#   同一ドライブ (元あり) : 元の場所へ戻す
#   別ドライブ (元なし)   : 新側に書いた分を消す (元はそのまま残っている)
def _rollback(undo):
    for dst, src in reversed(undo):
        try:
            if src:
                os.replace(dst, src)
            else:
                os.remove(dst)
        except OSError:
            _logger.warning("移動の巻き戻しに失敗しました: %s", dst)


# 空になったフォルダを下から順に畳む (root 自身も空なら消す)。
#
# os.walk が持つ dirs/names は「訪れた時点の一覧」で、子を消したあとも古いまま
# (= root が空になっても空と見えない) のため、実体を listdir で見直す。
def _prune_empty_dirs(root):
    if not os.path.isdir(root):
        return
    for current, _dirs, _names in os.walk(root, topdown=False):
        try:
            if os.listdir(current):
                continue
            os.rmdir(current)
        except OSError:
            continue


# Twitch のログイン情報だけを新しい置き場へ写す (resolve §6)。
# 「移さない」を選んだときでも、これだけは引き継ぐ (小さく、無いと困る)。
# 戻り値: 写したら True。
def copy_token(old_dir, new_dir):
    old_token = os.path.join(str(old_dir or ""), TOKEN_NAME)
    new_token = os.path.join(str(new_dir or ""), TOKEN_NAME)
    if not old_dir or not os.path.isfile(old_token):
        return False
    if os.path.exists(new_token):
        return False
    try:
        os.makedirs(os.path.dirname(new_token), exist_ok=True)
        shutil.copy2(old_token, new_token)
    except OSError as e:
        _logger.warning("Twitch のログイン情報を引き継げませんでした: %s", e)
        return False
    _logger.info("Twitch のログイン情報を新しい置き場へ引き継ぎました")
    return True


# 移動後にパスを張り替える (resolve §4.4 / 移動の完了条件)。
#
# 張り替えに失敗しても移動そのものは成功とする (path_rel 併記のおかげで
# プロジェクトは開ける / media_recovery._by_relative_path)。
# settings は**その場で書き換える**。保存は呼び出し側で行う。
#
# 戻り値: {"recent": 件数, "dirs": 件数, "projects": 件数}
def rewrite_paths(settings, old_dir, new_dir, timeline_cfg=None):
    from ..timeline import project_io       # noqa: PLC0415 (循環参照を避ける)

    counts = {"recent": 0, "dirs": 0, "projects": 0}
    if not isinstance(settings, dict):
        return counts
    old_abs = os.path.abspath(str(old_dir))
    new_abs = os.path.abspath(str(new_dir))

    # ① 履歴 (timeline.project.recent / recent_archive)
    project_cfg = settings.setdefault("timeline", {}).setdefault("project", {})
    for key in ("recent", "recent_archive"):
        for entry in list(project_cfg.get(key) or []):
            moved = _remap(entry, old_abs, new_abs)
            if not moved:
                continue
            if project_io.forget_recent(settings, entry, new_path=moved):
                counts["recent"] += 1

    # ② 追加フォルダ (timeline.project.library.extra_dirs)
    library = project_cfg.setdefault("library", {})
    extra = [str(p) for p in (library.get("extra_dirs") or []) if p]
    updated = []
    for entry in extra:
        if same_path(entry, old_abs):
            updated.append(new_abs)
            counts["dirs"] += 1
            continue
        moved = _remap(entry, old_abs, new_abs)
        if moved:
            updated.append(moved)
            counts["dirs"] += 1
            continue
        updated.append(entry)
    if counts["dirs"]:
        library["extra_dirs"] = updated

    # ③ プロジェクト JSON 内の素材パス
    cfg = timeline_cfg if timeline_cfg is not None else settings.get("timeline", {})
    suffix = (cfg or {}).get("project_suffix", ".timeline.json") or ".timeline.json"
    for name in _project_files(new_abs, suffix):
        if project_io.rewrite_media_root(os.path.join(new_abs, name), old_abs, new_abs):
            counts["projects"] += 1

    _logger.info("移動に伴いパスを張り替えました (履歴 %d 件 / フォルダ %d 件 / "
                 "プロジェクト %d 件)",
                 counts["recent"], counts["dirs"], counts["projects"])
    return counts


# old_dir 配下のパスを new_dir 配下へ読み替える (配下でなければ空文字)
def _remap(path, old_dir, new_dir):
    if not is_inside(path, old_dir):
        return ""
    rel = os.path.relpath(os.path.abspath(str(path)), old_dir)
    return os.path.normpath(os.path.join(new_dir, rel))


# フォルダ直下のプロジェクトファイル名を集める (再帰はしない)
def _project_files(folder, suffix):
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return []
    return [name for name in names
            if name.endswith(suffix)
            and os.path.isfile(os.path.join(folder, name))]
