# 配信カテゴリー (Twitch の game) → ジャンルの判定 (ver15 resolve1 §4)
#
# Twitch から取れるのは「ゲーム名」だけで、ジャンル (FPS / レース / …) は付いてこない。
# ジャンルごとに「必ず残す区間」の規則が変わるため、ここで対応づける。
#
# 決まり:
#   ・対応表は setting.json (archive.category.genre_map) に持つ。**コードへ焼かない**
#     (ゲームは毎月増えるため利用者が足せる所に置く / docs/CLAUDE.md)。
#   ・判定できないものは推測で寄せず unknown にする。誤判定は規則が丸ごと入れ替わる。
#   ・ネットワークも ML も使わない純粋 Python (取得は twitch_source が担う)。
import re

from ..utils.logger import get_logger
from . import config

_logger = get_logger(__name__)

# ジャンルの語彙 (ver15 resolve1 §4.1)。
# LoL 以外の同型 (Dota 2 等) も同じ規則へ入れたいため "lol" ではなく "moba" と呼ぶ。
GENRE_FPS = "fps"
GENRE_RACE = "race"
GENRE_MOBA = "moba"
GENRE_IRL = "irl"
GENRE_UNKNOWN = "unknown"
GENRES = (GENRE_FPS, GENRE_RACE, GENRE_MOBA, GENRE_IRL, GENRE_UNKNOWN)

# 名前の正規化で落とす文字 (英数字・ひらがな・カタカナ・漢字だけ残す)。
# "Counter-Strike 2" と "counterstrike2" を同じものとして扱うため。
_DROP_RE = re.compile(r"[^0-9a-z\u3040-\u30ff\u4e00-\u9fff]+")

# 判定の由来 (ログとプロジェクトへ残す)
BY_ID = "id"
BY_NAME = "name"
BY_KEYWORD = "keyword"
BY_AI = "ai"
BY_DEFAULT = "default"


# ゲーム名を比較用へ正規化する (小文字化 + 記号・空白を落とす)
def normalize_name(value):
    return _DROP_RE.sub("", str(value or "").strip().lower())


# ゲーム名 / ゲーム ID からジャンルを決める (ver15 resolve1 §4.2)
#
# 判定順は ids → names → keywords → classify → 既定。**先に当たったもので確定**する。
# classify は「未知のゲーム名を AI へ 1 回聞く」差し替え口 (classify(game) -> ジャンル名 or "")。
# 既定は None = 聞かない。archive/ は ai/ を import しないため関数で受ける
# (pipeline の scan と同じ作法 / docs/AiEditor/resolve1.md §4)。
#
# 戻り値: (ジャンル, 判定の由来)
# classify: classify(game_name, game_id) -> {"genre","confidence"} / ジャンル名 / None
#           (ai/genre_classify.classifier の戻り値。無ければ聞かない)
def genre_of(game, game_id="", settings=None, cfg=None, classify=None):
    cfg = cfg if isinstance(cfg, dict) else config.category_config(settings)
    default = cfg["default_genre"]
    name = normalize_name(game)
    wanted_id = str(game_id or "").strip()
    if not name and not wanted_id:
        return default, BY_DEFAULT

    genre_map = cfg["genre_map"]
    for genre in _ordered(genre_map):
        entry = genre_map.get(genre) or {}
        if wanted_id and wanted_id in [str(i).strip() for i in entry.get("ids") or []]:
            return genre, BY_ID
    for genre in _ordered(genre_map):
        entry = genre_map.get(genre) or {}
        if name and name in [normalize_name(n) for n in entry.get("names") or []]:
            return genre, BY_NAME
    for genre in _ordered(genre_map):
        entry = genre_map.get(genre) or {}
        for keyword in entry.get("keywords") or []:
            needle = normalize_name(keyword)
            if needle and name and needle in name:
                return genre, BY_KEYWORD

    # ここまで当たらなければ AI へ 1 回だけ聞く (既定は聞かない / §4.3)
    if classify is not None and cfg["classify_with_ai"]:
        try:
            answer = classify(str(game or ""), wanted_id)
        except Exception as e:  # noqa: BLE001 (判定で採点を止めない)
            _logger.warning("ジャンルの判定に失敗しました (%s で続けます): %s", default, e)
            answer = None
        genre = _ai_genre(answer, cfg)
        if genre:
            return genre, BY_AI

    return default, BY_DEFAULT


# AI の答えからジャンルを取る (§4.3)。
#
# 受けるのは {"genre": "race", "confidence": 0.0-1.0} か、ジャンル名の文字列。
# confidence が classify_min_confidence 未満なら採らない (誤判定は規則ごと入れ替わる)。
# 知らないジャンル名・unknown も採らない。
def _ai_genre(answer, cfg):
    if isinstance(answer, dict):
        genre = str(answer.get("genre", "") or "").strip().lower()
        try:
            confidence = float(answer.get("confidence", 1.0) or 0.0)
        except (TypeError, ValueError):
            confidence = 0.0
    else:
        genre = str(answer or "").strip().lower()
        confidence = 1.0
    if genre not in cfg["genre_map"] or genre == GENRE_UNKNOWN:
        return ""
    minimum = float(cfg.get("classify_min_confidence", 0.7) or 0.0)
    if confidence < minimum:
        _logger.info("AI のジャンル判定 %r は確信度 %.2f (下限 %.2f) のため採りません",
                     genre, confidence, minimum)

        return ""

    return genre


# 対応表を見る順。unknown は規則の受け皿であり判定の対象にしない。
# 並びを固定するのは、同じ設定なら必ず同じ判定になるようにするため (辞書順に依存させない)。
def _ordered(genre_map):
    known = [g for g in GENRES if g != GENRE_UNKNOWN and g in genre_map]
    extra = sorted(g for g in genre_map if g not in GENRES)

    return known + extra


# ジャンルの時間割を返す (ver15 resolve1 §4.4)
#
# 章 (chapters) があればゲームの切替ごとに区間を作り、無ければ全長 1 区間。
# 章が全長を覆っていない隙間 (配信断・章の取得漏れ) は VOD 全体のゲームで埋める。
#
# meta        : twitch_source.video_meta の戻り値 (空なら unknown の 1 区間)
# duration_sec: 素材の全長 (meta の length_sec より実測を優先する)
# 戻り値: [{"start","end","genre","game","game_id","decided_by"}] (start 昇順・隙間なし)
def genre_timeline(meta, duration_sec=0.0, settings=None, cfg=None, classify=None):
    cfg = cfg if isinstance(cfg, dict) else config.category_config(settings)
    meta = meta if isinstance(meta, dict) else {}
    duration = float(duration_sec or 0.0) or float(meta.get("length_sec", 0.0) or 0.0)
    if duration <= 0:
        return []

    whole = _span(0.0, duration, meta.get("game"), meta.get("game_id"), cfg, classify)
    if not cfg["enabled"]:
        return []
    chapters = meta.get("chapters") if cfg["use_chapters"] else None
    if not chapters:
        return [whole]

    spans = []
    cursor = 0.0
    for chapter in chapters:
        start = max(min(float(chapter.get("start", 0.0) or 0.0), duration), 0.0)
        end = max(min(float(chapter.get("end", 0.0) or 0.0), duration), 0.0)
        if end <= start:
            continue
        if start - cursor > 1.0:
            # 章の無い隙間は VOD 全体のゲームで埋める (穴を作らない)
            spans.append(dict(whole, start=cursor, end=start))
        spans.append(_span(start, end, chapter.get("game"), chapter.get("game_id"),
                           cfg, classify))
        cursor = max(cursor, end)
    if duration - cursor > 1.0:
        spans.append(dict(whole, start=cursor, end=duration))
    if not spans:
        return [whole]

    spans.sort(key=lambda s: s["start"])
    _logger.info("ジャンルの時間割: %s",
                 " / ".join("{0:.0f}-{1:.0f}s {2}({3})".format(
                     s["start"], s["end"], s["game"] or "(無し)", s["genre"])
                     for s in spans))

    return spans


# 1 区間ぶんの時間割を作る
def _span(start, end, game, game_id, cfg, classify):
    genre, by = genre_of(game, game_id, cfg=cfg, classify=classify)

    return {"start": float(start), "end": float(end), "genre": genre,
            "game": str(game or ""), "game_id": str(game_id or ""),
            "decided_by": by}


# ある時刻のジャンルを返す (時間割の外は既定のジャンル)
def genre_at(timeline, at_sec, default=GENRE_UNKNOWN):
    at = float(at_sec or 0.0)
    for span in timeline or []:
        if span["start"] <= at < span["end"]:
            return span["genre"]
    if timeline:
        # 末尾ちょうど (end と同値) は最後の区間に含める
        last = timeline[-1]
        if at >= last["end"]:
            return last["genre"]

    return default


# 時間割に出てくるジャンルの一覧 (unknown を除く)。D3 を呼ぶかの判断に使う。
def genres_in(timeline):
    seen = []
    for span in timeline or []:
        if span["genre"] not in seen:
            seen.append(span["genre"])

    return seen


# プロジェクトへ残す控えを組む (ver15 resolve1 §3.3)
# 保存に要る欄だけを写す (timeline_builder._trim_vod_source と同じ方針)。
def to_project(meta, timeline):
    meta = meta if isinstance(meta, dict) else {}
    spans = timeline or []
    if not meta.get("game") and not spans:
        return {}
    first = spans[0] if spans else {}

    return {
        "game": str(meta.get("game", "") or first.get("game", "") or ""),
        "game_id": str(meta.get("game_id", "") or first.get("game_id", "") or ""),
        "genre": str(first.get("genre", GENRE_UNKNOWN) or GENRE_UNKNOWN),
        "decided_by": str(first.get("decided_by", BY_DEFAULT) or BY_DEFAULT),
        "spans": [{"start": round(float(s["start"]), 1),
                   "end": round(float(s["end"]), 1),
                   "genre": s["genre"], "game": s["game"]} for s in spans],
    }
