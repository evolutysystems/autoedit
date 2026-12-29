import copy
import json
import logging
import os
import shutil
import sys
import tempfile
from PySide6.QtCore import QEventLoop, Qt, QThread, QUrl, Signal
from PySide6.QtGui import (
    QDesktopServices,
    QDoubleValidator,
    QFont,
    QFontDatabase,
    QIntValidator,
)
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

# ガラスモーフィズムのテーマ (ver3 resolve3)。
# デザイントークンと ui セクションの既定は src/gui/theme.py が唯一の出どころ (§4-2)。
# 本ファイルは単独実行 (python src/settings/settings_window.py) もできるため、
# パッケージ外から起動された場合はリポジトリルートを sys.path へ補ってから読み込む。
# color_field は色文字列の変換と色見本の描画を Timeline のインスペクタと共有する
# ための小部品 (resolve6 §5.4)。theme と同じ経路で読み込む。
# output_profile は出力キャンバスの解決と、その実行時キーの定義を持つ唯一の場所
# (ver11 resolve2 R2)。保存の出口でそれを剥がすため読み込む。PySide6 には依存しない。
# wheel_guard はドロップダウン・数値入力がホイールで勝手に変わるのを止める小部品
# (error 20261122)。
# archive.config はカテゴリー・「必ず残す区間」の既定の出どころ (ver15 resolve1 §8)。
# 同じ値を 2 か所へ書くと「直したのに変わらない」が起きるため、ここから参照する。
# PySide6 には依存しない (utils/logger と utils/trash だけを引く)。
# work_dir_move は取得データの置き場の検証・移動を持つ唯一の場所 (ver17 resolve §12 S2)。
# Qt には依存しないため、ここから読んでも循環しない。
try:
    from src.archive import config as _archive_config
    from src.archive import work_dir_move
    from src.gui import color_field, theme, wheel_guard
    from src.i18n import tr
    from src.modules import output_profile
    from src.utils import disk, hwaccel
except ImportError:
    sys.path.insert(
        0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    from src.archive import config as _archive_config
    from src.archive import work_dir_move
    from src.gui import color_field, theme, wheel_guard
    from src.i18n import tr
    from src.modules import output_profile
    from src.utils import disk, hwaccel

DEFAULT_UI_SETTINGS = theme.DEFAULT_UI_SETTINGS

# モジュールロガー (フォント追加の INFO/WARNING 出力用 / resolve16 §6)
# アプリ実行時は上位で構成済みハンドラへ伝播する。標準ライブラリのみ使用。
_logger = logging.getLogger(__name__)

# 設定値を int へ直す (不正値は既定へ倒す)。画面へ値を戻すときに使う。
def _coerce_int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


# この PC の画面アダプタを 1 行で表す (PC性能判定の結果 1 行目 / ver16 resolve2 §3.1)
#
# レジストリから 0.2 ms で読めるため、覚えてある判定結果ではなく**いまの PC**を出す。
def _adapter_text():
    try:
        adapters = hwaccel.video_adapters()
    except Exception:                            # noqa: BLE001 (表示のために処理を止めない)
        adapters = []
    if not adapters:
        return tr("(画面アダプタを読み取れませんでした)")
    return "、".join("%s / %s" % (desc, version) for desc, version in adapters)


# 判定結果の 2 行目を作る (ver16 resolve2 §3.1 の状態ごとの出し分け)
#
# **速さの倍率は出さない** (Q2)。どちらを使うかと、その理由だけを書く。
def _probe_result_text(probe):
    encoder = str(probe.get("encoder") or "")
    failures = _coerce_int(probe.get("failures", 0), 0)
    if failures >= hwaccel.FAILURE_LIMIT:
        return tr("書き出し: CPU (GPU での書き出しが {count} 回失敗したため)", count=failures)
    if encoder:
        if probe.get("measured"):
            return tr("書き出し: {encoder} (GPU を使います)", encoder=encoder)
        # 書き出しの直前に走る自動判定は可否しか見ない (速さは測っていない)
        return tr("書き出し: {encoder} (GPU。速さはまだ測っていません)", encoder=encoder)
    if _coerce_int(probe.get("cpu_ms", 0), 0) > 0:
        return tr("書き出し: CPU (この PC では GPU より CPU のほうが速く書き出せました)")
    return tr("書き出し: CPU (この PC で使える GPU の書き出し機能が見つかりませんでした)")


# ===== 定数定義 =====
# 設定ファイルパス
SETTINGS_DIR = os.path.dirname(os.path.abspath(__file__))
SETTINGS_FILE = os.path.join(SETTINGS_DIR, "setting.json")

# ウィンドウ設定
WINDOW_TITLE = "切り抜き自動編集 設定"
# 横幅は項目名ラベル幅 + 入力欄最小幅で決まるため、両者を抑えて全体を縮小する
WINDOW_WIDTH = 300
WINDOW_HEIGHT = 760

# 字幕言語選択肢
SUBTITLE_LANGUAGES = ["ja", "en"]

# 動画ファイルフィルタ
VIDEO_FILE_FILTER = "動画ファイル (*.mp4 *.mov *.avi *.mkv *.flv *.wmv);;すべてのファイル (*)"

# フォントプレビュー (request15 / resolve16 §4.1)
# ドロップダウン項目・現在値・サンプル欄をこのポイントサイズで描画する (画面表示専用)。
# 焼き込みサイズ(subtitle.font_size)とは無関係。
FONT_PREVIEW_POINT_SIZE = 12
FONT_PREVIEW_SAMPLE_TEXT = "あいうえお 永 ABCabc 0123"

# フォント追加 (request15 / resolve16 §4.2)
# 対応フォントファイル拡張子 (libass 焼き込みで解決可能な形式に限定)。
FONT_FILE_EXTENSIONS = (".ttf", ".otf", ".ttc")
FONT_ADD_FILTER = "フォントファイル (*.ttf *.otf *.ttc)"
FONT_ADD_NOTE = "追加できるのは .ttf / .otf / .ttc のみ"

# プレースホルダー文言
# 無音音量閾値(dB)/無音最小継続時間/発話検出閾値(dB) は resolve7 により UI から削除
PLACEHOLDER_FADE_DURATION = "境界フェードの秒数(例: 0.05)"
# テロップ役割別カラーのプレースホルダ (配信者/サブ/コメント)
PLACEHOLDER_COLOR = "#ED1C24"
PLACEHOLDER_SUB_COLOR = "#FFF100"
PLACEHOLDER_COMMENT_COLOR = "#FFFFFF"
PLACEHOLDER_OUTLINE_COLOR = "&H00000000"
PLACEHOLDER_BACK_COLOR = "&H64000000"
PLACEHOLDER_SPEECH_MIN_DURATION = "発話区間検出の最小無音長(例: 0.2)"
PLACEHOLDER_SPEECH_PAD = "表示区間の前後パディング秒(例: 0.1)"

# テロップ絞り込み方式選択肢 (value, 表示テキスト)
SPEECH_GATE_MODE_OPTIONS = [
    ("trim", "前後の無音を切詰め"),
    ("split", "発話小区間ごとに分割"),
]

# テロップ改行方式 (request11): BudouX による文節改行 / 従来の文字数改行
WRAP_ENGINE_OPTIONS = [
    ("budoux", "BudouX(文節)"),
    ("length", "文字数"),
]

# 縁取りスタイル選択肢 (value, 表示テキスト)
BORDER_STYLE_OPTIONS = [
    (1, "縁取り + ドロップシャドウ"),
    (3, "不透明ボックス"),
]

# 音声認識の実行デバイス選択肢 (value, 表示テキスト)
# CUDA 不使用方針 (docs/request/ver1/resolve8.md) により GPU(CUDA) 実行は廃止し CPU のみ提供する
WHISPER_DEVICE_OPTIONS = [
    ("cpu", "CPU"),
]

# トラッキングぼかしの選択肢 (ver5 resolve8 §7)
BLUR_MODE_OPTIONS = [
    ("gaussian", "ぼかし"),
    ("pixelate", "モザイク"),
]
# 囲みの塗り方 (ver5 resolve8 §3.6)。身体の輪郭は廃止した
BLUR_SHAPE_OPTIONS = [
    ("rect", "囲んだとおりの四角"),
    ("rounded", "角の丸い四角"),
    ("ellipse", "楕円"),
]
BLUR_SAMPLE_FPS_OPTIONS = [
    (3.0, "速い (3fps)"),
    (5.0, "標準 (5fps)"),
    (10.0, "丁寧 (10fps)"),
]
# コマ送りの飛び幅 (Shift + ← →)
BLUR_STEP_FRAMES_OPTIONS = [
    (5, "5 コマ"),
    (10, "10 コマ"),
    (30, "30 コマ"),
]

# 計算精度 (compute_type) 選択肢 (value, 表示テキスト)
# CPU 実行のため auto は int8。GPU 専用の float16 は提供しない (resolve8.md)
WHISPER_COMPUTE_TYPE_OPTIONS = [
    ("auto", "自動"),
    ("int8", "int8"),
    ("float32", "float32"),
]

# 表示位置選択肢 (value, 表示テキスト) — ASS のテンキー配置
ALIGNMENT_OPTIONS = [
    (1, "下段（左）"),
    (2, "下段（中央）"),
    (3, "下段（右）"),
    (4, "中段（左）"),
    (5, "中段（中央）"),
    (6, "中段（右）"),
    (7, "上段（左）"),
    (8, "上段（中央）"),
    (9, "上段（右）"),
]

# デフォルト値(setting.jsonが空または欠落キーがある場合に補完)
# 新規セクション (silence_cut/ffmpeg/logging) を追加しつつ既存キーは維持
# 出力サイズの選択肢 (resolve3 R11)。保存されるのは value のため言語に依存しない。
OUTPUT_SCALE_MODE_OPTIONS = [
    ("source", "素材と同じ (推奨)"),
    ("fixed", "1920x1080 固定"),
]

# 画質と速度の 3 択 (resolve3 R11)。
# "custom" は setting.json を手で書いた値を保つための隠し値で、コンボには出さない。
QUALITY_PROFILE_OPTIONS = [
    ("speed", "速度優先"),
    ("standard", "標準 (推奨)"),
    ("quality", "品質優先"),
]
QUALITY_PROFILE_CUSTOM = "custom"

# 画質と速度プロファイルの実値への展開表 (resolve3 R11)。
# 保存時に ffmpeg.preset / crf / intermediate_* と subtitle.asr_audio_prefetch へ展開する。
# "quality" は output_scale_mode も fixed に倒す = 従来と同じ出力になる。
QUALITY_PROFILE_VALUES = {
    "speed": {
        "preset": "veryfast", "crf": 20,
        "intermediate_preset": "veryfast", "intermediate_crf": "18",
        "asr_audio_prefetch": False,
    },
    "standard": {
        "preset": "medium", "crf": 20,
        "intermediate_preset": "veryfast", "intermediate_crf": "18",
        "asr_audio_prefetch": True,
    },
    "quality": {
        "preset": "medium", "crf": 18,
        "intermediate_preset": "", "intermediate_crf": "",
        "asr_audio_prefetch": True,
        "output_scale_mode": "fixed",
    },
}


DEFAULT_SETTINGS = {
    "general": {
        "video_directory": "",
        "opening_video": "",
        "opening_enabled": False,
        "ending_video": "",
        "ending_enabled": False,
        "output_directory": "",
        # 起動時の自動更新チェック ON/OFF (request_autoupdate.md §7)
        "auto_update_check": True,
        # 中間ファイルの作業フォルダ (docs/error/fromUser/resolve.md §6-5)。
        # 空 = 従来どおり %TEMP%。中間ファイルは素材 2〜3 本分になるため、
        # システムドライブの空きが乏しい環境では別ドライブを指定できるようにする。
        "work_directory": "",
        # 処理を始める前に要求する空き容量 (GB)。0 で確認しない。
        # 2026-10-22 の報告 (容量不足でクラッシュ) を受けて追加 (resolve.md §6-8)。
        "min_free_space_gb": 20,
        # 起動時に片づける作業フォルダの残骸の経過時間 (時間)。0 で掃除しない。
        # 異常終了すると一時フォルダは消えずに残るため、次の起動で引き取る (§6-10)。
        "cleanup_stale_work_hours": 24,
    },
    "subtitle": {
        "language": "ja",
        "own_subtitle_color": "#ED0004",
        # テロップ役割別カラー (own_subtitle_color=配信者カラー / sub=サブ / comment=コメント)
        "sub_subtitle_color": "#2ABCFF",
        "comment_subtitle_color": "#FFFFFF",
        # コメント役割のテロップ先頭に付与するラベル (空文字で無効。焼き込み時のみ付与)
        # ver3 resolve11 C3: アイコン表示へ置き換えたため既定は空文字 (旧値は起動時に移行する)
        "comment_label": "",
        "enabled": True,
        "review_enabled": True,
        "review_on_empty_skip": True,
        "speech_gate_enabled": True,
        "speech_threshold_db": -20,
        "speech_min_duration_sec": 1.0,
        "speech_gate_mode": "trim",
        "speech_pad_sec": 0.0,
        "font_family": "Yu Gothic UI",
        "font_size": 100,
        # 追加フォント格納ディレクトリ (resolve16 §4.5)。SETTINGS_DIR 相対で解決する。
        # 既定 "fonts" = settings/fonts。全実行で共有する。
        "custom_fonts_dir": "fonts",
        # フォントファイルの追加の探索先 (絶対パスの一覧 /
        # docs/error/20261023/resolve.md §5 案A)。
        # comment_bg_measure_font が送り幅を読むときに、custom_fonts_dir と
        # OS のフォントフォルダの次に見る。既定は空。
        "font_file_dirs": [],
        # 改行設定 (request11): BudouX による文節改行を既定とし、下限〜上限で折り返す
        "wrap_engine": "budoux",
        "min_line_length": 5,
        "max_line_length": 20,
        # アウトライン色 (配信者=outline_color / sub / comment)。ASS 形式 &HAABBGGRR。
        "outline_color": "&H00FFFFFF",
        "sub_outline_color": "&H00FFFFFF",
        "comment_outline_color": "&H00000000",
        "outline_width": 10,
        "back_color": "&H64000000",
        "bold": True,
        "italic": False,
        "underline": False,
        "strikeout": False,
        "spacing": 0,
        "angle": 0,
        "border_style": 1,
        "alignment": 2,
        "margin_l": 40,
        "margin_r": 40,
        "margin_v": 60,
        # ── テロップアニメーション (ver12 resolve2 §9)
        # 動きの種類はテロップ 1 本ごとに選ぶ (Timeline 編集画面のインスペクタ)。
        # ここにあるのは「どれくらい動くか」の共通パラメータだけで、
        # 既定ではどのテロップにも動きが付いていない (= 従来と同じ出力)。
        "animation": {
            # false で機能ごと閉じる (UI も出さず、ASS も従来どおり)
            "enabled": True,
            # ── 動きの量 (ver12 resolve2-add §4)。長さは ms / 比は文字サイズに対する比 /
            # 拡大率は %。廃止した種類 (Word Pop / Bounce / Big Word、
            # クリッピング登場 / 発光ワイプ / 波打ち / 右から・左からEZ) の項目は使わない。
            # なめらかな減速を何区間の直線で近似するか (多いほど滑らか・行が増える)
            "ease_segments": 6,
            # 震える
            "shake_amplitude_ratio": 0.05,   # 揺れ幅
            "shake_step_ms": 50,             # 揺れの刻み
            "shake_blur": 2.0,               # ときどき掛けるブレ (px)
            # 発光登場 (白く光ってぼけた塊から字が現れる)
            "glow_in_ms": 450,
            "glow_blur": 10.0,               # 光のぼかし (px / 発光ブラーも共通)
            "glow_border": 6.0,              # 光の広がり (縁へ足す px)
            # つっこみ (一瞬大きく傾いて戻る)
            "tsukkomi_ms": 150,
            "tsukkomi_scale": 135,
            "tsukkomi_rotate": 6.0,          # 傾き (度)
            # 発光ブラー (横長の光のぼかしから現れる)
            "glow_blur_ms": 450,
            "glow_blur_stretch": 170,        # 横へ伸ばす率 (%)
            # 衝撃1 (後ろに四角い光が出て消える)
            "shock1_ms": 600,
            "shock1_box_color": "#FFFFFF",
            "shock1_box_opacity": 0.75,
            "shock1_box_padding_ratio": 0.35,  # 箱の余白
            "shock1_box_blur": 8.0,
            # 衝撃2 (大きな残像が縮みながら消える)
            "shock2_ms": 600,
            "shock2_scale": 170,
            "shock2_opacity": 0.5,
            "shock2_blur": 3.0,
            # ぴかっと (光の帯が字の上を横切る)
            "shine_delay_ms": 100,
            "shine_ms": 400,
            "shine_width_ratio": 0.18,       # 帯の幅 (字の塊の幅に対する比)
            "shine_opacity": 0.9,
            "shine_blur": 3.0,
            # ポヨン (小さく出て弾んで収まる)
            "poyon_ms": 400,
            "poyon_start_scale": 60,
            "poyon_overshoot": 20,           # 行き過ぎる量 (%)
            # 飛び込みツッコミ (大きく飛び込んで縮み、揺れて止まる)
            "dive_ms": 150,
            "dive_scale": 170,
            "dive_wobble_ms": 300,
            "dive_rotate": 4.0,
            # 2回ジャンプ
            "jump_ms": 600,                  # 2 回跳ね終わるまで
            "jump_height_ratio": 0.35,
            "jump_second_ratio": 0.6,        # 2 回目の高さ (1 回目に対する比)
            # 黒ブラー拡大 / 縮小 (黒くぼけた字が大きさを変えながら戻る)
            "black_blur_ms": 500,
            "black_blur": 10.0,
            "black_blur_zoom_in_scale": 60,  # 拡大: はじめの大きさ (%)
            "black_blur_zoom_out_scale": 150,  # 縮小: はじめの大きさ (%)
            # ぴかっとの帯の範囲の端に足す余白 (縁・影・ぼかしを切らないため)
            "clip_margin_ratio": 0.3,
            # ── Fade (種類と併用できる)
            "fade_in_ms": 200,
            "fade_out_ms": 200,
            # ── 保護 (resolve2-add §6)
            # 1 本のテロップで出す Dialogue 行の上限。震えるのように
            # 表示中ずっと動くものは、超えないよう刻みを粗くする。
            "max_events_per_clip": 120,
        },
        # ── テロップ 1 本ごとの文字寄せ (ver9 resolve3 §5)
        # 複数行になったテロップの「行の揃え」。テロップの位置は動かさない。
        "line_align": {
            # false で焼き込み側の文字寄せを止める (保存した値は残す)
            "enabled": True,
            # フォントの送り幅を実測できないときに寄せを諦めるか。
            # false にすると固定係数の推定で寄せるが、推定はフォントにより
            # 1.5 倍ずれるためテロップの位置がぶれる恐れがある (§2-3)。
            "require_measured_font": True,
        },
        # ── テロップの位置を ASS へ明示的に書く (ver9 resolve8 §3.2-6)
        # true (既定) = 位置未指定のテロップにも既定のアンカー点を \pos で書き、
        #   libass の「衝突回避」(同時刻のテロップを上へ押し上げ、消えるまで
        #   その位置を持ち越す) が入り込む余地を無くす。見た目は 1px も変わらず、
        #   編集画面・高精度プレビュー・Resolve 書き出しと配置が一致する。
        # false = 従来どおり Style の alignment/margin 任せ (libass が位置を決める)。
        "explicit_position": True,
        # ── コメント役割だけの配置と装飾 (ver3 resolve11 §7.1 / §7.4)
        # 配置: 中央の左 (ASS an4)。アイコンを左横へ確実に置くため左寄せ (1/4/7) のみ許す。
        "comment_alignment": 4,
        # 左余白 = margin_l(40) + アイコン幅(150) + 間隔(50)。アイコン左端 40px に揃う。
        # アイコンは ver3 resolve14 で 1.5 倍 (100→150)。位置はこの左余白から
        # 逆算される (x = comment_margin_l - gap - size) ため、必ず対で直すこと。
        "comment_margin_l": 240,
        "comment_margin_r": 40,
        "comment_margin_v": 60,
        # アイコン (src/comment_icon.png) の表示
        "comment_icon_enabled": True,
        "comment_icon_path": "",          # 空 = 同梱の src/comment_icon.png
        "comment_icon_size_px": 150,      # ver3 resolve14 で 1.5 倍 (100→150)
        "comment_icon_gap_px": 50,        # アイコン右端と文字左端の間隔
        # enable 式が長くなったときに -filter_script:v へ逃がす閾値 (文字数)
        "comment_icon_filter_script_chars": 8000,
        # 背景ボックス (アイコン + 文字をまとめて囲う角丸の箱 / ver3 resolve11 C13)
        "comment_bg_enabled": True,
        "comment_bg_color": "&H80000000",  # 黒・透明度50% (ASS &HAABBGGRR / AA=80)
        "comment_bg_radius_px": 24,
        "comment_bg_padding_px": 24,
        # 文字幅をフォントファイルから読んで求める
        # (docs/error/20261023/resolve.md §5 案A)。
        # true = 送り幅 (hmtx) と libass の縮尺
        #        (unitsPerEm / (usWinAscent + usWinDescent)) から計算する。
        # false = 下の固定係数で見積もる (従来の動き)。
        "comment_bg_measure_font": True,
        # 縁取り (outline_width) が字形の左右へ張り出すぶんを箱に入れる
        "comment_bg_include_outline": True,
        # 文字幅の推定係数 (comment_bg_measure_font=false 、または
        # フォントファイルを読めなかったときのふしどころ)。
        #
        # この係数は**フォントごとに必要な値が 1.5 倍違う**ため、
        # 全フォントで正しい値は存在しない (resolve.md §3-2)。
        # 全角に必要な値 = unitsPerEm / (usWinAscent + usWinDescent):
        #   07にくまるフォント 0.926 / 游ゴシック 0.777
        #   メイリオ           0.667 / MS ゴシック 1.000
        # 半角は英数字がプロポーショナルなフォントでは文字ごとに違う
        # (にくまるフォントの W は 0.926em、i は 0.366em)。
        # 既定は游ゴシック向けの値。背景が文字より狭くなる場合は上げる。
        "comment_bg_char_width_full": 0.78,
        "comment_bg_char_width_half": 0.45,
        "comment_bg_line_height_ratio": 1.2,
        # 重ね順 (背景 < 本文)。ASS の Layer は数値が大きいほど前面。
        "comment_bg_layer": 0,
        "comment_text_layer": 1,
        "engine": "whisper",
        "whisper_model": "large-v3",
        "whisper_device": "cpu",
        "whisper_compute_type": "int8",
        "whisper_beam_size": 8,
        "remove_fillers": False,
        # ハルシネーション抑制 (対策A / docs/error/20260626/resolve.md)
        "whisper_vad_filter": True,
        "whisper_vad_min_silence_ms": 500,
        "whisper_condition_on_previous_text": False,
        "whisper_no_speech_threshold": 0.6,
        # テロップ表示タイミング整形 (docs/error/20260627/resolve.md)
        "word_timestamps": True,
        "display_max_hold_sec": 2.0,
        "display_min_duration_sec": 0.5,
        # カット頭との位置合わせ (ver8 resolve6)
        # UI には項目を出さず setting.json で管理する (表示タイミング整形と同系統)。
        # テロップ単位の決め方 (第3部 §13-1)
        #   "length"  : 文字数で決める (既定)。下限 = min_line_length /
        #               上限 = max_line_length × subtitle_max_lines。
        #               下限未満ならカットを跨いで繋ぎ、上限超過ならカット内でも切る
        #   "cut"     : カットごとに必ず 1 本 (第2部の挙動)
        #   "segment" : 認識セグメントそのまま (ver8 以前の挙動)
        "subtitle_unit": "length",
        # 1 本のテロップの最大行数 (上限文字数 = max_line_length × この値)
        "subtitle_max_lines": 2,
        # 下限達成後、文末記号 (。．！？!?) で区切る
        "break_on_sentence_end": True,
        # 取り除かれた無音がこれを超えたら下限未達でも区切る (0 で無制限)
        "merge_max_cut_gap_sec": 0.0,
        # カットの外へこぼれた単語を拾う許容差 (秒 / 第4部 R6)
        # silencedetect は閾値を超えた時刻からカットを残すため、語頭の無声子音
        # (閾値未満) は無音側へ落ちる。拾わないとテロップの頭が 1 文字消える。
        # 0 で従来どおり落とす (幻聴字幕の抑制だけを優先する)。
        "word_attach_tolerance_sec": 0.25,
        # カットを跨ぐ認識結果を単語単位で分ける (R1 / subtitle_unit 未設定時の後方互換)
        "split_across_cut": True,
        # 前のカットに残る片がこれ未満なら、その語を次のカットの字幕へ寄せる (§4-2-1)
        "split_min_piece_sec": 0.3,
        # 各カットの先頭字幕の開始をカット頭へ揃える (R2)
        "align_to_cut_head": True,
        # 揃える許容差 (秒)。0 で無効。既定は volume_analysis.cut_min_silence_sec と同値
        "align_tolerance_sec": 0.6,
        # true で従来どおりカットを越えて表示を保持する (R3 を無効化)
        "hold_across_cut": False,
        # ------------------------------------------------------------------
        # テロップの区切りと折り返し (docs/quality/resolve1.md 第3部)
        # ------------------------------------------------------------------
        # 1 本のテロップの下限文字数 (G1)。
        # 従来は min_line_length (改行の下限) を流用していたため、改行を短くすると
        # テロップの下限まで下がり「認識セグメントそのまま」の細かさになっていた。
        # None で従来式 (= min_line_length) へフォールバックする。
        "subtitle_min_chars": 16,
        # 語と語の間 (ポーズ) で区切る (G2)。下限達成後、語間がこれ以上空いたら切る。
        # 0 で無効 (従来どおり文字数・カット境界・文末記号だけで決める)。
        "split_min_pause_sec": 0.35,
        # 語間がこれ未満なら切らない (G2)。記号やカット境界でも繋いで 1 本にする。
        # 0 で無効。split_min_pause_sec 以下にすること。
        "merge_max_pause_sec": 0.20,
        # 語間がこれ以上なら、下限文字数に達していなくても必ず切る (G2)。
        # 下限だけで区切りを塞ぐと、疎な発話が「下限がたまるまで」繋がり
        # 1 本のテロップが何十秒にもなる (実測 76.8 秒 / docs/quality/kensyou)。
        # 0 で無効 (= 下限優先のまま)。
        "split_max_pause_sec": 1.0,
        # 上限超過で切るとき、BudouX の文節境界まで戻して切る (G3)。
        # False で従来どおり単語境界で切る。
        "split_on_phrase_boundary": True,
        # 語間 (ポーズ) をどの時間で測るか (R1 / docs/request/ver14/resolve1.md §1.3)
        #   "effective" : 無音カットで取り除いた分を引いた実効の間
        #                 (= Timeline 上で実際に空く時間 / 既定)
        #   "source"    : 素材時間 (従来)。取り除いた無音も間として数えるため、
        #                 1 秒以上消したカット境界で split_max_pause_sec が必ず立ち、
        #                 下限文字数を飛び越えて語の途中で切れる
        "pause_basis": "effective",
        # 間が無いのに切る区切り (カット頭・認識セグメント境界) でも
        # BudouX の文節境界まで戻して切る (R2 / §2.2)。
        # False で従来どおり上限超過のときだけ戻す。
        "carry_on_boundary_break": True,
        # カット境界を「本物の発話の切れ目」とみなす、取り除かれた無音の量 (秒)
        # (R1 / docs/error/20261203/resolve.md §3)
        #
        # 実効の間 (pause_basis="effective") はカット境界では構造的に 0 へ寄るため、
        # これが無いと glued が必ず立ち、1 本のテロップが何個ものカット
        # (= 別々の発話) を束ねる (実測 最大 8 個 / 表示 11 秒)。
        #   ・取り除いた無音がこれ以上 → 発話は切れたとみて、下限文字数に
        #                               達していればカット頭で新しいテロップを始める
        #   ・これ未満               → まだ発話中とみて従来どおり繋ぐ
        #                               (最小無音 0.60s 際の浅い切れ目)
        # 0 で無効 = ver14 (2026-11-30〜12-02) の挙動へ戻せる
        "cut_break_min_removed_sec": 1.0,
        # 上のカット境界の区切りに使う下限文字数。"" なら subtitle_min_chars と同じ
        "cut_break_min_chars": "",
        # カット境界 (cut_break_min_removed_sec の区切り) でも BudouX の
        # 文節境界まで戻すとき、**直前のカットへ置いていく音**の上限 (秒)
        # (R5 / docs/error/20261203b/resolve.md §3)
        #
        # 繰り越した語は次のカット頭へ寄せる (本文だけ移り、時刻は動かない) ので
        # 次のテロップの開始はカット頭のままになる。これが無いと Whisper が
        # トークンで分けた語 (例 ["ア", "シスト"]) の頭 1〜2 文字が前のテロップの
        # 末尾に残る (実測「…最大ですア」/「シスト全オフ」/ 60 境界のうち 34 箇所)。
        # 繰り越した語の音は直前のカットに残るため、長い文節まで繰り越すと
        # 「聞こえているのに出ていない」区間ができる。そのための上限。
        #   0.2 → 1 文字の破片だけ直る (11 箇所)
        #   0.4 → 1〜2 文字 (19 箇所 / 既定)
        #   1.0 → 28 箇所だが置いていく音が 1 秒になる
        # 0 で無効 = 2026-12-03 午前 (20261203 R2) の挙動へ戻せる。
        # carry_on_boundary_break = false なら戻し自体が切れるので R5 も働かない
        "cut_carry_max_sec": 0.4,
        # 折り返しと上限の決め方 (G5 / docs/quality/resolve1.md §3.4 G5)
        #   "length" : 文字数で決める (従来)
        #   "width"  : フォントの送り幅から実寸 (px) で決める。
        #              「2 行で画面外に出ない」を仕様として保証する。
        #              フォントを読めない環境では "length" へ自動で落ちる。
        "wrap_mode": "width",
        # 1 行の下限 (使える幅に対する割合 / G5)。0 で下限なし。
        "min_line_ratio": 0.5,
        # ------------------------------------------------------------------
        # 音声認識の精度 (docs/quality/resolve1.md 第2部)
        # ------------------------------------------------------------------
        # 認識前にモデルへ渡す前提テキスト (B1)。空で無効。
        "initial_prompt": "",
        # 配信タイトル・ゲーム名を initial_prompt の先頭へ自動で差し込む (B1 / Q1)。
        # 利用者が initial_prompt に書いた文はその後ろへ連ねる (両方効く)。
        "initial_prompt_from_vod": True,
        # 優先語 (B1)。空白区切りの 1 文字列として faster-whisper へ渡す。
        "hotwords": "",
        # 用語リスト (B1)。hotwords 文字列へ結合して渡す (1 要素 1 語)。
        "vocabulary": [],
        # 認識後の置換辞書 (B3)。[{"from","to","regex"}] の配列。
        # 改行より前に適用する (置換で文字数が変われば改行位置も変わるため)。
        "replacements": [],
        # 要確認とみなす信頼度のしきい値 (B2)。編集画面の色分けに使う。
        "low_confidence_logprob": -0.6,
        "low_confidence_word_prob": 0.4,
        # ------------------------------------------------------------------
        # 話者照合 (F15 / docs/quality/resolve1.md §12.5)
        # ------------------------------------------------------------------
        # ゲーム内のボイスがテロップになる問題 (A9) への対策。
        # 配信者が「VOD 全体で最も長く喋る 1 人」であることを使って絞り込む。
        #
        # 【実測で成立しなかった / docs/quality/resolve1.md §12.6・§12.7】
        # ゲーム音が常時乗る VOD では声紋が話者を表さず (自己一致 0.13〜0.40)、
        # 学習済みモデルを入れても分離できなかったため ONNX 経路は外した。
        # 既定は "off"。マイク単独トラックのような綺麗な音声でのみ期待できる。
        #   "off"  = 何もしない (既定)
        #   "flag" = 別人とみなしたテロップへ印を付ける (落とさない)
        #   "drop" = 別人とみなしたテロップを落とす
        "speaker_filter": "off",
        # 代表の声とのコサイン類似度の下限 (これを下回ると別人とみなす)
        "speaker_threshold": 0.45,
        # 代表の声を求めるときに残す割合 (配信者が占める想定の下限)
        "speaker_core_ratio": 0.5,
        # これより短い発話は声紋が安定しないため判定しない
        "speaker_min_sec": 0.6,
        # Whisper モデルをプロセス内で使い回す (resolve3 R6)。
        # false で従来どおりクリップごとに読み直す (int8 で約 1.5GB / 読込 7.5 秒)。
        "whisper_model_cache": True,
        # プレビューの初回再生ソースを認識の前に作るか (resolve3 R8)。
        # false にすると初回再生で必要になってから作る (触らなければ作らない)。
        "asr_audio_prefetch": True,
    },
    "silence_cut": {
        # 無音カット ON/OFF (resolve12)。既定 True で従来挙動を維持する。
        "enabled": True,
        # カット方式 (ver3 resolve.md §7.1)。
        #   "edit_points" = 実カットせず編集点(JSON)として保持し Timeline で扱う (新既定)
        #   "physical"    = 従来どおり動画を実際にカットする
        # timeline.enabled=false のときは値に関わらず physical として扱う。
        "mode": "edit_points",
        "noise_threshold_db": -27,
        "min_silence_duration_sec": 0.6,
        "fade_enabled": False,
        "fade_duration_sec": 0.05,
        "extract_mode": "seek",
    },
    # 音量解析 (resolve7) — 無音カット前の解析と単一カット閾値を管理する
    # UI には項目を出さず setting.json で管理する。確定値は last_cut_db に保存される。
    "volume_analysis": {
        "enabled": True,
        "base_noise_db": -30,
        "base_min_silence_sec": 0.3,
        "min_region_sec": 0.8,
        "max_regions": 100,
        # 区間の代表音量の採り方 (docs/quality/resolve1.md §2.3 F7)
        #   "mean"       : 代表値の最小値を採る (従来)。1 区間静かだと閾値が崩壊する
        #   "max"        : 最大音量の最小値を採る (従来)
        #   "percentile" : 下側分位点を採る (推奨)。外れ値で崩壊しない
        "metric": "percentile",
        # metric="percentile" のときの分位点 (%)
        "percentile": 10,
        # 旧既定 "mean" を "percentile" へ寄せる 1 回きりの移行済みフラグ
        # (error 20261102 R3)。詳細は _migrate_volume_metric を参照。
        "metric_migrated": False,
        "cut_min_silence_sec": 0.6,
        "last_cut_db": -18,
    },
    # ラウドネス正規化 (resolve22) — YouTube 向けに音声レベルを揃える先頭工程。
    # UI には項目を出さず setting.json で管理する (§10-6)。
    "loudness": {
        "enabled": True,          # 正規化 ON/OFF (false で従来挙動)
        "target_i": -14.0,        # Integrated 目標 (LUFS) = YouTube 推奨
        "target_tp": -1.5,        # True Peak 目標 (dBTP)
        "target_lra": 11.0,       # Loudness Range 目標 (LU)
        "two_pass": True,         # true=2パス測定+線形適用 (精度優先) / false=1パス dynamic
        "audio_bitrate": "192k",  # 適用パスの音声ビットレート (中間ファイル用)
        # 以下は docs/quality/resolve1.md 第4部
        # これ未満の素材は正規化をスキップする (F12)。
        # EBU R128 の Integrated は一定の長さを要するため、1 秒のセクションでは
        # 測定が成り立たず極端なゲインが掛かる恐れがある。0 で無効。
        "min_duration_sec": 5.0,
        # 最終出力のラウドネスを測ってログ・画面へ出す (F10)
        "verify_output": True,
        # 目標との差が correct_tolerance_lu を超えたら補正する (F10)。
        # 映像は -c:v copy なので無劣化・短時間で済む。
        "correct_output": True,
        "correct_tolerance_lu": 0.5,
        # ラウドネスを「どの範囲で測るか」(resolve3 R7)
        #   "selected" : 採用区間だけを繋いで測る (推奨)。出力に入るのはこの部分だけ
        #   "vod"      : 全長を測る (従来 / 切り戻し)
        # archive.clip_pipeline.loudness_scope (「どの範囲で揃えるか」) とは別物。
        "measure_scope": "selected",
        # 区間測定で concat へ渡す入力数の上限 (resolve3 R7)。
        # 超えたら長い順に間引く (入力数が増えすぎると ffmpeg 側が重くなる)。
        "measure_max_ranges": 20,
    },
    # 字幕編集画面の動画プレビュー (resolve23) — 選択行の時刻から segment_sec 秒を
    # 字幕焼き込み付きの低解像度 mp4 として生成し QtMultimedia で再生する。
    # UI には項目を出さず setting.json で管理する。enabled=false で従来 UI のまま。
    "preview": {
        "enabled": True,
        "segment_sec": 20,      # 1回のプレビュー生成区間長 (秒)
        "width": 640,           # プレビュー生成解像度 (幅 px。高さはアスペクト維持)
        "preset": "ultrafast",  # プレビュー用 x264 preset (速度優先)
        "crf": 28,              # プレビュー用品質 (大=軽い)
        "audio_enabled": True,  # プレビュー音声の既定 (ミュートボタンで切替可)
    },
    # Timeline 型クリップ編集画面 (ver3 / docs/request/ver3/resolve.md §9)
    # 上=プレビュー / 下=Timeline の新編集画面と、編集点方式の無音カットを制御する。
    # enabled=false で従来 UI (SubtitleEditorDialog) ・従来フローへ完全に戻る。
    # UI には項目を出さず setting.json で管理する。
    "timeline": {
        "enabled": True,
        "project_dir": "",                     # 空 = general.output_directory
        "project_suffix": ".timeline.json",
        # 編集画面の自動保存の間隔 (秒)。0=無効。
        # <プロジェクト>.autosave.json へ書き、次に開くとき本体より新しければ
        # 「復元しますか」を出す (ver3 resolve7 §5.9)。
        #
        # 既定で有効にする (docs/error/fromUser/resolve.md §8-2 7-3)。
        # 2026-10-22 の報告のように異常終了すると編集内容がすべて失われるため。
        # 書くのはプロジェクト JSON 1 本 (実測 0.5 MB 前後) で、
        # 容量を圧迫しない。保存できた時点で自動保存ファイルは消える。
        "autosave_sec": 60,
        "keep_project_file": True,             # false なら「決定」後に削除する
        # 設定の OP/ED を Timeline へ自動配置するか (§6.9)。
        # false でも D&D による手動追加は可能。配置条件は concat_processor と同一。
        "opening_ending": {
            "auto_place": True,
        },
        # オーバーレイ (画像・動画) の大きさ (ver3 resolve7 §5.2/§5.3)
        "overlay": {
            # 拡大率の下限・上限 (キャンバス幅に対する比率)
            "min_scale": 0.02,
            "max_scale": 4.0,
            # プレビュー上の四隅ハンドルの一辺 (画面ピクセル。ビューの拡大率に依らず一定)
            "resize_handle_px": 10,
            # インスペクタの「大きさ」欄の刻み (%)
            "scale_step_percent": 1.0,
            # D&D で置いた直後の大きさ
            #   "fit_width" = キャンバス幅いっぱい (現行の挙動 / 既定)
            #   "native"    = 素材のピクセル数どおり (キャンバスより大きければ収める)
            "default_scale_mode": "fit_width",
        },
        # V1 (ベース映像) の拡大率 (ver9 resolve6)
        #
        # 「この場面だけ寄りで見せたい」ときに、選択した V1 クリップを拡大する。
        # **上の overlay とは倍率の基準が違う。**
        #   overlay   : キャンバス幅に対する比率 (100% = 画面の横幅いっぱい)
        #   base_zoom : キャンバスへ収めた状態に対する倍率 (100% = 今の見た目)
        # V1 で 100% が「今の見た目」でないと、開いた瞬間に絵が変わってしまう。
        "base_zoom": {
            # false でインスペクタに「拡大率」欄を出さない (保存した値は残す)
            "enabled": True,
            # 拡大率の下限・上限。縮小 (100% 未満) も許し、余白は黒で埋まる。
            # 0.1 より下は映像が点になり編集の役に立たないため下限とする。
            "min": 0.1,
            "max": 3.0,
            # インスペクタの「拡大率」欄の刻み (%)
            "step_percent": 1.0,
        },
        # プロジェクトの保存・再編集 (ver3 resolve7 §5.7〜§5.11)
        "project": {
            # 編集画面に保存ボタン・Ctrl+S を出す (false で従来どおり保存操作なし)
            "save_button": True,
            # 未保存のまま閉じようとしたら確認する
            "confirm_on_close": True,
            # 保存時に本編素材 (正規化後の中間ファイル) をプロジェクトの隣へ複製する。
            # true にすると開くのが速くなる代わりに動画 1 本ぶんのディスクを使う。
            "keep_media": False,
            # アーカイブ切り抜き用だけ別に持つ (docs/error/fromUser/resolve.md §6-6)。
            #
            # アーカイブ用は従来 keep_audio だけを残し、映像は開くたびに
            # **元 VOD から切り直して**いた。そのため元 VOD (1 本 10〜25 GB) を
            # 永久に抱え続ける必要があり、これがシステムドライブ枯渇の原因だった。
            # クリップの映像もプロジェクトの隣へ置けば、プロジェクトが自己完結し、
            # 元 VOD は不要になる (= プロジェクトを消せば一緒に消える)。
            # 開き直しも「切り直し」が無くなるぶん速くなる。
            "archive_keep_media": True,
            # 保存時にイントロカードの素 (クリップ開始直前の
            # archive.intro_card.buffer_sec 秒) もプロジェクトの隣へ残す
            # (docs/error/fromUser/resolve.md §9-7)。
            #
            # イントロカードはクリップ開始の**手前**の映像から作るため、クリップ
            # 素材には入っておらず、元 VOD だけが素だった。archive_keep_media で
            # 元 VOD を手放せるようにした結果、開き直して書き出すとイントロカード
            # だけが作れなくなっていた。数秒ぶんなので置いても小さい。
            # archive_keep_media が false のときは何もしない (元 VOD が残るため)。
            "archive_keep_intro_source": True,
            # 複製先フォルダの接尾辞 (<プロジェクト名> + これ)
            "media_dir_suffix": ".media",
            # 素材が見つからないときの方針
            #   "renormalize" = 元動画からラウドネス正規化をやり直す (既定 / 保存時と同じ音量)
            #   "use_source"  = 元動画をそのまま使う (速いが音量が正規化前になる)
            "missing_media_policy": "renormalize",
            # 自動保存ファイルの接尾辞 (timeline.autosave_sec > 0 のときに使う)
            "autosave_suffix": ".autosave.json",
            # main_window の「編集の続き」に出す履歴
            "recent_limit": 10,
            "recent": [],
            # アーカイブ切り抜き用プロジェクトの既定名に挟む識別子 (ver3 resolve9 §3-5)。
            # 同じ VOD からクリップ用とアーカイブ用を作っても名前が衝突しないようにする。
            "archive_suffix": ".archive",
            # アーカイブ切り抜き用の「編集の続き」履歴 (クリップ用の recent と分ける)
            "recent_archive": [],
            # 保存時に正規化済みの音声だけを <プロジェクト名>.media/ へ残す
            # (ver3 resolve9 §3-1 案D)。ラウドネス正規化は映像を -c:v copy で通すため、
            # 音声さえ残しておけば開くときは「切り出し + 多重化」のコピー2回で復元できる。
            # false にすると開くときにラウドネス正規化をやり直すことになる (数分)。
            "keep_audio": True,
            # サイドカー音声の尺が保存値とどれだけズレたら使わないか (秒)
            "sidecar_tolerance_sec": 0.5,
            # 保存時にぼかしの解析結果 (<プロジェクト>.blur.json) をプロジェクトの隣へ残す
            # (ver5 resolve4 §5.12.3)。false にすると開き直したときに解析をやり直すため、
            # 素材によっては数十分〜数時間の待ち時間が発生する。数 MB のディスクを使う。
            "keep_blur_cache": True,
            # 一覧に削除ボタンを出す
            "delete_button": True,
            # 削除をゴミ箱経由にする (false で完全削除 / ver3 resolve9 §3-7)
            "delete_to_trash": True,
            # 削除時に複製素材フォルダ <プロジェクト名>.media/ も消す
            "delete_media_dir": True,
            # 一覧にリネームボタンを出す
            "rename_enabled": True,
            # プロジェクト一覧画面 (ver3 resolve9 §5.12)
            "library": {
                "enabled": True,
                "window_width": 980,
                "window_height": 620,
                # 走査へ加えるフォルダ (既定は project_dir / general.output_directory のみ)
                "extra_dirs": [],
                # 走査を再帰にするか (既定は直下のみ)
                "scan_recursive": False,
                # 一覧に出す上限 (超えた分は更新日時の古いものから落とす)
                "max_items": 100,
                # 初期の並び ("updated_desc" / "name_asc" / "size_desc")
                "sort": "updated_desc",
                # V1 の帯に並べるコマ数 (1 で単一サムネイル)
                "thumbnail_count": 3,
                # 1 コマの幅 (高さはアスペクト比を保つ)
                "thumbnail_width_px": 160,
                # サムネイルのキャッシュ置き場 (相対指定は src/settings 基準)
                "thumbnail_dir": "project_thumbs",
                # キャッシュを保持するプロジェクト数の上限
                "thumbnail_cache_limit": 200,
            },
        },
        "min_clip_sec": 0.05,                  # これ未満へはトリムできない
        # Timeline の右クリック「字幕追加」で置く字幕の既定の尺 (秒)。
        # 次の字幕まで入らない場合はその手前まで縮めて置く。
        "default_subtitle_sec": 2.0,
        # 役割別の字幕トラック (ver3 resolve11 §7.3)。
        # 役割を「コメント」にした字幕を専用トラックへ移し、通常字幕と同時に出せるようにする。
        # 字幕トラックは 1 本の中では重ねられないため、別トラックにするのが唯一の方法。
        "subtitle_tracks": {
            # false で従来どおり字幕トラック 1 本の運用へ戻す
            "role_track_enabled": True,
            "comment_track_id": "S2",
            "comment_track_name": "Comment",
            "comment_track_index": 2,
            # false なら役割だけ変えてトラックは動かさない
            "auto_move_on_role_change": True,
            # 役割変更にともなう自動移動をどこまで効かせるか (ver9 resolve10)。
            # "role_tracks" = 役割が面倒を見るトラック (S1 / コメント用 S2) に
            #                 居るテロップだけ移す。利用者が増やしたトラック
            #                 (S3 以降) へ置いたテロップは動かさない
            # "all"         = どのトラックに居ても移す (v1.6.1 までの挙動)
            "role_move_scope": "role_tracks",
            # テロップノードの右クリックから通常テロップ用のトラックを足す
            # (ver9 resolve2)。コメントと違い、アイコンや背景は付かない。
            "new_track_enabled": True,
            # 新トラックの ID と名前 (index は既存字幕トラックの最大 +1)
            "new_track_id_prefix": "S",
            "new_track_name_format": "Subtitle {index}",
            # 払い出しを始める番号。2 トラック目 (S2) はコメント専用のため 3 から。
            # comment_track_index / comment_track_id は常に予約として飛ばす。
            "new_track_min_index": 3,
            # 字幕トラックの本数上限 (行が増えすぎて編集しづらくなるのを防ぐ)
            "max_tracks": 8,
            # 複数選択しているとき、選択中の字幕をまとめて移すか
            "new_track_moves_selection": True,
            # テロップをドラッグ＆ドロップでトラック間を行き来させられるか
            # (ver9 要望)。false で従来どおりメニューからの移動だけになる。
            "drag_between_tracks": True,
            # 増やしたトラック (S3 以降) をヘッダの右クリックから削除できるか
            # (ver9 要望)。既定トラックとコメント用トラックは常に消せない。
            "remove_track_enabled": True,
            # 最初から並べておくテロップトラックの本数 (ver9 resolve13)。
            # S1=通常 / S2=コメント / S3=サブ代わり。1 にすると従来どおり S1 のみ。
            "initial_tracks": 3,
            # トラックヘッダの色見本から文字色を決められるようにするか
            # (ver9 resolve13)。false で従来どおりヘッダは名前だけになる。
            "header_color_enabled": True,
            # インスペクタに「役割」コントロールを出すか (ver9 resolve13)。
            # 既定 false = 役割は載せたトラックが決める。true で従来の操作へ戻る。
            "role_control_enabled": False,
            # コメント用トラックのヘッダに出す目印アイコンの大きさ (px)
            "comment_icon_px": 20,
        },
        # テロップ 1 本ごとの文字寄せ (ver9 resolve3 §5)。
        # 焼き込み側の制御は subtitle.line_align にある。
        "subtitle_align": {
            # false でインスペクタに文字寄せの行を出さない (保存した値は残す)
            "enabled": True,
            # 選択中の字幕すべてへ効かせるか (文字色と同じ規約)
            "apply_to_selection": True,
            # 押されているボタンを押し直したら「設定に従う」へ戻すか
            "clear_on_reclick": True,
            # コメント役割でも変えられるようにするか (アイコン・背景は追従しない)
            "allow_comment_role": False,
        },
        # テロップアニメーション (ver12 resolve2 §7)。
        # 動きの量 (拡大率・跳ねる高さなど) は subtitle.animation 側にあり、
        # ここは「編集画面に欄を出すか・どう効かせるか」だけを持つ。
        "subtitle_animation": {
            # false でインスペクタにアニメーションの行を出さない (保存した値は残す)
            "enabled": True,
            # 選択中の字幕すべてへ効かせるか (文字色・文字寄せと同じ規約)
            "apply_to_selection": True,
            # Timeline のノードのラベル末尾へ出す印 (動きが付いているテロップの目印)
            "node_marker": " ♪",
        },
        # テロップを分割したときに本文も分けるか (ver9 要望)。
        # false (既定): 「こんにちは」を割ると「こんにちは」が 2 本できる。
        # true: 再生ヘッド位置で本文も分ける (「こんに」「ちは」/ 旧 G4 の挙動)。
        "subtitle_split_text": False,
        # Delete キー単独の割り当て (ver3 resolve2 R7)。true=リップル削除 (既定) /
        # false=空白を残す。Shift+Delete は常にもう一方。
        # 両方とも右クリックメニューからも実行できる。
        "ripple_delete": True,
        # 旧既定 (false) からの移行を 1 度だけ行うための記録 (resolve2 §9)。
        # 移行後にユーザーが false へ戻した場合、再び書き換えないようにする。
        "ripple_delete_migrated": False,
        # リップルで一緒に詰める対象 (resolve2 R8)。
        # "all" = 全トラック (字幕・オーバーレイも詰める / 既定)
        # "same" = 操作したトラックのみ (旧挙動。切り戻し用)
        # 音声トラックは値に関わらず対象外 (V1 からの導出で自動的に追従するため)。
        "ripple_sync_tracks": "all",
        "snap_enabled": True,
        # 再生ヘッドを編集点へ吸着させる (resolve2 R1)。Alt 押下中は一時無効。
        "snap_playhead": True,
        "snap_threshold_px": 8,
        "default_zoom_px_per_sec": 40,
        "zoom_min_px_per_sec": 2,
        "zoom_max_px_per_sec": 400,
        "ui": {
            "split_ratio": 0.55,               # 上(プレビュー):下(Timeline) の初期比
            "track_height_px": 56,
            "subtitle_track_height_px": 40,
            "header_width_px": 88,
            # テロップトラックのヘッダに出す色見本の大きさ (ver9 resolve13)
            "track_color_swatch_px": 12,
            "trim_handle_px": 6,
            "ruler_min_label_px": 60,
            "window_width": 1280,
            "window_height": 820,
            # Timeline 左下のズームボタン (－ ＋) の幅 (ver3 resolve4 E4)。
            # QSS の左右余白ぶん、記号が見切れない幅が要る。
            "zoom_button_width_px": 40,
            # クリップのアウトラインの太さ (ver3 resolve4 E5)。
            # 太さは矩形の内側へ描くため、クリップの占有幅は変わらない。
            "clip_outline_width_px": 2,
            "clip_outline_selected_width_px": 3,
            # アーカイブ用画面 (ver3 resolve5 §7)。採点グラフのドック配置と
            # クリップバーの寸法。dock_state は利用者が動かした結果の記憶。
            "archive_graph_dock_area": "top",       # "top"/"left"/"right"/"bottom"
            "archive_graph_dock_height_px": 220,
            "archive_clip_selector_width_px": 260,
            "archive_dock_state": "",
            # 閉じた状態を覚えていても採点グラフを出し直す (ver8 resolve2 §3-1)
            "archive_graph_dock_always_show": True,
            # 切り離した採点グラフが画面に出ていない / 画面外なら
            # ドック位置へ戻す (2026-10-23 の報告)。浮いた窓は復帰の口が無いため。
            "archive_graph_dock_redock_when_hidden": True,
            # Timeline 編集画面の大きさ・位置・モニターを覚える (ver8 resolve3 §3-1)。
            # window_geometry は画面の種別 ("clip"/"archive") ごとの控え。
            "remember_window_geometry": True,
            "window_geometry": {},
            # 分割位置の控え (種別 → "main"/"upper" / ver8 resolve4 §3-1)
            "splitter_state": {},
            # 復元した窓がこれ未満しか見えないときは主モニターへ戻す (§3-2)
            "window_min_visible_px": 120,
            # 字幕インスペクタの色見本ボタンの幅 (ver3 resolve6 §7)
            "subtitle_color_swatch_width_px": 28,
            # 字幕インスペクタの文字寄せボタン 1 つの幅 (ver9 resolve3 §R1)
            "subtitle_align_button_width_px": 56,
        },
        # Timeline 画面の取り扱い説明 (ver9 resolve19 §3.7)。
        # 下部ボタン列の「？」から説明画像を開く。
        "help": {
            # 「？」ボタンを出すか。false で機能ごと閉じる
            "enabled": True,
            # 説明画像。src/ からの相対パス (絶対パスも可)。この順に縦へ並ぶ。
            # 増やしたときは main_window.spec / main.spec の datas にも足す
            "images": ["t1.jpg", "t2.jpg"],
            # 「？」ボタンの幅 (記号 1 文字ぶん / ズームボタンと同じ考え方)
            "button_width_px": 32,
            # 説明の窓を開いたときの大きさ
            "window_width": 980,
            "window_height": 760,
            # 窓を縮められる下限
            "window_min_width_px": 480,
            "window_min_height_px": 360,
            # 画像をこれ未満には縮めない。下回る窓では横スクロールで見せる
            "image_min_width_px": 640,
            # 画像どうしの縦の間隔
            "image_spacing_px": 12,
            # 画像の左右・上下に取る余白
            "image_margin_px": 12,
        },
        "preview": {
            "backend": "pyav",                 # "pyav" (既定) | "ffmpeg" (強制フォールバック)
            # 字幕プレビューのメトリクス基準 (ver8 resolve8 §5)。
            # "libass" = 出力と同じ字の大きさ・行送り・字間 / "em" = 従来の Qt 近似
            "subtitle_metrics_mode": "libass",
            # プレビューでテロップのアニメーションを再現するか (ver12 resolve2 §8)。
            # false にすると「動き終わった状態」を静止表示する (退避口)。
            "subtitle_animation": True,
            # 字幕の縁と影の描き方 (ver9 resolve11 §3)。
            # "pen"   = 幅 2W のペンでストロークする (既定。パス演算をしない)
            # "union" = QPainterPath.united() で合併してから塗る (従来。長い
            #           テロップ 1 本で 1.7 秒かかるため、見比べたいときだけ)
            "subtitle_outline_mode": "pen",
            # 再生ヘッド移動から画面更新までの待ち (ms)。0 で即時 (ver8 resolve8 §9-4)
            "update_debounce_ms": 100,
            # 停止中プレビューの絵を何枚まで覚えておくか (ver9 resolve9 §5)。
            # 8 枚では Undo・やり直し・再生ヘッドの行き戻りでほぼ毎回取り直しになり、
            # 1 枚あたり実測 32〜44ms のデコードが走っていた。64 枚なら
            # 1920x1080 rgb24 で約 400MB に収まり、戻り先がほぼキャッシュへ当たる。
            "cache_frames": 64,
            "high_quality_button": True,       # 「高精度プレビュー」ボタンの表示
            "audio_enabled": True,             # 起動時のミュート状態 (false=ミュート)
            "audio_volume": 0.8,               # 0.0〜1.0
            "audio_chunk_sec": 30,             # 1 回に生成する音声チャンク長 (秒)
            "audio_prefetch_sec": 8,           # 残りがこれを切ったら次チャンクを先読み
            # 再生中の映像更新レート上限。プロキシ再生 (ver6 resolve3) では
            # この間引きを通らないため、近似描画のときだけ効く値である。
            "play_fps": 30,
            # 倍速再生 / 倍速逆再生 (ver3 resolve2 R10・R11)
            "playback_rate": 2.0,              # Q / E の倍率 (「倍速」= 2.0)
            "reverse_play_fps": 8,             # 倍速逆再生時の映像更新レート上限
            # トランスポートのボタン幅 (ver3 resolve4 E2)。
            # QSS の左右余白ぶん、記号が見切れない幅が要る。
            "transport_button_width_px": 40,       # ⏮ ▶ ⏭ 🔊 (1 記号)
            "transport_wide_button_width_px": 52,  # ◀◀ ▶▶ (2 記号ぶん広い)
            # 「高精度プレビュー」ボタンの右側の余白 (ver3 resolve4 E3)
            "transport_row_right_margin_px": 8,
            # ── 再生の応答改善 (ver3 resolve6 §7) ──────────────────
            # 直前に読んだ位置からこの秒数以内の前進なら seek せず読み進める。
            # 0 にすると常に seek する = 従来動作へ戻る。
            "sequential_decode_sec": 2.0,
            # 再生中だけ映像をこの幅へ縮小して取得する (0 = 原寸のまま)。
            # 停止・スクラブ中は原寸に戻るため、粗くなるのは再生中だけ。
            # 素材の幅がこれ以下なら縮小しない。出力動画の画質には影響しない。
            "playback_width": 960,
            # 再生中のフレーム間引き "none" | "nonref" | "bidir"
            "playback_skip_frame": "none",
            # PyAV が無い環境で、再生中だけ常駐 ffmpeg のパイプ読み出しを使う
            "frame_pipe_fallback": True,
            # 音声チャンクの作り方。"single_process"=断片ごとに -ss 入力を並べて
            # 1 回の ffmpeg で作る (既定) / "per_piece"=断片ごとに起動する従来方式
            "audio_build_mode": "single_process",
            # ▶ を押したとき最初に作る短いチャンクの長さ (秒)
            "audio_startup_chunk_sec": 6,
            # 保持しておくチャンクの本数 (少し戻して再生し直すときの作り直しを防ぐ)
            "audio_chunk_cache": 3,
            # プレビュー音声の品質 (編集用の確認音のため軽くしてある)。
            # 0 / 空文字なら ffmpeg セクションの値 (48000 / aac) を使う。
            "audio_sample_rate": 24000,
            "audio_channels": 1,
            "audio_codec": "pcm_s16le",
            # 画面を開いた直後に先頭の起動用チャンクを先読みする
            "audio_prefetch_on_open": True,
            # ── スクラブ (再生ヘッドドラッグ中の音声 / ver3 resolve7 §3-7・§5.13) ──
            # false で従来どおり完全に無音のドラッグに戻る
            "scrub_audio_enabled": True,
            # 1 粒の間隔 (ms)。短いほど追従が細かくなるが setPosition の回数が増える
            "scrub_interval_ms": 60,
            # 手元に音が無いときに作る短いチャンクの長さ (秒)
            "scrub_chunk_sec": 4.0,
            # 動きが止まってから黙るまでの時間 (ms)
            "scrub_hold_ms": 120,
            # これ未満の移動は「止まっている」とみなす (秒)
            "scrub_min_delta_sec": 0.01,
            # 通常再生に対する音量比 (スクラブ音は耳に付きやすいので下げられるようにする)
            "scrub_volume": 0.8,
            # "grain" = 等倍で粒を撒く (既定 / 音程が変わらず逆方向でも鳴る)
            # "match" = ドラッグ速度に再生レートを合わせる (音程が変わる / 環境依存)
            "scrub_rate_mode": "grain",
            # スクラブ中も再生中と同じ軽い取得 (縮小・前進デコード) を使う
            "scrub_low_quality_frames": True,
            # ── プレビューのプロキシ (ver6 resolve3 §5) ──────────────
            # 編集内容を当てた低解像度の動画を**事前に**作っておき、それを再生する。
            # 毎コマの合成を再生経路から外すことで、プレビューと出力の見え方を
            # 一致させたまま滑らかに動かす。"off" にすると従来の近似描画へ戻る。
            "proxy": {
                # "tile" = タイル差分レンダ / "off" = 従来の近似描画のみ
                #
                # 既定は "off" (ver8 resolve8 §24-7)。"tile" は再生中に
                # タイルの継ぎ目で setSource() が映像面を空にするため、
                # 4 秒ごとに画面が暗転してチカチカする。暗転は目に見える不具合で、
                # 一方の代償 (再生中の絵が出力と完全一致ではなくなる) は
                # §5-§7 のフォントメトリクス換算で字幕の大きさ・行送り・字間が
                # 揃ったぶん小さくなった。停止中は従来どおりタイルの絵を使う。
                "mode": "off",
                # 旧既定 ("tile") からの寄せを済ませたか (1 回きり / §24-8)。
                # 寄せたあとに利用者が "tile" へ戻した場合は二度と触らない。
                "blackout_migrated": False,
                # 本番キャンバスに対する比 (0.25〜1.0)。1080x1920 なら 0.5 で 540x960。
                # 画質ではなく「見え方の確認」が目的なので原寸は要らない。
                "scale": 0.5,
                # プロキシのエンコード。**画質を上げても一致度は上がらない**
                "preset": "ultrafast",
                "crf": 28,
                # 1 タイルの長さ (秒)。短いほど再レンダが速いが起動回数が増える
                "tile_sec": 4.0,
                # 再生ヘッドより前方を何タイル先に作っておくか
                "lookahead_tiles": 3,
                # 同時生成本数。ffmpeg は内部でスレッドを使うため増やしても
                # 速くならず、編集操作の応答を奪う。既定 1。
                "workers": 1,
                # 保持するタイル数。超えたら再生ヘッドから遠い順に捨てる
                "cache_tiles": 64,
                "audio_bitrate": "96k",
                # ルーラー下に「どこまで作れているか」のバーを出す
                "coverage_bar": True,
                # 未生成の区間で近似描画を下書きとして出す
                "draft_overlay": True,
            },
        },
        # キー割り当て (ver3 resolve2 §6)。空文字で無効。
        # S には何も割り当てないため項目自体を置かない。
        "shortcuts": {
            "split": "W",
            "ripple_trim_before": "A",
            "ripple_trim_after": "D",
            "play_pause": "Space",
            "play_fast_forward": "E",
            "play_fast_backward": "Q",
            "split_alt": "Ctrl+B",
            # 選択したテロップを 1 本へ結合する (docs/quality/resolve1.md §3.4 G4)
            "merge_subtitles": "Ctrl+M",
            "delete": "Delete",
            "delete_alternate": "Shift+Delete",
            # 選択中のノードを削除するだけ (後続を詰めない / ver3 resolve2 R12)
            "delete_plain": "Backspace",
            "undo": "Ctrl+Z",
            "redo": "Ctrl+Y",
            "redo_alt": "Ctrl+Shift+Z",
            "step_backward": "Left",
            "step_forward": "Right",
            "go_start": "Home",
            "go_end": "End",
            "zoom_in": "Ctrl++",
            "zoom_in_alt": "Ctrl+=",
            "zoom_out": "Ctrl+-",
            # プロジェクトの保存 (ver3 resolve7 §5.7)
            "save": "Ctrl+S",
            "save_as": "Ctrl+Shift+S",
            # ノードのコピー＆ペースト (ver3 resolve10 §7)。
            # 貼り付けは 1 種類だけ (Ctrl+Shift+V は割り当てない)。
            "copy": "Ctrl+C",
            "paste": "Ctrl+V",
            # 採点グラフの表示切替 (ver8 resolve2 §3-3)
            "toggle_score_graph": "G",
        },
        # 貼り付けの方針 (ver3 resolve10 §7)
        "paste": {
            # 右へずらす範囲
            #   "base_syncs_all" (既定) … V1 へ貼るときだけ全トラックを同量ずらす
            #                             (字幕が V1 と一緒に動く)。V2 以降・字幕へ
            #                             貼るときは干渉したトラックだけ
            #   "track"                … 常に干渉したトラックだけ
            #   "all"                  … 常に全トラック
            "ripple_scope": "base_syncs_all",
            # 貼り付け位置を跨ぐクリップの扱い ("split" = 分割 / "shift_whole" = 丸ごと移動)
            "insert_policy": "split",
            # アーカイブ用 V1 の archive_clip_index ("inherit" = 直前から引き継ぐ / "keep")
            "archive_index_policy": "inherit",
            # 貼り付け後に再生ヘッドを貼った範囲の終端へ送る (連続貼り付け用)
            "move_playhead_to_end": True,
            # 貼り付けたノードを選択状態にする
            "select_pasted": True,
        },
        "media": {
            "video_extensions": [".mp4", ".mov", ".avi", ".mkv", ".flv", ".wmv"],
            "image_extensions": [".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp"],
            # SE (効果音) として置ける音声ファイル (ver12 resolve1 §5)
            "audio_extensions": [".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg",
                                 ".opus", ".wma"],
            "default_image_duration_sec": 5.0,
            "max_video_tracks": 8,
        },
        # SE (効果音) トラック (ver12 resolve1 §15)
        # Timeline へ音声ファイルを D&D すると、ここで決めた規約で SE トラックへ載る。
        "sound_tracks": {
            # false で機能ごと従来どおり (行も出ず、D&D も受理しない)
            "enabled": True,
            # 最初から出しておく SE トラックの本数 (0 = 必要になってから作る)。
            # 落とす先が見えていないと D&D に気付けないため、既定で 1 本出す。
            "initial_tracks": 1,
            "track_id_prefix": "SE",
            "track_name_format": "SE {index}",
            "max_tracks": 4,
            "track_height_px": 44,
            # 置いた直後の音量 (dB)。0.0 = 素材のまま
            "default_gain_db": 0.0,
            # インスペクタのスライダの範囲と刻み (dB)
            "gain_min_db": -40.0,
            "gain_max_db": 12.0,
            "gain_step_db": 0.5,
            # 右クリック「音量」に並べる値 (dB)
            "gain_presets_db": [6.0, 3.0, 0.0, -3.0, -6.0],
            # amix の normalize。既定 false = SE を足しても本編の音量が下がらない
            "mix_normalize": False,
            # 1 回の ffmpeg へ渡す SE の本数の上限 (超える分は段階的に混ぜる)
            "max_mix_inputs": 32,
            # 縦プロジェクトを作るときに SE を引き継ぐか
            "carry_to_vertical": True,
        },
        "render": {
            # "black"=空白を黒+無音として出力 (既定) / "close"=空白を詰める
            "gap_policy": "black",
            "extract_mode": "seek",
            "concat_reencode": False,
            "overlay_enabled": True,           # false でオーバーレイ合成をスキップ (切り分け用)
            # 連結前の中間パートの音声コーデック (20260812 resolve3 §7)。
            # AAC のエンコーダ遅延 (1024 サンプル = 21.3ms) が部品ごとに尺へ乗り、
            # concat 連結で部品数ぶん累積してテロップがずれるため既定は非圧縮。
            # "aac" にすると従来動作へ戻る。
            "intermediate_audio_codec": "pcm_s16le",
            # 中間パートの容器。pcm_s16le は mp4 に格納できないため .mov を使う。
            "intermediate_container": ".mov",
            # 部品の尺をフレーム境界へタイル化する (絶対フレーム番号の差で決める)。
            # false にすると従来どおりモデルの秒をそのまま -t へ渡す。
            "frame_quantize": True,
            # 区間 1 件のクリップでベース映像の構築を省き、素材から直接焼き込む
            # (resolve3 R3b)。A/V 同期に関わるため既定は false (§13-5 の判断)。
            # 手元で確認できたら true にする。
            "direct_burn": False,
        },
    },
    "ffmpeg": {
        # 同梱 FFmpeg を PATH 非依存で参照する相対パス (error 20260708)。
        # 非凍結(開発)実行では ffmpeg_runner._resolve_exe が PATH の ffmpeg.exe を解決する。
        "executable": "ffmpeg/ffmpeg.exe",
        "ffprobe_executable": "ffmpeg/ffprobe.exe",
        "video_codec": "libx264",
        "audio_codec": "aac",
        "preset": "medium",
        "crf": 20,
        "output_width": 1920,
        "output_height": 1080,
        "output_fps": 60,
        "audio_sample_rate": 48000,
        # 最終出力の音声ビットレート (F11 / docs/quality/resolve1.md §4.3 F11)。
        # 従来は指定が無く FFmpeg の aac 既定 (ステレオで概ね 128kbps) になっていた。
        # 空文字にすると従来どおり指定しない。
        "audio_bitrate": "256k",
        # 出力キャンバスの決め方 (resolve3 R2)
        #   "source" : 素材等倍。拡大もフレーム複製もしない (推奨)。
        #              output_width/height/output_fps は**上限**として効く。
        #   "fixed"  : 従来どおり output_width/height/output_fps をそのまま使う
        "output_scale_mode": "source",
        # 素材 fps を丸める標準値の候補 (resolve3 R2)。
        # 非整数の fps (実測 28.8) をそのまま使うと CFR 化の前提が崩れるため、
        # 最も近い候補へ丸める。空リストにすると丸めずに素材値を使う。
        "output_fps_standards": [24, 25, 30, 50, 60],
        # 中間ファイル (連結前の部品) のエンコード設定 (resolve3 R3a)。
        # 中間物は直後に焼き込みで再エンコードされるため、最終出力と同じ preset は要らない。
        # 空文字のときは preset / crf をそのまま使う = 従来と完全に同一。
        "intermediate_preset": "",
        "intermediate_crf": "",
        # FFmpeg が無進捗のまま何秒経ったら打ち切るか (0 以下で監視しない)。
        # ffmpeg_runner.get_progress_timeout_sec が読む。既定を 0 にすると
        # 固まった FFmpeg をいつまでも待つため、配布と同じ 600 秒を既定とする。
        "progress_timeout_sec": 600,
        # 設定画面の「画質と速度」3 択 (resolve3 R11)。
        #   "speed" / "standard" / "quality" は保存時に preset/crf 等へ展開する。
        #   "custom" は展開せず現在値を保つ (setting.json を手で書いた値を壊さない)。
        # 新規インストールも含めて既定は "custom"。v1.8.9 までの配布物が
        # ずっと "custom" だったため、それを正として揃えてある (2026-12-27)。
        "quality_profile": "custom",
        # ハードウェア (GPU) エンコードの使い方 (ver16 resolve §4)。
        #   "auto" : 最初の書き出しの前に 1 回だけ判定し、使えるなら使う (既定 / Q5)
        #   "off"  : 判定もせず、従来どおり video_codec (libx264) で書き出す
        #   その他 : "h264_qsv" のようにエンコーダ名を直接指定する (切り分け用)
        "hardware_encode": "auto",
        # GPU を使う範囲 (切り戻し用 / ver16 resolve §3.3)。
        #   "all" : 中間ファイルも最終出力も GPU (既定 / Q3)
        #   "intermediate_only" / "final_only" で片方だけに絞れる
        "hardware_scope": "all",
        # 判定の結果。**アプリが書く値で、手で書くものではない** (ver16 resolve §2.3)。
        # 指紋が変わる (GPU・ドライバ・FFmpeg・アプリの更新) と測り直す。
        "hardware_probe": {
            "fingerprint": "",
            "encoder": "",            # "" = CPU で書き出す
            "checked_at": "",
            "failures": 0,            # 実ジョブでの失敗回数 (2 回で CPU 固定 / §5)
            # 「PC性能判定」で速さまで測ったか (ver16 resolve2 §6)。
            # 書き出しの直前に走る自動判定は可否しか見ないため false のままになり、
            # 設定画面には「速さはまだ測っていません」と出る (resolve2 §3.1)。
            "measured": False,
            # 実効の所要 (ms / 初期化を差し引いた値 / resolve2 §1.2)。
            # **画面には出さない** (Q2)。ログと、後から環境を調べるために残す。
            "gpu_ms": 0,
            "cpu_ms": 0,              # 打ち切られたときは打ち切った時点の値
        },
        # 「PC性能判定」で速さを測るときの条件 (ver16 resolve2 §1.3 / Q7)。
        # 2026-12-27 の実測で決めた値。素材は testsrc2 を直接流し、出力は捨てる
        # (ディスクを汚さない)。尺を縮めるとプロセス初期化の割合が増えて精度が落ち、
        # 伸ばすと判定の待ち時間が延びる。
        "hardware_measure": {
            "size": "1920x1080",      # 出力設定と揃える
            "rate": 60,
            "duration_sec": 10,       # 判定全体で 6〜7 秒に収まる尺
            "timeout_sec": 180,       # 1 本あたりの打ち切り (固まる環境向けの安全弁)
        },
        # エンコーダごとの品質指定 (ver16 resolve §3.1)。
        # -crf は libx264 専用のため、ハードウェアでは別のオプション名へ読み替える。
        #   quality              : 最終出力の品質値
        #   intermediate_quality : 中間ファイルの品質値。中間 → 焼き込みで 2 回エンコード
        #                          されるため、**最終より締めて**世代損失を抑える (§3.3)
        #   extra                : レート制御など、常に付ける追加オプション
        "hardware_quality": {
            "h264_qsv": {
                "quality_opt": "-global_quality",
                "quality": 20,
                "intermediate_quality": 18,
                "preset": "medium",
                "extra": [],
            },
            "h264_nvenc": {
                "quality_opt": "-cq",
                "quality": 23,
                "intermediate_quality": 20,
                "preset": "p4",
                "extra": ["-rc", "vbr"],
            },
            # AMD は検証機が無いため画質を安全側 (高め) に取る (ver16 Q6)
            "h264_amf": {
                "quality_opt": "-qp_i",
                "quality": 22,
                "intermediate_quality": 20,
                "preset": "",
                "extra": ["-rc", "cqp"],
            },
        },
    },
    # 縦動画(YouTube Shorts / TikTok)対応 (request14 / resolve14)
    # 縦検出時のみ有効。フォント/改行/配置/余白は横(subtitle)設定を上書きする。
    "vertical": {
        "enabled": True,
        "output_width": 1080,
        "output_height": 1920,
        "font_size": 90,
        "min_line_length": 10,
        "max_line_length": 15,
        "alignment": 5,
        "margin_l": 40,
        "margin_r": 40,
        "margin_v": 320,
        # コメント役割の縦用上書き (ver3 resolve11 §7.2)。
        # アイコンは 100x100 (ver3 resolve14 で 2 倍 / 50→100)。
        # 左余白 = 40 + 100 + 50 = 190 とし、横と同じくアイコン左端 40px に揃える。
        # 位置は左余白から逆算されるため、大きさと左余白は必ず対で直すこと。
        "comment_alignment": 4,
        "comment_margin_l": 190,
        "comment_margin_r": 40,
        "comment_margin_v": 320,
        "comment_icon_size_px": 100,
        "comment_icon_gap_px": 50,
        # 横動画から作る縦プロジェクトの切り抜き (ver5 resolve9 §7)。
        # 枠そのものはダイアログで決めるため、ここには出さない値だけを置く。
        "crop": {
            # 「全体」で余った上下の埋め方 ("blur" = ソースをぼかして敷く / "black" = 黒)
            "background": "blur",
            # 背景ぼかしの強さ (boxblur の 半径:回数)
            "blur_radius": 20,
            "blur_power": 2,
            # 枠をこれ以上拡大させない上限 (1.0 = 拡大させない)。
            # 分割の下枠は 1080/911 ≒ 1.19 倍が下限のため、1.2 未満にはできない。
            "max_scale": 2.0,
            # 生成するプロジェクト名の接尾辞
            "project_suffix": "_vertical",
            # 選んだクリップ間の空白を詰めるか
            "close_gaps": True,
            # アーカイブ切り抜きから縦プロジェクトを作るとき、素材を元 VOD へ
            # 張り替えるために「切り出しの先頭 (キーフレーム)」を探す幅 (秒)。
            # Twitch の VOD は 2 秒間隔のため既定で十分に広い (ver5 resolve10 §5.2)。
            # media_mode="rebase" のときだけ使う。
            "keyframe_window_sec": 30.0,
            # 縦プロジェクトが素材をどう持つか (ver9 resolve14)。
            #   "copy"   = プロジェクトの隣へ複製して自己完結させる (既定)。
            #              元 VOD を手放したあとでも作れ、作ったものも開き続けられる。
            #   "rebase" = 元 VOD 1 本へ張り替える (従来)。容量は使わないが元 VOD が要る。
            "media_mode": "copy",
            # 素材を複製するか。false なら今のパスを指したままにする
            # (容量を使わない代わりに、素材が消えると開けなくなる)。
            "keep_media": True,
            # テロップトラックの構成 (本数・名前・ヘッダーで決めた色・有効) を
            # 縦プロジェクトへ引き継ぐか (ver9 resolve15)。
            # false で v1.7.1 以前と同じく S1 の 1 本へ潰す。
            "carry_subtitle_tracks": True,
            # 切り抜きの枠を全ての素材へ当てるか (ver9 resolve16)。
            #   True  = 素材 ID が違っても当てる (アーカイブ切り抜きから作った縦
            #           プロジェクトは、セクションごとに素材を持つため既定で必要)。
            #           寸法が違う素材へは、枠の縦横比を保ったまま換算して当てる。
            #   False = 枠を決めた素材だけに当てる (v1.7.1 以前と同じ。他の素材は
            #           従来の正規化で上下に黒帯が入る)。
            "apply_to_all_media": True,
        },
    },
    "logging": {
        "log_dir": "logs",
        "level": "INFO",
    },
    # アーカイブ切り抜き (request17 / flow17)。R1: 方式A中核採点(音量/無音/コメント)
    # → TOP5 → 切り抜き+字幕焼き込み。Twitch取得・任意スコアラ・方式Bは後続リリース。
    "archive": {
        "enabled": True,
        "download": {
            # R3: ローカル指定に加え Twitch VOD を twitch-dl で自動取得できる (flow17 R3)。
            "downloader": "local",       # "local" | "twitch-dl" (UI の入力ソース選択で切替)
            "twitch_dl_path": "twitch-dl",  # twitch-dl CLI (同梱 or PATH。ffmpeg と同方式で解決)
            # 希望する取得画質。"source"=無変換(chunked)。VOD によっては存在しない
            # (トランスコードのみの VOD がある / error 20260810)。
            "vod_format": "source",
            # 希望画質が無いとき、利用できる最高画質へ自動で落とす (error 20260810)
            "vod_quality_fallback": True,
            "chat_source": "twitch-dl",  # コメントは twitch-dl chat json に一本化
            # 取得データの置き場 (ver17 resolve §2.1)。
            # 相対なら %LOCALAPPDATA%\Stretheus 基準、絶対ならそのまま
            # (config.resolve_work_dir)。設定画面「アーカイブ」タブから変更できる。
            "work_dir": "archive_work",
            # 直前の置き場 (絶対パス / ver17 resolve §2.2)。
            # 中身を移さずに置き場だけ変えたときに、旧フォルダを見失わないために覚える。
            # 回収できた / 利用者が「残す」と決めたら空に戻す。
            "work_dir_previous": "",
            # 取得物 (vod_*.mp4 / chat_*.json) の保持日数 (0 = 無期限 / 既定)。
            # 取得物は 1 本で 10〜25 GB になり、従来は一度も消えなかったため
            # システムドライブを数十 GB 占有していた (docs/error/fromUser/resolve.md §3-3)。
            #
            # ただし**既定では自動削除しない**。利用者が時間をかけて取得した素材であり、
            # 「画面を開いただけで消えた」が最も損害の大きい失敗だからである
            # (実装中に開発端末で 45 GB を自動削除してしまった事故による / §6-6)。
            # 回収は画面の「取得データを削除」(確認あり・ゴミ箱行き) を主な手段とし、
            # 日数での自動削除はこの値を 1 以上にした利用者だけに働かせる。
            "keep_source_days": 0,
            # 取得に失敗したとき、断片 (.ts) のキャッシュを残すか (resolve.md §6-3-2)。
            # 既定 false = 消す。true にすると再試行は速いが、失敗のたびに
            # VOD 1 本ぶんのキャッシュが積み上がる。
            "keep_cache_on_error": False,
            # 取得した元 VOD を残し続けるか (docs/error/fromUser/resolve.md §6-6)。
            #
            # 既定 false = プロジェクトが自己完結した時点でゴミ箱へ送る。
            # true にすると残すため「セクション追加」(採点で選ばれなかった区間を
            # 後から足す) が使い続けられるが、1 本 10〜25 GB を抱えることになる。
            "keep_vod": False,
            # 旧版が残した取得データの回収を尋ねたか (resolve.md §6-6-6)。
            # 一度答えてもらったら true にし、毎回の起動で尋ねないようにする。
            "legacy_cache_checked": False,
        },
        # Twitch ログイン (OAuth インプリシットフロー / resolve17 §4.3.0)。
        # client_id は dev.twitch.tv で登録したアプリの値を設定する (Client-Secret は不要)。
        # リダイレクトURL には http://localhost:<redirect_port> を登録すること。
        "auth": {
            "client_id": "mcu1dwig8t6bmv87xp6s08y2s757r5",           # OAuth 用 Client-ID (未設定ならログイン不可)
            "client_secret": "",       # 未使用 (インプリシットフローでは不要。後方互換で保持)
            "redirect_port": 3737,     # ローカル redirect 受信ポート
            "owner_only": True,        # 自分が所有する VOD のみ許可 (resolve17 §8-1)
        },
        "scoring": {
            "method": "A",
            "top_n": 10,          # 切り抜き候補の上限件数 (TOP10)
            # 方式A: 3分窓/45秒スライド。5分窓ではスコープが広すぎて別トークテーマを
            # 巻き込むため、より狭い窓に変更 (window_sec/slide_sec=180/45)。
            "window_sec": 180,          # 方式A: 3分窓
            "slide_sec": 45,            # 方式A: 45秒スライド (= セル幅)
            "clip_pad_sec": 0,          # 採用区間の前後パディング
            # 候補を集めるときの余裕 (docs/AiEditor/resolve3.md §9)。
            # 目標素材尺 = ai.plan の最長 min_sec ÷ 残存率 × これ。
            # 構成 (③') が「選ぶ」余地を残すため 1.0 より大きくする。
            "target_headroom": 2.0,
            # 目標素材尺の決め方 (ver17 resolve1 §4.5 / §9)。
            #   "remaining" : 利用者が名指しした区間を引いた**残り枠**で決める (既定)
            #   "absolute"  : 従来どおり完成尺の下限をそのまま割り戻す (切り戻し)
            "target_mode": "remaining",
            "loud_percentile": 0.8,     # 大声セル判定 (max_db の上位分位)
            "silence_ratio_threshold": 0.6,  # 無音セル判定 (無音率がこれ以上)
            # 特徴抽出の方式 (resolve3 R5)
            #   "single_pass" : 全長 1 パス (silencedetect + astats) で抽出する。
            #                   実測 259.5 秒 → 13.2 秒。結果は書き出しへも引き継ぐ。
            #   "per_cell"    : セルごとに volumedetect を呼ぶ (従来 / 切り戻し)
            "feature_mode": "single_pass",
            # 素材の地図で候補を散らす (C1-2 / ver18 resolve1 §5.2)。
            # 点の高い順に積むだけでは静かな本編が丸ごと落ちるため、
            # 候補が 1 つも立っていない区間へ 1 本ずつ足す。費用 0。
            # enabled=false で従来と完全に同じ候補になる
            "coverage": {
                "enabled": True,
                "kinds": ["match"],
                "min_segment_sec": 180,
                "max_ratio": 0.3,
                "max_total_sec": 1200,
            },
            "method_a": {
                "weights": {"emotion": 0.55, "comment": 0.45},
                # R1 は音声のみのため loud/long_silence を使用 (他はML必要=後続)
                "emotion_points": {
                    "big_laugh": 15, "loud": 10, "surprise": 8,
                    "cry": 15, "anger": 12, "long_silence": -8,
                },
                "comment": {
                    "w_point_per_char": 1, "rate_spike_bonus": 10,
                    # 笑いエモートを数える (docs/quality/resolve1.md §2.3 F4)。
                    # comment_source は emotes を正規化して持っているのに
                    # 採点では使っていなかった。大小の違いは無視して突き合わせる。
                    "laugh_emotes": ["LUL", "KEKW", "OMEGALUL", "Pog", "PogChamp", "4Head"],
                    "emote_point": 1,
                    # 日本語配信の笑い表現 (F4)。ｗ と同じ重みで数える。
                    "laugh_words": ["草", "笑", "くさ"],
                    "laugh_word_point": 1,
                },
                # コメントを取得できなかったときに重みを 0..100 へ正規化する (F4)。
                # 従来は comment=0 のまま total = emotion * 0.55 となり、
                # ローカル入力では満点が 55 点になって採点グラフが読めなかった。
                "normalize_weights": True,
            },
        },
        # ストリームマーカー (ver3 resolve16)。Twitch VOD に打たれたマーカーの
        # 前後を「必ず残すセクション」にする。採点式そのものには影響しない
        # (採点結果と合流させ、重なりは既存のマージ規約で 1 つに統合する)。
        # 取得には Twitch ログインの user:read:broadcast スコープが要るため、
        # 旧バージョンでログイン済みの場合は再ログインが必要 (resolve16 §3-5)。
        "markers": {
            "enabled": True,            # false でマーカーを取得も反映もしない
            "before_sec": 120,          # マーカー位置の前に必ず含める秒数 (要望: 2分)
            "after_sec": 120,           # マーカー位置の後に必ず含める秒数 (要望: 2分)
        },
        # 配信カテゴリー (Twitch の game) → ジャンルの対応表 (ver15 resolve1 §4)。
        # ゲームは毎月増えるため利用者が足せる所に置く。既定の中身は
        # archive/config.py が持ち、ここから参照して**出どころを 1 か所にする**。
        "category": copy.deepcopy(_archive_config.DEFAULT_CATEGORY),
        # ジャンルごとの「必ず残す区間」(ver15 resolve1 §5)。
        # 点イベントは前後 10 秒・リアクションと交戦は前後 60 秒 (利用者の指示 2026-12-03)。
        # 保護区間へは**無音カットを掛けない** (protect_silence_cut)。
        "keep_rules": copy.deepcopy(_archive_config.DEFAULT_KEEP_RULES),
        # 切り抜き出力ファイル名の接頭辞 (flow17 R1)
        "output": {
            "clip_prefix": "archive",
        },
        # セクション追加 (ver3 resolve13)。Timeline 編集画面から元動画の区間を
        # 指定してセクションを足す。採点方式には影響しない。
        "section_add": {
            "enabled": True,            # false で「セクション追加...」ボタンを出さない
            # 追加ダイアログの既定尺 (秒)。未指定なら scoring.window_sec を使う
            "default_length_sec": 180,
            "min_length_sec": 1.0,      # これより短い区間は追加させない
            "merge_on_overlap": True,   # 既存セクションと重なったら 1 つへ統合する
            # 何を「使用中」とみなすか (ver5 resolve6 §3.4)
            #   "used"     = Timeline に実際に載っている区間だけ (既定)
            #   "declared" = セクション作成時に宣言した区間 (従来の挙動)
            "occupied_by": "used",
            # 使用中の区間どうしの隙間がこの秒数以内なら 1 つに繋ぐ。
            # 無音カットの細かい穴で追加区間が刻まれすぎるのを防ぐ。
            "used_gap_merge_sec": 10.0,
            # 1 回の追加で用意する区間の上限 (超える指定は断る)
            "max_ranges": 20,
            # 元 VOD を手放したあとの「区間だけ取り直し」(ver9 resolve5)
            #
            # 元 VOD は既定 (download.keep_vod=false) でプロジェクトが自己完結した
            # 時点でゴミ箱へ送るため、これが無いと「後から区間を足す」ことが
            # できなくなる。要る区間だけを twitch-dl で取るので、
            # 3 分のセクションでも数十 MB で済む (元 VOD は 10〜25GB)。
            "refetch": {
                "enabled": True,        # false で元 VOD が無いときは追加させない
                # 取得範囲へ足す余裕 (秒)。取得はセグメント単位 (約 12 秒) のため
                # 実質は保険だが、イントロカードの素 (intro_card.buffer_sec 秒手前)
                # も要るため、実効値は buffer_sec と比べて大きいほうを使う。
                "pad_sec": 3.0,
                # 1 分あたりに見込む取得量 (MB)。空き容量の確認にだけ使う。
                # 実測は 1080p で約 17MB/分のため、既定は余裕を見た値。
                "min_free_mb_per_min": 60,
                # 記録された画質が使えないとき、別の画質へ落として取得してよいか。
                # 既定 false = 落とさない (画質が変わると既存素材と寸法が割れる)。
                "allow_quality_fallback": False,
                # 取得したセグメントの連結方法 (error 20261118)。
                # "auto" = 形式で判断 (MPEG-TS は concat / fMP4 はプレイリスト経由)。
                # Twitch 側が変わったときの退避用に "concat" / "playlist" も受ける。
                # 利用者が触る値ではないため設定画面には出さない。
                "segment_join": "auto",
            },
        },
        # クリップ処理 (request18): 各クリップを現行クリップ用と同じ工程に通す。
        # 書き出し時間の目安 (resolve3 R13)。
        # 機械によって 2 倍以上変わるためハードコードせず設定で持つ。
        # 既定値はフェーズ 1 適用後の実機 (resolve2.md) の実測から算出:
        #   (42+2+73+29+7.5+949+390+402+12) / 1800 ≒ 1.06 秒/秒
        "estimate": {
            "sec_per_content_sec": 1.06,  # 尺 1 秒あたりの所要秒数
            "fixed_sec": 60,              # 尺に依存しない固定費 (解析・結合など)
            "sec_per_clip": 8,            # クリップ 1 本あたりの固定費
        },
        "clip_pipeline": {
            "silence_cut": True,       # 各クリップで無音カットを行う
            "subtitle_review": True,   # 各クリップでテロップ編集画面を出す
            "volume_dialog": False,    # 音量/カット閾値ダイアログは出さない
            # カット閾値をどの範囲で決めるか (docs/quality/resolve1.md §2.3 F7)
            #   "per_clip" : クリップごとに測り直す (従来)。クリップ間で揃わない
            #   "vod"      : VOD 全体で 1 回測り、全クリップへ同じ閾値を使う (推奨)
            #   "saved"    : volume_analysis.last_cut_db を固定で使う
            "cut_db_scope": "vod",
            # ラウドネス正規化をどの範囲で行うか (§4.3 F9)
            #   "per_clip" : クリップごとに -14 LUFS へ揃える (従来)。山場が潰れる
            #   "vod"      : VOD 全体で 1 回測ったゲインを全クリップへ適用する (推奨)
            # 1 本にまとめて出力する運用では "vod" が正しい (Q3)。
            "loudness_scope": "vod",
        },
        # 結合 (request18): TOP5 を結合して 1 本にし、OP/ED を1回だけ付ける。
        "combine": {
            "enabled": True,
            "opening_ending": True,    # 結合1本に OP/ED を付ける (実体は general フラグ+素材有無)
            "keep_individual": False,  # 個別クリップも残すか (既定: 残さない)
            "combined_suffix": "combined",
            # true で最終結合を従来どおり全体再エンコードする (resolve3 R1 の切り戻し)。
            # 既定 false では部品の規格が揃っていればストリームコピーで繋ぐ。
            "reencode": False,
        },
        # テーマ・イントロカード (resolve19): 字幕一覧画面でテーマを入力した
        # クリップにのみ発火。開始前 buffer_sec を復元しブラー+黒帯+中央テーマを重ね、
        # 本編全長には左上へ小さくテーマを焼く。未入力クリップは現行どおり。
        "intro_card": {
            "enabled": True,            # 機能全体のスイッチ (false でテーマ欄も出さない)
            # 本編に掛けた正規化ゲインをイントロへも適用する (docs/quality/resolve1.md §4.3 F8)。
            # イントロは元 VOD から直接切り出すため従来は正規化を通らず、
            # 本編 (-14 LUFS) より数 dB 大きいまま流れていた。
            "match_body_level": True,
            "buffer_sec": 3.0,          # 開始前に戻すバッファ秒数 (当初の要望 1.5 → 実運用で 3.0)
            "blur_sigma": 18,           # 画面全体ブラーの強さ (gblur sigma)
            "margin_top_px": 300,       # 黒帯の上余白 (要望: 300)
            "margin_bottom_px": 300,    # 黒帯の下余白 (要望: 300)
            "box_color": "black",       # 黒色要素の色
            "box_opacity": 1.0,         # 黒色要素の不透明度 (1.0=完全不透明)
            "title_font_family": "Arial Black",    # 中央テーマのフォント (空=subtitle.font_family)
            "title_font_size": 112,     # 中央テーマの文字サイズ (1080p 目安)
            "title_color": "#FFFFFF",   # 中央テーマの文字色
            "tag_font_family": "",      # 左上タグのフォント (空=subtitle.font_family)
            "tag_font_size": 60,        # 左上タグの文字サイズ
            "tag_color": "#FFFFFF",     # 左上タグの文字色
            "tag_bg_opacity": 0.8,     # 左上タグ背景の不透明度 (可読性用・0で無効)
            "tag_margin_l": 40,         # 左上タグの左マージン
            "tag_margin_v": 20,         # 左上タグの上マージン
            "mute_intro": False,        # イントロ 1.5 秒の音声を無音化するか
        },
    },
    # 配信者が読み上げたチャットをコメント枠の候補にする
    # (R4 / docs/request/ver14/resolve1.md §4)。
    # subtitle の下に置かず独立させている: 入力がチャット (アーカイブ固有) であり、
    # subtitle は通常の 1 本編集でも読まれるブロックのため。
    # UI には出さず setting.json で管理する。
    "comment_match": {
        # "mark"  : 候補の印だけ付ける (既定)。利用者が確定してコメント枠へ移す
        # "apply" : 本文をチャット原文へ差し替えてコメント役割で置く
        # "off"   : 何もしない (従来と完全に同一)
        "mode": "mark",
        # 候補とみなす一致度 (チャット本文のうち何割がテロップに現れたか)。
        # 実測 56 本 × 94 件では 0.60 で候補 8 本・明らかな誤検出 0 件
        # (誤検出は 0.50 以下に出る / §4.2)。
        "min_ratio": 0.60,
        # apply で本文を差し替えるときの類似度 (誤検出が致命的なので別値)
        "apply_min_ratio": 0.85,
        # 比較キーの最低文字数。短い相づち ("あ" など) を候補にしない
        "min_chars": 8,
        # チャットの時刻が発話の何秒前までなら読み上げとみなすか
        "window_before_sec": 180,
        # チャットの時刻が発話の何秒後までなら読み上げとみなすか
        "window_after_sec": 20,
    },
    # DaVinci Resolve プロジェクトファイル出力 (resolve20 §6)
    # 字幕一覧画面 (クリップ用) と結果画面 (アーカイブ用) の出力ボタンから使用する。
    # UI には項目を出さず setting.json で管理する (追加のみ・既存キーは不変)。
    "export": {
        "resolve": {
            "enabled": True,               # 出力ボタンの表示 (false でボタン非表示)
            "format": "fcpxml",            # "fcpxml" のみ実装 ("edl_srt"/"otio" は将来拡張)
            "fcpxml_version": "1.9",       # 生成する FCPXML のスキーマ版
            "event_name": "Stretheus",     # FCPXML の event 名
            "title_effect_uid": "",        # Text+ 用 effect UID (空= Basic Title 相当)
            "clip_edit_points": "context",  # クリップ用の編集点取得 ("context"=保持値)
            "include_intro_card": True,    # テーマ/タグ文字を出力に含めるか
            "clip_prefix": "clip",         # クリップ用出力の接頭辞 (空文字で接頭辞なし)
            # Timeline 経路のクリップ配置 (resolve5 §19-4)
            # "preserve"=Timeline 上の位置をそのまま出力 (空きは gap)
            # "pack"=先頭から詰める (従来。先頭の余白ぶん字幕がずれる)
            "timeline_layout": "preserve",
            "title": {                     # 位置変換の係数 (ハードコード回避)
                "coord_space": "normalized",  # "normalized" | "pixel"
                "origin": "center",           # Resolve 座標の原点
            },
            "subtitle": {                  # 字幕の出力方式 (resolve21 §6)
                "mode": "caption",         # "caption"=字幕トラック / "title"=Text+ / "both"
                "caption_format": "ITT",   # caption の書式 ("ITT" のみ実装)
                "language": "ja",          # caption ロールの言語コード
                "srt_sidecar": True,       # SRT サイドカーを併せて出力する
                # 先頭 0 秒へ空白字幕を 1 件足す (resolve5 §19-2c)。
                # 取り込み側が先頭の空きを詰める場合の保険のため既定 OFF。
                "lead_anchor": False,
                "lead_anchor_text": "　",  # アンカーの本文 (全角空白)
            },
        },
    },
    # Stretheus API の接続先 (StretheusAPI resolve2 §6.2)。
    # Client ID / RedirectUri / scope はここに持たない。API の
    # GET /api/auth/twitch/authorize-params から取得する (§2.4)。
    #
    # 本番 (https://stretheusapi.azurewebsites.net) は未デプロイのため dev を指す。
    # 本番へデプロイする際にここを戻す (ver5 resolve §9-5 / docs/HowToRelease.md)。
    # Stretheus API の接続先。既定は空で、src/services/config.py の
    # _DEFAULT_BASE_URL (現運用の環境) へ倒れる。接続先の出どころをそこ 1 箇所へ
    # 集めるため、ここにも配布 setting.json にも URL を書かない (sec2 N1)。
    # 別の環境を指したいときは環境変数 STRETHEUS_API_BASE_URL を使う。
    "api": {
        "base_url": "",
        "timeout_sec": 15,
    },
    # 透かしの見え方 (ver5 resolve §7)。
    # 利用者が無効化できないよう、設定画面には出さない (R10)。
    # 大きさ・余白はキャンバス幅に対する比率で指定する。
    # 横 1920 と縦 1080 で同じ見え方にするため (R8)。
    "watermark": {
        # 2026-09-15 に実出力のサンプルを見て決定 (ver5 resolve §9-2)。
        # 横 1920 → 幅 480px / 縦 1080 → 幅 270px。
        "scale_ratio": 0.25,            # 透かしの幅 / キャンバス幅
        "opacity": 0.75,                # 0.0〜1.0
        "position": "bottom_right",     # bottom_right | bottom_left | top_right | top_left
        "margin_ratio": 0.02,           # 余白 / キャンバス幅
    },
    # ポイント制のクライアント側の挙動 (ver5 resolve §7)。設定画面には出さない。
    "points": {
        # オフライン時にサブスク判定を信用する時間 (ver5 resolve §3.3)。
        # sec2 N2 で 72 → 24 へ短縮した (オフライン救済はローカルの値を信じる
        # 仕組みのため、長いほど悪用の窓が広がる)。
        "subscription_cache_hours": 24,
        # 残高インジケータの更新間隔 (秒)
        "balance_refresh_sec": 300,
        # サブスク導線 (設定画面のアカウントタブ) で開く URL。
        # 配信者ごとに違うため既定は空にし、空のあいだはボタンを出さない。
        "subscribe_url": "",
    },
    # サブスクリプション (Stripe) のクライアント側の挙動 (ver6 resolve §5)。設定画面には出さない。
    #
    # 【重要】ここに無いセクションは _merge_with_defaults が落とすため、
    #   setting.json 側にだけ書いても load_settings → save_settings で消える
    #   (ver6 resolve2 §1.4 / §5.1)。価格はサーバーから配るのでここには置かない。
    #   入れ子は作らない (欠落キー補完 _fill_*_nested_defaults を増やさないため)。
    "billing": {
        # GET /api/billing/config の再取得間隔 (秒)
        "config_cache_sec": 3600,
        # 支払いの反映待ちのポーリング間隔 (秒)
        "activation_poll_sec": 3,
        # 支払いの反映待ちの上限 (秒)
        "activation_timeout_sec": 180,
    },
    # クライアント側ログ送信 (request1 / resolve1 §10)。設定画面には出さない。
    #
    # 【重要】入れ子は作らない (_merge_with_defaults が入れ子の欠落キーを
    #   補完しないため)。上限値は queue_limit_* で平らに持つ。
    #
    # send_errors の既定は false。例外メッセージのマスク (resolve1 §8) は
    # 実装済みだが、収集項目をプライバシーポリシーへ明記するまで送らない
    # (resolve1 §12 P3 / §13 Q5)。
    "telemetry": {
        "enabled": True,
        "send_errors": False,
        "send_analytics": True,
        # 起動時 (残高取得の後) に送る / 出力が終わって操作可能に戻ったら送る
        "flush_on_startup": True,
        "flush_after_export": True,
        # 1 回の送信で投げるリクエスト数の上限。受信系のレート制限は 120 本/分。
        "max_requests_per_flush": 92,
        # 1 件ごとに空ける間隔 (ミリ秒)。回線と CPU を利用者へ譲るため。
        "request_interval_ms": 200,
        # 送信後 / 恒久的失敗の保持日数
        "sent_retention_days": 7,
        "error_retention_days": 30,
        # 送信待ちに溜めてよい件数 (溢れたら古いものから捨てる)
        "queue_limit_errors": 500,
        "queue_limit_events": 5000,
        "queue_limit_default": 1000,
    },
    # トラッキングぼかし (ver5 resolve8 §7)。
    # 既定は無効。有効にしたときだけ追従・マスク生成・焼き込みが走る (R14)。
    # 設定画面に出すのは「使うかどうか」と見え方だけで、モデルやしきい値は出さない。
    "blur": {
        # 機能の有効化。false のとき追従もボタン表示も一切行わない
        "enabled": True,
        # ぼかしの編集 UI (Timeline 編集画面の「ぼかし...」ボタンと右クリックの項目) を
        # 出すか。false でも enabled が true なら焼き込みはそのまま走る。
        # 「まだ利用者に触らせない」ために既定は false とし、設定画面にも出さない。
        # 触らせるときは setting.json で true にする (blur.enabled も true が必要)。
        "ui_enabled": False,
        # プレビューへ「ぼかしを外した所」の目印を出す
        "preview_marker": True,
        # Timeline 編集画面のプレビューで、停止中に実際のぼかしを反映する (ver5 resolve4 §5.8)。
        # 再生中は速度のため目印のままにする。
        "preview_blur": True,
        # ── モデル (設定画面には出さない)。
        # ver5 resolve8 では検出は**囲みを追う助け**でしかない。無くても相関だけで追う。
        "model": {
            "detector": "models/yolox_tiny.onnx",   # src/ からの相対パス。Apache-2.0
            "detector_format": "yolox",             # 出力の解釈方法 (差し替えの切り替え点)
            "detector_input": 416,                  # 入力の一辺 (px)。YOLOX-Tiny は 416
            "detector_pad_value": 114,              # letterbox の余白色 (YOLOX の既定)
            "detector_score": 0.2,                  # 採用する最低スコア (追従用に低め)
            "detector_nms": 0.5,                    # NMS の IoU しきい値
            "providers": ["CPUExecutionProvider"],  # onnxruntime の実行プロバイダ
        },
        # ── 囲みの追従 (ver5 resolve8 §3.4)。設定画面に出すのは sample_fps だけ
        "track": {
            "sample_fps": 10.0,       # 1 秒あたり何枚を追うか (間は補間する)
            "auto_start": True,       # 囲んだ直後に自動で追う
            "search_ratio": 1.0,      # 前の位置の周りを枠の何倍ぶん広げて探すか
            "min_iou": 0.3,           # 検出枠を同じ相手とみなす重なり
            # 検出できない時刻に位置を補う相関の合格ライン (PSR)。
            # 人物のまわりの小さな範囲では動きで下がりやすいため低くしてある
            "match_psr": 8.0,
            "hold_sec": 1.0,          # 分からない状態を我慢する秒数 (超えたら見失った扱い)
        },
        # ── ぼかしの見え方。大きさはキャンバス幅に対する比率で決める (watermark と同じ方針)
        "render": {
            "mode": "gaussian",       # gaussian | pixelate
            "strength": 50,           # 1〜100。sigma = キャンバス幅 x 0.00025 x strength
            # 囲みの塗り方: rect (囲んだとおり) | rounded (角丸) | ellipse (楕円)
            "shape": "rect",
            "margin_ratio": 0.0,      # 囲みを広げる量 (囲みの大きさは利用者が決めるため既定 0)
            "feather_ratio": 0.006,   # 境界をなじませる量 (キャンバス幅比)
            "mask_scale": 0.25,       # マスクを作る解像度 (キャンバスに対する比)
        },
        # ── ぼかしの画面 (ver5 resolve8 §5.10)
        "editor": {
            # 開いたときの表示: "blur" = 実際のぼかし / "keep" = ボカさない範囲 (緑) / "none" = 枠だけ
            "preview_mode": "blur",
            # 画像・動画・字幕のオーバーレイを重ねる (ver5 resolve4 §5.7.2)
            "show_overlays": True,
            "step_frames": 10,        # Shift + ← → で送るコマ数
            "frame_cache": 32,        # コマ送りのために保持するフレーム枚数
            "handle_px": 10,          # 大きさを変えるハンドルの当たり判定 (画面 px)
            "min_size_ratio": 0.01,   # 囲みの最小の大きさ (キャンバス幅比)
            "name_max_len": 32,       # 指定に付けられる名前の最大文字数
        },
    },
    # AI Clip Studio (docs/AiEditor/resolve1.md §16)。設定画面には出さない。
    #
    # 【重要】鍵はここに入れない (§6.1 / §6.5)。入るのはパスと希望モデル名だけで、
    #   Anthropic の API キーはサーバー (StretheusAPI) だけが持つ。
    #
    # 入れ子があるため、欠落キーの補完は src/ai/config.py が行う
    # (_merge_with_defaults はセクション単位の浅いマージで入れ子を見ない。
    #  既存の archive セクションと同じ作法)。
    # 既定値の出どころはここ 1 か所で、src/ai/config.py の DEFAULT_AI は
    # 「単体で動かしたときの保険」として同じ値を持つ (tests/test_ai_config.py が一致を見る)。
    "ai": {
        # 実装が揃うまで既定オフ。false のとき ai/ は import されない。
        "enabled": False,
        # true は開発用の直接呼び出し (§6.5)。配布では使わない。
        "direct_mode": False,
        # Stretheus API 側のパス。接続先は api.base_url を共有する (出どころを 2 つにしない)。
        "endpoint": {
            "complete": "/api/ai/complete",
            "count": "/api/ai/count",
            "config": "/api/ai/config",
            # 同期で終わらなかった処理の受け取り口 (A2 / StretheusAPI resolve1.md §10)
            "jobs": "/api/ai/jobs",
        },
        # 希望として送る。最終決定はサーバー (§6.1)。
        "models": {
            "scene_scan": "claude-sonnet-5-5",
            "scene_eval": "claude-sonnet-5-5",
            "plan": "claude-opus-5-5",
            "review": "claude-sonnet-5-5",
            "review_critic": "claude-opus-5-5",
            "profile": "claude-sonnet-5-5",
            "classify": "claude-haiku-5-5",
            # 映像イベント検出 (ver15 resolve1 §6.3)
            "event_scan": "claude-sonnet-5-5",
            # 利用者の指示の判定 (ver16 resolve1 §4.2)
            "request": "claude-sonnet-5-5",
        },
        # 深さ (low/medium/high)。モデルの既定に任せない (§6.3)。
        "effort": {
            "scene_scan": "medium",
            "scene_eval": "medium",
            "plan": "high",
            "review": "medium",
            "profile": "medium",
            "classify": "low",
            "event_scan": "medium",
            "request": "low",
        },
        "max_output_tokens": 8192,
        "timeout_sec": 180,
        "retry": {"max_attempts": 3, "backoff_sec": 2.0},
        # 202 で受理された処理を待つ上限 (秒) とポーリング間隔の下限 (ミリ秒)。
        # サーバー側のジョブの上限は 600 秒であり、それに余裕を足した値とする。
        "jobs": {"wait_sec": 900, "poll_min_ms": 1000},
        "consent": {"accepted_version": 0},
        "privacy": {"include_comment_user": False, "include_transcript": True},
        "candidates": {
            "top_n": 30, "allow_overlap": False, "min_score": 0,
            "window_sec": 0, "transcribe_pad_sec": 15.0,
        },
        "transcribe": {"speaker_filter": True, "reuse_existing": True},
        # 回答 Q4: 一旦 OFF。実測してから既定を決める (§22 T2)。
        "sweep": {"enabled": False, "chunk_sec": 600},
        "scene_eval": {
            # 候補の再採点 (②')。2026-11-26 に利用者の指示で流れへ戻した
            # (docs/AiEditor/resolve3.md §0-4)。一度切った経緯は
            # docs/error/20261125c/resolve.md §2.6 にある。
            "enabled": True,
            "batch_size": 8, "max_reason_chars": 120, "base_score_weight": 0.2,
            "weights": {
                "long": {"funny": 0.30, "surprise": 0.15, "first_time_clarity": 0.15,
                         "excitement": 0.20, "shorts_fit": 0.0, "long_fit": 0.20,
                         "standalone": 0.0, "context_dependency": -0.10},
                "shorts": {"funny": 0.30, "surprise": 0.20, "first_time_clarity": 0.15,
                           "excitement": 0.10, "shorts_fit": 0.25, "long_fit": 0.0,
                           "standalone": 0.20, "context_dependency": -0.20},
            },
        },
        "plan": {
            # 回答 Q6: TikTok を有効にする
            "targets": ["youtube_long", "youtube_shorts", "tiktok"],
            # min_sec / max_sec は**出力尺** (無音カット後の完成尺)
            # (docs/AiEditor/resolve3.md §9)。840 = 14 分は利用者の指示 (2026-11-26)。
            "youtube_long": {"min_sec": 840, "max_sec": 1200, "max_scenes": 12},
            "youtube_shorts": {"min_sec": 15, "max_sec": 60, "max_scenes": 5},
            "tiktok": {"min_sec": 15, "max_sec": 60, "max_scenes": 5},
            "subtitle_mode": "key",
            # AI のテロップを既存の Timeline へ置くときの決まり
            # (docs/error/20261125c/resolve.md §1.4)
            "subtitle": {
                "reuse_min_ratio": 0.6,
                "piece_gap_tolerance_sec": 0.05,
                "min_display_sec": 0.4,
                "max_chars_per_sec": 20,
            },
            # 回答 Q11: 構成案は 1 案
            "variants": 1,
            "allow_reuse_scene": True,
            # 保護区間を覆う側へシーンを広げるか (V16)。
            # **既定 false** = 広げない (docs/error/20261204/resolve.md R1)。
            "cover_protect": False,
            # 同じ区間になったシーンの畳み込み (V17 / 同 R2)
            "dedupe": {"enabled": True, "min_sec": 120, "eps_sec": 0.05,
                       "overlap_ratio": 0.5},
            # シーン単位の「無音カットしない」(A1 / ver18 resolve1 §2)。
            # 利用者が「カットせず残して」と言った場面を構成が印として返し、
            # 保護区間へ合流させて silence_cutter まで運ぶ。
            "no_cut": {
                "enabled": True,        # false = 従来どおり (印を無視する)
                "by_plan": True,        # false = 指示由来だけを no_cut にする
                "max_total_sec": 0,     # 0 = その出力先の max_sec を上限に使う
            },
            # 下限未達を機械が候補から埋める (C3-2 / ver18 resolve1 §7.2)
            "fill_min_sec": True,
        },
        # 回答 Q9: SE プリセットの既定は空 (登録まで適用しない)
        "sounds": {"enabled": True, "presets": {}},
        "review": {
            # 利用者の要望で有効 (docs/error/20261125c/resolve.md §2.6)
            "enabled": True,
            "roles": {"director": True, "critic": True, "viewer": True,
                      "platform": True, "qa": False},
            "max_rounds": 2, "max_issues_per_round": 5, "min_severity": "major",
        },
        # 回答 Q5: 映像を見せてよい
        "vision": {
            "enabled": True, "frames_per_scene": 1, "max_frames": 12,
            "max_edge_px": 768, "points": ["peak", "head"],
        },
        # 採点のスイープ用フレーム抽出 (docs/AiEditor/resolve2.md §11)
        "scan": {
            "enabled": True, "frame_interval_sec": 30, "frame_edge_px": 512,
            "max_frames": 400, "fast_decode": True,
            "chunk_sec": 480, "images_per_request": 16, "max_calls": 16,
            "min_moment_sec": 15, "max_moment_sec": 120, "max_title_chars": 30,
            # 採点モード (docs/AiEditor/resolve3.md §3.5)。
            #   ai_only … 窓の total を AI の点だけで置き換える
            #   blend   … 方式 A と AI の点を ai_weight で混ぜる
            #   machine … 方式 A のまま (従来の挙動)
            "scoring_mode": "ai_only",
            # ai_only を使うのに必要な山の件数 (C1-1 / ver18 resolve1 §5.1)。
            # これを下回る実行では blend へ縮退させ、機械の点を捨てない。
            # 0 = 縮退しない (ver17 と同じ挙動)
            "min_moments_for_ai_only": 3,
            # blend のときに採点へ混ぜる比率。0 なら従来どおり混ぜない。
            # 0.5 は利用者の指示 (2026-11-26 / docs/AiEditor/resolve3.md §4)
            "ai_weight": 0.5,
            "weights": {
                "long": {"hook": 0.25, "payoff": 0.25, "emotion_delta": 0.20,
                         "surprise": 0.10, "clarity": 0.10, "shareability": 0.10,
                         "drop_risk": -0.20},
                "shorts": {"hook": 0.35, "payoff": 0.20, "emotion_delta": 0.25,
                           "surprise": 0.15, "clarity": 0.05, "shareability": 0.10,
                           "drop_risk": -0.25},
            },
            # 素材の地図 (ver17 resolve1 §3)。同じ応答へ同梱するので費用は増えない。
            # 場面の名指し (「予選を残して」) を秒へ結び付けるために使う。
            "map": {"enabled": True, "max_segments": 40, "min_segment_sec": 60},
        },
        # 利用者が実行前に入力した指示 (ver16 resolve1 §8)。
        # 実行ボタンの直後に 1 枚のダイアログを出し、入力された文を**その 1 回の実行**
        # だけに効かせる (恒久保存を選んだ設定変更だけ setting.json へ残る)。
        # 空で OK / Esc で閉じた実行は従来と完全に同一。
        "request": {
            "enabled": True,
            "max_chars": 400,            # 超えた状態で OK を押すとエラー (回答 Q5)
            "max_rules": 5,              # 文の指示 (形 A) として受け取る件数
            "max_rejects": 3,            # 拒否が続いたら指示なしで続ける
            "max_reason_chars": 60,
            "allow_settings": True,      # 設定変更の提案 (形 C) を受けるか
            "allow_persist": True,       # 「次回以降も」を出すか
            "persist_default": False,    # そのチェックの初期状態 (既定は外す)
            "allow_keep_override": True,  # 保護規則の上書き (形 B) を受けるか
            "on_error": "ignore",        # 判定に失敗したとき (ignore / stop)
            # 区間の名指し (形 D / ver17 resolve1 §9)。
            # enabled = false で ver16 と完全に同じ動きへ戻る
            "spans": {
                "enabled": True,
                "max_spans": 8,
                "ask_ai": True,              # 当たらない語を AI へ 1 回聞く
                "confirm": True,             # 見つからない / 尺超過の確認
                "on_not_found": "ask",       # ask / ignore / stop
                "max_fixed_ratio": 0.8,      # 全長に対する fixed の上限
                "apply_to": ["youtube_long"],
                "protect_silence_cut": True,  # fixed へ無音カットを掛けない
                "aliases": {
                    "予選": ["qualifying", "qualify", "q1", "q2", "q3"],
                    "決勝": ["race", "final", "feature race"],
                    "スプリント": ["sprint"],
                    "フリー走行": ["practice", "free practice", "fp1", "fp2",
                               "fp3"],
                },
                # 場面の**状態**を表す語 → 地図の kind (A3 / ver18 resolve1 §4.1)。
                # 「予選」は見出しに当たるが「運転シーン」は当たらないため、
                # 見出しで外れたときに引く表を持つ。{} で従来どおり missing へ
                "state_words": {
                    "match": ["運転", "走行", "走って", "コクピット", "車載",
                              "プレイ中", "試合中", "レース中", "操作して"],
                    "talk": ["雑談", "トーク", "振り返り"],
                    "menu": ["メニュー", "待機", "準備中"],
                    "replay": ["リプレイ", "観戦"],
                },
            },
        },
        # 映像イベント検出 (ver15 resolve1 §6.3)。
        # 採点スイープ (scan) の 30 秒間隔フレームでは「キルした瞬間」
        # 「クラッシュした瞬間」が原理的に写らないため、**音のリアクション (D1) を
        # アンカーに、その前後だけ密に**見る。全長を 2 秒間隔で送ると 200 回以上の
        # 呼び出しになり cost の上限を超える。
        # 2026-12-03 の利用者の指示により既定 ON (止めるときは enabled=false)。
        "event_scan": {
            "enabled": True,
            "frame_interval_sec": 2,     # アンカー周りのフレーム間隔
            "anchor_span_sec": 12,       # アンカーの前後に見る秒数
            "max_anchors": 14,           # 密に見るアンカーの数 (点の高い順)
            "images_per_request": 16,    # 1 回の呼び出しへ送る画像の枚数
            "max_calls": 12,             # 1 本あたりの呼び出し上限
            "min_confidence": 0.6,       # これ未満の出来事は捨てる
            "frame_edge_px": 512,        # 送る画像の長辺
            "fast_decode": True,
            "max_reason_chars": 60,
        },
        # 回答 Q9: レビュー PDF
        "report": {
            "enabled": True, "format": "pdf", "auto_open": False,
            "font": "", "include_frames": True, "name_suffix": "_review",
        },
        # 1 プロジェクトで使う量の上限。0 で無制限。
        # サーバー側も日次・プロジェクト単位で独立に強制する (申告は信用されない)。
        "cost": {"max_calls_per_project": 60, "max_input_tokens_per_project": 300000,
                 "confirm_over_points": 0},
        "budget": {
            "max_input_tokens": 60000, "chars_per_token": 2.0, "cell_pad_sec": 60,
            "curve_window_span": 2, "max_comments_per_cell": 20,
            "merge_transcript_gap_sec": 1.0,
            # 文字起こしを結合する上限 (docs/error/20261125c/resolve.md §2.2)。
            # 0 で無制限。既定はテロップ 1 本ぶん (20 文字 x 2 行) の粒度に揃える
            "merge_transcript_max_sec": 6.0,
            "merge_transcript_max_chars": 40,
            # 共通前置きをキャッシュへ乗せる (§6.4)
            "cache_prefix": True,
        },
        # 回答 Q7: 既定で学習し、保持は半年
        "learning": {
            "enabled": True, "upload": False, "operation_log": False,
            "min_evidence": 10, "match_tolerance_sec": 0.3,
            "keep_days": 180, "exclude": [],
        },
        "profile": {"active": {"youtube_long": "", "youtube_shorts": "", "tiktok": ""}},
        "debug": {"dump_payloads": False},
    },
    # 画面の見た目 (ガラスモーフィズム / resolve3 §6)。
    # 既定の実体は src/gui/theme.py が持つ (デザイントークンの唯一の出どころ)。
    # ui.theme = "system" で従来の Qt 既定へ完全に戻せる。
    "ui": copy.deepcopy(DEFAULT_UI_SETTINGS),
    # 初回起動チュートリアル (ver15 resolve §2 / §8)。
    # 進行状態 (state) もここに持つ。別ファイルを作らないのは、設定の出どころを
    # 増やさないため (インストーラは更新時に setting.json を退避・復元する)。
    # state の書き込みは src/gui/tutorial/state.py に閉じ、ファイルを読み直して
    # この節だけ差し替える (他の画面の保存で巻き戻らないように / resolve §2.4)。
    "tutorial": {
        "enabled": True,              # false で機能ごと無効 (自動起動も設定タブも出さない)
        "auto_start": True,           # 初回の自動起動
        "version": 1,                 # 章立ての版 (上げると「新しい章がある」判定に使える)
        "manual_url": "",             # 取説の URL。空ならリンクを出さない (ver15 Q13)
        "state": {
            "wizard_done": False,     # ウィザードを最後まで見たか
            "skipped": False,         # スキップで降りたか (真のあいだ自動では出さない)
            "done_chapters": [],      # 完了した章 ID
            "pending_chapters": [],   # 予約した章 ID (その画面が開いたら出す)
            "seen_version": 0,        # 最後に見た version
        },
        # 章ごとの ON/OFF (配布後に困った章だけ切れるようにする)
        "chapters": {
            "clip": True,
            "archive": True,
            "settings": True,
            "timeline": True,
            "archive_timeline": True,
        },
        # コーチマーク (本物の画面を暗転し、説明する部品だけ穴を空ける)
        "overlay": {
            "dim_opacity": 0.55,          # 穴の外側の暗転の濃さ
            "hole_padding_px": 8,         # 対象の矩形へ足す余白
            "hole_radius_px": 10,         # 穴の角丸
            "bubble_width_px": 360,       # 吹き出しの幅
            "bubble_margin_px": 16,       # 吹き出しと穴・窓枠との間隔
            "follow_interval_ms": 200,    # 対象の位置を測り直す間隔
            "target_wait_ms": 2000,       # これから開く画面を待てる時間 (§5.3)
            "advance_keys": ["Return", "Enter", "Right"],
            "skip_key": "Escape",
        },
        # 初回ウィザード
        "wizard": {
            "width_px": 720,
            "height_px": 520,
            "login_timeout_sec": 180,
            # 保存先が空のときに候補として見せる相対パス (利用者の動画フォルダ基準)
            "suggest_project_subdir": "Stretheus/projects",
        },
    },
}

# スタイル定数
TITLE_FONT_SIZE = 14
# 注意書きラベルの文字サイズ (旧 font-size:11px 直書きの置き換え / resolve3 §5.3)
FONT_NOTE_POINT_SIZE = 8
# 項目名ラベルの最小幅 (長い文言は自動で広がるため最小値のみ指定)
COLUMN_LABEL_WIDTH = 100
# 入力欄の最小幅 (横幅全体を支配するため小さめに設定して画面を縮小する)
INPUT_FIELD_MIN_WIDTH = 160
# カラー欄の最小幅 (ver3 resolve4 §5.6-1)。役割別の 3 色を横 1 行へ並べるため、
# INPUT_FIELD_MIN_WIDTH より狭くする。書式が違うと必要幅も違うためグループごとに持つ。
COLOR_FIELD_MIN_WIDTH = 104          # HTML #RRGGBB (7 文字 / 実測 102px)
# 余白 (左/右/下) の欄の最小幅。数値 3 桁が入ればよい。
# INPUT_FIELD_MIN_WIDTH を使うと 3 つで 480px を超え、字幕タブの左の組だけが
# 右の組の倍の幅になってしまう。
MARGIN_FIELD_MIN_WIDTH = 56
OUTLINE_COLOR_FIELD_MIN_WIDTH = 140  # ASS &HAABBGGRR (10 文字 / 実測 138px)
# 役割別カラーの並び順と表示名 (テロップ/アウトラインで共通)
COLOR_ROLE_LABELS = ("配信者", "サブ", "コメント")


# setting.json を読み込み JSON(dict) を返す。読めない/壊れている場合は None。
# UTF-8(BOM許容) を最優先し、失敗時は CP932 で回復を試みる
# (旧インストーラが ANSI 保存した破損ファイルの救済 / error 20260707)。
def _read_settings_file():
    for enc in ("utf-8-sig", "cp932"):
        try:
            with open(SETTINGS_FILE, "r", encoding=enc) as f:
                content = f.read().strip()
        except (OSError, UnicodeDecodeError):
            continue
        if not content:
            return None
        try:
            return json.loads(content)
        except json.JSONDecodeError:
            continue
    return None


# 設定ファイルを読み込む(空またはエラーの場合はデフォルトを返す)
# persist_new_keys=True の場合、新バージョンで増えた新規キーを補完した結果を
# 一度だけ setting.json へ書き戻す (request_autoupdate.md §8.2)。
# 既存値は _merge_with_defaults がユーザー値優先で保持するため上書きにはならない。
def load_settings(persist_new_keys=True):
    if not os.path.exists(SETTINGS_FILE):
        return DEFAULT_SETTINGS.copy()

    data = _read_settings_file()
    if data is None:
        return DEFAULT_SETTINGS.copy()

    merged = _merge_with_defaults(data)
    # 旧版から引き継いだレガシー値を現行既定へ正規化する (error 20260709)
    migrated = _normalize_legacy_values(merged)
    # 新規キーが増えた or レガシー値を修正したら 一度だけ永続化する
    if persist_new_keys and (migrated or _has_new_keys(data, merged)):
        try:
            save_settings(merged)
        except OSError:
            pass  # 保存失敗しても実行は継続 (メモリ上は補完済み)
    return merged


# 既知のレガシー FFmpeg 実行ファイル値 (20260708 の既定変更前の裸名)。
# 小文字で比較する。
_LEGACY_FFMPEG_EXE_VALUES = {"ffmpeg", "ffmpeg.exe", "ffprobe", "ffprobe.exe"}


# 旧バージョンから引き継いだレガシー設定値を現行の既定値へ正規化する (error 20260709)。
# 変更があれば True を返す。
# 背景: 20260708 の修正で ffmpeg.executable / ffprobe_executable の既定を裸名 "ffmpeg"/"ffprobe"
#   から同梱相対パス "ffmpeg/ffmpeg.exe"/"ffmpeg/ffprobe.exe" へ変更した。しかしアップデート時は
#   インストーラが旧 setting.json を復元し、_merge_with_defaults は既存値を温存するため、裸名の
#   まま残り凍結配布物の同梱 FFmpeg を解決できず「FFmpeg 実行ファイルが見つかりません: ffmpeg」
#   となる。既知のレガシー値に限って既定へ置換し、次回起動で自己修復させる。
def _normalize_legacy_values(merged):
    changed = False
    ffmpeg = merged.get("ffmpeg")
    if isinstance(ffmpeg, dict):
        for key in ("executable", "ffprobe_executable"):
            value = ffmpeg.get(key)
            if isinstance(value, str) and value.strip().lower() in _LEGACY_FFMPEG_EXE_VALUES:
                default = DEFAULT_SETTINGS["ffmpeg"][key]
                if value != default:
                    ffmpeg[key] = default
                    changed = True
    if _migrate_comment_label(merged):
        changed = True
    if _migrate_comment_icon_size(merged):
        changed = True
    if _fill_twitch_client_id(merged):
        changed = True
    if _fill_timeline_nested_defaults(merged):
        changed = True
    if _fill_subtitle_nested_defaults(merged):
        changed = True
    if _fill_ui_nested_defaults(merged):
        changed = True
    if _fill_blur_nested_defaults(merged):
        changed = True
    if _fill_archive_nested_defaults(merged):
        changed = True
    if _fill_tutorial_nested_defaults(merged):
        changed = True
    if _fill_ffmpeg_nested_defaults(merged):
        changed = True
    if _migrate_ripple_delete(merged):
        changed = True
    if _migrate_preview_proxy_mode(merged):
        changed = True
    if _migrate_volume_metric(merged):
        changed = True
    if _migrate_api_base_url(merged):
        changed = True
    if _migrate_subscription_cache_hours(merged):
        changed = True
    if _migrate_runtime_canvas(merged):
        changed = True
    return changed


# 保存されてしまった出力キャンバスの解決値を保存値へ戻す (ver11 resolve2 R3)。
#
# v1.8.3 以前は、編集画面が解決済みの設定コピーをそのまま保存していたため、
# 「その 1 本のために解決した寸法」が setting.json に残る
# (実測: 縦素材 1 本で output_width=606 / output_height=1080 が焼き付き、
#  1920x1080 の VOD が 606x340 で書き出されるようになった)。
# 保存されないはずの output_reference_height が在ること自体がその印なので、
# 起動時に 1 度だけ直して保存する。正常な設定には触れない。
def _migrate_runtime_canvas(merged):
    return output_profile.restore_runtime_canvas(merged.get("ffmpeg"))


# オフライン救済の窓を旧既定 (72 時間) から現行既定へ詰める (sec2 N2)。
#
# 更新インストールでは旧 setting.json が復元され、_merge_with_defaults は既存値を
# 温存するため、既定を縮めただけでは**既にインストールしている利用者に効かない**
# (接続先と同じ構図 / _MANAGED_API_BASE_URLS)。
# 旧既定そのものの値だけを現行既定へ寄せ、利用者が自分で変えた値は尊重する。
_LEGACY_SUBSCRIPTION_CACHE_HOURS = 72


def _migrate_subscription_cache_hours(merged):
    points = merged.get("points")
    if not isinstance(points, dict):
        return False
    value = points.get("subscription_cache_hours")
    # bool は int の仲間なので弾く (True が 1 として通らないようにする)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if value != _LEGACY_SUBSCRIPTION_CACHE_HOURS:
        return False
    points["subscription_cache_hours"] = DEFAULT_SETTINGS["points"]["subscription_cache_hours"]
    return True


# 過去に既定として配った接続先を空へ寄せ、以後は既定へ追従させる (sec2 N1)。
#
# 背景: 接続先は長らく setting.json・DEFAULT_SETTINGS・ここの 3 か所で決まっており、
#   1 か所だけ直しても向き先が変わらなかった
#   (StretheusPlan/plan.md §7.8.4「最も見落としやすい」)。
#   現在は services/config.py の _DEFAULT_BASE_URL 1 箇所へ集約したが、
#   **利用者の端末に保存済みの値だけは残る**。更新インストールではインストーラが
#   旧 setting.json を復元し、_merge_with_defaults は既存値を温存するためである。
#
#   そこで「アプリが既定として配ったことのある URL」が保存されていたら空へ戻し、
#   config.py の既定に従わせる。これで**次に接続先を変えるときは config.py の
#   1 行を直すだけ**で既存の利用者にも行き渡る。
#
#   接続先を切り替えるときは、切り替え前の URL をここへ足すこと。
#   利用者が独自の接続先を入れている場合は尊重する (上書きしない)。
_MANAGED_API_BASE_URLS = (
    "https://stretheusapi-dev.azurewebsites.net",
)


def _migrate_api_base_url(merged):
    api = merged.get("api")
    if not isinstance(api, dict):
        return False
    value = api.get("base_url")
    if not isinstance(value, str) or not value.strip():
        return False
    if value.strip().rstrip("/").lower() not in _MANAGED_API_BASE_URLS:
        return False
    api["base_url"] = ""
    return True


# コメント役割の先頭ラベル「コメント：」を撤去する (ver3 resolve11 C3 / §8-1)
# 背景: ラベルはアイコン表示へ置き換えたため既定を空文字にしたが、_merge_with_defaults は
#   既存のユーザー値を温存するため、旧 setting.json では「コメント：」が残り続ける。
#   FFmpeg 実行ファイルのレガシー正規化と同じ扱いで、既知の旧既定値のときだけ空へ寄せる。
#   利用者が独自の文言を入れている場合は上書きしない (その文言は尊重する)。
_LEGACY_COMMENT_LABELS = ("コメント：", "コメント:")


def _migrate_comment_label(merged):
    subtitle = merged.get("subtitle")
    if not isinstance(subtitle, dict):
        return False
    value = subtitle.get("comment_label")
    if not isinstance(value, str) or value.strip() not in _LEGACY_COMMENT_LABELS:
        return False
    subtitle["comment_label"] = ""
    _logger.info("コメント役割の先頭ラベルを撤去しました (アイコン表示へ置き換え)")
    return True


# コメントアイコンの拡大 (ver3 resolve14)。
# 背景: アイコンが小さいという要望で既定を横 1.5 倍 / 縦 2 倍にしたが、
#   _merge_with_defaults は既存のユーザー値を温存するため、旧 setting.json では
#   小さいままになる。_migrate_comment_label と同じ扱いで、既知の旧既定値のときだけ寄せる。
# 【重要】comment_icon_size_px と comment_margin_l は対で意味を持つ
#   (左余白 = 40 + アイコン + 間隔 / resolve14 §2.3)。アイコンの位置は
#   x = comment_margin_l - gap - size で逆算されるため、片方だけ寄せると
#   アイコンが画面端へはみ出す。2 つとも旧既定のときだけ 2 つまとめて動かす。
_LEGACY_COMMENT_ICON = {
    "subtitle": {"comment_icon_size_px": 100, "comment_margin_l": 190},
    "vertical": {"comment_icon_size_px": 50, "comment_margin_l": 140},
}


def _migrate_comment_icon_size(merged):
    changed = False
    for section, legacy in _LEGACY_COMMENT_ICON.items():
        target = merged.get(section)
        if not isinstance(target, dict):
            continue
        # 1 つでも独自の値なら触らない (利用者の調整を尊重する)
        if any(target.get(key) != value for key, value in legacy.items()):
            continue
        for key in legacy:
            target[key] = DEFAULT_SETTINGS[section][key]
        changed = True
    if changed:
        _logger.info("コメントアイコンを拡大しました (横 1.5 倍 / 縦 2 倍)")
    return changed


# 空のままの Twitch Client-ID を既定 (アプリが配布する公開値) で補う (error 20260820)
# 背景: Client-ID は長らく配布 setting.json にしか無かった。更新インストールでは
#   インストーラが旧 setting.json を復元し、_merge_with_defaults はキーが在れば
#   既存値 (空文字) を温存するため、新しい既定が永久に届かず
#   「Twitch の Client-ID が未設定です」となる。FFmpeg のレガシー値と同じ扱いで、
#   空のときだけ既定へ寄せて次回起動で自己修復させる。
#   利用者が自前の Client-ID を入れている場合は空ではないため上書きしない。
def _fill_twitch_client_id(merged):
    archive = merged.get("archive")
    if not isinstance(archive, dict):
        return False
    auth = archive.get("auth")
    if not isinstance(auth, dict):
        return False
    default = DEFAULT_SETTINGS["archive"]["auth"]["client_id"]
    if not default:
        return False
    if str(auth.get("client_id", "") or "").strip():
        return False
    auth["client_id"] = default
    _logger.info("Twitch の Client-ID が未設定のため既定値を設定しました")
    return True


# timeline セクションの入れ子 (ui / preview / media / render / shortcuts …) について、
# 欠落キーを既定で補完する (ver3 resolve2 §6)。
# _merge_with_defaults はセクション単位の浅いマージのため、入れ子辞書はユーザー値で
# まるごと置き換わり、新バージョンで増えたキーが setting.json へ現れない。
# ショートカットのように「利用者が編集する前提」の項目が見えないままになると困るため、
# timeline セクションに限って 1 段深く補完する。既存値は上書きしない。
def _fill_timeline_nested_defaults(merged):
    return _fill_nested_defaults(merged, "timeline")


# subtitle セクションの入れ子 (animation / line_align …) も補完する
# (ver12 resolve2 §11)。アニメーションの動き量は設定画面に出さず
# setting.json で調整する前提のため、増えたキーがファイル上に現れる必要がある。
def _fill_subtitle_nested_defaults(merged):
    return _fill_nested_defaults(merged, "subtitle")


# ui セクションの入れ子 (glass / background) についても欠落キーを既定で補完する
# (ver3 resolve3 §6)。ガラスの不透明度や背景色は利用者が setting.json で
# 調整する前提のため、新バージョンで増えたキーがファイル上に現れる必要がある。
def _fill_ui_nested_defaults(merged):
    return _fill_nested_defaults(merged, "ui")


# blur セクションの入れ子 (model / track / render / editor) も補完する
# (ver5 resolve8 §7)。モデルのパスやしきい値は設定画面に出さず setting.json で
# 調整する前提のため、新バージョンで増えたキーがファイル上に現れる必要がある。
def _fill_blur_nested_defaults(merged):
    return _fill_nested_defaults(merged, "blur")


# archive セクションの入れ子 (download / scoring / clip_pipeline …) も補完する
# (docs/error/fromUser/resolve.md §6-5)。取得物の保持日数のように
# 設定画面に出さず setting.json で調整する項目があるため、
# 新バージョンで増えたキーがファイル上に現れる必要がある。
def _fill_archive_nested_defaults(merged):
    return _fill_nested_defaults(merged, "archive")


# tutorial セクションの入れ子 (state / chapters / overlay / wizard) も補完する
# (ver15 resolve §2.3)。進行状態 (state) がこの入れ子にあるため、
# ここを補完しないと**章が増えても古い setting.json には現れない**。
def _fill_tutorial_nested_defaults(merged):
    return _fill_nested_defaults(merged, "tutorial")


# ffmpeg セクションの入れ子 (hardware_probe / hardware_quality) も補完する
# (ver16 resolve §4)。ここを補完しないと、更新で入った既存利用者の setting.json に
# GPU 関連のキーがまったく現れない (ver15 の tutorial.state と同じ落とし穴)。
def _fill_ffmpeg_nested_defaults(merged):
    return _fill_nested_defaults(merged, "ffmpeg")


# 指定セクションの入れ子辞書について、欠落キーを既定で再帰的に補完する。
# _merge_with_defaults はセクション単位の浅いマージのため、入れ子辞書はユーザー値で
# まるごと置き換わり、新バージョンで増えたキーが setting.json へ現れない。
# 既存値は上書きしない。変更があれば True を返す。
def _fill_nested_defaults(merged, section):
    current = merged.get(section)
    defaults = DEFAULT_SETTINGS.get(section, {})
    if not isinstance(current, dict):
        return False
    return _fill_dict_defaults(current, defaults)


# 辞書へ既定値を再帰的に流し込む (既存値は温存する)
def _fill_dict_defaults(current, defaults):
    changed = False
    for key, default_value in defaults.items():
        if not isinstance(default_value, dict):
            continue
        value = current.get(key)
        if not isinstance(value, dict):
            continue
        for sub_key, sub_default in default_value.items():
            if sub_key not in value:
                value[sub_key] = copy.deepcopy(sub_default)
                changed = True
        if _fill_dict_defaults(value, default_value):
            changed = True
    return changed


# Delete キーの既定をリップル削除へ寄せる 1 回きりの移行 (ver3 resolve2 §9 / 回答 Q5)
# 背景: ripple_delete は旧既定 false で既に setting.json へ書き込まれているため、
#   DEFAULT_SETTINGS を true にしただけでは既存ユーザーの動作が変わらない。
#   ここで 1 度だけ true へ寄せる。移行済みフラグを持たせることで、移行後に
#   ユーザーが意図して false へ戻した場合に再び書き換えることはしない。
def _migrate_ripple_delete(merged):
    timeline = merged.get("timeline")
    if not isinstance(timeline, dict):
        return False
    if timeline.get("ripple_delete_migrated"):
        return False
    timeline["ripple_delete_migrated"] = True
    if timeline.get("ripple_delete") is False:
        timeline["ripple_delete"] = True
    return True


# プレビューのプロキシを旧既定 ("tile") から "off" へ寄せる 1 回きりの移行
# (ver8 resolve8 §24-7 / §24-8)
# 背景: "tile" はタイルの継ぎ目で 4 秒ごとに画面が暗転する。DEFAULT_SETTINGS を
#   "off" にしただけでは、更新インストールで旧 setting.json が復元される既存利用者に
#   届かない (キーが在れば _merge_with_defaults が既存値を温存するため)。
#   この設定は設定画面に出していないため、利用者が自力で直す口も無い。
#   移行済みフラグを持たせ、寄せたあとに意図して "tile" へ戻した場合
#   (継ぎ目の切り分けなど) は再び書き換えない。
def _migrate_preview_proxy_mode(merged):
    timeline = merged.get("timeline")
    if not isinstance(timeline, dict):
        return False
    preview = timeline.get("preview")
    if not isinstance(preview, dict):
        return False
    proxy = preview.get("proxy")
    if not isinstance(proxy, dict):
        return False
    if proxy.get("blackout_migrated"):
        return False
    proxy["blackout_migrated"] = True
    if str(proxy.get("mode", "")).strip().lower() == "tile":
        proxy["mode"] = DEFAULT_SETTINGS["timeline"]["preview"]["proxy"]["mode"]
        _logger.info("プレビューのプロキシを off へ寄せました (再生中の暗転の回避)")
    return True


# 区間の代表音量の採り方を旧既定 "mean" から "percentile" へ寄せる 1 回きりの移行
# (error 20261102 R3 / docs/quality/resolve1.md §2.3 F7)
# 背景: "mean" は代表値の**最小値**を採るため、1 区間でも静かなものが混ざると
#   カット閾値がノイズフロアまで落ち、無音が 1 件も検出されなくなる (実測 -102dB)。
#   F7 で DEFAULT_SETTINGS を "percentile" にしたが、キーが既に在る旧 setting.json は
#   _merge_with_defaults が既存値を温存するため "mean" のまま残り、更新しても直らない。
#   この設定は設定画面に出していないため、利用者が自力で直す口も無い。
#   移行済みフラグを持たせ、寄せたあとに意図して "mean" へ戻した場合は再び書き換えない。
#   "max" は利用者が意図して選べる値なので触らない (旧既定値のときだけ寄せる)。
def _migrate_volume_metric(merged):
    va_cfg = merged.get("volume_analysis")
    if not isinstance(va_cfg, dict):
        return False
    if va_cfg.get("metric_migrated"):
        return False
    va_cfg["metric_migrated"] = True
    if str(va_cfg.get("metric", "")).strip().lower() == "mean":
        va_cfg["metric"] = DEFAULT_SETTINGS["volume_analysis"]["metric"]
        _logger.info(
            "音量解析の代表値を %s へ寄せました (最小値採用によるカット閾値の崩壊の回避)",
            va_cfg["metric"])
    return True


# 読み込んだデータに不足項目があればデフォルトで補完する
def _merge_with_defaults(data):
    merged = DEFAULT_SETTINGS.copy()
    for section, defaults in DEFAULT_SETTINGS.items():
        # 入れ子ごと複製する。浅いコピーだと補完先の入れ子辞書が DEFAULT_SETTINGS と
        # 同一実体になり、欠落キー補完 (_fill_nested_defaults) が既定を汚し得るため。
        merged[section] = copy.deepcopy(defaults)
        if section in data and isinstance(data[section], dict):
            for key, value in data[section].items():
                merged[section][key] = value
    return merged


# merged に data へ無い新規キー (セクション or セクション内キー) が1つでもあれば True。
# 既存値の変更は判定に含めない (新規追加のみを永続化トリガとする)。
def _has_new_keys(data, merged):
    for section, values in merged.items():
        if section not in data:
            return True
        if isinstance(values, dict) and isinstance(data.get(section), dict):
            if any(key not in data[section] for key in values):
                return True
    return False


# setting.json へ書き出す (保存の出口はこの 1 か所だけにする)
def _write_settings_file(payload):
    os.makedirs(SETTINGS_DIR, exist_ok=True)
    with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=4)


# チュートリアルの進行状態だけをファイル側の現行値へ戻す (ver15 resolve §2.4 / D3)。
#
# 進行状態は「章が終わった瞬間」に save_tutorial_state() が書く。ところが設定画面や
# Timeline 編集画面は**自分が読み込んだ settings を丸ごと**保存するため、
# 画面を開いたままチュートリアルが進むと、画面が持つ古い state で巻き戻ってしまう
# (ver11 resolve2 R2 の出力キャンバスの焼き付きと同じ形の事故)。
# 守りを保存の出口へ寄せることで、save_settings を呼ぶ画面が増えても再発しない。
#
# 進行状態 (tutorial.state) だけを対象にし、tutorial.auto_start などの
# 「利用者が設定画面で変える値」は通常どおり保存させる。
def _keep_tutorial_state_from_file(payload):
    if not isinstance(payload, dict):
        return payload
    tutorial = payload.get("tutorial")
    if not isinstance(tutorial, dict) or "state" not in tutorial:
        return payload              # 進行状態を持たない保存要求は素通し
    stored = _read_settings_file()
    if not isinstance(stored, dict):
        return payload              # ファイルが無い/壊れている初回はそのまま書く
    stored_tutorial = stored.get("tutorial")
    if not isinstance(stored_tutorial, dict):
        return payload
    stored_state = stored_tutorial.get("state")
    if not isinstance(stored_state, dict) or stored_state == tutorial.get("state"):
        return payload              # 同じなら複製しない
    cleaned = copy.deepcopy(payload)
    cleaned["tutorial"]["state"] = copy.deepcopy(stored_state)
    return cleaned


# GPU の判定結果だけをファイル側の現行値へ戻す (ver16 resolve §2.4)。
#
# 理由はチュートリアルの進行状態とまったく同じ。判定は「最初の書き出しの直前」に走るため、
# 設定画面や Timeline 編集画面を開いたまま書き出すと、画面が持つ古い settings の保存で
# 判定結果が消え、次の書き出しでまた 1〜2 秒かけて測り直すことになる。
#
# 対象は ffmpeg.hardware_probe だけ。hardware_encode のように
# 「利用者が設定画面で変える値」は通常どおり保存させる。
def _keep_hardware_probe_from_file(payload):
    if not isinstance(payload, dict):
        return payload
    ffmpeg = payload.get("ffmpeg")
    if not isinstance(ffmpeg, dict) or "hardware_probe" not in ffmpeg:
        return payload              # 判定結果を持たない保存要求は素通し
    stored = _read_settings_file()
    if not isinstance(stored, dict):
        return payload              # ファイルが無い/壊れている初回はそのまま書く
    stored_ffmpeg = stored.get("ffmpeg")
    if not isinstance(stored_ffmpeg, dict):
        return payload
    stored_probe = stored_ffmpeg.get("hardware_probe")
    if not isinstance(stored_probe, dict) or stored_probe == ffmpeg.get("hardware_probe"):
        return payload              # 同じなら複製しない
    cleaned = copy.deepcopy(payload)
    cleaned["ffmpeg"]["hardware_probe"] = copy.deepcopy(stored_probe)
    return cleaned


# GPU の判定結果だけを setting.json へ書く (ver16 resolve §2.4)。
#
# ファイルを読み直して ffmpeg.hardware_probe を差し替えて書くため、
# 画面が持つ古い設定で他の節を巻き戻すことがない。
# 書き込みに失敗しても例外は投げない (判定の失敗で書き出しを止めない)。
def save_hardware_probe(probe):
    if not isinstance(probe, dict):
        return False
    data = _read_settings_file()
    if not isinstance(data, dict):
        data = copy.deepcopy(DEFAULT_SETTINGS)
    ffmpeg = data.get("ffmpeg")
    if not isinstance(ffmpeg, dict):
        ffmpeg = copy.deepcopy(DEFAULT_SETTINGS["ffmpeg"])
        data["ffmpeg"] = ffmpeg
    ffmpeg["hardware_probe"] = copy.deepcopy(probe)
    try:
        _write_settings_file(data)
    except OSError:
        _logger.warning("GPU の判定結果を保存できませんでした", exc_info=True)
        return False
    return True


# チュートリアルの進行状態だけを setting.json へ書く (ver15 resolve §2.4)。
#
# ファイルを読み直して tutorial.state を差し替えて書くため、
# 画面が持つ古い設定で他の節を巻き戻すことがない。
# 書き込みに失敗しても例外は投げない (チュートリアルの失敗でアプリを止めない)。
def save_tutorial_state(state):
    if not isinstance(state, dict):
        return False
    data = _read_settings_file()
    if not isinstance(data, dict):
        data = copy.deepcopy(DEFAULT_SETTINGS)
    tutorial = data.get("tutorial")
    if not isinstance(tutorial, dict):
        tutorial = copy.deepcopy(DEFAULT_SETTINGS["tutorial"])
        data["tutorial"] = tutorial
    tutorial["state"] = copy.deepcopy(state)
    try:
        _write_settings_file(data)
    except OSError:
        _logger.warning("チュートリアルの進行状態を保存できませんでした", exc_info=True)
        return False
    return True


# 保存先 3 つだけを setting.json へ書く (ver15 resolve §6.3 / 初回ウィザード)
#
# ファイルを読み直して該当キーだけ差し替える。ウィザードが開いているあいだに
# 設定画面を開いていても、互いの古い値で上書きし合わない。
# 渡さなかった (None の) 欄は触らない。書き込みに失敗しても例外は投げない。
#
# 置き場は設定画面の一般タブと**同じキー**である (D1)。
#   project_dir: timeline.project_dir / output_dir: general.output_directory
#   work_dir   : general.work_directory
#
# 取得データの置き場 (archive.download.work_dir) もここから書く
# (ver17 resolve 追補 / 2026-12-29 の報告)。利用者にとって一番大きいのはこれで、
# ウィザードで保存先を決めたのに VOD だけ C: へ行く、という取り違えが起きていた。
#   archive_work_dir         : archive.download.work_dir (normalize_for_save 済みの値)
#   archive_work_dir_previous: archive.download.work_dir_previous (旧置き場の記憶)
#   legacy_cache_checked     : archive.download.legacy_cache_checked (回収を尋ね直す)
def save_directory_settings(project_dir=None, output_dir=None, work_dir=None,
                            archive_work_dir=None, archive_work_dir_previous=None,
                            legacy_cache_checked=None):
    data = _read_settings_file()
    if not isinstance(data, dict):
        data = copy.deepcopy(DEFAULT_SETTINGS)
    general = data.get("general")
    if not isinstance(general, dict):
        general = {}
        data["general"] = general
    timeline = data.get("timeline")
    if not isinstance(timeline, dict):
        timeline = {}
        data["timeline"] = timeline
    if project_dir is not None:
        timeline["project_dir"] = str(project_dir).strip()
    if output_dir is not None:
        general["output_directory"] = str(output_dir).strip()
    if work_dir is not None:
        general["work_directory"] = str(work_dir).strip()
    # 取得データの置き場 (archive 節)。渡されたキーだけ差し替える。
    if (archive_work_dir is not None or archive_work_dir_previous is not None
            or legacy_cache_checked is not None):
        archive = data.get("archive")
        if not isinstance(archive, dict):
            archive = {}
            data["archive"] = archive
        download = archive.get("download")
        if not isinstance(download, dict):
            download = {}
            archive["download"] = download
        if archive_work_dir is not None:
            download["work_dir"] = str(archive_work_dir).strip()
        if archive_work_dir_previous is not None:
            download["work_dir_previous"] = str(archive_work_dir_previous).strip()
        if legacy_cache_checked is not None:
            download["legacy_cache_checked"] = bool(legacy_cache_checked)
    try:
        _write_settings_file(data)
    except OSError:
        _logger.warning("保存先を保存できませんでした", exc_info=True)
        return False
    return True


# 設定をsetting.jsonに保存する
def save_settings(settings):
    # 実行時だけの出力キャンバス解決値を保存しない (ver11 resolve2 R2)。
    #
    # パイプラインは apply_canvas_to_settings で解決値を**実行用コピー**へ書き戻し、
    # そのコピーが Timeline 編集画面へ渡る。画面は閉じるときに最近使ったプロジェクトや
    # 画面の大きさを覚えるため settings を丸ごと保存するので、ここで剥がさないと
    # 「その 1 本のための寸法」が上限枠として焼き付き、以降の出力が極端に縮む
    # (実測: 縦素材 1 本で 606x1080 が残り、1920x1080 の VOD が 606x340 になった)。
    #
    # 守りを保存の出口 1 か所へ寄せることで、save_settings を呼ぶ画面が増えても再発しない。
    payload = output_profile.without_runtime_canvas(settings)
    # 同じ理由で、チュートリアルの進行状態はファイル側の現行値を採る (ver15 D3)
    payload = _keep_tutorial_state_from_file(payload)
    # GPU の判定結果も同じ (ver16 §2.4)
    payload = _keep_hardware_probe_from_file(payload)
    _write_settings_file(payload)


# 同梱物のライセンス表記フォルダを解決する (ver5 resolve2 §5.10.3)
# 凍結配布: exe と同じ階層の licenses/ (datas ではなくリリース手順でコピーする)
# 非凍結  : リポジトリ直下の licenses/
# 見つからなければ None を返す (呼び出し側はボタンを無効にする)。
def resolve_licenses_dir():
    candidates = []
    if getattr(sys, "frozen", False):
        candidates.append(os.path.join(os.path.dirname(sys.executable), "licenses"))
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            # 念のため _internal 側も見る (将来 datas で入れた場合の保険)
            candidates.append(os.path.join(meipass, "licenses"))
    else:
        # src/settings/settings_window.py → リポジトリ直下
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        candidates.append(os.path.join(root, "licenses"))
    for path in candidates:
        if os.path.isdir(path):
            return path
    return None


# 追加フォント格納ディレクトリを解決する (resolve16 §4.5)
# custom_fonts_dir は SETTINGS_DIR 相対 (既定 "fonts" = settings/fonts)。全実行で共有する。
def resolve_fonts_dir(settings):
    subtitle = settings.get("subtitle", {}) if isinstance(settings, dict) else {}
    rel = subtitle.get("custom_fonts_dir", "fonts") or "fonts"
    return os.path.join(SETTINGS_DIR, rel)


# 格納ディレクトリ内の対応フォントを Qt へ登録する (起動時のプレビュー/一覧反映用)
# 焼き込み側(libass)は別プロセスのため fontsdir で別途参照する (resolve16 §4.3)。
def register_fonts_in_dir(fonts_dir):
    if not fonts_dir or not os.path.isdir(fonts_dir):
        return
    for name in sorted(os.listdir(fonts_dir)):
        if os.path.splitext(name)[1].lower() in FONT_FILE_EXTENSIONS:
            QFontDatabase.addApplicationFont(os.path.join(fonts_dir, name))


# 取得データの置き場を移すワーカー (ver17 resolve §4.3)
#
# 10〜25 GB のコピーになるため、画面のスレッドでは走らせない。
# 実処理は Qt 非依存の work_dir_move が持ち、ここは進捗と中止の橋渡しだけを行う。
# 進捗は**百分率**で送る (バイト数は 2GB を超えると Signal(int) に収まらない)。
class _WorkDirMoveWorker(QThread):
    progress = Signal(int, str)         # 進捗 (0〜100) / 処理中のファイル名
    done = Signal(dict)                 # move_contents の結果

    def __init__(self, old_dir, new_dir, plan, parent=None):
        super().__init__(parent)
        self._old_dir = old_dir
        self._new_dir = new_dir
        self._plan = plan
        self._cancelled = False

    # 中止を頼む (フラグを立てるだけ。巻き戻しはワーカー側が行う)
    def cancel(self):
        self._cancelled = True

    def run(self):
        result = work_dir_move.move_contents(
            self._old_dir, self._new_dir,
            progress=self._emit_progress,
            is_cancelled=lambda: self._cancelled,
            plan=self._plan)
        self.done.emit(result)

    # 済みバイト数を百分率へ直して送る (全体が 0 のときは 100% 扱い)
    def _emit_progress(self, done_bytes, total_bytes, name):
        percent = 100 if total_bytes <= 0 else int(done_bytes * 100 / total_bytes)
        self.progress.emit(percent, name)


# 設定画面ウィンドウクラス
class SettingsWindow(QWidget):

    # この画面が閉じられた (ver9 resolve17 §1.6 / §4.5)。
    #
    # メイン画面は以前 destroyed を使っていたが、この画面は WA_DeleteOnClose を
    # 設定しておらず、呼び出し側が参照を保持し続けるため**閉じても飛ばない**。
    # アカウントタブでのログイン / ログアウトを残高インジケータへ反映するには
    # 閉じた瞬間が要るので、専用のシグナルを持つ。
    closed = Signal()

    # 初期化処理
    # is_busy: 「いま処理が走っているか」を返す呼び出し可能オブジェクト (任意)。
    #   取得・採点の最中に取得データの置き場を変えると、書いている途中のファイルが
    #   行方不明になる。設定画面は実行中かどうかを自分では知らないため、
    #   呼び出し側 (MainWindow) から受け取る (ver17 resolve §4.6 / Q1)。
    #   渡されないときは「走っていない」とみなす (単独起動・テスト用)。
    def __init__(self, is_busy=None):
        super().__init__()
        self._is_busy = is_busy
        # 保存時に書き込む archive.download の控え (ver17 resolve §4)。
        # None = 読み込んだ値のまま運ぶ。置き場を変えたときだけ値が入る。
        self._pending_work_dir_previous = None
        self._pending_legacy_cache_checked = None
        self.setWindowTitle(tr(WINDOW_TITLE))
        self.resize(WINDOW_WIDTH, WINDOW_HEIGHT)
        # ガラスモーフィズムの背景を敷く (resolve3 §3-2)。QSS はアプリ全体へ
        # 適用済みのため、ここでは背景グラデーションを描くだけでよい。
        theme.install_window_background(self)

        # 入力ウィジェット参照を保持
        self.video_dir_edit = None
        self.opening_edit = None
        self.opening_enabled_check = None
        self.ending_edit = None
        self.ending_enabled_check = None
        self.output_dir_edit = None
        # プロジェクト保存先 (timeline.project_dir / ver15 resolve D1)
        self.project_dir_edit = None
        # 自動更新チェック ON/OFF (request_autoupdate.md)
        self.auto_update_check_check = None
        # ラウドネス正規化 (YouTube 向け音量調節) ON/OFF (ver9 request1)
        self.loudness_enabled_check = None
        # 無音カット関係ウィジェット参照
        # 無音音量閾値(dB)/無音最小継続時間 は resolve7 により UI から削除
        # 無音カット ON/OFF (resolve12)
        self.silence_enabled_check = None
        self.fade_enabled_check = None
        self.fade_duration_edit = None
        self.language_combo = None
        # テロップ役割別カラー入力欄 (配信者=color_edit / サブ / コメント)
        self.color_edit = None
        self.sub_color_edit = None
        self.comment_color_edit = None
        self.subtitle_enabled_check = None
        # 字幕編集画面 (レビュー) ON/OFF ウィジェット参照
        self.review_enabled_check = None
        # 発話検出 (テロップ表示絞り込み) 関係ウィジェット参照
        # 発話検出閾値(dB) は resolve7 により UI から削除
        self.speech_gate_enabled_check = None
        self.speech_min_duration_edit = None
        self.speech_gate_mode_combo = None
        self.speech_pad_edit = None
        # 音声認識 (Whisper) 実行デバイス/計算精度ウィジェット参照
        self.whisper_device_combo = None
        self.whisper_compute_type_combo = None
        # フォント関係ウィジェット参照
        self.font_size_edit = None
        self.font_family_combo = None
        self.font_add_button = None
        # フォントプレビュー欄 (選択中フォントでサンプル文字を描画 / resolve16 §4.1)
        self.font_preview_label = None
        # 改行設定 (request11): 方式コンボ / 下限・上限文字数
        self.wrap_engine_combo = None
        self.min_line_length_edit = None
        self.max_line_length_edit = None
        # アウトライン色 (配信者=outline_color_edit / サブ / コメント)
        self.outline_color_edit = None
        self.sub_outline_color_edit = None
        self.comment_outline_color_edit = None
        self.outline_width_edit = None
        self.back_color_edit = None
        self.bold_check = None
        self.italic_check = None
        self.underline_check = None
        self.strikeout_check = None
        self.spacing_edit = None
        self.angle_edit = None
        self.border_style_combo = None
        self.alignment_combo = None
        self.margin_l_edit = None
        self.margin_r_edit = None
        self.margin_v_edit = None
        # 縦動画(Shorts/TikTok)タブ ウィジェット参照 (request14)
        self.vertical_enabled_check = None
        self.vertical_output_width_edit = None
        self.vertical_output_height_edit = None
        self.vertical_font_size_edit = None
        self.vertical_min_line_length_edit = None
        self.vertical_max_line_length_edit = None
        self.vertical_alignment_combo = None
        self.vertical_margin_l_edit = None
        self.vertical_margin_r_edit = None
        self.vertical_margin_v_edit = None
        # アーカイブ切り抜き: 取得データの置き場 (ver17 resolve §3.1)
        self.archive_work_dir_edit = None
        self.archive_work_dir_note = None
        # アーカイブ切り抜き: テーマ・イントロカード ウィジェット参照 (resolve19 §5)
        self.intro_enabled_check = None
        self.intro_buffer_sec_edit = None
        self.intro_blur_sigma_edit = None
        self.intro_margin_top_edit = None
        self.intro_margin_bottom_edit = None
        self.intro_box_color_edit = None
        self.intro_box_opacity_edit = None
        self.intro_title_font_combo = None
        self.intro_title_font_size_edit = None
        self.intro_title_color_edit = None
        self.intro_tag_font_combo = None
        self.intro_tag_font_size_edit = None
        self.intro_tag_color_edit = None
        self.intro_tag_bg_opacity_edit = None
        self.intro_tag_margin_l_edit = None
        self.intro_tag_margin_v_edit = None
        self.intro_mute_check = None

        # 追加フォント (settings/fonts) を Qt へ登録してから UI を構築する
        # (フォント一覧・プレビューに追加フォントを反映する / resolve16 §4.2)
        self._fonts_dir = resolve_fonts_dir(load_settings())
        register_fonts_in_dir(self._fonts_dir)

        self._build_ui()
        self._load_to_ui()

    # 画面構築処理
    # タブ (一般 / 字幕) と共通の保存ボタンを構成する
    def _build_ui(self):
        root_layout = QVBoxLayout(self)

        self.tabs = QTabWidget()
        self._add_setting_tabs()
        # 先頭 (「一般」) タブ選択時のみペイン左上を四角にする (resolve4 S1)
        theme.bind_tab_pane_corner(self.tabs)
        # タブを開いた機会に重い実測を行う (ver17 resolve §3.1)。
        # タブを作り直す retranslate のあとで二重に繋がないよう、ここで 1 度だけ繋ぐ
        # (self.tabs 自体は作り直さないため、この接続は貼り替えなくてよい)。
        self.tabs.currentChanged.connect(self._on_tab_changed)
        root_layout.addWidget(self.tabs)

        # 保存ボタン (全タブ共通・タブ外に配置)
        self.save_button = QPushButton(tr("保存"))
        self.save_button.setMinimumHeight(32)
        self.save_button.clicked.connect(self._on_save)
        button_layout = QHBoxLayout()
        button_layout.addStretch(1)
        button_layout.addWidget(self.save_button)
        root_layout.addLayout(button_layout)

        self._register_tutorial_targets()

    # チュートリアルが指し示す部品を名前で登録する (ver15 resolve §3.1 / S2)。
    #
    # 登録するだけで見た目も挙動も変わらない。言語切替はタブを作り直すため
    # (retranslate)、そのあとにも呼び直して登録を新しいウィジェットへ差し替える。
    #
    # import を関数の中で行うのは循環参照を避けるためである (_build_account_tab と同じ)。
    # src.gui.tutorial は進行状態のために settings_window を読むので、
    # モジュールの先頭で読むと互いに読み合いになる。
    def _register_tutorial_targets(self):
        from ..gui.tutorial import registry as tutorial_registry  # noqa: PLC0415

        tutorial_registry.register_targets({
            "settings.window": self,
            "settings.tabs": self.tabs,
            "settings.tab_bar": self.tabs.tabBar(),
            "settings.save_button": self.save_button,
            # 一般タブ: 保存先 (ウィザードで決めた値の確認先)
            "settings.general.output_dir": self.output_dir_edit,
            "settings.general.work_dir": self.work_dir_edit,
            "settings.general.project_dir": self.project_dir_edit,
            # アーカイブタブ: 取得データの置き場 (ver17 resolve §3.2)。
            # 章に段は増やしていないが、指し示す先としては登録しておく
            # (「どこを直せばよいか」の案内から参照できるようにするため)。
            "settings.archive.work_dir": self.archive_work_dir_edit,
            # 字幕タブ: 一括の文字色 (役割ごとに 3 欄) とフォント追加。
            # 3 欄は横 1 行の QHBoxLayout に入っており、レイアウトには矩形が無い。
            # そのため欄ごとに登録し、穴は 3 つをまとめた範囲で空ける。
            "settings.subtitle.color_edit": self.color_edit,
            "settings.subtitle.sub_color_edit": self.sub_color_edit,
            "settings.subtitle.comment_color_edit": self.comment_color_edit,
            "settings.subtitle.font_combo": self.font_family_combo,
            "settings.subtitle.font_add": self.font_add_button,
        })

    # タブが切り替わった (ver17 resolve §3.1)
    #
    # アーカイブタブを開いた機会に、取得データの量 (os.listdir を伴う実測) を測り直す。
    # 言語切替のタブ作り直しの途中でも飛んでくるため、ウィジェットが揃っているか必ず見る。
    def _on_tab_changed(self, index):
        page = getattr(self, "_archive_page", None)
        if page is None or self.tabs.widget(index) is not page:
            return
        if getattr(self, "archive_work_dir_note", None) is None:
            return
        self._update_archive_work_dir_note(measure=True)

    # タブを並べる (構築と言語切替の双方から使う / ver8 resolve §5)
    def _add_setting_tabs(self):
        self.tabs.addTab(self._build_general_tab(), tr("一般"))
        self.tabs.addTab(self._build_subtitle_tab(), tr("字幕"))
        self.tabs.addTab(self._build_vertical_tab(), tr("縦動画"))
        # アーカイブタブを開いたときに取得物の量を測り直す (ver17 resolve §3.1)。
        # 打鍵のたびには測らないため、開いた瞬間だけ実測する機会を作る。
        self._archive_page = self._build_archive_tab()
        self.tabs.addTab(self._archive_page, tr("アーカイブ"))
        # ぼかしタブは blur.ui_enabled のときだけ**並べる** (Timeline 編集画面の
        # 「ぼかし...」ボタンと同じ元栓)。false のとき利用者から触れる口を無くす。
        #
        # タブの中身は出さないときも必ず作る。ぼかしの設定は _load_to_ui /
        # _collect_settings がここのウィジェットを読み書きするため、作らないと
        # 保存のたびに blur セクションが落ちてしまう (= 焼き込みまで止まる)。
        # self へ持たせるのは、タブへ足さないぶんの参照を残して解放させないため。
        self._blur_tab = self._build_blur_tab()
        if self._blur_ui_enabled():
            self.tabs.addTab(self._blur_tab, tr("ぼかし"))
        self.tabs.addTab(self._build_account_tab(), tr("アカウント"))
        # チュートリアル (ver15 resolve §7)。アカウントの次へ置く。
        # tutorial.enabled が false のときは**タブごと出さない** (機能の元栓)。
        self._tutorial_tab = self._build_tutorial_tab()
        # チュートリアルの章が「このタブ」を指せるよう、並び順を覚えておく。
        # ぼかしタブの有無で番号が動くため、章の定義には書けない (ver15 §5.4)。
        self._tutorial_tab_index = -1
        if self._tutorial_tab is not None:
            self._tutorial_tab_index = self.tabs.addTab(
                self._tutorial_tab, tr("チュートリアル"))

    # チュートリアルタブを作る (機能ごと無効なら None)
    def _build_tutorial_tab(self):
        from ..gui.tutorial import registry as tutorial_registry   # noqa: PLC0415
        from ..gui.tutorial import state as tutorial_state         # noqa: PLC0415
        from ..gui.tutorial.settings_tab import TutorialSettingsTab  # noqa: PLC0415

        settings = getattr(self, "_loaded_settings", None) or load_settings()
        if not tutorial_state.is_enabled(settings):
            return None
        tab = TutorialSettingsTab(settings, parent=self)
        # C3 段 6 (「このチュートリアルはここからやり直せる」) が指す先
        tutorial_registry.register("settings.tab.tutorial", tab)
        return tab

        # ドロップダウンと数値入力をホイールで変えられなくする (error 20261122)。
        #
        # カーソルが載っているだけでホイール 1 ノッチで値が飛ぶため、
        # 「縁取りスタイル」が不透明ボックスへ変わったまま保存され、テロップの
        # 背後に縁の色で塗った箱が出る事故が起きた。画面では分からないので、
        # **タブを組む 1 か所**でまとめて塞ぐ (以後タブや項目が増えても守られる)。
        # 並べていないぼかしタブも保存対象のため、同じように塞ぐ。
        #
        # 入れ先は self ではなく self.tabs。ここはまだ _build_ui が
        # root_layout へ載せる前で、self から辿っても 1 つも見つからない。
        wheel_guard.install(self.tabs)
        wheel_guard.install(self._blur_tab)

    # ぼかしの設定を利用者へ見せるか (blur.enabled かつ blur.ui_enabled)。
    # タブを組む時点では _loaded_settings がまだ無いため、保存済みの設定を読む。
    def _blur_ui_enabled(self):
        from ..blur.config import is_ui_enabled      # noqa: PLC0415 (機能 OFF なら読まない)

        settings = getattr(self, "_loaded_settings", None) or load_settings()
        return is_ui_enabled(settings)

    # 文言を現在の言語へ貼り替える (ver8 resolve §5)。
    #
    # 項目名・注記・ドロップダウンの選択肢が画面じゅうに散っているため、
    # 1 つずつ setText し直すのではなくタブを作り直す。入力途中の値は
    # _collect_settings で控えて _load_to_ui で戻すため失われない
    # (保存していない編集もそのまま残る)。
    #
    # アカウントタブだけは作り直さない。作り直すと残高と履歴を取り直す
    # (= 通信が走る) ため、文言の貼り替えだけを頼む。
    def retranslate(self):
        pending = self._collect_settings()
        current = self.tabs.currentIndex()
        self.setWindowTitle(tr(WINDOW_TITLE))
        self.save_button.setText(tr("保存"))

        account_tab = self.account_tab
        index = self.tabs.indexOf(account_tab)
        if index >= 0:
            self.tabs.removeTab(index)
            account_tab.setParent(None)   # 作り直しに巻き込まれないよう外す
        while self.tabs.count():
            page = self.tabs.widget(0)
            self.tabs.removeTab(0)
            page.deleteLater()

        self._add_setting_tabs()
        account_tab.retranslate()
        self.tabs.setCurrentIndex(max(0, min(current, self.tabs.count() - 1)))
        self._load_to_ui(pending)
        # 作り直したウィジェットへ登録を差し替える (古い参照は弱参照なので残らない)
        self._register_tutorial_targets()

    # 「アカウント」タブを構築する (ver5 resolve §5.6 R13)
    # ログイン状態・残高・履歴・サブスク導線。ポイントの実体はメイン画面が作った
    # 共有のものを使い、単独起動 (python src/settings/settings_window.py) では
    # 未ログイン表示のままになる。
    def _build_account_tab(self):
        from ..gui.account_tab import AccountTab      # noqa: PLC0415 (循環を避けるため遅延)
        from ..services.config import current_points  # noqa: PLC0415

        # 既に作ってあれば使い回す (言語切替のたびに残高・履歴を取り直さない)
        if getattr(self, "account_tab", None) is None:
            self.account_tab = AccountTab(current_points(), load_settings())
        return self.account_tab

    # 「一般」タブを構築する
    def _build_general_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        row = 0

        # 動画ディレクトリ
        self.video_dir_edit = QLineEdit()
        grid.addWidget(self._make_column_label("動画ディレクトリ"), row, 0)
        grid.addLayout(self._make_dir_picker(self.video_dir_edit), row, 1)
        row += 1

        # オープニング動画 (チェックON時のみ本編へ結合する)
        self.opening_edit = QLineEdit()
        self.opening_enabled_check = QCheckBox(tr("結合する"))
        opening_layout = self._make_file_picker(self.opening_edit)
        opening_layout.addWidget(self.opening_enabled_check)
        grid.addWidget(self._make_column_label("オープニング動画"), row, 0)
        grid.addLayout(opening_layout, row, 1)
        row += 1

        # エンディング動画 (チェックON時のみ本編へ結合する)
        self.ending_edit = QLineEdit()
        self.ending_enabled_check = QCheckBox(tr("結合する"))
        ending_layout = self._make_file_picker(self.ending_edit)
        ending_layout.addWidget(self.ending_enabled_check)
        grid.addWidget(self._make_column_label("エンディング動画"), row, 0)
        grid.addLayout(ending_layout, row, 1)
        row += 1

        # 出力ディレクトリ (空の場合は入力動画と同じ場所へ出力)
        self.output_dir_edit = QLineEdit()
        grid.addWidget(self._make_column_label("出力ディレクトリ"), row, 0)
        grid.addLayout(self._make_dir_picker(self.output_dir_edit), row, 1)
        row += 1

        # プロジェクト保存先 (ver15 resolve D1)
        # これまで timeline.project_dir はキーだけで画面に無く、空のままだと
        # 取得した VOD の隣 (archive_work) にプロジェクトが積もっていた。
        # 初回チュートリアルがこの欄と同じキーへ書くため、欄を画面にも出す
        # (ウィザードだけが書ける隠し設定を作らない)。
        self.project_dir_edit = QLineEdit()
        self.project_dir_edit.setPlaceholderText(
            tr("空の場合は出力ディレクトリ (それも空なら入力動画と同じ場所) に保存します"))
        grid.addWidget(self._make_column_label("プロジェクト保存先"), row, 0)
        grid.addLayout(self._make_dir_picker(self.project_dir_edit), row, 1)
        row += 1

        # 「続きから」の一覧はこのフォルダを走査する (project_io の extra_dirs)
        grid.addWidget(self._make_note_label(
            tr("編集の途中を保存する場所です。ここに入れたものが「続きから」の一覧に出ます")),
            row, 1)
        row += 1

        # 作業フォルダ (docs/error/fromUser/resolve.md §6-5)
        # 中間ファイルは素材 2〜3 本分になる。空のままだと Windows の一時フォルダ
        # (= システムドライブ) を使うため、空きが乏しい環境では別ドライブを選べるようにする。
        self.work_dir_edit = QLineEdit()
        self.work_dir_edit.setPlaceholderText(
            tr("空の場合は Windows の一時フォルダを使います"))
        self.work_dir_edit.textChanged.connect(self._update_work_dir_note)
        grid.addWidget(self._make_column_label("作業フォルダ"), row, 0)
        grid.addLayout(self._make_dir_picker(self.work_dir_edit), row, 1)
        row += 1

        # 作業フォルダの空き容量 (今どこに何 GB あるのかを見えるようにする / §6-5)
        self.work_dir_note = self._make_note_label("")
        grid.addWidget(self.work_dir_note, row, 1)
        row += 1

        # 開始前に必要な空き容量 (§6-8)
        self.min_free_space_spin = QSpinBox()
        self.min_free_space_spin.setRange(0, 1000)
        self.min_free_space_spin.setSuffix(" GB")
        self.min_free_space_spin.setMinimumWidth(INPUT_FIELD_MIN_WIDTH)
        grid.addWidget(self._make_column_label("必要な空き容量"), row, 0)
        grid.addWidget(self.min_free_space_spin, row, 1)
        row += 1
        grid.addWidget(
            self._make_note_label(
                "処理を開始する前にこの空きがあるか確認します (0 で確認しない)"),
            row, 1)
        row += 1

        # 自動更新チェック ON/OFF (request_autoupdate.md §7)
        self.auto_update_check_check = QCheckBox(tr("起動時に更新を確認する"))
        grid.addWidget(self._make_column_label("自動更新"), row, 0)
        grid.addWidget(self.auto_update_check_check, row, 1)
        row += 1

        # ===== 出力 (resolve3 R11) =====
        # output_width/height/output_fps/preset/crf は従来ウィジェットが無く、
        # setting.json を手で書くしか変更手段が無かった。
        # 細かい値ではなく「出力サイズ」と「画質と速度」の 2 つに畳んで出す。
        self.output_scale_mode_combo = self._make_value_combo(OUTPUT_SCALE_MODE_OPTIONS)
        self.output_scale_mode_combo.currentIndexChanged.connect(
            self._update_output_note)
        grid.addWidget(self._make_column_label("出力サイズ"), row, 0)
        grid.addWidget(self.output_scale_mode_combo, row, 1)
        row += 1
        grid.addWidget(
            self._make_note_label(
                "「素材と同じ」は配信の解像度そのままで書き出します "
                "(拡大しないため速く、画質も落ちません)。"
                "設定の 1920x1080 は上限として効くため、2K/4K は 1080p へ縮小されます"),
            row, 1)
        row += 1

        self.quality_profile_combo = self._make_value_combo(QUALITY_PROFILE_OPTIONS)
        self.quality_profile_combo.currentIndexChanged.connect(self._update_output_note)
        grid.addWidget(self._make_column_label("画質と速度"), row, 0)
        grid.addWidget(self.quality_profile_combo, row, 1)
        row += 1
        self.output_note = self._make_note_label("")
        grid.addWidget(self.output_note, row, 1)
        row += 1

        # ===== PC性能判定 (ver16 resolve2 §3) =====
        # CPU と GPU のどちらが速く書き出せるかを実際に測る。判定結果は
        # 「保存」とは別にその場で setting.json へ書く (§4 / save_hardware_probe)。
        self.hardware_probe_button = QPushButton(tr("PC性能判定を実行"))
        self.hardware_probe_button.clicked.connect(self._run_hardware_probe)
        self.hardware_checked_at = self._make_note_label("")
        probe_row = QHBoxLayout()
        probe_row.setContentsMargins(0, 0, 0, 0)
        probe_row.addWidget(self.hardware_probe_button)
        probe_row.addWidget(self.hardware_checked_at)
        probe_row.addStretch(1)
        grid.addWidget(self._make_column_label("PC性能判定"), row, 0)
        grid.addLayout(probe_row, row, 1)
        row += 1
        # 結果の 2 行 (この PC / 書き出し)。状態ごとに出し分ける (§3.1)
        self.hardware_device_note = self._make_note_label("")
        grid.addWidget(self.hardware_device_note, row, 1)
        row += 1
        self.hardware_result_note = self._make_note_label("")
        grid.addWidget(self.hardware_result_note, row, 1)
        row += 1

        # GPU で書き出す (auto / off / エンコーダの直接指定 / Q4)。
        # setting.json を手で書かずに切り戻せる口として出す。
        self.hardware_auto_radio = QRadioButton(tr("自動"))
        self.hardware_off_radio = QRadioButton(tr("使わない"))
        self.hardware_fixed_radio = QRadioButton(tr("指定する"))
        self.hardware_encoder_combo = QComboBox()
        self.hardware_mode_group = QButtonGroup(self)
        for button in (self.hardware_auto_radio, self.hardware_off_radio,
                       self.hardware_fixed_radio):
            self.hardware_mode_group.addButton(button)
        self.hardware_fixed_radio.toggled.connect(
            self.hardware_encoder_combo.setEnabled)
        self.hardware_encoder_combo.setEnabled(False)
        hardware_row = QHBoxLayout()
        hardware_row.setContentsMargins(0, 0, 0, 0)
        hardware_row.addWidget(self.hardware_auto_radio)
        hardware_row.addWidget(self.hardware_off_radio)
        hardware_row.addWidget(self.hardware_fixed_radio)
        hardware_row.addWidget(self.hardware_encoder_combo)
        hardware_row.addStretch(1)
        grid.addWidget(self._make_column_label("GPU で書き出す"), row, 0)
        grid.addLayout(hardware_row, row, 1)
        row += 1

        # ===== 音量調節 (loudness) =====
        # YouTube 向けラウドネス正規化 ON/OFF (ver9 request1)。
        # クリップ用・アーカイブ用の両方が loudness.enabled を見るため、
        # ここ 1 つで両方の音量調節を切り替えられる。
        self.loudness_enabled_check = QCheckBox(
            tr("YouTube 向けに音量を自動調節する"))
        grid.addWidget(self._make_column_label("音量調節"), row, 0)
        grid.addWidget(self.loudness_enabled_check, row, 1)
        row += 1
        grid.addWidget(
            self._make_note_label(
                "クリップ用・アーカイブ用の両方で音量を -14 LUFS へ揃えます "
                "(OFFで元の音量のまま出力します)"),
            row, 1)
        row += 1

        # ===== 無音カット (silence_cut) =====
        # 無音音量閾値(dB)・無音最小継続時間(秒) は resolve7 により UI から削除。
        # 無音判定の閾値は音量解析で確定する単一値 (volume_analysis.last_cut_db) を使用する。

        # 無音カット ON/OFF (resolve12)
        self.silence_enabled_check = QCheckBox(tr("無音カットを有効にする"))
        grid.addWidget(self._make_column_label("無音カット"), row, 0)
        grid.addWidget(self.silence_enabled_check, row, 1)
        row += 1

        # 境界フェード ON/OFF
        self.fade_enabled_check = QCheckBox(tr("セグメント境界にフェードを付与する"))
        grid.addWidget(self._make_column_label("フェード"), row, 0)
        grid.addWidget(self.fade_enabled_check, row, 1)
        row += 1

        # フェード秒数 (float)
        self.fade_duration_edit = QLineEdit()
        self.fade_duration_edit.setPlaceholderText(tr(PLACEHOLDER_FADE_DURATION))
        self.fade_duration_edit.setMinimumWidth(INPUT_FIELD_MIN_WIDTH)
        grid.addWidget(self._make_column_label("フェード時間(秒)"), row, 0)
        grid.addWidget(self.fade_duration_edit, row, 1)
        row += 1

        layout.addLayout(grid)
        layout.addStretch(1)
        return page

    # 「字幕」タブを構築する (字幕・フォント関係を集約)
    def _build_subtitle_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        # 1 行に「項目名 + 入力欄」を 2 組ならべる 4 列構成 (縦が長くなりすぎるため)。
        # 入力欄の 2 列 (1 と 3) だけを均等に伸ばし、項目名の列は文言ぶんに留める。
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)

        # 項目名ラベルの幅を覚えておき、最後に左右を揃える (下の setColumnMinimumWidth)
        label_widths = []

        def column_label(text):
            label = self._make_column_label(text)
            label_widths.append(label.minimumWidth())
            return label

        # 1 組を置く。col は 0 (左組) か 2 (右組)。
        # widget には QWidget と QLayout のどちらも渡せる (色欄などは横並びの入れ物)。
        def place(row, col, label, widget):
            grid.addWidget(column_label(label), row, col)
            if isinstance(widget, QWidget):
                grid.addWidget(widget, row, col + 1)
            else:
                grid.addLayout(widget, row, col + 1)

        # 中身が横に広いものは行いっぱいを使う
        # (テロップカラー / プレビュー / アウトラインカラー / 装飾 の 4 つ)。
        def place_wide(row, label, widget):
            grid.addWidget(column_label(label), row, 0)
            if isinstance(widget, QWidget):
                grid.addWidget(widget, row, 1, 1, 3)
            else:
                grid.addLayout(widget, row, 1, 1, 3)

        row = 0

        # テロップ生成 ON/OFF (要件②) / 字幕編集画面 ON/OFF
        # 字幕編集画面は GUI ランチャ実行時のみ有効 (CLI 実行では画面は出ない)
        self.subtitle_enabled_check = QCheckBox(tr("テロップ生成を有効にする"))
        self.review_enabled_check = QCheckBox(tr("焼き込み前に字幕編集画面を開く"))
        place(row, 0, "テロップ生成", self.subtitle_enabled_check)
        place(row, 2, "字幕編集", self.review_enabled_check)
        row += 1

        # ===== 発話検出 (テロップ表示の絞り込み) =====
        # 無音カット閾値とは別に、テロップを表示する発話区間を判定する閾値群
        # 発話検出 ON/OFF と、発話区間検出の最小無音長 (float)
        #
        # 発話検出閾値(dB) は resolve7 により UI から削除。
        # テロップの発話絞り込みは無効化され、無音カットの単一閾値へ一本化された。
        self.speech_gate_enabled_check = QCheckBox(tr("発話区間のみテロップを表示する"))
        self.speech_min_duration_edit = QLineEdit()
        self.speech_min_duration_edit.setPlaceholderText(tr(PLACEHOLDER_SPEECH_MIN_DURATION))
        self.speech_min_duration_edit.setMinimumWidth(INPUT_FIELD_MIN_WIDTH)
        place(row, 0, "発話検出", self.speech_gate_enabled_check)
        place(row, 2, "発話最小無音長(秒)", self.speech_min_duration_edit)
        row += 1

        # 絞り込み方式 (ドロップダウン: value/text 分離) と 表示区間の前後パディング (float)
        self.speech_gate_mode_combo = self._make_value_combo(SPEECH_GATE_MODE_OPTIONS)
        self.speech_pad_edit = QLineEdit()
        self.speech_pad_edit.setPlaceholderText(tr(PLACEHOLDER_SPEECH_PAD))
        self.speech_pad_edit.setMinimumWidth(INPUT_FIELD_MIN_WIDTH)
        place(row, 0, "絞り込み方式", self.speech_gate_mode_combo)
        place(row, 2, "前後パディング(秒)", self.speech_pad_edit)
        row += 1

        # ===== 音声認識 (Whisper) 実行環境 =====
        # 実行デバイス (CUDA 不使用方針により CPU のみ / resolve8.md) と 計算精度 (auto: int8)
        self.whisper_device_combo = self._make_value_combo(WHISPER_DEVICE_OPTIONS)
        self.whisper_compute_type_combo = self._make_value_combo(WHISPER_COMPUTE_TYPE_OPTIONS)
        place(row, 0, "実行デバイス", self.whisper_device_combo)
        place(row, 2, "計算精度", self.whisper_compute_type_combo)
        row += 1

        # 字幕言語 と 改行方式 (request11): BudouX(文節) / 文字数
        self.language_combo = QComboBox()
        self.language_combo.addItems(SUBTITLE_LANGUAGES)
        self.language_combo.setMinimumWidth(INPUT_FIELD_MIN_WIDTH)
        self.wrap_engine_combo = self._make_value_combo(WRAP_ENGINE_OPTIONS)
        place(row, 0, "字幕言語", self.language_combo)
        place(row, 2, "改行方式", self.wrap_engine_combo)
        row += 1

        # 1行下限文字数 (BudouX 時のみ有効) と 1行最大文字数 (ともに整数のみ)
        self.min_line_length_edit = self._make_int_edit()
        self.max_line_length_edit = self._make_int_edit()
        place(row, 0, "1行下限文字数", self.min_line_length_edit)
        place(row, 2, "1行最大文字数", self.max_line_length_edit)
        row += 1

        # テロップ役割別カラー (配信者 / サブ / コメント) — HTML #RRGGBB 形式 (アルファ無し)
        # 縦 3 行から横 1 行へ変更した (ver3 resolve4 S2)。参照名は変えないため
        # 保存・読み込み (_load_to_ui / _collect_settings) には影響しない。
        self.color_edit = QLineEdit()
        self.color_edit.setPlaceholderText(PLACEHOLDER_COLOR)
        self.sub_color_edit = QLineEdit()
        self.sub_color_edit.setPlaceholderText(PLACEHOLDER_SUB_COLOR)
        self.comment_color_edit = QLineEdit()
        self.comment_color_edit.setPlaceholderText(PLACEHOLDER_COMMENT_COLOR)
        place_wide(row, "テロップカラー", self._make_color_role_row(
            (self.color_edit, self.sub_color_edit, self.comment_color_edit),
            with_alpha=False, field_width=COLOR_FIELD_MIN_WIDTH))
        row += 1

        # フォントの大きさ (整数のみ) と フォント種類 + フォント追加ボタン
        # フォント種類の各項目はそのフォント自身で描画され、プレビュー代わりになる
        # (resolve16 §4.1)
        self.font_size_edit = self._make_int_edit()
        self.font_family_combo = self._make_font_family_combo()
        # チュートリアルから名前で指せるよう属性として持つ (ver15 resolve §3.1)
        self.font_add_button = QPushButton(tr("追加…"))
        self.font_add_button.setToolTip(tr("フォントファイル(.ttf/.otf/.ttc)を追加する"))
        self.font_add_button.clicked.connect(self._on_add_font)
        font_row_layout = QHBoxLayout()
        font_row_layout.setContentsMargins(0, 0, 0, 0)
        # 余った幅はコンボへ。ボタンは文言ぶんの幅のままにする
        font_row_layout.addWidget(self.font_family_combo, 1)
        font_row_layout.addWidget(self.font_add_button)
        place(row, 0, "フォントの大きさ", self.font_size_edit)
        place(row, 2, "フォント種類", font_row_layout)
        row += 1

        # フォントプレビュー (選択中フォントでサンプル文字を描画 / resolve16 §4.1)
        self.font_preview_label = QLabel(FONT_PREVIEW_SAMPLE_TEXT)
        place_wide(row, "プレビュー", self.font_preview_label)
        row += 1

        # 追加可能フォントの注意書き (同カラムに小さく記載 / resolve16 §4.2)
        font_note_label = QLabel(tr(FONT_ADD_NOTE))
        theme.mark_note(font_note_label)
        # 文字サイズは QSS ではなくフォントで指定する (インライン指定の撤去 / resolve3 §5.3)
        note_font = QFont(font_note_label.font())
        note_font.setPointSize(FONT_NOTE_POINT_SIZE)
        font_note_label.setFont(note_font)
        grid.addWidget(font_note_label, row, 1, 1, 3)
        row += 1

        # 選択変更でプレビュー(現在値+サンプル欄)を更新する
        self.font_family_combo.currentIndexChanged.connect(self._update_font_preview)
        self._update_font_preview()  # 初期表示

        # アウトライン役割別カラー (配信者 / サブ / コメント)
        # ASS 形式 &HAABBGGRR / アルファ有り。テロップカラーと同じく横 1 行へ並べる
        # (ver3 resolve4 S3 / 回答 Q4)。書式が長いぶん入力欄は広めの幅を使う。
        self.outline_color_edit = QLineEdit()
        self.outline_color_edit.setPlaceholderText(PLACEHOLDER_OUTLINE_COLOR)
        self.sub_outline_color_edit = QLineEdit()
        self.sub_outline_color_edit.setPlaceholderText(PLACEHOLDER_OUTLINE_COLOR)
        self.comment_outline_color_edit = QLineEdit()
        self.comment_outline_color_edit.setPlaceholderText(PLACEHOLDER_OUTLINE_COLOR)
        place_wide(row, "アウトラインカラー", self._make_color_role_row(
            (self.outline_color_edit, self.sub_outline_color_edit,
             self.comment_outline_color_edit),
            with_alpha=True, field_width=OUTLINE_COLOR_FIELD_MIN_WIDTH))
        row += 1

        # アウトラインの太さ (整数のみ) と 背景/影の色 (ASS 形式 &HAABBGGRR / アルファ有り)
        self.outline_width_edit = self._make_int_edit()
        self.back_color_edit = QLineEdit()
        self.back_color_edit.setPlaceholderText(PLACEHOLDER_BACK_COLOR)
        place(row, 0, "アウトラインの太さ", self.outline_width_edit)
        place(row, 2, "背景/影の色",
              self._make_color_picker(self.back_color_edit, with_alpha=True))
        row += 1

        # 装飾 (太字/斜体/下線/打消し線) を横並びで配置
        self.bold_check = QCheckBox(tr("太字"))
        self.italic_check = QCheckBox(tr("斜体"))
        self.underline_check = QCheckBox(tr("下線"))
        self.strikeout_check = QCheckBox(tr("打消し線"))
        decoration_layout = QHBoxLayout()
        decoration_layout.setContentsMargins(0, 0, 0, 0)
        decoration_layout.addWidget(self.bold_check)
        decoration_layout.addWidget(self.italic_check)
        decoration_layout.addWidget(self.underline_check)
        decoration_layout.addWidget(self.strikeout_check)
        decoration_layout.addStretch(1)
        place_wide(row, "装飾", decoration_layout)
        row += 1

        # 文字間隔 と 回転角度 (ともに整数のみ)
        self.spacing_edit = self._make_int_edit()
        self.angle_edit = self._make_int_edit()
        place(row, 0, "文字間隔", self.spacing_edit)
        place(row, 2, "回転角度", self.angle_edit)
        row += 1

        # 縁取りスタイル と 表示位置 (ドロップダウン: value/text 分離)
        self.border_style_combo = self._make_value_combo(BORDER_STYLE_OPTIONS)
        self.alignment_combo = self._make_value_combo(ALIGNMENT_OPTIONS)
        place(row, 0, "縁取りスタイル", self.border_style_combo)
        place(row, 2, "表示位置", self.alignment_combo)
        row += 1

        # 余白 (左/右/下) を横並びで配置。右組は空ける (3 つで 1 組のため)。
        # 3 つとも狭めにする。普通の入力欄の幅だとこの行だけで 480px を超え、
        # 左の組が右の組より広くなってしまう。
        self.margin_l_edit = self._make_int_edit(MARGIN_FIELD_MIN_WIDTH)
        self.margin_r_edit = self._make_int_edit(MARGIN_FIELD_MIN_WIDTH)
        self.margin_v_edit = self._make_int_edit(MARGIN_FIELD_MIN_WIDTH)
        margin_layout = QHBoxLayout()
        margin_layout.setContentsMargins(0, 0, 0, 0)
        margin_layout.addWidget(QLabel(tr("左")))
        margin_layout.addWidget(self.margin_l_edit)
        margin_layout.addWidget(QLabel(tr("右")))
        margin_layout.addWidget(self.margin_r_edit)
        margin_layout.addWidget(QLabel(tr("下")))
        margin_layout.addWidget(self.margin_v_edit)
        place(row, 0, "余白", margin_layout)
        row += 1

        # 左の組と右の組をちょうど半分ずつにする。
        # 項目名の 2 列 (0 と 2) を「いちばん長い文言」の幅へ揃え、
        # 入力欄の 2 列 (1 と 3) は同じ伸び代で余りを分け合う (上の setColumnStretch)。
        label_width = max(label_widths)
        grid.setColumnMinimumWidth(0, label_width)
        grid.setColumnMinimumWidth(2, label_width)

        layout.addLayout(grid)
        layout.addStretch(1)
        return page

    # 「縦動画」タブを構築する (request14 / resolve14)
    # 縦動画(YouTube Shorts / TikTok)検出時に適用する出力サイズ・フォント・改行・配置を設定する。
    # フォント種類/色/装飾は「字幕」タブの設定を共有し、ここでは縦専用の上書き値のみを扱う。
    def _build_vertical_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        row = 0

        # 縦動画対応 ON/OFF (OFF 時は縦動画も横として処理する)
        self.vertical_enabled_check = QCheckBox(tr("縦動画を自動判定して縦仕様で出力する"))
        grid.addWidget(self._make_column_label("縦動画対応"), row, 0)
        grid.addWidget(self.vertical_enabled_check, row, 1)
        row += 1

        # 出力サイズ (幅/高) — 既定 1080x1920 (9:16)
        self.vertical_output_width_edit = self._make_int_edit()
        self.vertical_output_height_edit = self._make_int_edit()
        size_layout = QHBoxLayout()
        size_layout.setContentsMargins(0, 0, 0, 0)
        size_layout.addWidget(QLabel(tr("幅")))
        size_layout.addWidget(self.vertical_output_width_edit)
        size_layout.addWidget(QLabel(tr("高")))
        size_layout.addWidget(self.vertical_output_height_edit)
        grid.addWidget(self._make_column_label("出力サイズ"), row, 0)
        grid.addLayout(size_layout, row, 1)
        row += 1

        # 縦動画用フォントの大きさ (要望3)
        self.vertical_font_size_edit = self._make_int_edit()
        grid.addWidget(self._make_column_label("フォントの大きさ"), row, 0)
        grid.addWidget(self.vertical_font_size_edit, row, 1)
        row += 1

        # 1行下限文字数 (縦は 10〜15 目安 / 要望4)
        self.vertical_min_line_length_edit = self._make_int_edit()
        grid.addWidget(self._make_column_label("1行下限文字数"), row, 0)
        grid.addWidget(self.vertical_min_line_length_edit, row, 1)
        row += 1

        # 1行最大文字数 (縦は 10〜15 目安 / 要望4)
        self.vertical_max_line_length_edit = self._make_int_edit()
        grid.addWidget(self._make_column_label("1行最大文字数"), row, 0)
        grid.addWidget(self.vertical_max_line_length_edit, row, 1)
        row += 1

        # 表示位置 (Shorts/TikTok の下端UIを避けるため下段中央+余白が既定 / 要望5)
        self.vertical_alignment_combo = self._make_value_combo(ALIGNMENT_OPTIONS)
        grid.addWidget(self._make_column_label("表示位置"), row, 0)
        grid.addWidget(self.vertical_alignment_combo, row, 1)
        row += 1

        # 余白 (左/右/下) — 下端UI帯を避けるため下余白(下)は大きめが既定
        self.vertical_margin_l_edit = self._make_int_edit()
        self.vertical_margin_r_edit = self._make_int_edit()
        self.vertical_margin_v_edit = self._make_int_edit()
        margin_layout = QHBoxLayout()
        margin_layout.setContentsMargins(0, 0, 0, 0)
        margin_layout.addWidget(QLabel(tr("左")))
        margin_layout.addWidget(self.vertical_margin_l_edit)
        margin_layout.addWidget(QLabel(tr("右")))
        margin_layout.addWidget(self.vertical_margin_r_edit)
        margin_layout.addWidget(QLabel(tr("下")))
        margin_layout.addWidget(self.vertical_margin_v_edit)
        grid.addWidget(self._make_column_label("余白"), row, 0)
        grid.addLayout(margin_layout, row, 1)
        row += 1

        layout.addLayout(grid)
        layout.addStretch(1)
        return page

    # 「ぼかし」タブを構築する (ver5 resolve2 §5.8)
    # 出すのは「使うかどうか」と見え方だけ。モデルのパス・しきい値・マスクの
    # 解像度は画面に出さない (setting.json で変えられれば足りる)。
    def _build_blur_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        row = 0

        # 機能の有効化 (R1)。外すと解析もボタン表示も行わない (R9)
        self.blur_enabled_check = QCheckBox(tr("トラッキングぼかしを使用する"))
        self.blur_enabled_check.setToolTip(tr(
            "マウスで囲んだ場所を追いかけて、出力へぼかしを焼き込みます。"
            "使用しない場合、追従もぼかしボタンも一切出ません。"))
        grid.addWidget(self._make_column_label("トラッキングぼかし"), row, 0)
        grid.addWidget(self.blur_enabled_check, row, 1)
        row += 1

        # ぼかしの種類
        self.blur_mode_combo = self._make_value_combo(BLUR_MODE_OPTIONS)
        grid.addWidget(self._make_column_label("ぼかしの種類"), row, 0)
        grid.addWidget(self.blur_mode_combo, row, 1)
        row += 1

        # ぼかしの強さ (1〜100)。実際の sigma はキャンバス幅に対する比率で決まる
        self.blur_strength_edit = self._make_int_edit()
        self.blur_strength_edit.setToolTip(tr(
            "1〜100。数字が大きいほど強くぼけます。"
            "実際の強さはキャンバス幅に対する比率で決まるため、横動画と縦動画で"
            "同じ見え方になります。"))
        grid.addWidget(self._make_column_label("ぼかしの強さ"), row, 0)
        grid.addWidget(self.blur_strength_edit, row, 1)
        row += 1

        # 囲みの塗り方 (ver5 resolve8 §3.6)
        self.blur_shape_combo = self._make_value_combo(BLUR_SHAPE_OPTIONS)
        self.blur_shape_combo.setToolTip(tr(
            "マウスで囲んだ形をどう塗るかです。\n"
            "「囲んだとおりの四角」が一番分かりやすく、"
            "角丸・楕円は縁が目立ちにくくなります。"))
        grid.addWidget(self._make_column_label("囲みの塗り方"), row, 0)
        grid.addWidget(self.blur_shape_combo, row, 1)
        row += 1

        # 縁をなじませるか (フェザー)
        self.blur_feather_check = QCheckBox(tr("縁をなじませる"))
        self.blur_feather_check.setToolTip(tr(
            "ぼかした範囲の縁をなじませて、切り抜いたような境目を目立たなくします。"))
        grid.addWidget(self._make_column_label(""), row, 0)
        grid.addWidget(self.blur_feather_check, row, 1)
        row += 1

        # 追従の細かさ (1 秒あたり何枚を追うか)
        self.blur_sample_fps_combo = self._make_value_combo(BLUR_SAMPLE_FPS_OPTIONS)
        self.blur_sample_fps_combo.setToolTip(tr(
            "細かくするほど追従が良くなりますが、囲んだあとの待ち時間が長くなります。"))
        grid.addWidget(self._make_column_label("追従の細かさ"), row, 0)
        grid.addWidget(self.blur_sample_fps_combo, row, 1)
        row += 1

        # コマ送りの飛び幅 (Shift + ← →)
        self.blur_step_frames_combo = self._make_value_combo(BLUR_STEP_FRAMES_OPTIONS)
        self.blur_step_frames_combo.setToolTip(tr(
            "ぼかしの画面で Shift + ← → を押したときに送るコマ数です。"))
        grid.addWidget(self._make_column_label("コマ送りの飛び幅"), row, 0)
        grid.addWidget(self.blur_step_frames_combo, row, 1)
        row += 1

        # モデルの状態 (見つからなければ理由を出す / §8-6)
        self.blur_status_label = QLabel("")
        self.blur_status_label.setWordWrap(True)
        grid.addWidget(self._make_column_label("状態"), row, 0)
        grid.addWidget(self.blur_status_label, row, 1)
        row += 1

        # 同梱物のライセンス表記 (§5.10.3)
        self.blur_license_button = QPushButton(tr("ライセンス表記を開く"))
        self.blur_license_button.clicked.connect(self._open_licenses_dir)
        grid.addWidget(self._make_column_label("ライセンス"), row, 0)
        grid.addWidget(self.blur_license_button, row, 1)
        row += 1

        layout.addLayout(grid)
        note = QLabel(tr(
            "ぼかす場所は Timeline 編集画面でクリップを選び、「ぼかし...」で囲んで決めます。"
            "指定はそのクリップの中だけに効きます。"))
        note.setWordWrap(True)
        theme.mark_note(note)
        note_font = QFont(note.font())
        note_font.setPointSize(FONT_NOTE_POINT_SIZE)
        note.setFont(note_font)
        layout.addWidget(note)
        layout.addStretch(1)
        return page

    # 同梱物のライセンス表記のフォルダを開く (§5.10.3)
    # 凍結配布では exe と同じ階層、開発時はリポジトリ直下の licenses/。
    def _open_licenses_dir(self):
        path = resolve_licenses_dir()
        if not path:
            QMessageBox.information(
                self, tr("ライセンス表記"),
                tr("ライセンス表記のフォルダが見つかりませんでした。"))
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    # 「アーカイブ」タブを構築する (resolve19 §5)
    # アーカイブ切り抜きのテーマ・イントロカード演出を設定する。
    # 字幕一覧画面でテーマを入力したクリップにのみ発火する演出のパラメータ。
    def _build_archive_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        row = 0

        # 見出し (アーカイブ切り抜き 本体の有効/無効)
        # archive.enabled はメイン画面「アーカイブ切り抜き」タブの表示可否を決める
        # マスタースイッチ。従来は setting.json 直接編集でしか切替できなかったため
        # GUI から切替できるようにする (無効時はタブが「無効」表示になる)。
        # タイトル/説明/チェックは (末尾で追加される grid とは別に) layout へ直接足し、
        # 「テーマ・イントロカード」節より前に来るよう表示順を保つ。
        layout.addWidget(self._make_title("アーカイブ切り抜き"))
        archive_note = QLabel(tr(
            "メイン画面の「アーカイブ切り抜き」タブを使えるようにします。\n"
            "変更はアプリの再起動後に反映されます。"
        ))
        theme.mark_note(archive_note)
        layout.addWidget(archive_note)

        self.archive_enabled_check = QCheckBox(tr("アーカイブ切り抜きを有効にする"))
        archive_enable_layout = QHBoxLayout()
        archive_enable_layout.setContentsMargins(0, 0, 0, 0)
        archive_enable_layout.addWidget(self._make_column_label("機能"))
        archive_enable_layout.addWidget(self.archive_enabled_check)
        archive_enable_layout.addStretch(1)
        layout.addLayout(archive_enable_layout)

        # 見出し (取得データ)
        layout.addWidget(self._make_title("取得データ"))

        # 取得データの置き場 (ver17 resolve §3.1)。
        #
        # 一般タブの「作業フォルダ」(general.work_directory) とは**別物**で、
        # VOD・チャット・Twitch のログイン情報はこちらへ置かれる。
        # 従来は setting.json を手で書くしか変更手段が無く、空きの大きいドライブを
        # 作業フォルダに指定しても VOD 取得は C: を見て止まっていた (request17)。
        work_dir_note = QLabel(tr(
            "取得した配信 (VOD)・チャット・Twitch のログイン情報を置く場所です。\n"
            "1 本 10〜25 GB になるため、空きの大きいドライブを指定できます。"
        ))
        theme.mark_note(work_dir_note)
        layout.addWidget(work_dir_note)

        self.archive_work_dir_edit = QLineEdit()
        self.archive_work_dir_edit.setPlaceholderText(
            tr("(空欄 = {path})", path=work_dir_move.default_work_dir()))
        # 打鍵のたびに取得物を数えると、ネットワークドライブで画面が固まる。
        # 容量だけを出し直し、取得物の実測はタブを開いたときと参照ボタンのときに行う。
        # textChanged は文字列を渡すため、measure へ流れ込まないよう受け止める
        self.archive_work_dir_edit.textChanged.connect(
            lambda _text: self._update_archive_work_dir_note())
        work_dir_row = QHBoxLayout()
        work_dir_row.setContentsMargins(0, 0, 0, 0)
        work_dir_row.addWidget(self._make_column_label("置き場"))
        work_dir_row.addLayout(self._make_dir_picker(
            self.archive_work_dir_edit,
            on_picked=lambda: self._update_archive_work_dir_note(measure=True)))
        layout.addLayout(work_dir_row)

        # いま有効な置き場・空き容量・そこに在る取得物の量 (§3.1)
        self.archive_work_dir_note = self._make_note_label("")
        layout.addWidget(self.archive_work_dir_note)

        # 元動画を残すかどうか (ver9 resolve5 §6.5)
        # 既定は「残さない」。1 本 10〜25GB を抱えずに済み、後から区間を足すときは
        # 必要なぶんだけ取り直せるため、通常は外したままでよい。
        keep_vod_note = QLabel(tr(
            "外すと、編集に必要な素材がプロジェクトへ揃った時点で元動画をゴミ箱へ送ります\n"
            "（1 本 10〜25GB の節約）。セクション追加は、必要な区間だけを取得し直して使えます。"
        ))
        theme.mark_note(keep_vod_note)
        layout.addWidget(keep_vod_note)

        self.archive_keep_vod_check = QCheckBox(tr("元動画 (VOD) を残す"))
        keep_vod_layout = QHBoxLayout()
        keep_vod_layout.setContentsMargins(0, 0, 0, 0)
        keep_vod_layout.addWidget(self._make_column_label("取得データ"))
        keep_vod_layout.addWidget(self.archive_keep_vod_check)
        keep_vod_layout.addStretch(1)
        layout.addLayout(keep_vod_layout)

        # 見出し (テーマ・イントロカード)
        layout.addWidget(self._make_title("テーマ・イントロカード"))
        note = QLabel(tr(
            "字幕一覧画面でテーマを入力したクリップに、開始前バッファを復元して\n"
            "ブラー+黒帯+中央テーマのイントロを付け、本編には左上へテーマを焼きます。"
        ))
        theme.mark_note(note)
        layout.addWidget(note)

        # 機能 ON/OFF (OFF 時はテーマ欄自体を出さない)
        self.intro_enabled_check = QCheckBox(tr("テーマ・イントロカードを有効にする"))
        grid.addWidget(self._make_column_label("機能"), row, 0)
        grid.addWidget(self.intro_enabled_check, row, 1)
        row += 1

        # 開始前バッファ秒数 (切り抜きで削れた直前を復元する長さ)
        self.intro_buffer_sec_edit = self._make_float_edit()
        grid.addWidget(self._make_column_label("開始前バッファ(秒)"), row, 0)
        grid.addWidget(self.intro_buffer_sec_edit, row, 1)
        row += 1

        # ブラー強度 (gblur sigma)
        self.intro_blur_sigma_edit = self._make_float_edit()
        grid.addWidget(self._make_column_label("ブラー強度"), row, 0)
        grid.addWidget(self.intro_blur_sigma_edit, row, 1)
        row += 1

        # 黒帯の上下余白 (px) を横並びで配置
        self.intro_margin_top_edit = self._make_int_edit()
        self.intro_margin_bottom_edit = self._make_int_edit()
        margin_layout = QHBoxLayout()
        margin_layout.setContentsMargins(0, 0, 0, 0)
        margin_layout.addWidget(QLabel(tr("上")))
        margin_layout.addWidget(self.intro_margin_top_edit)
        margin_layout.addWidget(QLabel(tr("下")))
        margin_layout.addWidget(self.intro_margin_bottom_edit)
        grid.addWidget(self._make_column_label("黒帯の余白(px)"), row, 0)
        grid.addLayout(margin_layout, row, 1)
        row += 1

        # 黒帯の色 (ffmpeg 色名または #RRGGBB) と不透明度 を横並びで配置
        self.intro_box_color_edit = QLineEdit()
        self.intro_box_color_edit.setMinimumWidth(INPUT_FIELD_MIN_WIDTH)
        self.intro_box_color_edit.setPlaceholderText("black")
        self.intro_box_opacity_edit = self._make_float_edit()
        box_layout = QHBoxLayout()
        box_layout.setContentsMargins(0, 0, 0, 0)
        box_layout.addWidget(QLabel(tr("色")))
        box_layout.addWidget(self.intro_box_color_edit)
        box_layout.addWidget(QLabel(tr("不透明度")))
        box_layout.addWidget(self.intro_box_opacity_edit)
        grid.addWidget(self._make_column_label("黒帯"), row, 0)
        grid.addLayout(box_layout, row, 1)
        row += 1

        # 中央テーマ フォント (空=字幕フォントに従う)
        self.intro_title_font_combo = self._make_optional_font_combo()
        grid.addWidget(self._make_column_label("中央テーマ フォント"), row, 0)
        grid.addWidget(self.intro_title_font_combo, row, 1)
        row += 1

        # 中央テーマ 文字サイズ
        self.intro_title_font_size_edit = self._make_int_edit()
        grid.addWidget(self._make_column_label("中央テーマ サイズ"), row, 0)
        grid.addWidget(self.intro_title_font_size_edit, row, 1)
        row += 1

        # 中央テーマ 文字色 (HTML #RRGGBB)
        self.intro_title_color_edit = QLineEdit()
        grid.addWidget(self._make_column_label("中央テーマ 文字色"), row, 0)
        grid.addLayout(self._make_color_picker(self.intro_title_color_edit, with_alpha=False), row, 1)
        row += 1

        # 左上タグ フォント (空=字幕フォントに従う)
        self.intro_tag_font_combo = self._make_optional_font_combo()
        grid.addWidget(self._make_column_label("左上タグ フォント"), row, 0)
        grid.addWidget(self.intro_tag_font_combo, row, 1)
        row += 1

        # 左上タグ 文字サイズ
        self.intro_tag_font_size_edit = self._make_int_edit()
        grid.addWidget(self._make_column_label("左上タグ サイズ"), row, 0)
        grid.addWidget(self.intro_tag_font_size_edit, row, 1)
        row += 1

        # 左上タグ 文字色 (HTML #RRGGBB)
        self.intro_tag_color_edit = QLineEdit()
        grid.addWidget(self._make_column_label("左上タグ 文字色"), row, 0)
        grid.addLayout(self._make_color_picker(self.intro_tag_color_edit, with_alpha=False), row, 1)
        row += 1

        # 左上タグ 背景不透明度 (0で背景なし)
        self.intro_tag_bg_opacity_edit = self._make_float_edit()
        grid.addWidget(self._make_column_label("左上タグ 背景不透明度"), row, 0)
        grid.addWidget(self.intro_tag_bg_opacity_edit, row, 1)
        row += 1

        # 左上タグ 余白 (左/上) を横並びで配置
        self.intro_tag_margin_l_edit = self._make_int_edit()
        self.intro_tag_margin_v_edit = self._make_int_edit()
        tag_margin_layout = QHBoxLayout()
        tag_margin_layout.setContentsMargins(0, 0, 0, 0)
        tag_margin_layout.addWidget(QLabel(tr("左")))
        tag_margin_layout.addWidget(self.intro_tag_margin_l_edit)
        tag_margin_layout.addWidget(QLabel(tr("上")))
        tag_margin_layout.addWidget(self.intro_tag_margin_v_edit)
        grid.addWidget(self._make_column_label("左上タグ 余白(px)"), row, 0)
        grid.addLayout(tag_margin_layout, row, 1)
        row += 1

        # イントロ音声の無音化
        self.intro_mute_check = QCheckBox(tr("イントロの音声を無音化する"))
        grid.addWidget(self._make_column_label("イントロ音声"), row, 0)
        grid.addWidget(self.intro_mute_check, row, 1)
        row += 1

        layout.addLayout(grid)
        layout.addStretch(1)
        return page

    # タイトル用ラベルを生成する
    def _make_title(self, text):
        label = QLabel(tr(text))
        font = QFont()
        font.setBold(True)
        font.setPointSize(TITLE_FONT_SIZE)
        label.setFont(font)
        # 余白と下線は QSS 側 (#sectionTitle) が持つ (インライン指定の撤去 / resolve3 §5.3)
        theme.mark_title(label)
        return label

    # 項目名ラベルを生成する
    def _make_column_label(self, text):
        label = QLabel(tr(text))
        # 下限は「設定の最小幅」と「文言そのものの幅」の大きいほう (ver8 resolve §6)。
        # 画面の幅が足りないと列は下限まで縮むため、最小幅だけだと日本語より長い
        # 英語の項目名が途中で切れる。文言ぶんを下限に含めて切れないようにする。
        label.setMinimumWidth(max(
            COLUMN_LABEL_WIDTH,
            label.fontMetrics().horizontalAdvance(label.text())))
        label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        return label

    # 作業フォルダの空き容量を表示し直す (docs/error/fromUser/resolve.md §6-5)
    #
    # 「どこに何 GB 置かれるのか」が見えないことが、システムドライブを
    # 気づかないうちに使い切る原因になっていた。設定画面で実測値を見せる。
    def _update_work_dir_note(self):
        folder = self.work_dir_edit.text().strip()
        target = folder or tempfile.gettempdir()
        free = disk.free_bytes(target)
        if free is None:
            self.work_dir_note.setText(
                tr("空き容量を確認できません: {path}", path=target))
            return
        self.work_dir_note.setText(
            tr("{path} （空き {free}）", path=target, free=disk.human(free)))

    # 取得データの置き場の注記を書き直す (ver17 resolve §3.1)
    #
    # 「どこに何 GB 置かれるのか」を欄のすぐ下に出す。発端の報告 (500GB のドライブを
    # 指定しているのに C: の空き不足で止まる) は、見ている場所が分からないことが
    # そのまま原因だった。
    #
    # measure=True のときだけ取得物の量を実測する (os.listdir を伴うため、
    # 打鍵のたびに測るとネットワークドライブで画面が固まる)。
    def _update_archive_work_dir_note(self, measure=False):
        note = getattr(self, "archive_work_dir_note", None)
        if note is None:
            return
        text = self.archive_work_dir_edit.text().strip()
        error = work_dir_move.validate_input(text)
        if error:
            note.setText(error)
            return
        target = work_dir_move.resolve_input(text)
        free = disk.free_bytes(target)
        if free is None:
            note.setText(tr("空き容量を確認できません: {path}", path=target))
            return
        if not measure:
            note.setText(tr("{path} （空き {free}）",
                            path=target, free=disk.human(free)))
            return
        from ..archive.config import source_usage_in    # noqa: PLC0415 (必要なときだけ)

        used = source_usage_in(target)["bytes"]
        note.setText(tr("{path} （空き {free} / 取得物 {used}）",
                        path=target, free=disk.human(free),
                        used=disk.human(used)))

    # 補足説明の小さいラベルを生成する (resolve3 §5.3 と同じ作り)
    # 文字サイズは QSS ではなくフォントで指定する (インライン指定を増やさない)。
    def _make_note_label(self, text):
        label = QLabel(tr(text) if text else "")
        theme.mark_note(label)
        note_font = QFont(label.font())
        note_font.setPointSize(FONT_NOTE_POINT_SIZE)
        label.setFont(note_font)
        return label

    # 整数入力用の QLineEdit を生成する (バリデータ付き)
    def _make_int_edit(self, min_width=INPUT_FIELD_MIN_WIDTH):
        edit = QLineEdit()
        edit.setValidator(QIntValidator())
        edit.setMinimumWidth(min_width)
        return edit

    # 小数入力用の QLineEdit を生成する (バリデータ付き / resolve19)
    def _make_float_edit(self):
        edit = QLineEdit()
        validator = QDoubleValidator()
        validator.setBottom(0.0)  # 秒数・強度・不透明度はいずれも非負
        edit.setValidator(validator)
        edit.setMinimumWidth(INPUT_FIELD_MIN_WIDTH)
        return edit

    # 先頭に「(字幕フォントに従う)」= 空値 を持つフォント種類コンボを生成する (resolve19)
    # 空選択のとき intro_card の *_font_family を "" として保存する。
    def _make_optional_font_combo(self):
        combo = QComboBox()
        combo.setEditable(False)
        combo.setMinimumWidth(INPUT_FIELD_MIN_WIDTH)
        combo.addItem(tr("(字幕フォントに従う)"), "")  # 既定 = 空文字
        for family in QFontDatabase.families():
            combo.addItem(family, family)
            combo.setItemData(combo.count() - 1, QFont(family, FONT_PREVIEW_POINT_SIZE), Qt.FontRole)
        return combo

    # value/text を分離したドロップダウンを生成する
    # options は (value, 表示テキスト) のリスト
    def _make_value_combo(self, options):
        combo = QComboBox()
        combo.setMinimumWidth(INPUT_FIELD_MIN_WIDTH)
        # 表示だけ訳す。保存されるのは value のため設定値は言語に左右されない
        for value, text in options:
            combo.addItem(tr(text), value)
        return combo

    # 出力設定の注記を現在の選択で書き換える (resolve3 R11 / R13 と同じ係数を使う)
    #
    # 想定時間は 1800 秒 (TOP10 x 180 秒の既定) を書き出したときの概算で、
    # プロファイルを選ぶ前に「どれくらい変わるか」が分かるようにする。
    def _update_output_note(self):
        note = getattr(self, "output_note", None)
        if note is None:
            return
        profile = self.quality_profile_combo.currentData()
        mode = self.output_scale_mode_combo.currentData()
        if profile == "speed":
            text = "速さを優先します (中間ファイルを軽い設定で作ります)"
        elif profile == "quality":
            text = ("画質を優先します。出力サイズは 1920x1080 固定になり、"
                    "書き出しは「標準」の 4〜5 倍かかります")
        else:
            text = "通常はこれで足ります (画質と速さの釣り合いが最も良い設定です)"
        if profile != "quality" and mode == "fixed":
            text += "。1920x1080 固定のため、素材が 1080p 未満だと拡大のぶん時間が増えます"
        note.setText(tr(text))

    # ===== PC性能判定 (ver16 resolve2 §3・§4) =====

    # 「PC性能判定を実行」。モーダルを出して測り、結果行を書き換える
    #
    # 測るのは ffmpeg_runner.measure_hardware_encode() で、保存までそちらが行う
    # (「保存」ボタンとは独立 / §4)。画面の入力中の値ではなく**保存済みの設定**を
    # 渡すのは、FFmpeg のパスや品質の読み替えを確定値で解決するためである。
    def _run_hardware_probe(self):
        from src.gui import hwaccel_probe_dialog        # noqa: PLC0415 (押したときだけ読む)

        ffmpeg_cfg = self._loaded_settings.setdefault("ffmpeg", {})
        self.hardware_probe_button.setEnabled(False)
        self.hardware_probe_button.setText(tr("判定中…"))
        self.hardware_device_note.setText(tr("この PC: 測っています…"))
        self.hardware_result_note.setText("")
        _logger.info("PC性能判定を画面から実行しました")
        try:
            result, cancelled = hwaccel_probe_dialog.run_probe(self, ffmpeg_cfg)
            if result is not None:
                # setting.json への保存は measure_hardware_encode が済ませている。
                # 画面が持つ写しも同じ値にして、結果行と次の保存を食い違わせない。
                ffmpeg_cfg["hardware_probe"] = result
        finally:
            self.hardware_probe_button.setText(tr("PC性能判定を実行"))
            self.hardware_probe_button.setEnabled(True)
            self._update_hardware_notes()
        # 失敗 (例外) は結果行で伝える。中止は何も出さない (未判定のまま残る)
        if result is None and not cancelled:
            self.hardware_result_note.setText(
                tr("判定できませんでした (詳しくはログを見てください)"))

    # 結果の 2 行を現在の判定結果から書き換える (§3.1)
    def _update_hardware_notes(self):
        device_note = getattr(self, "hardware_device_note", None)
        if device_note is None:
            return
        probe = self._hardware_probe()
        checked_at = str(probe.get("checked_at") or "")
        self.hardware_checked_at.setText(
            tr("最終判定: {when}", when=checked_at.replace("T", " ")) if checked_at else "")
        if not checked_at:
            device_note.setText(tr("この PC: (未判定)"))
            self.hardware_result_note.setText(
                tr("「PC性能判定を実行」を押すと、CPU と GPU のどちらが速いかを測ります"))
            return
        device_note.setText(tr("この PC: {device}", device=_adapter_text()))
        self.hardware_result_note.setText(_probe_result_text(probe))

    # 覚えてある判定結果 (無ければ空の dict)
    def _hardware_probe(self):
        ffmpeg_cfg = self._loaded_settings.get("ffmpeg")
        probe = ffmpeg_cfg.get("hardware_probe") if isinstance(ffmpeg_cfg, dict) else None
        return probe if isinstance(probe, dict) else {}

    # 「GPU で書き出す」の 3 択を設定値から選び直す
    def _load_hardware_mode(self, ffmpeg_cfg):
        table = ffmpeg_cfg.get("hardware_quality")
        self.hardware_encoder_combo.clear()
        for name in sorted(table if isinstance(table, dict) else {}):
            self.hardware_encoder_combo.addItem(str(name), str(name))
        mode = str(ffmpeg_cfg.get("hardware_encode", "auto") or "auto").strip()
        if mode.lower() in ("off", "false", "no"):
            self.hardware_off_radio.setChecked(True)
        elif mode.lower() == "auto" or not mode:
            self.hardware_auto_radio.setChecked(True)
        else:
            # エンコーダ名の直接指定。表に無い名前でも選べるように足してから選ぶ
            if self.hardware_encoder_combo.findData(mode) < 0:
                self.hardware_encoder_combo.addItem(mode, mode)
            self._set_combo_data(self.hardware_encoder_combo, mode)
            self.hardware_fixed_radio.setChecked(True)
        self.hardware_encoder_combo.setEnabled(self.hardware_fixed_radio.isChecked())

    # 「GPU で書き出す」の 3 択を保存する値へ畳む
    def _collect_hardware_mode(self, ffmpeg_cfg):
        if self.hardware_off_radio.isChecked():
            ffmpeg_cfg["hardware_encode"] = "off"
        elif self.hardware_fixed_radio.isChecked():
            ffmpeg_cfg["hardware_encode"] = str(
                self.hardware_encoder_combo.currentData() or "auto")
        else:
            ffmpeg_cfg["hardware_encode"] = "auto"

    # ディレクトリ選択用の入力欄+ボタンを生成する
    # on_picked を渡すと、フォルダを**選んだあと**に呼ぶ (ver17 resolve §3.1)。
    # 打鍵のたびには重くて測れないもの (取得物の実測) をここで測り直すために使う。
    def _make_dir_picker(self, line_edit, on_picked=None):
        line_edit.setMinimumWidth(INPUT_FIELD_MIN_WIDTH)
        button = QPushButton(tr("参照…"))
        button.clicked.connect(
            lambda: self._choose_directory(line_edit, on_picked=on_picked))
        layout = QHBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(line_edit)
        layout.addWidget(button)
        return layout

    # ファイル選択用の入力欄+ボタンを生成する
    def _make_file_picker(self, line_edit):
        line_edit.setMinimumWidth(INPUT_FIELD_MIN_WIDTH)
        button = QPushButton(tr("参照…"))
        button.clicked.connect(lambda: self._choose_file(line_edit))
        layout = QHBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(line_edit)
        layout.addWidget(button)
        return layout

    # 色入力欄 + カラーピッカー起動ボタン(色見本付き)を生成する
    # with_alpha=True のとき ASS(&HAABBGGRR) 形式、False のとき HTML(#RRGGBB) 形式として扱う
    # field_width で入力欄の最小幅を変えられる (ver3 resolve4 S2 / S3)。
    # 役割別カラーを横 3 列へ並べるときは既定より狭い値を渡す。
    def _make_color_picker(self, line_edit, with_alpha, field_width=None):
        line_edit.setMinimumWidth(
            INPUT_FIELD_MIN_WIDTH if field_width is None else field_width)
        button = QPushButton()
        button.clicked.connect(lambda: self._choose_color(line_edit, with_alpha))
        # 入力欄の値が変わったら色見本を更新する(手入力にも追従)
        line_edit.textChanged.connect(
            lambda: self._update_swatch(button, line_edit, with_alpha)
        )
        self._update_swatch(button, line_edit, with_alpha)  # 初期表示
        layout = QHBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(line_edit)
        layout.addWidget(button)
        return layout

    # 役割別カラー 3 種を横 1 行に組む (ver3 resolve4 S2 / S3)
    # 各列は「役割名 (上) + 入力欄 + 色見本 (下)」の縦積みにして、
    # 横に並べてもどの欄がどの役割か分かるようにする。
    # line_edits は COLOR_ROLE_LABELS と同じ順 (配信者/サブ/コメント)。
    def _make_color_role_row(self, line_edits, with_alpha, field_width):
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        for label_text, line_edit in zip(
                (tr(t) for t in COLOR_ROLE_LABELS), line_edits):
            column = QVBoxLayout()
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(2)
            role_label = QLabel(label_text)
            theme.mark_note(role_label)
            column.addWidget(role_label)
            # 幅は最小値のみ与える。固定にすると画面が狭いときに溢れるため。
            column.addLayout(
                self._make_color_picker(line_edit, with_alpha, field_width))
            row.addLayout(column)
        row.addStretch(1)
        return row

    # カラーピッカーを開き、選択結果を所定形式の文字列で line_edit へ書き戻す
    def _choose_color(self, line_edit, with_alpha):
        initial = self._parse_color(line_edit.text(), with_alpha)  # 現在値を QColor へ
        if with_alpha:
            # アウトライン/背景は透明度も選択可能にする
            options = QColorDialog.ColorDialogOption.ShowAlphaChannel
        else:
            options = QColorDialog.ColorDialogOption(0)
        color = QColorDialog.getColor(initial, self, tr("色を選択"), options)
        if color.isValid():
            line_edit.setText(self._format_color(color, with_alpha))

    # 設定文字列を QColor へ変換する(不正・空欄時は既定色を返す)
    # with_alpha=True: ASS &HAABBGGRR / False: HTML #RRGGBB
    # 実体は color_field へ移した (Timeline のインスペクタと共有するため / resolve6 §5.4)。
    # フォールバック色はプレースホルダー定数を渡し、従来と同じ結果になるようにしている。
    def _parse_color(self, text, with_alpha):
        fallback = PLACEHOLDER_OUTLINE_COLOR if with_alpha else PLACEHOLDER_COLOR
        return color_field.parse_color(text, with_alpha, fallback)

    # QColor を設定保存形式の文字列へ変換する
    # with_alpha=True: ASS &HAABBGGRR / False: HTML #RRGGBB
    def _format_color(self, color, with_alpha):
        return color_field.format_color(color, with_alpha)

    # ボタン上の色見本を現在の入力値で塗り替える(手入力・ピッカー双方に追従)
    # ここはテーマの適用対象外 (resolve3 §5.5)。
    # 塗りは「ユーザーが設定した字幕の色そのもの」を表示する機能であり、
    # テーマで塗り替えると設定値が見えなくなる。枠線の色だけテーマから引く。
    def _update_swatch(self, button, line_edit, with_alpha):
        fallback = PLACEHOLDER_OUTLINE_COLOR if with_alpha else PLACEHOLDER_COLOR
        color_field.apply_swatch(button, line_edit.text(), with_alpha, fallback)

    # ディレクトリ選択ダイアログを開く
    # on_picked は選んだあとに 1 度だけ呼ぶ (重い実測の呼び出し口 / ver17 §3.1)。
    def _choose_directory(self, line_edit, on_picked=None):
        start_dir = line_edit.text() or SETTINGS_DIR
        path = QFileDialog.getExistingDirectory(
            self, tr("ディレクトリを選択"), start_dir)
        if path:
            # QFileDialog は Windows でも "/" 区切りで返すため、ここでそろえる
            # (置き場の比較は normcase で行うが、欄に出す値も見た目をそろえる)。
            line_edit.setText(os.path.normpath(path))
            if on_picked is not None:
                on_picked()

    # ファイル選択ダイアログを開く
    def _choose_file(self, line_edit):
        start_dir = os.path.dirname(line_edit.text()) if line_edit.text() else SETTINGS_DIR
        path, _ = QFileDialog.getOpenFileName(
            self, tr("ファイルを選択"), start_dir, tr(VIDEO_FILE_FILTER)
        )
        if path:
            line_edit.setText(path)

    # 既存設定をUIへ反映する
    # source を渡すと、保存済みの setting.json ではなくその内容で画面を作る。
    # 言語切替で画面を作り直すときに、入力途中の値を戻すために使う (ver8 resolve §5)。
    def _load_to_ui(self, source=None):
        # 表示用と保存マージ用に元設定を保持する
        self._loaded_settings = source if source is not None else load_settings()
        # チュートリアルタブにも同じ設定を見せる (ver15 §7)。
        # タブはこの画面より先に作られるため、ここで渡し直して食い違わせない。
        tutorial_tab = getattr(self, "_tutorial_tab", None)
        if tutorial_tab is not None:
            tutorial_tab.set_settings(self._loaded_settings)
        general = self._loaded_settings.get("general", {})
        subtitle = self._loaded_settings.get("subtitle", {})
        silence_cut = self._loaded_settings.get("silence_cut", {})
        loudness = self._loaded_settings.get("loudness", {})
        vertical = self._loaded_settings.get("vertical", {})
        archive = self._loaded_settings.get("archive", {})
        intro_card = archive.get("intro_card", {})

        self.video_dir_edit.setText(general.get("video_directory", ""))
        self.opening_edit.setText(general.get("opening_video", ""))
        self.opening_enabled_check.setChecked(bool(general.get("opening_enabled", True)))
        self.ending_edit.setText(general.get("ending_video", ""))
        self.ending_enabled_check.setChecked(bool(general.get("ending_enabled", True)))
        self.output_dir_edit.setText(general.get("output_directory", ""))
        # プロジェクト保存先 (ver15 resolve D1)。節が無い設定でも落ちないように既定を置く
        self.project_dir_edit.setText(
            self._loaded_settings.get("timeline", {}).get("project_dir", ""))
        # 作業フォルダ・必要な空き容量 (docs/error/fromUser/resolve.md §6-5)
        self.work_dir_edit.setText(general.get("work_directory", ""))
        self.min_free_space_spin.setValue(
            _coerce_int(general.get("min_free_space_gb", 20), 20))
        # 出力 (resolve3 R11)。quality_profile="custom" はコンボに無いため
        # 「標準」を表示しつつ、保存時は選び直されるまで展開しない (_collect_settings)。
        ffmpeg_cfg = self._loaded_settings.get("ffmpeg", {})
        self._loaded_quality_profile = str(
            ffmpeg_cfg.get("quality_profile", QUALITY_PROFILE_CUSTOM)
            or QUALITY_PROFILE_CUSTOM)
        self._set_combo_data(
            self.output_scale_mode_combo,
            str(ffmpeg_cfg.get("output_scale_mode", "source") or "source"))
        self._set_combo_data(
            self.quality_profile_combo,
            self._loaded_quality_profile if self._loaded_quality_profile
            in QUALITY_PROFILE_VALUES else "standard")
        self._update_output_note()
        self._update_work_dir_note()
        # PC性能判定 (ver16 resolve2 §3)。判定結果はアプリが書く状態のため、
        # 画面へは「いまどうなっているか」を出すだけで入力欄は持たない。
        self._load_hardware_mode(ffmpeg_cfg)
        self._update_hardware_notes()
        self.auto_update_check_check.setChecked(bool(general.get("auto_update_check", True)))

        # 音量調節 (ラウドネス正規化 / ver9 request1)
        self.loudness_enabled_check.setChecked(bool(loudness.get("enabled", True)))

        # 無音カット
        # 無音音量閾値(dB)/無音最小継続時間 は resolve7 により UI から削除
        self.silence_enabled_check.setChecked(bool(silence_cut.get("enabled", True)))
        self.fade_enabled_check.setChecked(bool(silence_cut.get("fade_enabled", False)))
        self.fade_duration_edit.setText(str(silence_cut.get("fade_duration_sec", 0.05)))

        self._set_combo_value(self.language_combo, subtitle.get("language", ""))

        # テロップ役割別カラー (配信者/サブ/コメント)
        self.color_edit.setText(subtitle.get("own_subtitle_color", ""))
        self.sub_color_edit.setText(subtitle.get("sub_subtitle_color", ""))
        self.comment_color_edit.setText(subtitle.get("comment_subtitle_color", ""))
        self.subtitle_enabled_check.setChecked(bool(subtitle.get("enabled", True)))
        self.review_enabled_check.setChecked(bool(subtitle.get("review_enabled", True)))

        # 発話検出 (テロップ表示絞り込み)
        self.speech_gate_enabled_check.setChecked(
            bool(subtitle.get("speech_gate_enabled", True))
        )
        # 発話検出閾値(dB) は resolve7 により UI から削除
        self.speech_min_duration_edit.setText(
            str(subtitle.get("speech_min_duration_sec", 0.2))
        )
        self._set_combo_data(self.speech_gate_mode_combo, subtitle.get("speech_gate_mode", "trim"))
        self.speech_pad_edit.setText(str(subtitle.get("speech_pad_sec", 0.1)))

        # 音声認識 (Whisper) 実行デバイス/計算精度
        self._set_combo_data(self.whisper_device_combo, subtitle.get("whisper_device", "cpu"))
        self._set_combo_data(
            self.whisper_compute_type_combo, subtitle.get("whisper_compute_type", "int8")
        )

        # フォント関係
        self.font_size_edit.setText(str(subtitle.get("font_size", 48)))
        self._set_font_family(subtitle.get("font_family", "Yu Gothic UI"))
        # 改行設定 (request11)
        self._set_combo_data(self.wrap_engine_combo, subtitle.get("wrap_engine", "budoux"))
        self.min_line_length_edit.setText(str(subtitle.get("min_line_length", 15)))
        self.max_line_length_edit.setText(str(subtitle.get("max_line_length", 20)))
        # アウトライン色 (配信者/サブ/コメント)
        self.outline_color_edit.setText(subtitle.get("outline_color", ""))
        self.sub_outline_color_edit.setText(subtitle.get("sub_outline_color", ""))
        self.comment_outline_color_edit.setText(subtitle.get("comment_outline_color", ""))
        self.outline_width_edit.setText(str(subtitle.get("outline_width", 3)))
        self.back_color_edit.setText(subtitle.get("back_color", ""))
        self.bold_check.setChecked(bool(subtitle.get("bold", False)))
        self.italic_check.setChecked(bool(subtitle.get("italic", False)))
        self.underline_check.setChecked(bool(subtitle.get("underline", False)))
        self.strikeout_check.setChecked(bool(subtitle.get("strikeout", False)))
        self.spacing_edit.setText(str(subtitle.get("spacing", 0)))
        self.angle_edit.setText(str(subtitle.get("angle", 0)))
        self._set_combo_data(self.border_style_combo, subtitle.get("border_style", 1))
        self._set_combo_data(self.alignment_combo, subtitle.get("alignment", 2))
        self.margin_l_edit.setText(str(subtitle.get("margin_l", 40)))
        self.margin_r_edit.setText(str(subtitle.get("margin_r", 40)))
        self.margin_v_edit.setText(str(subtitle.get("margin_v", 60)))

        # 縦動画 (request14)
        self.vertical_enabled_check.setChecked(bool(vertical.get("enabled", True)))
        self.vertical_output_width_edit.setText(str(vertical.get("output_width", 1080)))
        self.vertical_output_height_edit.setText(str(vertical.get("output_height", 1920)))
        self.vertical_font_size_edit.setText(str(vertical.get("font_size", 90)))
        self.vertical_min_line_length_edit.setText(str(vertical.get("min_line_length", 10)))
        self.vertical_max_line_length_edit.setText(str(vertical.get("max_line_length", 15)))
        self._set_combo_data(self.vertical_alignment_combo, vertical.get("alignment", 2))
        self.vertical_margin_l_edit.setText(str(vertical.get("margin_l", 40)))
        self.vertical_margin_r_edit.setText(str(vertical.get("margin_r", 40)))
        self.vertical_margin_v_edit.setText(str(vertical.get("margin_v", 320)))

        # トラッキングぼかし (ver5 resolve8 §7)。
        # 旧キー (analysis / spec) しか無い設定でも読めるようにする
        blur = self._loaded_settings.get("blur", {}) or {}
        blur_render = blur.get("render", {}) or {}
        blur_track = blur.get("track", {}) or blur.get("analysis", {}) or {}
        blur_editor = blur.get("editor", {}) or blur.get("spec", {}) or {}
        self.blur_enabled_check.setChecked(bool(blur.get("enabled", False)))
        self._set_combo_data(self.blur_mode_combo, blur_render.get("mode", "gaussian"))
        self.blur_strength_edit.setText(str(blur_render.get("strength", 50)))
        self.blur_feather_check.setChecked(
            float(blur_render.get("feather_ratio", 0.006) or 0.0) > 0.0)
        # 廃止した "silhouette" は一番近い塗り方 (角丸) へ落とす
        shape = str(blur_render.get("shape", "rect") or "rect")
        self._set_combo_data(self.blur_shape_combo,
                             "rounded" if shape == "silhouette" else shape)
        self._set_combo_data(self.blur_sample_fps_combo,
                             float(blur_track.get("sample_fps", 10.0) or 10.0))
        self._set_combo_data(self.blur_step_frames_combo,
                             int(blur_editor.get("step_frames", 10) or 10))
        self._update_blur_status(self._loaded_settings)

        # アーカイブ切り抜き: 本体の有効/無効 (メイン画面タブの表示可否)。
        # 既定は archive_tab の判定 (.get("enabled", False)) に合わせ、キー欠落時は無効表示にする。
        self.archive_enabled_check.setChecked(bool(archive.get("enabled", False)))

        # 取得データの置き場 (ver17 resolve §3.3)。
        # 相対値 ("archive_work") のままでは利用者にどこを指すのか分からないため、
        # **解決後の絶対パス**を欄に出す。保存時に既定と同じなら相対へ畳み直す (§2.3)。
        self.archive_work_dir_edit.setText(
            work_dir_move.current_work_dir(self._loaded_settings))
        self._update_archive_work_dir_note()

        # 元動画を残すか (ver9 resolve5 §6.5)。既定は「残さない」
        self.archive_keep_vod_check.setChecked(
            bool(archive.get("download", {}).get("keep_vod", False)))

        # アーカイブ切り抜き: テーマ・イントロカード (resolve19 §5)
        self.intro_enabled_check.setChecked(bool(intro_card.get("enabled", True)))
        self.intro_buffer_sec_edit.setText(str(intro_card.get("buffer_sec", 1.5)))
        self.intro_blur_sigma_edit.setText(str(intro_card.get("blur_sigma", 18)))
        self.intro_margin_top_edit.setText(str(intro_card.get("margin_top_px", 300)))
        self.intro_margin_bottom_edit.setText(str(intro_card.get("margin_bottom_px", 300)))
        self.intro_box_color_edit.setText(str(intro_card.get("box_color", "black")))
        self.intro_box_opacity_edit.setText(str(intro_card.get("box_opacity", 1.0)))
        self._set_optional_font(self.intro_title_font_combo, intro_card.get("title_font_family", ""))
        self.intro_title_font_size_edit.setText(str(intro_card.get("title_font_size", 112)))
        self.intro_title_color_edit.setText(str(intro_card.get("title_color", "#FFFFFF")))
        self._set_optional_font(self.intro_tag_font_combo, intro_card.get("tag_font_family", ""))
        self.intro_tag_font_size_edit.setText(str(intro_card.get("tag_font_size", 40)))
        self.intro_tag_color_edit.setText(str(intro_card.get("tag_color", "#FFFFFF")))
        self.intro_tag_bg_opacity_edit.setText(str(intro_card.get("tag_bg_opacity", 0.45)))
        self.intro_tag_margin_l_edit.setText(str(intro_card.get("tag_margin_l", 40)))
        self.intro_tag_margin_v_edit.setText(str(intro_card.get("tag_margin_v", 30)))
        self.intro_mute_check.setChecked(bool(intro_card.get("mute_intro", False)))

    # 任意フォントコンボを値で選択する (空=先頭「字幕フォントに従う」/ 一覧に無ければ補完追加)
    def _set_optional_font(self, combo, family):
        if not family:
            combo.setCurrentIndex(0)
            return
        index = combo.findData(family)
        if index < 0:
            combo.addItem(family, family)
            index = combo.findData(family)
        combo.setCurrentIndex(index if index >= 0 else 0)

    # コンボボックスに値が含まれていれば選択状態にする
    def _set_combo_value(self, combo, value):
        index = combo.findText(value)
        if index >= 0:
            combo.setCurrentIndex(index)

    # userData(value) を持つコンボボックスを value で選択状態にする
    def _set_combo_data(self, combo, value):
        index = combo.findData(value)
        if index >= 0:
            combo.setCurrentIndex(index)

    # フォント種類を選択する (一覧に無い場合は補完追加して設定値を維持)
    def _set_font_family(self, family):
        if not family:
            return
        index = self.font_family_combo.findText(family)
        if index < 0:
            self.font_family_combo.addItem(family)
            index = self.font_family_combo.findText(family)
        self.font_family_combo.setCurrentIndex(index)

    # フォント種類コンボを生成する (全項目を自フォントで描画=プレビュー / resolve16 §4.1)
    def _make_font_family_combo(self):
        combo = QComboBox()
        combo.setEditable(False)
        combo.setMinimumWidth(INPUT_FIELD_MIN_WIDTH)
        self._populate_font_combo(combo)
        return combo

    # フォント一覧をコンボへ充填し、各項目をそのフォント自身で描画する
    def _populate_font_combo(self, combo):
        combo.clear()
        for family in QFontDatabase.families():
            combo.addItem(family)
            # 各項目を自フォントで描画してプレビュー代わりにする
            combo.setItemData(
                combo.count() - 1, QFont(family, FONT_PREVIEW_POINT_SIZE), Qt.FontRole
            )

    # フォント追加後などに一覧を再構築し、直前の選択を復元する
    def _reload_font_combo(self):
        current = self.font_family_combo.currentText()
        self._populate_font_combo(self.font_family_combo)
        self._set_font_family(current)

    # 選択中フォントでプレビュー(ドロップダウン現在値+サンプル欄)を更新する
    def _update_font_preview(self):
        if self.font_preview_label is None:
            return
        family = self.font_family_combo.currentText()
        if not family:
            return
        preview_font = QFont(family, FONT_PREVIEW_POINT_SIZE)
        self.font_family_combo.setFont(preview_font)  # 現在値プレビュー
        self.font_preview_label.setFont(preview_font)  # サンプル文字プレビュー

    # 「フォント追加」処理 (resolve16 §4.2)
    # 対応拡張子(.ttf/.otf/.ttc)のみ受理し、settings/fonts へコピー→Qt 登録→一覧/プレビュー反映する。
    def _on_add_font(self):
        path, _ = QFileDialog.getOpenFileName(
            self, tr("フォントファイルを選択"), SETTINGS_DIR, tr(FONT_ADD_FILTER)
        )
        if not path:
            return
        # 対応拡張子以外は弾く (焼き込みで解決できない形式を防ぐ)
        if os.path.splitext(path)[1].lower() not in FONT_FILE_EXTENSIONS:
            _logger.warning("非対応フォントを拒否: %s", path)
            QMessageBox.warning(self, tr("非対応フォント"),
                                tr("{note}。", note=tr(FONT_ADD_NOTE)))
            return
        # 格納ディレクトリ(settings/fonts)へコピーする
        try:
            os.makedirs(self._fonts_dir, exist_ok=True)
            dest = os.path.join(self._fonts_dir, os.path.basename(path))
            if os.path.abspath(dest) != os.path.abspath(path):
                shutil.copy2(path, dest)
        except OSError as e:
            _logger.warning("フォントのコピーに失敗: %s -> %s (%s)", path, self._fonts_dir, e)
            QMessageBox.warning(
                self, tr("追加失敗"),
                tr("フォントの追加に失敗しました。\n{error}", error=e))
            return
        # Qt へ登録し、追加フォントのファミリ名を取得する
        font_id = QFontDatabase.addApplicationFont(dest)
        if font_id < 0:
            _logger.warning("フォントの Qt 登録に失敗: %s", dest)
            QMessageBox.warning(self, tr("追加失敗"),
                                tr("フォントの読み込みに失敗しました。"))
            return
        families = QFontDatabase.applicationFontFamilies(font_id)
        # 一覧を再構築し、追加フォントを選択状態にする
        self._reload_font_combo()
        if families:
            self._set_font_family(families[0])
        self._update_font_preview()
        shown = "、".join(families) if families else os.path.basename(dest)
        # 追加ファイル名・登録ファミリ名・格納先を INFO 出力する (resolve16 §6)
        _logger.info("フォント追加: %s -> %s (ファミリ: %s)", os.path.basename(path), dest, shown)
        QMessageBox.information(
            self, tr("追加完了"),
            tr("フォントを追加しました:\n{families}", families=shown))

    # 文字列を整数化する (空・非数値時は既定値を返す)
    def _to_int(self, text, default):
        try:
            return int(str(text).strip())
        except (TypeError, ValueError):
            return default

    # 文字列を浮動小数化する (空・非数値時は既定値を返す)
    def _to_float(self, text, default):
        try:
            return float(str(text).strip())
        except (TypeError, ValueError):
            return default

    # UI の入力値から保存用の設定辞書を組み立てる
    # UI 外のセクション (silence_cut/ffmpeg/logging) を破壊しないようマージする
    def _collect_settings(self):
        # 既存設定をベースにし、UI で扱う項目だけを上書きする
        base = getattr(self, "_loaded_settings", None) or load_settings()
        settings = {key: dict(value) for key, value in base.items() if isinstance(value, dict)}

        settings.setdefault("general", {}).update({
            "video_directory": self.video_dir_edit.text().strip(),
            "opening_video": self.opening_edit.text().strip(),
            "opening_enabled": self.opening_enabled_check.isChecked(),
            "ending_video": self.ending_edit.text().strip(),
            "ending_enabled": self.ending_enabled_check.isChecked(),
            "output_directory": self.output_dir_edit.text().strip(),
            "work_directory": self.work_dir_edit.text().strip(),
            "min_free_space_gb": self.min_free_space_spin.value(),
            "auto_update_check": self.auto_update_check_check.isChecked(),
        })
        # プロジェクト保存先だけは timeline 節へ書く (ver15 resolve D1)。
        # 画面の置き場は一般タブだが、キーは従来どおり timeline.project_dir のまま。
        settings.setdefault("timeline", {})["project_dir"] = \
            self.project_dir_edit.text().strip()
        # チュートリアルの設定は画面から変えない (ver15 §7 / 2026-12-09 の判断)。
        # tutorial 節は読み込んだ値のまま運ぶ。進行状態 (tutorial.state) だけは
        # 保存の出口でファイル側の現行値へ戻す (D3)。
        # 音量調節 (ラウドネス正規化 / ver9 request1)。
        # 目標値などの詳細は UI に出さないため base からそのまま引き継ぐ。
        settings.setdefault("loudness", {}).update({
            "enabled": self.loudness_enabled_check.isChecked(),
        })
        # 出力 (resolve3 R11)。プロファイルは保存時に実値へ展開する。
        self._collect_output_settings(settings)
        # 無音音量閾値(dB)/無音最小継続時間 は resolve7 により UI から削除。
        # 既存値は base (load_settings) からそのまま引き継がれ上書きしない。
        settings.setdefault("silence_cut", {}).update({
            "enabled": self.silence_enabled_check.isChecked(),
            "fade_enabled": self.fade_enabled_check.isChecked(),
            "fade_duration_sec": self._to_float(self.fade_duration_edit.text(), 0.05),
        })
        settings.setdefault("subtitle", {}).update({
            "language": self.language_combo.currentText(),
            # テロップ役割別カラー (配信者/サブ/コメント)
            "own_subtitle_color": self.color_edit.text().strip(),
            "sub_subtitle_color": self.sub_color_edit.text().strip(),
            "comment_subtitle_color": self.comment_color_edit.text().strip(),
            "enabled": self.subtitle_enabled_check.isChecked(),
            "review_enabled": self.review_enabled_check.isChecked(),
            # 発話検出 (テロップ表示絞り込み)
            # 発話検出閾値(dB) は resolve7 により UI から削除 (既存値は base から引継ぎ)
            "speech_gate_enabled": self.speech_gate_enabled_check.isChecked(),
            "speech_min_duration_sec": self._to_float(
                self.speech_min_duration_edit.text(), 0.2
            ),
            "speech_gate_mode": self.speech_gate_mode_combo.currentData(),
            "speech_pad_sec": self._to_float(self.speech_pad_edit.text(), 0.1),
            # 音声認識 (Whisper) 実行デバイス/計算精度
            "whisper_device": self.whisper_device_combo.currentData(),
            "whisper_compute_type": self.whisper_compute_type_combo.currentData(),
            # フォント関係 (数値は既定値へフォールバック、色/フォントは文字列保存)
            "font_size": self._to_int(self.font_size_edit.text(), 48),
            "font_family": self.font_family_combo.currentText(),
            # 改行設定 (request11)
            "wrap_engine": self.wrap_engine_combo.currentData(),
            "min_line_length": self._to_int(self.min_line_length_edit.text(), 15),
            "max_line_length": self._to_int(self.max_line_length_edit.text(), 20),
            # アウトライン色 (配信者/サブ/コメント)
            "outline_color": self.outline_color_edit.text().strip(),
            "sub_outline_color": self.sub_outline_color_edit.text().strip(),
            "comment_outline_color": self.comment_outline_color_edit.text().strip(),
            "outline_width": self._to_int(self.outline_width_edit.text(), 3),
            "back_color": self.back_color_edit.text().strip(),
            "bold": self.bold_check.isChecked(),
            "italic": self.italic_check.isChecked(),
            "underline": self.underline_check.isChecked(),
            "strikeout": self.strikeout_check.isChecked(),
            "spacing": self._to_int(self.spacing_edit.text(), 0),
            "angle": self._to_int(self.angle_edit.text(), 0),
            "border_style": self.border_style_combo.currentData(),
            "alignment": self.alignment_combo.currentData(),
            "margin_l": self._to_int(self.margin_l_edit.text(), 40),
            "margin_r": self._to_int(self.margin_r_edit.text(), 40),
            "margin_v": self._to_int(self.margin_v_edit.text(), 60),
        })
        # 縦動画 (request14)。出力サイズ・フォント・改行・配置・余白の縦専用上書き値。
        settings.setdefault("vertical", {}).update({
            "enabled": self.vertical_enabled_check.isChecked(),
            "output_width": self._to_int(self.vertical_output_width_edit.text(), 1080),
            "output_height": self._to_int(self.vertical_output_height_edit.text(), 1920),
            "font_size": self._to_int(self.vertical_font_size_edit.text(), 90),
            "min_line_length": self._to_int(self.vertical_min_line_length_edit.text(), 10),
            "max_line_length": self._to_int(self.vertical_max_line_length_edit.text(), 15),
            "alignment": self.vertical_alignment_combo.currentData(),
            "margin_l": self._to_int(self.vertical_margin_l_edit.text(), 40),
            "margin_r": self._to_int(self.vertical_margin_r_edit.text(), 40),
            "margin_v": self._to_int(self.vertical_margin_v_edit.text(), 320),
        })
        # アーカイブ切り抜き: 本体の有効/無効 (メイン画面タブの表示可否) を保存。
        # archive セクションの他キー (download/scoring/output/clip_pipeline/combine) は
        # base から引き継ぎ、enabled と intro_card サブ辞書のみ UI 値で差し替える。
        settings.setdefault("archive", {})["enabled"] = self.archive_enabled_check.isChecked()
        # 元動画を残すか (ver9 resolve5 §6.5)。download の他キー
        # (保持日数・キャッシュ等) は base の値をそのまま引き継ぐ。
        download = dict(settings["archive"].get("download", {}))
        download["keep_vod"] = self.archive_keep_vod_check.isChecked()
        # 取得データの置き場 (ver17 resolve §2.3 / §3.3)。
        # 欄の値 → 保存値の正規化 (空・既定と同じ → 相対 "archive_work" へ畳む) は
        # work_dir_move が唯一の持ち主。ここでは呼ぶだけにする。
        download["work_dir"] = work_dir_move.normalize_for_save(
            self.archive_work_dir_edit.text())
        # 置き場を変えたときだけ控えが入る (§4.5)。None = 読み込んだ値のまま運ぶ。
        if self._pending_work_dir_previous is not None:
            download["work_dir_previous"] = self._pending_work_dir_previous
        if self._pending_legacy_cache_checked is not None:
            download["legacy_cache_checked"] = self._pending_legacy_cache_checked
        settings["archive"]["download"] = download
        settings["archive"]["intro_card"] = {
            "enabled": self.intro_enabled_check.isChecked(),
            "buffer_sec": self._to_float(self.intro_buffer_sec_edit.text(), 1.5),
            "blur_sigma": self._to_float(self.intro_blur_sigma_edit.text(), 18),
            "margin_top_px": self._to_int(self.intro_margin_top_edit.text(), 300),
            "margin_bottom_px": self._to_int(self.intro_margin_bottom_edit.text(), 300),
            "box_color": self.intro_box_color_edit.text().strip() or "black",
            "box_opacity": self._to_float(self.intro_box_opacity_edit.text(), 1.0),
            "title_font_family": self.intro_title_font_combo.currentData() or "",
            "title_font_size": self._to_int(self.intro_title_font_size_edit.text(), 112),
            "title_color": self.intro_title_color_edit.text().strip() or "#FFFFFF",
            "tag_font_family": self.intro_tag_font_combo.currentData() or "",
            "tag_font_size": self._to_int(self.intro_tag_font_size_edit.text(), 40),
            "tag_color": self.intro_tag_color_edit.text().strip() or "#FFFFFF",
            "tag_bg_opacity": self._to_float(self.intro_tag_bg_opacity_edit.text(), 0.45),
            "tag_margin_l": self._to_int(self.intro_tag_margin_l_edit.text(), 40),
            "tag_margin_v": self._to_int(self.intro_tag_margin_v_edit.text(), 30),
            "mute_intro": self.intro_mute_check.isChecked(),
        }

        # トラッキングぼかし (ver5 resolve2 §5.8)。
        # 画面に出していない値 (モデル・しきい値・マスクの解像度) は触らない。
        blur = settings.setdefault("blur", {})
        blur["enabled"] = self.blur_enabled_check.isChecked()
        blur.setdefault("render", {})["mode"] = self.blur_mode_combo.currentData() or "gaussian"
        blur["render"]["strength"] = self._to_int(self.blur_strength_edit.text(), 50)
        blur["render"]["shape"] = self.blur_shape_combo.currentData() or "rect"
        blur["render"]["feather_ratio"] = 0.006 if self.blur_feather_check.isChecked() else 0.0
        blur.setdefault("track", {})["sample_fps"] = float(
            self.blur_sample_fps_combo.currentData() or 10.0)
        blur.setdefault("editor", {})["step_frames"] = int(
            self.blur_step_frames_combo.currentData() or 10)
        # 外すときの余裕 (ver5 resolve7 §3.4)。既定方針は廃止した。
        return settings

    # モデルの状態を出す (見つからなければ理由をそのまま出す / §8-6)
    def _update_blur_status(self, settings):
        try:
            from ..blur import models                # noqa: PLC0415 (機能 OFF なら読まない)
            from ..blur.config import config         # noqa: PLC0415

            cfg = config(settings)
            # 検出モデルは「囲みを追う助け」なので、無くても機能は動く (resolve8 §5.13)
            _available, reason = models.availability(cfg)
        except Exception as error:                   # noqa: BLE001 (設定画面を落とさない)
            reason = tr("ぼかし機能の状態を確認できません: {error}", error=error)
        self.blur_status_label.setText(reason)
        self.blur_license_button.setEnabled(resolve_licenses_dir() is not None)

    # 現在の UI 値を保存する (成功時 True を返す)
    # show_message=True のときのみ完了ダイアログを表示する
    def _save_current(self, show_message=True):
        settings = self._collect_settings()
        try:
            save_settings(settings)
            # 保存後の状態を loaded として保持しておく
            self._loaded_settings = settings
            # モデル名・精度を変えた可能性があるため、使い回しているモデルを捨てる
            # (resolve3 R6)。次の書き出しで新しい設定のモデルが作られる。
            _release_whisper_models()
            if show_message:
                QMessageBox.information(self, tr("保存完了"),
                                        tr("設定を保存しました。"))
            return True
        except OSError as e:
            QMessageBox.critical(self, tr("保存エラー"),
                                 tr("保存に失敗しました。\n{error}", error=e))
            return False

    # 出力設定を収集する (resolve3 R11)
    #
    # quality_profile は「適用ボタン」ではなく**保存時に実値へ展開する**方式にする。
    # setting.json を手で書いている利用者の値を壊さないため、
    # 読み込み時が "custom" でコンボを触っていない場合は展開しない。
    def _collect_output_settings(self, settings):
        ffmpeg_cfg = settings.setdefault("ffmpeg", {})
        ffmpeg_cfg["output_scale_mode"] = str(
            self.output_scale_mode_combo.currentData() or "source")
        # GPU で書き出す (auto / off / 直接指定 / ver16 resolve2 §3)。
        # hardware_probe は画面から書かない (判定の出口が別に持つ / §2.4)。
        self._collect_hardware_mode(ffmpeg_cfg)

        selected = str(self.quality_profile_combo.currentData() or "standard")
        loaded = getattr(self, "_loaded_quality_profile", QUALITY_PROFILE_CUSTOM)
        if loaded == QUALITY_PROFILE_CUSTOM and selected == "standard":
            # 手書きの値をそのまま保つ (コンボは「標準」を表示しているだけ)
            ffmpeg_cfg["quality_profile"] = QUALITY_PROFILE_CUSTOM
            return

        values = QUALITY_PROFILE_VALUES.get(selected)
        if values is None:
            ffmpeg_cfg["quality_profile"] = QUALITY_PROFILE_CUSTOM
            return
        ffmpeg_cfg["quality_profile"] = selected
        for key in ("preset", "crf", "intermediate_preset", "intermediate_crf"):
            ffmpeg_cfg[key] = values[key]
        # 「品質優先」は出力サイズも固定に倒す (= 従来と同じ出力)
        if "output_scale_mode" in values:
            ffmpeg_cfg["output_scale_mode"] = values["output_scale_mode"]
            self._set_combo_data(self.output_scale_mode_combo,
                                     values["output_scale_mode"])
        settings.setdefault("subtitle", {})["asr_audio_prefetch"] = bool(
            values["asr_audio_prefetch"])
        self._loaded_quality_profile = selected

    # 保存ボタン押下処理
    #
    # 取得データの置き場を変えたときは、**設定を書く前に**中身をどうするかを尋ねる
    # (ver17 resolve §4.1)。途中で落ちても設定とデータがずれないようにするため、
    # 順番は「尋ねる → 移す → 設定を保存する」で固定する。
    def _on_save(self):
        moved = self._apply_archive_work_dir_change()
        if moved is None:
            return                      # 検証で弾いた / 利用者がやめた = 保存しない
        saved = self._save_current(show_message=True)
        if moved and not saved:
            # 移したのに設定を書けなかった = 画面の案内と実体が食い違う。黙らない。
            QMessageBox.warning(
                self, tr("取得データの置き場"),
                tr("取得データは移しましたが、設定を保存できませんでした。\n"
                   "もう一度「保存」を押してください。"))
        self._pending_work_dir_previous = None
        self._pending_legacy_cache_checked = None

    # 取得データの置き場の変更を適用する (ver17 resolve §4.1)。
    #
    # 戻り値: True  = 中身を移した / False = 変更なし・移さずに切り替える
    #         None  = 保存そのものを中止する (検証で弾いた / 利用者が「やめる」)
    def _apply_archive_work_dir_change(self):
        edit = getattr(self, "archive_work_dir_edit", None)
        if edit is None:
            return False
        text = edit.text().strip()
        error = work_dir_move.validate_input(text)
        if error:
            QMessageBox.warning(self, tr("取得データの置き場"), error)
            return None

        base = getattr(self, "_loaded_settings", None) or load_settings()
        old_dir = work_dir_move.current_work_dir(base)
        new_dir = work_dir_move.resolve_input(text)
        if work_dir_move.same_path(old_dir, new_dir):
            return False                # 変更なし (従来どおり保存するだけ)

        # 実行中は足元を変えない (§4.6)。書いている途中のファイルが行方不明になる。
        if callable(self._is_busy) and self._is_busy():
            QMessageBox.warning(
                self, tr("取得データの置き場"),
                tr("処理の実行中は取得データの置き場を変えられません。\n"
                   "終わってからもう一度お試しください。"))
            return None

        plan = work_dir_move.plan_move(old_dir, new_dir)
        error = work_dir_move.validate_change(old_dir, new_dir, plan["bytes"])
        if error:
            QMessageBox.warning(self, tr("取得データの置き場"), error)
            return None

        # 旧フォルダが空なら尋ねない (移すものが無い)。
        # トークンだけは引き継ぐ (ログアウトさせない / §6)。
        if not plan["files"] and not plan["cache"]:
            os.makedirs(new_dir, exist_ok=True)
            work_dir_move.copy_token(old_dir, new_dir)
            self._pending_work_dir_previous = ""
            _logger.info("取得データの置き場を変更しました (中身は空): %s → %s",
                         old_dir, new_dir)
            return False

        answer = self._ask_work_dir_move(old_dir, new_dir, plan)
        if answer == "cancel":
            return None
        if answer == "keep":
            # 移さない: 旧フォルダを見失わないよう覚え、次回起動で回収を尋ねる (§4.5)
            os.makedirs(new_dir, exist_ok=True)
            work_dir_move.copy_token(old_dir, new_dir)
            self._pending_work_dir_previous = old_dir
            self._pending_legacy_cache_checked = False
            _logger.info("取得データの置き場を変更しました (中身は移さない): %s → %s",
                         old_dir, new_dir)
            return False

        result = self._move_archive_work_dir(old_dir, new_dir, plan)
        if result is None or result.get("cancelled"):
            QMessageBox.information(
                self, tr("取得データの置き場"),
                tr("移動を取り消したため、元の場所に残しました。"))
            return None
        # 履歴とプロジェクト内のパスを張り替える (移動の完了条件 / §4.4)。
        # 失敗しても移動は成功とする (path_rel 併記のおかげで開ける)。
        work_dir_move.rewrite_paths(base, old_dir, new_dir)
        self._pending_work_dir_previous = ""
        self._report_work_dir_move(result)
        return True

    # 「移しますか?」の 3 択を尋ねる (ver17 resolve §4.1 ④)。
    # 戻り値: "move" / "keep" / "cancel"
    #
    # 既定は「移す」。置き場を変える動機は「取得データを空きのあるドライブへ置くこと」
    # であり、移さないと新旧 2 箇所に散らばるためである。取り消しもできる (§4.3)。
    def _ask_work_dir_move(self, old_dir, new_dir, plan):
        total = plan["bytes"] + plan["cache_bytes"]
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle(tr("取得データの置き場"))
        box.setText(tr("取得データの置き場を変えます。\n"
                       "今ある {size} のデータを新しい場所へ移しますか?",
                       size=disk.human(total)))
        box.setInformativeText(tr("今の場所 : {old}\n新しい場所 : {new}",
                                  old=old_dir, new=new_dir))
        move_button = box.addButton(tr("移す"), QMessageBox.YesRole)
        keep_button = box.addButton(tr("移さない"), QMessageBox.NoRole)
        box.addButton(tr("やめる"), QMessageBox.RejectRole)
        box.setDefaultButton(move_button)
        box.exec()
        clicked = box.clickedButton()
        if clicked is move_button:
            return "move"
        if clicked is keep_button:
            return "keep"
        return "cancel"

    # 進捗ダイアログを出しながら中身を移す (ver17 resolve §4.3)。
    #
    # 10〜25 GB のコピーになるため画面を固めない。実処理はワーカースレッドで走らせ、
    # ここはローカルのイベントループで終わりを待つ (保存処理の流れを分断しないため)。
    # 戻り値: move_contents の結果 (走らせられなければ None)
    def _move_archive_work_dir(self, old_dir, new_dir, plan):
        dialog = QProgressDialog(tr("取得データを移しています…"), tr("中止"),
                                 0, 100, self)
        dialog.setWindowTitle(tr("取得データの置き場"))
        dialog.setWindowModality(Qt.WindowModal)
        dialog.setMinimumDuration(0)
        dialog.setAutoClose(False)
        dialog.setAutoReset(False)
        dialog.setValue(0)

        worker = _WorkDirMoveWorker(old_dir, new_dir, plan, parent=self)
        outcome = {}
        worker.progress.connect(
            lambda percent, name: self._on_work_dir_move_progress(
                dialog, percent, name))
        worker.done.connect(outcome.update)
        dialog.canceled.connect(worker.cancel)

        loop = QEventLoop(self)
        worker.finished.connect(loop.quit)
        worker.start()
        loop.exec()
        dialog.close()
        return outcome or None

    # 進捗ダイアログの表示を更新する (キャンセル済みなら触らない)
    def _on_work_dir_move_progress(self, dialog, percent, name):
        if dialog.wasCanceled():
            return
        dialog.setValue(max(0, min(percent, 100)))
        dialog.setLabelText(tr("取得データを移しています…\n{name}", name=name))

    # 移動の結果を知らせる (ver17 resolve §4.3 / §8)
    def _report_work_dir_move(self, result):
        lines = [tr("取得データを移しました ({count} 件 / {size})",
                    count=result.get("moved", 0),
                    size=disk.human(result.get("bytes", 0)))]
        if result.get("failed"):
            lines.append(tr("移せなかったものが {count} 件あります "
                            "(元の場所に残っています)。",
                            count=len(result["failed"])))
        if result.get("left_behind"):
            lines.append(tr("元のフォルダが残っています: {path}",
                            path=result["left_behind"]))
        QMessageBox.information(self, tr("取得データの置き場"), "\n".join(lines))

    # 閉じたことを知らせる (ver9 resolve17 §4.5)。
    # 待ち合わせるワーカーは持たないため、通知だけ行う。
    def closeEvent(self, event):
        self.closed.emit()
        super().closeEvent(event)


# Whisper モデルのプロセス内キャッシュを解放する (resolve3 R6)
#
# subtitle_generator は faster-whisper を遅延 import するため軽いが、
# 設定画面が常に読み込む必要はないためここでも遅延 import する。
# 解放できなくても設定の保存は成功させる (次の書き出しが遅くなるだけ)。
def _release_whisper_models():
    try:
        from ..modules import subtitle_generator   # noqa: PLC0415 (遅延 import)

        subtitle_generator.release_models()
    except Exception:  # noqa: BLE001 (解放できなくても保存は成功させる)
        _logger.debug("Whisper モデルキャッシュの解放に失敗しました", exc_info=True)


# エントリーポイント
def main():
    app = QApplication(sys.argv)
    window = SettingsWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
