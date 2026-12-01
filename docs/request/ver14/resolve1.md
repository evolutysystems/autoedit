# ver14 resolve1 — 自動テロップ出力の改善 (設計)

要望: `docs/request/ver14/request1.md` / 根拠の実測: `docs/analyze/20261129_editor_fixes.md`
作成: 2026-11-30 / 対象 v1.8.6

**実装状況 (2026-11-30)**: R1 / R2 / R4 / R5 / R6 を実装した (利用者の指示)。
**R3 (孤立テロップの吸収) は実装しない**。R1+R2 の効果をログで測ってから判断する。
設計時の見込みと実装で違えた点は §1.2 / §2.2 / §4.2 / §13 に実測つきで残した。
現行仕様への反映先は **`docs/design/design.md` の付録 B (AI 処理 / 採否未定)** である
(本文へは入れない。利用者の指示で「将来使うか分からないので分けておく」)。

---

## 0. 直す順番と依存

```
R1 間を「実効の間」で測る        ← ここが本体。A の原因そのもの
      ↓ (R1 を入れると残る割れが「カット頭での語の分断」だけになる)
R2 区切りを文節境界まで戻す
      ↓ (R1+R2 で取りこぼした断片だけが残る)
R3 孤立テロップを隣へ吸収する    ← 安全網。効果はログで測る

R4 読み上げコメントの自動判定    ← R1 と独立 (ただし R1 後の本文でないと一致率が落ちる)
R5 コメント役割の折り返し幅      ← 独立
R6 AI 差分の取りこぼし           ← 独立。次回の効果測定に必要なので R1 と同時に入れる
```

R1〜R3 はすべて `src/modules/subtitle_generator.py` の
`regroup_items_by_length()` とその前後で閉じる。**通常の 1 本編集も通る道**であるため、
**挙動が変わるのは「無音カットで実際に無音を取り除いた箇所」だけ**になるよう設計する
(§1.4 回帰の範囲)。

---

## 1. R1 — 語の間を「実効の間」で測る

### 1.1 何が壊れているか

`regroup_items_by_length()` (`subtitle_generator.py:2513`) は語の間 (`pause`) を
**素材時間**で測っている。

```python
pause = (float(word["start"]) - last_end) if last_end is not None else 0.0
far    = max_cut_gap_sec     > 0 and pause >  max_cut_gap_sec
paused = split_min_pause_sec > 0 and pause >= split_min_pause_sec
glued  = merge_max_pause_sec > 0 and pause <  merge_max_pause_sec
torn   = split_max_pause_sec > 0 and pause >= split_max_pause_sec
if over or far or torn or (enough and soft):
```

`torn` は**下限文字数 (`enough`) で塞げない絶対の区切り**である。
ところが**無音カットで取り除かれた無音も `pause` に入る**ため、
**視聴者には存在しない間**で切ってしまう。

既定値がこの事故を確実に起こす組み合わせになっている。

| 設定 | 既定 | 意味 |
|---|---|---|
| `silence_cut`（音量解析由来の最小無音） | **0.60s** | これ以上の無音を取り除く |
| `subtitle.split_max_pause_sec` | **1.0s** | 語間がこれ以上なら下限未達でも必ず切る |

つまり**1 秒以上の無音を取り除いたカット境界では、必ず `torn` が立つ**。
今回の実測では 1 クリップあたり無音 27〜35 件が取り除かれており、
結果として AI 版 S1 56 本のうち **35 本 (62%) が下限 16 文字未満**、最短 0.11 秒、
4 文字以下が 8 本になった (`docs/analyze/20261129_editor_fixes.md` §4)。

切る位置は語 (= faster-whisper の word トークン) の境界であり、日本語では
1〜2 文字の粒度しかない。そのため切り口が**語の途中**に落ちる。

```
  0.000 +0.33 | 暑い今日        ← 「暑い」で切るべき所が 1 語ぶん後ろへずれる
  0.333 +1.39 | からね          ← 「今日」を前へ取られた残り
190.811 +0.30 | フロ
191.108 +3.74 | ントウィングないやんあ
```

これは `docs/error/20261125c/resolve.md §3` と同じ原因であり、
そこでは**実装を見送った** (症状が 3 本の割れだったため)。本設計で撤回する。

### 1.2 実効の間で測る

取り除かれた無音を引いた**実効の間** (= Timeline 上で実際に空く時間) で判定する。
`keep_segments` は既に引数で受けており、`_resolve_word_cut()` が同じ列を `cursor` で
走査しているため、新しい入力は要らない。

```python
# 2 つの素材時刻の間に「残っている」時間の合計を返す (= Timeline 上の間)。
# keep_segments は時間順。cursor から前へ走るだけで足りる (R1 / ver14 resolve1 §1.2)。
def _kept_between(keep_segments, start, end, cursor=0):
    if end <= start:
        return 0.0
    segments = keep_segments or []
    total = 0.0
    for index in range(max(int(cursor), 0), len(segments)):
        seg_start, seg_end = segments[index]
        if seg_end <= start:
            continue
        if seg_start >= end:
            break
        total += min(seg_end, end) - max(seg_start, start)
    return total
```

`cursor` には**直前語が属したカット番号** (`last_cut`) を渡す。直前語の終了は
そのカットの中にあるため、それより前のカットはすべて `seg_end <= start` で
読み飛ばせる。語ごとに列の頭から走らせない (語 × カットの総当たりを避ける)。

判定の基準をこう分ける。

| 判定 | 変更前 | 変更後 | 理由 |
|---|---|---|---|
| `torn` (絶対に切る) | 素材の間 | **実効の間** | 視聴者に無い間で切らない |
| `paused` (間で切る) | 素材の間 | **実効の間** | 同上 |
| `glued` (間が無いので繋ぐ) | 素材の間 | **実効の間** | 同上 |
| `far` (`max_cut_gap_sec`) | 素材の間 | **変えない** | これは「**取り除かれた量**がこれを超えたら文脈が切れた」という設定であり、消えた量を見るのが定義 (既定 0 = 無効) |

### 1.3 設定 (`subtitle.pause_basis`)

ハードコード禁止の決まり (`docs/CLAUDE.md`) に従い、切り替えを置く。

| キー | 既定 | 値 |
|---|---|---|
| `subtitle.pause_basis` | `"effective"` | `"effective"` = 実効の間で測る (本設計) / `"source"` = 従来どおり素材時間で測る |

`DEFAULT_SETTINGS`（`src/settings/settings_window.py` の `subtitle` ブロック、
`split_max_pause_sec` の隣）へ追加する。UI には出さない (同ブロックの
`subtitle_unit` などと同じ扱い)。

### 1.4 回帰の範囲

**無音カットで実際に無音が取り除かれた箇所でだけ**挙動が変わる。
`keep_segments` が連続している (カットしていない) 場合は実効の間 = 素材の間であり、
**従来と完全に同じ**。

* 影響する: アーカイブ切り抜き / 無音カット ON の通常編集
* 影響しない: 無音カット OFF の書き出し、`subtitle_unit = "cut"` / `"segment"`、既存テスト
* `pause_basis = "source"` にすれば完全に従来へ戻せる

---

## 2. R2 — 区切りを文節境界まで戻す

### 2.1 何が足りないか

文節境界への戻し (`_phrase_carry`) は**上限超過のときだけ**掛かっている。

```python
keep = (_phrase_carry(buf, wrap) if over and split_on_phrase_boundary else 0)
```

R1 を入れると幻の `torn` は消えるが、**カット頭での分断**が残る。
`crossed`（別のカットへ移った）は `enough`（下限達成）と組んで切るため、
下限を満たした長いテロップの末尾で語が割れる。

```
s19 目標速度とラインまでの距離が表示されるからよく見るんだゲ   (26 文字 / crossed で切った)
s20 ームの指示無視か
```

### 2.2 どこで戻すか

**実効の間が無い区切りでだけ**戻す。実効の間がある所 (`paused` / `torn`) で戻すと、
本文が「間」をまたいで移動し、音と合わなくなる。

```python
# G3 拡張 (ver14 resolve1 §2.2): 間が無いのに切る区切り (上限超過・カット頭・
# 認識セグメント境界) では文節境界まで戻す。
boundary_break = ((crossed or boundary)
                  and not paused and not ended
                  and not torn and not far)
carry_here = over or (boundary_break and carry_on_boundary_break)
keep = (_phrase_carry(buf, wrap) if carry_here and split_on_phrase_boundary else 0)
```

**設計時のしきい値での判定はやめた。** 当初は `eff_pause` を
`merge_max_pause_sec` と比べる形で書いていたが、`soft` は既に
「`eff_pause >= merge_max_pause_sec`」(= `glued` でない) を含むため、
**ちょうど等しいときしか成立しない**条件になっていた。
見たいのは「間ではなく境界で切った」ことなので、区切りの**理由**で分ける。

| 区切りの理由 | 戻すか | なぜ |
|---|---|---|
| `over` (上限超過) | 戻す | 従来の G3 |
| `crossed` (カット頭) | 戻す | 間が無いのに切っている。実測の症状はここ |
| `boundary` (認識セグメント境界) | 戻す | 同上 |
| `paused` / `torn` (実効の間がある) | 戻さない | 本文が間をまたいで動くと音と合わない |
| `ended` (文末記号) | 戻さない | 既に切り口が整っている |
| `far` (取り除いた無音が長い) | 戻さない | 文脈が切れている |

実測の形で確かめた結果 (`tests/test_subtitle_phrase_carry.py`):

```
直す前: …表示されるからよく見るんだゲ / ームの指示無視か
直した後: …表示されるからよく見るんだ   / ゲームの指示無視か
```

なお R1 を入れると、カット頭で**実効の間が 0** の所は `glued` となって
そもそも切れない (1 本に繋がる)。R2 が効くのは実効の間が
`merge_max_pause_sec` 以上 `split_min_pause_sec` 未満 (既定 0.20〜0.35 秒) の
カット頭と認識セグメント境界である。

| キー | 既定 | 値 |
|---|---|---|
| `subtitle.carry_on_boundary_break` | `true` | カット頭・認識セグメント境界で切るときも文節境界まで戻す。`false` で従来 (上限超過のみ) |

`_phrase_carry()` は既存 (BudouX の文節境界まで末尾の語を次のテロップへ繰り越す)。
BudouX を読めない環境では既存どおり `0` を返すため、自動で従来挙動へ落ちる。

---

## 3. R3 — 孤立テロップを隣へ吸収する (安全網) — **実装しない**

2026-11-30、利用者の指示で **R3 は実装しない**ことにした。
R1+R2 で語の途中の割れが消えるため、残る短いテロップは「認識結果そのものが
短い」ものだけになる。編集者は短いテロップ自体を好んで使っている
(完成版 S1 86 本の 74% が 16 文字未満) ので、**次の 1 本で実際に何件残るかを
測ってから**判断する。`subtitle.orphan_merge_max_chars` も追加しない。

以下は将来やるときのための設計として残す。

### 3.1 方針

R1+R2 で大半は消えるが、認識結果そのものが短い場合 (`あ` `や` `で`) は残る。
**実効の間が無い隣**へ吸収する後処理を 1 段だけ入れる。
編集者は短いテロップ自体は好んで使っている (完成版 S1 86 本の 74% が 16 文字未満) ため、
**下限文字数まで無理に伸ばすのではなく、「間の無い断片」だけを寄せる**。

### 3.2 実装

`regroup_items_by_length()` の直後、`map_items_to_timeline()` の前に挟む。

```python
# 孤立した断片を隣のテロップへ寄せる (R3 / ver14 resolve1 §3)
#
# 条件は 3 つすべて。
#   ① 本文が orphan_max_chars 以下
#   ② 隣との実効の間が merge_max_pause_sec 未満 (= Timeline 上で間が無い)
#   ③ 寄せたあとも上限 (max_chars / 実寸 / 行数) に収まる
# 寄せ先は後ろを優先する (日本語の断片は語頭が残りやすい)。後ろが無理なら前。
# words / start / end / word_confidence は _item_from_words と同じ規則で作り直す。
def absorb_orphan_items(items, keep_segments, wrap=None, measure=None,
                        max_chars=40, orphan_max_chars=0,
                        merge_max_pause_sec=0.0, max_lines=0):
    ...
    return items, absorbed
```

| キー | 既定 | 値 |
|---|---|---|
| `subtitle.orphan_merge_max_chars` | `4` | この文字数以下のテロップを、間が無い隣へ寄せる。`0` で無効 |

ログ (吸収が起きたときだけ):

```
[INFO] src.modules.subtitle_generator: 孤立テロップを隣へ寄せました: 6 件 (上限 4 文字)
```

---

## 4. R4 — 配信者が読み上げたチャットを自動でコメント枠にする

### 4.1 根拠

完成版の S2 コメント 14 本は**全部 `chat_<id>.json` に在る文**で、
13 本は S1 のテロップを移して本文を差し替えたものだった。
チャットは**取得済み・時刻付き・94 件**で、採点と AI 文脈では既に使っている
(`src/archive/comment_source.py`) が、**テロップには一切使っていない**。

さらに読み上げの文字起こしは外していることが多く、チャット本文を当てれば
**テロップの単位だけでなく誤認識そのものが直る**。

```
チャット 101s  f1になると自分のチーム作れますよ
AI 版   s11    1になると十分なチーム作れますよご視聴ありがとうございました
```

一方、**素朴な文字列一致は誤検出する**。完成版 S1 に残っている
`あ` `あと5秒` `フロントウィングないやん` はチャットと同文/類似だが配信者自身の発話である。
→ 最低文字数・時刻窓・1:1 の確定で落とす。

### 4.2 新モジュール `src/archive/comment_match.py`

外部依存なし (標準 `difflib` / `unicodedata`)。`comment_source` と同じ分担 (純粋 Python)。

```python
# 配信者が読み上げたチャットを探す (ver14 resolve1 §4)
#
# items    : テロップ (素材時間 / regroup 後)
# comments : comment_source.normalize_comments 済みのコメント
# origin   : 素材の先頭が VOD の何秒か (clip_writer が cut_origin.measure で実測した値)
# 戻り値  : [{"index", "text", "offset_sec", "ratio", "user"}] (items の index 昇順)
def find_read_aloud(items, comments, origin_sec, cfg):
    ...
```

**比較キーの作り方** (本文は書き換えない / 比較のためだけに作る)

1. 絵文字 (emote) の fragment を落とした本文を使う → `comment_source` の正規化レコードへ
   **`text_plain` を追加**する (`_normalize_twitchdl_comment` で emote 付き fragment の
   `text` を除いて組む)。無い古いデータでは `text` へフォールバックする
2. `unicodedata.normalize("NFKC", s)` → 小文字化
3. 空白・`！？。、，,.`・`笑ｗw` を除去
4. テロップ側は `\N` (改行) を除去してから同じ処理

**一致度の測り方 (2026-11-30 の実測で設計から変えた)**

`SequenceMatcher.ratio()` は**両方の長さで割る**ため、読み上げの前後に配信者の
地の発話が付いているだけで値が落ちる。読み上げの判定で知りたいのは
「チャットの文が喋られたか」であり、テロップ側の余りは減点の材料にならない。
そこで

```
一致度 = (一致した文字数の合計) / (チャット側の比較キーの長さ)
```

で測る (`comment_match.contained_ratio`)。

実測 (AI 版 S1 56 本 × チャット 94 件 / 完成版のコメント枠 14 本を答えにした):

| しきい値 | `ratio()` の候補 | この式の候補 | 明らかな誤検出 |
|---|---|---|---|
| 0.50 | 7 本 | 11 本 | `チームたつみっく` / `ガチじゃないすか` など 3 本 |
| **0.60** | 3 本 | **8 本** | **0 件** |
| 0.72 | 3 本 | 5 本 | 0 件 |
| 0.85 | 2 本 | 3 本 | 0 件 |

```
チャット「てか、メニュー曲が映画のやつなんですね」
テロップ「メニュー曲が映画のやつなんですね多分ねそれね」
   ratio() 0.80 / この式 0.89
```

**既定は 0.60 にした** (設計時は 0.72)。0.60 で拾える 8 本はすべて読み上げで、
明らかな誤検出は 0.50 以下にしか出ない。既定が `mark` (印だけ) なので
**拾い漏らす方が損** (1 本ぶん打ち直しが残る) という判断である。
自動で当てる `apply_min_ratio` は 0.85 のまま (そこに残る 3 本は全部読み上げ)。

なおこの実測は **R1 より前の本文** (語の途中で割れたテロップ) に当てた値である。
R1+R2 でテロップの単位が整うと一致度は上がるため、
次の 1 本で候補の的中率を見てしきい値を見直す。

**一致の条件** (すべて満たすこと)

| 条件 | 既定キー | 既定値 |
|---|---|---|
| 一致度 (上の式) が以上 | `comment_match.min_ratio` | `0.60` |
| 比較キーの長さ (両側) 以上 | `comment_match.min_chars` | `8` |
| チャット時刻が発話の何秒前までか | `comment_match.window_before_sec` | `180` |
| チャット時刻が発話の何秒後までか | `comment_match.window_after_sec` | `20` |
| 1 つのチャットを 2 本のテロップに当てない | — | 類似度の高い順に貪欲に 1:1 で確定 |

`min_chars = 8` と時刻窓で、`あ` (1 文字) と `あと5秒` (4 文字) は落ちる
(どちらも配信者自身の発話)。完成版のコメント枠 14 本のうち 6 本は
**AI 版に存在しないセクション** (編集者が後から足した区間) にあり、
AI 版には文字起こしそのものが無いため今回の実測では測れない。
`コンマでしょ？` (一致度 0.50) と `8億とか10億` (0.25) は編集者の言い換えであり、
自動では拾えない (拾わないほうがよい)。

### 4.3 当て方 (`comment_match.mode`)

| 値 | 挙動 |
|---|---|
| **`"mark"` (既定)** | テロップへ `comment_candidate = {"text","offset_sec","ratio","user"}` を**付けるだけ**。編集画面がコメント候補として示し、利用者が確定すると本文をチャット原文へ差し替えて `role=comment` (S2) へ移す |
| `"apply"` | 準備の段で本文を差し替え、`role=comment` で S2 へ置く。`min_ratio` は別値 (`apply_min_ratio` 既定 `0.85`) を使う |
| `"off"` | 何もしない |

**既定を `mark` にする理由**: 誤検出が 1 本混ざると配信者の発言がコメント枠になり
意味が壊れる。編集者は今回も手で移していたので、**打ち直しが「確定」に変わるだけで
工数は十分に落ちる**。`apply` は十分な実績が出てから既定を変える。

### 4.4 どこから呼ぶか / コメントの入手経路

`clip_writer.prepare_one_clip()` (`src/archive/clip_writer.py:674`) が字幕を作るため、
ここへ `comments=None` キーワードを足して渡す。`origin_sec` は同関数が
`cut_origin.measure()` で実測している値をそのまま使う (素材内の秒 → VOD の秒の原点)。

| 呼び出し元 | コメントの取り方 |
|---|---|
| 初回構築 (`archive_tab` → `pipeline`) | 既に `comment_source.load_comments()` 済みの配列をそのまま渡す |
| 編集画面からのセクション追加 (`archive_timeline_dialog.py:1151`) | VOD のパスと `source.archive.vod_source.video_id` からチャット JSON のパスを組み、`comment_source.load_comments()` で読み直す。置き場の規則は既存 (`twitch_source` が `chat_{id}.json` を作り、`archive/config.py` の `_SOURCE_NAME_RE` が同じ名前を認めている) |
| 再開 (`project_resume`) | 同上 |

**新規ヘルパ**: `comment_source.chat_path_for(vod_path, video_id)` と
`comment_source.load_for_vod(vod_path, video_id)` を追加する
(読めなければ空配列 = 何もしない。採点と同じ「コメント無しで継続」方針)。

ログ:

```
[INFO] src.archive.comment_match: 読み上げコメントの候補: 6 件 / チャット 94 件 (類似 0.72 以上)
```

### 4.5 チャットを時刻で置くだけの案は採らない

今回のコメント枠は**配信者が読み上げた瞬間**に置かれていた
(例: チャット 76s の `そんなf2ドライバーおらん笑` は、配信者が読み上げた VOD 110.5s の
テロップとして置かれている = 34 秒の差)。
チャット時刻にそのまま並べると、**喋っていない所にコメントが流れる**。
時刻だけで置くのは本要望の対象外とする (将来やるなら別トラックの「流れるコメント」機能)。

---

## 5. R5 — コメント役割の折り返しを実効幅で行う

### 5.1 何が壊れているか

```
17:37:12 [WARNING] src.modules.comment_decor: コメント背景がキャンバスに収まらないため
         詰めました (推定幅 2018px / 使える幅 1920px)
```

`comment_decor._bg_box()` は**箱だけ**を `canvas_w` へ詰める (文字位置は ASS が決める) ため、
**文字が箱から出たまま焼き込まれる**。既往は `docs/error/20261023/`。

原因は折り返しの幅。`build_text_measure()` はキャンバス幅から 1 行の上限を出すが
(今回のログでは `1 行 1820px`)、コメント役割の文字は `comment_margin_l = 240` から始まり
右余白 `comment_margin_r = 40` を残すため、**実効幅は 1640px しかない**。

### 5.2 直し方

コメント役割用の物差しを 1 つ増やす。幅は設定から計算する (ハードコード禁止)。

```
comment_text_width = canvas_w - comment_margin_l - comment_margin_r
                     - comment_bg_padding_px * 2 - outline_bleed
```

`subtitle_generator` が役割ごとに物差しを選べるよう、`build_text_measure()` へ
`role` (既定 `None` = 従来) を足し、`_ROLE_COMMENT` のときだけ上の幅を使う。
`wrap_mode = "length"` の環境では従来どおり文字数で折り返す (変更なし)。

警告自体は残す (余白設定を極端にした場合の保険)。

---

## 6. R6 — 手直しが AI 差分に残るようにする

### 6.1 穴 1: 最後の状態が記録されない

差分は `save_project()` (`src/gui/timeline/timeline_editor_dialog.py:1035` の
`_record_ai_learning`) でだけ取っている。**書き出し側の保存**
(`src/pipeline/pipeline_runner.py:493-498`「確定後の状態を上書き保存する」) は
`plan_diff.record_for_project()` を呼ばない。

今回は 19:42 の保存が最後の記録で、**20:15〜20:47 に置いた SE 10 本・オノマトペ 4 本・
テロップ作業が 1 行も残っていない**。

**直し**: `pipeline_runner` の確定後の保存の直後にも `record_for_project()` を呼ぶ。
失敗しても書き出しは続ける (既存の `_record_ai_learning` と同じ「学習は編集の邪魔をしない」方針)。
`plan_diff.save()` 側で**直前の記録と内容が同じなら書かない**ようにして、
保存のたびにファイルが増えるのを防ぐ。

### 6.2 穴 2: 種類が足りない

`src/ai/plan_diff.py` の kind には**テロップの追加・削除・役割変更が無い**
(`KIND_SUBTITLE_TEXT` / `_MOVE` / `_STYLE` だけ)。
そのため手で足した **55 本**と `S1→S2` の **13 件**が差分ゼロになっている。

**追加する kind**

| 定数 | 値 | いつ出るか |
|---|---|---|
| `KIND_SUBTITLE_ADD` | `subtitle_add` | 人手版にしかないテロップ (本文・役割・時刻を `human` へ) |
| `KIND_SUBTITLE_REMOVE` | `subtitle_remove` | AI 版にしかないテロップ |
| `KIND_SUBTITLE_ROLE` | `subtitle_role` | 同じテロップの `role` / 載っているトラックが変わった (`ai`/`human` に `role` と `track_id`) |

`_drop_singletons()` (1 件しかない kind を捨てる間引き) の対象から
`subtitle_add` / `subtitle_role` を外すかどうかは、件数が多いので現状のままでよい
(今回なら 55 件・13 件で間引きには掛からない)。

### 6.3 効果測定の指標

次に同じ作業をしたとき、この 4 つを比べれば改善が効いたか分かる。

| 指標 | 今回 (改善前) |
|---|---|
| `subtitle_text` の件数 / AI 由来の残存テロップ数 | 22 / 31 = **71%** |
| `subtitle_add` の件数 | (記録なし) 実測 55 |
| `subtitle_role` の件数 | (記録なし) 実測 13 |
| 下限文字数未満のテロップの割合 (AI 版) | **62%** (35/56) |

---

## 7. 設定の一覧 (追加分)

`src/settings/settings_window.py` の `DEFAULT_SETTINGS` と `src/settings/setting.json`
の両方へ入れる。UI には出さない。

```jsonc
"subtitle": {
  // 語間 (ポーズ) をどの時間で測るか (ver14 resolve1 §1.3)
  //   "effective" : 無音カットで取り除いた分を引いた実効の間 (= Timeline 上の間 / 既定)
  //   "source"    : 素材時間 (従来)。消えた無音も間として数える
  "pause_basis": "effective",
  // カット頭・認識セグメント境界で切るときも文節境界まで戻す (§2.2)
  "carry_on_boundary_break": true
},
"comment_match": {
  // 配信者が読み上げたチャットをコメント枠の候補にする (§4)
  //   "mark" : 候補の印だけ付ける (既定) / "apply" : 本文を差し替える / "off"
  "mode": "mark",
  "min_ratio": 0.6,
  "apply_min_ratio": 0.85,
  "min_chars": 8,
  "window_before_sec": 180,
  "window_after_sec": 20
}
```

`subtitle.orphan_merge_max_chars` (R3) は**追加していない** (§3)。

`comment_match` を `subtitle` の下に置かず独立させる理由: 入力がチャット (アーカイブ
固有) であり、`subtitle` は通常の 1 本編集でも読まれるブロックのため。

---

## 8. ログ (追加・変更)

```
# 変更 (基準を明記する / 既存行へ追記)
テロップ単位を再構成: 31 件 (下限 16 文字 / 上限 3640px / 間で切る 0.35s / 繋ぐ 0.20s / 間の基準=実効)
テロップの折り返しを実寸で行います: 1 行 1589px (フォント … / サイズ … / 役割 comment / G5)

# 追加
読み上げコメントの候補: 8 件 / チャット 94 件 (類似 0.60 以上)
clip3 読み上げコメントの候補 2 件 (本文を当てた 0 件 / mark)
差分は直前の記録と同じでした (書きません): …\ai\diffs\20261130-204815_….json
```

`孤立テロップを隣へ寄せました` は R3 を実装していないため出ない。

---

## 9. テスト

標準 `unittest` (`python -m unittest discover -s tests`)。

| ファイル | 観点 |
|---|---|
| `tests/test_subtitle_pause_basis.py` (新規 14 件) | ① 取り除いた無音を跨ぐ語が `torn` で切れない ② `keep_segments` が連続なら従来と完全一致 ③ `pause_basis="source"` で従来へ戻る ④ `far` は素材時間で判定されたまま ＋ `_kept_between` 単体 6 件・出荷する既定 |
| `tests/test_subtitle_phrase_carry.py` (新規 5 件) | ⑤ カット頭の分断 (`…よく見るんだゲ` / `ームの…`) が文節境界へ戻る ⑥ 実効の間がある区切りでは戻さない ＋ `carry_on_boundary_break=false` / `split_on_phrase_boundary=false` で従来へ戻る・上限超過の戻し (G3) の回帰 |
| `tests/test_comment_match.py` (新規 30 件) | ⑩ 読み上げの一致 (実測の形を固定データで) ⑪ `あ` / `あと5秒` が `min_chars` で落ちる ⑫ 時刻窓の外は一致しない ⑬ 1 つのチャットが 2 本に当たらない ⑭ emote だけのコメントは候補にならない ＋ 比較キー・`contained_ratio`・`mark`/`apply`/`off`・`text_plain`・`chat_path_for`・候補が保存に残ること |
| `tests/test_comment_bg_width.py` (既存に 5 件追加) | ⑮ コメント役割の折り返し幅が `margin_l/r` と padding を引いた値になる ⑯ 実測の 1 本が箱に収まる (`clamped=False`) ＋ 配信者側は従来と同一・背景 OFF・`wrap_mode="length"` |
| `tests/test_ai_plan_diff.py` (既存に 4 件追加 / 1 件差し替え) | ⑰ 人手版だけのテロップが `subtitle_add` になる ⑱ 役割変更が `subtitle_role` になる ⑲ 同内容の再保存で差分ファイルを増やさない ＋ `subtitle_remove`・無変更は差分ゼロ |

`tests/test_subtitle_orphan_merge.py` は R3 を実装していないため作らない。

回帰の確認 (**変更なしで通った**):
`test_subtitle_length_units.py` / `test_subtitle_cut_alignment.py` /
`test_subtitle_split_text.py` / `test_quality_resolve1.py` /
`test_error_20261125c_telop.py` / `test_archive_timeline.py` /
`test_archive_section_add.py` / `test_section_add_offset.py` /
`test_ver13_gap_restore.py` / `test_comment_decor.py` / `test_comment_placement.py`。

全体 (`python -m unittest discover -s tests`) は 3200 件。
残る 2 件の失敗は**この変更の前から失敗していたもの**である。

| 失敗 | 内容 |
|---|---|
| `test_ai_config.test_setting_json_matches_default_settings` | `setting.json` の `ai.enabled=true` と `DEFAULT_SETTINGS` の `False` が食い違っている (本件とは無関係) |
| `test_updater_verify.test_hash_mismatch_removes_file` | 以前の実行が残した一時フォルダを数えている (環境の残り物) |

---

## 10. 採らなかった案

| 案 | 却下理由 |
|---|---|
| `split_max_pause_sec` を上げる / 0 にする | カットしていない素材で「17 文字 76.8 秒」の退行が戻る (`docs/quality/kensyou`)。測り方が間違っているのであって、しきい値の問題ではない |
| 出来上がったテロップを後からまとめて結合する | 単語と本文の対応 (`_item_from_words`) が崩れる。原因の場所で直す。R3 は「間の無い断片だけ」に限った安全網として別に置く |
| 下限文字数 (16) まで必ず伸ばす | 編集者自身が短いテロップを多用している (完成版の 74% が 16 文字未満)。問題は長さではなく**切り口**である |
| 文字起こしを AI に直させる | `ai.plan.subtitle_mode = "key"` (本文と時刻は文字起こしのまま) の決定と衝突する (`docs/error/20261125c/resolve.md §2.5`)。原因は機械的なもので、AI を呼ぶ必要がない |
| チャットを時刻どおりに並べる | 読み上げとは最大数十秒ずれる (§4.5) |
| 読み上げコメントを既定で自動適用する | 誤検出 1 本で配信者の発言がコメント枠になる。まず `mark` で実績を取る |

---

## 11. 不明点 (推測で実装しないもの)

1. **`comment_candidate` を編集画面がどう見せるか**。テロップの信頼度
   (`word_confidence`) による色分けが既にあるため、同じ仕組みに相乗りできる見込みだが、
   見せ方 (アイコン / 右クリックの段 / インスペクタの行) は画面側の設計が必要。
   本設計では**データを持たせるところまで**を範囲とする。
2. **`apply` モードを既定にする判断**。`mark` で数本ぶんの実績 (候補の的中率) を
   `plan_diff` の `subtitle_role` 件数と突き合わせてから決める。
3. **Twitch 以外のチャット**。`comment_source` は twitch-dl 形式と内部形式の 2 つを
   吸収する作りだが、`text_plain` の作り方は twitch-dl の fragment 構造に依存する。
   他の取得方式が増えたときは正規化側で埋める。

---

## 12. 実装順と影響範囲 (実装済み / R3 を除く)

| 順 | 対象ファイル | 内容 |
|---|---|---|
| 1 | `src/modules/subtitle_generator.py` | R1 (`_kept_between` / 判定の基準) |
| 2 | `src/settings/settings_window.py` + `setting.json` | `subtitle.pause_basis` / `subtitle.carry_on_boundary_break` / `comment_match` ブロック |
| 3 | `src/modules/subtitle_generator.py` | R2 (`_phrase_carry` の適用範囲) |
| 4 | — | R3 は実装しない (§3) |
| 5 | `src/ai/plan_diff.py` + `src/ai/store.py` + `src/pipeline/pipeline_runner.py` | R6 (kind 追加 / 書き出し時の記録 / 同内容なら書かない。`store.latest_diff` を追加) |
| 6 | `src/archive/comment_match.py` (新規)<br>`src/archive/comment_source.py` / `clip_writer.py` / `timeline_builder.py`<br>`src/pipeline/ai_runner.py` / `src/gui/archive_tab.py` / `src/gui/timeline/archive_timeline_dialog.py` | R4 (読み上げ判定 / `text_plain` / `comments` の受け渡し / 候補を `origin` へ残す) |
| 7 | `src/modules/subtitle_generator.py`<br>`src/archive/clip_writer.py` / `src/gui/timeline/timeline_controller.py` | R5 (コメント役割の折り返し幅。`comment_decor.py` は変更なし) |
| 8 | `docs/design/design.md` + `design.html` | 反映済み。**AI 処理として本文から分け、付録 B へ書いた** (利用者の指示: 将来使うか未定のため本文の仕様と混ぜない)。常時効く R1 / R2 / R5 は付録 B.6 に「AI を使わなくても効く部分」として切り戻しキーつきで一覧した |

R1・R2・R5 は**通常の 1 本編集も通る道**を触る。`pause_basis` で従来へ戻せること、
および `keep_segments` が連続なら完全に従来と同じであることを、テスト ②③ で担保した。

---

## 13. 実装して分かったこと (2026-11-30)

### 13.1 R1 を入れると、間が無いカット頭ではそもそも切れない

実効の間が `merge_max_pause_sec` (既定 0.20s) 未満のカット境界は `glued` になり、
テロップはカットを跨いで 1 本に繋がる。これは意図どおり (音が続いている) だが、
**R2 が効く範囲は実効の間が 0.20〜0.35 秒のカット頭・認識セグメント境界**に
限られることになる。それより短い所は切れず、長い所は「本物の間」である。

### 13.2 R4 の `comment_candidate` は `origin` へ入れる

`archive/timeline_builder.append_subtitles` は item の決まったキーしか
`SubtitleClip` へ移さないため、item へ足しただけでは Timeline を組む時点で消える。
`word_confidence` と同じ `origin` 辞書へ入れた。`origin` は
`SubtitleClip.to_dict()` で保存され、開き直しても残る。

### 13.3 `apply` モードの置き場所は S1 のまま (既知の制限)

アーカイブの Timeline は字幕トラックを 1 本 (S1) しか作らない。S2 以降は
編集者が画面で足したものである。そのため `mode="apply"` で役割を
`comment` にしても、クリップは **S1 に載ったままコメントの見た目になる**
(アイコンと背景の箱は役割で決まるため焼き込みは正しい)。
既定は `mark` なので実害は無いが、`apply` を既定にするなら
**コメント用トラックへ振り分ける仕組みが先に要る** (§11.2 と合わせて判断する)。

### 13.4 測り直すべき指標 (§6.3 の続き)

次の 1 本で次を見る。R6 を入れたので差分から数えられる。

| 指標 | 今回 (改善前) | 見るもの |
|---|---|---|
| 下限文字数未満のテロップの割合 | 62% (35/56) | R1 の効き |
| `subtitle_text` / AI 由来の残存テロップ | 71% (22/31) | R1+R2 の効き |
| `subtitle_add` の件数 | (記録なし) 実測 55 | 手打ちが減ったか |
| `subtitle_role` の件数 vs 候補の件数 | (記録なし) 実測 13 | R4 の的中率。`apply` を既定にするかの材料 |
| `comment_decor` の `bg_clamp` 警告 | 1 件 | R5 の効き (0 件になるはず) |
| 4 文字以下のテロップの件数 | 8 本 | R3 が要るかの材料 |
