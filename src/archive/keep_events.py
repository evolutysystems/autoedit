# 「必ず残す区間」のイベント検出と保護区間の組み立て (ver15 resolve1 §6 / §5.3)
#
# 3 層に分ける (resolve1 §6)。
#   D1 音のリアクション … features.scan_audio の 1 秒値 (RMS) を読むだけ。AI 不要・追加費用 0
#   D2 コメントの急増   … 単独では保護せず、D1 と重なったときに点を足す
#   D3 AI の映像イベント … キル/デス/クラッシュ等。ai/event_scan が返したものを受け取る
#
# 決まり:
#   ・この段は**検出と区間の計算だけ**。採点へは混ぜない (マーカーと同じ / resolve16 §3-3)。
#   ・ネットワークも ffmpeg も呼ばない純粋 Python。AI は呼び出し側が渡す。
#   ・保護は尺を伸ばす方向にしか働かないため、上限 (割合・1 件の長さ) で必ず頭を打つ。
from ..i18n import tr
from ..utils.logger import get_logger
from . import category, config

_logger = get_logger(__name__)

# 検出の由来
SOURCE_AUDIO = "audio"
SOURCE_COMMENT = "comment"
SOURCE_AI = "ai"

# 保護区間の出どころ (ver17 resolve1 §4.4 / §5.3 / ver18 resolve1 §2.2)。
# category = ジャンル規則が作ったもの (総量の上限の対象)
# request  = 利用者が名指しした区間 (上限の対象外 / 出力へ 1:1 で乗る)
# plan     = 構成が no_cut の印を付けたシーン (同じく上限の対象外)
ORIGIN_CATEGORY = "category"
ORIGIN_REQUEST = "request"
ORIGIN_PLAN = "plan"

# イベントの種類 (ver15 resolve1 §5.1)。ジャンル別の規則の鍵と一致させる。
KIND_REACTION = "reaction"
KIND_KILL = "kill"
KIND_DEATH = "death"
KIND_FIGHT = "fight"
KIND_START = "start"
KIND_GOAL = "goal"
KIND_CRASH = "crash"
KIND_DANGER = "danger"

# 極短の区間は作らない (marker_source._MIN_SECTION_SEC と同値)
_MIN_SECTION_SEC = 0.01

# 立ち上がりの点を 0..100 へ写すときの幅 (rise_db + これ で 100 点)
_SCORE_SPAN_DB = 12.0


# 種類の表示名 (編集画面とログに出す短い名前)
def label_of(kind):
    labels = {
        KIND_REACTION: tr("リアクション"),
        KIND_KILL: tr("キル"),
        KIND_DEATH: tr("デス"),
        KIND_FIGHT: tr("交戦"),
        KIND_START: tr("スタート"),
        KIND_GOAL: tr("ゴール"),
        KIND_CRASH: tr("クラッシュ"),
        KIND_DANGER: tr("危険"),
        # 出どころそのものが理由になるもの (ver17 §4.4 / ver18 §2.7)。
        # 編集画面で「なぜ無音カットが掛かっていないか」が読めるようにする。
        ORIGIN_REQUEST: tr("指示"),
        ORIGIN_PLAN: tr("構成"),
    }

    return labels.get(kind, str(kind))


# ---- D1 音のリアクション ------------------------------------------------

# 音のリアクションを検出する (ver15 resolve1 §6.1)
#
# audio_scan : features.scan_audio の戻り値 ({"per_sec":[{"rms","peak"}], "duration"})。
#              **採点のために既に測ってある**ため、ここでデコードは起きない。
# 判定: 直近 baseline_sec の RMS 中央値から rise_db 以上立ち上がり、
#       min_sec 以上続いたら 1 件。cooldown_sec 以内の再立ち上がりは同じ件へ畳む。
#       絶対音量ではなく**直近との差**で測る (配信ごとのマイク音量差を吸収する)。
# 戻り値: [{"start","end","at","kind","source","score"}] (start 昇順)
def detect_reactions(audio_scan, cfg):
    reaction = (cfg or {}).get("reaction") or {}
    if not reaction.get("enabled", True):
        return []
    per_sec = (audio_scan or {}).get("per_sec") or []
    if not per_sec:
        _logger.info("1 秒値が無いため音のリアクション検出を行いません")

        return []

    rise_db = float(reaction.get("rise_db", 6.0) or 0.0)
    baseline_sec = max(int(reaction.get("baseline_sec", 60) or 0), 1)
    min_sec = max(float(reaction.get("min_sec", 1.0) or 0.0), 0.0)
    cooldown = max(float(reaction.get("cooldown_sec", 10) or 0.0), 0.0)

    events = []
    run_start = None
    run_rise = 0.0
    for index, value in enumerate(per_sec):
        rms = (value or {}).get("rms")
        base = _median([(per_sec[i] or {}).get("rms")
                        for i in range(max(index - baseline_sec, 0), index)])
        rise = (float(rms) - base) if (rms is not None and base is not None) else None
        if rise is not None and rise >= rise_db:
            if run_start is None:
                run_start = float(index)
                run_rise = rise
            else:
                run_rise = max(run_rise, rise)
            continue
        if run_start is None:
            continue
        # 立ち上がりが切れた: 1 件として確定する
        _close_run(events, run_start, float(index), run_rise, rise_db, min_sec, cooldown)
        run_start = None
        run_rise = 0.0
    if run_start is not None:
        _close_run(events, run_start, float(len(per_sec)), run_rise, rise_db,
                   min_sec, cooldown)

    limit = int(reaction.get("max_events", 60) or 0)
    dropped = 0
    if limit > 0 and len(events) > limit:
        events.sort(key=lambda e: -e["score"])
        dropped = len(events) - limit
        events = events[:limit]
    events.sort(key=lambda e: e["start"])
    _logger.info("リアクション検出: %d 件 (立ち上がり %.1fdB / 基準窓 %ds)%s",
                 len(events), rise_db, baseline_sec,
                 " / 上限超過で {0} 件を落としました".format(dropped) if dropped else "")

    return events


# 立ち上がりの連なりを 1 件のイベントとして足す (直前と近ければ畳む)
def _close_run(events, start, end, rise, rise_db, min_sec, cooldown):
    if end - start < min_sec:
        return
    score = _rise_score(rise, rise_db)
    if events and start - events[-1]["end"] <= cooldown:
        last = events[-1]
        last["end"] = end
        last["score"] = max(last["score"], score)
        last["at"] = round((last["start"] + last["end"]) / 2.0, 3)

        return
    events.append({
        "start": round(start, 3), "end": round(end, 3),
        "at": round((start + end) / 2.0, 3),
        "kind": KIND_REACTION, "source": SOURCE_AUDIO, "score": score,
    })


# 立ち上がり (dB) を 0..100 の点へ写す
def _rise_score(rise, rise_db):
    over = max(float(rise) - float(rise_db), 0.0)

    return round(min(over / _SCORE_SPAN_DB, 1.0) * 100.0, 1)


# None を除いた中央値 (穴のある 1 秒値をそのまま扱えるようにする)
def _median(values):
    numbers = sorted(float(v) for v in values if v is not None)
    if not numbers:
        return None
    middle = len(numbers) // 2
    if len(numbers) % 2:
        return numbers[middle]

    return (numbers[middle - 1] + numbers[middle]) / 2.0


# ---- D2 コメントの急増 --------------------------------------------------

# コメントの急増を検出する (ver15 resolve1 §6.2)
#
# window_sec の窓で件数を数え、平均件数/分の ratio 倍を超え、かつ min_count 件以上を
# 急増とみなす。**単独では保護しない** (D1 と重なったときの加点にだけ使う)。
# 戻り値: [{"start","end"}] (start 昇順)
def detect_comment_spikes(comments, duration_sec, cfg):
    spike = (cfg or {}).get("comment_spike") or {}
    if not spike.get("enabled", True) or not comments:
        return []
    duration = float(duration_sec or 0.0)
    if duration <= 0:
        return []

    window = max(float(spike.get("window_sec", 10) or 0.0), 1.0)
    ratio = max(float(spike.get("ratio", 3.0) or 0.0), 0.0)
    min_count = max(int(spike.get("min_count", 5) or 0), 0)
    per_min = len(comments) / max(duration / 60.0, 1e-6)
    threshold = per_min * ratio * (window / 60.0)

    counts = {}
    for comment in comments:
        try:
            offset = float(comment.get("offset_sec", 0.0) or 0.0)
        except (TypeError, ValueError):
            continue
        counts[int(offset // window)] = counts.get(int(offset // window), 0) + 1

    spikes = []
    for index in sorted(counts):
        count = counts[index]
        if count < min_count or count < threshold:
            continue
        spikes.append({"start": index * window,
                       "end": min((index + 1) * window, duration),
                       "count": count})
    _logger.info("コメント急増: %d 件 (平均 %.1f 件/分 の %.1f 倍以上 = %.1f 件/%.0fs)",
                 len(spikes), per_min, ratio, threshold, window)

    return spikes


# 急増と重なったリアクションへ点を足す (ver15 resolve1 §6.2)
def apply_comment_bonus(events, spikes, cfg):
    spike_cfg = (cfg or {}).get("comment_spike") or {}
    bonus = float(spike_cfg.get("bonus", 15) or 0.0)
    if bonus <= 0 or not spikes or not events:
        return 0

    hit = 0
    for event in events:
        for spike in spikes:
            if event["start"] < spike["end"] and spike["start"] < event["end"]:
                event["score"] = round(min(event["score"] + bonus, 100.0), 1)
                event["comment_spike"] = True
                hit += 1
                break
    if hit:
        _logger.info("コメント急増と重なったリアクション %d 件へ +%.0f 点", hit, bonus)

    return hit


# ---- まとめ -------------------------------------------------------------

# イベントを検出してジャンルを割り当てる (ver15 resolve1 §6)
#
# audio_scan : features.scan_audio の結果 (無ければ D1 を行わない)
# comments   : comment_source.normalize_comments 済み (無ければ D2 を行わない)
# spans      : category.genre_timeline の結果 (空ならジャンルは unknown)
# ai_events  : ai/event_scan.scan の結果 (D3)。**渡されたときだけ使う**
# 戻り値: [{"start","end","at","kind","genre","source","score","label",…}] (start 昇順)
def detect(audio_scan=None, comments=None, duration_sec=0.0, spans=None,
           settings=None, cfg=None, ai_events=None, exclude=None):
    cfg = cfg if isinstance(cfg, dict) else config.keep_rules_config(settings)
    duration = float(duration_sec or 0.0) or float((audio_scan or {}).get("duration", 0.0) or 0.0)

    events = detect_reactions(audio_scan, cfg)
    spikes = detect_comment_spikes(comments, duration, cfg)
    apply_comment_bonus(events, spikes, cfg)
    for item in (ai_events or []):
        normalized = _normalize_ai_event(item, duration)
        if normalized:
            events.append(normalized)

    # 利用者の指示で必ず残す区間 (fixed) の中は保護しない (ver17 resolve1 §5.1)。
    # もう残ることが決まっているため、ここで保護を作っても総量を食うだけである。
    # exclude を渡さない呼び出しは従来と完全に同一。
    dropped = _drop_inside(events, exclude)
    if dropped:
        _logger.info("指示の区間の中にある出来事 %d 件は保護しません (もう残ります)",
                     dropped)

    for event in events:
        event["genre"] = category.genre_at(spans, event["at"])
        event["label"] = label_of(event["kind"])
    events.sort(key=lambda e: (e["start"], e["kind"]))

    return events


# 除外する区間の中にあるアンカーを events から外す (ver17 resolve1 §5.1)。
# 戻り値: 外した件数 (events は破壊的に書き換える)
def _drop_inside(events, exclude):
    ranges = [(float(item.get("start", 0.0)), float(item.get("end", 0.0)))
              for item in exclude or []
              if float(item.get("end", 0.0)) > float(item.get("start", 0.0))]
    if not ranges or not events:
        return 0
    kept = [event for event in events
            if not any(start <= float(event["at"]) <= end for start, end in ranges)]
    dropped = len(events) - len(kept)
    if dropped:
        events[:] = kept

    return dropped


# AI が返した出来事を内部形式へ直す (範囲の壊れたものは捨てる)
def _normalize_ai_event(item, duration):
    if not isinstance(item, dict):
        return None
    try:
        at = float(item.get("at", item.get("start", 0.0)) or 0.0)
    except (TypeError, ValueError):
        return None
    if at < 0 or (duration > 0 and at > duration):
        return None
    start = _number(item.get("start"), at)
    end = _number(item.get("end"), at)
    if end < start:
        start, end = end, start
    kind = str(item.get("kind", "") or "").strip().lower()
    if not kind:
        return None

    return {"start": round(start, 3), "end": round(end, 3), "at": round(at, 3),
            "kind": kind, "source": SOURCE_AI,
            "score": round(float(item.get("confidence", 1.0) or 0.0) * 100.0, 1),
            "why": str(item.get("why", "") or "")}


def _number(value, default):
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


# AI の映像イベント (D3) を検出済みのイベントへ足す (ver15 resolve1 §6.3)
#
# D3 は D1 のリアクションをアンカーに呼ぶため、D1 → D3 の順になる。
# detect() をもう一度通すと D1 をやり直すことになるので、足すだけの入口を分ける。
def merge_ai_events(events, ai_events, spans=None, duration_sec=0.0):
    merged = list(events or [])
    added = 0
    for item in (ai_events or []):
        normalized = _normalize_ai_event(item, float(duration_sec or 0.0))
        if not normalized:
            continue
        normalized["genre"] = category.genre_at(spans, normalized["at"])
        normalized["label"] = label_of(normalized["kind"])
        merged.append(normalized)
        added += 1
    merged.sort(key=lambda e: (e["start"], e["kind"]))
    if added:
        kinds = {}
        for event in merged:
            if event.get("source") == SOURCE_AI:
                kinds[event["kind"]] = kinds.get(event["kind"], 0) + 1
        _logger.info("映像イベント: %d 件 (%s)", added,
                     " / ".join("{0} {1}".format(k, v) for k, v in sorted(kinds.items())))

    return merged


# 検出したイベントから保護区間を組む (ver15 resolve1 §5.1 / §5.1.1 / §5.3)
#
# ① ジャンル別の規則で前後へパディングを足す (点イベントは前後 10 秒)
# ② 1 件の長さを max_protect_sec で頭打ちにする (**繋いだ結果には掛けない**)
# ③ 重なり / merge_gap_sec 以内の隙間を 1 つへ繋ぐ (連続発生は重ねるのが要望)
# ④ 合計が素材尺の max_protect_ratio を超えたら、点の低いイベントから落とす
#
# exclude_sec: 利用者の指示で必ず残す区間の合計 (ver17 resolve1 §5.3)。
#              ④の母数を「全長 - この秒」にする。0 なら従来と完全に同一。
# 戻り値: [{"start","end","labels","kinds","score","source"}] (start 昇順)
def to_protect_ranges(events, duration_sec, settings=None, cfg=None,
                      exclude_sec=0.0):
    cfg = cfg if isinstance(cfg, dict) else config.keep_rules_config(settings)
    duration = float(duration_sec or 0.0)
    if duration <= 0 or not events:
        return []

    padded = []
    for event in events:
        span = _padded_span(event, duration, cfg)
        if span:
            padded.append(span)
    if not padded:
        return []

    # 上限の母数は「全長 - 指示の区間」 (ver17 resolve1 §5.3)。
    # fixed が全長の 8 割を占める実行で、残り 2 割へ 35% まで保護が湧くのを防ぐ。
    base = max(duration - max(float(exclude_sec or 0.0), 0.0), 0.0) or duration
    limit = float(cfg.get("max_protect_ratio", 0.35) or 0.0) * base
    gap = float(cfg.get("merge_gap_sec", 5.0) or 0.0)
    ranges = _merge(padded, gap)
    dropped = 0
    # 点の低いイベントから落として上限へ収める (§5.3)
    while limit > 0 and _total(ranges) > limit and len(padded) > 1:
        padded.sort(key=lambda s: s["score"])
        padded.pop(0)
        dropped += 1
        ranges = _merge(padded, gap)
    if dropped:
        _logger.info("保護区間を %d 件落としました (上限 %.0f%% を超過)",
                     dropped, float(cfg.get("max_protect_ratio", 0.35)) * 100.0)
    total = _total(ranges)
    _logger.info("保護区間: %d 件 / 合計 %.1fs (素材 %.1fs の %.1f%%)",
                 len(ranges), total, duration,
                 total / duration * 100.0 if duration > 0 else 0.0)
    _warn_large(ranges, duration, cfg)

    return ranges


# 繋いだ結果が大きすぎる 1 本を**警告する** (docs/error/20261204/resolve.md R4)。
#
# 落としはしない。ver15 の決まり (連続発生は重ねる / IRL は前後 1 分) は変えず、
# 「構成がここへ 2 シーン置くと同じクリップが並ぶ」危険を気づけるようにするだけ。
def _warn_large(ranges, duration, cfg):
    ratio_limit = float(cfg.get("warn_ratio", 0.25) or 0.0)
    sec_limit = float(cfg.get("warn_sec", 300.0) or 0.0)
    for span in ranges:
        length = max(float(span["end"]) - float(span["start"]), 0.0)
        ratio = length / duration if duration > 0 else 0.0
        too_long = sec_limit > 0 and length >= sec_limit
        too_wide = ratio_limit > 0 and ratio >= ratio_limit
        if too_long or too_wide:
            _logger.warning(
                "保護区間 1 本が %.1fs (素材の %.1f%%) あります: %.1f-%.1fs [%s]。"
                "連なったイベントが 1 本に繋がった可能性があります"
                " (繋いだ結果には max_protect_sec が掛かりません)",
                length, ratio * 100.0, float(span["start"]), float(span["end"]),
                "/".join(str(k) for k in (span.get("kinds") or [])) or "不明")


# 1 件のイベントへ前後のパディングを足す (規則に無い種類は保護しない)
def _padded_span(event, duration, cfg):
    genre = str(event.get("genre") or category.GENRE_UNKNOWN)
    rules = cfg.get(genre) or cfg.get(category.GENRE_UNKNOWN) or {}
    kind = event.get("kind")
    # 利用者の指示による種類の絞り込み (ver16 resolve1 §5.3)。
    # only_kinds が空でなければ、そこに無い種類は保護しない。
    only = cfg.get("only_kinds") or []
    if only and kind not in only:
        return None
    if kind in (cfg.get("drop_kinds") or []):
        return None
    pad = (rules.get("events") or {}).get(kind)
    if not pad:
        return None
    before, after = float(pad[0]), float(pad[1])
    start = max(float(event["start"]) - before, 0.0)
    end = min(float(event["end"]) + after, duration)
    # 1 件の上限 (繋いだ結果には掛けない / §5.1.1)
    cap = float(cfg.get("max_protect_sec", 180.0) or 0.0)
    if cap > 0 and end - start > cap:
        center = float(event.get("at", (start + end) / 2.0))
        start = max(center - cap / 2.0, 0.0)
        end = min(start + cap, duration)
    if end - start <= _MIN_SECTION_SEC:
        return None

    return {"start": start, "end": end, "score": float(event.get("score", 0.0) or 0.0),
            "labels": [event.get("label") or label_of(event.get("kind"))],
            "kinds": [event.get("kind")], "count": 1}


# 重なり / 隙間 gap 以内を 1 つへ繋ぐ (§5.1.1)。
# ラベルと種類は重複を取って並べ、**畳んだ件数は count** で残す
# (同じ「クラッシュ」が 3 つ並ぶと見出しが読めないため)。
def _merge(spans, gap=0.0):
    ordered = sorted(spans, key=lambda s: s["start"])
    merged = []
    for span in ordered:
        if merged and span["start"] - merged[-1]["end"] <= max(gap, 0.0):
            last = merged[-1]
            last["end"] = max(last["end"], span["end"])
            last["score"] = max(last["score"], span["score"])
            # 畳んだ件数 (ver15 resolve1 §5.1.1)。ラベルは同じ種類を 1 つに
            # まとめるため、「連続して 3 回起きた」ことはこの数で残す。
            last["count"] = int(last.get("count", 1)) + int(span.get("count", 1))
            for label in span["labels"]:
                if label not in last["labels"]:
                    last["labels"].append(label)
            for kind in span["kinds"]:
                if kind not in last["kinds"]:
                    last["kinds"].append(kind)
            # 畳む前の 1 件ずつを持ち歩く (ver18 resolve1 §6.2)。
            # 候補として差し出すのはこの芯だけにする
            last["parts"].extend(_parts_of(span))
            continue
        merged.append({"start": span["start"], "end": span["end"],
                       "score": span["score"], "labels": list(span["labels"]),
                       "kinds": list(span["kinds"]),
                       "count": int(span.get("count", 1)),
                       # 出どころ (ver17 resolve1 §4.4)。ここはジャンル規則の側
                       "source": ORIGIN_CATEGORY,
                       # 畳む前の 1 件ずつ (ver18 resolve1 §6.2)
                       "parts": _parts_of(span)})

    return merged


# 畳む前の 1 件を「芯」の形へ (ver18 resolve1 §6.2)。
# すでに parts を持っている要素 (2 度畳まれた場合) はそれを引き継ぐ。
def _parts_of(span):
    held = span.get("parts")
    if held:
        return [dict(part) for part in held]

    return [{"start": float(span["start"]), "end": float(span["end"]),
             "score": float(span.get("score", 0.0) or 0.0)}]


def _total(ranges):
    return sum(max(float(r["end"]) - float(r["start"]), 0.0) for r in ranges or [])


# 保護区間の合計秒 (kept_ratio の補正に使う / §7.3)
def protected_sec(ranges):
    return _total(ranges)


# 保護区間のうち**候補に入った部分**だけを返す (C2-2 / ver18 resolve1 §6.4)
#
# 残存率の補正 (`adjust_kept_ratio`) は「保護された分は縮まない」という計算なので、
# 候補の外にある保護を数えると出力の見込みが大きく外れる。C2 の後は保護の大半が
# 候補の外へ出るため、ここで重なりだけを取る。戻り値は重なりを畳んだ区間の一覧。
def clip_overlap(keeps, sections):
    pairs = []
    for item in sections or []:
        if isinstance(item, dict):
            low = float(item.get("start", 0.0) or 0.0)
            high = float(item.get("end", 0.0) or 0.0)
        else:
            low, high = float(item[0]), float(item[1])
        if high > low:
            pairs.append((low, high))
    cut = []
    for item in keeps or []:
        start = float(item.get("start", 0.0) or 0.0)
        end = float(item.get("end", 0.0) or 0.0)
        for low, high in pairs:
            lap_start, lap_end = max(start, low), min(end, high)
            if lap_end > lap_start:
                cut.append((lap_start, lap_end))
    cut.sort()
    out = []
    for start, end in cut:
        if out and start <= out[-1]["end"]:
            out[-1]["end"] = max(out[-1]["end"], end)
            continue
        out.append({"start": start, "end": end})

    return out


# 採点へ合流させる「強制セクション」の形へ直す (scoring.select_top_events の forced)
#
# cfg を受け、長い保護区間は**中の山の芯**だけを候補にする (ver18 resolve1 §6)。
# cfg が無い / `candidate_from_events=false` のときは従来どおり丸ごと 1 件。
#
# **保護そのもののレンジは変わらない。** ここが変えるのは「機械が候補として
# 差し出す形」だけで、無音カットを掛けない範囲は呼び出し側が持つ keeps のままである。
def to_sections(ranges, cfg=None):
    cfg = cfg if isinstance(cfg, dict) else {}
    use_parts = bool(cfg.get("candidate_from_events", True))
    cap = _coerce_sec(cfg.get("candidate_max_sec"), 300.0)
    sections = []
    for item in ranges or []:
        length = float(item["end"]) - float(item["start"])
        if length <= _MIN_SECTION_SEC:
            continue
        label = " / ".join(item.get("labels") or [])
        if not use_parts or cap <= 0 or length <= cap or not item.get("parts"):
            sections.append({"start": float(item["start"]), "end": float(item["end"]),
                             "label": label, "kind": "keep"})
            continue
        # 点の高い芯から、合計が cap に収まるまで
        picked = []
        spent = 0.0
        for part in sorted(item["parts"],
                           key=lambda p: -float(p.get("score", 0.0) or 0.0)):
            span = max(float(part["end"]) - float(part["start"]), 0.0)
            if span <= _MIN_SECTION_SEC or spent + span > cap:
                continue
            picked.append({"start": float(part["start"]), "end": float(part["end"]),
                           "label": label, "kind": "keep"})
            spent += span
        if not picked:
            # 芯 1 件が cap を超えている: 丸ごとではなく**いちばん点の高い芯**を出す
            best = max(item["parts"],
                       key=lambda p: float(p.get("score", 0.0) or 0.0))
            picked = [{"start": float(best["start"]), "end": float(best["end"]),
                       "label": label, "kind": "keep"}]
            spent = max(float(best["end"]) - float(best["start"]), 0.0)
        sections.extend(picked)
        _logger.info("保護区間 %.0f-%.0fs (%.0fs) は中の山 %.0fs だけを候補にします",
                     float(item["start"]), float(item["end"]), length, spent)

    return sections


def _coerce_sec(value, default):
    try:
        return max(float(value), 0.0)
    except (TypeError, ValueError):
        return float(default)


# 利用者が名指しした区間 (fixed) を保護区間の形へ直す (ver17 resolve1 §4.4)
#
# **無音カットを掛けない区間の出どころを 1 本に保つ**ための関数である。
# 新しい経路を作らず、ver15 の keeps[] へ合流させて
# clip_writer(keeps=…) → silence_cutter(protect=…) まで同じ道で運ぶ。
# ジャンル規則の上限 (max_protect_sec / max_protect_ratio) は**掛けない** (§5.3)。
def from_fixed(fixed):
    out = []
    for item in fixed or []:
        start, end = float(item.get("start", 0.0)), float(item.get("end", 0.0))
        if end - start <= _MIN_SECTION_SEC:
            continue
        label = str(item.get("label", "") or "")
        out.append({"start": start, "end": end, "score": 0.0,
                    "labels": [label] if label else [],
                    "kinds": [ORIGIN_REQUEST], "count": 1,
                    "source": ORIGIN_REQUEST})

    return out


# EditPlan の no_cut シーンを保護区間の形へ直す (ver18 resolve1 §2.2)
#
# **出どころを 1 本に保つ**ための関数である。ver15 の keeps[] へ合流させ、
# clip_writer(protect_ranges=…) → silence_cutter(protect=…) まで同じ道で運ぶ。
# ジャンル規則の上限 (max_protect_sec / max_protect_ratio) は掛けない
# (fixed と同じ扱い / ver17 resolve1 §5.3)。
#
# 2026-12-05 と 12-07 の構成 AI は plan.json の notes に
# 「運転シーンは無音カットを行わずそのまま残す」と書けていたが、
# **EditPlan にその置き場所が無かった**ため clip_writer まで届かなかった。
def from_scenes(scenes):
    out = []
    for scene in scenes or []:
        if not bool(scene.get("no_cut")):
            continue
        start = float(scene.get("source_start", 0.0) or 0.0)
        end = float(scene.get("source_end", 0.0) or 0.0)
        if end - start <= _MIN_SECTION_SEC:
            continue
        label = str(scene.get("id", "") or "")
        out.append({"start": start, "end": end, "score": 0.0,
                    "labels": [label] if label else [],
                    "kinds": [ORIGIN_PLAN], "count": 1,
                    "source": ORIGIN_PLAN})

    return out


# 出どころで絞る (ver17 resolve1 §5.3)。source を持たない従来の要素は category 扱い。
def by_origin(ranges, origin):
    return [item for item in ranges or []
            if str(item.get("source", ORIGIN_CATEGORY)) == origin]


# 保護区間を (start, end) の対の一覧へ直す (silence_cutter の protect 用)
def to_pairs(ranges):
    return [(float(r["start"]), float(r["end"])) for r in ranges or []
            if float(r["end"]) > float(r["start"])]
