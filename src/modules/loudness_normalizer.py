# ラウドネス正規化モジュール (resolve22)
# YouTube 向けに音声を Integrated -14.0 LUFS / True Peak -1.0 dBTP へ正規化する。
# FFmpeg loudnorm (EBU R128) の 2 パスを既定とする:
#   1パス目: -af loudnorm=...:print_format=json -f null - で実測値を取得
#   2パス目: 実測値 + linear=true で線形適用 (ダイナミクス維持)。映像は -c:v copy (無劣化)
# 正規化は品質改善の工程のため、測定・適用の失敗では処理を止めず
# 元パスのまま次工程へ継続する (resolve22 §7 / §10-7 スキップ継続)。
import json
import os
import subprocess

from ..exceptions import DiskSpaceError, FFmpegError
from ..utils.logger import get_logger
from ..utils.proc import no_window_creationflags
from ..utils.progress import run_ffmpeg_progress
from . import ffmpeg_runner

_logger = get_logger(__name__)

# 正規化済み中間ファイル名 (クリップ用パイプライン / resolve22 §5.3)
_INTERMEDIATE_NAME = "loudness_normalized.mp4"

# 2パス目の出力 JSON から読む実測値 (F13 / docs/quality/resolve1.md §4.3 F13)
# loudnorm は線形ゲインが True Peak 目標を破ると黙ってダイナミックへ落ちるため、
# 実際に線形で適用できたかを記録する。
_OUTPUT_KEYS = ("output_i", "output_tp", "output_lra", "normalization_type")

# 2パス目へ引き渡す実測値の対応 (1パス目 JSON キー → loudnorm パラメータ名)
_MEASURED_KEYS = (
    ("input_i", "measured_I"),
    ("input_tp", "measured_TP"),
    ("input_lra", "measured_LRA"),
    ("input_thresh", "measured_thresh"),
)


# loudness 設定を既定値で補完して返す (resolve22 §6)
# _merge_with_defaults はセクション単位の浅いマージのため、キー欠落はここで既定へ戻す。
def loudness_config(settings):
    cfg = settings.get("loudness", {}) if isinstance(settings, dict) else {}
    if not isinstance(cfg, dict):
        cfg = {}
    return {
        # 正規化 ON/OFF (false で従来挙動)
        "enabled": bool(cfg.get("enabled", True)),
        # Integrated 目標 (LUFS) = YouTube 推奨 (要望 A2)
        "target_i": float(cfg.get("target_i", -14.0)),
        # True Peak 目標 (dBTP) (要望 A2)
        "target_tp": float(cfg.get("target_tp", -1.0)),
        # Loudness Range 目標 (LU)
        "target_lra": float(cfg.get("target_lra", 11.0)),
        # true=2パス測定+線形適用 (精度優先) / false=1パス dynamic
        "two_pass": bool(cfg.get("two_pass", True)),
        # 適用パスの音声ビットレート (中間ファイル用)
        "audio_bitrate": str(cfg.get("audio_bitrate", "192k") or "192k"),
        # これ未満の素材は正規化をスキップする (F12)。
        # EBU R128 の Integrated は一定の長さを要するため、短すぎる素材では
        # 測定が成り立たず極端なゲインが掛かる恐れがある。0 で無効。
        "min_duration_sec": float(cfg.get("min_duration_sec", 5.0) or 0.0),
        # 最終出力を測って差を補正する (F10)
        "verify_output": bool(cfg.get("verify_output", True)),
        "correct_output": bool(cfg.get("correct_output", True)),
        "correct_tolerance_lu": float(cfg.get("correct_tolerance_lu", 0.5) or 0.0),
        # ラウドネスを「どの範囲で測るか」(resolve3 R7)
        #   "selected" : 採用区間だけを繋いで測る (推奨)
        #   "vod"      : 全長を測る (従来 / 切り戻し)
        "measure_scope": str(cfg.get("measure_scope", "selected")
                             or "selected").strip().lower(),
        # 区間測定で concat へ渡す入力数の上限 (超えたら長い順に間引く)
        "measure_max_ranges": max(int(cfg.get("measure_max_ranges", 20) or 0), 1),
    }


# 数値を loudnorm パラメータ表記へ整形する (-14.0 → "-14" / -0.3 → "-0.3")
def _num(value):
    return f"{float(value):g}"


# loudnorm フィルタ文字列を組み立てる (純関数 / resolve22 §5.2)
# measured を与えると 2パス目 (実測値 + 線形適用)、print_json で 1パス目 (測定) 用になる。
def build_loudnorm_filter(cfg, measured=None, print_json=False):
    parts = [
        f"I={_num(cfg['target_i'])}",
        f"TP={_num(cfg['target_tp'])}",
        f"LRA={_num(cfg['target_lra'])}",
    ]
    if measured is not None:
        for src_key, param in _MEASURED_KEYS:
            parts.append(f"{param}={_num(measured[src_key])}")
        parts.append(f"offset={_num(measured.get('target_offset', 0.0))}")
        # 線形適用 = 一定ゲインのみでダイナミクスを変えない (§3)
        parts.append("linear=true")
    if print_json:
        parts.append("print_format=json")
    return "loudnorm=" + ":".join(parts)


# 1パス目の stderr から loudnorm の測定 JSON を抽出する (純関数)
# 抽出・解析できない場合は None (呼び出し側でスキップ判断する)。
def parse_loudnorm_json(stderr_text):
    text = str(stderr_text or "")
    start = text.rfind("{")
    if start < 0:
        return None
    end = text.find("}", start)
    if end < 0:
        return None
    try:
        data = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
    try:
        measured = {src_key: float(data[src_key]) for src_key, _param in _MEASURED_KEYS}
        measured["target_offset"] = float(data.get("target_offset", 0.0))
    except (KeyError, TypeError, ValueError):
        return None
    return measured


# 2パス目の stderr から適用結果 (output_i / output_tp / normalization_type) を読む (F13)
# 解析できない場合は None (ログに注記するだけで処理は続ける)。
def parse_loudnorm_output(stderr_text):
    text = str(stderr_text or "")
    start = text.rfind("{")
    if start < 0:
        return None
    end = text.find("}", start)
    if end < 0:
        return None
    try:
        data = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
    result = {}
    for key in _OUTPUT_KEYS:
        if key not in data:
            continue
        value = data[key]
        if key == "normalization_type":
            result[key] = str(value)
            continue
        try:
            result[key] = float(value)
        except (TypeError, ValueError):
            continue
    return result or None


# 音声ストリームの有無を ffprobe で判定する (無ければ正規化をスキップ / §5.5)
def has_audio_stream(input_path, ffmpeg_cfg):
    ffprobe = ffmpeg_runner.get_ffprobe_exe(ffmpeg_cfg)
    cmd = [
        ffprobe, "-v", "error",
        "-select_streams", "a",
        "-show_entries", "stream=index",
        "-of", "json",
        input_path,
    ]
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            # GUI(windowed)実行時にコンソール窓を出さない (Windows のみ有効)
            creationflags=no_window_creationflags(),
        )
    except FileNotFoundError:
        _logger.warning("ffprobe が見つからないため音声ストリーム判定に失敗 (正規化をスキップ)")
        return False
    if result.returncode != 0:
        _logger.warning("音声ストリーム判定に失敗 (正規化をスキップ): %s", input_path)
        return False
    try:
        streams = json.loads(result.stdout).get("streams", [])
    except json.JSONDecodeError:
        return False
    return len(streams) > 0


# 1パス目: ラウドネスを測定して実測値 dict を返す (失敗時は None / §5.2)
# 戻り値: {"input_i","input_tp","input_lra","input_thresh","target_offset"}
#
# ranges: [(start, end)] を渡すと**その区間だけ**を繋いで測る (resolve3 R7)。
#   None なら従来どおり全長を測る。出力に入るのは採用区間だけなので、
#   全長 6170 秒を流して基準を決めるのは無駄である (実測 144 秒 -> 約 42 秒)。
#   「全クリップへ同じゲインを掛ける」性質は変わらず、基準点が
#   「VOD 全体」から「実際に出す部分」へ移るだけである。
#   区間数が多いと入力数が増えるため、上限 (loudness.measure_max_ranges) を
#   超えたら長い順に間引く。間引いた旨はログへ残す。
# cancel_cb: 中止の問い合わせ (resolve3 R9-5)。
def measure_loudness(input_path, cfg, ffmpeg_cfg, total_duration=0.0, on_progress=None,
                     ranges=None, cancel_cb=None):
    picked = _pick_ranges(ranges, cfg)
    if picked:
        measured = _measure_ranges(input_path, cfg, ffmpeg_cfg, picked,
                                   on_progress=on_progress, cancel_cb=cancel_cb)
        if measured is not None:
            return measured
        # 多入力 concat が失敗したら全長測定へ 1 回だけ落ちる (安全側)
        _logger.warning("採用区間のラウドネス測定に失敗 → 全長測定へ落ちます")

    cmd = [
        ffmpeg_runner.get_ffmpeg_exe(ffmpeg_cfg), "-hide_banner",
        "-i", input_path,
        "-af", build_loudnorm_filter(cfg, print_json=True),
        # 測定は音声のみで足りるため映像デコードを省いて高速化する
        "-vn",
        "-f", "null", "-",
    ]
    return _run_measure(cmd, ffmpeg_cfg, total_duration, on_progress, cancel_cb)


# 測定コマンドを実行し loudnorm の測定 JSON を取り出す (失敗時は None)
def _run_measure(cmd, ffmpeg_cfg, total_duration, on_progress, cancel_cb=None):
    # stderr 末尾 (run_ffmpeg_progress が保持) に loudnorm の測定 JSON が出力される
    returncode, stderr_tail = run_ffmpeg_progress(
        cmd,
        total_duration=total_duration,
        on_progress=on_progress,
        progress_timeout_sec=ffmpeg_runner.get_progress_timeout_sec(ffmpeg_cfg),
        cancel_cb=cancel_cb,
    )
    if returncode != 0:
        _logger.warning("ラウドネス測定の FFmpeg 実行に失敗 (code=%s)", returncode)
        return None
    measured = parse_loudnorm_json(stderr_tail)
    if measured is None:
        _logger.warning("loudnorm 測定結果 (JSON) の解析に失敗")
    return measured


# 測定に使う区間を選ぶ (resolve3 R7)
#
# measure_scope="vod" / 区間 0 件なら None を返し、呼び出し側は全長測定へ進む。
# 上限を超える件数は長い順に間引き、時系列へ戻して返す。
def _pick_ranges(ranges, cfg):
    if cfg.get("measure_scope", "selected") != "selected":
        return None
    valid = []
    for item in (ranges or []):
        try:
            start, end = float(item[0]), float(item[1])
        except (TypeError, ValueError, IndexError):
            continue
        if end - start > 0:
            valid.append((start, end))
    if not valid:
        return None
    limit = int(cfg.get("measure_max_ranges", 20) or 20)
    if len(valid) > limit:
        kept = sorted(sorted(valid, key=lambda r: r[1] - r[0], reverse=True)[:limit])
        _logger.info(
            "ラウドネス測定の区間を %d 件から %d 件へ間引きました (長い順 / 上限 %d)",
            len(valid), len(kept), limit)
        return kept
    return sorted(valid)


# 採用区間だけを繋いでラウドネスを測る (resolve3 R7)
#
# 区間ごとに -ss/-t を付けた入力を並べ、concat フィルタで 1 本の音声にしてから
# loudnorm へ流す。得られる JSON は linear=true の適用に必要な 5 項目をすべて含むため、
# 正規化の計算は 1 行も変わらない。
def _measure_ranges(input_path, cfg, ffmpeg_cfg, ranges, on_progress=None,
                    cancel_cb=None):
    cmd = [ffmpeg_runner.get_ffmpeg_exe(ffmpeg_cfg), "-hide_banner"]
    labels = ""
    for index, (start, end) in enumerate(ranges):
        cmd += ["-ss", "%.3f" % start, "-t", "%.3f" % (end - start), "-i", input_path]
        labels += "[%d:a:0]" % index
    total = sum(end - start for start, end in ranges)
    filter_spec = "%sconcat=n=%d:v=0:a=1,%s[ao]" % (
        labels, len(ranges), build_loudnorm_filter(cfg, print_json=True))
    cmd += ["-filter_complex", filter_spec, "-map", "[ao]", "-f", "null", "-"]
    _logger.info("ラウドネス測定: 採用区間 %d 件 / 合計 %.1fs (resolve3 R7)",
                 len(ranges), total)
    return _run_measure(cmd, ffmpeg_cfg, total, on_progress, cancel_cb)


# 入力動画を正規化して output_path へ書き出す (resolve22 §5.2)
# 成功時は output_path、スキップ/失敗時は input_path を返す
# (呼び出し側は戻り値をそのまま次工程へ渡すだけでよい / §5.5・§7)。
# on_progress(ratio, kv): 測定 0〜0.5 / 適用 0.5〜1.0 に配分 (1パス時は適用のみ 0〜1.0)。
#
# details: 渡すと適用結果を書き込む dict (docs/quality/resolve1.md §4.3 F8/F13)。
#   "input_i" / "output_i" / "normalization_type" / "gain_db" / "skipped"
#   gain_db は「線形で適用できたときの実ゲイン (= output_i - input_i)」。
#   イントロカードへ同じゲインを掛けるために使う (F8)。
#   ダイナミックへ落ちた場合は一定ゲインではないため gain_db を入れない。
# measured_override: 1 パス目の測定を省き、与えた実測値で適用する (F9 の "vod" 用)。
def normalize_file(input_path, output_path, settings, on_progress=None,
                   details=None, measured_override=None):
    cfg = loudness_config(settings)
    ffmpeg_cfg = settings.get("ffmpeg", {}) if isinstance(settings, dict) else {}
    info = details if isinstance(details, dict) else {}

    if not cfg["enabled"]:
        _logger.info("ラウドネス正規化は無効のためスキップ")
        info["skipped"] = "disabled"
        return input_path
    if not has_audio_stream(input_path, ffmpeg_cfg):
        _logger.info("音声ストリームが無いためラウドネス正規化をスキップ: %s", input_path)
        info["skipped"] = "no_audio"
        return input_path

    # 進捗の総尺 (取得失敗は進捗率なしで続行)
    try:
        total_duration = ffmpeg_runner.probe_duration(input_path, ffmpeg_cfg)
    except FFmpegError:
        _logger.warning("総尺の取得に失敗 (進捗率なしで正規化を続行): %s", input_path)
        total_duration = 0.0

    # 短すぎる素材は測定が成り立たないためスキップする (F12)
    min_duration = cfg["min_duration_sec"]
    if min_duration > 0 and 0 < total_duration < min_duration:
        _logger.info(
            "尺が %.2fs で下限 %.1fs 未満のためラウドネス正規化をスキップ "
            "(Integrated の測定が成り立たない / F12): %s",
            total_duration, min_duration, input_path)
        info["skipped"] = "too_short"
        return input_path

    # 1パス目: 測定 (two_pass 時のみ。失敗したらスキップ継続 / §10-7)
    # measured_override があれば測定を省く (VOD 全体で 1 回測った値を使う / F9)
    measured = None
    if cfg["two_pass"] and measured_override is not None:
        measured = dict(measured_override)
        _logger.info(
            "ラウドネス測定を省略し VOD 全体の実測値を使用 (F9): "
            "I=%.1f LUFS / TP=%.1f dBTP",
            measured["input_i"], measured["input_tp"])
    elif cfg["two_pass"]:
        measure_progress = None
        if on_progress is not None:
            measure_progress = lambda ratio, kv: on_progress(ratio * 0.5, kv)  # noqa: E731
        measured = measure_loudness(
            input_path, cfg, ffmpeg_cfg, total_duration, measure_progress)
        if measured is None:
            _logger.warning(
                "ラウドネス測定に失敗したため正規化をスキップ (元音声のまま継続): %s",
                input_path)
            return input_path
        # 解析結果の可視化 (§5.6)
        _logger.info(
            "入力ラウドネス: I=%.1f LUFS / TP=%.1f dBTP / LRA=%.1f LU "
            "→ 目標 I=%.1f LUFS / TP=%.1f dBTP (offset %.1f dB)",
            measured["input_i"], measured["input_tp"], measured["input_lra"],
            cfg["target_i"], cfg["target_tp"], measured["target_offset"],
        )

    # 2パス目 (または 1パス dynamic): 適用。映像は無劣化コピーでタイムラインを変えない (§4-7)
    apply_progress = None
    if on_progress is not None:
        base = 0.5 if cfg["two_pass"] else 0.0
        scale = 0.5 if cfg["two_pass"] else 1.0
        apply_progress = lambda ratio, kv: on_progress(base + ratio * scale, kv)  # noqa: E731
    ffmpeg = ffmpeg_runner.get_ffmpeg_exe(ffmpeg_cfg)
    cmd = [
        ffmpeg, "-y", "-hide_banner",
        "-i", input_path,
        # 適用パスも print_format=json を付け、線形で適用できたかを記録する (F13)
        "-af", build_loudnorm_filter(cfg, measured=measured, print_json=True),
        "-c:v", "copy",
        "-c:a", ffmpeg_cfg.get("audio_codec", "aac"),
        "-b:a", cfg["audio_bitrate"],
        # loudnorm は内部 192kHz へアップサンプルするため出力レートを明示的に戻す (§3)
        "-ar", str(ffmpeg_cfg.get("audio_sample_rate", 48000)),
        output_path,
    ]
    try:
        _code, stderr_tail = ffmpeg_runner.execute_capture(
            cmd, total_duration=total_duration, on_progress=apply_progress,
            progress_timeout_sec=ffmpeg_runner.get_progress_timeout_sec(ffmpeg_cfg))
    except DiskSpaceError:
        # 容量不足だけは継続しない (docs/error/fromUser/resolve.md §6-9)。
        # 空きが無いまま先へ進むと、後続の工程が別の症状 (ffprobe の失敗など) で
        # 落ち、原因から離れた場所しか利用者に見えなくなる。
        _remove_quietly(output_path)
        raise
    except FFmpegError:
        # 失敗しても本編を失わない: 部分ファイルを消して元パスで継続 (§7)
        _logger.exception(
            "ラウドネス正規化の適用に失敗 (元音声のまま継続): %s", input_path)
        _remove_quietly(output_path)
        return input_path

    # 適用結果を記録する (F13)。線形で適用できていれば実ゲインが確定する (F8)
    if measured is not None:
        info["input_i"] = measured["input_i"]
    _record_applied(info, stderr_tail, measured, cfg)
    _logger.info("ラウドネス正規化 完了: %s", output_path)
    return output_path


# 適用パスの結果を details へ記録し、線形/ダイナミックをログへ出す (F13 / F8)
# 線形で適用できたときだけ gain_db (= output_i - input_i) を入れる。
# ダイナミックでは一定ゲインではないため、イントロへ流用してはいけない。
def _record_applied(info, stderr_tail, measured, cfg):
    applied = parse_loudnorm_output(stderr_tail)
    if applied is None:
        _logger.info("適用パスの測定結果 (JSON) を読めませんでした (処理は完了しています)")
        return
    info.update(applied)
    kind = str(applied.get("normalization_type", "") or "?")
    output_i = applied.get("output_i")
    output_tp = applied.get("output_tp")
    _logger.info(
        "適用結果: I=%s LUFS / TP=%s dBTP / 方式=%s",
        f"{output_i:.1f}" if output_i is not None else "?",
        f"{output_tp:.1f}" if output_tp is not None else "?",
        kind,
    )
    if kind.lower() != "linear":
        # 線形で適用できなかった = True Peak 目標を守るためダイナミックへ落ちた。
        # 音の質感が変わるため、気付けるように警告を 1 行出す (F13)。
        #
        # **助言の向きは ver18 resolve1 §8 で直した。** loudnorm が線形を諦めるのは
        # 線形ゲインを掛けると True Peak の目標を**超える**ときなので、
        # `target_tp` を下げると条件はさらに厳しくなる (従来の文面は逆だった)。
        _logger.warning("%s", _dynamic_advice(kind, measured, cfg))
        return
    if measured is not None and output_i is not None:
        # 線形 = 一定ゲイン。実ゲインは出力と入力の Integrated の差で確定する
        info["gain_db"] = float(output_i) - float(measured["input_i"])
        _logger.info("適用ゲイン: %+.2f dB (線形)", info["gain_db"])


# ダイナミックへ落ちたときの助言を 1 行で作る (ver18 resolve1 §8)。
#
# 必要ゲイン = target_i - input_i、予測 TP = input_tp + 必要ゲイン。
# どちらも測定パスの JSON に入っているので費用 0 で言える。
#
#   ・予測 TP が target_tp を超える = 線形を諦めた理由そのもの。
#     `target_tp` を **0 へ近づける**と線形で収まることがある。
#   ・予測 TP が 0 dBTP を超えるときは `target_tp` の話を書かない
#     (上限 0 まで上げても届かないため)。残る道は `target_i` を下げることだけ。
#
# 測定値が無い実行 (1 パス適用など) では理由だけを述べて助言を省く。
def _dynamic_advice(kind, measured, cfg):
    head = ("線形で適用できずダイナミック処理が掛かりました (方式={0})。"
            "音の質感が変わります。").format(kind)
    try:
        input_i = float(measured["input_i"])
        input_tp = float(measured["input_tp"])
        target_i = float(cfg["target_i"])
        target_tp = float(cfg["target_tp"])
    except (KeyError, TypeError, ValueError):
        return head + "loudness.target_tp を 0 へ近づけるか、target_i を下げてください"
    gain = target_i - input_i
    predicted_tp = input_tp + gain
    body = ("線形ゲイン {0:+.1f} dB / 予測 TP {1:+.1f} dBTP に対し "
            "loudness.target_tp は {2:.1f} dBTP です。").format(
                gain, predicted_tp, target_tp)
    if predicted_tp > 0.0:
        # target_tp の上限は 0。そこまで上げても予測 TP に届かない
        tail = ("予測 TP が 0 dBTP を超えるため target_tp では収まりません。"
                "loudness.target_i を下げると線形で収まります")
    else:
        tail = ("loudness.target_tp を 0 へ近づけるか、target_i を下げると"
                "線形で収まります")

    return head + body + tail


# ------------------------------------------------------------------
# 最終出力の検証と補正 (F10 / docs/quality/resolve1.md §4.3 F10)
# ------------------------------------------------------------------
# 正規化は「本編の素材」に対して行うため、無音カット・OP/ED 結合・イントロカード・
# オーバーレイを通した**最終出力**のラウドネスは誰も測っていなかった。
# YouTube は -14 LUFS より大きい動画を下げるだけで小さい動画は上げないため、
# 目標から外れたまま公開されると他の動画より小さく聞こえる。
#
# ここでは最終ファイルを 1 パスで測り、
#   ・verify_output : 結果をログへ出す
#   ・correct_output: 目標との差が correct_tolerance_lu を超えたら音声のみ再エンコードで合わせる
# を行う。映像は -c:v copy なので無劣化・短時間で済む。
#
# 戻り値: 補正したら新しいパス / 測定のみ・不要・失敗なら input_path
# (呼び出し側は戻り値をそのまま最終成果物として扱えばよい)
def verify_and_correct(input_path, output_path, settings, on_progress=None, details=None):
    cfg = loudness_config(settings)
    ffmpeg_cfg = settings.get("ffmpeg", {}) if isinstance(settings, dict) else {}
    info = details if isinstance(details, dict) else {}

    if not cfg["enabled"] or not cfg["verify_output"]:
        return input_path
    if not has_audio_stream(input_path, ffmpeg_cfg):
        return input_path

    try:
        total_duration = ffmpeg_runner.probe_duration(input_path, ffmpeg_cfg)
    except FFmpegError:
        total_duration = 0.0

    measure_progress = None
    if on_progress is not None:
        measure_progress = lambda ratio, kv: on_progress(ratio * 0.5, kv)  # noqa: E731
    measured = measure_loudness(
        input_path, cfg, ffmpeg_cfg, total_duration, measure_progress)
    if measured is None:
        _logger.warning("最終出力のラウドネスを測定できませんでした (補正なしで続行)")
        return input_path

    diff = cfg["target_i"] - measured["input_i"]
    info["output_i"] = measured["input_i"]
    info["output_tp"] = measured["input_tp"]
    info["diff_lu"] = diff
    _logger.info(
        "最終出力のラウドネス: I=%.1f LUFS / TP=%.1f dBTP (目標 I=%.1f / 差 %+.2f LU)",
        measured["input_i"], measured["input_tp"], cfg["target_i"], diff)

    tolerance = cfg["correct_tolerance_lu"]
    if not cfg["correct_output"] or tolerance <= 0 or abs(diff) <= tolerance:
        if abs(diff) > tolerance > 0:
            # 補正が無効でも、外れていることは知らせる
            _logger.warning(
                "最終出力が目標から %+.2f LU 外れています (補正は無効)", diff)
        else:
            _logger.info("最終出力は目標の範囲内です (許容 %.2f LU)", tolerance)
        return input_path

    # ゲインを掛けて合わせる。True Peak を守るためリミッタを通す。
    corrected = _apply_gain(
        input_path, output_path, diff, cfg, ffmpeg_cfg, total_duration,
        on_progress=(lambda ratio, kv: on_progress(0.5 + ratio * 0.5, kv))
        if on_progress is not None else None)
    if corrected is None:
        return input_path
    info["corrected_gain_db"] = diff
    _logger.info("最終出力を %+.2f dB 補正しました: %s", diff, corrected)
    return corrected


# 音声のみへゲインを掛けて書き出す (映像は無劣化コピー)
# 失敗しても成果物を失わないよう None を返し、呼び出し側は元パスで続ける。
def _apply_gain(input_path, output_path, gain_db, cfg, ffmpeg_cfg,
                total_duration=0.0, on_progress=None):
    ffmpeg = ffmpeg_runner.get_ffmpeg_exe(ffmpeg_cfg)
    # alimiter の上限は True Peak 目標 (dBTP → 線形) に合わせる
    limit = min(max(10.0 ** (float(cfg["target_tp"]) / 20.0), 0.001), 1.0)
    cmd = [
        ffmpeg, "-y", "-hide_banner",
        "-i", input_path,
        "-af", f"volume={gain_db:.2f}dB,alimiter=limit={limit:.4f}",
        "-c:v", "copy",
        "-c:a", ffmpeg_cfg.get("audio_codec", "aac"),
        *ffmpeg_runner.audio_bitrate_options(ffmpeg_cfg),
        "-ar", str(ffmpeg_cfg.get("audio_sample_rate", 48000)),
        output_path,
    ]
    try:
        ffmpeg_runner.execute(
            cmd, total_duration=total_duration, on_progress=on_progress,
            progress_timeout_sec=ffmpeg_runner.get_progress_timeout_sec(ffmpeg_cfg))
    except DiskSpaceError:
        _remove_quietly(output_path)
        raise
    except FFmpegError:
        _logger.exception("最終出力の補正に失敗 (補正なしで続行): %s", input_path)
        _remove_quietly(output_path)
        return None
    return output_path


# 書きかけの出力を片づける (失敗しても処理は止めない)
def _remove_quietly(path):
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


# クリップ用パイプラインの工程エントリ (resolve22 §5.3)
# 現在の処理対象を正規化し、成功時のみ中間ファイルへ差し替える。
def run(context):
    settings = context.settings
    if not loudness_config(settings)["enabled"]:
        _logger.info("ラウドネス正規化は無効のためスキップ")
        return

    input_path = context.current_video_path()
    output_path = context.allocate_intermediate(_INTERMEDIATE_NAME)
    result = normalize_file(
        input_path, output_path, settings,
        on_progress=context.progress_subcallback("音声解析・正規化 実行中…"))
    if result != input_path:
        context.set_current_video_path(result)
