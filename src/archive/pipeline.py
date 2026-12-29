# アーカイブ採点オーケストレーション (request17 §4.1 / flow17 R1)
# 入力(ローカル mp4) → 特徴抽出 → 方式A採点 → 窓積分 → TOP5 選択。
# 字幕焼き込みは行わない (TOP5 確定後に clip_writer が担当する)。
from ..i18n import tr
from ..modules import ffmpeg_runner
from ..utils.logger import get_logger
from . import (category, comment_source, config, features, keep_events,
               marker_source, scoring)

_logger = get_logger(__name__)


# AI の山を採点へ混ぜる比率 (ai.scan.ai_weight)。0 なら従来どおり混ぜない。
# blend モードのときだけ使う。既定 0.5 は利用者の指示 (2026-11-26 / resolve3.md §4)。
# 0.3 を実測で決めた経緯は resolve2.md §14.2 にある。
# 設定の読み込みは浅いマージのため、古い設定ファイルには鍵が無い。そのときも
# 意図した既定で動くよう、欠落・不正値のどちらもこの定数へ落とす。
_DEFAULT_AI_WEIGHT = 0.5

# 採点モード (ai.scan.scoring_mode / resolve3.md §3.5)
#   ai_only … 窓の total を AI の点だけで置き換える (既定 / 利用者の指示 2026-11-26)
#   blend   … 方式 A と AI の点を ai_weight で混ぜる (resolve2.md §6.1)
#   machine … 方式 A のまま。山は後段へ渡るだけで採点へ効かせない (従来の挙動)
# **どのモードでも方式 A の採点そのものは走る。** 消さずに設定で呼び分ける。
MODE_AI_ONLY = "ai_only"
MODE_BLEND = "blend"
MODE_MACHINE = "machine"
_SCORING_MODES = (MODE_AI_ONLY, MODE_BLEND, MODE_MACHINE)
_DEFAULT_SCORING_MODE = MODE_AI_ONLY

# ai_only を使うのに必要な山の件数 (C1-1 / ver18 resolve1 §5.1)。
# これを下回る実行では blend へ縮退させ、機械の点を捨てない。
_DEFAULT_MIN_MOMENTS_FOR_AI_ONLY = 3

# 候補を集めるときの余裕 (archive.scoring.target_headroom / resolve3.md §9)。
# 構成 (③') が「選ぶ」余地を残すため、出力目標の素材換算に掛ける。
_DEFAULT_TARGET_HEADROOM = 2.0


# archive/ は ai/ を import しないため、設定を直接読む (resolve1.md §4)。
def ai_scan_weight(settings):
    scan = ((settings or {}).get("ai", {}) or {}).get("scan", {}) or {}
    try:
        return max(min(float(scan.get("ai_weight", _DEFAULT_AI_WEIGHT)), 1.0), 0.0)
    except (TypeError, ValueError):
        return _DEFAULT_AI_WEIGHT


# 採点モードを読む (resolve3.md §3.5)。知らない値は既定へ落とす。
def scoring_mode(settings):
    scan = ((settings or {}).get("ai", {}) or {}).get("scan", {}) or {}
    value = str(scan.get("scoring_mode", _DEFAULT_SCORING_MODE) or "").strip().lower()

    return value if value in _SCORING_MODES else _DEFAULT_SCORING_MODE


# ai_only を使うのに必要な山の件数 (C1-1 / ver18 resolve1 §5.1)。
# 0 なら縮退しない (= ver17 と同じ挙動)。
def min_moments_for_ai_only(settings):
    scan = ((settings or {}).get("ai", {}) or {}).get("scan", {}) or {}
    try:
        return max(int(scan.get("min_moments_for_ai_only",
                                _DEFAULT_MIN_MOMENTS_FOR_AI_ONLY)), 0)
    except (TypeError, ValueError):
        return _DEFAULT_MIN_MOMENTS_FOR_AI_ONLY


# 無音を除いたあとに残る割合を見積もる (resolve3.md §9)。
#
# セルの silence_ratio から出す。実際のカット閾値はクリップごとの音量解析で
# 決まるため**目安**だが、「出力 14 分にするには素材を何秒集めればよいか」の
# 換算にはこれで足りる。実測では素材 840s → 残す 430.6s (51%) だった。
#
# ai/config.MIN_KEPT_RATIO と同じ下限を持つ (archive/ は ai/ を import しないため写し)。
# 0.2 → 0.45 (2026-11-29 の応急 / 理由は ai/config.MIN_KEPT_RATIO のコメント)。
_MIN_KEPT_RATIO = 0.45

# 候補の目標尺の決め方 (ver17 resolve1 §4.5 / §9)。
#   remaining … 指示の区間を引いた残り枠で決める (既定)
#   absolute  … 従来どおり完成尺の下限をそのまま割り戻す (切り戻し用)
_TARGET_MODE_REMAINING = "remaining"
_TARGET_MODE_ABSOLUTE = "absolute"
_DEFAULT_TARGET_MODE = _TARGET_MODE_REMAINING


# 保護区間を考えて残存率を上げる (ver15 resolve1 §7.3)
#
#   kept = (保護された秒 + 保護外の秒 x 従来の残存率) / 全長
#
# 保護区間は無音カットで切られないため、ここを直さないと素材を集めすぎて尺が溢れる。
# 保護が 0 秒なら従来式と一致する。
def adjust_kept_ratio(kept, protected_sec, duration_sec):
    duration = float(duration_sec or 0.0)
    protected = min(max(float(protected_sec or 0.0), 0.0), duration)
    if duration <= 0 or protected <= 0:
        return kept
    value = (protected + (duration - protected) * float(kept)) / duration

    return max(min(value, 1.0), _MIN_KEPT_RATIO)


def kept_ratio(cells):
    total = 0.0
    silent = 0.0
    for cell in cells or []:
        length = max(float(cell.get("end", 0.0)) - float(cell.get("start", 0.0)), 0.0)
        if length <= 0:
            continue
        ratio = float(cell.get("silence_ratio", 0.0) or 0.0)
        total += length
        silent += length * max(min(ratio, 1.0), 0.0)
    if total <= 0:
        return 1.0

    return max(min((total - silent) / total, 1.0), _MIN_KEPT_RATIO)


# 候補として集める素材尺の目標 (resolve3.md §9 / 利用者の指示 2026-11-26)。
#
# 「14 分以上の切り抜きにする」ための数字は `ai.plan.<target>.min_sec`
# (= **出力尺**) に 1 つだけ置く。ここはそれを素材尺へ割り戻し、
# 構成 (③') が選べる幅を持たせるため余裕を掛けた分だけ集める。
#
#   目標素材尺 = max(min_sec) ÷ 残存率 × headroom
#
# 0 を返したときは従来どおり top_n 件で打ち切る (経路 B と、尺指定が無い構成)。
#
# ver17: 利用者が名指しした区間 (fixed) は**出力へそのまま乗る**ため、
# その分を目標から引く (`archive.scoring.target_mode = "remaining"` / §4.5)。
#
#   残り枠   = max(0, max(min_sec) - fixed の秒)
#   目標素材尺 = 残り枠 ÷ 機械の残存率 × headroom
#
# fixed が 0 秒の実行では従来式と完全に一致する。
# kept は保護で補正した残存率 (従来の引数)、machine_kept は補正前の生の値。
# **換算に使うのは machine_kept** (補正後を使うと枠が実際より大きく見える / §4.5)。
def candidate_target_sec(settings, kept=1.0, fixed_sec=0.0, machine_kept=None):
    ai = ((settings or {}).get("ai", {}) or {}) if isinstance(settings, dict) else {}
    plan = ai.get("plan", {}) or {}
    wanted = 0.0
    for name in (plan.get("targets") or []):
        values = plan.get(name) if isinstance(name, str) else None
        if not isinstance(values, dict):
            continue
        try:
            wanted = max(wanted, float(values.get("min_sec") or 0.0))
        except (TypeError, ValueError):
            continue
    if wanted <= 0:
        return 0.0
    scoring_cfg = ((settings or {}).get("archive", {}) or {}).get("scoring", {}) or {}
    try:
        headroom = float(scoring_cfg.get("target_headroom", _DEFAULT_TARGET_HEADROOM))
    except (TypeError, ValueError):
        headroom = _DEFAULT_TARGET_HEADROOM
    mode = str(scoring_cfg.get("target_mode", _DEFAULT_TARGET_MODE)
               or _DEFAULT_TARGET_MODE)
    fixed = max(float(fixed_sec or 0.0), 0.0)
    remaining = wanted
    if mode == _TARGET_MODE_REMAINING and fixed > 0:
        remaining = max(wanted - fixed, 0.0)
        if remaining <= 0:
            # 指示だけで完成尺に足りている = 機械の候補を 1 件も作らない。
            # **top_n へは落とさない** (落とすと候補が 10 件湧いて指示が埋もれる)
            _logger.info("候補の目標尺: 0s (指示の区間 %.0fs で完成尺 %.0fs を満たす)",
                         fixed, wanted)

            return 0.0
        _logger.info("候補の目標尺は残り枠で決めます: 完成尺 %.0fs - 指示 %.0fs = %.0fs",
                     wanted, fixed, remaining)
    ratio = machine_kept if machine_kept is not None else kept

    return remaining / max(min(float(ratio or 1.0), 1.0), _MIN_KEPT_RATIO) \
        * max(headroom, 1.0)


# 形 D (区間の名指し) の設定 (ver17 resolve1 §9)
def _spans_cfg(settings):
    ai = ((settings or {}).get("ai", {}) or {}) if isinstance(settings, dict) else {}
    request = ai.get("request", {}) or {}
    cfg = request.get("spans", {}) or {}

    return cfg if isinstance(cfg, dict) else {}


def _total_of(ranges):
    return sum(max(float(item.get("end", 0.0)) - float(item.get("start", 0.0)), 0.0)
               for item in ranges or [])


# 素材の地図 (ver17 resolve1 §3)。
#
# **章 (chapters) があれば章が正**で、無ければ全長 1 区間になる (§3.4)。
# ジャンルの時間割はすでに章から組まれているため、それをそのまま地図として使う。
# AI の場面区切り (段階 2 の segments) はここへ合流させる口を用意しておく。
def _material_map(genre_spans, segments=None, duration_sec=0.0):
    pieces = []
    for span in genre_spans or []:
        label = str(span.get("game", "") or "")
        pieces.append({"start": float(span.get("start", 0.0)),
                       "end": float(span.get("end", 0.0)),
                       "label": label,
                       "kind": str(span.get("genre", "") or "")})
    # AI の区切りは章の中を割るために使う (章と重なっても捨てない / §3.4)。
    for piece in segments or []:
        try:
            start, end = float(piece.get("start", 0.0)), float(piece.get("end", 0.0))
        except (TypeError, ValueError):
            continue
        if end <= start:
            continue
        pieces.append({"start": start, "end": end,
                       "label": str(piece.get("label", "") or ""),
                       "kind": str(piece.get("kind", "") or "")})
    duration = float(duration_sec or 0.0)
    if not pieces and duration > 0:
        pieces.append({"start": 0.0, "end": duration, "label": "", "kind": ""})

    return pieces


# 利用者が名指しした区間を秒へ割り付ける (ver17 resolve1 §4.2 / §4.3)。
#
# **ここで AI は呼ばない。** 文字の一致だけで当て、当たらなかった語は missing で返す
# (AI へ聞くのは画面側の仕事 = 1 回だけ / §4.2 の 2 段目)。
# 指示が無い・設定で切ってあるときは空の結果を返し、以降は従来と完全に同一になる。
def _resolve_request_spans(spans, settings, genre_spans, duration, resolved=None,
                           segments=None, resolve_missing=None):
    empty = {"fixed": [], "banned": [], "prefer": [], "missing": []}
    cfg = _spans_cfg(settings)
    if not spans or not cfg.get("enabled", True):
        return empty
    # archive/ は ai/ を import しない規約のため、ここだけ遅延 import する
    # (ai/request_spans.py は Qt も通信も持たない純粋な突き合わせである)。
    try:
        from ..ai import request_spans as request_spans_module
    except Exception as e:  # noqa: BLE001 (割り付けの失敗で採点を止めない)
        _logger.warning("区間の指示を割り付けられませんでした: %s", e)

        return empty
    pieces = _material_map(genre_spans, segments, duration)
    result = request_spans_module.resolve_spans(
        spans, segments=pieces, duration_sec=duration,
        aliases=cfg.get("aliases"), resolved=resolved,
        # 場面の状態を表す語 (ver18 resolve1 §4.1)。{} なら従来どおり missing
        state_words=cfg.get("state_words"))

    # 文字で当たらなかった語を AI へ 1 回だけ聞く (ver17 §4.2 の 2 段目 / ver18 §4.2)。
    # **1 回だけ**。失敗しても割り付けは止めない (missing のまま確認へ出す)。
    if result["missing"] and resolve_missing is not None and cfg.get("ask_ai", True):
        before = len(result["missing"])
        try:
            answer = resolve_missing(
                [item["value"] for item in result["missing"]], pieces) or {}
        except Exception as e:  # noqa: BLE001 (聞けなくても割り付けは続ける)
            _logger.warning("見つからない語を AI へ聞けませんでした: %s", e)
            answer = {}
        if answer:
            merged = dict(resolved or {})
            merged.update(answer)
            result = request_spans_module.resolve_spans(
                spans, segments=pieces, duration_sec=duration,
                aliases=cfg.get("aliases"), resolved=merged,
                state_words=cfg.get("state_words"))
            _logger.info("見つからない語を AI へ聞いて %d 件が当たりました",
                         max(before - len(result["missing"]), 0))
    fixed_sec = _total_of(result["fixed"])
    _logger.info("指示の区間: %d 件 / 合計 %.0fs (素材の %.1f%%)%s",
                 len(result["fixed"]), fixed_sec,
                 fixed_sec / duration * 100.0 if duration > 0 else 0.0,
                 "" if not result["missing"]
                 else " / 見つからない語 {0}".format(
                     "・".join(item["value"] for item in result["missing"])))
    for item in result["fixed"]:
        _logger.info("  指示: %.1f-%.1fs [%s] (%s)", item["start"], item["end"],
                     item.get("label", ""), item.get("by", ""))
    if result["banned"]:
        _logger.info("指示で使わない区間: %d 件 / 合計 %.0fs",
                     len(result["banned"]), _total_of(result["banned"]))

    return result


# 候補へ素材の地図の見出し・種類を付ける (C1-3 / ver18 resolve1 §5.3)。
#
# いちばん長く重なった区間の見出しを採る。地図が空なら空文字のままにする
# (= 従来と同じ候補に鍵が 2 つ増えるだけ)。
def _label_clips(clips, segments):
    for clip in clips or []:
        start = float(clip.get("start", 0.0) or 0.0)
        end = float(clip.get("end", 0.0) or 0.0)
        best, overlap = None, 0.0
        for piece in segments or []:
            try:
                low = float(piece.get("start", 0.0))
                high = float(piece.get("end", 0.0))
            except (TypeError, ValueError):
                continue
            shared = min(end, high) - max(start, low)
            if shared > overlap:
                best, overlap = piece, shared
        clip["segment_label"] = str((best or {}).get("label", "") or "")
        clip["segment_kind"] = str((best or {}).get("kind", "") or "")

    return clips


# スイープを回す。失敗しても採点は止めない (機械採点のまま続ける / resolve2.md §9)。
# 戻り値: (山の一覧, 素材の地図)。
# 山だけを返す従来の関数も受ける (地図は空になる / ver17 resolve1 §3)。
def _run_scan(scan, input_path, settings, cells, comments, duration):
    if scan is None:
        return [], []
    try:
        found = scan(input_path, settings, cells, comments, duration)
    except Exception as e:  # noqa: BLE001 (AI が落ちても既存の採点で続ける)
        _logger.warning("AI の採点スイープに失敗しました (機械採点で続けます): %s", e)

        return [], []
    if isinstance(found, dict):
        return list(found.get("moments") or []), list(found.get("segments") or [])

    return list(found or []), []


# ローカル動画を採点し TOP5 クリップ候補を返す
# progress_cb(ratio 0..1, label) で進捗通知。
# comments: comment_source.normalize_comments 済みの正規化コメント配列 (省略/None ならコメント採点は 0)。
# markers : ストリームマーカー配列 (省略/None ならマーカー無し / ver3 resolve16)。
#           採点には混ぜず、前後 N 秒を「必ず残すセクション」として採点結果へ合流させる。
# scan    : AI の採点スイープ (docs/AiEditor/resolve2.md §6.2)。
#           scan(input_path, settings, cells, comments, duration) -> 山の一覧。
#           **省略時は今までと完全に同じ挙動**であり、従来の切り抜き (経路 B) は変わらない。
#           渡すのは AI 編集 (経路 D) だけ。関数で受けることで pipeline が ai/ を
#           import せずに済む (依存の向き / resolve1.md §4)。
# meta    : twitch_source.video_meta の結果 (配信タイトル・カテゴリー・章)。
#           省略/None ならカテゴリー無し = ジャンル規則は効かない (従来と同一)。
# classify : 未知のゲーム名を AI へ聞く関数 (ver15 resolve1 §4.3 / 既定は渡さない)。
#           classify(game_name, game_id) -> {"genre","confidence"}。
# resolve_missing: 文字で当たらなかった名指しの語を AI へ 1 回聞く関数
#           (ver18 resolve1 §4.2)。resolve_missing(values, segments) -> {"語": [index]}。
#           **省略時は従来どおり missing のまま確認ダイアログへ出る**。
#           scan / classify と同じく関数で受け、pipeline が ai/ を import せずに済む。
# event_scan: AI の映像イベント検出 (ver15 resolve1 §6.3)。
#           event_scan(input_path, spans, anchors, duration, per_sec) -> 出来事の一覧。
#           **省略時は D1/D2 だけで保護区間を作る**。scan と同じく関数で受けることで
#           pipeline が ai/ を import せずに済む。
# 戻り値: {"duration", "curve", "clips", "moments", "keeps", "category", "genre_spans"}
def analyze(input_path, settings, progress_cb=None, comments=None, markers=None,
            scan=None, meta=None, event_scan=None, classify=None,
            request_spans=None, resolved_spans=None, resolve_missing=None):
    ffmpeg_cfg = settings.get("ffmpeg", {})
    ffmpeg_runner.ensure_available(ffmpeg_cfg)
    # GPU を使えるかを 1 回だけ判定する (ver16 resolve §2.1)。
    # 覚えてある結果が使えれば測らない。失敗しても CPU で続く。
    ffmpeg_runner.prepare_hardware_encode(ffmpeg_cfg, progress_cb=progress_cb)

    cfg = config.method_a_config(settings)
    cell_sec = max(1, cfg["slide_sec"])
    cells_per_window = max(1, round(cfg["window_sec"] / cell_sec))

    _logger.info("アーカイブ採点開始: %s (窓%ds/スライド%ds, コメント%d件)",
                 input_path, cfg["window_sec"], cfg["slide_sec"],
                 len(comments) if comments else 0)

    # 特徴抽出 (進捗の 0..0.9 を割り当てる)
    def _feat_progress(ratio, label):
        if progress_cb:
            progress_cb(ratio * 0.9, label)

    # audio_scan は全長 1 パス解析の結果 (resolve3 R5)。書き出しへ引き継ぎ、
    # 同じ測定を 2 度流さないために戻り値へ同梱する (per_cell モードでは None)。
    duration, cells, audio_scan = features.extract_cells(
        input_path, settings, cell_sec, _feat_progress)
    if not cells:
        _logger.warning("特徴が空のため採点できません")
        return {"duration": duration, "curve": [], "clips": [],
                "audio_scan": audio_scan, "moments": [], "kept_ratio": 1.0,
                "keeps": [], "category": {}, "genre_spans": [], "segments": [],
                "fixed": [], "fixed_missing": [], "fixed_prefer": []}

    # コメントをセルへ集計し、急増ボーナス(平均コメント数/分)を有効化する (R3 / resolve17 §4.4.1)。
    # コメント未取得なら comment_spike=False のまま = 従来どおり音声のみ採点で完走する。
    if comments:
        comment_cfg = cfg["comment"]
        comment_source.aggregate_into_cells(
            comments, cells, cell_sec,
            # 日本語の笑い表現と笑いエモートも数える (docs/quality/resolve1.md §2.3 F4)
            laugh_words=comment_cfg.get("laugh_words"),
            laugh_emotes=comment_cfg.get("laugh_emotes"))
        cfg["avg_comments_per_min"] = comment_source.average_comments_per_min(comments, duration)
        cfg["comment_spike"] = True
        _logger.info("コメント集計: %d件 / 平均%.2f件/分",
                     len(comments), cfg["avg_comments_per_min"])

    if progress_cb:
        progress_cb(0.92, tr("採点中…"))

    # 方式A 採点 → 窓積分
    # **AI の採点モードでもここは必ず走る** (resolve3.md §0-1)。
    # emotion / comment の内訳・採点グラフ・同点の解き・縮退先がこの値に乗っている。
    norm = scoring.loudness_norm(cells)
    loud_thr = scoring.loud_threshold(cells, cfg["loud_percentile"])
    windows = scoring.build_cell_windows(len(cells), cells_per_window)
    curve = [scoring.score_window(cells, norm, w, loud_thr, cfg) for w in windows]
    curve = [w for w in curve if w]

    # AI の採点スイープ (渡されたときだけ / resolve2.md §6)。
    # 失敗しても機械採点のまま続ける = AI が使えない日も従来どおり動く。
    moments, map_segments = _run_scan(scan, input_path, settings, cells, comments,
                                      duration)
    if moments:
        # 山が取れたときだけ total を差し替える (resolve3.md §3.5)。
        mode = scoring_mode(settings)
        # 山が少なすぎる実行で ai_only を使うと、窓の大半が 0 点になり
        # 並びが同点の解き (machine_total) に落ちる (C1-1 / ver18 resolve1 §5.1)。
        # 前置きは「山が無い区間には何も返さない」と書いてあるのだから、
        # 少ないのは異常ではない。そのときは blend へ縮退させ、機械の点を残す。
        # (2026-12-05 は 3 時間で山 2 件、12-07 は 2 時間半で山 1 件だった)
        floor = min_moments_for_ai_only(settings)
        if mode == MODE_AI_ONLY and floor > 0 and len(moments) < floor:
            _logger.info("山が %d 件しかないため採点モードを %s → %s へ落とします",
                         len(moments), MODE_AI_ONLY, MODE_BLEND)
            mode = MODE_BLEND
        if mode == MODE_AI_ONLY:
            curve = scoring.score_by_ai_moments(curve, moments)
            _logger.info("採点を AI の点で置き換えました: 山 %d 件 (モード %s)",
                         len(moments), mode)
        elif mode == MODE_BLEND:
            weight = ai_scan_weight(settings)
            curve = scoring.blend_ai_moments(curve, moments, weight)
            _logger.info("AI の山を採点へ混ぜました: %d 件 / 比率 %.2f", len(moments), weight)
        else:
            _logger.info("AI の山を採点へ効かせません (モード %s): 山 %d 件は構成へ渡します",
                         mode, len(moments))

    # ストリームマーカーを「必ず残す区間」へ変換する (ver3 resolve16 / 要望 I2)。
    # 採点には混ぜない。採点結果と合流させ、重なりは select_top_events が統合する。
    forced = []
    marker_cfg = config.marker_config(settings)
    if markers and marker_cfg["enabled"] and duration > 0:
        forced = marker_source.to_sections(
            markers, marker_cfg["before_sec"], marker_cfg["after_sec"], duration)
        _logger.info("ストリームマーカー: %d件 → 強制セクション %d件 (前%.0fs/後%.0fs)",
                     len(markers), len(forced),
                     marker_cfg["before_sec"], marker_cfg["after_sec"])

    keep_cfg = config.keep_rules_config(settings)
    spans = category.genre_timeline(meta, duration, cfg=config.category_config(settings),
                                    classify=classify)

    # 利用者が名指しした区間 [優先①] (ver17 resolve1 §4)。
    #
    # **カテゴリー規則 (②) と候補の積み上げ (③) より先に枠を取る。**
    # 指示は編集の希望そのものであり、機械の点やジャンル規則より優先する
    # (利用者の指示 2026-12-04)。
    # 指示が無い実行では fixed が空になり、ここから下は従来と完全に同一。
    fixed_result = _resolve_request_spans(request_spans, settings, spans, duration,
                                          resolved=resolved_spans,
                                          segments=map_segments,
                                          # 当たらない語を AI へ聞く 2 段目 (ver18 §4.2)
                                          resolve_missing=resolve_missing)
    fixed = fixed_result["fixed"]
    fixed_sec = _total_of(fixed)

    # カテゴリー由来の「必ず残す区間」[優先②] (ver15 resolve1 §5 / §7)。
    #
    # **AI の採点が走った実行だけ**で作る (利用者の指示 2026-12-03 / §7.0)。
    # scan is None = 機械採点 (方式 A) だけの実行であり、従来と完全に同一の結果にする。
    #
    # 指示の区間の中では保護を作らない (ver17 §5.1)。もう残るため作る意味が無く、
    # 総量の上限 (max_protect_ratio) を食うだけである。上限の母数も
    # 「全長 - 指示の区間」にする (§5.3)。
    exclude = fixed if keep_cfg.get("exclude_fixed", True) else []
    keeps = []
    if config.keep_rules_active(keep_cfg, ai_scanned=scan is not None):
        keeps = _detect_keeps(input_path, settings, keep_cfg, audio_scan, comments,
                              duration, spans, event_scan, exclude=exclude)
    elif meta:
        _logger.info("保護区間は作りません (適用条件 %s / AI 採点 %s)",
                     keep_cfg["apply_to"], scan is not None)
    # 保護区間を候補へ合流させる (C2 / ver18 resolve1 §6)。
    # **保護のレンジは変えず**、長い保護は中の山の芯だけを候補にする
    # (2026-12-05 は保護 3449.0s が丸ごと候補になり文字起こしの半分を食った)。
    forced = forced + keep_events.to_sections(keeps, cfg=keep_cfg)
    if fixed:
        forced = forced + [{"start": item["start"], "end": item["end"],
                            "label": item.get("label", ""), "kind": "fixed"}
                           for item in fixed]
        # **無音カットを掛けない区間として keeps へ合流させる** (§4.4 / §4.7)。
        # 道を 1 本に保つ (clip_writer → silence_cutter まで既存の経路で運ぶ)。
        if _spans_cfg(settings).get("protect_silence_cut", True):
            keeps = keeps + keep_events.from_fixed(fixed)

    # イベント統合 + 候補の選択 (マーカー由来の強制区間は枠を消費しない)。
    #
    # 尺の目標があれば**点の高い順に積み上げ、目標に達したら終了**する
    # (resolve3.md §9 / 利用者の指示 2026-11-26)。無ければ従来どおり top_n 件。
    machine_kept = kept_ratio(cells)
    # 残存率の補正は**候補に入った保護の秒**で測る (C2-2 / ver18 resolve1 §6.4)。
    # C2 の後は保護の大半が候補の外へ出るため、全秒で測ると出力の見込みが
    # 大きく外れる (12-05 の「出力 約3915s 見込み」がそれ)。
    protected_in_clips = keep_events.protected_sec(
        keep_events.clip_overlap(keeps, forced))
    kept = adjust_kept_ratio(machine_kept, protected_in_clips, duration)
    if kept != machine_kept:
        _logger.info("残存率の補正: %.2f → %.2f (候補に入った保護 %.1fs / 保護の全体 %.1fs)",
                     machine_kept, kept, protected_in_clips,
                     keep_events.protected_sec(keeps))
    # ③の目標尺は**残り枠**で決める (ver17 resolve1 §4.5)。
    # 指示の区間は出力へそのまま乗るため、その分だけ機械の候補を減らす。
    # 換算に使う残存率は**機械の生の値** (補正後を使うと枠が実際より大きく見える)。
    target_sec = candidate_target_sec(settings, kept, fixed_sec=fixed_sec,
                                      machine_kept=machine_kept)
    clips = scoring.select_top_events(
        curve, cfg["top_n"], cfg["clip_pad_sec"], duration, forced=forced,
        target_total_sec=target_sec,
        # 指示の区間と「使わない」区間は機械に選ばせない (§4.5)
        avoid=([(item["start"], item["end"]) for item in fixed]
               + [(item["start"], item["end"]) for item in fixed_result["banned"]]),
        # 素材の地図で候補を散らす (C1-2 / ver18 resolve1 §5.2)。
        # 地図が空 (経路 B / スイープ無効) なら何もしない = 従来と同一
        segments=map_segments, coverage=config.coverage_config(settings))
    # 候補に地図の見出しを添える (C1-3 / ver18 resolve1 §5.3)。費用 0。
    # 構成が「第 2 戦 予選」のような章の見分けに使える材料を渡しておく
    # (12-06 は章名 4 つを全部人間が付けた)。
    _label_clips(clips, map_segments)
    picked_sec = sum(max(float(c["end"]) - float(c["start"]), 0.0) for c in clips)
    if target_sec > 0:
        _logger.info(
            "候補の積み上げ: 素材 %.0fs / 目標 %.0fs (残存率 %.2f → 出力 約%.0fs 見込み)%s",
            picked_sec, target_sec, kept, picked_sec * kept,
            "" if picked_sec >= target_sec else " ← 素材が尽きました")
    _logger.info("採点完了: 窓%d件 → %dセクション (うちマーカー由来 %d / 保護区間を含む %d)",
                 len(curve), len(clips), sum(1 for c in clips if c.get("marker")),
                 sum(1 for c in clips if c.get("keep")))
    for c in clips:
        _logger.info("  clip%d: %.1f-%.1f 点=%s (感情%s/コメント%s)%s",
                     c["index"], c["start"], c["end"], c["score"], c["emotion"], c["comment"],
                     f" [マーカー: {'/'.join(c['marker_labels'])}]" if c.get("marker") else "")

    if progress_cb:
        progress_cb(1.0, tr("採点完了"))
    return {"duration": duration, "curve": curve, "clips": clips,
            # 書き出しへ引き継ぐ全長 1 パス解析の結果 (resolve3 R5)
            "audio_scan": audio_scan,
            # カテゴリー由来の保護区間 (VOD 絶対秒 / ver15 resolve1 §7)。
            # 無音カットを掛けない区間として下ごしらえまで運ぶ
            "keeps": keeps,
            # プロジェクトへ残すカテゴリーの控え / ジャンルの時間割 (§3.3 / §4.4)
            "category": category.to_project(meta, spans),
            "genre_spans": spans,
            # 素材の地図 (ver17 resolve1 §3)。確認ダイアログが一覧を見せる
            "segments": map_segments,
            # 利用者が名指しした区間と、割り付けられなかった語 (ver17 resolve1 §4.3)。
            # 画面は missing を確認ダイアログへ出し、実現度の計測が fixed を使う。
            "fixed": fixed,
            "fixed_missing": fixed_result["missing"],
            "fixed_prefer": fixed_result["prefer"],
            # AI の山 (スイープを行わなければ空)。構成と後段の編集が使う
            "moments": moments,
            # 無音を除いて残る割合の見積り (resolve3.md §9)。
            # 構成が「出力尺」で尺を決めるために使う
            "kept_ratio": kept}


# カテゴリー由来のイベントを検出し保護区間へ直す (ver15 resolve1 §6)
#
# D1 (音) → D3 (AI の映像イベント) → 保護区間 の順。
# D3 は D1 のリアクションをアンカーに呼ぶため、この順でなければならない。
# **どの段が落ちても保護 0 件で続ける** (従来と同じ結果になるだけ)。
def _detect_keeps(input_path, settings, keep_cfg, audio_scan, comments, duration,
                  spans, event_scan, exclude=None):
    events = keep_events.detect(audio_scan, comments, duration, spans,
                                cfg=keep_cfg, exclude=exclude)
    if event_scan is not None:
        try:
            found = list(event_scan(input_path, spans, events, duration,
                                    (audio_scan or {}).get("per_sec")) or [])
        except Exception as e:  # noqa: BLE001 (AI が落ちても D1/D2 で続ける)
            _logger.warning("映像イベントの検出に失敗しました (音の山だけで続けます): %s", e)
            found = []
        if found:
            events = keep_events.merge_ai_events(events, found, spans, duration)
    if not events:
        return []

    return keep_events.to_protect_ranges(events, duration, cfg=keep_cfg,
                                        exclude_sec=_total_of(exclude))
