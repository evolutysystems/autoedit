# ai セクションの読み出し (docs/AiEditor/resolve1.md §16 / R14-a)
#
# setting.json の _merge_with_defaults はセクション単位の浅いマージであり、
# 入れ子の欠落キーを補完しない。そのため **入れ子の既定への落とし込みはここで行う**
# (既存の archive/config.py と同じ作法)。
#
# 既定値の出どころは settings_window.DEFAULT_SETTINGS["ai"] 1 か所であり、
# ここの DEFAULT_AI は「settings を渡されなかった / セクションが欠けた」ときの保険として
# 同じ値を持つ。両者が食い違っていないことは tests/test_ai_config.py が見る。
#
# 鍵はここには無い。Anthropic の API キーはサーバー (StretheusAPI) だけが持つ (§6.1)。
import copy

from ..utils.logger import get_logger

_logger = get_logger(__name__)

# 役割 (サーバーへ送る role の素)。
ROLE_SCENE_EVAL = "scene_eval"
# 採点スイープ (docs/AiEditor/resolve2.md §3.1)
ROLE_SCENE_SCAN = "scene_scan"
ROLE_PLAN = "plan"
ROLE_REVIEW = "review"
ROLE_PROFILE = "profile"
ROLE_CLASSIFY = "classify"
# 映像イベント検出 (ver15 resolve1 §6.3)
ROLE_EVENT_SCAN = "event_scan"
# 利用者が実行前に入力した指示の判定 (ver16 resolve1 §4.2)
ROLE_REQUEST = "request"

# 設定上のモデルキー。役割と 1 対 1 ではない
# (review_critic は役割 review のまま、より強いモデルを希望する)。
MODEL_KEY_REVIEW_CRITIC = "review_critic"

# 許可する effort。これ以外はサーバーが役割の既定へ落とす (§6.3)。
_EFFORTS = ("low", "medium", "high")

DEFAULT_AI = {
    "enabled": False,
    "direct_mode": False,
    "endpoint": {
        "complete": "/api/ai/complete",
        "count": "/api/ai/count",
        "config": "/api/ai/config",
        "jobs": "/api/ai/jobs",
    },
    "models": {
        "scene_scan": "claude-sonnet-5-5",
        "scene_eval": "claude-sonnet-5-5",
        "plan": "claude-opus-5-5",
        "review": "claude-sonnet-5-5",
        "review_critic": "claude-opus-5-5",
        "profile": "claude-sonnet-5-5",
        "classify": "claude-haiku-5-5",
        "event_scan": "claude-sonnet-5-5",
        "request": "claude-sonnet-5-5",
    },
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
    "jobs": {"wait_sec": 900, "poll_min_ms": 1000},
    "consent": {"accepted_version": 0},
    "privacy": {"include_comment_user": False, "include_transcript": True},
    "candidates": {
        "top_n": 30, "allow_overlap": False, "min_score": 0,
        "window_sec": 0, "transcribe_pad_sec": 15.0,
    },
    "transcribe": {"speaker_filter": True, "reuse_existing": True},
    "sweep": {"enabled": False, "chunk_sec": 600},
    "scene_eval": {
        # 候補の再採点 (②')。2026-11-26 に利用者の指示で流れへ戻した
        # (docs/AiEditor/resolve3.md §0-4)。文字起こしを読んで候補を選ぶ工程であり、
        # 候補セクションが決まったあとに走る。
        # 一度切った経緯 (sceneScan と役割が重なる) は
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
        "targets": ["youtube_long", "youtube_shorts", "tiktok"],
        # min_sec / max_sec は**出力尺** (無音カット後の完成尺) である
        # (docs/AiEditor/resolve3.md §9)。素材尺への換算は source_sec が行う。
        # youtube_long の 840 = 14 分は利用者の指示 (2026-11-26)。
        "youtube_long": {"min_sec": 840, "max_sec": 1200, "max_scenes": 12},
        "youtube_shorts": {"min_sec": 15, "max_sec": 60, "max_scenes": 5},
        "tiktok": {"min_sec": 15, "max_sec": 60, "max_scenes": 5},
        "subtitle_mode": "key",
        # AI のテロップを既存の Timeline へ置くときの決まり
        # (docs/error/20261125c/resolve.md §1.4)
        "subtitle": {
            # 既存テロップを再利用する最低の重なり比 (AI の枠と既存の枠の両方で見る)
            "reuse_min_ratio": 0.6,
            # 無音カットで割れた片を 1 つの枠として繋ぐときの隙間の許容差 (秒)
            "piece_gap_tolerance_sec": 0.05,
            # これより短い枠へは置かない (秒)
            "min_display_sec": 0.4,
            # 1 秒あたりの文字数の上限。超えたら読めないので置かない
            "max_chars_per_sec": 20,
        },
        "variants": 1,
        "allow_reuse_scene": True,
        # 保護区間を覆う側へシーンを広げるか (V16)。
        # **既定 false** = 広げない (docs/error/20261204/resolve.md R1)。
        # true で ver15 までの挙動へ戻る。
        "cover_protect": False,
        # 同じ区間になったシーンの畳み込み (V17 / 同 R2)。
        # min_sec は「離れた位置の同一シーンを畳む尺の下限」。
        # これより短い同一シーンは**意図的な使い回し**として残す。
        "dedupe": {"enabled": True, "min_sec": 120, "eps_sec": 0.05,
                   "overlap_ratio": 0.5},
        # シーン単位の「無音カットしない」(A1 / ver18 resolve1 §2)。
        # 利用者が「カットせず残して」と言った場面を構成が印として返し、
        # 保護区間 (keeps) へ合流させて silence_cutter まで運ぶ。
        "no_cut": {
            # false = 従来どおり (印を無視する)
            "enabled": True,
            # false = 指示 (fixed) 由来だけを no_cut にする (§2.3 の ②を止める)
            "by_plan": True,
            # 総量の上限 (V18)。0 = その出力先の max_sec を上限に使う
            "max_total_sec": 0,
        },
        # 完成尺の下限に届かないとき機械が候補から埋める (C3-2 / ver18 §7.2)。
        # false = レビューの指摘だけ (ver17 の挙動)
        "fill_min_sec": True,
    },
    "sounds": {"enabled": True, "presets": {}},
    "review": {
        # レビューは利用者の要望で有効 (docs/error/20261125c/resolve.md §2.6)
                "enabled": True,
        "roles": {"director": True, "critic": True, "viewer": True,
                  "platform": True, "qa": False},
        "max_rounds": 2, "max_issues_per_round": 5, "min_severity": "major",
    },
    "vision": {
        "enabled": True, "frames_per_scene": 1, "max_frames": 12,
        "max_edge_px": 768, "points": ["peak", "head"],
    },
    # 採点のスイープ (docs/AiEditor/resolve2.md §11)。P1 ではフレーム抽出だけを使う。
    "scan": {
        "enabled": True, "frame_interval_sec": 30, "frame_edge_px": 512,
        "max_frames": 400, "fast_decode": True,
        "chunk_sec": 480, "images_per_request": 16, "max_calls": 16,
        "min_moment_sec": 15, "max_moment_sec": 120, "max_title_chars": 30,
        # 採点モード (docs/AiEditor/resolve3.md §3.5)。
        #   ai_only … 窓の total を AI の点だけで置き換える (利用者の指示 2026-11-26)
        #   blend   … 方式 A と AI の点を ai_weight で混ぜる (resolve2.md §6.1)
        #   machine … 方式 A のまま (従来の挙動)
        # **どのモードでも方式 A の採点は走る。** 設定で呼び分けるだけで消さない。
        "scoring_mode": "ai_only",
        # ai_only を使うのに必要な山の件数 (C1-1 / ver18 resolve1 §5.1)。
        # これを下回る実行では blend へ縮退させ、機械の点を捨てない
        # (12-05 は 3 時間で山 2 件、12-07 は 2 時間半で山 1 件だった)。
        # 0 = 縮退しない (ver17 と同じ挙動)。
        "min_moments_for_ai_only": 3,
        # blend のときに採点へ混ぜる比率。0 なら従来どおり混ぜない。
        # 0.5 は利用者の指示 (2026-11-26 / resolve3.md §4)。
        # 0.3 を実測で決めた経緯は docs/AiEditor/resolve2.md §14.2
        "ai_weight": 0.5,
        "weights": {
            "long": {"hook": 0.25, "payoff": 0.25, "emotion_delta": 0.20,
                     "surprise": 0.10, "clarity": 0.10, "shareability": 0.10,
                     "drop_risk": -0.20},
            "shorts": {"hook": 0.35, "payoff": 0.20, "emotion_delta": 0.25,
                       "surprise": 0.15, "clarity": 0.05, "shareability": 0.10,
                       "drop_risk": -0.25},
        },
        # 素材の地図 (ver17 resolve1 §3)。
        # **同じ呼び出しの応答へ同梱させる**ので費用は増えない (画像も payload も同じ)。
        # 「予選を残して」のような場面の名指しを秒へ結び付けるために使う。
        # enabled = false で地図を作らない (= 時刻で書かれた指示だけが効く)。
        "map": {"enabled": True, "max_segments": 40, "min_segment_sec": 60},
    },
    # 映像イベント検出 (ver15 resolve1 §6.3)。
    # 採点スイープ (scan) の 30 秒間隔フレームでは「キルした瞬間」「クラッシュした瞬間」
    # が原理的に写らないため、**音のリアクション (D1) をアンカーに、その前後だけ密に**
    # 見る。全長を 2 秒間隔で送ると 200 回以上の呼び出しになり cost の上限を超える。
    # 2026-12-03 の利用者の指示により既定 ON (止めるときは enabled=false)。
    # 利用者が実行前に入力した指示 (ver16 resolve1 §8)。
    #
    # 実行ボタンの直後に 1 枚のダイアログを出し、入力された文を**その 1 回の実行だけ**
    # に効かせる (恒久保存を選んだ設定変更だけは setting.json へ残る)。
    # 空で OK / Esc で閉じた実行は、payload も設定も呼び出し回数も従来と完全に同一。
    "request": {
        "enabled": True,
        # 入力の上限。超えた状態で OK を押すとエラーになる (2026-12-03 の回答 Q5)
        "max_chars": 400,
        # 文の指示 (形 A) として受け取る件数
        "max_rules": 5,
        # 拒否がこの回数続いたら「指示なしで続けます」と出して閉じる
        "max_rejects": 3,
        "max_reason_chars": 60,
        # 設定変更の提案 (形 C) を受けるか
        "allow_settings": True,
        # 許可ダイアログに「次回以降も」を出すか (false なら常にこの実行だけ)
        "allow_persist": True,
        # そのチェックの初期状態。**既定は外す** = この実行だけ (§6.3)
        "persist_default": False,
        # 保護規則の上書き (形 B) を受けるか
        "allow_keep_override": True,
        # 判定に失敗したとき: ignore = 指示なしで続行 / stop = 実行を始めない
        "on_error": "ignore",
        # 区間の名指し (形 D / ver17 resolve1 §9)。
        # 「予選とスプリント決勝を残す」のように**場面を名指しした指示**を
        # 秒へ割り付け、候補の積み上げより先に枠を取る。
        # enabled = false で ver16 と完全に同じ動きへ戻る。
        "spans": {
            "enabled": True,
            "max_spans": 8,
            # 文字で当たらない語を AI へ 1 回だけ聞く (+1 コール)
            "ask_ai": True,
            # 見つからない / 尺を超えるときに確認を出す (§4.6)
            "confirm": True,
            # ask = 確認を出す / ignore = 黙って続ける / stop = 実行しない
            "on_not_found": "ask",
            # 全長に対する fixed の上限。超えたら確認を出す
            "max_fixed_ratio": 0.8,
            # 形 D を効かせるターゲット (§8.4)。短尺では枠に入らない
            "apply_to": ["youtube_long"],
            # **fixed へ無音カットを掛けない** (2026-12-04 の回答 / §4.7)
            "protect_silence_cut": True,
            # 名前を秒へ当てるときの別名表 (§4.2)。ゲームが増えるため設定で足せる
            "aliases": {
                "予選": ["qualifying", "qualify", "q1", "q2", "q3"],
                "決勝": ["race", "final", "feature race"],
                "スプリント": ["sprint"],
                "フリー走行": ["practice", "free practice", "fp1", "fp2", "fp3"],
            },
            # 場面の**状態**を表す語 → 地図の kind (ver18 resolve1 §4.1)。
            # 「予選」は見出し (label) に当たるが「運転シーン」は当たらないため、
            # 見出しで外れたときに引く表を持つ。{} で従来どおり missing へ。
            # 語は**章の名前の部分文字列になりにくい形**で持つ
            # (「レース」だと「フィーチャーレース決勝」が全プレイ区間に当たる)。
            "state_words": {
                "match": ["運転", "走行", "走って", "コクピット", "車載",
                          "プレイ中", "試合中", "レース中", "操作して"],
                "talk": ["雑談", "トーク", "振り返り"],
                "menu": ["メニュー", "待機", "準備中"],
                "replay": ["リプレイ", "観戦"],
            },
        },
    },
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
    "report": {
        "enabled": True, "format": "pdf", "auto_open": False,
        "font": "", "include_frames": True, "name_suffix": "_review",
    },
    "cost": {"max_calls_per_project": 60, "max_input_tokens_per_project": 300000,
             "confirm_over_points": 0},
    "budget": {
        "max_input_tokens": 60000, "chars_per_token": 2.0, "cell_pad_sec": 60,
        "curve_window_span": 2, "max_comments_per_cell": 20,
        "merge_transcript_gap_sec": 1.0, "cache_prefix": True,
        # 文字起こしを結合する上限 (docs/error/20261125c/resolve.md §2.2)。
        # 0 で無制限。既定はテロップ 1 本ぶん (20 文字 x 2 行) の粒度に揃える
        "merge_transcript_max_sec": 6.0,
        "merge_transcript_max_chars": 40,
    },
    "learning": {
        "enabled": True, "upload": False, "operation_log": False,
        "min_evidence": 10, "match_tolerance_sec": 0.3,
        "keep_days": 180, "exclude": [],
    },
    "profile": {"active": {"youtube_long": "", "youtube_shorts": "", "tiktok": ""}},
    "debug": {"dump_payloads": False},
}


# ai セクションを既定で埋めた辞書として返す。
#
# 欠落キーは既定へ落とし、型の違う値は既定の型へ寄せる (壊れた setting.json でも落とさない)。
# 既定に無いキーはそのまま残す (将来キーを足したときに古いクライアントが消さないため)。
def ai_config(settings):
    section = (settings or {}).get("ai") if isinstance(settings, dict) else None

    return _fill(section if isinstance(section, dict) else {}, DEFAULT_AI)


# AI 機能が有効か。これが false のとき呼び出し側は ai/ の他のモジュールへ触らない。
def is_enabled(settings):
    return bool(ai_config(settings)["enabled"])


# 無音を除いたあとに残る割合の下限 (0 除算と極端な換算を防ぐ / resolve3.md §9)。
#
# 0.2 → 0.45 (2026-11-29 の応急)。セルの silence_ratio は -30dB 基準なので
# 配信全体が「ほぼ無音」と出てこの下限に張り付き、目標素材尺 8400s /
# planner の下限 4200s という非現実的な値になっていた (11-27 の実測は出力 5 分 56 秒)。
# 実カットの閾値は -14〜-22dB で、実測の残存率は約 0.5。
# 本筋は残存率を実測から更新することで、これはその前の応急の下駄上げ。
MIN_KEPT_RATIO = 0.45


# 出力尺 (無音カット後) の目標を**素材尺**へ換算する (resolve3.md §9)。
#
# `ai.plan.<target>.min_sec` / `max_sec` は**出力尺**である。
# 無音カットで素材は半分前後まで縮むため、AI へ渡す前・検証する前に割り戻す。
# これをしないと「素材 192 秒で min_sec 180 秒を満たした」と判断され、
# 出力は 102 秒になる (2026-11-26 の実測)。
#
# kept_ratio は解析から見積もった残存率 (archive/pipeline.kept_ratio)。
# 1.0 を渡せば換算しない = 従来どおり素材尺として扱う。
def source_sec(output_sec, kept_ratio=1.0):
    try:
        value = float(output_sec or 0.0)
    except (TypeError, ValueError):
        return 0.0
    if value <= 0:
        return 0.0
    try:
        kept = float(kept_ratio or 1.0)
    except (TypeError, ValueError):
        kept = 1.0

    return value / max(min(kept, 1.0), MIN_KEPT_RATIO)


# EditPlan の出力尺を見積もる (C3-1 / ver18 resolve1 §7.1)
#
#   no_cut のシーン      … 素材の秒がそのまま出る (×1.0)
#   保護に覆われた部分   … そのまま出る (×1.0)
#   それ以外             … 機械の残存率 (kept) を掛ける
#
# `source_sec(min_sec, kept)` は「全部が同じ比率で縮む」前提で、2026-12-06 の
# 実測では plan の実際の残り方 0.54 に対し 0.62 で見ていた
# (= 下限の判定が 200s ぶん甘い)。**`source_sec` は消さない** (他の呼び出しと
# 切り戻しのため)。こちらは出力秒どうしで比べるときに使う。
#
# scenes : EditPlan / 構成の区間 [{"source_start","source_end","no_cut"}]
# keeps  : 保護区間 [{"start","end"}] または [(start, end)]
def plan_output_sec(scenes, keeps=None, kept_ratio=1.0):
    pairs = []
    for item in keeps or []:
        if isinstance(item, dict):
            low = float(item.get("start", 0.0) or 0.0)
            high = float(item.get("end", 0.0) or 0.0)
        else:
            low, high = float(item[0]), float(item[1])
        if high > low:
            pairs.append((low, high))
    try:
        kept = float(kept_ratio or 1.0)
    except (TypeError, ValueError):
        kept = 1.0
    kept = max(min(kept, 1.0), MIN_KEPT_RATIO)
    total = 0.0
    for scene in scenes or []:
        start = float(scene.get("source_start", scene.get("start", 0.0)) or 0.0)
        end = float(scene.get("source_end", scene.get("end", 0.0)) or 0.0)
        length = max(end - start, 0.0)
        if length <= 0:
            continue
        if bool(scene.get("no_cut")):
            total += length
            continue
        covered = min(sum(max(min(end, high) - max(start, low), 0.0)
                          for low, high in pairs), length)
        total += covered + (length - covered) * kept

    return round(total, 3)


# ---- シーン単位の「無音カットしない」(A1 / ver18 resolve1 §2) --------------

# `scenes[].no_cut` の印を効かせるか。false で ver17 と同じ動きへ戻る。
def no_cut_enabled(settings):
    return bool(_no_cut_cfg(settings).get("enabled", True))


# 構成 (AI) の判断でも no_cut を立てさせるか (§2.3 の ②)。
# false にすると `fixed` 由来 = 利用者の指示だけが no_cut になる。
def no_cut_by_plan(settings):
    return bool(_no_cut_cfg(settings).get("by_plan", True))


# no_cut の総量の上限 (V18 / §2.4)。
#
# 0 (既定) なら**その出力先の max_sec** を使う。no_cut は尺に直接効く
# (1 秒の素材が 1 秒の出力になる) ため、歯止めを 1 つ置く。
def no_cut_max_total_sec(settings, target=None):
    limit = _non_negative_int(_no_cut_cfg(settings).get("max_total_sec"), 0)
    if limit > 0:
        return float(limit)
    plan = ai_config(settings)["plan"]
    section = plan.get(str(target or "")) if isinstance(plan, dict) else None
    if isinstance(section, dict):
        return float(_non_negative_int(section.get("max_sec"), 0))

    return 0.0


def _no_cut_cfg(settings):
    plan = ai_config(settings)["plan"]
    cfg = plan.get("no_cut") if isinstance(plan, dict) else None

    return cfg if isinstance(cfg, dict) else {}


# 完成尺の下限に届かないとき機械が候補から埋めるか (C3-2 / §7.2)。
def fill_min_sec(settings):
    plan = ai_config(settings)["plan"]

    return bool(plan.get("fill_min_sec", True)) if isinstance(plan, dict) else True


# 開発用の直接呼び出しか (§6.5)。配布では false。
def is_direct_mode(settings):
    return bool(ai_config(settings)["direct_mode"])


# エンドポイントのパスを返す (complete / count / config / jobs)。
def endpoint_path(config, name):
    paths = config.get("endpoint", {})
    default = DEFAULT_AI["endpoint"].get(name, "")
    value = paths.get(name, default)

    return value if isinstance(value, str) and value.strip() else default


# 役割 (またはモデルキー) に対する希望モデル。
# 希望であり、最終決定はサーバー (§6.1)。空文字ならサーバーの既定に任せる。
def model_hint(config, model_key):
    models = config.get("models", {})
    value = models.get(model_key)
    if not isinstance(value, str) or not value.strip():
        # review_critic のような派生キーが未設定なら、素の役割の希望へ落とす。
        value = models.get(_base_role(model_key), "")

    return value.strip() if isinstance(value, str) else ""


# 役割に対する effort。許可値でなければ空を返し、サーバーの役割既定に委ねる。
def effort_hint(config, model_key):
    efforts = config.get("effort", {})
    value = efforts.get(model_key)
    if not isinstance(value, str) or not value.strip():
        value = efforts.get(_base_role(model_key), "")
    value = value.strip().lower() if isinstance(value, str) else ""

    return value if value in _EFFORTS else ""


# モデルキーからサーバーへ送る役割名を決める (review_critic → review)。
def _base_role(model_key):
    key = str(model_key or "")

    return key.split("_critic")[0] if key.endswith("_critic") else key


# サーバーへ送る役割名 (snake_case)。
def role_of(model_key):
    return _base_role(model_key)


# 1 回の出力トークンの希望上限。サーバーが役割と全体の上限でクランプする。
def max_output_tokens(config):
    return _positive_int(config.get("max_output_tokens"), DEFAULT_AI["max_output_tokens"])


# 1 回の HTTP 呼び出しのタイムアウト (秒)。
def timeout_sec(config):
    return _positive_float(config.get("timeout_sec"), DEFAULT_AI["timeout_sec"])


# 再試行の回数と待ち時間 (§6.2)。
def retry_policy(config):
    retry = config.get("retry", {})

    return (
        _positive_int(retry.get("max_attempts"), DEFAULT_AI["retry"]["max_attempts"]),
        _positive_float(retry.get("backoff_sec"), DEFAULT_AI["retry"]["backoff_sec"]),
    )


# 202 で受理された処理を待つ上限 (秒) とポーリング間隔の下限 (秒)。
def job_policy(config):
    jobs = config.get("jobs", {})
    poll_min_ms = _positive_int(jobs.get("poll_min_ms"), DEFAULT_AI["jobs"]["poll_min_ms"])

    return (
        _positive_float(jobs.get("wait_sec"), DEFAULT_AI["jobs"]["wait_sec"]),
        poll_min_ms / 1000.0,
    )


# 1 プロジェクトで使う量の上限 (呼び出し回数 / 入力トークン)。0 は無制限。
def cost_limits(config):
    cost = config.get("cost", {})

    return (
        _non_negative_int(cost.get("max_calls_per_project"),
                          DEFAULT_AI["cost"]["max_calls_per_project"]),
        _non_negative_int(cost.get("max_input_tokens_per_project"),
                          DEFAULT_AI["cost"]["max_input_tokens_per_project"]),
    )


# 送信本文を作業フォルダへ落とすか (既定オフ / §17.2)。
def dumps_payloads(config):
    return bool(config.get("debug", {}).get("dump_payloads"))


# ---- 既定への落とし込み --------------------------------------------------

# 既定と同じ形へ寄せる。既定が辞書なら再帰し、それ以外は型を見て寄せる。
def _fill(value, default):
    if isinstance(default, dict):
        merged = {}
        source = value if isinstance(value, dict) else {}
        for key, default_value in default.items():
            merged[key] = _fill(source.get(key, default_value), default_value)

        # 既定に無いキーは落とさずに残す (将来の追加キーを消さない)。
        for key, extra in source.items():
            if key not in merged:
                merged[key] = copy.deepcopy(extra)

        return merged

    return _coerce(value, default)


def _coerce(value, default):
    if isinstance(default, bool):
        return value if isinstance(value, bool) else bool(default)
    if isinstance(default, int):
        return _coerce_int(value, default)
    if isinstance(default, float):
        return _coerce_float(value, default)
    if isinstance(default, str):
        return value if isinstance(value, str) else default
    if isinstance(default, list):
        return copy.deepcopy(value) if isinstance(value, list) else copy.deepcopy(default)

    return value if value is not None else copy.deepcopy(default)


def _coerce_int(value, default):
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _coerce_float(value, default):
    if isinstance(value, bool):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _positive_int(value, default):
    number = _coerce_int(value, default)

    return number if number > 0 else default


def _non_negative_int(value, default):
    number = _coerce_int(value, default)

    return number if number >= 0 else default


def _positive_float(value, default):
    number = _coerce_float(value, default)

    return number if number > 0 else float(default)
