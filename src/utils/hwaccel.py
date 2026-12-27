# GPU (ハードウェアエンコーダ) を使えるかの判定 (docs/request/ver16/resolve.md §2)
#
# 利用者ごとに PC の構成が違うため、**実際に短いエンコードを 1 回流して可否を確かめる**。
# 初期化が通るだけでは実エンコードで落ちる例があるため、能力一覧の照会では足りない。
#
# 判定結果は setting.json の ffmpeg.hardware_probe に覚えさせ、GPU・ドライバ・FFmpeg・
# アプリのいずれかが変わったときだけ測り直す (指紋 / §2.3)。
#
# 可否だけでなく **CPU と GPU のどちらが速く書き出せるか** も測れる
# (docs/request/ver16/resolve2.md §1 / Q1)。可否判定は書き出しの直前に自動で走るが、
# 速さの実測は時間が掛かるため「PC性能判定」として画面から走らせる (同 §4・§9)。
#
# このモジュールは **Qt を import しない**。settings の dict を受けて dict を返す純ロジックに
# 寄せ、保存だけ settings_window.save_hardware_probe() へ委ねる (tutorial/state.py と同じ作り)。
#
# 追加同梱は無い。候補のエンコーダはいずれも同梱 FFmpeg に入っており、必要な DLL は
# 利用者の GPU ドライバに同梱される (nvcuda.dll は CUDA Toolkit ではなくドライバ同梱 / §0.3)。
import datetime
import os
import subprocess
import time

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

# 1 候補を試す回数 (実装時の実測で判明 / resolve2 §1.5)
#
# 開発機で 6 フレームの可否判定を 15 回繰り返すと **1 回だけ**
# 「Invalid FrameType:0」で落ちた (約 7%)。続けて走らせると稀に起こる QSV 側の
# 不調で、次の試行では通る。1 回で見切ると「PC性能判定」を押した利用者の数 % へ
# 「GPU が使えません」と誤って伝えてしまうため、落ちたときだけもう 1 回試す。
# 使えない環境 (ドライバが無い) の失敗は 1 回 0.3 秒以下なので、
# 判定全体で増えるのは最悪 1 秒ほどである。
_PROBE_ATTEMPTS = 2

# 実ジョブでこの回数ぶん失敗したら、以後は CPU で動かす (§5)
FAILURE_LIMIT = 2

# ------------------------------------------------------------------
# 速さの実測 (resolve2 §1 / Q7 は 2026-12-27 の実測で決定)
#
# 素材は **testsrc2 を直接流す**。一度ファイルへ書く案 (resolve2 §1.3 (b)) と比べた
# 開発機の実測 (1080p60 / 10 秒) は
#   (a) 直接  : h264_qsv 2531ms / libx264 4579ms  → 比 1.81
#   (b) ファイル: h264_qsv 3609ms / libx264 6078ms → 比 1.68
# で、**素材生成の負荷は CPU 側・GPU 側の両方へ等しく乗るため差は埋もれない**。
# (b) はデコードの分が両方へ乗って比がむしろ縮み、ディスクも数十 MB 使うため採らない。
#
# 尺は 10 秒。初期化を差し引いた実効の比は 5 秒で 3.07・10 秒で 3.64・20 秒で 3.06・
# 30 秒で 3.15 と 5 秒から安定していたが、判定自体が「可否 + GPU + CPU (打ち切り)」で
# 6 秒前後に収まるため、余裕を見て 10 秒を採る (resolve.md §0.2 の実測素材とも揃う)。
#
# 寸法は出力設定と揃える (resolve2 §1.3)。値は S2 で setting.json へ出す。
# ------------------------------------------------------------------
MEASURE_SIZE = "1920x1080"
MEASURE_RATE = 60
MEASURE_DURATION_SEC = 10

# 1 本あたりの打ち切り秒数。実測は 10 秒素材で CPU 5.5 秒・GPU 2.2 秒だったが、
# 極端に遅い PC でも終われるよう広く取る (固まる環境向けの安全弁)。
MEASURE_TIMEOUT_SEC = 180

# 実行中の様子を見に行く間隔 (中止・打ち切りの判断をこの粒度で行う)
_POLL_INTERVAL_SEC = 0.1

# 比較相手の CPU エンコーダ (呼び出し側が setting.json の video_codec を渡す)
CPU_ENCODER = "libx264"

# 1 本ぶんの実行結果
STATUS_OK = "ok"                 # 最後まで通った
STATUS_ERROR = "error"           # 落ちた (returncode が 0 以外・起動できない)
STATUS_LIMIT = "limit"           # 相手の所要を超えたので測るのをやめた (§1.1 の段階 3)
STATUS_TIMEOUT = "timeout"       # 打ち切り秒数を超えた
STATUS_CANCELLED = "cancelled"   # 利用者が中止した

# 進捗の段階 (resolve2 §4)。文言は画面側が tr() で持つ (ここは Qt を import しない)
STEP_PROBE = "probe"             # 使える GPU を探しています…
STEP_GPU = "gpu"                 # GPU で書き出す速さを測っています…
STEP_CPU = "cpu"                 # CPU で書き出す速さを測っています…
STEP_SUMMARY = "summary"         # 結果をまとめています…
MEASURE_STEPS = (STEP_PROBE, STEP_GPU, STEP_CPU, STEP_SUMMARY)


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
    status, _elapsed_ms, detail = probe_encoder_timed(
        ffmpeg_exe, encoder, quality_options, timeout_sec)
    if status == STATUS_OK:
        return True, ""
    if status != STATUS_ERROR:
        _logger.info("判定: %s は %s で終わりました", encoder, status)
    return False, detail


# 1 つの候補を試し、所要 (ms) もあわせて返す
#
# この 6 フレームの所要が **プロセス初期化の近似** になる (resolve2 §1.2)。
# 開発機では h264_qsv が 625〜750 ms・libx264 が 47〜63 ms で、
# 10 秒素材の所要 (2171 ms / 5454 ms) から引くと実ジョブに近い比較になる。
def probe_encoder_timed(ffmpeg_exe, encoder, quality_options=(),
                        timeout_sec=_PROBE_TIMEOUT_SEC, cancel_cb=None, runner=None):
    run = runner or _run_timed
    source = "color=c=black:s=%s:r=%d:d=%s" % (_PROBE_SIZE, _PROBE_RATE, _PROBE_DURATION)
    command = _encode_command(ffmpeg_exe, source, encoder, quality_options)
    return run(command, timeout_sec, None, cancel_cb)


# 素材を lavfi で作って捨て出力へ流すコマンドを組む
#
# 出力は -f null で捨てるためディスクを汚さない。
# quality_options には §3.1 の読み替え済みオプションを渡す (品質指定ごと確かめるため)。
def _encode_command(ffmpeg_exe, source, encoder, quality_options=()):
    return [
        str(ffmpeg_exe), "-hide_banner", "-loglevel", "error", "-nostdin",
        "-f", "lavfi", "-i", str(source),
        "-c:v", str(encoder),
        *[str(value) for value in quality_options],
        "-f", "null", "-",
    ]


# FFmpeg を 1 本走らせ、(状態, 所要 ms, 一行目のエラー) を返す
#
# subprocess.run ではなく Popen で回すのは、**走っている最中に中止と打ち切りを
# 判断する**ため (resolve2 §1.1 の段階 3 / §4 の中止)。
# limit_ms を超えた時点で止めると「どちらが速いか」だけは分かるので、
# 遅いほうを最後まで待たずに済む。
def _run_timed(command, timeout_sec, limit_ms=None, cancel_cb=None):
    start = time.monotonic()
    try:
        process = subprocess.Popen(                      # noqa: S603
            command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=no_window_creationflags(),
        )
    except (OSError, subprocess.SubprocessError) as error:
        _logger.info("実行できませんでした (%s)", error)
        return STATUS_ERROR, 0.0, str(error)
    while process.poll() is None:
        elapsed_ms = (time.monotonic() - start) * 1000.0
        if cancel_cb is not None and cancel_cb():
            _stop(process)
            return STATUS_CANCELLED, elapsed_ms, ""
        if limit_ms is not None and elapsed_ms >= limit_ms:
            _stop(process)
            return STATUS_LIMIT, elapsed_ms, ""
        if elapsed_ms >= float(timeout_sec) * 1000.0:
            _stop(process)
            return STATUS_TIMEOUT, elapsed_ms, ""
        time.sleep(_POLL_INTERVAL_SEC)
    elapsed_ms = (time.monotonic() - start) * 1000.0
    _stdout, stderr = process.communicate()
    if process.returncode == 0:
        return STATUS_OK, elapsed_ms, ""
    detail = (stderr or b"").decode("utf-8", "replace").strip()
    return STATUS_ERROR, elapsed_ms, detail.splitlines()[0] if detail else ""


# 走っている FFmpeg を止める (中止・打ち切り・時間切れ)
def _stop(process):
    try:
        process.terminate()
        process.communicate(timeout=5)
    except (OSError, subprocess.SubprocessError):
        try:
            process.kill()
            process.communicate(timeout=5)
        except (OSError, subprocess.SubprocessError):
            _logger.info("判定に使った FFmpeg を止められませんでした", exc_info=True)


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
        detail = ""
        for attempt in range(1, _PROBE_ATTEMPTS + 1):
            ok, detail = run_probe(ffmpeg_exe, encoder, options)
            if ok:
                _logger.info("判定: %s を使用します", encoder)
                chosen = encoder
                break
            # 稀に起こる不調と、本当に使えない環境を 1 回では見分けられない (_PROBE_ATTEMPTS)
            if attempt < _PROBE_ATTEMPTS:
                _logger.info("判定: %s が %d 回目で落ちました (%s)。もう 1 回試します",
                             encoder, attempt, detail or "理由不明")
        if chosen:
            break
        _logger.info("判定: %s は使えません (%s)", encoder, detail or "理由不明")
    if not chosen:
        _logger.info("判定: 使えるハードウェアエンコーダが無いため CPU で書き出します")
    return {
        "fingerprint": fingerprint(adapters, ffmpeg_exe, app_version),
        "encoder": chosen,
        "checked_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "failures": 0,
        # 速さまで測ったか (resolve2 §6)。可否だけの判定では false のままになり、
        # 設定画面に「速さはまだ測っていません」と出る (§3.1)。
        "measured": False,
        "gpu_ms": 0,
        "cpu_ms": 0,
    }


# 1 つのエンコーダで実際に 1 本エンコードし、実効の所要 (ms) を返す (resolve2 §1)
#
# 戻り値は (状態, 実効 ms, 初期化 ms)。
# **初期化を差し引く**のが要点である (§1.2)。判定用の短い素材ではプロセス初期化が
# 支配的になり (開発機の h264_qsv で 0.7 秒)、実ジョブ (10 分以上を 1 プロセス) とは
# 比率がまるで違うため、差し引かないと速い GPU を「遅い」と誤判定する。
#
# limit_ms を渡すと、その時間を超えた時点で測るのをやめて STATUS_LIMIT を返す。
# 知りたいのは順序だけで秒数ではないため (ver16 resolve2 Q2)、遅いほうは待たなくてよい。
def measure(ffmpeg_exe, encoder, quality_options=(), limit_ms=None, cancel_cb=None,
            duration_sec=MEASURE_DURATION_SEC, size=MEASURE_SIZE, rate=MEASURE_RATE,
            timeout_sec=MEASURE_TIMEOUT_SEC, runner=None):
    run = runner or _run_timed
    # 1. 初期化の近似 (6 フレーム)。ここも稀な不調で落ちるため試行を重ねる (_PROBE_ATTEMPTS)
    for _attempt in range(_PROBE_ATTEMPTS):
        status, init_ms, detail = probe_encoder_timed(
            ffmpeg_exe, encoder, quality_options, cancel_cb=cancel_cb, runner=run)
        if status != STATUS_ERROR:
            break
    if status != STATUS_OK:
        _logger.info("速さ: %s の初期化を測れませんでした (%s)", encoder, detail or status)
        return status, 0.0, 0.0
    # 2. 本番 (出力設定と同じ寸法・フレームレートの素材を duration_sec 秒)
    source = "testsrc2=s=%s:r=%d:d=%s" % (size, rate, duration_sec)
    command = _encode_command(ffmpeg_exe, source, encoder, quality_options)
    limit_total = None if limit_ms is None else float(limit_ms) + init_ms
    status, total_ms, detail = run(command, timeout_sec, limit_total, cancel_cb)
    effective_ms = max(total_ms - init_ms, 0.0)
    _logger.info("速さ: %s = %.0fms (実測 %.0fms − 初期化 %.0fms) %s",
                 encoder, effective_ms, total_ms, init_ms,
                 "" if status == STATUS_OK else "/ %s %s" % (status, detail))
    return status, effective_ms, init_ms


# 可否を判定したうえで CPU と GPU の速さを比べ、速いほうを採る (resolve2 §1・§4)
#
# 「PC性能判定」の本体。段階ごとに progress_cb(段階, 何番目, 全部で幾つ) を呼ぶため、
# 画面はそれを文言へ訳して出す (このモジュールは Qt を import しない)。
# 中止されたときは **None を返す** (結果を書かず、未判定のまま残す / §4)。
def probe_and_measure(ffmpeg_exe, adapters, app_version, quality_resolver=None,
                      cpu_encoder=CPU_ENCODER, cpu_quality_options=(),
                      measure_options=None,
                      prober=None, measurer=None, progress_cb=None, cancel_cb=None):
    measure_speed = measurer or measure
    # 素材の寸法・尺は setting.json の ffmpeg.hardware_measure から来る (resolve2 §1.3)。
    # 渡されなければモジュールの既定 (= 同じ値) で測る。
    conditions = dict(measure_options or {})
    _notify(progress_cb, STEP_PROBE)
    result = probe(ffmpeg_exe, adapters, app_version,
                   quality_resolver=quality_resolver, prober=prober)
    if cancel_cb is not None and cancel_cb():
        return None
    encoder = str(result.get("encoder") or "")
    if not encoder:
        result["measured"] = True        # 使える GPU が無いので、速さを測るまでもない
        return result

    # GPU 側
    _notify(progress_cb, STEP_GPU)
    options = list(quality_resolver(encoder)) if quality_resolver else []
    status, gpu_ms, _init_ms = measure_speed(
        ffmpeg_exe, encoder, options, cancel_cb=cancel_cb, **conditions)
    if status == STATUS_CANCELLED:
        return None
    if status != STATUS_OK:
        # 6 フレームは通ったのに 10 秒で落ちた = 実ジョブでも落ちる見込み
        _logger.warning("速さ: %s で書き出せなかったため CPU で書き出します (%s)",
                        encoder, status)
        result["measured"] = True
        result["encoder"] = ""
        return result

    # CPU 側 (GPU の所要を超えた時点で打ち切る)
    _notify(progress_cb, STEP_CPU)
    cpu_status, cpu_ms, _cpu_init = measure_speed(
        ffmpeg_exe, cpu_encoder, list(cpu_quality_options),
        limit_ms=gpu_ms, cancel_cb=cancel_cb, **conditions)
    if cpu_status == STATUS_CANCELLED:
        return None

    _notify(progress_cb, STEP_SUMMARY)
    result["measured"] = True
    result["gpu_ms"] = int(round(gpu_ms))
    result["cpu_ms"] = int(round(cpu_ms))
    if cpu_status == STATUS_LIMIT:
        _logger.info("速さ: %s=%dms / %s は %dms で打ち切り (GPU のほうが速い)",
                     encoder, result["gpu_ms"], cpu_encoder, result["cpu_ms"])
    elif cpu_status != STATUS_OK:
        # CPU 側が測れないのは想定外。GPU は通っているので GPU を採る
        _logger.warning("速さ: %s を測れませんでした (%s)。%s を使います",
                        cpu_encoder, cpu_status, encoder)
    elif cpu_ms < gpu_ms:
        _logger.info("速さ: %s=%dms / %s=%dms → この PC では CPU のほうが速いため "
                     "CPU で書き出します",
                     encoder, result["gpu_ms"], cpu_encoder, result["cpu_ms"])
        result["encoder"] = ""
    else:
        _logger.info("速さ: %s=%dms / %s=%dms → GPU で書き出します",
                     encoder, result["gpu_ms"], cpu_encoder, result["cpu_ms"])
    return result


# 進捗の段階を画面へ知らせる (失敗しても判定は続ける)
def _notify(progress_cb, step):
    if progress_cb is None:
        return
    try:
        progress_cb(step, MEASURE_STEPS.index(step) + 1, len(MEASURE_STEPS))
    except Exception:                    # noqa: BLE001 (画面の都合で判定を止めない)
        _logger.info("判定の進捗を通知できませんでした", exc_info=True)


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
