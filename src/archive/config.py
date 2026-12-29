# アーカイブ採点の設定読み出し (ハードコード回避のため setting.json の archive セクションを参照)
# 欠落キーは DEFAULT_SETTINGS 側で補完される前提だが、単体でも安全に既定へフォールバックする。
import os
import re
import shutil
import time

from ..utils import trash
from ..utils.logger import get_logger

_logger = get_logger(__name__)

# 取得物 (twitch-dl が作ったもの) だけに一致させる
# (docs/error/fromUser/resolve.md §6-6)。
#
# 前置き一致 ("vod_" で始まる) にすると、同じフォルダに置かれる
# **保存済みプロジェクト** vod_<id>.archive.json や書き出した
# vod_<id>.archive.fcpxml まで削除対象に入ってしまう。
# 消してよいのは「取り直せるもの」= 取得した動画とチャットだけである。
_SOURCE_NAME_RE = re.compile(r"^(?:vod_\d+\.mp4|chat_\d+\.json)$")

# イントロカードの素の控えのファイル名の末尾
# (<素材フォルダ>/<media_id>_intro.mp4 / docs/error/fromUser/resolve.md §9-7)。
#
# clip_writer (作る側) と vod_retention (自己完結の判定で**除外する**側) の
# 両方が要る。clip_writer は renderer まで引き込むため、軽いここに置く。
INTRO_SOURCE_SUFFIX = "_intro.mp4"


# 書き出し時間の目安を返す (resolve3 R13)
#
# 書き出し対象の尺は top_n x window_sec で固定され、VOD の長さに依存しない。
# 利用者からはセクション数しか見えないため、何分ぶんを書き出すのか分からなかった。
#
# 係数は setting.json に持つ (機械によって 2 倍以上変わるためハードコードしない)。
#   archive.estimate.sec_per_content_sec : 尺 1 秒あたりの秒数 (既定 1.06)
#   archive.estimate.fixed_sec           : 尺に依存しない固定費 (既定 60)
#   archive.estimate.sec_per_clip        : クリップ 1 本あたりの固定費 (既定 8)
# 戻り値: 想定秒数 (0 以上)。係数が壊れていても負にはしない。
def estimate_export_sec(settings, content_sec, clip_count):
    cfg = (settings or {}).get("archive", {}).get("estimate", {})
    if not isinstance(cfg, dict):
        cfg = {}
    per_sec = _coerce_float(cfg.get("sec_per_content_sec"), 1.06)
    fixed = _coerce_float(cfg.get("fixed_sec"), 60.0)
    per_clip = _coerce_float(cfg.get("sec_per_clip"), 8.0)
    total = (max(float(content_sec or 0.0), 0.0) * per_sec
             + fixed
             + max(int(clip_count or 0), 0) * per_clip)
    return max(total, 0.0)


# 値を float へ寄せる (欠落・不正は既定へ / resolve3 R13)
def _coerce_float(value, default):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if number >= 0 else default


# src/settings ディレクトリの絶対パスを返す (work_dir/トークン等の相対解決の基準)。
# settings_window.SETTINGS_DIR と同一だが、PySide 依存を避けるため独立に算出する。
def _settings_dir():
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "settings")


# 方式A の採点設定を1つの辞書に平坦化して返す (scoring.score_window / select_top_events 用)
def method_a_config(settings):
    archive = settings.get("archive", {}) if isinstance(settings, dict) else {}
    scoring = archive.get("scoring", {})
    method_a = scoring.get("method_a", {})
    return {
        "window_sec": int(scoring.get("window_sec", 300)),
        "slide_sec": int(scoring.get("slide_sec", 60)),
        "top_n": int(scoring.get("top_n", 5)),
        "clip_pad_sec": float(scoring.get("clip_pad_sec", 0)),
        "loud_percentile": float(scoring.get("loud_percentile", 0.8)),
        "silence_ratio_threshold": float(scoring.get("silence_ratio_threshold", 0.6)),
        "weights": method_a.get("weights", {"emotion": 0.55, "comment": 0.45}),
        "emotion_points": method_a.get("emotion_points", {"loud": 10, "long_silence": -8}),
        "comment": method_a.get("comment", {"w_point_per_char": 1, "rate_spike_bonus": 10}),
        # コメント未取得時に重みを 0..100 へ正規化する (docs/quality/resolve1.md §2.3 F4)。
        # 従来は comment=0 のまま total = emotion * 0.55 となり満点が 55 点だった。
        "normalize_weights": bool(method_a.get("normalize_weights", True)),
        # 急増ボーナスの有効化と平均コメント数/分は pipeline がコメント取得時に上書きする
        # (未取得なら False/0 のまま = ボーナス無効 = 従来どおり音声のみ採点)。
        "comment_spike": False,
        "avg_comments_per_min": 0.0,
    }


# 覆いの一巡の設定を平坦化して返す (C1-2 / ver18 resolve1 §5.2)
#
# 点の高い順に積むだけでは、黙って走るレース本編のような**静かな本編**が
# 丸ごと落ちる。素材の地図 (AI の採点スイープが同じ応答で返す segments) で
# 「候補が 1 つも立っていない区間」へ 1 本ずつ足す。費用は 0。
# enabled=false で従来と完全に同じ候補になる。
def coverage_config(settings):
    archive = settings.get("archive", {}) if isinstance(settings, dict) else {}
    scoring = archive.get("scoring", {})
    scoring = scoring if isinstance(scoring, dict) else {}
    cover = scoring.get("coverage", {})
    cover = cover if isinstance(cover, dict) else {}
    kinds = [str(kind) for kind in (cover.get("kinds") or []) if str(kind or "")]

    return {
        "enabled": bool(cover.get("enabled", True)),
        # 候補ゼロを見る区間の種類 (地図の kind)。既定は本編 (match) だけ
        "kinds": kinds or ["match"],
        # これより短い区間は見ない (細かい区間に 1 本ずつ足すと枠が尽きる)
        "min_segment_sec": _coerce_float(cover.get("min_segment_sec"), 180.0),
        # 目標尺に対して覆いへ回す割合と、その絶対の上限
        "max_ratio": _coerce_float(cover.get("max_ratio"), 0.3),
        "max_total_sec": _coerce_float(cover.get("max_total_sec"), 1200.0),
    }


# Twitch ログイン認証設定を平坦化して返す (resolve17 §4.3.0 / §4.9)
def auth_config(settings):
    archive = settings.get("archive", {}) if isinstance(settings, dict) else {}
    auth = archive.get("auth", {})
    return {
        "client_id": str(auth.get("client_id", "") or ""),
        "client_secret": str(auth.get("client_secret", "") or ""),
        "redirect_port": int(auth.get("redirect_port", 3737)),
        "owner_only": bool(auth.get("owner_only", True)),
        # 認可を求めるスコープ (ver3 resolve16 §5.7)。ストリームマーカーの取得に
        # user:read:broadcast が要る。既存 setting.json の archive.auth にはこのキーが
        # 無く、入れ子の補完も行われないためコード側の既定が効く (resolve16 §2.6/§3-5)。
        # 空リストにすると従来どおりスコープ無しで認可する (マーカーは使えない)。
        "scopes": [str(s) for s in auth.get("scopes", ["user:read:broadcast"]) if str(s)],
    }


# ストリームマーカーの設定を平坦化して返す (ver3 resolve16 §7)
# マーカー位置の前後を「必ず残すセクション」にするための秒数を持つ。
def marker_config(settings):
    archive = settings.get("archive", {}) if isinstance(settings, dict) else {}
    markers = archive.get("markers", {})
    return {
        "enabled": bool(markers.get("enabled", True)),
        # マーカー位置の前後に必ず含める秒数 (要望: 前後 2 分)
        "before_sec": float(markers.get("before_sec", 120)),
        "after_sec": float(markers.get("after_sec", 120)),
    }


# ---- カテゴリーと「必ず残す区間」(ver15 resolve1 §4 / §5) -----------------
#
# 既定値の出どころは settings_window.DEFAULT_SETTINGS["archive"] 1 か所であり、
# ここの DEFAULT_CATEGORY / DEFAULT_KEEP_RULES は「節が欠けていた」ときの保険として
# 同じ値を持つ (ai/config.py と同じ作法)。食い違いは tests/test_archive_category.py が見る。

# ジャンルの対応表の既定 (ver15 resolve1 §4.2)。
# ゲームは毎月増えるため、**利用者が設定画面から足せる**ことが要件である。
DEFAULT_GENRE_MAP = {
    "fps": {
        "ids": [],
        "names": ["Apex Legends", "VALORANT", "Overwatch 2", "Fortnite",
                  "Destiny 2", "Splatoon 3", "Rainbow Six Siege X",
                  "Tom Clancy's Rainbow Six Siege", "Escape from Tarkov",
                  "Delta Force", "The Finals", "Marvel Rivals", "ARC Raiders"],
        "keywords": ["call of duty", "counter-strike", "counterstrike", "battlefield",
                     "halo", "pubg", "playerunknown", "rainbow six", "titanfall",
                     "team fortress", "doom", "far cry", "borderlands"],
    },
    "race": {
        "ids": ["93798731"],            # F1 25 (実測 / 2026-12-03)
        "names": ["Gran Turismo 7", "iRacing", "Mario Kart 8 Deluxe",
                  "Mario Kart World", "Wreckfest", "BeamNG.drive", "Trackmania",
                  "Rocket League"],
        "keywords": ["f1 2", "f1 manager", "forza", "assetto", "need for speed",
                     "dirt rally", "wrc", "ride ", "gran turismo", "racing",
                     "race ", "rally", "motogp", "le mans"],
    },
    "moba": {
        "ids": [],
        "names": ["League of Legends", "Dota 2", "Heroes of the Storm",
                  "Pokémon UNITE", "Pokemon UNITE", "Smite 2", "Predecessor",
                  "Deadlock"],
        "keywords": ["league of legends", "dota", "honor of kings", "wild rift",
                     "mobile legends"],
    },
    "irl": {
        "ids": [],
        "names": ["Just Chatting", "IRL", "Travel & Outdoors", "ASMR",
                  "Special Events", "Talk Shows & Podcasts", "Music",
                  "Food & Drink", "Pools, Hot Tubs, and Beaches",
                  "Science & Technology", "Sports", "Fitness & Health",
                  "Art", "Makers & Crafting", "Software and Game Development"],
        "keywords": ["chatting", "podcast", "asmr", "travel", "irl", "雑談"],
    },
}

DEFAULT_CATEGORY = {
    "enabled": True,
    # 配信中のゲーム切替 (twitch-dl info の chapters) を区間として扱う
    "use_chapters": True,
    # 判定できなかったときのジャンル。**推測で寄せない**
    "default_genre": "unknown",
    # 未知のゲーム名を AI (役割 classify) へ 1 回だけ聞く (ver15 resolve1 §4.3)。
    # 既定 false。カテゴリーの誤判定は「残す区間の規則が丸ごと変わる」ため、
    # 黙って推測させない (§6.3 の映像イベント検出とは別の鍵)。
    "classify_with_ai": False,
    "classify_min_confidence": 0.7,
    "genre_map": DEFAULT_GENRE_MAP,
}

# ジャンル別の「必ず残す区間」の既定 (ver15 resolve1 §5.1 / 利用者の指示 2026-12-03)。
#   events.<kind> = [前の秒, 後の秒]
#   点イベント (キル・デス・クラッシュ・スタート・ゴール・危ない) は**一律 10 秒**。
#   リアクションと交戦は前後 60 秒 (要望「前後 1 分」「周辺 2 分」)。
# guide.<kind> は AI へ渡す出来事の説明 (ver15 resolve1 §6.3.3)。
# ゲームによって「危ない」の意味が違うため、利用者が直せる所に置く。
_POINT_PAD = [10, 10]
_SPAN_PAD = [60, 60]

DEFAULT_KEEP_RULES = {
    "enabled": True,
    # どの実行で保護するか (ver15 resolve1 §7.0 / 利用者の指示)。
    #   "ai_scan" … AI の採点が走った実行だけ (既定)。機械式採点のみの実行は従来と同一
    #   "all"     … 経路 B・ローカル動画でも保護する
    #   "off"     … 保護しない (切り戻し用)
    "apply_to": "ai_scan",
    # **保護区間へ無音カットを掛けない** (要望の中心 / §7.2)
    "protect_silence_cut": True,
    # 素材尺に対する保護の上限。超えたら点の低いイベントから落とす (§5.3)
    "max_protect_ratio": 0.35,
    # イベント 1 件から作る区間の上限。繋いだ結果には掛けない (§5.1.1)
    "max_protect_sec": 180,
    # この隙間以内の保護区間は 1 つへ繋ぐ (重なりは隙間に関係なく繋ぐ)
    "merge_gap_sec": 5.0,
    # 繋いだ結果が大きすぎるときに**警告だけ**出すしきい値
    # (docs/error/20261204/resolve.md R4)。落としはしない。
    # 2026-12-04 の Just Chatting では 1 本が 711.0s = 素材の 34.9% になり、
    # そこへ 2 シーンが掛かって同じクリップが 2 本並んだ。
    "warn_ratio": 0.25,
    "warn_sec": 300,
    # 保護区間から候補を作るときの形 (C2 / ver18 resolve1 §6)。
    # 2026-12-05 は保護 3449.0s がそのまま候補になり、文字起こしの 35 分を食って
    # 編集者には 3% しか使われなかった。**保護のレンジは変えず**、候補として
    # 差し出すのは中の山の芯 (既定 300s まで) だけにする。
    "candidate_from_events": True,
    "candidate_max_sec": 300,
    # 指示の区間 (fixed) の中では保護を作らない (ver17 resolve1 §5.1)。
    # false にすると従来どおり fixed の中にも保護が湧く (切り戻し用)。
    "exclude_fixed": True,
    # 保護しない種類 / 保護する種類だけ (ver16 resolve1 §5.3)。
    # 利用者の指示 (「リアクションは残さなくていい」) を**実行用のコピーの上で**
    # 効かせるための入口である。ふだんは空で、ジャンル規則をそのまま使う。
    # only_kinds が空でなければ、そこに無い種類は保護しない (drop_kinds より強い)。
    "drop_kinds": [],
    "only_kinds": [],
    # 音のリアクション検出 (D1 / §6.1)。AI を使わずに常に効く
    "reaction": {
        "enabled": True,
        "rise_db": 6.0,          # 直近の中央値からの立ち上がり
        "baseline_sec": 60,      # 中央値を取る窓
        "min_sec": 1.0,          # 立ち上がりが続く最小秒
        "cooldown_sec": 10,      # これ以内の再立ち上がりは同一イベントへ畳む
        "max_events": 60,        # 1 本あたりの上限 (点の高い順に残す)
    },
    # コメントの急増 (D2 / §6.2)。単独では保護せず D1 と重なったときに加点する
    "comment_spike": {
        "enabled": True,
        "window_sec": 10,
        "ratio": 3.0,            # 平均件数/分の何倍で急増とみなすか
        "min_count": 5,          # 窓内の最低件数
        "bonus": 15,             # D1 と重なったときの加点
    },
    "fps": {
        "events": {"kill": _POINT_PAD, "death": _POINT_PAD, "reaction": _SPAN_PAD},
        "guide": {
            "kill": "配信者が敵を倒した (キルログ・撃破表示・敵が倒れる)",
            "death": "配信者が倒された (死亡表示・リスポーン画面・観戦画面へ変わる)",
        },
    },
    "race": {
        "events": {"start": _POINT_PAD, "goal": _POINT_PAD, "crash": _POINT_PAD,
                   "danger": _POINT_PAD, "reaction": _SPAN_PAD},
        "guide": {
            "start": "レースのスタート (カウントダウン・シグナル・一斉に発進する)",
            "goal": "レースのゴール (チェッカーフラッグ・順位の確定・リプレイへ変わる)",
            "crash": "自車が壁や他車へ衝突して走行が止まる / 大きく姿勢を崩す",
            "danger": "接触しかけ・コースアウトしかけ・スピン後の復帰",
        },
    },
    "moba": {
        "events": {"kill": _POINT_PAD, "death": _POINT_PAD, "fight": _SPAN_PAD,
                   "reaction": _SPAN_PAD},
        "guide": {
            "kill": "配信者が敵チャンピオンを倒した (キル表示・敵が倒れる)",
            "death": "配信者が倒された (死亡表示・リスポーン待ちの画面)",
            "fight": "画面上で敵と交戦している (スキルの撃ち合い・集団戦)",
        },
    },
    # 雑談系は映像から拾う出来事が無い。音のリアクションだけで守る
    "irl": {"events": {"reaction": _SPAN_PAD}, "guide": {}},
    # ジャンル不明でも音の山は守る (保険)
    "unknown": {"events": {"reaction": _SPAN_PAD}, "guide": {}},
}

# 適用の条件 (keep_rules.apply_to)
APPLY_AI_SCAN = "ai_scan"
APPLY_ALL = "all"
APPLY_OFF = "off"
_APPLY_MODES = (APPLY_AI_SCAN, APPLY_ALL, APPLY_OFF)


# カテゴリー設定を平坦化して返す (ver15 resolve1 §4.2)
# 入れ子の欠落は DEFAULT_SETTINGS 側では補完されないため、ここで既定へ落とす。
def category_config(settings):
    archive = settings.get("archive", {}) if isinstance(settings, dict) else {}
    cat = archive.get("category", {})
    cat = cat if isinstance(cat, dict) else {}
    genre_map = cat.get("genre_map")
    if not isinstance(genre_map, dict) or not genre_map:
        genre_map = DEFAULT_GENRE_MAP
    return {
        "enabled": bool(cat.get("enabled", DEFAULT_CATEGORY["enabled"])),
        "use_chapters": bool(cat.get("use_chapters", DEFAULT_CATEGORY["use_chapters"])),
        "default_genre": str(cat.get("default_genre",
                                     DEFAULT_CATEGORY["default_genre"]) or "unknown"),
        "classify_with_ai": bool(cat.get("classify_with_ai", False)),
        "classify_min_confidence": _coerce_float(
            cat.get("classify_min_confidence"), 0.7),
        "genre_map": {str(k): (v if isinstance(v, dict) else {})
                      for k, v in genre_map.items()},
    }


# 「必ず残す区間」の設定を平坦化して返す (ver15 resolve1 §5 / §7.0)
# ジャンル別の節 (fps / race / …) は既定の節へ浅くマージする
# (古い setting.json に節が無くても意図した既定で動く)。
def keep_rules_config(settings):
    archive = settings.get("archive", {}) if isinstance(settings, dict) else {}
    rules = archive.get("keep_rules", {})
    rules = rules if isinstance(rules, dict) else {}
    apply_to = str(rules.get("apply_to", APPLY_AI_SCAN) or "").strip().lower()
    out = {
        "enabled": bool(rules.get("enabled", True)),
        "apply_to": apply_to if apply_to in _APPLY_MODES else APPLY_AI_SCAN,
        "protect_silence_cut": bool(rules.get("protect_silence_cut", True)),
        "max_protect_ratio": _coerce_float(rules.get("max_protect_ratio"), 0.35),
        "max_protect_sec": _coerce_float(rules.get("max_protect_sec"), 180.0),
        "merge_gap_sec": _coerce_float(rules.get("merge_gap_sec"), 5.0),
        # 指示の区間の中では保護を作らない (ver17 resolve1 §5.1)
        "exclude_fixed": bool(rules.get("exclude_fixed", True)),
        # 大きすぎる保護区間の警告 (R4 / 落とさない)
        "warn_ratio": _coerce_float(rules.get("warn_ratio"), 0.25),
        "warn_sec": _coerce_float(rules.get("warn_sec"), 300.0),
        # 保護区間から候補を作るときの形 (C2 / ver18 resolve1 §6)。
        # **保護のレンジは 1 秒も変えない。** 変えるのは「機械が候補として
        # 差し出す形」だけで、長い保護は中の山の芯だけを候補にする。
        # false = 従来どおり丸ごと 1 件を候補にする。
        "candidate_from_events": bool(rules.get("candidate_from_events", True)),
        "candidate_max_sec": _coerce_float(rules.get("candidate_max_sec"), 300.0),
        # 種類の絞り込み (ver16 resolve1 §5.3)
        "drop_kinds": _kind_list(rules.get("drop_kinds")),
        "only_kinds": _kind_list(rules.get("only_kinds")),
        "reaction": _sub_config(rules.get("reaction"),
                                DEFAULT_KEEP_RULES["reaction"]),
        "comment_spike": _sub_config(rules.get("comment_spike"),
                                     DEFAULT_KEEP_RULES["comment_spike"]),
    }
    for genre in ("fps", "race", "moba", "irl", "unknown"):
        out[genre] = _genre_rules(rules.get(genre), DEFAULT_KEEP_RULES[genre])
    # 既定に無いジャンルを利用者が足した場合もそのまま通す
    for name, value in rules.items():
        if name not in out and isinstance(value, dict) and "events" in value:
            out[name] = _genre_rules(value, {"events": {}, "guide": {}})

    return out


# 保護を行う実行か (ver15 resolve1 §7.0)
# ai_scanned = AI の採点スイープが走ったか (archive/pipeline は scan の有無で判断する)。
def keep_rules_active(cfg, ai_scanned):
    if not cfg.get("enabled", True) or cfg.get("apply_to") == APPLY_OFF:
        return False
    if cfg.get("apply_to") == APPLY_ALL:
        return True

    return bool(ai_scanned)


# ジャンル 1 件ぶんの規則 ([前の秒, 後の秒] の対と説明文) を整える
def _genre_rules(value, default):
    value = value if isinstance(value, dict) else {}
    events = {}
    source = value.get("events")
    source = source if isinstance(source, dict) else {}
    for kind, pad in (default.get("events") or {}).items():
        events[kind] = _pad(source.get(kind), pad)
    for kind, pad in source.items():
        if kind not in events:
            events[kind] = _pad(pad, [0, 0])
    guide = value.get("guide")
    guide = guide if isinstance(guide, dict) else {}
    merged = dict(default.get("guide") or {})
    merged.update({str(k): str(v) for k, v in guide.items()})

    return {"events": events, "guide": merged}


# 種類の一覧を整える (文字列だけ、空は落とす)
def _kind_list(value):
    if not isinstance(value, (list, tuple)):
        return []

    return [str(item).strip() for item in value if str(item).strip()]


# [前の秒, 後の秒] を整える。壊れていれば既定へ落とす (負値は 0)
def _pad(value, default):
    pair = value if isinstance(value, (list, tuple)) and len(value) >= 2 else default
    try:
        before = max(float(pair[0]), 0.0)
        after = max(float(pair[1]), 0.0)
    except (TypeError, ValueError, IndexError):
        before, after = float(default[0]), float(default[1])

    return [before, after]


# 入れ子の節を既定で埋める (数値は型を既定へ寄せる)
def _sub_config(value, default):
    value = value if isinstance(value, dict) else {}
    out = {}
    for key, fallback in default.items():
        if isinstance(fallback, bool):
            out[key] = bool(value.get(key, fallback))
        elif isinstance(fallback, (int, float)):
            out[key] = _coerce_float(value.get(key), float(fallback))
        else:
            out[key] = value.get(key, fallback)

    return out


# 取得(download)設定を平坦化して返す (resolve17 §4.3 / §4.9)
def download_config(settings):
    archive = settings.get("archive", {}) if isinstance(settings, dict) else {}
    dl = archive.get("download", {})
    return {
        "downloader": str(dl.get("downloader", "local") or "local"),
        "twitch_dl_path": str(dl.get("twitch_dl_path", "twitch-dl") or "twitch-dl"),
        "vod_format": str(dl.get("vod_format", "source") or "source"),
        # 希望画質が無い VOD で利用できる最高画質へ自動で落とす (error 20260810)。
        # false にすると従来どおり希望画質のまま実行し、無ければ失敗する。
        "vod_quality_fallback": bool(dl.get("vod_quality_fallback", True)),
        "chat_source": str(dl.get("chat_source", "twitch-dl") or "twitch-dl"),
        "work_dir": str(dl.get("work_dir", "archive_work") or "archive_work"),
        # 直前の置き場 (ver17 resolve §2.2)。中身を移さずに置き場だけ変えたとき、
        # 旧フォルダを見失わないために覚える (トークンの引き継ぎと旧データの回収に使う)。
        "work_dir_previous": str(dl.get("work_dir_previous", "") or ""),
        # 取得物の保持日数 / 失敗時の断片キャッシュの扱い
        # (docs/error/fromUser/resolve.md §6-3・§6-6)
        "keep_source_days": _coerce_int(dl.get("keep_source_days", 0), 0),
        "keep_cache_on_error": bool(dl.get("keep_cache_on_error", False)),
        # 元 VOD を残し続けるか (false = 自己完結したら捨てる / resolve.md §6-6)
        "keep_vod": bool(dl.get("keep_vod", False)),
    }


# 設定値を int へ直す (不正値は既定へ倒す)。負値は 0 (= 無期限/無効) とみなす。
def _coerce_int(value, default):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if number > 0 else 0


# 取得物の作業ディレクトリを絶対パスで解決し、無ければ作成して返す。
# 相対指定は src/settings 基準 (resolve_fonts_dir と同方針・ハードコード回避)。
def resolve_work_dir(settings):
    work_dir = download_config(settings)["work_dir"]
    if not os.path.isabs(work_dir):
        work_dir = os.path.join(work_base_dir(), work_dir)
    os.makedirs(work_dir, exist_ok=True)
    _migrate_token(work_dir, settings)
    return work_dir


# 相対指定の work_dir を解決する基準フォルダ (docs/error/fromUser/resolve.md §6-6-6)
#
# 従来は src/settings 基準 = **インストールフォルダ配下**だった。
# 取得物は 1 本 10〜25 GB になるため、アプリの置き場が数十 GB 膨らみ、
# しかもシステムドライブ固定で利用者には見えなかった (2026-10-22 の報告)。
# 利用者データの置き場である %LOCALAPPDATA%\Stretheus 配下へ移す。
def work_base_dir():
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(base, "Stretheus")


# 旧版 (v1.5.8 以前) が使っていた作業フォルダ。
# インストールフォルダ配下のため、**アプリ名変更前の AutoEdit 配下**にもあり得る
# (AppId 据え置きで上書き更新した利用者は …\Programs\AutoEdit\ のまま / §8-1)。
# ここは常に「この実行中のアプリ自身の」場所として解決すれば足りる。
#
# ver17: 絶対指定でもこの場所を返す (resolve §6)。
# 従来は「絶対指定 = 自分で決めている上級者」として "" を返していたが、
# 設定画面から置き場を変えられるようになると**全員が絶対指定になる**ため、
# その前提では旧版の置き土産を誰も回収できなくなる。
# 返すのは常にこの実行中のアプリ自身の場所であり、設定値には依存しない。
def legacy_work_dir(settings):
    work_dir = download_config(settings)["work_dir"]
    name = work_dir if not os.path.isabs(work_dir) else "archive_work"
    return os.path.join(_settings_dir(), name)


# Twitch のログイン情報だけは新しい置き場へ引き継ぐ (§6-6-6 / ver17 resolve §6)。
#
# トークンは作業フォルダ配下に置いているため、置き場を変えると**ログアウトしてしまう**。
# 取得物 (GB 級) は移さないが、これだけは小さく、移さないと利用者が困る。
#
# 探す順は ① 直前の置き場 (work_dir_previous) → ② 旧版の置き場 (legacy_work_dir)。
# ①があるのは「設定画面で置き場を変えたが中身は移さなかった」場合で、
# **置き場を変えてもログアウトしない**ことがここの目的である。
def _migrate_token(new_work_dir, settings):
    new_token = os.path.join(new_work_dir, "twitch_token.json")
    if os.path.exists(new_token):
        return
    for old_dir in (download_config(settings)["work_dir_previous"],
                    legacy_work_dir(settings)):
        old_token = os.path.join(old_dir, "twitch_token.json") if old_dir else ""
        if not old_token or not os.path.isfile(old_token):
            continue
        try:
            shutil.copy2(old_token, new_token)
        except OSError as e:
            _logger.warning("Twitch のログイン情報を引き継げませんでした: %s", e)
            return
        _logger.info("Twitch のログイン情報を新しい作業フォルダへ引き継ぎました")
        return


# Twitch トークンの保存先 (ローカル限定・機微情報。resolve17 §4.3.0/§7)。
# 作業ディレクトリ配下に置く (書込可能・アンインストールで消える運用)。
def twitch_token_path(settings):
    return os.path.join(resolve_work_dir(settings), "twitch_token.json")


# 作業ディレクトリに溜まった取得物の合計サイズ (バイト) と件数を返す
# (docs/error/fromUser/resolve.md §6-6)。
# 戻り値: {"bytes": int, "files": int, "paths": [パス…]}
# 画面へ「今いくら使っているか」を出すために使う。測れないものは数えない。
def source_usage(settings):
    return source_usage_in(resolve_work_dir(settings))


# 指定フォルダに在る取得物の合計サイズと件数を返す (ver17 resolve §3.1)。
#
# source_usage は「いま有効な置き場」を見る (= 無ければ作る) が、設定画面では
# **まだ有効になっていない置き場**も測りたい。副作用の無いこちらを使う。
# フォルダが無い・読めないときは 0 件として返す (画面を止めない)。
def source_usage_in(work_dir):
    total, paths = 0, []
    try:
        names = sorted(os.listdir(work_dir))
    except OSError:
        return {"bytes": 0, "files": 0, "paths": []}
    for name in names:
        if not _SOURCE_NAME_RE.match(name):
            continue
        path = os.path.join(work_dir, name)
        if not os.path.isfile(path):
            continue
        try:
            total += os.path.getsize(path)
        except OSError:
            continue
        paths.append(path)
    return {"bytes": total, "files": len(paths), "paths": paths}


# 保持日数を過ぎた取得物を**ゴミ箱へ送る** (docs/error/fromUser/resolve.md §6-6)。
#
# keep_source_days=0 (既定) のときは何もしない。
# パイプラインの最後ではなくアーカイブ画面を開いたときに呼ぶ:
# 「続きから」で同じ VOD を使い直す運用があるため、直後に消してはいけない。
#
# 完全削除ではなくゴミ箱を使う。利用者が時間をかけて取得した素材であり、
# 自動で消す以上は取り戻せなければならない (実装中に開発端末で 45 GB を
# os.remove で消してしまい、復旧できなかった事故による)。
# ゴミ箱が使えない環境では**何もしない**。黙って完全削除はしない (utils/trash.py と同方針)。
# 戻り値: 回収したバイト数。失敗しても例外は外へ出さない (画面を止めない)。
def sweep_old_sources(settings, now=None):
    days = download_config(settings)["keep_source_days"]
    if days <= 0:
        return 0
    if not trash.is_available():
        _logger.info("ゴミ箱を使えないため取得物の自動削除は行いません")
        return 0

    deadline = (now if now is not None else time.time()) - days * 86400
    targets, sizes = [], {}
    for path in source_usage(settings)["paths"]:
        try:
            if os.path.getmtime(path) >= deadline:
                continue
            sizes[path] = os.path.getsize(path)
        except OSError:
            continue
        targets.append(path)
    if not targets:
        return 0

    result = trash.send_to_trash(targets)
    freed = sum(sizes.get(path, 0) for path in result["trashed"])
    for path in result["trashed"]:
        _logger.info("保持日数を過ぎた取得物をゴミ箱へ送りました: %s",
                     os.path.basename(path))
    for item in result["failed"]:
        _logger.warning("取得物をゴミ箱へ送れませんでした: %s (%s)",
                        item["path"], item["reason"])
    if freed:
        _logger.info("取得物の掃除で %.1f GB を回収しました", freed / (1024 ** 3))
    return freed


# クリップ処理 (clip_pipeline) の設定を平坦化して返す
def clip_pipeline_config(settings):
    archive = settings.get("archive", {}) if isinstance(settings, dict) else {}
    pipe = archive.get("clip_pipeline", {})
    return {
        "silence_cut": bool(pipe.get("silence_cut", True)),
        "subtitle_review": bool(pipe.get("subtitle_review", True)),
        "volume_dialog": bool(pipe.get("volume_dialog", False)),
        # true=Timeline 編集画面 / false=従来の一括結果画面 (ver3 resolve5 §7)
        "timeline_review": bool(pipe.get("timeline_review", True)),
        # カット閾値をどの範囲で決めるか (docs/quality/resolve1.md §2.3 F7)
        #   "per_clip" : クリップごとに測り直す (従来)。クリップ間で揃わない
        #   "vod"      : VOD 全体で 1 回測り、全クリップへ同じ閾値を使う
        #   "saved"    : volume_analysis.last_cut_db を固定で使う
        "cut_db_scope": str(pipe.get("cut_db_scope", "per_clip") or "per_clip"),
        # ラウドネス正規化をどの範囲で行うか (§4.3 F9)
        #   "per_clip" : クリップごとに -14 LUFS へ揃える (従来)。山場が潰れる
        #   "vod"      : VOD 全体で 1 回測ったゲインを全クリップへ適用する
        "loudness_scope": str(pipe.get("loudness_scope", "per_clip") or "per_clip"),
    }


# アーカイブのレビューを Timeline 編集画面で行うか (ver3 resolve5)
# timeline.enabled=false のときは Timeline 自体が無効なため従来画面を使う。
def use_timeline_review(settings):
    if not (settings or {}).get("timeline", {}).get("enabled", True):
        return False
    return clip_pipeline_config(settings)["timeline_review"]


# セクション追加の設定を平坦化して返す (ver3 resolve13 §5.2)
# 編集画面から元動画の区間を指定してセクションを足す機能。既定は有効。
def section_add_config(settings):
    archive = settings.get("archive", {}) if isinstance(settings, dict) else {}
    add = archive.get("section_add", {})
    scoring = archive.get("scoring", {})
    return {
        "enabled": bool(add.get("enabled", True)),
        # 追加ダイアログの既定尺。採点の窓幅へ揃える (別々に持つと意味が割れる)
        "default_length_sec": float(add.get("default_length_sec",
                                            scoring.get("window_sec", 180)) or 180),
        "min_length_sec": float(add.get("min_length_sec", 1.0) or 1.0),
        # 重なり時に 1 つへ統合するか (false = 別セクションとして並べる / 切り戻し用)
        "merge_on_overlap": bool(add.get("merge_on_overlap", True)),
        # マージ方式 "delta"=差分だけ用意 (既定 / §3-4 案B)。
        # "rebuild" (和集合の作り直し) は未実装のため delta へ寄せる (§7)。
        "merge_mode": "delta",
        # 何を「使用中」とみなすか (ver5 resolve6 §3.4)
        #   "used"     = Timeline に実際に載っている区間だけ (既定)
        #   "declared" = セクションが宣言した区間 (従来の挙動 / 切り戻し用)
        # 宣言区間は作成時のもので、無音カットや利用者の削除では更新されない。
        # "declared" のままだと、もう Timeline に無い区間まで塞いでしまう。
        "occupied_by": ("declared"
                        if str(add.get("occupied_by", "")).strip() == "declared"
                        else "used"),
        # 使用中の区間どうしの隙間がこの秒数以内なら 1 つに繋ぐ。
        # 無音カットが空ける細かい穴で、追加区間が刻まれすぎるのを防ぐ。
        "used_gap_merge_sec": max(float(add.get("used_gap_merge_sec", 10.0) or 0.0), 0.0),
        # 1 回の追加で用意する区間の上限。超える指定は理由を出して断る。
        "max_ranges": max(int(add.get("max_ranges", 20) or 20), 1),
        # 元 VOD を手放したあとの「区間だけ取り直し」(ver9 resolve5 §4.8)
        "refetch": _section_refetch_config(add.get("refetch", {})),
    }


# セクション追加で元 VOD が無いときに、必要な区間だけ取り直す設定 (ver9 resolve5 §4.8)
# 元 VOD は既定 (keep_vod=false) で自己完結後にゴミ箱へ送るため、
# これが無効だと「後から区間を足す」機能そのものが使えなくなる。
def _section_refetch_config(refetch):
    refetch = refetch if isinstance(refetch, dict) else {}
    return {
        "enabled": bool(refetch.get("enabled", True)),
        # 取得範囲へ足す余裕 (秒)。取得はセグメント単位 (約 12 秒) のため実質は保険だが、
        # イントロカードの素 (クリップ開始の intro_card.buffer_sec 秒手前) も要るため
        # 実効値は buffer_sec と比べて大きいほうを使う (resolve5 §5.3)。
        "pad_sec": max(float(refetch.get("pad_sec", 3.0) or 0.0), 0.0),
        # 1 分あたりに見込む取得量 (MB)。空き容量の確認にだけ使う。
        # 実測は 1080p で約 17MB/分 (resolve5 §2.6) のため既定は余裕を見た値。
        "min_free_mb_per_min": max(
            float(refetch.get("min_free_mb_per_min", 60.0) or 0.0), 0.0),
        # 記録された画質が使えないとき、別の画質へ落として取得してよいか。
        # 既定 false = 落とさない。画質が変わると既存素材と寸法が割れるため、
        # 黙って通さず呼び出し側で確認を取る (resolve5 §5.4)。
        "allow_quality_fallback": bool(refetch.get("allow_quality_fallback", False)),
        # 取得したセグメントの連結方法 (error 20261118 §9 R7)。
        # "auto" = 形式で判断 (.ts は concat デマルチプレクサ / fMP4 は取得分
        # プレイリスト経由)。Twitch 側の仕様が変わったときに再ビルド無しで
        # 退避できるよう "concat" / "playlist" での固定も受ける。
        "segment_join": _join_method(refetch.get("segment_join", "auto")),
    }


# セグメントの連結方法を正規化する。未知の値は "auto" へ丸める
# (設定の打ち間違いで取得そのものが止まらないようにする)。
def _join_method(value):
    name = str(value or "auto").strip().lower()
    return name if name in ("auto", "concat", "playlist") else "auto"


# 切り抜き出力ファイル名の接頭辞を返す (既定 "archive")
def clip_prefix(settings):
    archive = settings.get("archive", {}) if isinstance(settings, dict) else {}
    return str(archive.get("output", {}).get("clip_prefix", "archive")) or "archive"


# テーマ・イントロカードの設定を平坦化して返す (resolve19 §5)
# 欠落キーは DEFAULT_SETTINGS 側で補完される前提だが、単体でも安全に既定へフォールバックする。
def intro_card_config(settings):
    archive = settings.get("archive", {}) if isinstance(settings, dict) else {}
    card = archive.get("intro_card", {})
    return {
        "enabled": bool(card.get("enabled", True)),
        "buffer_sec": float(card.get("buffer_sec", 1.5)),
        # 本編に掛けた正規化ゲインをイントロへも適用する (F8)
        "match_body_level": bool(card.get("match_body_level", True)),
        "blur_sigma": float(card.get("blur_sigma", 18)),
        "margin_top_px": int(card.get("margin_top_px", 300)),
        "margin_bottom_px": int(card.get("margin_bottom_px", 300)),
        "box_color": str(card.get("box_color", "black")) or "black",
        "box_opacity": float(card.get("box_opacity", 1.0)),
        "title_font_family": str(card.get("title_font_family", "") or ""),
        "title_font_size": int(card.get("title_font_size", 112)),
        "title_color": str(card.get("title_color", "#FFFFFF")) or "#FFFFFF",
        "tag_font_family": str(card.get("tag_font_family", "") or ""),
        "tag_font_size": int(card.get("tag_font_size", 40)),
        "tag_color": str(card.get("tag_color", "#FFFFFF")) or "#FFFFFF",
        "tag_bg_opacity": float(card.get("tag_bg_opacity", 0.45)),
        "tag_margin_l": int(card.get("tag_margin_l", 40)),
        "tag_margin_v": int(card.get("tag_margin_v", 30)),
        "mute_intro": bool(card.get("mute_intro", False)),
    }
