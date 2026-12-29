# 初回起動チュートリアル (docs/request/ver15/resolve.md)
#
# 3 つの層で案内する。
#   ① 初回ウィザード   … ログイン / 保存先 / 2 つの用途 (wizard.py / S5 で実装)
#   ② コーチマーク     … 本物の画面を暗転し、部品だけ穴を空ける (overlay.py / S3 済み)
#   ③ チュートリアルタブ… 章ごとの再実行・やり直し (settings_tab.py / S6 で実装)
#
# 実装済み (resolve §15 の S1〜S4)。
#   state    : 進行状態の読み書き (setting.json の tutorial.state)
#   registry : 章が指し示す部品の名前表 (各画面が自分の部品を登録する)
#   chapters : 章と段の定義 (Qt 非依存のデータ)。いまあるのは C1 (クリップ用) のみ
#   overlay  : コーチマーク本体 (暗転・穴・吹き出し・追従・スキップ)
#
# 画面側はこのパッケージの register_targets() だけを呼べばよい。
# 章を出す口は start_chapter() / run_pending() の 2 つに閉じている。
#
# overlay は PySide6 を使うため、**関数の中で import する**。
# 進行状態だけを読む呼び出し側 (設定の保存・単体テスト) に Qt を強制しない。
from . import registry, state
from .registry import register, register_targets
from .state import (
    CHAPTER_ARCHIVE,
    CHAPTER_ARCHIVE_TIMELINE,
    CHAPTER_CLIP,
    CHAPTER_SETTINGS,
    CHAPTER_TIMELINE,
    is_enabled,
    is_first_run,
)

__all__ = [
    "CHAPTER_ARCHIVE",
    "CHAPTER_ARCHIVE_TIMELINE",
    "CHAPTER_CLIP",
    "CHAPTER_SETTINGS",
    "CHAPTER_TIMELINE",
    "is_enabled",
    "is_first_run",
    "is_running",
    "register",
    "register_targets",
    "registry",
    "run_pending",
    "start_auto_chapters",
    "start_chapter",
    "start_if_first_run",
    "state",
]


# 初回だけウィザードを開き、そのまま本物の画面の案内へ繋ぐ (resolve §4.3)
#
# 呼び出し位置はメイン画面を出した直後 (既存の _offer_legacy_cleanup の隣)。
# 初回でなければ何もせず False を返す。更新で入った既存利用者にも一度だけ出す
# (判定は tutorial.state だけで行う / state.is_first_run)。
#
# ウィザードは入力を伴うためモーダルで開く。閉じてから章を出す
# (開いたまま始めると、暗転がウィザードの裏に隠れて操作できない)。
def start_if_first_run(settings, window=None, points=None):
    if not state.is_first_run(settings):
        return False
    from . import wizard
    dialog = wizard.open_wizard(settings, parent=window, points=points)
    if not dialog.was_completed():
        return True                     # スキップ (以降は自動で出さない)
    start_auto_chapters(settings, window)
    return True


# 自動で続けて出す章 (C1 → C2 → C3) を始める
def start_auto_chapters(settings, window=None):
    from . import chapters, overlay
    return overlay.start_sequence(settings, chapters.AUTO_ORDER,
                                  fallback_window=window)


# 章を 1 つ出す (設定タブの「もう一度」から呼ぶ)
#
# fallback_window: 対象の部品を持たない段で吹き出しだけを出すときの親窓。
# 出せなければ None を返す (対象が画面に無い・章が無効・機能ごと無効)。
def start_chapter(settings, chapter, fallback_window=None):
    from . import overlay
    return overlay.start_chapter(settings, chapter, fallback_window=fallback_window)


# 予約された章を、その画面が開いたときに出す (resolve §4.3)
#
# 画面側は show() の後に 1 回呼ぶだけでよい。予約が無ければ何もしない。
def run_pending(settings, chapter, window=None):
    if state.take_pending(settings, chapter) is None:
        return None
    return start_chapter(settings, chapter, fallback_window=window)


# いま案内中か (実行ボタンの可否などを判断したい画面のために公開する)
def is_running():
    from . import overlay
    return overlay.is_running()
