# 初回起動チュートリアル (docs/request/ver15/resolve.md)
#
# 3 つの層で案内する。
#   ① 初回ウィザード   … ログイン / 保存先 / 2 つの用途 (wizard.py / S5 で実装)
#   ② コーチマーク     … 本物の画面を暗転し、部品だけ穴を空ける (overlay.py / S3)
#   ③ チュートリアルタブ… 章ごとの再実行・やり直し (settings_tab.py / S6)
#
# 現在実装済みなのは土台だけ (S1 / S2)。
#   state    : 進行状態の読み書き (setting.json の tutorial.state)
#   registry : 章が指し示す部品の名前表 (各画面が自分の部品を登録する)
#
# 画面側はこのパッケージの register_targets() だけを呼べばよい。
# 以降の章 (overlay / wizard) が入っても、画面側の変更は要らない。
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
    "register",
    "register_targets",
    "registry",
    "state",
]
