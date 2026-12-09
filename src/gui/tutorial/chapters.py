# チュートリアルの章と段の定義 (docs/request/ver15/resolve.md §4 / §5.4)
#
# ここは **Qt を知らないデータ**である (PySide6 を import しない)。
#   ・段は「registry のキー」で対象を指す。実体のウィジェットは各画面が登録する。
#   ・文言は lambda で持つ。呼ぶたびに tr() するため、言語を切り替えると貼り替えられる。
#   ・設定による出し分け (アーカイブ機能 OFF など) は require で表す。
#
# 画面に依存しないので unittest でそのまま回せる (resolve §12.1)。
#
# 実装順 (resolve §15) に沿って、いまあるのは C1 (クリップ用の使い方) だけである。
# C2〜C5 は S7 / S8 で足す。足す場所は CHAPTERS だけで、overlay.py は変えなくてよい。
from ...i18n import tr
from .state import (
    CHAPTER_ARCHIVE,
    CHAPTER_ARCHIVE_TIMELINE,
    CHAPTER_CLIP,
    CHAPTER_SETTINGS,
    CHAPTER_TIMELINE,
    is_chapter_enabled,
    is_enabled,
)

# 進行条件 (resolve §4 の「進行」列)
#   MANUAL : 「次へ」を押す
#   CLICK  : その部品を本人が押す (「次へ」は押せない状態で出す)
ADVANCE_MANUAL = "manual"
ADVANCE_CLICK = "click"


class Step:

    # keys      : 穴を空ける対象の registry キー。複数渡すと**まとめた範囲**を 1 つの穴にする
    #             (設定画面の文字色 3 欄のように、横並びで 1 つの意味を持つ場所のため)。
    #             空なら吹き出しだけを画面の中央へ出す。
    # title/body: 文言を返す呼び出し可能オブジェクト (lambda: tr("…"))。
    # advance   : ADVANCE_MANUAL / ADVANCE_CLICK
    # signal    : advance=CLICK のときに待つシグナル名。空なら対象の持ち物から自動で探す
    #             (clicked → currentChanged → activated → toggled の順)。
    # tab_index : 対象がタブバーのとき、穴を空けるタブの番号 (QTabWidget はタブごとの
    #             ウィジェットを持たないため、タブバー + 番号で 1 枚を指す)。
    # require   : settings を受けて真偽を返す。偽ならこの段を出さない。
    # image     : 吹き出しへ添える図 (src/ 相対)。既定は空 = 文字だけ (ver15 Q11)。
    def __init__(self, keys=(), title=None, body=None, advance=ADVANCE_MANUAL,
                 signal="", tab_index=None, require=None, image=""):
        if isinstance(keys, str):
            keys = (keys,)
        self.keys = tuple(str(key).strip() for key in keys if str(key or "").strip())
        self._title = title
        self._body = body
        self.advance = advance if advance in (ADVANCE_MANUAL, ADVANCE_CLICK) else ADVANCE_MANUAL
        self.signal = str(signal or "")
        self.tab_index = tab_index
        self._require = require
        self.image = str(image or "")

    # 見出し (言語切替のたびに呼び直す)
    def title(self):
        return self._title() if callable(self._title) else str(self._title or "")

    # 本文 (改行は \n。キー名は [W] のように囲んで翻訳対象から外す / resolve §9)
    def body(self):
        return self._body() if callable(self._body) else str(self._body or "")

    # 設定の上でこの段を出してよいか
    def allowed(self, settings):
        if self._require is None:
            return True
        try:
            return bool(self._require(settings))
        except Exception:      # noqa: BLE001 (段の出し分けでアプリを止めない)
            return False


class Chapter:

    # chapter_id: 章 ID (state.CHAPTER_* / 設定 tutorial.chapters のキー)
    # title     : 設定タブの一覧に出す章名
    # steps     : 段の並び
    # screen    : 案内が出る画面の名前 (設定タブの一覧に出す)
    # window_key: その画面の窓の registry キー ("開いていれば即実行" の判定に使う)
    # require   : settings を受けて真偽を返す。偽なら章ごと出さない
    def __init__(self, chapter_id, title, steps, screen=None, window_key="",
                 require=None):
        self.id = chapter_id
        self._title = title
        self.steps = tuple(steps)
        self._screen = screen
        self.window_key = str(window_key or "")
        self._require = require

    def title(self):
        return self._title() if callable(self._title) else str(self._title or "")

    def screen(self):
        return self._screen() if callable(self._screen) else str(self._screen or "")

    def allowed(self, settings):
        if self._require is None:
            return True
        try:
            return bool(self._require(settings))
        except Exception:      # noqa: BLE001
            return False


# ------------------------------------------------------------------
# C1 クリップ用の使い方 (実行まで) — 画面: メイン画面 / クリップ用タブ
#
# resolve §4.2 C1 の 5 段。**実行はさせない** (要望「実行まで」)。
# 段 3 は押し方の説明で終わる。
# ------------------------------------------------------------------
_CLIP_STEPS = (
    Step(
        keys=("main.tab_bar",),
        tab_index=0,
        title=lambda: tr("ここが「クリップ用」"),
        body=lambda: tr(
            "手元にある動画 1 本を、フルテロップと無音カットで仕上げるタブです。\n"
            "長い配信アーカイブから見どころを切り抜くときは、隣の"
            "「アーカイブ切り抜き用」を使います。"),
    ),
    Step(
        keys=("clip.drop_area",),
        title=lambda: tr("動画をここへ落とす"),
        body=lambda: tr(
            "編集したい動画をこの枠へドラッグ＆ドロップします。"
            "「参照...」から選ぶこともできます。\n"
            "対応形式: [.mp4] [.mov] [.avi] [.mkv] [.flv] [.wmv]"),
    ),
    Step(
        keys=("clip.run_button",),
        title=lambda: tr("実行する"),
        body=lambda: tr(
            "押すと、音量解析 → カット閾値の確認 → 無音カット → 文字起こし → "
            "Timeline 編集画面 の順に進みます。\n"
            "ここでは押さなくて大丈夫です。"),
    ),
    Step(
        keys=("clip.progress_bar", "clip.status_label"),
        title=lambda: tr("進み具合はここ"),
        body=lambda: tr(
            "いまどの工程かと、その進み具合が出ます。\n"
            "進捗が止まって見えても、くるくる回っているあいだは動いています。"
            "長い動画の文字起こしには時間がかかります。"),
    ),
    Step(
        keys=("clip.resume_button",),
        title=lambda: tr("続きから開く"),
        body=lambda: tr(
            "Timeline 編集画面で「保存」したプロジェクトは、ここから開き直せます。\n"
            "前回の編集の続きから始められます。"),
    ),
)


# 章の表 (章 ID → Chapter)
CHAPTERS = {
    CHAPTER_CLIP: Chapter(
        CHAPTER_CLIP,
        lambda: tr("クリップ用の使い方"),
        _CLIP_STEPS,
        screen=lambda: tr("メイン画面 / クリップ用タブ"),
        window_key="main.window",
    ),
}

# 自動で続けて出す順番 (resolve §4.3 / Q4)。まだ定義していない章は飛ばされる。
AUTO_ORDER = (CHAPTER_CLIP, CHAPTER_ARCHIVE, CHAPTER_SETTINGS)

# 予約して出す章 (その画面が初めて開いたとき / resolve §4.3)
DEFERRED_ORDER = (CHAPTER_TIMELINE, CHAPTER_ARCHIVE_TIMELINE)


# 章を 1 つ取り出す (無ければ None)
def chapter(chapter_id):
    return CHAPTERS.get(str(chapter_id or ""))


# 定義済みの章 ID (定義順ではなく AUTO → DEFERRED の順で返す)
def chapter_ids():
    ordered = [cid for cid in AUTO_ORDER + DEFERRED_ORDER if cid in CHAPTERS]
    ordered.extend(cid for cid in CHAPTERS if cid not in ordered)
    return ordered


# その章で出す段を返す (resolve §12.1)
#
# 空リストになる条件:
#   ・機能ごと無効 (tutorial.enabled = false)
#   ・章が無効     (tutorial.chapters.<章> = false)
#   ・章の require が偽 (例: アーカイブ機能 OFF)
#   ・章が未定義   (まだ実装していない章 ID)
# 段ごとの require が偽のものは取り除く。対象が画面に無いかどうかは
# ここでは見ない (実行時に registry を見て飛ばす / resolve §5.3)。
def steps_for(chapter_id, settings):
    target = chapter(chapter_id)
    if target is None:
        return []
    if not is_enabled(settings) or not is_chapter_enabled(settings, target.id):
        return []
    if not target.allowed(settings):
        return []
    return [step for step in target.steps if step.allowed(settings)]


# 章名 (設定タブの一覧用)。未定義の章 ID は空文字を返す。
def title_of(chapter_id):
    target = chapter(chapter_id)
    return target.title() if target is not None else ""
