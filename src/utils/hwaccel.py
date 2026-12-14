# GPU (ハードウェアエンコーダ) を使えるかの判定 (docs/request/ver16/resolve.md §2)
#
# 利用者ごとに PC の構成が違うため、**実際に短いエンコードを 1 回流して可否を確かめる**。
# 初期化が通るだけでは実エンコードで落ちる例があるため、能力一覧の照会では足りない。
#
# 判定結果は setting.json の ffmpeg.hardware_probe に覚えさせ、GPU・ドライバ・FFmpeg・
# アプリのいずれかが変わったときだけ測り直す (指紋 / §2.3)。
#
# このモジュールは **Qt を import しない**。settings の dict を受けて dict を返す純ロジックに
# 寄せ、保存だけ settings_window.save_hardware_probe() へ委ねる (tutorial/state.py と同じ作り)。
#
# 追加同梱は無い。候補のエンコーダはいずれも同梱 FFmpeg に入っており、必要な DLL は
# 利用者の GPU ドライバに同梱される (nvcuda.dll は CUDA Toolkit ではなくドライバ同梱 / §0.3)。
import datetime
import os
import subprocess

from .logger import get_logger
from .proc import no_window_creationflags

_logger = get_logger(__name__)

# GPU の名前とドライバ版を読むレジストリ (§0.4)。WMI は 1 秒前後かかるため使わない。
_DISPLAY_CLASS_KEY = (
    r"SYSTEM\CurrentControlSet\Control\Class"
    r"\{4d36e968-e325-11ce-bfc1-08002be10318}"
)

# ベンダー別の候補 (§2.2 / ver16 Q1・Q4)。
# h264_mf は品質指定の幅が狭いため入れない (Q4)。増やすときはこの表へ 1 行足す。
_VENDOR_CANDIDATES = (
    ("nvidia", ("h264_nvenc",)),
    ("intel", ("h264_qsv",)),
    ("amd", ("h264_amf",)),
    ("radeon", ("h264_amf",)),
)

# GPU を判別できなかったときに試す順 (§2.2)
_UNKNOWN_CANDIDATES = ("h264_qsv", "h264_nvenc", "h264_amf")

# 判定に使う尺。640x360 を 6 フレーム = 実測で成功 1.6 秒以下・失敗 0.3 秒以下。
_PROBE_SIZE = "640x360"
_PROBE_RATE = 30
_PROBE_DURATION = 0.2

# 1 候補あたりの打ち切り秒数 (ドライバが固まる場合に備える)
_PROBE_TIMEOUT_SEC = 20

# 実ジョブでこの回数ぶん失敗したら、以後は CPU で動かす (§5)
FAILURE_LIMIT = 2


# 画面アダプタの一覧を (名前, ドライバ版) で返す (§0.4)
#
# レジストリが読めない環境 (Windows 以外・権限不足) では空リストを返し、
# 呼び出し側は「判別できない」として全候補を試す。
def video_adapters():
    try:
        import winreg
    except ImportError:
        return []
    found = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _DISPLAY_CLASS_KEY) as root:
            index = 0
            while True:
                try:
                    name = winreg.EnumKey(root, index)
                except OSError:
                    break
                index += 1
                if not name.isdigit():
                    continue
                try:
                    with winreg.OpenKey(root, name) as sub:
                        desc = str(winreg.QueryValueEx(sub, "DriverDesc")[0])
                        version = str(winreg.QueryValueEx(sub, "DriverVersion")[0])
                except OSError:
                    continue
                found.append((desc, version))
    except OSError:
        _logger.info("画面アダプタを読み取れませんでした (CPU で続行します)", exc_info=True)
        return []
    return found


# 試すエンコーダの順を決める (§2.2)
#
# 複数の GPU が載っている PC (内蔵 + 外付け) では、見つかったベンダーの候補を
# 見つかった順に並べ、重複は取り除く。
def candidates_for(adapters):
    order = []
    for desc, _version in adapters or []:
        lowered = str(desc).lower()
        for keyword, encoders in _VENDOR_CANDIDATES:
            if keyword not in lowered:
                continue
            for encoder in encoders:
                if encoder not in order:
                    order.append(encoder)
    if not order:
        return list(_UNKNOWN_CANDIDATES)
    return order


# 判定結果を使い回してよいかを見分ける指紋 (§2.3)
#
# GPU 名・ドライバ版・FFmpeg の実行ファイル・アプリ版のどれかが変われば別の指紋になり、
# 次の書き出しのときに測り直される。FFmpeg は版の文字列を取りに行くと 1 プロセス
# 起動するため、実行ファイルのパスと更新時刻・サイズで代用する。
def fingerprint(adapters, ffmpeg_exe, app_version):
    parts = ["|".join((str(desc), str(version))) for desc, version in adapters or []]
    parts.append(str(app_version or ""))
    parts.append(_file_stamp(ffmpeg_exe))
    return "/".join(parts)


# 実行ファイルの「パス + サイズ + 更新時刻」を 1 行にする (差し替えの検出用)
def _file_stamp(path):
    text = str(path or "")
    try:
        stat = os.stat(text)
    except OSError:
        return text
    return "%s:%d:%d" % (text, stat.st_size, int(stat.st_mtime))


# 1 つの候補を実際に試す (§2.2)
#
# 6 フレームを本当にエンコードし、returncode が 0 なら使えると判断する。
# 出力は -f null で捨てるためディスクを汚さない。
# quality_options には §3.1 の読み替え済みオプションを渡す (品質指定ごと確かめるため)。
def probe_encoder(ffmpeg_exe, encoder, quality_options=(), timeout_sec=_PROBE_TIMEOUT_SEC):
    command = [
        str(ffmpeg_exe), "-hide_banner", "-loglevel", "error", "-nostdin",
        "-f", "lavfi",
        "-i", "color=c=black:s=%s:r=%d:d=%s" % (_PROBE_SIZE, _PROBE_RATE, _PROBE_DURATION),
        "-c:v", str(encoder),
        *[str(value) for value in quality_options],
        "-f", "null", "-",
    ]
    try:
        completed = subprocess.run(
            command, capture_output=True, timeout=timeout_sec,
            creationflags=no_window_creationflags(),
        )
    except (OSError, subprocess.SubprocessError) as error:
        _logger.info("判定: %s は実行できませんでした (%s)", encoder, error)
        return False, str(error)
    if completed.returncode == 0:
        return True, ""
    detail = (completed.stderr or b"").decode("utf-8", "replace").strip()
    return False, detail.splitlines()[0] if detail else ""


# 候補を順に試し、最初に成功したエンコーダを返す (§2.2)
#
# quality_resolver(encoder) は、その候補の品質オプション列を返す呼び出し。
# 全部失敗したら encoder が空 (= CPU を使う) の結果を返す。
# 戻り値は setting.json の ffmpeg.hardware_probe へそのまま入る形。
def probe(ffmpeg_exe, adapters, app_version, quality_resolver=None, prober=None):
    run_probe = prober or probe_encoder
    order = candidates_for(adapters)
    names = ", ".join("%s (%s)" % (desc, version) for desc, version in adapters or [])
    _logger.info("判定開始: GPU=[%s] 候補=%s", names or "不明", ", ".join(order))
    chosen = ""
    for encoder in order:
        options = list(quality_resolver(encoder)) if quality_resolver else []
        ok, detail = run_probe(ffmpeg_exe, encoder, options)
        if ok:
            _logger.info("判定: %s を使用します", encoder)
            chosen = encoder
            break
        _logger.info("判定: %s は使えません (%s)", encoder, detail or "理由不明")
    if not chosen:
        _logger.info("判定: 使えるハードウェアエンコーダが無いため CPU で書き出します")
    return {
        "fingerprint": fingerprint(adapters, ffmpeg_exe, app_version),
        "encoder": chosen,
        "checked_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "failures": 0,
    }


# 覚えてある判定結果をそのまま使ってよいか (§2.3)
#
# 指紋が一致していて、実ジョブでの失敗が上限に達していなければ使い回す。
def is_probe_valid(probe_result, adapters, ffmpeg_exe, app_version):
    if not isinstance(probe_result, dict):
        return False
    if not str(probe_result.get("fingerprint") or ""):
        return False
    if probe_result["fingerprint"] != fingerprint(adapters, ffmpeg_exe, app_version):
        return False
    return int(probe_result.get("failures") or 0) < FAILURE_LIMIT
