# 配信者が読み上げたチャットを探す (R4 / docs/request/ver14/resolve1.md §4)
#
# 完成版のコメント枠 14 本は**全部 `chat_<id>.json` に在る文**で、13 本は配信者の
# テロップ (S1) を移して本文を打ち直したものだった。チャットは取得済み・時刻付きで
# 採点と AI の文脈には既に使っているのに、テロップには一切使っていなかった
# (docs/analyze/20261129_editor_fixes.md §5)。
#
# 読み上げの文字起こしは外していることが多く、チャット本文を当てると
# **テロップの単位だけでなく誤認識そのものが直る**。
#   チャット 101s  f1になると自分のチーム作れますよ
#   AI 版   s11    1になると十分なチーム作れますよご視聴ありがとうございました
#
# 一方、素朴な文字列一致は誤検出する。完成版に残る `あ` `あと5秒`
# `フロントウィングないやん` はチャットと同文・類似だが**配信者自身の発話**である。
# → 最低文字数・時刻窓・1:1 の確定で落とす (§4.2)。
#
# 外部依存は使わない (標準 difflib / unicodedata)。comment_source と同じ分担。
import difflib
import unicodedata

from ..utils.logger import get_logger

_logger = get_logger(__name__)

# 当て方 (§4.3)
MODE_MARK = "mark"      # 候補の印だけ付ける (既定)
MODE_APPLY = "apply"    # 本文をチャット原文へ差し替えてコメント役割で置く
MODE_OFF = "off"        # 何もしない
_MODES = (MODE_MARK, MODE_APPLY, MODE_OFF)

# コメントの役割 (subtitle_generator._ROLE_COMMENT / comment_decor.ROLE_COMMENT と同じ語)
ROLE_COMMENT = "comment"

# 設定の既定 (settings_window.DEFAULT_SETTINGS["comment_match"] と同じ値)
DEFAULTS = {
    "mode": MODE_MARK,
    "min_ratio": 0.60,
    "apply_min_ratio": 0.85,
    "min_chars": 8,
    "window_before_sec": 180.0,
    "window_after_sec": 20.0,
}

# 比較のときだけ落とす文字 (本文は書き換えない / §4.2)
#   ・空白と ASS の改行
#   ・句読点 (NFKC で半角へ寄るものは半角側だけで足りる)
#   ・笑いの表記 (ｗ/w/笑) — チャット側にだけ付くことが多く一致を壊す
_STRIP_CHARS = frozenset(
    " 　\t\r\n"
    "!?.,:;"
    "’”'\"-~"
    "、。・「」()[]"
    "w笑")


def _to_float(value, default):
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _to_int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return int(default)


# 設定を読む。settings は全体設定でも comment_match ブロックでもよい。
def config(settings):
    block = (settings or {}).get("comment_match")
    if not isinstance(block, dict):
        block = settings if isinstance(settings, dict) else {}
    mode = str(block.get("mode", DEFAULTS["mode"]) or "").strip().lower()
    if mode not in _MODES:
        mode = DEFAULTS["mode"]

    return {
        "mode": mode,
        "min_ratio": _to_float(block.get("min_ratio"), DEFAULTS["min_ratio"]),
        "apply_min_ratio": _to_float(block.get("apply_min_ratio"),
                                     DEFAULTS["apply_min_ratio"]),
        "min_chars": max(_to_int(block.get("min_chars"), DEFAULTS["min_chars"]), 0),
        "window_before_sec": max(_to_float(block.get("window_before_sec"),
                                           DEFAULTS["window_before_sec"]), 0.0),
        "window_after_sec": max(_to_float(block.get("window_after_sec"),
                                          DEFAULTS["window_after_sec"]), 0.0),
    }


# 読み上げの一致度 (§4.2)
#
# **チャット本文のうち何割がテロップの中に現れたか**で測る。
# difflib の ratio() は両方の長さで割るため、読み上げの前後に配信者の地の発話が
# 付いているだけで値が落ちる。読み上げの判定で知りたいのは「チャットの文が
# 喋られたか」であり、テロップ側の余りは減点の材料にならない。
#
# 実測 (AI 版 S1 56 本 × チャット 94 件 / docs/request/ver14/resolve1.md §4.2):
#   ratio()     … 0.60 で候補 3 本 (読み上げ 2 本)
#   この関数    … 0.60 で候補 8 本 (全部が読み上げ。明らかな誤検出は 0.50 以下)
#   例: チャット「てか、メニュー曲が映画のやつなんですね」
#       テロップ「メニュー曲が映画のやつなんですね多分ねそれね」
#       → ratio() 0.80 / この関数 0.89
def contained_ratio(telop_key, chat_key):
    if not chat_key or not telop_key:
        return 0.0
    matcher = difflib.SequenceMatcher(None, telop_key, chat_key)
    matched = sum(block.size for block in matcher.get_matching_blocks())

    return matched / float(len(chat_key))


# 突き合わせ用のキーを作る (本文は書き換えない / §4.2)
#   ① ASS の改行を外す
#   ② NFKC で正規化して小文字へ寄せる (全角英数・半角カナの差を消す)
#   ③ 空白・句読点・笑いの表記を落とす
def compare_key(text):
    body = str(text or "").replace("\\N", "").replace("\\n", "")
    body = unicodedata.normalize("NFKC", body).lower()

    return "".join(ch for ch in body if ch not in _STRIP_CHARS)


# コメント 1 件の比較に使う本文 (エモートの断片を除いたもの / §4.2)
# text_plain を持たない古いデータでは text へ落ちる。
def comment_body(comment):
    row = comment or {}

    return str(row.get("text_plain") or row.get("text") or "")


# 配信者が読み上げたチャットを探す (§4.2)
#
# items     : テロップ ({"start","end","text",...} の配列)
# comments  : comment_source.normalize_comments 済みのコメント
# origin_sec: 素材の先頭が VOD の何秒か (clip_writer が cut_origin.measure で実測した値)
# cfg       : config() の戻り値 (または設定そのもの)
# to_vod    : テロップの開始 → VOD の秒 へ写す関数。
#             省略時は `origin_sec + item["start"]` (= items が素材時間のとき)。
#             Timeline の軸へ写した items を渡すときは、呼び出し側が
#             「Timeline 秒 → 素材秒」の変換を含めた関数を渡す。
#
# 戻り値: [{"index","text","offset_sec","ratio","user"}] (items の index 昇順)
def find_read_aloud(items, comments, origin_sec=0.0, cfg=None, to_vod=None):
    cfg = cfg if isinstance(cfg, dict) and "min_ratio" in cfg else config(cfg)
    if cfg["mode"] == MODE_OFF or not items or not comments:
        return []
    origin = float(origin_sec or 0.0)
    if to_vod is None:
        def to_vod(sec, _origin=origin):
            return _origin + float(sec)

    min_chars = cfg["min_chars"]
    # チャット側の比較キーを先に作る (テロップごとに作り直さない)
    chat = []
    for comment in comments:
        key = compare_key(comment_body(comment))
        if len(key) < min_chars:
            continue
        chat.append((comment, key))
    if not chat:
        return []

    before = cfg["window_before_sec"]
    after = cfg["window_after_sec"]
    pairs = []
    for index, item in enumerate(items):
        key = compare_key((item or {}).get("text"))
        if len(key) < min_chars:
            continue
        # to_vod は写せない時刻 (カットで消えた所) では None を返す。
        # 窓で縛れないため、その 1 本は突き合わせない (20261203 R4)。
        said = to_vod(float((item or {}).get("start", 0.0) or 0.0))
        if said is None:
            continue
        said = float(said)
        for comment, chat_key in chat:
            offset = float(comment.get("offset_sec", 0.0) or 0.0)
            # チャットは読み上げより**前**に流れる。時刻どおりに並べると
            # 喋っていない所へ置くことになるため、窓で縛るだけにする (§4.5)
            if offset < said - before or offset > said + after:
                continue
            ratio = contained_ratio(key, chat_key)
            if ratio < cfg["min_ratio"]:
                continue
            pairs.append((ratio, index, comment))

    # 類似度の高い順に貪欲に 1:1 で確定する。
    # 1 つのチャットを 2 本のテロップへ当てない (連投・定型文で起きる)。
    pairs.sort(key=lambda row: (-row[0], row[1]))
    taken_items = set()
    taken_comments = set()
    found = []
    for ratio, index, comment in pairs:
        if index in taken_items or id(comment) in taken_comments:
            continue
        taken_items.add(index)
        taken_comments.add(id(comment))
        found.append({"index": index, "text": comment_body(comment),
                      "offset_sec": float(comment.get("offset_sec", 0.0) or 0.0),
                      "ratio": round(float(ratio), 3),
                      "user": str(comment.get("user", "") or "")})
    found.sort(key=lambda row: row["index"])
    if found:
        _logger.info("読み上げコメントの候補: %d 件 / チャット %d 件 (類似 %.2f 以上)",
                     len(found), len(comments), cfg["min_ratio"])

    return found


# 見つけた候補を items へ反映する (§4.3)。items は in-place で書き換える。
#
#   mode="mark"  : `comment_candidate` を付けるだけ。本文も役割も触らない。
#                  編集画面がコメント候補として示し、利用者が確定すると
#                  本文をチャット原文へ差し替えてコメント枠 (S2) へ移す。
#   mode="apply" : 本文をチャット原文へ差し替え、役割をコメントにする。
#                  誤検出 1 本で配信者の発言がコメント枠になるため、
#                  類似度のしきい値は別値 (apply_min_ratio) を使う。
#
# 戻り値: (印を付けた件数, 本文を差し替えた件数)
def attach(items, found, cfg=None):
    cfg = cfg if isinstance(cfg, dict) and "min_ratio" in cfg else config(cfg)
    if cfg["mode"] == MODE_OFF or not items or not found:
        return (0, 0)
    marked = 0
    applied = 0
    for row in found:
        index = int(row["index"])
        if index < 0 or index >= len(items):
            continue
        item = items[index]
        if not isinstance(item, dict):
            continue
        item["comment_candidate"] = {"text": row["text"],
                                     "offset_sec": row["offset_sec"],
                                     "ratio": row["ratio"],
                                     "user": row["user"]}
        marked += 1
        if cfg["mode"] != MODE_APPLY or row["ratio"] < cfg["apply_min_ratio"]:
            continue
        item["text"] = row["text"]
        item["role"] = ROLE_COMMENT
        applied += 1
    if applied:
        _logger.info("読み上げコメントを本文へ当てました: %d 件 (類似 %.2f 以上)",
                     applied, cfg["apply_min_ratio"])

    return (marked, applied)
