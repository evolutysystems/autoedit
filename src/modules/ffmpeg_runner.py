# FFmpeg 共通実行ラッパ
# 設計書 5.6 ffmpeg_runner.py に対応
import json
import os
import shutil
import subprocess
import sys

from ..exceptions import DiskSpaceError, FFmpegError
from ..i18n import tr
from ..utils import disk, hwaccel
from ..utils.logger import get_logger
from ..utils.proc import no_window_creationflags
from ..utils.progress import run_ffmpeg_progress

_logger = get_logger(__name__)

# -version の応答を待つ上限 (秒)。起動確認だけなので短くてよい。
_VERSION_TIMEOUT_SEC = 20


# 凍結配布物で同梱物を探索する基準ディレクトリ一覧を返す (error 20260708)
# onedir では datas は _internal(=sys._MEIPASS) 配下に、手動配置は exe 直下に置かれ得るため双方を見る。
def _bundle_base_dirs():
    if not getattr(sys, "frozen", False):
        return []
    bases = []
    meipass = getattr(sys, "_MEIPASS", None)   # PyInstaller 展開先 (onedir では _internal)
    if meipass:
        bases.append(meipass)
    bases.append(os.path.dirname(sys.executable))   # exe 直下 (手動配置の同梱物)
    return bases


# 設定値を同梱物として探索する相対パス候補へ展開する (error 20260709)
# 裸名("ffmpeg"/"ffprobe") のレガシー設定でも同梱レイアウト ffmpeg/<name>.exe を探せるようにし、
# setting.json の正規化が効かない環境でも同梱 FFmpeg を解決できる保険とする。
def _bundle_relpath_candidates(configured):
    candidates = [configured]
    if "/" not in configured and "\\" not in configured:
        name = configured if configured.lower().endswith(".exe") else configured + ".exe"
        candidates.append(os.path.join("ffmpeg", name))
    return candidates


# 設定値から実行ファイルの実体パスを PATH 非依存で解決する (error 20260708)
# 解決順: 絶対パス → 凍結配布物の同梱物(exe 隣接) → PATH(shutil.which) → 設定値そのまま。
# 同梱 ffmpeg を確実に使わせ、PATH に FFmpeg が無いPCでの起動失敗を防ぐ。
def _resolve_exe(configured):
    # 1) 絶対パス指定はそのまま採用
    if os.path.isabs(configured):
        return configured
    # 2) 凍結時は同梱物(相対パス)を exe 隣接基準で絶対化して優先採用。
    #    裸名のレガシー値でも ffmpeg/<name>.exe を試す (error 20260709)。
    for rel in _bundle_relpath_candidates(configured):
        for base in _bundle_base_dirs():
            candidate = os.path.normpath(os.path.join(base, rel))
            if os.path.isfile(candidate):
                return candidate
    # 3) PATH 解決 (開発実行や PATH 導入環境)。相対区切りを含む値は basename でも探す
    found = shutil.which(configured) or shutil.which(os.path.basename(configured))
    if found:
        return found
    # 4) 見つからず: 設定値をそのまま返す (ensure_available が明確なエラーを出す)
    return configured


# FFmpeg 設定から実行ファイルパスを取得する
def get_ffmpeg_exe(ffmpeg_settings):
    return _resolve_exe(ffmpeg_settings.get("executable", "ffmpeg/ffmpeg.exe"))


# ffprobe 実行ファイルパスを取得する
def get_ffprobe_exe(ffmpeg_settings):
    return _resolve_exe(ffmpeg_settings.get("ffprobe_executable", "ffmpeg/ffprobe.exe"))


# 無進捗タイムアウト秒数を設定から取得する (0 以下で監視無効)
def get_progress_timeout_sec(ffmpeg_settings):
    try:
        return int(ffmpeg_settings.get("progress_timeout_sec", 0))
    except (TypeError, ValueError):
        return 0


# 出力フレームレート(CFR 正規化用)を設定から取得する (不正値は既定 60)
# VFR/タイムスタンプ破損対策で、再エンコード時の CFR 化に使用する (resolve 20260630 対策A/B)
def get_output_fps(ffmpeg_settings):
    try:
        fps = int(ffmpeg_settings.get("output_fps", 60))
    except (TypeError, ValueError):
        return 60
    return fps if fps > 0 else 60


# 実行可能性チェック (FFmpeg/ffprobe が解決可能か)
# get_ffmpeg_exe/get_ffprobe_exe が絶対パス(同梱物)を返した場合は実在で判定し、
# 裸の名前を返した場合は PATH 解決で判定する (error 20260708)。
def ensure_available(ffmpeg_settings):
    for exe in (get_ffmpeg_exe(ffmpeg_settings), get_ffprobe_exe(ffmpeg_settings)):
        if not (os.path.isfile(exe) or shutil.which(exe)):
            raise FFmpegError(
                tr("FFmpeg 実行ファイルが見つかりません: {path}", path=exe))
    # 「在る」だけでなく「起動できる」ことまで確かめる
    # (docs/error/fromUser/resolve.md §6-12-4)。
    # セキュリティソフトに隔離された・ランタイムが欠けている場合、
    # 実体はあるのに起動だけが失敗し、stderr も空のまま probe が落ちる。
    # 原因を名指しできないと切り分けに何日もかかるため、ここで弾く。
    _ensure_runnable(get_ffprobe_exe(ffmpeg_settings))


# 実行ファイルが実際に起動できるかを -version で確かめる (resolve.md §6-12-4)
def _ensure_runnable(exe):
    try:
        result = subprocess.run(
            [exe, "-version"], capture_output=True, text=True,
            encoding="utf-8", errors="replace",
            creationflags=no_window_creationflags(), timeout=_VERSION_TIMEOUT_SEC)
    except (OSError, subprocess.SubprocessError) as e:
        raise FFmpegError(
            tr("FFmpeg を起動できません: {path} ({error})\n"
               "セキュリティソフトに隔離されていないか確認してください。",
               path=exe, error=e)) from e
    if result.returncode != 0:
        raise FFmpegError(
            tr("FFmpeg を起動できません: {path} (returncode={code})\n"
               "セキュリティソフトに隔離されていないか確認してください。",
               path=exe, code=result.returncode))


# probe の前に対象ファイルの状態を確かめる (docs/error/fromUser/resolve.md §6-12-1)
#
# 従来は状態を見ずに ffprobe へ渡していたため、何が起きても
# 「ffprobe が失敗」の 1 行しか出ず、対象すら分からなかった (2026-10-22 の報告)。
# 失敗の大半は「無い」「0 バイト」「開けない」のいずれかなので、
# ffprobe を呼ぶ前に名指しできるものは名指しする。
def _ensure_probeable(input_path):
    path = str(input_path or "")
    if not path:
        raise FFmpegError(tr("対象ファイルが指定されていません"))
    if not os.path.exists(path):
        raise FFmpegError(tr("対象ファイルがありません: {path}", path=path))
    try:
        size = os.path.getsize(path)
    except OSError as e:
        raise FFmpegError(
            tr("対象ファイルを開けません: {path} ({error})", path=path, error=e)) from e
    if size <= 0:
        raise FFmpegError(tr("対象ファイルが空です (0 バイト): {path}", path=path))


# ffprobe の失敗を、原因を追える情報を添えた例外にする (resolve.md §6-12-2)
# stderr が空になる失敗 (プロセス起動の失敗など) でも、
# 対象パス・サイズ・returncode だけは必ず残す。
def _probe_failure(cmd, input_path, result):
    try:
        size = os.path.getsize(input_path)
    except OSError:
        size = -1
    message = tr(
        "ffprobe が失敗しました (returncode={code})\n"
        "  対象 : {path}\n"
        "  容量 : {size}",
        code=result.returncode, path=input_path,
        size=(f"{size:,} バイト" if size >= 0 else "?"))
    _logger.error("%s / stderr=%s", message, (result.stderr or "").strip() or "(空)")
    return FFmpegError(
        message,
        command=cmd,
        stderr_tail=result.stderr,
        returncode=result.returncode,
    )


# 動画の総再生時間を ffprobe で取得する
def probe_duration(input_path, ffmpeg_settings):
    _ensure_probeable(input_path)
    ffprobe = get_ffprobe_exe(ffmpeg_settings)
    cmd = [
        ffprobe,
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "json",
        input_path,
    ]
    _logger.debug("ffprobe 実行: %s", " ".join(cmd))
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            # GUI(windowed)実行時にコンソール窓を出さない (Windows のみ有効)
            creationflags=no_window_creationflags(),
        )
    except FileNotFoundError as e:
        raise FFmpegError(tr("ffprobe 実行に失敗: {error}", error=e)) from e

    if result.returncode != 0:
        raise _probe_failure(cmd, input_path, result)

    try:
        data = json.loads(result.stdout)
        return float(data["format"]["duration"])
    except (json.JSONDecodeError, KeyError, ValueError) as e:
        raise FFmpegError(tr("ffprobe 出力解析に失敗: {error}", error=e)) from e


# 映像ストリームの回転量(度)を取得する (縦横判定の表示寸法補正用 / request14)
# スマホ撮影動画は生の width/height が横のまま rotation メタ(±90 等)で縦表示されるため、
# 回転を加味しないと縦動画を横と誤判定する。新旧 ffmpeg の両表現に対応する:
#   ・新: stream.side_data_list[].rotation (Display Matrix, 例 -90)
#   ・旧: stream.tags.rotate (例 "90")
def _extract_rotation(stream):
    # 新形式: side_data_list の rotation を優先
    for side in stream.get("side_data_list", []) or []:
        if "rotation" in side:
            try:
                return int(round(float(side["rotation"])))
            except (TypeError, ValueError):
                pass
    # 旧形式: tags.rotate
    rotate = (stream.get("tags", {}) or {}).get("rotate")
    if rotate is not None:
        try:
            return int(round(float(rotate)))
        except (TypeError, ValueError):
            pass
    return 0


# 動画の表示寸法(回転適用後の幅・高さ)を ffprobe で取得する (request14)
# 戻り値: (width, height)。取得・解析失敗時は FFmpegError を送出する。
def probe_dimensions(input_path, ffmpeg_settings):
    _ensure_probeable(input_path)
    ffprobe = get_ffprobe_exe(ffmpeg_settings)
    cmd = [
        ffprobe,
        "-v", "error",
        "-select_streams", "v:0",
        "-show_streams",
        "-of", "json",
        input_path,
    ]
    _logger.debug("ffprobe(寸法) 実行: %s", " ".join(cmd))
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=no_window_creationflags(),
        )
    except FileNotFoundError as e:
        raise FFmpegError(tr("ffprobe 実行に失敗: {error}", error=e)) from e

    if result.returncode != 0:
        raise _probe_failure(cmd, input_path, result)

    try:
        streams = json.loads(result.stdout).get("streams", [])
        if not streams:
            raise FFmpegError(tr("映像ストリームが見つかりません"))
        stream = streams[0]
        width = int(stream["width"])
        height = int(stream["height"])
    except (json.JSONDecodeError, KeyError, ValueError, TypeError) as e:
        raise FFmpegError(tr("ffprobe 出力解析に失敗: {error}", error=e)) from e

    # 回転(±90/±270)がある場合は表示寸法として幅・高さを入れ替える
    rotation = _extract_rotation(stream)
    if abs(rotation) % 180 == 90:
        width, height = height, width
    return width, height


# 結合可否の判定に使う主要ストリーム情報を ffprobe で取る (resolve3 R1)
#
# concat デマルチプレクサのストリームコピーは「同じコーデック・同じ規格」が前提で、
# 違う物を繋ぐと再生できない成果物になる。繋ぐ前にここで必ず確かめる。
# 戻り値: {"v_codec","width","height","pix_fmt","fps","a_codec","sample_rate","channels"}
#   取得できない項目は None。probe 自体の失敗は FFmpegError を送出する。
# fps は r_frame_rate の文字列をそのまま持つ (60/1 と 60000/1001 を同一とみなさない)。
def probe_stream_params(input_path, ffmpeg_settings):
    _ensure_probeable(input_path)
    ffprobe = get_ffprobe_exe(ffmpeg_settings)
    # 映像と音声を 1 回の呼び出しで取る (部品数ぶん ffprobe を回すため回数を増やさない)
    cmd = [
        ffprobe,
        "-v", "error",
        "-show_entries",
        "stream=codec_type,codec_name,width,height,pix_fmt,r_frame_rate,"
        "sample_rate,channels",
        "-of", "json",
        input_path,
    ]
    _logger.debug("ffprobe(ストリーム規格) 実行: %s", " ".join(cmd))
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=no_window_creationflags(),
        )
    except FileNotFoundError as e:
        raise FFmpegError(tr("ffprobe 実行に失敗: {error}", error=e)) from e

    if result.returncode != 0:
        raise _probe_failure(cmd, input_path, result)

    try:
        streams = json.loads(result.stdout).get("streams", []) or []
    except json.JSONDecodeError as e:
        raise FFmpegError(tr("ffprobe 出力解析に失敗: {error}", error=e)) from e

    video = next((st for st in streams if st.get("codec_type") == "video"), {})
    audio = next((st for st in streams if st.get("codec_type") == "audio"), {})
    return {
        "v_codec": video.get("codec_name"),
        "width": _probe_int(video.get("width")),
        "height": _probe_int(video.get("height")),
        "pix_fmt": video.get("pix_fmt"),
        "fps": video.get("r_frame_rate"),
        "a_codec": audio.get("codec_name"),
        "sample_rate": _probe_int(audio.get("sample_rate")),
        "channels": _probe_int(audio.get("channels")),
    }


# ffprobe の値を int へ寄せる (欠落・不正は None / resolve3 R1)
def _probe_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# FFmpeg コマンドから出力先 (最後の引数) のフォルダを取り出す。
# 容量不足を報告するとき「どこが足りないのか」を示すために使う。
# 推定できなければ現在の作業フォルダを返す (空きの桁が分かれば用は足りる)。
def _output_path_of(command):
    try:
        target = str(command[-1])
    except (IndexError, TypeError):
        return os.getcwd()
    folder = os.path.dirname(os.path.abspath(target))
    return folder or os.getcwd()


# 進捗通知付きで FFmpeg コマンドを実行する
# 失敗時は FFmpegError を送出
# progress_timeout_sec : 無進捗タイムアウト秒数 (0 以下で監視無効)
# cancel_cb            : 中止の問い合わせ (resolve3 R9-5)。省略時は従来と同一。
# ffmpeg_settings      : 渡すと、GPU エンコードで落ちたときに CPU で 1 回やり直す
#                        (ver16 resolve §5)。省略時は従来と完全に同一の挙動。
def execute(command, total_duration=0.0, on_progress=None, progress_timeout_sec=0,
            cancel_cb=None, ffmpeg_settings=None, audio_codec=None):
    try:
        return _execute_once(command, total_duration, on_progress,
                             progress_timeout_sec, cancel_cb)
    except FFmpegError:
        retry = _hardware_retry_command(command, ffmpeg_settings, audio_codec)
        if retry is None:
            raise
    return _execute_once(retry, total_duration, on_progress,
                         progress_timeout_sec, cancel_cb)


# GPU で落ちたときの CPU 用コマンドを返す (やり直さないときは None) / ver16 §5
#
# 容量不足 (DiskSpaceError) とキャンセルは、そもそも FFmpegError では来ないため
# ここへは入らない (原因が別で、CPU でやり直しても直らない)。
def _hardware_retry_command(command, ffmpeg_settings, audio_codec):
    if not isinstance(ffmpeg_settings, dict):
        return None
    retry = cpu_fallback_command(command, ffmpeg_settings, audio_codec)
    if retry is None:
        return None
    _logger.warning("GPU での書き出しに失敗したため CPU でやり直します")
    note_hardware_failure(ffmpeg_settings)
    return retry


# 1 回だけ実行する (従来の execute の中身)
def _execute_once(command, total_duration=0.0, on_progress=None, progress_timeout_sec=0,
                  cancel_cb=None):
    returncode, stderr_tail = run_ffmpeg_progress(
        command,
        total_duration=total_duration,
        on_progress=on_progress,
        progress_timeout_sec=progress_timeout_sec,
        cancel_cb=cancel_cb,
    )
    if returncode != 0:
        _logger.error("FFmpeg 失敗 (code=%s): %s", returncode, stderr_tail)
        # 容量不足は「FFmpeg 実行失敗」ではなく原因そのものを出す
        # (docs/error/fromUser/resolve.md §6-9)。
        # DiskSpaceError へ変えることで、呼び出し側の「失敗しても継続」が
        # この場合だけは働かなくなる (握り潰すと原因から離れた所で症状が出るため)。
        if disk.looks_like_no_space(stderr_tail):
            path = _output_path_of(command)
            raise DiskSpaceError(
                disk.shortage_message(path, disk.free_bytes(path), None),
                path=path, free=disk.free_bytes(path))
        raise FFmpegError(
            tr("FFmpeg 実行失敗 (returncode={code})", code=returncode),
            command=command,
            stderr_tail=stderr_tail,
            returncode=returncode,
        )
    return returncode


# execute と同じだが stderr の末尾も返す (docs/quality/resolve1.md §4.3 F13)
# loudnorm の測定 JSON のように「成功時の stderr を読みたい」場合に使う。
# 失敗時の扱い (例外・容量不足の判定) は execute と完全に同一。
def execute_capture(command, total_duration=0.0, on_progress=None, progress_timeout_sec=0,
                    cancel_cb=None):
    returncode, stderr_tail = run_ffmpeg_progress(
        command,
        total_duration=total_duration,
        on_progress=on_progress,
        progress_timeout_sec=progress_timeout_sec,
        cancel_cb=cancel_cb,
    )
    if returncode != 0:
        _logger.error("FFmpeg 失敗 (code=%s): %s", returncode, stderr_tail)
        if disk.looks_like_no_space(stderr_tail):
            path = _output_path_of(command)
            raise DiskSpaceError(
                disk.shortage_message(path, disk.free_bytes(path), None),
                path=path, free=disk.free_bytes(path))
        raise FFmpegError(
            tr("FFmpeg 実行失敗 (returncode={code})", code=returncode),
            command=command,
            stderr_tail=stderr_tail,
            returncode=returncode,
        )
    return returncode, stderr_tail


# 出力品質オプションを setting.json の ffmpeg セクションから構築する
#
# GPU (ハードウェアエンコーダ) を使う設定のときは -c:v と品質指定だけを読み替える
# (ver16 resolve §3.1)。使わないときは**従来と完全に同一の列**を返す。
def build_encode_options(ffmpeg_settings):
    encoder = hardware_encoder(ffmpeg_settings)
    if encoder:
        return [
            "-c:v", encoder,
            *hardware_quality_options(ffmpeg_settings, encoder),
            "-c:a", ffmpeg_settings.get("audio_codec", "aac"),
            *audio_bitrate_options(ffmpeg_settings),
        ]
    return [
        "-c:v", ffmpeg_settings.get("video_codec", "libx264"),
        "-preset", ffmpeg_settings.get("preset", "medium"),
        "-crf", str(ffmpeg_settings.get("crf", 20)),
        "-c:a", ffmpeg_settings.get("audio_codec", "aac"),
        *audio_bitrate_options(ffmpeg_settings),
    ]


# 音声ビットレート指定 (-b:a) を返す (docs/quality/resolve1.md §4.3 F11)
# 指定が無いと FFmpeg の aac 既定 (ステレオで概ね 128kbps) になり、
# 投稿用の素材としては明確な劣化になる。空文字・0 では従来どおり指定しない。
# 非可逆でないコーデック (pcm_*) には付けない (無意味なうえ警告が出る)。
def audio_bitrate_options(ffmpeg_settings, audio_codec=None):
    codec = str(audio_codec or (ffmpeg_settings or {}).get("audio_codec", "aac") or "")
    if codec.startswith("pcm_") or codec in ("copy", "flac", "alac"):
        return []
    bitrate = str((ffmpeg_settings or {}).get("audio_bitrate", "") or "").strip()
    if not bitrate:
        return []
    return ["-b:a", bitrate]


# 中間ファイル (連結前の部品) 用のエンコード設定を返す (20260812 resolve3 §5.2)
# 音声を非圧縮にするのは、AAC のエンコーダ遅延 (1024 サンプル = 21.3ms) が部品ごとに
# 尺へ乗り、concat デマルチプレクサでの連結時に部品数ぶん累積するためである。
# 最終出力は焼き込み (または最終化) の 1 回だけ AAC 化されるので、遅延も 1 回しか乗らない。
#
# 映像の preset / crf も中間用の値を見る (quality resolve3 R3a)。
# 中間物は直後に焼き込みで再エンコードされるため、最終出力と同じ preset を使う必要がない。
# intermediate_preset / intermediate_crf が空のときは従来と完全に同一の内容を返す。
# audio_codec が空 / None のときは build_encode_options と完全に同一の内容を返す (切り戻し経路)。
def build_intermediate_encode_options(ffmpeg_settings, audio_codec=None):
    if not audio_codec:
        return build_encode_options(ffmpeg_settings)
    # GPU を使うときは中間用の品質値で読み替える (ver16 resolve §3.3)。
    # 中間 → 焼き込みで 2 回エンコードされるため、中間は**最終より締める**。
    encoder = hardware_encoder(ffmpeg_settings, intermediate=True)
    if encoder:
        return [
            "-c:v", encoder,
            *hardware_quality_options(ffmpeg_settings, encoder, intermediate=True),
            "-c:a", str(audio_codec),
            *audio_bitrate_options(ffmpeg_settings, audio_codec),
        ]
    # 映像の指定までは共通で、音声は指定のコーデックへ差し替える。
    # ビットレートは差し替え後のコーデックで判断する (pcm_* には付けない / F11)。
    return [
        "-c:v", ffmpeg_settings.get("video_codec", "libx264"),
        "-preset", intermediate_preset(ffmpeg_settings),
        "-crf", intermediate_crf(ffmpeg_settings),
        "-c:a", str(audio_codec),
        *audio_bitrate_options(ffmpeg_settings, audio_codec),
    ]


# 中間ファイル用の preset を返す (quality resolve3 R3a)
# ffmpeg.intermediate_preset が空なら最終出力と同じ preset = 従来と同一。
def intermediate_preset(ffmpeg_settings):
    value = str((ffmpeg_settings or {}).get("intermediate_preset", "") or "").strip()
    return value or str((ffmpeg_settings or {}).get("preset", "medium") or "medium")


# 中間ファイル用の crf を返す (quality resolve3 R3a)
# ffmpeg.intermediate_crf が空なら最終出力と同じ crf = 従来と同一。
def intermediate_crf(ffmpeg_settings):
    value = str((ffmpeg_settings or {}).get("intermediate_crf", "") or "").strip()
    return value or str((ffmpeg_settings or {}).get("crf", 20))


# 中間ファイルの拡張子を決める (20260812 resolve3 §5.2)
# pcm_s16le は MP4 マルチプレクサがタグを持たず格納できない
# ("Could not find tag for codec pcm_s16le") ため、非圧縮のときだけ container を使う。
def intermediate_suffix(audio_codec, container=".mov", default=".mp4"):
    if str(audio_codec or "").startswith("pcm_"):
        return container or ".mov"
    return default


# ------------------------------------------------------------------
# ハードウェア (GPU) エンコード (docs/request/ver16/resolve.md §2・§3・§5)
#
# 判定そのものは utils/hwaccel.py に置き、ここは
#   ・判定結果を見て「どのエンコーダを使うか」を決める
#   ・-crf を各社のオプションへ読み替える
#   ・実ジョブで落ちたときに CPU のコマンドへ差し替える
# の 3 つを受け持つ。設定を読むだけの純関数に寄せ、副作用は
# prepare_hardware_encode() と note_hardware_failure() の 2 つだけに閉じる。
# ------------------------------------------------------------------

# hardware_encode の特別な値 (これ以外はエンコーダ名の直接指定とみなす)
_HW_AUTO = "auto"
_HW_OFF = "off"

# GPU を使う範囲 (hardware_scope)
_HW_SCOPE_ALL = "all"
_HW_SCOPE_INTERMEDIATE = "intermediate_only"
_HW_SCOPE_FINAL = "final_only"


# hardware_encode の指定を読む (キーが無ければ "" = 使わない)
#
# **キーが無い設定では GPU を使わない。** 既定は DEFAULT_SETTINGS 側の "auto" で、
# load_settings の入れ子補完が全利用者の setting.json へ必ず入れる (§4)。
# ここで "auto" を既定にしてしまうと、ffmpeg 設定を部分的にしか持たない呼び出し
# (テストや、設定を組み立てて渡す内部処理) でも判定が走ってしまう。
def _hardware_mode(settings):
    return str((settings or {}).get("hardware_encode", "") or "").strip()


# 使うハードウェアエンコーダ名を返す (使わないときは "")
#
# intermediate=True のときは中間ファイル用の判定になる (hardware_scope / §3.3)。
# 品質の読み替え表に無いエンコーダは、画質指定が効かないまま書き出してしまうため使わない。
def hardware_encoder(ffmpeg_settings, intermediate=False):
    settings = ffmpeg_settings or {}
    mode = _hardware_mode(settings)
    if mode.lower() in (_HW_OFF, "", "false", "no"):
        return ""
    if not _hardware_scope_allows(settings, intermediate):
        return ""
    if mode.lower() == _HW_AUTO:
        encoder = _probed_encoder(settings)
    else:
        encoder = mode               # "h264_qsv" のような直接指定 (切り分け用)
    if not encoder:
        return ""
    if not isinstance(_hardware_quality_entry(settings, encoder), dict):
        _logger.warning(
            "ハードウェアエンコーダ %s の品質設定が無いため CPU で書き出します", encoder)
        return ""
    return encoder


# hardware_scope がその用途を許しているか
def _hardware_scope_allows(settings, intermediate):
    scope = str(settings.get("hardware_scope", _HW_SCOPE_ALL) or _HW_SCOPE_ALL).strip().lower()
    if scope == _HW_SCOPE_INTERMEDIATE:
        return bool(intermediate)
    if scope == _HW_SCOPE_FINAL:
        return not intermediate
    return True                      # "all" とその他 (未知の値は従来どおり全部)


# 判定で選ばれたエンコーダを返す (失敗が上限に達していたら "")
def _probed_encoder(settings):
    probe = settings.get("hardware_probe")
    if not isinstance(probe, dict):
        return ""
    if int(probe.get("failures") or 0) >= hwaccel.FAILURE_LIMIT:
        return ""
    return str(probe.get("encoder") or "").strip()


# エンコーダ 1 つぶんの品質設定を返す
def _hardware_quality_entry(settings, encoder):
    table = (settings or {}).get("hardware_quality")
    if not isinstance(table, dict):
        return None
    entry = table.get(str(encoder))
    return entry if isinstance(entry, dict) else None


# ハードウェアエンコーダの品質オプションを組み立てる (§3.1)
#
# -crf は libx264 専用のため、エンコーダごとのオプション名 (quality_opt) へ読み替える。
# intermediate=True では intermediate_quality を使う (無ければ quality)。
def hardware_quality_options(ffmpeg_settings, encoder, intermediate=False):
    entry = _hardware_quality_entry(ffmpeg_settings, encoder) or {}
    options = []
    preset = str(entry.get("preset", "") or "").strip()
    if preset:
        options += ["-preset", preset]
    quality_opt = str(entry.get("quality_opt", "") or "").strip()
    if quality_opt:
        value = entry.get("intermediate_quality") if intermediate else None
        if value is None:
            value = entry.get("quality")
        if value is not None:
            options += [quality_opt, str(value)]
    extra = entry.get("extra")
    if isinstance(extra, (list, tuple)):
        options += [str(item) for item in extra]
    return options


# 「PC性能判定」で速さを測るときの条件を設定から読む (ver16 resolve2 §1.3)
#
# setting.json の ffmpeg.hardware_measure をそのまま hwaccel.measure() の引数名へ写す。
# 値が無い・型が違うキーは落とし、モジュールの既定 (同じ値) で測らせる。
# 素材の寸法と尺を変えると判定の精度と待ち時間が変わるため、設定で持たせてある。
def hardware_measure_options(ffmpeg_settings):
    source = (ffmpeg_settings or {}).get("hardware_measure")
    if not isinstance(source, dict):
        return {}
    options = {}
    size = str(source.get("size", "") or "").strip()
    if size:
        options["size"] = size
    for key, name in (("rate", "rate"), ("duration_sec", "duration_sec"),
                      ("timeout_sec", "timeout_sec")):
        value = source.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if value > 0:
            options[name] = value
    return options


# 最初の書き出しの前に 1 回だけ GPU を判定する (§2.1)
#
# すでに覚えてある判定結果が使える (指紋が一致し、失敗が上限未満) ならそれを使う。
# 測ったときは setting.json へ覚えさせ、**渡された ffmpeg_settings にも書き戻す**
# (このジョブからすぐ使えるようにするため)。
# 判定に失敗しても例外は投げない (書き出しは CPU で続けられる)。
#
# force=True は覚えてある結果を無視して測り直す (resolve2 §5)。
#   ・ドライバを入れ直しただけでは指紋が変わらないため、手で測り直す口が要る
#   ・実ジョブで 2 回失敗して CPU 固定になったあと、再挑戦する手段にもなる
#     (測り直すと failures が 0 に戻る)
# progress_cb(ratio, label) は**測りに行くときだけ** 1 回呼ぶ (resolve2 Q5)。
# 覚えてある結果を使うときは呼ばない (一瞬だけ表示が入れ替わるのを避ける)。
def prepare_hardware_encode(ffmpeg_settings, force=False, progress_cb=None):
    settings = ffmpeg_settings
    if not isinstance(settings, dict):
        return ""
    if _hardware_mode(settings).lower() != _HW_AUTO:
        return hardware_encoder(settings)    # off・直接指定・キー無し。測る必要がない
    exe = get_ffmpeg_exe(settings)
    adapters = hwaccel.video_adapters()
    app_version = _app_version()
    probe = settings.get("hardware_probe")
    if not force and hwaccel.is_probe_valid(probe, adapters, exe, app_version):
        return hardware_encoder(settings)
    # 候補が固まる環境では 1 候補 20 秒・再試行こみで最悪 120 秒かかる。
    # 何も出ないと「実行を押したのに動かない」= フリーズと見分けが付かないため、
    # 判定に入ることだけは伝える (resolve2 §11 Q5)。
    _notify_progress(progress_cb, tr("出力環境を確認しています"))
    try:
        result = hwaccel.probe(
            exe, adapters, app_version,
            quality_resolver=lambda name: hardware_quality_options(settings, name),
        )
    except Exception:                        # noqa: BLE001 (判定の失敗で書き出しを止めない)
        _logger.warning("GPU の判定に失敗しました (CPU で続行します)", exc_info=True)
        return ""
    settings["hardware_probe"] = result
    _save_hardware_probe(result)
    return hardware_encoder(settings)


# 「PC性能判定」の入口 — 可否に加えて CPU と GPU の速さを測る (resolve2 §1・§4)
#
# 画面 (設定画面のボタン / チュートリアル W5) はこれを呼ぶ。自動判定と違い
# **覚えてある結果は見ない** (押した意味が無くなるため / §5)。
#   progress_cb(段階, 何番目, 全部で幾つ) : 段階は hwaccel.STEP_* の文字列
#   cancel_cb() が True を返したら中止し、**None を返して何も保存しない**
# 戻り値は保存済みの hardware_probe (中止・失敗のときは None)。
def measure_hardware_encode(ffmpeg_settings, progress_cb=None, cancel_cb=None):
    settings = ffmpeg_settings
    if not isinstance(settings, dict):
        return None
    exe = get_ffmpeg_exe(settings)
    try:
        result = hwaccel.probe_and_measure(
            exe, hwaccel.video_adapters(), _app_version(),
            quality_resolver=lambda name: hardware_quality_options(settings, name),
            cpu_encoder=str(settings.get("video_codec", hwaccel.CPU_ENCODER)
                            or hwaccel.CPU_ENCODER),
            cpu_quality_options=_cpu_quality_options(settings),
            measure_options=hardware_measure_options(settings),
            progress_cb=progress_cb, cancel_cb=cancel_cb,
        )
    except Exception:                        # noqa: BLE001 (判定の失敗で画面を壊さない)
        _logger.warning("PC性能判定に失敗しました", exc_info=True)
        return None
    if result is None:                       # 中止された (未判定のまま残す)
        _logger.info("PC性能判定は中止されました")
        return None
    settings["hardware_probe"] = result
    _save_hardware_probe(result)
    return result


# 比較相手 (CPU) の品質オプション。従来の書き出しと同じ指定で測る
def _cpu_quality_options(settings):
    return [
        "-preset", str(settings.get("preset", "medium") or "medium"),
        "-crf", str(settings.get("crf", 20)),
    ]


# 進捗を 1 行知らせる (画面の都合で判定を止めない)
def _notify_progress(progress_cb, label):
    if progress_cb is None:
        return
    try:
        progress_cb(0.0, label)
    except Exception:                        # noqa: BLE001
        _logger.info("判定の進捗を通知できませんでした", exc_info=True)


# 実ジョブで落ちたことを覚える (§5)
#
# 2 回失敗したら encoder を空へ戻し、以後は CPU で動かす
# (毎回 2 度手間になるのを防ぐ)。
def note_hardware_failure(ffmpeg_settings):
    if not isinstance(ffmpeg_settings, dict):
        return
    probe = ffmpeg_settings.get("hardware_probe")
    if not isinstance(probe, dict):
        return
    probe["failures"] = int(probe.get("failures") or 0) + 1
    if probe["failures"] >= hwaccel.FAILURE_LIMIT:
        _logger.warning(
            "GPU での書き出しが %d 回失敗したため、以後は CPU で書き出します",
            probe["failures"])
        probe["encoder"] = ""
    _save_hardware_probe(probe)


# 判定結果を setting.json へ覚えさせる
#
# settings_window は PySide6 を読み込むため、**ここでだけ遅延 import する**
# (ffmpeg_runner を import しただけで Qt が立ち上がらないようにするため)。
def _save_hardware_probe(probe):
    try:
        from ..settings.settings_window import save_hardware_probe  # noqa: PLC0415
        save_hardware_probe(probe)
    except Exception:                        # noqa: BLE001 (保存の失敗で処理を止めない)
        _logger.warning("GPU の判定結果を保存できませんでした", exc_info=True)


# アプリの版を返す (指紋に混ぜる / §2.3)
def _app_version():
    try:
        from ..version import __version__     # noqa: PLC0415
        return str(__version__)
    except Exception:                        # noqa: BLE001
        return ""


# ハードウェアエンコードのコマンドを CPU 用へ差し替える (§5)
#
# build_encode_options が作った**連続した並び**をそのまま探して置き換える。
# 見つからなければ (呼び出し側が独自に組んだコマンド) None を返し、やり直さない。
# intermediate は中間ファイル用に組まれたコマンドかどうか。
def cpu_fallback_command(command, ffmpeg_settings, audio_codec=None):
    if not command:
        return None
    items = [str(item) for item in command]
    for intermediate in (False, True):
        encoder = hardware_encoder(ffmpeg_settings, intermediate=intermediate)
        if not encoder:
            continue
        hardware = ["-c:v", encoder,
                    *hardware_quality_options(ffmpeg_settings, encoder,
                                              intermediate=intermediate)]
        start = _find_subsequence(items, hardware)
        if start < 0:
            continue
        cpu = _cpu_video_options(ffmpeg_settings, intermediate, audio_codec)
        return items[:start] + cpu + items[start + len(hardware):]
    return None


# CPU (libx264) 用の映像オプションだけを返す
def _cpu_video_options(ffmpeg_settings, intermediate, audio_codec):
    settings = ffmpeg_settings or {}
    if intermediate and audio_codec:
        return ["-c:v", settings.get("video_codec", "libx264"),
                "-preset", intermediate_preset(settings),
                "-crf", intermediate_crf(settings)]
    return ["-c:v", settings.get("video_codec", "libx264"),
            "-preset", settings.get("preset", "medium"),
            "-crf", str(settings.get("crf", 20))]


# items の中から needle (連続した並び) の開始位置を返す。無ければ -1。
def _find_subsequence(items, needle):
    if not needle:
        return -1
    last = len(items) - len(needle)
    for index in range(last + 1):
        if items[index:index + len(needle)] == needle:
            return index
    return -1
