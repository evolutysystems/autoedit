# コメント(チャット)ソースの正規化・集計 (flow17 R3 / resolve17 §4.3.2・§4.4.1)
# twitch-dl の `chat json` 出力、または内部正規化フォーマットのどちらでも受け付け、
# 採点で使う「セルごとの ｗ数・コメント数」へ集計する。ML/外部依存は使わない (純粋 Python)。
#
# 内部正規化フォーマット (resolve17 §4.3.2):
#   [{"offset_sec": 1234.5, "user": "name", "text": "ｗｗｗ", "emotes": ["Kappa"]}]
#   offset_sec = VOD 先頭からの相対秒。
#
# text_plain はエモート (emote) の断片を除いた本文 (R4 / ver14 resolve1 §4.2)。
# 読み上げの突き合わせはエモート名を含めると一致しないため、比較用に別で持つ。
# 採点 (ｗ数・コメント数) は従来どおり text を見るため、集計の値は変わらない。
import json
import os
import re

from ..utils.logger import get_logger

_logger = get_logger(__name__)

# 「笑い」を表す文字 (全角ｗ/半角w 双方・大文字含む)。resolve17 §4.4.1「ｗ/w の総数」。
# 英単語中の w による過大評価を避けるため、既定では「笑い文字のみで構成された連なり」を数える
# (下記 _LAUGH_RUN_RE を用いる)。単純な総数が欲しい場合は count_w_chars(text, runs_only=False)。
_LAUGH_CHARS = "wｗWＷ"
# 笑い文字(＋句読点/長音などのノイズ)だけで構成された 1 文字以上の連なりを検出する。
# 例: "ｗｗｗ" / "www" / "草www" の "www" 部分。英単語 "wow"/"world" は前後に他英字があり不一致。
_LAUGH_RUN_RE = re.compile(r"[wｗWＷ]+")
# ある連なりを「笑い」とみなすために、その前後が英字でないこと (単語の一部でないこと) を要求する。
_ALPHA_RE = re.compile(r"[A-Za-z]")


# テキスト中の「笑い」ｗ/w 文字数を数える (resolve17 §4.4.1)。
# runs_only=True (既定): 前後が英字でない ｗ/w の連なりのみを笑いとして加算し、
#   "world" 等の英単語を誤カウントしない。全角ｗ は常に笑い扱い。
# runs_only=False: テキスト中の ｗ/w を単純に総数カウントする。
def count_w_chars(text, runs_only=True):
    if not text:
        return 0
    if not runs_only:
        return sum(text.count(ch) for ch in _LAUGH_CHARS)

    total = 0
    for m in _LAUGH_RUN_RE.finditer(text):
        run = m.group(0)
        # 連なりが全角ｗを含むなら常に笑い。半角のみの連なりは、前後が英字でない時のみ笑いとみなす。
        has_fullwidth = ("ｗ" in run) or ("Ｗ" in run)
        prev_ch = text[m.start() - 1] if m.start() > 0 else ""
        next_ch = text[m.end()] if m.end() < len(text) else ""
        boundary_ok = not (_ALPHA_RE.match(prev_ch or "") or _ALPHA_RE.match(next_ch or ""))
        if has_fullwidth or boundary_ok:
            total += len(run)
    return total


# 日本語配信の笑い表現を数える (docs/quality/resolve1.md §2.3 F4)
# ｗ/w だけでは「草」「笑」を取りこぼす。重複カウントを避けるため、
# 長い語から順に数えて消していく (「くさ」と「草」が二重に効かないように)。
def count_laugh_words(text, words):
    body = str(text or "")
    if not body or not words:
        return 0
    total = 0
    for word in sorted((str(w) for w in words if str(w)), key=len, reverse=True):
        found = body.count(word)
        if found:
            total += found
            body = body.replace(word, "")
    return total


# 笑いエモートの数を数える (F4)
# comment_source は emotes を正規化して持っているのに採点では使っていなかった。
# Twitch のエモート ID は大小が混ざるため、突き合わせは小文字へそろえて行う。
def count_laugh_emotes(emotes, names):
    if not emotes or not names:
        return 0
    wanted = {str(n).strip().lower() for n in names if str(n).strip()}
    if not wanted:
        return 0
    return sum(1 for e in emotes if str(e).strip().lower() in wanted)


# twitch-dl の 1 コメント(dict)を内部正規化フォーマットへ変換する。
# 期待キー: contentOffsetSeconds / commenter.displayName / message.fragments[].text / .emote.emoteID
def _normalize_twitchdl_comment(comment):
    if not isinstance(comment, dict):
        return None
    offset = comment.get("contentOffsetSeconds")
    if offset is None:
        return None
    message = comment.get("message") or {}
    fragments = message.get("fragments") or []
    text_parts = []
    plain_parts = []
    emotes = []
    for frag in fragments:
        if not isinstance(frag, dict):
            continue
        text_parts.append(frag.get("text") or "")
        emote = frag.get("emote")
        if emote and isinstance(emote, dict) and emote.get("emoteID"):
            emotes.append(str(emote["emoteID"]))
            # エモートの断片は本文ではないため比較用の本文からは外す (R4 §4.2)
            continue
        plain_parts.append(frag.get("text") or "")
    commenter = comment.get("commenter") or {}
    user = commenter.get("displayName") if isinstance(commenter, dict) else ""
    return {
        "offset_sec": float(offset),
        "user": str(user or ""),
        "text": "".join(text_parts),
        "text_plain": "".join(plain_parts),
        "emotes": emotes,
    }


# 既に内部正規化フォーマットの 1 要素 (offset_sec を持つ dict) を安全に整える。
def _coerce_normalized(item):
    if not isinstance(item, dict) or "offset_sec" not in item:
        return None
    try:
        offset = float(item["offset_sec"])
    except (TypeError, ValueError):
        return None
    emotes = item.get("emotes") or []
    if not isinstance(emotes, list):
        emotes = []
    text = str(item.get("text", "") or "")
    return {
        "offset_sec": offset,
        "user": str(item.get("user", "") or ""),
        "text": text,
        # 古いデータ・他の取得方式では区別が無いため text をそのまま使う (§4.2)
        "text_plain": str(item.get("text_plain", "") or "") or text,
        "emotes": [str(e) for e in emotes],
    }


# 生データ (twitch-dl chat json の dict / コメント配列 / 内部正規化配列) を内部正規化配列へ統一する。
# 取得方式の差を吸収する (resolve17 §4.3.2)。offset_sec 昇順にソートして返す。
def normalize_comments(raw):
    # twitch-dl `chat json` は {"video":..., "video_comments":..., "comments":[...]} 形式。
    if isinstance(raw, dict) and "comments" in raw:
        raw = raw.get("comments") or []
    if not isinstance(raw, list):
        return []

    normalized = []
    for item in raw:
        if isinstance(item, dict) and "contentOffsetSeconds" in item:
            conv = _normalize_twitchdl_comment(item)
        else:
            conv = _coerce_normalized(item)
        if conv is not None:
            normalized.append(conv)
    normalized.sort(key=lambda c: c["offset_sec"])
    return normalized


# チャット JSON ファイルを読み込んで内部正規化配列を返す (twitch-dl 形式/内部形式の双方対応)。
# 読み込み/パース失敗は空配列で返し、採点は音声のみで継続できるようにする (resolve17 §5)。
def load_comments(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError) as e:
        _logger.warning("チャットJSON読み込みに失敗 (コメント無しで継続): %s", e)
        return []
    comments = normalize_comments(raw)
    _logger.info("チャット読み込み: %d件 (%s)", len(comments), path)
    return comments


# VOD の素材パスと VOD ID からチャット JSON の置き場を組む (R4 / ver14 resolve1 §4.4)
#
# twitch_source.download_chat が作る名前は `chat_{video_id}.json` で、素材 (VOD) と
# 同じ作業フォルダへ置かれる。編集画面からのセクション追加・再開では採点時の配列を
# 持っていないため、ここから読み直す。どちらかが分からなければ空文字を返す。
def chat_path_for(vod_path, video_id):
    name = str(video_id or "").strip()
    source = str(vod_path or "").strip()
    if not name or not source:
        return ""
    # 素材の隣 (= 作業フォルダ) を見る。空文字から abspath を取ると
    # カレントディレクトリになってしまうため、先に空を弾いておく。
    folder = os.path.dirname(os.path.abspath(source))
    if not folder:
        return ""

    return os.path.join(folder, "chat_{0}.json".format(name))


# VOD の素材パスと VOD ID からチャットを読む (読めなければ空配列)
#
# 「コメントが無ければコメント無しで続ける」は採点と同じ方針 (resolve17 §5)。
# 読み上げの突き合わせ (comment_match) も候補が 0 件になるだけで処理は止まらない。
def load_for_vod(vod_path, video_id):
    path = chat_path_for(vod_path, video_id)
    if not path or not os.path.isfile(path):
        return []

    return load_comments(path)


# 動画全体の平均コメント数/分を返す (急増ボーナス判定の基準)。duration<=0 や無コメントなら 0。
def average_comments_per_min(comments, duration_sec):
    if not comments or duration_sec <= 0:
        return 0.0
    return len(comments) / (duration_sec / 60.0)


# 正規化コメントを各セルへ集計し、cells[i] の "w_count"/"comment_count" を更新する (in-place)。
# セル添字はセル幅 cell_sec からの割り当て (offset // cell_sec)。範囲外は端セルへクランプ。
# runs_only は count_w_chars に渡す (笑い連なりのみカウントするか)。
def aggregate_into_cells(comments, cells, cell_sec, runs_only=True,
                         laugh_words=None, laugh_emotes=None):
    if not comments or not cells or cell_sec <= 0:
        return cells
    n = len(cells)
    for c in comments:
        idx = int(c["offset_sec"] // cell_sec)
        if idx < 0:
            idx = 0
        elif idx >= n:
            idx = n - 1
        cells[idx]["comment_count"] = cells[idx].get("comment_count", 0) + 1
        cells[idx]["w_count"] = cells[idx].get("w_count", 0) + count_w_chars(c["text"], runs_only)
        # 日本語の笑い表現と笑いエモート (docs/quality/resolve1.md §2.3 F4)。
        # 未指定なら 0 のまま = 従来と完全に同一の集計になる。
        cells[idx]["laugh_word_count"] = (
            cells[idx].get("laugh_word_count", 0)
            + count_laugh_words(c["text"], laugh_words))
        cells[idx]["laugh_emote_count"] = (
            cells[idx].get("laugh_emote_count", 0)
            + count_laugh_emotes(c.get("emotes"), laugh_emotes))
    return cells
