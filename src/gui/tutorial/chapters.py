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
    #             並びが環境で変わるタブ (ぼかしタブの有無で動く) のために、
    #             **タブバーを受けて番号を返す呼び出し可能オブジェクト**も渡せる。
    # wait      : 真なら、対象がまだ無くてもしばらく待つ (tutorial.overlay.target_wait_ms)。
    #             直前の段の操作で**画面がこれから開く**ときに使う (例: 設定画面)。
    # require   : settings を受けて真偽を返す。偽ならこの段を出さない。
    # image     : 吹き出しへ添える図 (src/ 相対)。既定は空 = 文字だけ (ver15 Q11)。
    def __init__(self, keys=(), title=None, body=None, advance=ADVANCE_MANUAL,
                 signal="", tab_index=None, wait=False, require=None, image=""):
        if isinstance(keys, str):
            keys = (keys,)
        self.keys = tuple(str(key).strip() for key in keys if str(key or "").strip())
        self._title = title
        self._body = body
        self.advance = advance if advance in (ADVANCE_MANUAL, ADVANCE_CLICK) else ADVANCE_MANUAL
        self.signal = str(signal or "")
        self.tab_index = tab_index
        self.wait = bool(wait)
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
            "今どの工程なのかと、その進み具合が出ます。\n"
            "進捗が止まって見えても、クルクル回っているあいだは動いています。"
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


# ------------------------------------------------------------------
# C2 アーカイブ切り抜き用の使い方 (実行まで) — 画面: メイン画面 / アーカイブ用タブ
#
# resolve §4.2 C2 の 8 段。機能が無効 (archive.enabled = false) の環境では
# タブが案内文だけになるため、**章ごと出さない**。
#
# 入力ソース (ローカル動画 / Twitch VOD) で画面の部品が入れ替わるため、
# 出ていない段は黙って飛ばされる (§5.3)。どちらのモードでも筋は通る。
# ------------------------------------------------------------------
_ARCHIVE_STEPS = (
    Step(
        keys=("main.tab_bar",),
        tab_index=1,
        advance=ADVANCE_CLICK,
        title=lambda: tr("長い配信から切り抜く"),
        body=lambda: tr(
            "配信アーカイブ (Twitch の VOD など) から見どころを探すときは、"
            "こちらのタブを使います。\n"
            "まだ開いていなければ、タブを押して切り替えてください。"),
    ),
    Step(
        keys=("archive.mode_combo",),
        title=lambda: tr("どこから取り込むか"),
        body=lambda: tr(
            "手元にある動画を使うか、Twitch の VOD をそのまま取り込むかを選びます。\n"
            "選んだ中身に合わせて、下の欄が入れ替わります。"),
    ),
    Step(
        keys=("archive.login_button", "archive.vod_combo"),
        title=lambda: tr("自分の VOD を一覧から選ぶ"),
        body=lambda: tr(
            "Twitch にログインすると、自分の配信アーカイブが一覧に出ます。"
            "配信に付けたマーカーも使えます。\n"
            "他の人の配信は対象外です。"),
    ),
    Step(
        keys=("archive.input_edit", "archive.browse_button",
              "archive.chat_browse_button"),
        title=lambda: tr("手元の動画を使うとき"),
        body=lambda: tr(
            "動画のファイルを指定します。コメントの JSON があれば一緒に選べます"
            "(無くても採点できます)。\n"
            "コメントがあると、盛り上がりの判定が当たりやすくなります。"),
    ),
    Step(
        keys=("archive.silence_cut_check",),
        title=lambda: tr("無音カットをするか"),
        body=lambda: tr(
            "切り抜いた区間から、黙っているところを詰めるかどうかを決めます。\n"
            "あとから切り抜き編集画面で、区間ごとに変えることもできます。"),
    ),
    Step(
        keys=("archive.analyze_button",),
        title=lambda: tr("採点を始める"),
        body=lambda: tr(
            "押すと、VOD の取得 → 採点 → 文字起こし の順に進み、"
            "終わると切り抜き編集画面が開きます。\n"
            "長い配信では時間がかかります。ここでは押さなくて大丈夫です。"),
    ),
    Step(
        keys=("archive.clear_sources_button",),
        title=lambda: tr("取得データの片付け"),
        body=lambda: tr(
            "取り込んだ配信は 1 本で 10〜25 GB になります。\n"
            "使い終わったら、ここから消して空きを取り戻せます。"),
    ),
    Step(
        keys=("archive.resume_row",),
        title=lambda: tr("アーカイブ用の「続きから」"),
        body=lambda: tr(
            "切り抜きのプロジェクトは、こちらの「続きから」で開き直します。\n"
            "クリップ用のプロジェクトとは別の一覧です。"),
    ),
)


# ------------------------------------------------------------------
# C3 設定画面 — 画面: メイン画面 → 設定画面
#
# resolve §4.2 C3。段 1 で本人に歯車を押してもらい、開いた**設定画面の上へ
# オーバーレイを移して**続ける (窓をまたぐ章はこれだけ)。
#
# 字幕タブの中身 (文字色・フォント追加) を見せるため、設計の 6 段に
# 「字幕タブを押す」段を 1 つ足して 7 段にしてある (2026-12-09 / §4.2 の補足)。
# タブをこちらで勝手に切り替えないのは、§1.3「操作を奪わない」に合わせるため。
# ------------------------------------------------------------------

# 設定画面の「チュートリアル」タブの番号を返す (ぼかしタブの有無で動く / §5.4)
def _tutorial_tab_index(tab_bar):
    index = getattr(tab_bar.window(), "_tutorial_tab_index", -1)
    return index if index is not None and index >= 0 else None


_SETTINGS_STEPS = (
    Step(
        keys=("main.settings_button",),
        advance=ADVANCE_CLICK,
        title=lambda: tr("設定はここから"),
        body=lambda: tr(
            "歯車はタブの外 (右上) にあり、どちらのタブからでも開けます。\n"
            "テロップの色・フォント・保存先はすべてこの中です。\n"
            "押して開いてみてください。"),
    ),
    Step(
        keys=("settings.tab_bar",),
        wait=True,
        title=lambda: tr("設定の地図"),
        body=lambda: tr(
            "一般は保存先と出力、字幕はテロップの見た目、縦動画・アーカイブ・ぼかしは"
            "それぞれの機能、アカウントはログインとポイントです。\n"
            "一番右が、現在見ているチュートリアルです。"),
    ),
    Step(
        keys=("settings.tab_bar",),
        tab_index=1,
        advance=ADVANCE_CLICK,
        title=lambda: tr("テロップの見た目は「字幕」"),
        body=lambda: tr(
            "テロップの色・フォント・位置は、すべて字幕タブに集まっています。\n"
            "まだ開いていなければ、タブを押して開いてください。"),
    ),
    Step(
        keys=("settings.subtitle.color_edit", "settings.subtitle.sub_color_edit",
              "settings.subtitle.comment_color_edit"),
        title=lambda: tr("文字の色をまとめて変える"),
        body=lambda: tr(
            "配信者・サブ・コメントの色を、ここで一括して決められます。\n"
            "1 本ずつの色は Timeline 編集画面で上書きできます。"),
    ),
    Step(
        keys=("settings.subtitle.font_add", "settings.subtitle.font_combo"),
        title=lambda: tr("フォントを足す"),
        body=lambda: tr(
            "手元のフォント ([.ttf] [.otf] [.ttc]) を取り込んで、一覧から選べるようにします。\n"
            "取り込んだフォントは書き出しにもそのまま使われます。"),
    ),
    Step(
        keys=("settings.save_button",),
        title=lambda: tr("変更は「保存」で決まる"),
        body=lambda: tr(
            "設定を変えたら、最後にこのボタンを押してください。\n"
            "押すまでは反映されません。"),
    ),
    Step(
        keys=("settings.tab_bar",),
        tab_index=_tutorial_tab_index,
        title=lambda: tr("この案内はここから"),
        body=lambda: tr(
            "この「チュートリアル」タブから、章ごとにもう一度見られます。\n"
            "最初からやり直すこともできます。"),
    ),
)


# ------------------------------------------------------------------
# C4 Timeline 画面の使い方 — 画面: Timeline 編集画面 (予約で出す)
#
# resolve §4.2 C4 の 14 段。長い処理の直後に開く画面なので、
# 予約 (pending_chapters) から**最初に開いた 1 回だけ**出す (§4.3)。
#
# 段 7〜9・11 は設計では `timeline.track_header.s1` のようにトラック 1 本ずつを
# 指していたが、ヘッダは 1 枚の部品が全トラックを描いており、1 本ずつの部品は無い。
# ヘッダ全体 (`timeline.track_header`) を指し、文言でどのトラックかを言う。
# ------------------------------------------------------------------
_TIMELINE_STEPS = (
    Step(
        keys=("timeline.preview",),
        title=lambda: tr("上はプレビュー"),
        body=lambda: tr(
            "再生ヘッドが置かれている時点でのプレビューを表示しています。\n"
            "テロップや画像は、プレビュー画面上をドラッグして置き場所を決められます。"),
    ),
    Step(
        keys=("timeline.view",),
        title=lambda: tr("下が Timeline"),
        body=lambda: tr(
            "上から字幕 (S1…)、本編 (V1)、音声 (A1)、効果音 (SE1…) の順に並んでいます。\n"
            "各ノードはドラッグで動かせます。"),
    ),
    Step(
        keys=("timeline.view",),
        title=lambda: tr("[W] で切る"),
        body=lambda: tr(
            "再生ヘッドのところでクリップを 2 つに分けます。\n"
            "まずここで切って、要らない方を消すのが基本の流れです。"),
    ),
    Step(
        keys=("timeline.view",),
        title=lambda: tr("[A] と [D] で詰めて消す"),
        body=lambda: tr(
            "[A] で再生ヘッドより前、[D] で後ろを消し、空いた分だけ後ろが詰まります。\n"
            "再生ヘッドがクリップの上にあるときだけ効きます。"),
    ),
    Step(
        keys=("timeline.view",),
        title=lambda: tr("[Delete] で選んだところを消す"),
        body=lambda: tr(
            "選んでいるクリップを消して、後ろを詰めます。\n"
            "[BackSpace] なら、空白を残したまま消します。"),
    ),
    Step(
        keys=("timeline.inspector",),
        title=lambda: tr("テロップを直す"),
        body=lambda: tr(
            "クリップを選ぶと、ここで本文・フォント・大きさ・文字寄せ・"
            "アニメーション (12 種 + フェード)・文字色と縁の色を変えられます。"),
    ),
    Step(
        keys=("timeline.track_header",),
        title=lambda: tr("トラックを移すと役割が変わる"),
        body=lambda: tr(
            "テロップをコメント用のトラック (既定 S2) へ落とせばコメント、"
            "サブ色のトラック (既定 S3) へ落とせばサブになります。\n"
            "落とす場所を変えるだけで見た目が切り替わります。"),
    ),
    Step(
        keys=("timeline.track_header",),
        title=lambda: tr("字幕トラックは増やせる"),
        body=lambda: tr(
            "ヘッダを右クリックすると、字幕トラックを足したり消したりできます。"),
    ),
    Step(
        keys=("timeline.track_header",),
        title=lambda: tr("トラックごとの文字色"),
        body=lambda: tr(
            "ヘッダの色見本が、そのトラックのテロップの色です。\n"
            "クリップ個別に色を決めていなければ、この色が使われます。"),
    ),
    Step(
        keys=("timeline.zoom_out_button", "timeline.zoom_in_button",
              "timeline.zoom_fit_button"),
        title=lambda: tr("時間軸の拡大・縮小"),
        body=lambda: tr(
            "[-] [+] [全体] のほか、[Ctrl] を押しながらホイールでも変えられます。\n"
            "細かく切るときは拡大、全体を見るときは「全体」です。"),
    ),
    Step(
        keys=("timeline.track_header",),
        title=lambda: tr("効果音はドラッグ&ドロップ"),
        body=lambda: tr(
            "音のファイルを効果音トラック (SE1…) へ落とすと、落とした時刻に置かれます。\n"
            "音量はクリップを選んでインスペクタから変えられます。"),
    ),
    Step(
        keys=("timeline.view",),
        title=lambda: tr("画像や動画も足せる"),
        body=lambda: tr(
            "ファイルをオーバーレイのトラック (V2 以上) へ落とすと重ねられます。\n"
            "プレビューの中で四隅をつかめば、大きさも変えられます。"),
    ),
    Step(
        keys=("timeline.help_button",),
        title=lambda: tr("もっと詳しくは [?]"),
        body=lambda: tr(
            "操作の一覧と、キーの割り当てがまとまっています。"),
    ),
    Step(
        keys=("timeline.decide_button", "timeline.save_button"),
        title=lambda: tr("「決定」で書き出し"),
        body=lambda: tr(
            "「決定」を押すと、この内容で動画を書き出します。\n"
            "「保存」しておけば、閉じても「続きから」で再開できます。"),
    ),
)


# ------------------------------------------------------------------
# C5 切り抜き編集画面の固有機能 — 画面: 切り抜き編集 (アーカイブ Timeline・予約)
#
# resolve §4.2 C5 の 5 段。Timeline の共通部分は C4 が受け持つので、
# ここは**アーカイブ切り抜きにしか無いもの**だけを扱う。
# 最後の段は指す部品を持たない (吹き出しだけ / §5.4)。
# ------------------------------------------------------------------
_ARCHIVE_TIMELINE_STEPS = (
    Step(
        keys=("archive_timeline.clip_combo",),
        title=lambda: tr("クリップを切り替える"),
        body=lambda: tr(
            "採点で見つかった候補が並んでいます (開始・終了の時刻と点数)。\n"
            "選ぶと、その 1 本が下の Timeline に出ます。"),
    ),
    Step(
        keys=("archive_timeline.score_graph", "archive_timeline.graph_toggle"),
        title=lambda: tr("採点グラフ"),
        body=lambda: tr(
            "配信のどこが盛り上がったかの山です。候補はこの山から選ばれています。\n"
            "[G] で出し入れできます。"),
    ),
    Step(
        keys=("archive_timeline.section_button",),
        title=lambda: tr("候補を自分で足す"),
        body=lambda: tr(
            "採点が拾わなかったところは、元動画の区間を指定して足せます。\n"
            "元動画の時系列へ入り、既にある候補と重なれば 1 つにまとまります。"
            "区間ごとに無音カットの有無も選べます。"),
    ),
    Step(
        keys=("timeline.view",),
        title=lambda: tr("縦動画のプロジェクトを作る"),
        body=lambda: tr(
            "クリップをいくつか選んで右クリックすると、"
            "「選んだクリップから縦動画プロジェクトを作成...」が出ます。"),
    ),
    Step(
        title=lambda: tr("作った縦動画はどこに出るか"),
        body=lambda: tr(
            "縦動画のプロジェクトは、クリップ用タブの「続きから」に出ます。\n"
            "素材は元の配信アーカイブへ張り替わるので、あとから開き直せます。"),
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
    CHAPTER_ARCHIVE: Chapter(
        CHAPTER_ARCHIVE,
        lambda: tr("アーカイブ切り抜き用の使い方"),
        _ARCHIVE_STEPS,
        screen=lambda: tr("メイン画面 / アーカイブ切り抜き用タブ"),
        window_key="main.window",
        # 機能が無効ならタブが案内文だけになるので、章ごと出さない (§4.2)
        require=lambda s: bool((s or {}).get("archive", {}).get("enabled", True)),
    ),
    CHAPTER_SETTINGS: Chapter(
        CHAPTER_SETTINGS,
        lambda: tr("設定画面の使い方"),
        _SETTINGS_STEPS,
        screen=lambda: tr("メイン画面 → 設定画面"),
        window_key="main.window",
    ),
    CHAPTER_TIMELINE: Chapter(
        CHAPTER_TIMELINE,
        lambda: tr("Timeline 編集画面の使い方"),
        _TIMELINE_STEPS,
        screen=lambda: tr("Timeline 編集画面"),
        window_key="timeline.window",
    ),
    CHAPTER_ARCHIVE_TIMELINE: Chapter(
        CHAPTER_ARCHIVE_TIMELINE,
        lambda: tr("切り抜き編集画面の固有機能"),
        _ARCHIVE_TIMELINE_STEPS,
        screen=lambda: tr("切り抜き編集画面"),
        window_key="archive_timeline.window",
        # アーカイブ機能が無効なら、この画面自体が開かない (§4.2 C2 と同じ)
        require=lambda s: bool((s or {}).get("archive", {}).get("enabled", True)),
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
