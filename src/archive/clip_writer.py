# TOP5 クリップの処理と結合 (request18 / resolve18 + テーマ演出 resolve19 + R2 一括フロー flow17)
# R2 (flow17): クリップごとに編集画面を出す方式をやめ、
#   ① prepare: 全クリップを 区間切り出し → 無音カット → 文字起こし し、タイムラインを用意。
#   ② 一括レビュー: 1つの結果画面 (ArchiveResultWindow) で全クリップの字幕・テーマを編集。
#   ③ burn: 各クリップを 字幕焼き込み → テーマ有りは intro/tag (resolve19) → 結合。
# 共有パイプライン (run_pipeline/subtitle_generator/silence_cutter) のロジックは変更せず、
# 標準関数を直接呼び出して prepare/burn を分割する。
# 全 VOD を文字起こしせず採用区間のみ処理する点は従来どおり。
import copy
import os
import shutil
import tempfile
import time

from ..exceptions import (
    AutoEditError,
    DiskSpaceError,
    FFmpegError,
    PipelineCancelled,
    TimelineError,
)
from ..i18n import tr
from ..modules import (
    comment_decor,
    concat_processor,
    ffmpeg_runner,
    loudness_normalizer,
    output_profile,
    silence_cutter,
    subtitle_generator,
    volume_analyzer,
    watermark_overlay,
)
from ..modules.subtitle_generator import _format_ass_time, _hex_to_ass_color
from ..pipeline.pipeline_context import PipelineContext
from ..services import points as points_service
from ..services import telemetry
from ..settings.settings_window import resolve_fonts_dir
from ..timeline import renderer
from ..timeline.timemap import TimeMap
from ..utils import stage_timer
from ..utils.logger import get_logger
from . import comment_match
from . import config
from . import cut_origin
from . import features
from . import timeline_builder as archive_timeline

_logger = get_logger(__name__)


# 認識の進捗が名乗る工程名 (resolve3 R9-4)。
# subtitle_generator が context.progress_subcallback へ渡す文言と一致させること。
# 一致しなくなった場合は「文字起こし中…（n%）」が出なくなるだけで、
# 進捗自体は工程名の表示へ落ちるため書き出しは壊れない。
_ASR_STEP_LABEL = "文字起こし"


# 出力ディレクトリを解決する (general.output_directory。未設定/不在なら入力と同じ場所)
def _resolve_output_dir(settings, input_path):
    out_dir = settings.get("general", {}).get("output_directory", "")
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
        return out_dir
    return os.path.dirname(os.path.abspath(input_path))


# 秒をファイル名に使える表記へ整形する (H-MM-SS。コロンは Windows で不可のため使わない)
def _fmt_ts(seconds):
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}-{m:02d}-{s:02d}"


# 区間 [start,end] を切り出す (ストリームコピーで高速に。焼き込み側で再エンコードされる)
# 再エンコードしないため、同じ入力・同じ引数なら出力は決定的になる。
# 保存したプロジェクトを開き直すときの素材復旧でも同じ関数を使う
# (ver3 resolve9 §3-1 / archive/project_resume.py)。
def cut_region(input_path, start, end, dest, ffmpeg_cfg):
    duration = max(end - start, 0.0)
    ffmpeg = ffmpeg_runner.get_ffmpeg_exe(ffmpeg_cfg)
    cmd = [
        ffmpeg, "-y",
        "-ss", f"{start:.3f}",
        "-i", input_path,
        "-t", f"{duration:.3f}",
        "-c", "copy",
        "-avoid_negative_ts", "make_zero",
        dest,
    ]
    ffmpeg_runner.execute(cmd, total_duration=duration)
    return dest


# ------------------------------------------------------------------
# イントロカードの素 (docs/error/fromUser/resolve.md §9-7)
# ------------------------------------------------------------------
#
# イントロカードはクリップ開始の buffer_sec 秒**手前**の映像から作る。この区間は
# クリップ素材 (vod_start 始まり) に入っていないため、従来は元 VOD だけが素だった。
# §6-6 で元 VOD を手放せるようにしたので、保存時にこの数秒だけ控えとして残し、
# 元 VOD が無くても同じイントロカードを作れるようにする。
# 長さは buffer_sec (既定 3 秒) ぶんだけで、素材 1 本 (数十〜百 MB) に比べて小さい。

# 控えのファイル名の末尾 (<素材フォルダ>/<media_id>_intro.mp4)。
# vod_retention も「自己完結の判定から除くもの」として要るため config に置いている。
INTRO_SOURCE_SUFFIX = config.INTRO_SOURCE_SUFFIX


# メディア 1 件ぶんのイントロ素材のパスを組む (素材フォルダが無ければ空文字)
def intro_source_path(media_dir, media_id):
    if not media_dir or not media_id:
        return ""
    return os.path.join(media_dir, f"{media_id}{INTRO_SOURCE_SUFFIX}")


# 既に在るイントロ素材のパスを返す (無ければ空文字)
def existing_intro_source(media_dir, media_id):
    path = intro_source_path(media_dir, media_id)
    if path and os.path.exists(path) and os.path.getsize(path) > 0:
        return path
    return ""


# イントロカードの素を元 VOD から切り出して残す (保存時に呼ぶ)
# clip_start   : クリップ開始の VOD 内の秒
# buffer_sec   : イントロの尺 (archive.intro_card.buffer_sec)
# source_origin_sec : vod_path の 0 秒が VOD の何秒目か (ver9 resolve5 §4.5)。
#                既定 0.0 = 元 VOD そのもの。区間だけ取り直した素材を渡すときは
#                その原点を指定する (clip_start は VOD 絶対秒のまま渡せる)。
# 戻り値: 書き出したパス / 作れなかった場合は None
#
# cut_region (-c copy) ではなく**再エンコード**する。-c copy はキーフレームまでしか
# 戻れないため、開始位置と尺が前後して「クリップ開始の直前 buffer_sec 秒」にならない。
# -ss を -i の前に置いた再エンコードはキーフレームから復号して捨てるため、
# フレーム正確に同じ区間が取れる (_build_intro_card が元 VOD から取るのと同じ区間)。
def export_intro_source(vod_path, clip_start, buffer_sec, dest, ffmpeg_cfg,
                        source_origin_sec=0.0):
    length = float(buffer_sec or 0.0)
    # 素材内の位置へ直す (元 VOD なら origin=0 で従来と同一)
    start = float(clip_start or 0.0) - float(source_origin_sec or 0.0) - length
    if length < 0.1 or start < 0.0:
        return None             # VOD の先頭でバッファを確保できない (イントロも出ない)
    if not vod_path or not os.path.exists(vod_path):
        return None
    ffmpeg = ffmpeg_runner.get_ffmpeg_exe(ffmpeg_cfg or {})
    os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
    cmd = [
        ffmpeg, "-y", "-hide_banner",
        "-ss", f"{start:.3f}",
        "-i", vod_path,
        "-t", f"{length:.3f}",
        *ffmpeg_runner.build_encode_options(ffmpeg_cfg or {}),
        dest,
    ]
    try:
        ffmpeg_runner.execute(cmd, total_duration=length,
                              ffmpeg_settings=ffmpeg_cfg or {})
    except DiskSpaceError:
        _remove_file(dest)
        raise                   # 容量不足は継続しない (resolve.md §6-9)
    except FFmpegError:
        # 作れなくても保存そのものは続ける (元 VOD があるうちは元 VOD から作れる)
        _logger.warning("イントロカードの素を作れませんでした (保存は続行します): %s", dest)
        _remove_file(dest)
        return None
    if not os.path.exists(dest) or os.path.getsize(dest) <= 0:
        _remove_file(dest)
        return None
    _logger.info("イントロカードの素を保存しました: %s (%.1f MB)",
                 dest, os.path.getsize(dest) / 1024 / 1024)
    return dest


def _remove_file(path):
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


# クリップ処理用の設定コピーを作る (OP/ED は付けない・出力は一時領域・無音カット/レビューは設定に従う)
# 再編集経路 (project_resume) からも同じ設定を作るため公開している (ver3 resolve9 §5.6)。
def build_clip_settings(settings, workdir, clip_pipe):
    clip_settings = copy.deepcopy(settings)
    general = clip_settings.setdefault("general", {})
    # OP/ED は各クリップには付けない (結合段階で1回だけ付ける / resolve18 §3-2)
    general["opening_enabled"] = False
    general["ending_enabled"] = False
    # 各クリップの出力は一時領域へ (最終結合まで出力先を汚さない)
    general["output_directory"] = workdir
    # 無音カット / テロップ編集画面の ON/OFF (既定 True = 要望どおり)
    clip_settings.setdefault("silence_cut", {})["enabled"] = bool(clip_pipe.get("silence_cut", True))
    clip_settings.setdefault("subtitle", {})["review_enabled"] = bool(clip_pipe.get("subtitle_review", True))
    return clip_settings


# ------------------------------------------------------------------
# テーマ演出 (resolve19)
# ------------------------------------------------------------------

# テーマ文字列を ASS の Dialogue Text 用に整形する (改行→\N。復帰は除去)
def _escape_ass_text(text):
    return str(text).replace("\r", "").replace("\n", "\\N")


# ass フィルタのオプション文字列を組み立てる (burn_subtitle と同一の2段階エスケープ)。
# 追加フォント(fonts_dir)があれば fontsdir を付けて libass に解決させる。
def _ass_filter_opt(ass_path, fonts_dir):
    safe = ass_path.replace("\\", "/").replace(":", "\\:")
    opt = f"ass='{safe}'"
    if fonts_dir and os.path.isdir(fonts_dir):
        safe_dir = fonts_dir.replace("\\", "/").replace(":", "\\:")
        opt += f":fontsdir='{safe_dir}'"
    return opt


# 不透明度(0..1)を ASS のアルファ2桁HEX へ変換する (00=不透明 / FF=透明)
def _alpha_hex(opacity):
    clamped = max(0.0, min(1.0, opacity))
    a = int(round((1.0 - clamped) * 255))
    return f"{a:02X}"


# 出力キャンバス寸法(W,H)と fps を ffmpeg 設定から取得する
def _canvas(ffmpeg_cfg):
    w = int(ffmpeg_cfg.get("output_width", 1920))
    h = int(ffmpeg_cfg.get("output_height", 1080))
    fps = ffmpeg_runner.get_output_fps(ffmpeg_cfg)
    return w, h, fps


# ASS の PlayRes に使う基準キャンバスを返す (resolve3 R2 の付帯対応)
#
# イントロカードの title_font_size / タグの tag_font_size は**絶対 px** で、
# 1080p を前提に調整された値である。PlayRes を素材等倍の実キャンバスに合わせると
# 720p では文字が 1.5 倍になるため、PlayRes は基準キャンバスへ固定し、
# libass の相似変換に任せる。実フレーム寸法 (_normalize_chain / -s) は実キャンバスのまま。
# 1080p 以上では基準 = 実キャンバスになり、従来と完全に同一の ASS を書く。
def _ass_canvas(ffmpeg_cfg, w, h):
    ref_h = output_profile.reference_height(ffmpeg_cfg)
    if h <= 0 or ref_h <= 0 or h >= ref_h:
        return w, h
    scale = h / float(ref_h)
    return max(int(w / scale) // 2 * 2, 2), ref_h


# 出力キャンバスへ正規化する scale+pad+setsar チェーンを返す (アスペクト維持・中央寄せ)
def _normalize_chain(w, h):
    return (
        f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
        f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1"
    )


# イントロカードの中央テーマ ASS を書き出す (an5 中央・大サイズ / resolve19 §4.4)
def _write_intro_ass(path, theme, card, subtitle_cfg, w, h, end_sec):
    font = card["title_font_family"] or subtitle_cfg.get("font_family", "Yu Gothic UI")
    size = card["title_font_size"]
    primary = _hex_to_ass_color(card["title_color"])
    end = _format_ass_time(end_sec)
    text = _escape_ass_text(theme)
    content = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {w}\nPlayResY: {h}\n"
        "WrapStyle: 0\nScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, "
        "Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Title,{font},{size},{primary},&H00000000,&H00000000,"
        "-1,0,0,0,100,100,0,0,1,3,0,5,0,0,0,1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        f"Dialogue: 0,0:00:00.00,{end},Title,,0,0,0,,{text}\n"
    )
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    return path


# 左上テーマタグの ASS を書き出す (an7 左上・小サイズ・半透明背景 / resolve19 §4.5)
def _write_tag_ass(path, theme, card, subtitle_cfg, w, h, end_sec):
    font = card["tag_font_family"] or subtitle_cfg.get("font_family", "Yu Gothic UI")
    size = card["tag_font_size"]
    primary = _hex_to_ass_color(card["tag_color"])
    # 背景の不透明度>0 のときは不透明ボックス(BorderStyle=3)で背景を敷き可読性を確保する。
    # 0 以下なら縁取り(BorderStyle=1)のみとする。
    if card["tag_bg_opacity"] > 0:
        back = f"&H{_alpha_hex(card['tag_bg_opacity'])}000000"
        border_style, outline = 3, 0
    else:
        back = "&H00000000"
        border_style, outline = 1, 2
    end = _format_ass_time(end_sec)
    text = _escape_ass_text(theme)
    ml, mv = card["tag_margin_l"], card["tag_margin_v"]
    content = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {w}\nPlayResY: {h}\n"
        "WrapStyle: 2\nScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, "
        "Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Tag,{font},{size},{primary},&H00000000,{back},"
        f"-1,0,0,0,100,100,0,0,{border_style},{outline},0,7,{ml},0,{mv},1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        f"Dialogue: 0,0:00:00.00,{end},Tag,,0,0,0,,{text}\n"
    )
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    return path


# イントロカード(既定1.5秒)を生成する (resolve19 §4.4)。
# 元 VOD の [max(0,start-buffer), start] を切り出し、出力キャンバスへ正規化した上で
# ブラー+黒帯(全幅・上下余白)+中央テーマを焼く。バッファを確保できない(素材端)なら None。
def _build_intro_card(source, clip_start, theme, card, subtitle_cfg,
                      ffmpeg_cfg, fonts_dir, workdir, index, intro_source="",
                      gain_db=None):
    start_buf = max(0.0, clip_start - card["buffer_sec"])
    length = clip_start - start_buf
    # ここへ来る時点でテーマは必ず入っている (_decorate_clip がテーマ無しを弾く)。
    # 作れなかったことは「入力したのにカードが出ない」結果に直結するため、
    # 黙って省かず WARNING で残す (ver9 resolve12 §3.7)。
    if length < 0.1:
        _logger.warning("clip%d: 開始前バッファを確保できないためイントロを省略", index)
        return None
    # 素は ① 元 VOD (新規実行。VOD 内の時刻で切る) → ② 保存しておいた控え
    # (元 VOD を手放した後。既にその区間だけが入っているため先頭から取る) の順
    # (docs/error/fromUser/resolve.md §9-7)。
    if source and os.path.exists(source):
        input_args = ["-ss", f"{start_buf:.3f}", "-i", source, "-t", f"{length:.3f}"]
    elif intro_source and os.path.exists(intro_source):
        _logger.info("clip%d: 保存しておいたイントロ素材を使います: %s",
                     index, os.path.basename(intro_source))
        input_args = ["-i", intro_source, "-t", f"{length:.3f}"]
    else:
        _logger.warning(
            "clip%d: 元 VOD もイントロ素材が無いためイントロカードを省略します "
            "(元 VOD: %s)", index, source)
        return None
    w, h, fps = _canvas(ffmpeg_cfg)
    # PlayRes は基準キャンバス / 実フレームは実キャンバス (resolve3 R2 の付帯対応)
    ass_w, ass_h = _ass_canvas(ffmpeg_cfg, w, h)
    ass_path = os.path.join(workdir, f"intro{index}.ass")
    _write_intro_ass(ass_path, theme, card, subtitle_cfg, ass_w, ass_h, length)
    filter_spec = (
        f"{_normalize_chain(w, h)},"
        f"gblur=sigma={card['blur_sigma']},"
        f"drawbox=x=0:y={card['margin_top_px']}:w=iw:"
        f"h=ih-{card['margin_top_px']}-{card['margin_bottom_px']}:"
        f"color={card['box_color']}@{card['box_opacity']}:t=fill,"
        f"fps={fps},"
        f"{_ass_filter_opt(ass_path, fonts_dir)}"
    )
    out = os.path.join(workdir, f"intro{index}.mp4")
    ffmpeg = ffmpeg_runner.get_ffmpeg_exe(ffmpeg_cfg)
    cmd = [
        ffmpeg, "-y", "-hide_banner",
        *input_args,
        "-vf", filter_spec,
    ]
    if card["mute_intro"]:
        # 音声ストリームは残しつつ無音化する (結合時の音声ストリーム整合を保つ)
        cmd += ["-af", "volume=0"]
    elif card.get("match_body_level", True) and gain_db is not None:
        # イントロは元 VOD から直接切り出すため正規化を通らない。
        # 本編に掛けた線形ゲインと同じ量を掛け、本編と連続した音量にする
        # (docs/quality/resolve1.md §4.3 F8)。
        # 3 秒では loudnorm の測定自体が信頼できないため、測り直さず本編の値を流用する。
        cmd += ["-af", f"volume={float(gain_db):.2f}dB"]
        _logger.info("clip%d: イントロへ本編と同じゲイン %+.2f dB を適用 (F8)",
                     index, float(gain_db))
    cmd += [
        *ffmpeg_runner.build_encode_options(ffmpeg_cfg),
        "-fps_mode", "cfr", "-r", str(fps),
        out,
    ]
    ffmpeg_runner.execute(cmd, total_duration=length, ffmpeg_settings=ffmpeg_cfg)
    _logger.info("clip%d: イントロカード生成 (%.2fs, テーマ=%s)", index, length, theme)
    return out


# 本編クリップの全長に左上テーマタグを焼く (resolve19 §4.5)。
# 出力キャンバスへ正規化しつつタグを重ねる (タグ尺=本編の実尺)。
def _build_tag_overlay(body_in, theme, card, subtitle_cfg,
                       ffmpeg_cfg, fonts_dir, workdir, index):
    w, h, fps = _canvas(ffmpeg_cfg)
    # PlayRes は基準キャンバス / 実フレームは実キャンバス (resolve3 R2 の付帯対応)
    ass_w, ass_h = _ass_canvas(ffmpeg_cfg, w, h)
    duration = ffmpeg_runner.probe_duration(body_in, ffmpeg_cfg)
    ass_path = os.path.join(workdir, f"tag{index}.ass")
    _write_tag_ass(ass_path, theme, card, subtitle_cfg, ass_w, ass_h, duration)
    filter_spec = (
        f"fps={fps},{_normalize_chain(w, h)},"
        f"{_ass_filter_opt(ass_path, fonts_dir)}"
    )
    out = os.path.join(workdir, f"clip{index}_tagged.mp4")
    ffmpeg = ffmpeg_runner.get_ffmpeg_exe(ffmpeg_cfg)
    cmd = [
        ffmpeg, "-y", "-hide_banner",
        "-i", body_in,
        "-vf", filter_spec,
        *ffmpeg_runner.build_encode_options(ffmpeg_cfg),
        "-fps_mode", "cfr", "-r", str(fps),
        out,
    ]
    ffmpeg_runner.execute(cmd, total_duration=duration, ffmpeg_settings=ffmpeg_cfg)
    _logger.info("clip%d: 左上テーマタグを焼き込み", index)
    return out


# 焼き込み済みクリップにテーマ演出を適用する (resolve19)。
# テーマ有り: [イントロ?, タグ付き本編] を返す。テーマ無し/機能無効: [out] を返す。
# 戻り値: (parts, body) — parts=結合用の時系列パーツ列 / body=個別出力用の本編パス。
# 演出の途中失敗はクリップ全損を避けるため握りつぶし、可能な範囲で継続する。
def _decorate_clip(source, out, clip, theme, card, subtitle_cfg,
                   ffmpeg_cfg, fonts_dir, workdir, gain_db=None):
    index = clip["index"]
    if not theme or not card["enabled"]:
        return [out], out
    # 左上タグ (本編全長)
    try:
        body = _build_tag_overlay(out, theme, card, subtitle_cfg,
                                  ffmpeg_cfg, fonts_dir, workdir, index)
    except (PipelineCancelled, DiskSpaceError):
        # 中止と容量不足は「継続してはいけない」失敗なので必ず貫通させる (resolve3 R9-6)
        raise
    except Exception:  # noqa: BLE001 (演出失敗で本編を失わない)
        _logger.exception("clip%d: タグ焼き込みに失敗 → 素の本編で継続", index)
        return [out], out
    # イントロカード (開始前 buffer_sec)
    try:
        intro = _build_intro_card(source, clip["start"], theme, card, subtitle_cfg,
                                  ffmpeg_cfg, fonts_dir, workdir, index,
                                  intro_source=clip.get("intro_source", ""),
                                  gain_db=gain_db)
    except (PipelineCancelled, DiskSpaceError):
        # 中止と容量不足は「継続してはいけない」失敗なので必ず貫通させる (resolve3 R9-6)
        raise
    except Exception:  # noqa: BLE001
        _logger.exception("clip%d: イントロ生成に失敗 → タグ付き本編のみで継続", index)
        intro = None
    parts = [intro, body] if intro else [body]
    return parts, body


# ------------------------------------------------------------------
# prepare フェーズ (R2 flow17): 全クリップを切り出し→無音カット→文字起こし
# ------------------------------------------------------------------

# VOD 全体を 1 回だけ解析し、全クリップで共有する値を返す (docs/quality/resolve1.md F7/F9)
#
# 従来はクリップごとに
#   ・カット閾値 (analyze_min_speech_db)
#   ・ラウドネス  (loudnorm 1 パス目)
# を測り直していた。短いクリップでは測定区間が少なく閾値が崩壊しやすく (§2.2 A8)、
# ラウドネスはクリップごとに -14 LUFS へ揃うため盛り上がりの差が潰れていた (§4.2 E1)。
#
# 1 本にまとめて出力する運用では「VOD 全体で 1 回」が正しい (§9.1 Q3)。
# 戻り値: {"cut_db": int|None, "measured": dict|None}
#   どちらも取れなければ None を入れ、呼び出し側はクリップ単位へ落ちる (安全側)。
# used  : 採用クリップ [{"start","end",...}] (resolve3 R7)。
#         渡すとラウドネスを採用区間だけで測る (出力に入るのはこの部分だけ)。
# scan  : 採点で測った全長 1 パス解析の結果 (resolve3 R5)。
#         測定条件が今の設定と一致すれば、音量解析を測り直さない。
# progress_cb: callable(ratio 0..1, label) (resolve3 R9-3)。
#         従来は 0% 固定で数分止まって見えていた。
def analyze_vod(input_path, settings, progress_cb=None, used=None, scan=None,
                cancel_cb=None):
    pipe = config.clip_pipeline_config(settings)
    result = {"cut_db": None, "measured": None}

    if pipe["cut_db_scope"] == "vod":
        if progress_cb:
            progress_cb(0.0, tr("音量解析 (VOD 全体)"))
        try:
            analysis = volume_analyzer.analyze_min_speech_db(
                input_path, settings, scan=scan)
        except (PipelineCancelled, DiskSpaceError):
            # 中止と容量不足は「継続してはいけない」失敗なので必ず貫通させる (resolve3 R9-6)
            raise
        except Exception:  # noqa: BLE001 (失敗してもクリップ単位へ落ちる)
            _logger.exception("VOD 全体の音量解析に失敗 → クリップごとの解析へ落ちます")
        else:
            measured_db = analysis.get("min_db")
            if measured_db is not None:
                result["cut_db"] = int(measured_db)
                _logger.info(
                    "VOD 全体のカット閾値 %d dB を全クリップで共有 (測定 %d/%d 区間 / F7)",
                    result["cut_db"], analysis.get("measured_count", 0),
                    analysis.get("region_count", 0))

    if pipe["loudness_scope"] == "vod":
        cfg = loudness_normalizer.loudness_config(settings)
        ffmpeg_cfg = settings.get("ffmpeg", {})
        if cfg["enabled"] and cfg["two_pass"]:
            # 進捗の文言は実際に測るときだけ出す。音量調節を切っていると
            # (設定画面の「音量調節」/ ver9 request1) 何もしないため出さない。
            if progress_cb:
                progress_cb(0.3, tr("ラウドネス解析 (VOD 全体)"))
            try:
                duration = ffmpeg_runner.probe_duration(input_path, ffmpeg_cfg)
            except Exception:  # noqa: BLE001 (進捗の総尺は取れなくてもよい)
                duration = 0.0
            # 採用区間だけを測る (resolve3 R7)。ranges=None なら従来どおり全長。
            ranges = [(float(c["start"]), float(c["end"])) for c in (used or [])
                      if float(c.get("end", 0)) > float(c.get("start", 0))]
            measured = loudness_normalizer.measure_loudness(
                input_path, cfg, ffmpeg_cfg, duration,
                on_progress=((lambda ratio, _kv: progress_cb(0.3 + ratio * 0.7,
                                                             tr("ラウドネス解析 (VOD 全体)")))
                             if progress_cb else None),
                ranges=ranges or None, cancel_cb=cancel_cb)
            if measured is None:
                _logger.warning(
                    "VOD 全体のラウドネス測定に失敗 → クリップごとの測定へ落ちます")
            else:
                result["measured"] = measured
                _logger.info(
                    "VOD 全体のラウドネス I=%.1f LUFS を全クリップで共有 (F9)",
                    measured["input_i"])
    if progress_cb:
        progress_cb(1.0, tr("音量解析 (VOD 全体)"))
    return result


# 音量解析でクリップごとのカット閾値を確定する (pipeline_runner._apply_volume_analysis の
# ダイアログ無し版)。測定した最低dBをそのまま last_cut_db へ採用し、確認ダイアログは出さない。
# clip_settings は deepcopy のため setting.json の保存値は変更しない (当該実行のみ有効)。
# saved_db: 元設定の保存済み閾値。解析失敗/算出不能時はこの値へ戻して無音カットへ進む
# (前クリップの測定値を引きずらないため毎回リセットする)。
def _apply_volume_analysis(prepared_path, clip_settings, saved_db, index,
                           fixed_db=None, scope="per_clip"):
    # 無音カット無効時は閾値確認自体が不要のためスキップ (クリップ用と同一ルール)
    if not clip_settings.get("silence_cut", {}).get("enabled", True):
        return
    va_cfg = clip_settings.setdefault("volume_analysis", {})
    # 機能無効時は保存済み閾値のまま (クリップ用と同一ルール)
    if not va_cfg.get("enabled", True):
        return
    if saved_db is not None:
        va_cfg["last_cut_db"] = int(saved_db)

    # VOD 全体で 1 回測った閾値を共有する (F7)。クリップ間でカットの強さが揃う。
    if scope == "vod" and fixed_db is not None:
        va_cfg["last_cut_db"] = int(fixed_db)
        _logger.info("clip%d: VOD 全体のカット閾値 %d dB を使用 (F7)", index, int(fixed_db))
        return
    # 保存済みの値を固定で使う (F7 "saved")
    if scope == "saved":
        _logger.info("clip%d: 保存済みカット閾値 %s dB を使用 (F7)", index, saved_db)
        return
    try:
        analysis = volume_analyzer.analyze_min_speech_db(prepared_path, clip_settings)
    except (PipelineCancelled, DiskSpaceError):
        # 中止と容量不足は「継続してはいけない」失敗なので必ず貫通させる (resolve3 R9-6)
        raise
    except Exception:  # noqa: BLE001 (解析失敗でクリップを失わない → 保存値で継続)
        _logger.exception("clip%d: 音量解析に失敗 → 保存済み閾値で継続", index)
        return
    measured = analysis.get("min_db")
    if measured is None:
        _logger.info("clip%d: 最低dBを算出できず → 保存済み閾値 %s dB で継続", index, saved_db)
        return
    va_cfg["last_cut_db"] = int(measured)
    _logger.info(
        "clip%d: 音量解析によりカット閾値 %d dB を採用 (測定 %d/%d 区間・ダイアログ無し)",
        index, measured, analysis.get("measured_count", 0), analysis.get("region_count", 0),
    )


# 無音カットを最小 PipelineContext で実行する (extract_mode/fade/batch 等の既存挙動を流用)。
# silence_cut.enabled=false のときは元パスをそのまま返す。
# 戻り値: (無音カット後パス, クリップ内の残す区間 or None)
#   残す区間は Resolve 出力のカット編集点として結果画面へ引き継ぐ (resolve20 §5.4 案①)。
#   無音カット無効時は None (= 区間全長) となり、字幕時間と生クリップ区間が一致する。
#
# 【従来画面経路 (timeline_review=false) 専用】
# Timeline 経路は実カットせず _prepare_edit_points を使う。実カット後ファイルへ音声認識すると
# 区間ごとの CFR 量子化と AAC プライミングが累積し、Timeline の軸と字幕がズレるため
# (docs/error/20260811/resolve.md §2-3)。
def _silence_cut(raw, clip_settings, clip_dir, protect=None):
    ctx = PipelineContext(input_path=raw, settings=clip_settings, working_dir=clip_dir)
    # 保護区間 (カテゴリー規則 / ver15 resolve1 §7.2)。素材内の秒で渡す
    ctx.set_protect_ranges(protect)
    silence_cutter.run(ctx)
    return ctx.current_video_path(), ctx.keep_segments()


# Timeline 経路の準備: 実カットせず編集点と字幕を得る (docs/error/20260811/resolve.md §4-3)
#
# クリップ用 (pipeline_runner._run_timeline) と同じ 2 段構えにすることで、
# 字幕の時刻を「残す区間を詰めた理想の軸」= build_archive_timeline が V1/A1 を並べる軸
# と一致させる。実カット後ファイルに対して認識すると、区間ごとの CFR 量子化と
# AAC プライミングが累積して後方ほど字幕が遅れる (§2-3)。
#
# profile は縦動画のとき字幕設定を縦用へ切り替えるために認識前へ渡す。
# 戻り値: (keep_segments, items, 素材尺)
#   keep_segments : normalized 相対の残す区間。無音カット無効時は全長 1 区間
#   items         : [{"start","end","text","use","role","font","font_size"}]
#
# protect : 「無音でも必ず残す」区間 [(start, end), ...] (**素材内の秒** /
#   ver15 resolve1 §7.2)。無音判定と和集合を取るため、この中の無音は切られない。
#
# vod_meta: 配信タイトル・カテゴリー {"title","game"} (ver15 resolve1 §3.4)。
#   subtitle.initial_prompt_from_vod が true のとき、文字起こしの initial_prompt の
#   先頭へ入る。固有名詞の誤認識を減らすための種であり、無ければ従来と同一。
def _prepare_edit_points(normalized, clip_settings, clip_dir, profile,
                         asr_progress_cb=None, protect=None, vod_meta=None):
    # 中間物は clip_dir (= workdir 配下) に置き、write_clips の TemporaryDirectory へ
    # 後始末を任せる (_render_clips の PipelineContext と同じ扱い。cleanup は呼ばない)。
    #
    # 認識の進捗をクリップの帯へ流す (resolve3 R9-4)。
    # 外側が帯を割り当てているため単一工程として扱う。
    ctx = PipelineContext(
        input_path=normalized, settings=clip_settings, working_dir=clip_dir,
        # 工程名も渡す。受け手が文字起こしの比率だけを帯へ写すために要る。
        progress_callback=asr_progress_cb)
    ctx.use_single_step()
    ctx.output_profile = profile
    ctx.set_protect_ranges(protect)
    # 配信タイトル・カテゴリーを文字起こしへ渡す (ver15 resolve1 §3.4)
    ctx.vod_title = str((vod_meta or {}).get("title", "") or "")
    ctx.vod_game = str((vod_meta or {}).get("game", "") or "")
    keep_segments, meta = silence_cutter.detect_edit_points(ctx)
    with stage_timer.timed("文字起こし"):
        items, _eff_cfg = subtitle_generator.recognize_for_timeline(ctx, keep_segments)
    source_duration = float(meta.get("source_duration_sec") or 0.0)
    kept = sum(float(e) - float(s) for s, e in keep_segments)
    _logger.info(
        "編集点準備: 残す区間 %d 件 / 想定尺 %.2fs (素材 %.2fs)",
        len(keep_segments), kept, source_duration,
    )
    return keep_segments, items, source_duration


# 文字起こし→表示タイミング整形で編集用タイムライン(items)を得る (subtitle_generator 標準関数)。
# subtitle 無効/エンジン無しは空。失敗時も空で継続(クリップ全損を避ける)。
#
# 【従来画面経路 (timeline_review=false) 専用】
# 実カット後クリップ (prepared_path) の時間軸で認識するため、結果画面のプレビューとは
# 一致するが Timeline の軸とは一致しない。Timeline 経路は _prepare_edit_points を使う。
def _transcribe(prepared_path, settings, eff_cfg):
    if not eff_cfg.get("enabled", True):
        return []
    text_source = subtitle_generator.resolve_text_source(settings, eff_cfg)
    if text_source is None:
        return []
    language = eff_cfg.get("language", "ja")
    try:
        with stage_timer.timed("文字起こし"):
            timeline = text_source.extract(prepared_path, language)
    except (PipelineCancelled, DiskSpaceError):
        # 中止と容量不足は「継続してはいけない」失敗なので必ず貫通させる (resolve3 R9-6)
        raise
    except Exception:  # noqa: BLE001 (文字起こし失敗でクリップを失わない)
        _logger.exception("文字起こしに失敗 → 空字幕で継続")
        return []
    max_hold = float(eff_cfg.get("display_max_hold_sec", 2.0))
    min_dur = float(eff_cfg.get("display_min_duration_sec", 0.5))
    timeline = subtitle_generator.adjust_display_timing(timeline, max_hold, min_dur)
    # 編集画面用 items (全件 use=True, 役割は既定=配信者)
    return [
        {"start": e["start"], "end": e["end"], "text": e["text"],
         "use": True, "role": "streamer"}
        for e in timeline
    ]


# 保護区間を VOD 絶対秒 → 素材内の秒へ直す (ver15 resolve1 §7.2.2)
#
# origin は cut_origin.measure で実測した「素材の先頭に当たる VOD 時刻」。
# 素材より前に掛かる分は切り落とし、素材の外に出る分は silence_cutter が
# 実測の尺でクランプする (ここでは尺を測らない)。
# keep_rules.protect_silence_cut が false のときは何も返さない (切り戻し用)。
#
# media_end_vod_sec を渡すと、**この素材と重なっていない保護区間は落とす**
# (docs/error/20261204/resolve.md R4)。渡さないと従来どおり全部返す
# (素材の尺を測りに行かない経路のため)。重なっていない区間を渡しても
# silence_cutter 側でクランプされて無害だが、「clipN 保護区間 1 件」が
# 全クリップに出てどこで効いたのか読めなくなっていた。
def _protect_for_media(protect_ranges, origin, settings, media_end_vod_sec=None):
    if not protect_ranges:
        return []
    if not config.keep_rules_config(settings)["protect_silence_cut"]:
        return []
    base = float(origin or 0.0)
    limit = (float(media_end_vod_sec)
             if media_end_vod_sec is not None else None)
    out = []
    for start, end in protect_ranges:
        if limit is not None and (float(end) <= base or float(start) >= limit):
            continue            # この素材と重なっていない
        local_start = max(float(start) - base, 0.0)
        local_end = float(end) - base
        if local_end - local_start > 0.0:
            out.append((local_start, local_end))

    return out


# セクション 1 件を下ごしらえする (切り出し→正規化→音量解析→編集点検出→文字起こし)。
# _prepare_clips のループ本体をそのまま切り出したもの。初回構築と、編集画面からの
# セクション追加 (ver3 resolve13 §5.4) で同じ処理を使うために公開する。
# 書き写すと片方だけ直されて挙動が割れるため、必ずこの関数を経由すること。
#
# clip         : {"index","start","end","score"} (start/end は元動画の秒)
# use_timeline : True  = Timeline 経路。実カットせず編集点だけを求める
#                False = 従来画面経路。実カットしてから認識する
# progress_cb  : callable(工程名) — 呼び出し側が進捗率と文言を組み立てる
# saved_db     : 元設定の保存済みカット閾値 (None なら settings から引く)
# 戻り値: prepared 1 件ぶんの辞書 (_prepare_clips の要素と同一構成)
# asr_progress_cb: 文字起こしの実比率 (0..1) を受け取るコールバック (resolve3 R9-4)
# comments     : comment_source.normalize_comments 済みのチャット
#                (R4 / ver14 resolve1 §4.4)。渡すと配信者が読み上げた所を探し、
#                テロップへコメント枠の候補を印として付ける。None なら従来と同一。
# protect_ranges: カテゴリー規則で決まった保護区間 [(start, end), ...]
#                (**VOD の絶対秒**)。素材内の秒へ直してから無音カットへ渡す
#                (ver15 resolve1 §7.2.2)。None なら従来と同一。
# vod_meta      : 配信タイトル・カテゴリー {"title","game"} (ver15 resolve1 §3.4)。
#                 文字起こしの initial_prompt の種にする。
def prepare_one_clip(input_path, settings, clip_settings, clip, ffmpeg_cfg, workdir,
                     use_timeline=False, progress_cb=None, saved_db=None,
                     vod_analysis=None, source_origin_sec=0.0, asr_progress_cb=None,
                     comments=None, protect_ranges=None, vod_meta=None):
    subtitle_cfg = clip_settings.get("subtitle", {})
    vertical_cfg = settings.get("vertical", {})
    if saved_db is None:
        saved_db = settings.get("volume_analysis", {}).get("last_cut_db")
    # VOD 全体の解析結果 (F7 / F9)。未指定ならクリップ単位で測る (従来)。
    vod = vod_analysis or {}
    pipe = config.clip_pipeline_config(settings)

    if progress_cb:
        progress_cb(tr("音声正規化"))
    # クリップ専用の作業サブフォルダ (無音カット出力名の衝突を防ぐ)
    clip_dir = os.path.join(workdir, f"clip{clip['index']}")
    os.makedirs(clip_dir, exist_ok=True)
    raw = os.path.join(clip_dir, "raw.mp4")
    # clip の start/end は**元 VOD の絶対秒**。input_path が区間だけ取り直した素材の
    # ときは、その原点ぶん平行移動して素材内の位置へ直す (ver9 resolve5 §4.5)。
    # entry へ入れる start/end は絶対秒のままにすること (vod_start/vod_end として
    # 保存され、素材の復元に使われる唯一のキーであるため)。
    origin = float(source_origin_sec or 0.0)
    cut_region(input_path, clip["start"] - origin, clip["end"] - origin, raw, ffmpeg_cfg)
    # -c copy の切り出しは要求位置ちょうどでは始まらない。シーク点と要求位置の
    # 間を捨てられないため、素材の先頭は**その手前** (Twitch VOD なら最大 1 GOP
    # ≒ 2 秒) になる (archive/cut_origin.py)。
    # 「素材内の秒 → VOD の秒」の原点はここで実測した値だけが正しく、
    # clip["start"] をそのまま使うと最大 1 GOP ずれる
    # (docs/request/ver13/resolve2.md §3)。測れなければ要求位置が返り、処理は止まらない。
    media_vod_start = origin + cut_origin.measure(
        input_path, clip["start"] - origin, ffmpeg_cfg)
    # 保護区間を素材内の秒へ直す (ver15 resolve1 §7.2.2)。
    # 素材の先頭は media_vod_start 秒に当たる (clip["start"] を使うと最大 1 GOP ずれる)。
    # 素材の尾側のはみ出しは silence_cutter が実測の尺でクランプする。
    protect_local = _protect_for_media(protect_ranges, media_vod_start, settings,
                                       media_end_vod_sec=clip["end"])
    # 音声解析・正規化: クリップの最初の編集として YouTube 向けラウドネスへ揃える
    # (resolve22 §5.4。スキップ/失敗時は raw がそのまま返るため分岐不要)
    #
    # loudness_scope="vod" のときは VOD 全体で測った実測値を渡し、
    # 全クリップへ同じゲインを掛ける。クリップごとに -14 LUFS へ揃えると
    # 静かな場面と山場が同じ音量になり、切り抜きの起伏が消えるため
    # (docs/quality/resolve1.md §4.2 E1 / §9.1 Q3)。
    loudness_details = {}
    normalized = loudness_normalizer.normalize_file(
        raw, os.path.join(clip_dir, "normalized.mp4"), settings,
        details=loudness_details,
        measured_override=(vod.get("measured")
                           if pipe["loudness_scope"] == "vod" else None))
    # 音量解析: 正規化後のクリップからカット閾値を確定する (ダイアログ無し)
    if progress_cb:
        progress_cb(tr("音量解析"))
    _apply_volume_analysis(normalized, clip_settings, saved_db, clip["index"],
                           fixed_db=vod.get("cut_db"),
                           scope=pipe["cut_db_scope"])
    if use_timeline:
        # Timeline 経路: 実カットしない。字幕の時間軸を Timeline の軸へ一致させる (§4-2)
        if progress_cb:
            progress_cb(tr("編集点検出・文字起こし"))
        # 出力プロファイルは寸法しか見ないため、実カット前の normalized で判定できる
        # (extract_segment はスケーリングしないため実カット後と同値)。
        profile = output_profile.resolve_output_profile(normalized, settings)
        eff_cfg = subtitle_generator.build_effective_subtitle_cfg(
            subtitle_cfg, vertical_cfg, profile)
        # 実カット後ファイルは作らない (参照するのは従来画面だけのため)
        prepared_path = ""
        keep_segments, items, normalized_duration = _prepare_edit_points(
            normalized, clip_settings, clip_dir, profile,
            asr_progress_cb=asr_progress_cb, protect=protect_local,
            vod_meta=vod_meta)
    else:
        # 従来画面経路: 実カット後クリップをプレビュー・焼き込みに使う
        if progress_cb:
            progress_cb(tr("文字起こし"))
        prepared_path, keep_segments = _silence_cut(normalized, clip_settings, clip_dir,
                                                   protect=protect_local)
        profile = output_profile.resolve_output_profile(prepared_path, settings)
        eff_cfg = subtitle_generator.build_effective_subtitle_cfg(
            subtitle_cfg, vertical_cfg, profile)
        items = _transcribe(prepared_path, settings, eff_cfg)
        normalized_duration = ffmpeg_runner.probe_duration(normalized, ffmpeg_cfg)

    # 配信者が読み上げたチャットをコメント枠の候補にする (R4 / ver14 resolve1 §4)
    _mark_read_aloud(items, comments, settings, keep_segments, media_vod_start,
                     clip["index"])

    entry = {
        "index": clip["index"], "start": clip["start"], "end": clip["end"],
        "score": clip.get("score", 0.0),
        # Timeline 経路では空文字。参照するのは従来画面 (_burn_one / 結果画面プレビュー) だけ
        "prepared_path": prepared_path, "profile": profile,
        "eff_cfg": eff_cfg, "items": items,
        # クリップ内の無音カット編集点 (Resolve 出力用の一時データ / resolve20 §5.4)
        "keep_segments": keep_segments,
        # Timeline 編集の素材 (無音カット前・正規化済み / ver3 resolve5 §3-2)。
        # 実カット後の prepared_path と違い、切った区間を編集画面で戻せる。
        "normalized_path": normalized,
        "normalized_duration": normalized_duration,
        # 素材が正規化を通ったか (ver3 resolve9 §3-1)。normalize_file は
        # 無効・音声無し・測定失敗のとき入力パスをそのまま返すためパスで判別できる。
        # 開き直すときに音声サイドカーを貼るかどうかの判断に使う。
        "media_role": "normalized" if normalized != raw else "original",
        # 本編へ実際に掛かった正規化ゲイン (dB / docs/quality/resolve1.md §4.3 F8)。
        # イントロカードは元 VOD から直接切り出して正規化を通らないため、
        # 同じゲインを掛けて本編と連続した音量にする。
        # 線形で適用できなかった (ダイアログへ落ちた) 場合は None = 従来どおり素の音量。
        "gain_db": loudness_details.get("gain_db"),
        # ストリームマーカー由来を含むセクションか (ver3 resolve16 §5.8)。
        # Timeline の clip_meta まで運び、保存プロジェクトにも残す。
        "marker": bool(clip.get("marker")),
        "marker_labels": list(clip.get("marker_labels") or []),
        # カテゴリーの保護区間を含むセクションか / その種類 (ver15 resolve1 §7.5)。
        # 編集画面で「なぜ残っているか」が分かるように clip_meta まで運ぶ。
        "keep": bool(clip.get("keep")),
        "keep_labels": list(clip.get("keep_labels") or []),
        # この素材へ実際に掛けた保護区間 (素材内の秒)。無音カットを掛けなかった所
        "protect_ranges": list(protect_local or []),
        # 素材の先頭に当たる VOD 時刻 (実測)。素材の復元情報 (archive.media の
        # vod_start) はこれを使う (docs/request/ver13/resolve2.md §3.3)。
        "media_vod_start": media_vod_start,
    }
    if protect_local:
        _logger.info("clip%s 保護区間 %d 件 [%s]", clip["index"], len(protect_local),
                     " / ".join(clip.get("keep_labels") or []) or "カテゴリー規則")
    _logger.info(
        "clip%s prepare 完了 (字幕 %d 件%s)",
        clip["index"], len(items), " / 実カットなし" if use_timeline else "")
    return entry


# 配信者が読み上げたチャットを探し、テロップへ候補の印を付ける (R4 / §4.4)
#
# items の時刻は**無音カット後の軸** (Timeline 経路でも従来画面経路でも同じ) で、
# チャットの offset_sec は **VOD の秒**である。突き合わせるには
#   カット後の秒 → 素材内の秒 (keep_segments) → VOD の秒 (media_vod_start)
# の 2 段で戻す。media_vod_start は cut_origin.measure の実測値であり、
# clip["start"] をそのまま使うと最大 1 GOP ずれる (ver13 resolve2 §3)。
#
# 判定に失敗しても準備は続ける (チャットは補助であり、無くても編集はできる)。
def _mark_read_aloud(items, comments, settings, keep_segments, media_vod_start,
                     index=0):
    if not items or not comments:
        return
    cfg = comment_match.config(settings)
    if cfg["mode"] == comment_match.MODE_OFF:
        return
    origin = float(media_vod_start or 0.0)
    time_map = TimeMap.from_segments(keep_segments) if keep_segments else None

    # カット後の秒 → 素材内の秒 → VOD の秒。
    # TimeMap.to_source は **(media_id, 秒) のタプル**を返す (timeline/timemap.py)。
    # float() へ直接渡すと TypeError になり、_mark_read_aloud の except が
    # それを握って「候補なし」にしていた (= R4 が 1 件も動かない / 20261203 R4)。
    # カットで消えた時刻は None が返る。その語は突き合わせの対象から外す。
    def to_vod(sec):
        value = float(sec)
        if time_map is not None:
            mapped = time_map.to_source(value)
            if mapped is None:
                return None
            value = float(mapped[1])

        return origin + value

    try:
        found = comment_match.find_read_aloud(items, comments, origin, cfg,
                                              to_vod=to_vod)
        marked, applied = comment_match.attach(items, found, cfg)
    except Exception:  # noqa: BLE001 (候補が出なくても準備は続ける)
        _logger.exception("読み上げコメントの判定に失敗しました (候補なしで続けます)")
        return
    if marked:
        _logger.info("clip%s 読み上げコメントの候補 %d 件 (本文を当てた %d 件 / %s)",
                     index, marked, applied, cfg["mode"])
    else:
        # 0 件でも必ず残す (20261203 R4)。従来は marked が 0 のとき何も出さず、
        # 「照合して 0 件だった」と「照合そのものが落ちた」が区別できなかった。
        _logger.info("clip%s 読み上げコメントの候補は 0 件 (チャット %d 件 / %s)",
                     index, len(comments), cfg["mode"])


# 全クリップを prepare する (切り出し→編集点検出/無音カット→文字起こし)。ダイアログは出さない。
# use_timeline : True  = Timeline 経路。実カットせず編集点だけを求め、区間音声のみで認識する
#                        (docs/error/20260811/resolve.md §4-2)。字幕の時間軸が Timeline と一致する。
#                False = 従来画面経路。これまでどおり実カットしてから認識する。
# 戻り値: (prepared, vod_analysis)
#   prepared     : [{"index","start","end","score","prepared_path","profile","eff_cfg",
#                    "items","keep_segments","normalized_path","normalized_duration"}]
#   vod_analysis : VOD 全体で測った音量 (analyze_vod の戻り値)。
#                  セクション追加で同じ基準を使い回すためプロジェクトへ残す
#                  (ver9 resolve5 §4.4)。元 VOD を手放すと測り直せないため、
#                  追加セクションだけ音量が違う状態を避けるのに要る。
def _prepare_clips(input_path, settings, clip_settings, used, ffmpeg_cfg, workdir,
                   progress_cb, use_timeline=False, vod_scan=None, cancel_cb=None,
                   comments=None, keeps=None, vod_meta=None):
    prepared = []
    total = len(used)
    # 元設定の保存済みカット閾値 (クリップごとの音量解析が失敗した場合の戻し先)
    saved_db = settings.get("volume_analysis", {}).get("last_cut_db")
    # 採点で測った全長 1 パス解析を引き継ぐ (resolve3 R5)。
    # 測定条件が今の設定と違っていたら使わず、従来どおり測り直す
    # (採点のあと設定画面で閾値を変えられた場合に古い値で切らないため)。
    scan = vod_scan if features.scan_matches(vod_scan, settings) else None
    if vod_scan is not None and scan is None:
        _logger.info("採点時の音声解析は測定条件が違うため使いません (測り直します)")
    # VOD 全体の解析は 1 回だけ (F7 / F9)。スコープが per_clip なら何もしない。
    # 進捗は 0.00〜0.05 を割り当てる (resolve3 R9-3)。
    with stage_timer.timed("解析"):
        vod_analysis = analyze_vod(
            input_path, settings, used=used, scan=scan, cancel_cb=cancel_cb,
            progress_cb=((lambda ratio, label: progress_cb(ratio * 0.05, label))
                         if progress_cb else None))
    for pos, clip in enumerate(used, 1):
        _check_cancel(cancel_cb)
        # 工程名だけを受け取り、ここで進捗率と文言を組み立てる (文言は従来と同一)。
        # 帯は 0.05〜0.55 (resolve3 R9 の配分)。
        def phase(label, _pos=pos):
            if progress_cb:
                progress_cb(0.05 + (_pos - 1) / total * 0.50,
                            tr("クリップ {pos}/{total} を準備中…（{label}）",
                               pos=_pos, total=total, label=label))

        # 文字起こしの実比率をクリップの帯へ写す (resolve3 R9-4)。
        # 認識はクリップ準備の約 85% を占めるため、ここが動けば無反応区間が消える。
        #
        # **写すのは文字起こしの比率だけにする。** 同じ context からは
        # プレビュー音声の抽出 (R8) も比率を上げてくるため、区別せずに写すと
        # 「文字起こし 100% のあと認識でまた 0% へ戻る」ことになる。
        # 他の工程名は phase と同じく帯の先頭で文言だけ出す。
        def phase_ratio(ratio, label=_ASR_STEP_LABEL, _pos=pos):
            if not progress_cb:
                return
            if str(label) != _ASR_STEP_LABEL:
                phase(label, _pos)
                return
            within = max(0.0, min(1.0, float(ratio)))
            progress_cb(0.05 + (_pos - 1 + within) / total * 0.50,
                        tr("クリップ {pos}/{total} を文字起こし中…（{pct}%）",
                           pos=_pos, total=total, pct=int(within * 100)))

        with stage_timer.timed("準備"):
            prepared.append(prepare_one_clip(
                input_path, settings, clip_settings, clip, ffmpeg_cfg, workdir,
                use_timeline=use_timeline, progress_cb=phase, saved_db=saved_db,
                vod_analysis=vod_analysis, asr_progress_cb=phase_ratio,
                comments=comments, protect_ranges=keeps, vod_meta=vod_meta))
    return prepared, vod_analysis


# 中止を問い合わせ、要求されていれば PipelineCancelled を送出する (resolve3 R9-5)
# 工程の境目 (クリップの切り替わり) で呼ぶ。ffmpeg 実行中は cancel_cb が直接効く。
def _check_cancel(cancel_cb):
    if cancel_cb is None:
        return
    try:
        requested = bool(cancel_cb())
    except Exception:  # noqa: BLE001 (中止判定の失敗で処理を壊さない)
        _logger.exception("cancel_cb コールバックで例外発生")
        return
    if requested:
        raise PipelineCancelled(tr("書き出しを中止しました"))


# ------------------------------------------------------------------
# burn フェーズ (R2 flow17): 編集済み字幕を焼き込み→テーマ演出→パーツ化
# ------------------------------------------------------------------

# 編集済み items を焼き込み対象タイムラインへ整形する (_review_timeline 相当)。
# 使用チェックのみ残し、wrap_lines を再適用。役割/個別フォントは保持。
def _finalize_timeline(items, eff_cfg, canvas_width=0):
    min_len = int(eff_cfg.get("min_line_length", 15))
    max_len = int(eff_cfg.get("max_line_length", 20))
    engine = str(eff_cfg.get("wrap_engine", "budoux")).strip().lower()
    # 認識時と同じ物差しで折る (G5 / docs/quality/resolve1.md §3.4 G5)
    measure = subtitle_generator.build_text_measure(eff_cfg, canvas_width)
    # コメント役割は実効幅が狭い (アイコンの左余白・背景の内側余白・縁取り) ため
    # 専用の物差しで折る (R5 / ver14 resolve1 §5)。配信者と同じ幅で折ると
    # 背景の箱から文字がはみ出す。
    comment_measure = subtitle_generator.build_text_measure(
        eff_cfg, canvas_width, role=comment_decor.ROLE_COMMENT)
    used = []
    for e in items:
        if not e.get("use", True):
            continue
        role = e.get("role", "streamer")
        used.append({
            "start": e["start"], "end": e["end"],
            "text": subtitle_generator.wrap_lines(
                e.get("text", ""), min_len, max_len, engine,
                measure=(comment_measure
                         if role == comment_decor.ROLE_COMMENT else measure)),
            "role": role,
            "font": e.get("font", ""),
            "font_size": e.get("font_size"),
        })
    return used


# 編集済みタイムラインを prepared クリップへ焼き込む (build_subtitle_file + burn_subtitle)。
# 使用字幕が0件なら焼き込まず prepared_path をそのまま返す。
def _burn_one(prepared, items, settings, ffmpeg_cfg, fonts_dir):
    eff_cfg = prepared["eff_cfg"]
    profile = prepared["profile"]
    used_timeline = _finalize_timeline(items, eff_cfg,
                                       canvas_width=int(profile.get("width") or 0))
    src = prepared["prepared_path"]
    if not used_timeline:
        _logger.info("clip%d 使用字幕0件 → 焼き込みスキップ", prepared["index"])
        return src
    font_profile = subtitle_generator.build_font_profile(eff_cfg)
    canvas_w = int(profile["width"])
    canvas_h = int(profile["height"])
    # ASS の PlayRes とアイコンの配置は基準キャンバスで行い、scale で実寸へ換算する
    # (resolve3 R2 の付帯対応。1080p 以上では基準 = 実キャンバス = 従来と同一)。
    ref_w, ref_h, canvas_scale = subtitle_generator.reference_canvas(profile)
    target_size = (canvas_w, canvas_h) if profile.get("is_portrait") else None
    clip_dir = os.path.dirname(src)
    ass_path = os.path.join(clip_dir, "subtitle.ass")
    out_path = os.path.join(clip_dir, "burned.mp4")
    subtitle_generator.build_subtitle_file(
        used_timeline, font_profile, ass_path,
        video_width=ref_w, video_height=ref_h,
        # コメントの背景 (角丸の箱) を出す (ver3 resolve11 §5.6-4)
        subtitle_cfg=eff_cfg)
    total_dur = ffmpeg_runner.probe_duration(src, ffmpeg_cfg)
    # コメントアイコンを重ねる (対象が無ければコマンドは従来と同一)
    icon_chains, _count, _groups = comment_decor.build_icon_chains(
        used_timeline, eff_cfg, ref_w, ref_h,
        in_label="[vsub]", out_label="", scale=canvas_scale)
    subtitle_generator.burn_subtitle(
        src, ass_path, out_path, ffmpeg_cfg,
        total_duration=total_dur, target_size=target_size, fonts_dir=fonts_dir,
        extra_chains=icon_chains,
        filter_script_path=os.path.join(clip_dir, "subtitle_vf.txt"),
        filter_script_chars=eff_cfg.get("comment_icon_filter_script_chars", 8000))
    return out_path


# 一括レビュー結果 edited を各クリップへ焼き込み、テーマ演出を適用してパーツ化する。
# edited: [{"index","items","theme","use"}] / prepared_by_index: index→prepared。
# 戻り値: burned = [{"clip","body","parts"}]
def _burn_clips(input_path, edited, prepared_by_index, settings, ffmpeg_cfg,
                workdir, progress_cb, card, fonts_dir, watermark_required=False):
    burned = []
    subtitle_cfg = settings.get("subtitle", {})
    used_edited = [e for e in edited if e.get("use", True)]
    total = max(1, len(used_edited))
    for pos, ed in enumerate(used_edited, 1):
        prepared = prepared_by_index.get(ed.get("index"))
        if prepared is None:
            continue
        if progress_cb:
            progress_cb(0.6 + (pos - 1) / total * 0.3,
                        f"クリップ {pos}/{len(used_edited)} を焼き込み中…")
        out = _burn_one(prepared, ed.get("items", []), settings, ffmpeg_cfg, fonts_dir)
        # レガシー経路は合成が走らないため、ここが唯一の焼き込み地点になる (ver5 resolve §3.1)
        if watermark_required:
            out = _watermark_one(out, prepared, settings, ffmpeg_cfg)
        theme = (ed.get("theme") or "").strip()
        clip_meta = {"index": prepared["index"], "start": prepared["start"],
                     "end": prepared["end"],
                     # 完了時に「テーマを入れたのにカードが出なかった」件を数えるため
                     # 控える (ver9 resolve12 §3.7)
                     "theme": theme,
                     # 元 VOD を手放した後のイントロカード用 (resolve.md §9-7)
                     "intro_source": prepared.get("intro_source", "")}
        parts, body = _decorate_clip(
            input_path, out, clip_meta, theme, card, subtitle_cfg,
            ffmpeg_cfg, fonts_dir, workdir,
            # 本編と同じゲインをイントロへ掛ける (F8)
            gain_db=prepared.get("gain_db"))
        burned.append({"clip": clip_meta, "body": body, "parts": parts})
    return burned


# 編集済み Timeline をクリップ単位へ切り直し、レンダリング→テーマ演出→パーツ化する
# (ver3 resolve5 §3-8 / §5.6)。返り値の形は _burn_clips と同一のため、
# 結合・個別出力 (_build_combine_parts / _write_individual) は無改造で流せる。
# 字幕は renderer が S1 から ASS を起こして焼くため、ここでの焼き込みは行わない。
# 焼き込み済みの本編へ透かしを単独パスで足す (合成が走らない経路 / ver5 resolve §5.4)
def _watermark_one(source, prepared, settings, ffmpeg_cfg):
    profile = prepared["profile"]
    out_path = os.path.join(os.path.dirname(source), "watermarked.mp4")
    try:
        total_duration = ffmpeg_runner.probe_duration(source, ffmpeg_cfg)
    except Exception:  # noqa: BLE001 (進捗の総尺は取れなくても致命でない)
        total_duration = 0.0

    return watermark_overlay.apply(
        source, out_path, (int(profile["width"]), int(profile["height"])),
        watermark_overlay.config(settings), ffmpeg_cfg, total_duration=total_duration)


# クリップごとのレンダリングを行う
# 戻り値: (burned, skipped)  skipped = レンダリングに失敗して除いたクリップ番号 (resolve3 R10)
def _render_clips(input_path, timeline, edited, prepared_by_index, settings, clip_settings,
                  ffmpeg_cfg, workdir, progress_cb, card, fonts_dir,
                  watermark_required=False, cancel_cb=None):
    burned = []
    # レンダリングに失敗して成果物から落ちたクリップ (resolve3 R10)。
    # 黙って短い成果物を出すと、見るまで気づけないため完了の文言へ並べる。
    skipped = []
    edited_by_index = {e.get("index"): e for e in (edited or [])}
    groups = archive_timeline.split_by_clip(timeline)
    total = max(1, len(groups))
    subtitle_cfg = settings.get("subtitle", {})
    for pos, (clip_index, sub_timeline) in enumerate(groups, 1):
        prepared = prepared_by_index.get(clip_index)
        if prepared is None:
            _logger.warning("clip%s の準備結果が見つからないため飛ばします", clip_index)
            continue
        entry = edited_by_index.get(clip_index, {})
        if not entry.get("use", True):
            continue
        if progress_cb:
            progress_cb(0.6 + (pos - 1) / total * 0.3,
                        f"クリップ {pos}/{len(groups)} を書き出し中…")

        clip_dir = os.path.join(workdir, f"clip{clip_index}")
        os.makedirs(clip_dir, exist_ok=True)

        # クリップ内の比率を全体の帯 [0.6 + (pos-1)*w, 0.6 + pos*w] へ写す (resolve3 R9-1)。
        # これで renderer の「ベース映像構築」「字幕焼き込み」の実比率が画面へ出る。
        def _clip_progress(ratio, label, _pos=pos, _w=0.3 / total, _n=len(groups)):
            if progress_cb:
                within = max(0.0, min(1.0, float(ratio)))
                progress_cb(0.6 + (_pos - 1 + within) * _w,
                            tr("クリップ {pos}/{total} を書き出し中…（{label}）",
                               pos=_pos, total=_n, label=label))

        context = PipelineContext(input_path=prepared["normalized_path"],
                                  settings=clip_settings, working_dir=clip_dir,
                                  progress_callback=_clip_progress if progress_cb else None)
        # 外側が帯を割り当てているため、工程内比率をそのまま 0..1 として扱う (R9-1)
        context.use_single_step()
        context.cancel_cb = cancel_cb
        # 合成が走る経路のため、renderer が合成へ混ぜ込む (再エンコードは増えない)
        context.watermark_required = watermark_required
        try:
            with stage_timer.timed("レンダリング"):
                renderer.render(sub_timeline, context)
        except (PipelineCancelled, DiskSpaceError):
            # 中止と容量不足は「継続してはいけない」失敗なので必ず貫通させる (resolve3 R9-6)
            raise
        except Exception:  # noqa: BLE001 (1 クリップの失敗で全体を止めない)
            _logger.exception("clip%s のレンダリングに失敗 → このクリップを飛ばします", clip_index)
            skipped.append(clip_index)
            continue
        out = context.current_video_path()

        theme = (entry.get("theme") or "").strip()
        clip_meta = {"index": prepared["index"], "start": prepared["start"],
                     "end": prepared["end"],
                     # 完了時に「テーマを入れたのにカードが出なかった」件を数えるため
                     # 控える (ver9 resolve12 §3.7)
                     "theme": theme,
                     # 元 VOD を手放した後のイントロカード用 (resolve.md §9-7)
                     "intro_source": prepared.get("intro_source", "")}
        parts, body = _decorate_clip(
            input_path, out, clip_meta, theme, card, subtitle_cfg,
            ffmpeg_cfg, fonts_dir, workdir,
            # 本編と同じゲインをイントロへ掛ける (F8)
            gain_db=prepared.get("gain_db"))
        burned.append({"clip": clip_meta, "body": body, "parts": parts})
    return burned, skipped


# keep_individual 用: 本編クリップを出力先へ複製する (イントロは含めない)
def _copy_individual(entry, out_dir, prefix, stem):
    clip = entry["clip"]
    name = f"{prefix}_{stem}_clip{clip['index']}_{_fmt_ts(clip['start'])}-{_fmt_ts(clip['end'])}.mp4"
    dest = os.path.join(out_dir, name)
    shutil.copy(entry["body"], dest)
    return dest


# 結合しない設定での個別出力: テーマ有りは [イントロ, 本編] を1本へ結合、無しは本編を複製
def _write_individual(entry, out_dir, prefix, stem, ffmpeg_cfg, settings=None):
    clip = entry["clip"]
    name = f"{prefix}_{stem}_clip{clip['index']}_{_fmt_ts(clip['start'])}-{_fmt_ts(clip['end'])}.mp4"
    dest = os.path.join(out_dir, name)
    # 1本ならコピー / 2本(intro+本編)なら結合 (規格が揃えばストリームコピー / resolve3 R1)
    _combine(entry["parts"], dest, ffmpeg_cfg, settings=settings)
    return dest


# 確定した TOP5 クリップを prepare→一括レビュー→burn→結合して 1 本の動画を出力する (R2 flow17)
# clips: [{index,start,end,score,use,...}] (use=False は除外)。
# result_callback(prepared, curve, timeline): 一括レビュー画面のブリッジ。戻り値は
#   ・Timeline 経路 (ver3 resolve5): {"timeline": 編集済み Timeline,
#                                     "clips": [{index,theme,use}]}
#   ・従来画面                     : [{index,items,theme,use}]
#   None ならキャンセル (出力なし)。未注入(CLI/テスト)は全件そのまま自動で書き出す。
# curve: 採点グラフ用の窓スコア列 (結果画面へ渡す)。
# points: PointsService (GUI 実行時のみ注入。None でポイント処理なし / ver5 resolve §5.4)。
# vod_source: 取得元の控え {"provider","video_id","quality","vod_duration_sec"}
#   (ver9 resolve5 §4.3)。プロジェクトへ残し、元 VOD を手放したあとに
#   「追加する区間だけを取り直す」ために使う。ローカル動画経路では None。
# 戻り値: 出力ファイルパスの一覧 (結合時は [..., 結合1本]、非結合時は個別クリップ群)。
# vod_scan  : 採点で測った全長 1 パス解析の結果 (resolve3 R5)。渡すと測り直さない。
# cancel_cb : 中止の問い合わせ (resolve3 R9-5)。True を返すと PipelineCancelled で抜ける。
# comments: comment_source.normalize_comments 済みのチャット (R4 / ver14 resolve1 §4.4)。
#           採点で読み込んだ配列をそのまま渡す。None なら読み上げの判定を行わない。
# keeps: カテゴリー規則で決まった保護区間 [(start, end), ...] (**VOD の絶対秒** /
#        ver15 resolve1 §7.2)。渡すとその区間へ無音カットを掛けない。
#        既定 (None) では従来と完全に同一。
def write_clips(input_path, settings, clips, progress_cb=None, result_callback=None,
                curve=None, points=None, watermark_confirm_callback=None,
                vod_source=None, vod_scan=None, cancel_cb=None, comments=None,
                keeps=None, vod_meta=None):
    # ログ送信 (request1 / resolve1 §7.2 / §7.3)
    project_id = telemetry.register_project(input_path, settings)
    started_at = telemetry.export_started(project_id)
    # 予約は 1 回の出力操作につき 1 本。出力本数が何本でも 100pt である (ver5 resolve §2.5)。
    reservation = points_service.reserve(
        points, points_service.JOB_ARCHIVE, points_service.OUTPUT_VIDEO)
    # 透かしが入るなら開始前に確認する (R12)
    if not points_service.confirmed(reservation, watermark_confirm_callback):
        points_service.cancel(points, reservation)
        _log_export(project_id, settings, started_at, False, cancelled=True)
        _logger.info("透かし入りでの出力を取りやめました")
        return []
    try:
        outputs = _write_clips(input_path, settings, clips, progress_cb, result_callback,
                               curve, points_service.watermark_required(reservation),
                               vod_source=vod_source, vod_scan=vod_scan,
                               cancel_cb=cancel_cb, comments=comments, keeps=keeps,
                               vod_meta=vod_meta)
    except PipelineCancelled as e:
        # 中止は異常終了ではない (resolve3 R9-5)。ポイントを戻し、キャンセルとして記録する。
        points_service.cancel(points, reservation)
        _log_export(project_id, settings, started_at, False, cancelled=True)
        _logger.info("書き出しを中止しました: %s", e)
        return []
    except Exception as e:  # noqa: BLE001 (記録して再送出する)
        # 失敗・中断では消費しない (R6)
        points_service.cancel(points, reservation)
        _log_export(project_id, settings, started_at, False, error=e)
        raise

    if outputs:
        # 成果物ができてから確定する (R3)
        points_service.commit(points, reservation)
        _log_export(project_id, settings, started_at, True)
    else:
        # 結果画面でのキャンセル / 出力 0 件
        points_service.cancel(points, reservation)
        _log_export(project_id, settings, started_at, False, cancelled=True)
    return outputs


# 切り抜き出力 1 回分の結果をログへ積む (request1 / resolve1 §7.3)。
# 出力本数が何本でも「1 回の出力操作」として 1 件だけ残す (予約と同じ数え方)。
def _log_export(project_id, settings, started_at, success, cancelled=False, error=None):
    telemetry.export_finished(
        project_id, success, (time.monotonic() - started_at) * 1000.0,
        settings=settings, cancelled=cancelled,
        # 実際に使ったエンコーダを載せる (ver16 resolve §10)。
        # CPU のままなら "" が返り、telemetry 側が ffmpeg.video_codec へ落とす。
        codec=ffmpeg_runner.hardware_encoder(settings.get("ffmpeg", {})))
    if error is not None:
        telemetry.report_error("clip_writer", error)


def _write_clips(input_path, settings, clips, progress_cb=None, result_callback=None,
                 curve=None, watermark_required=False, vod_source=None,
                 vod_scan=None, cancel_cb=None, comments=None, keeps=None,
                 vod_meta=None):
    # 工程ごとの所要の計測を初期化する (§7.1)。計装なしで次回と比べられるようにする。
    stage_timer.reset()
    started_at = time.monotonic()
    ffmpeg_runner.ensure_available(settings.get("ffmpeg", {}))
    # GPU を使えるかを 1 回だけ判定する (ver16 resolve §2.1)
    ffmpeg_runner.prepare_hardware_encode(settings.get("ffmpeg", {}),
                                          progress_cb=progress_cb)
    # 出力キャンバスを素材等倍へ解決し、実行用の設定コピーへ書き戻す (resolve3 R2)。
    # これで ffmpeg.output_* を読む既存の全工程が解決値を見る。
    # setting.json の保存値は変えない (deepcopy するため)。
    settings = output_profile.apply_canvas_to_settings(settings, input_path=input_path)
    ffmpeg_cfg = settings.get("ffmpeg", {})

    used = [c for c in clips if c.get("use", True)]
    if not used:
        _logger.info("使用クリップが0件のため切り抜きをスキップ")
        return []

    archive_cfg = settings.get("archive", {})
    clip_pipe = archive_cfg.get("clip_pipeline", {})

    # Windows では焼き込み直後のファイルが一時的にロックされ得るため、
    # 一時ディレクトリ削除の失敗を無視する (削除失敗で処理成功が誤ってエラー扱いになるのを防ぐ)。
    with tempfile.TemporaryDirectory(prefix="archive_clips_", ignore_cleanup_errors=True) as workdir:
        clip_settings = build_clip_settings(settings, workdir, clip_pipe)
        # Timeline 経路かどうかを prepare より先に確定する。準備の作り方 (実カットの有無) が
        # 変わるため、判定を二重に持たず 1 か所で決める (docs/error/20260811/resolve.md §4-4)。
        use_timeline = config.use_timeline_review(settings)

        # ① prepare: 全クリップを 切り出し→編集点検出(または無音カット)→文字起こし (ダイアログ無し)
        prepared, vod_analysis = _prepare_clips(
            input_path, settings, clip_settings, used, ffmpeg_cfg, workdir, progress_cb,
            use_timeline=use_timeline, vod_scan=vod_scan, cancel_cb=cancel_cb,
            comments=comments, keeps=keeps, vod_meta=vod_meta)
        if not prepared:
            _logger.info("準備できたクリップが0件")
            return []

        # Timeline 編集経路 (ver3 resolve5): 選ばれたクリップを 1 本の Timeline へ並べる。
        # 画面を持たない経路 (CLI/テスト) でも同じ Timeline をレンダリングして出力を揃える。
        timeline = None
        if use_timeline:
            timeline = archive_timeline.build_archive_timeline(
                prepared, clip_settings, source_path=input_path, curve=curve,
                # 取得元と音量の基準を残す。元 VOD を手放したあとに
                # 区間だけ取り直すために要る (ver9 resolve5 §4.3・§4.4)
                vod_source=vod_source, vod_analysis=vod_analysis)

        # ② 一括レビュー: 1つの画面で全クリップを編集
        if result_callback is not None:
            # workdir/clip_settings は編集画面でのセクション追加に要る (ver3 resolve13 §5.6)
            review = result_callback(prepared, curve or [], timeline,
                                     workdir=workdir, clip_settings=clip_settings)
            if review is None:
                _logger.info("結果画面でキャンセル → 出力なし")
                return []
            # Timeline 経路は {"timeline", "clips"} / 従来画面は [{"index","items",…}]
            if isinstance(review, dict):
                timeline = review.get("timeline") or timeline
                edited = review.get("clips") or []
                # 画面でセクションが追加されていれば prepared も差し替わる (resolve13 §3-6)
                prepared = review.get("prepared") or prepared
            else:
                edited = review
                timeline = None
        elif timeline is not None:
            # CLI/テスト (Timeline 経路): 全件そのまま採用 (テーマ無し)
            edited = [{"index": p["index"], "theme": "", "use": True} for p in prepared]
        else:
            # CLI/テスト (従来経路): 全件そのまま採用 (テーマ無し)
            edited = [
                {"index": p["index"], "items": p["items"], "theme": "", "use": True}
                for p in prepared
            ]

        # レビュー終了後は Resolve 出力用の編集点を破棄する (resolve20 §5.3 寿命管理)。
        # 結果画面側でも閉じる際に破棄するため、ここは画面を持たない経路の保険。
        for p in prepared:
            p.pop("keep_segments", None)

        try:
            return finish_clips(input_path, settings, clip_settings, timeline, edited,
                                prepared, workdir, ffmpeg_cfg, progress_cb=progress_cb,
                                watermark_required=watermark_required,
                                cancel_cb=cancel_cb)
        finally:
            # 書き出しが終わればモデルは不要 (int8 で約 1.5GB / resolve3 R6)
            subtitle_generator.release_models()
            # 工程ごとの所要を 1 行で残す (§7.1)。
            # 失敗・中止でも「どこで何秒かかったか」を残すため finally へ置く。
            stage_timer.report("書き出し", total_sec=time.monotonic() - started_at)


# 書き出し完了時の進捗ラベル (ver9 resolve12 §3.7)
#
# テーマを入れたのにイントロカードが付かなかったクリップは、黙って省かれると
# 成果物を見るまで気づけない。完了の文言へ並べ、画面からも分かるようにする。
# parts は [イントロ, タグ付き本編] か [本編] のため、2 本未満 = カードが無い。
# skipped: レンダリングに失敗して除いたクリップ番号 (resolve3 R10)
def _finish_label(burned, skipped=None):
    notes = []
    missing = [str(entry["clip"]["index"]) for entry in burned
               if entry["clip"].get("theme") and len(entry["parts"]) < 2]
    if missing:
        notes.append(tr("clip {list} はイントロカードを作れませんでした",
                        list="・".join(missing)))
    if skipped:
        notes.append(tr("clip {list} は書き出しに失敗したため除きました",
                        list="・".join(str(index) for index in skipped)))
    if not notes:
        return tr("完了")
    return tr("完了（{notes}）", notes="／".join(notes))


# レビュー後の書き出し (burn → テーマ演出 → 個別出力 → 結合) を行う (ver3 resolve9 §5.6)
# write_clips から切り出した処理で、保存済みプロジェクトの再編集
# (archive/project_resume.run_from_archive_project) からも同じものを呼ぶ。
# timeline が None なら従来画面経路 (_burn_clips) を通る。挙動は切り出し前と同一。
# 戻り値: 出力ファイルパスの一覧
# watermark_required: 透かしを入れる出力か (ver5 resolve §5.4)。
#   各クリップの本編へ焼き込むため、個別出力も結合出力も透かし入りになる。
#   イントロカードと OP/ED には入らない (本編の全長に入っていれば印として足りる)。
def finish_clips(input_path, settings, clip_settings, timeline, edited, prepared,
                 workdir, ffmpeg_cfg=None, progress_cb=None, watermark_required=False,
                 cancel_cb=None):
    ffmpeg_cfg = ffmpeg_cfg if ffmpeg_cfg is not None else settings.get("ffmpeg", {})
    archive_cfg = settings.get("archive", {})
    combine_cfg = archive_cfg.get("combine", {})
    card = config.intro_card_config(settings)
    fonts_dir = resolve_fonts_dir(settings)
    out_dir = _resolve_output_dir(settings, input_path)
    prefix = config.clip_prefix(settings)
    stem = os.path.splitext(os.path.basename(input_path))[0]

    # ③ burn: 各クリップを 焼き込み(またはレンダリング)→テーマ演出→パーツ化
    if progress_cb:
        progress_cb(0.6, tr("字幕焼き込み中…"))
    prepared_by_index = {p["index"]: p for p in prepared}
    skipped = []
    if timeline is not None:
        burned, skipped = _render_clips(
            input_path, timeline, edited, prepared_by_index, settings, clip_settings,
            ffmpeg_cfg, workdir, progress_cb, card, fonts_dir,
            watermark_required=watermark_required, cancel_cb=cancel_cb)
    else:
        burned = _burn_clips(
            input_path, edited, prepared_by_index, settings, ffmpeg_cfg,
            workdir, progress_cb, card, fonts_dir,
            watermark_required=watermark_required)

    if not burned:
        # 脱落が原因で 0 件になった場合は例外にする (キャンセルと区別する / resolve3 R10)。
        # 黙って「出力 0 件」を返すと、呼び出し側がキャンセル扱いにしてしまう。
        if skipped:
            raise TimelineError(
                tr("すべてのクリップの書き出しに失敗しました (clip {list})",
                   list="・".join(str(index) for index in skipped)))
        _logger.info("焼き込み済みクリップが0件")
        return []

    # keep_individual: 個別クリップ(本編)も出力先へ残す
    outputs = []
    if combine_cfg.get("keep_individual", False):
        with stage_timer.timed("個別出力"):
            for entry in burned:
                outputs.append(_copy_individual(entry, out_dir, prefix, stem))

    # 各クリップの結合用パーツを時系列で平坦化 (テーマ有りは [intro, tagged])
    clip_parts = [path for entry in burned for path in entry["parts"]]

    # 結合しない設定なら個別出力のみ (keep_individual 未指定でも個別を出す)
    if not combine_cfg.get("enabled", True):
        if not outputs:
            with stage_timer.timed("個別出力"):
                for entry in burned:
                    outputs.append(_write_individual(
                        entry, out_dir, prefix, stem, ffmpeg_cfg, settings=settings))
        _logger.info("個別クリップ %d 件を出力 (結合なし)", len(outputs))
        if progress_cb:
            progress_cb(1.0, _finish_label(burned, skipped))
        return outputs

    # 結合: [Opening?] + (intro?+本編)群 + [Ending?] を 1 本へ (OP/ED を1回だけ)
    if progress_cb:
        progress_cb(0.92, tr("結合中…"))
    parts = _build_combine_parts(settings, combine_cfg, clip_parts)

    suffix = combine_cfg.get("combined_suffix", "combined") or "combined"
    final = os.path.join(out_dir, f"{prefix}_{stem}_{suffix}.mp4")
    # 結合の進捗を 0.92〜1.00 の帯へ流す (resolve3 R9-2)。
    # ストリームコピーでも数十秒かかるため、ここが止まって見えないようにする。
    with stage_timer.timed("結合"):
        _combine(parts, final, ffmpeg_cfg, settings=settings, cancel_cb=cancel_cb,
                 on_progress=((lambda ratio, _kv: progress_cb(0.92 + ratio * 0.08,
                                                              tr("結合中…")))
                              if progress_cb else None))

    _logger.info("結合出力: %s (使用%d / 除外%d)", final, len(burned), len(skipped))
    if progress_cb:
        progress_cb(1.0, _finish_label(burned, skipped))
    return outputs + [final]


# 結合パーツ [Opening?] + クリップ群 + [Ending?] を組み立てる
# clip_parts は時系列に平坦化済み (テーマ有りクリップは [intro, tagged] を含む / resolve19)。
# OP/ED は combine.opening_ending かつ general フラグ+素材有無で判定 (クリップ用と同一ルール)
def _build_combine_parts(settings, combine_cfg, clip_parts):
    parts = []
    general = settings.get("general", {})
    add_oped = bool(combine_cfg.get("opening_ending", True))
    opening = general.get("opening_video", "")
    ending = general.get("ending_video", "")
    if add_oped and general.get("opening_enabled", False) and concat_processor.is_available(opening):
        parts.append(opening)
    parts.extend(clip_parts)
    if add_oped and general.get("ending_enabled", False) and concat_processor.is_available(ending):
        parts.append(ending)
    return parts


# パーツを結合して final を作る (2本以上は concat、1本のみはコピー)
#
# 部品 (字幕焼き込みの出力) は同一規格のため、既定ではストリームコピーで繋ぐ
# (resolve3 R1)。concat フィルタの scale/pad/setsar/fps/format は恒等変換であり、
# 全体の再エンコードは丸ごと無駄だった。
# OP/ED のように利用者が用意した任意規格が混ざる場合だけ再エンコードへ落とす。
# archive.combine.reencode=true なら常に従来どおり再エンコードする (切り戻し)。
def _combine(parts, final, ffmpeg_cfg, settings=None, on_progress=None, cancel_cb=None):
    if len(parts) < 2:
        # クリップ1本のみ・OP/ED 無し → そのまま出力先へ複製 (原本は一時領域で破棄)
        shutil.copy(parts[0], final)
        return final

    total_dur = _total_duration(parts, ffmpeg_cfg)
    if _can_stream_copy(parts, ffmpeg_cfg, settings):
        try:
            silence_cutter.concat_files(
                parts, final, ffmpeg_cfg, reencode=False,
                total_duration=total_dur, on_progress=on_progress, cancel_cb=cancel_cb)
            _logger.info("結合: ストリームコピー (%d 部品 / %.1fs)", len(parts), total_dur)
            return final
        except (PipelineCancelled, DiskSpaceError):
            # 中止と容量不足は再試行しても無意味なので貫通させる (resolve3 R9-6)
            raise
        except FFmpegError:
            # 規格は揃っていたのに繋げなかった場合だけ、再エンコードで 1 回だけ繋ぎ直す。
            # ここで握らないと「成果物が出ない」ため、安全側へ落とす。
            _logger.warning("コピー結合に失敗したため再エンコードで繋ぎ直します", exc_info=True)

    concat_processor.concat(parts, final, ffmpeg_cfg, total_duration=total_dur,
                            on_progress=on_progress, cancel_cb=cancel_cb)
    _logger.info("結合: 規格が揃わないため再エンコード (%d 部品)", len(parts))
    return final


# 進捗表示用に部品の総尺を足し上げる (取得失敗は 0 扱い = 進捗率が不明になるだけ)
def _total_duration(parts, ffmpeg_cfg):
    total = 0.0
    for path in parts:
        try:
            total += ffmpeg_runner.probe_duration(path, ffmpeg_cfg)
        except Exception:  # noqa: BLE001 (進捗総尺の取得失敗は致命でない)
            pass
    return total


# 全部品の規格が一致し、ストリームコピーで繋げるか (resolve3 R1)
# 1 件でも取得に失敗したら False (安全側 = 再エンコード)。
# fps は r_frame_rate の文字列をそのまま比較する (60/1 と 60000/1001 を区別する)。
def _can_stream_copy(parts, ffmpeg_cfg, settings):
    if (settings or {}).get("archive", {}).get("combine", {}).get("reencode", False):
        _logger.info("結合: archive.combine.reencode=true のため再エンコードで繋ぐ")
        return False
    try:
        first = ffmpeg_runner.probe_stream_params(parts[0], ffmpeg_cfg)
        for path in parts[1:]:
            if ffmpeg_runner.probe_stream_params(path, ffmpeg_cfg) != first:
                return False
    except AutoEditError:
        _logger.warning("部品の規格を確かめられないため再エンコードで結合します")
        return False
    # 主要項目が欠けている (映像か音声が無い等) ならコピーで繋がない
    return all(first.get(key) for key in ("v_codec", "a_codec", "width", "height"))
