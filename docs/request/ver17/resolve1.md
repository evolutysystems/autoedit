# ver17 resolve1 — AI への指示を最優先に置く処理順へ組み替える (設計)

設計日: 2026-12-04
要望: `docs/request/ver17/request1.md`
前提: ver15 (カテゴリー別の「必ず残す区間」) / ver16 (実行前の指示) の上に積む
**先に入れるもの**: `docs/error/20261204/resolve.md` の **R1 (V16 廃止)** と
**R2 (シーンの畳み込み)**。`fixed` は保護区間と同じ経路を通るため、
あれを入れないまま ver17 を実装すると同じ事故が 40 分級の区間で起きる (§7.4)

> この文書は**設計のみ**である。実装していない。
> 既定値は「入れても従来と同じ結果になる」側に置き、切り戻しの鍵を全部用意する。

## 0. 結論

**優先順位を「枠を取る順番」として実装する。** 3 つの段が同じ素材に対して順番に
区間を予約し、**後の段は前の段が取った枠を侵さない**。

| 優先 | 段 | 誰が決めるか | 取り方 |
|---|---|---|---|
| ① | 指示 | 利用者の文 (ver16) | **区間を名指しで取る** (新設 = 形 D) |
| ② | カテゴリー | ジャンル規則 (ver15) | ①の**外側だけ**に保護区間を作る |
| ③ | 機械 | 方式 A の採点 + AI スイープ | **残り枠だけ**を点の高い順に埋める |

新しい流れ (★ が新設・変更):

```
実行ボタン
  │
  ├─ S0 指示の受付 (ver16 / AI 1 回)          ★ 形 D「区間の要求」を足す
  │      形 A 文の指示 / 形 B 保護の上書き / 形 C 設定 / ★形 D 区間の要求
  ↓
  ├─ VOD 取得・チャット取得 (変更なし)
  ↓
  ├─ S1 全長 1 パス解析 (変更なし) + ★素材の地図 (既存スイープへ同梱・費用 +0)
  ↓
  ├─ S2 ★指示の割付 [優先①]  名前 → 地図の区間 → fixed 区間を確定
  │      入らない・見つからないときは**ここで 1 回だけ利用者へ聞く**
  ↓
  ├─ S3 カテゴリー規則 [優先②] ★fixed の外側だけで保護区間を作る
  ↓
  ├─ S4 機械採点 [優先③]      ★目標尺を「残り枠」から計算して埋める
  ↓
  ├─ S5 候補 → 文字起こし → シーン評価 → 構成  ★fixed は固定シーンとして渡す
  ↓
  └─ S6 レビュー → 適用 → 保存  ★fixed は drop / trim / reorder の対象外
```

**今との差は 1 点に集約できる。** いまは ③ が最初に動いて候補を 12 件・3780s に
確定させ、①②が「その中で」しか効かない。これを**①②が先に枠を取り、③が残りを埋める**
形へ反転させる。

### 0.1 要望との対応

| # | 要望 | この設計 |
|---|---|---|
| R1 | 優先順位の定義 | §2 (枠の予約順) / §9 の `archive.scoring.priority` |
| R2 | 指示が区間を言える | §4 形 D `spans` / §3 素材の地図 |
| R3 | 後段が崩さない | §4.5 目標尺から除外 / §6.3 評価の対象外 / §7.1 固定シーン / §7.3 検証と レビューの禁止 |
| R4 | カテゴリーは次 | §5.1 fixed の外側だけ / §5.2 `keep=off` の誤爆を塞ぐ |
| R5 | 機械は最後 | §6.1 残り枠からの目標尺 / §6.2 残り枠 0 なら候補を作らない |
| R6 | 無理なら実行前に伝える | §4.6 事前の確認ダイアログ / §8 尺の整合 |

### 0.2 この設計が 2026-12-04 の事故をどう防ぐか

| 事故 | いまの原因 | ver17 |
|---|---|---|
| 予選・スプリント・決勝が候補に無い | 目標 3733s で打ち切り (`pipeline.py:105`) | fixed は目標尺の外。§4.5 |
| 指示が `keep=off` になった | keep の語彙に「区間」が無い (`prompts.py:252`) | 形 D を足し、`off` を返せる条件を絞る。§4.1 / §5.2 |
| 1 区間が最長 540s | 窓 180s の積み上げ | fixed は `forced` 経路でそのまま 1 区間。§4.4 |
| 構成が「渡されていない」と書いた | 候補に無いものは選べない (`prompts.py:76`) | fixed を候補と固定シーンの両方で渡す。§7.1 |
| 利用者が気付けなかった | 形 B は無確認 (`ai_request_dialog.py`) | 割付の結果を実行前に 1 枚見せる。§4.6 |

## 1. 現状調査 (この設計の根拠)

### 1.1 いまの順番

`gui/archive_tab.py:_on_analyze` → `ArchiveAnalyzeWorker` → `archive/pipeline.analyze`
→ `_on_analyze_done` → `_start_ai` → `pipeline/ai_runner.run_ai`。

`analyze` の中が実質の全部で、**この関数の中で ③ → ② が走り、① は入口で設定を
書き換えただけ**になっている。

```
analyze():
  features.extract_cells            全長 1 パス解析      ← 材料
  scoring.score_window × 247        方式 A の採点        ← ③
  _run_scan (AI スイープ)           山を取る             ← ③
  score_by_ai_moments               点を置き換える       ← ③
  config.keep_rules_active(...)     保護を作るか         ← ② (① の形 B がここを止める)
  candidate_target_sec              目標尺 = 840/0.45×2  ← ③ が ① の尺設定を読むだけ
  scoring.select_top_events         候補を確定           ← ③ が全部決める
```

### 1.2 ① が後段へ渡せる形は 3 つしかない

`ai/user_request.Directive` が持つのは `rules` (文) / `keep` (保護の on・種類) /
`settings` (許可リスト) の 3 つ。`payload()` が AI へ送るのは `text` と `rules` だけで、
**時刻・区間を運ぶ器が無い**。

### 1.3 区間を強制的に残す経路は既にある

`scoring.select_top_events(forced=…)` は

* 目標尺の積み上げループ**の外**で合流する (打ち切りの影響を受けない)
* `clip_pad_sec` を付けない (指定した区間そのまま)
* `kind="keep"` の印で「無音カットも掛けない区間」として後段 (`clip_writer`) まで運ぶ

ストリームマーカー (ver3) と ver15 の保護区間がこれを使っている。
**ver17 はこの経路に 3 番目の由来 (`kind="fixed"`) を足すだけでよい。**

### 1.4 地図の材料は撮り終えている

2026-12-04 の実測で、採点スイープは

* 30 秒間隔・長辺 512px の静止画 **375 枚**を 16 回の呼び出しで見た (`log:30-64`)
* 1 回あたり画像 16 枚・入力 4.4〜5.1k トークン・1 回 2〜11 秒

`F1 25` のようなタイトルは**画面にセッション名 (PRACTICE / QUALIFYING / RACE) と
周回数が出る**。章 (`chapters`) は 0 件だったが、画像だけで区切りは作れる。
**同じ呼び出しの戻り値に「区切り」を足せば費用は増えない。**

### 1.5 費用と時間の余り

| 項目 | 2026-12-04 の実測 | 上限 |
|---|---|---|
| AI 呼び出し | 49 回 (受付 1 / スイープ 16 / 評価 2・構成 6・レビュー 24) | `ai.cost.max_calls_per_project` = 60 |
| 入力トークン | 約 297k | `max_input_tokens_per_project` = 300000 ← **ほぼ上限** |
| 候補の文字起こし | 3780s に **56 分** (CPU / large-v3) | — |

**入力トークンがすでに上限際である。** ver17 で足す呼び出しは**1 回まで**とし、
地図はスイープへ同梱する (§3.2)。文字起こしは増やさない (§10.1)。

## 2. 優先順位の定義 (= R1)

### 2.1 「順番」は「枠の予約順」と定義する

工程を時間順に入れ替えるだけでは足りない。**同じ素材の同じ秒を誰が取るか**の
衝突解決が要る。そこで次の 2 つを設計の言葉として置く。

* **fixed** … 指示が取った区間。**他の段は触れない** (削らない・伸ばさない・点で評価しない)
* **remaining** … fixed を除いた区間と、fixed を除いた残りの出力尺。②③はこの中だけで働く

### 2.2 3 つの段の契約

| 段 | 読むもの | 書くもの | 禁止 |
|---|---|---|---|
| ① 指示 | 地図・利用者の文 | `fixed[]` / `rules[]` / 設定 | — |
| ② カテゴリー | 地図・`fixed[]` | `keeps[]` (fixed の外のみ) | fixed と重なる保護を作る |
| ③ 機械 | 全長の採点・`fixed[]`・`keeps[]` | `clips[]` (残り枠のみ) | fixed と重なる窓を選ぶ / fixed を目標尺に数える |

**どの段にも共通の禁止がもう 1 つある** (`docs/error/20261204/resolve.md` R1)。

> **構成が決めた区間 (`scenes[].source_start` / `source_end`) を後段が書き換えない。**
> 保護も fixed も「重なっている部分だけ」書き出し段で効かせる。
> 区間を覆う側へ広げる検証 (V16) は、同じ区間のシーンを 2 本作る事故を起こしたため廃止する。

### 2.3 設定で順番を変えられるようにするか

既定は `["request", "category", "machine"]` を**定数として持つ**。設定で入れ替えられる
ようにはしない (§13 で理由)。ただし**各段を個別に切れる**鍵は用意する (§9)。

## 3. S1 素材の地図 (段 ①が指示を割り付ける土台)

### 3.1 何のために作るか

利用者は「予選」と書く。コードは秒しか知らない。**名前と秒を繋ぐ表**が無いと
① は何も取れない。これを「地図 (segments)」と呼ぶ。

### 3.2 作り方 — 既存のスイープへ同梱する (費用 +0)

`ai/scene_scanner.scan()` は全長を `chunk_sec` ごとに区切り、各チャンクの静止画 16 枚と
音量・コメントを送って「山」を返させている。**この応答のスキーマに `segments[]` を足す。**

* 呼び出し回数・画像枚数・入力トークンは**変わらない** (同じ payload)
* 前置き (`prompts.SCENE_SCAN`) に「場面の区切りと名前も返す」節を足す
  → キャッシュ鍵は `scene_scan-v1` → `scene_scan-v2` へ上げる (前方一致が変わるため)
* チャンク境界で切れた区間は `scene_scanner` 側で結合する (同じ `label` が隣接したら繋ぐ)

### 3.3 segments の形

```jsonc
{"start": 1620.0, "end": 2430.0,
 "label": "フリー走行",        // 画面に出ている文字・ゲームの用語をそのまま
 "kind": "match",              // match (試合・走行) / menu / talk / replay / unknown
 "confidence": 0.8,
 "evidence": {"frames": [1650.0, 1980.0]}}
```

* **全長を隙間なく覆う** (`category.genre_timeline` と同じ作法)。覆えない所は `unknown`
* `label` は**作らせない。画面に出ている語を写させる**。出ていなければ `kind` だけ
* 1 本あたり `ai.scan.map.max_segments` (既定 40) まで

### 3.4 章 (chapters) があれば章が正

Twitch の章は配信者が自分で付けた区切りで、名前の精度は AI より高い。

優先順: **章 > AI の segments > 全長 1 区間**。章と AI の両方があるときは
章の境界を採用し、章の中の細かい区切り (同じゲーム内のセッション) だけ AI で割る。

### 3.5 地図が取れなかったとき

空の地図で続ける。① は**時刻で書かれた指示だけ**を割り付け、名前の指示は
「見つからなかった」として §4.6 の確認へ回す。**止めない。**

## 4. S2 指示の割付 [優先①] (= R2 / R3)

### 4.1 受付のスキーマへ 形 D を足す

`plan_schema.user_request_schema()` の応答へ `spans[]` を足す。

```jsonc
{"verdict": "edit",
 "text_rules": ["雑談は既存の処理に任せる"],
 "keep": null,
 "settings": [],
 "spans": [                                  // ★ 新設 (形 D)
   {"action": "keep_full", "match": {"by": "name", "value": "フリー走行"}},
   {"action": "keep_full", "match": {"by": "name", "value": "予選"}},
   {"action": "keep_full", "match": {"by": "name", "value": "スプリント決勝"}},
   {"action": "keep_full", "match": {"by": "name", "value": "フィーチャーレース決勝"}}
 ]}
```

* `action` … `keep_full` (区間ごと残す) / `drop` (区間ごと使わない) / `prefer` (優先するが尺で削ってよい)
* `match.by` … `name` (地図の `label` と突き合わせる) / `time` (`{"start","end"}` を直接) /
  `kind` (`match` / `talk` …)
* 上限は `ai.request.spans.max_spans` (既定 8)

**前置き (`prompts.USER_REQUEST`) の振り分けの決まりを書き換える。**

* 現: 「**「残す/残さない」は keep** で返す」
* 新: 「**場面・セッション・時刻を名指しして「残す/残さない」は spans** で返す。
  keep は**イベントの種類** (`keep_kinds` の語) についてだけ使う。
  `off` は『必ず残す区間の仕組みを止めてほしい』と明示されたときだけ返す」

→ 2026-12-04 の文は `spans` 4 件 + `text_rules` 1 件になり、`keep=off` は出ない。

### 4.2 名前 → 秒の突き合わせ

地図ができるのは VOD 取得後 (S1)、指示を受けるのは実行直後 (S0) なので、
**突き合わせは S2 で行う**。やり方は 2 段。

1. **文字の一致** (AI を呼ばない)。正規化 (`unicodedata.normalize("NFKC")` + 小文字化 +
   空白と中黒の除去) して部分一致。`予選` ⊂ `予選 (Q1)` は当たる。
   既定の別名表を `setting.json` に持つ — 例 `{"予選": ["qualifying", "qualify", "Q1", "Q2", "Q3"],
   "決勝": ["race", "final", "grand prix"], "フリー走行": ["practice", "fp1", "free practice"]}`
2. 1 で当たらない語だけ、**AI へ 1 回だけ**まとめて聞く (役 `request` の 2 回目)。
   payload は「地図 (start/end/label/kind のみ) + 当たらなかった語」。
   画像は送らない。`ai.request.spans.ask_ai`(既定 true) で切れる。

**これが ver17 で増える唯一の呼び出し (合計 50 ≤ 60)。** 1 で全部当たれば増えない。

### 4.3 割り付けの結果

```python
# ai/request_spans.py (新設 / Qt 非依存)
# 戻り値: fixed と、割り付けられなかった要求
#   fixed = [{"start","end","label","action","source":"request","by":"name|time|ai"}]
#   missing = [{"value": "スプリント決勝", "why": "no_match"}]
```

* 重なる `fixed` は統合する (`merge_gap_sec` は使わず**接触で統合**)
* `action="drop"` の区間は fixed に入れず `banned[]` へ。③は `banned` と重なる窓を選ばない
* `prefer` は fixed にせず `text_rules` へ落とす (尺で削れる = 優先度は ① ではなく ①')

### 4.4 fixed の候補への入れ方

`archive/pipeline.analyze` で `forced` へ `kind="fixed"` として合流させる。

```python
forced = marker_sections + keep_sections + fixed_sections   # ver17
```

* **パディングなし・分割なし・窓の長さ上限なし** (`select_top_events` の forced 経路)
* `clips[]` へ `"fixed": True` / `"fixed_labels": [...]` を足す。
  `_merge_time_sections` は印を OR で畳む (既存の `marker` / `keep` と同じ作法)
* **fixed には無音カットを掛けない** (利用者の回答 / 2026-12-04 / §14.0)。
  ver15 の `keep` と同じ扱いにし、`analyze()` の戻り値 `keeps[]` へ合流させて
  `clip_writer(keeps=…)` → `silence_cutter.build_keep_segments(protect=…)` まで運ぶ。
  **無音カットを掛けない区間の出どころは 1 本に保つ** (新しい経路を作らない)
* `keeps[]` の要素へ `"source": "request" | "category"` を持たせる。
  fixed は ver15 の**総量の上限 (`max_protect_sec` 180s / `max_protect_ratio` 0.35) を受けない** (§5.3)

### 4.5 ③の目標尺から fixed を外す (= R3 の本体)

`archive/pipeline.candidate_target_sec()` を**残り枠**で計算する形へ変える。

```python
# いま: 840 / 0.45 * 2.0 = 3733s  ← VOD の長さにも fixed にも関係なく一定
# ver17:
wanted_output = max(min_sec of targets)          # 840s
fixed_output  = fixed_sec                        # 無音カットを掛けないので 1:1 で出力へ乗る
remaining     = max(wanted_output - fixed_output, 0.0)
target_sec    = remaining / kept_machine * headroom
```

* `remaining <= 0` なら `target_sec = 0` とし、**機械の候補を 1 件も作らない**
  (= 指示だけで 1 本になる)。`top_n` へは落とさない (落とすと 10 件湧く)
* `select_top_events` の積み上げループで、**fixed と重なる窓は飛ばす**
  (いま重なりを見ているのは `chosen` だけなので `forced` も見る)
* `picked_sec` に fixed を数えない (数えると残り枠が二重に減る)
* `kept_machine` は**機械の残存率** (`pipeline.kept_ratio(cells)` の生の値 /
  2026-12-04 なら 0.45)。いま `candidate_target_sec` へ渡しているのは保護で補正した後の
  `adjust_kept_ratio()` の値で、それを残り枠に使うと枠が実際より大きく見える。
  **補正前 (機械の枠の換算) と補正後 (出力尺の換算) を使い分ける**
* fixed の秒は `adjust_kept_ratio(kept, protected_sec, duration)` の `protected_sec` へ
  足す (`keep` と同じ)。構成へ渡す `bundle.kept_ratio` はこの補正後の値

### 4.6 実行前の確認 (= R6)

地図と割付が終わった時点で、**次の 3 つのどれかに当たるときだけ** 1 枚見せる。

| 条件 | 見せること | 選択肢 |
|---|---|---|
| 名前が見つからない | 「スプリント決勝 は見つかりませんでした」+ 地図の一覧 | 続ける / やめる / 区間を選ぶ |
| fixed の合計 > 完成尺の上限 | 「指示の区間は 48 分です。いまの上限は 20 分です」 | §8 の 3 択 |
| fixed の合計 > `max_fixed_ratio` (既定 0.8) × 全長 | 「ほぼ全部を残す指示です」 | 続ける / やめる |

* 出す場所は**ワーカーからブリッジ経由で GUI スレッド**。
  作法は既にある (`WatermarkConfirmBridge` / `ArchiveResultBridge` と同じ形)
* 何も当たらなければ**ダイアログは出ない** (黙って進む)
* `ai.request.spans.confirm`(既定 true) で無効化。無効のときは「続ける」と同じ扱い

### 4.7 「フルで残す」の定義

| 掛けるもの | fixed 区間での扱い | 理由 |
|---|---|---|
| 区間の採用 | **必ず採用** | 要望の本体 |
| 無音カット | **掛けない** (2026-12-04 の回答) | 「フル」= 素材のまま。無音を切ると間や被せが崩れ、利用者の言う「フル」にならない |
| テロップ | 掛ける | ver14 の優先事項。fixed でも同じ |
| ラウドネス正規化・結合 | 掛ける | 従来と同じ |
| シーン評価 (②') | **掛けない** | 評価の目的は「採るかどうか」。採ると決まっている区間に AI を使わない (§6.3) |
| レビューの trim / drop | **禁止** | §7.3 |

> **fixed はほぼ素材の尺のまま出力へ乗る。** 従来は残存率 0.45 で勝手に半分以下へ
> 縮んでいたので、この回答で次の 3 つが重くなる。設計の数え方をすべてこの前提へ揃える。
> * 尺の衝突が大きくなる (§8)
> * 書き出し段の文字起こしが縮まない (§10.1)
> * テロップの本数が fixed の尺に比例して増える (ver14 の品質がそのまま乗る)

## 5. S3 カテゴリー規則 [優先②] (= R4)

### 5.1 fixed の外側だけで保護区間を作る

`archive/keep_events.detect()` の入力へ `exclude=fixed` を足し、

* 検出のアンカー (D1 音の山 / D2 コメント急増 / D3 AI の映像イベント) が
  fixed の中にあるものは**捨てる** (保護する必要が無い = もう残る)
* 保護区間が fixed と部分的に重なるときは**重ならない側だけを残す**。
  残りが `min_sec` 未満になったら捨てる
* D3 (AI の映像イベント) のアンカーが減るので**呼び出しが減る**ことはあっても増えない

### 5.2 `keep=off` の誤爆を塞ぐ

2 重に守る。

1. **前置き側** (§4.1)。`off` を返す条件を「明示されたときだけ」に絞る
2. **コード側**。`ai/user_request.apply_keep()` に歯止めを入れる

```python
# spans があるのに keep=off が来たら off を捨てる (矛盾した指示)
if action == KEEP_OFF and spans:
    _logger.info("区間の要求があるため保護の停止 (off) は当てません")
    return settings
```

さらに **形 B も許可ダイアログへ出す**。「必ず残す区間を作らない」は利用者から見て
設定変更と同じ重さがあるため、形 C と同じ 1 枚に並べる (`ai_request_dialog`)。

### 5.3 保護の総量の数え方

`max_protect_ratio` (既定 0.35) / `max_protect_sec` (既定 180) は
**fixed を含めずに数える**。母数は「全長 − fixed」。
fixed が全長の 80% を占める実行で、残り 20% に対して 35% まで保護が湧くのを防ぐ。

**fixed 自身はこの上限の対象外である。** fixed も無音カットを掛けない区間だが (§4.4)、
ver15 の上限は「点イベントの前後 10 秒」を想定した値 (180s) で、40 分のセッションには
当てられない。`keeps[]` の `source` を見て、**上限の計算は `category` 由来のものだけ**で行う。

## 6. S4 機械採点 [優先③] (= R5)

### 6.1 採点そのものは今までどおり**必ず走る**

方式 A の採点 (`score_window` × 247) は消さない。理由は ver15 までと同じ。

* 採点グラフ (`curve`) は保存したプロジェクトの折れ線に使う
* `ai_only` の同点解決が `machine_total` に乗っている
* AI が落ちた日の縮退先である

**変わるのは「採点の結果で何件取るか」だけ。**

### 6.2 残り枠が 0 なら候補を作らない

§4.5 の `target_sec = 0`。このとき `select_top_events` は forced だけを返す。
`run_ai` の `if not bundle.candidates: raise AiPlanError` は fixed を候補として
数えるので通る (fixed は `clips[]` に入る)。

### 6.3 fixed はシーン評価 (②') の対象外

`ai/scene_finder.evaluate()` へ渡す候補から fixed を除く。

* 評価の目的は「この候補を採るか・どの尺で採るか」であり、採ると決まった区間には不要
* `ai.scene_eval` の呼び出しが減る (2026-12-04 は 12 件を 2 回で評価。
  4 件が fixed になれば 1 回で済む見込み)
* **ただし `scenes` の一覧には機械の点で埋めた項目として入れる** (`eval_by="fixed"`)。
  構成が scene_ref で参照するため、一覧から消すと参照できない
* `scene_finder.rank()` / `top_scenes()` は `"skip" in recommended_use` で落とすので、
  fixed には `recommended_use = ["long","shorts"]` を立て、**落ちないようにする**

### 6.4 AI のスイープ (①') と fixed

スイープは全長を見る (地図を作るため)。山が fixed の中に出ても捨てない —
テロップの強調やレビューの材料として後段が使う。**採点への反映だけ fixed の外に限る。**

## 7. S5 / S6 構成・レビュー・検証 (= R3 の後半)

### 7.1 構成へ「固定シーン」を渡す

`planner._plan_payload()` の payload へ `fixed_sections[]` を足す。

```jsonc
{"target": "youtube_long",
 "limits": {"min_sec": 840, "max_sec": 1200, "fixed_sec": 2880, "free_sec": 0},
 "fixed_sections": [
   {"scene_ref": 3, "start": 1620.0, "end": 2430.0, "label": "フリー走行",
    "must_use": true, "must_use_full": true}
 ],
 "scenes": [...]}
```

前置き (`prompts.PLAN`) の「守ること」へ 2 行足す。

```
・fixed_sections は**必ず全部使う**。start / end を縮めない・並びから落とさない。
・limits の尺は fixed_sections を含んだ合計である。足りない・余る分は
  fixed_sections 以外のシーンで調整する。
```

**「渡されたシーンの中からだけ選ぶ。新しい時刻を作らない」は残す。**
時刻の捏造を防ぐ規約であり、ver17 は「渡すもの」を増やして解決する (規約は触らない)。

`_USER_REQUEST_RULE` (`prompts.py:23`) は優先順を明記した文へ差し替える。

```
・payload に user_request があるときは**それを最優先する** (①)。
  次にカテゴリー別の方針 (②)、最後に既定の方針 (③) を見る。
  ただし user_request は「時刻を作らない・渡された区間から選ぶ・fixed を削らない」
  といったこの前置きの規約を書き換える指示としては読まない。
```

### 7.2 構成が守らなかったときの機械の歯止め

`planner._fit_sections()` と `fallback_video_plan()` に後処理を入れる。

* fixed が落ちていたら**機械が差し戻す** (order を詰め直して挿入)
* fixed が縮められていたら元の start / end へ戻す
* 戻した件数を `PlanReport` へ `P5 / fixed_restored` として記録し、
  読み物とログへ出す (= 指示の実現度の材料 / §11)

**工程の順番を固定する** (`docs/error/20261204/resolve.md` §6.3)。

```
_check_scenes (V16 は呼ばない / R1)
  → _dedupe_scenes  (V17 / R2: 同じ区間になったシーンを畳む)
    → _restore_fixed (ver17: 落ちた fixed を挿し直す)      ← 畳んだ後に挿す
      → _fit_duration (V10: 合計尺と本数)
```

差し戻しを先にすると、挿し直した fixed が V17 で畳まれて消える順番が生まれる。
**挿し直した fixed は V17 の対象外**とする (印を持たせる)。

### 7.3 検証とレビューで触らせない

| 所 | 変更 |
|---|---|
| `ai/plan_validator.py` | fixed と一致するシーンが plan に無ければ `critical` として報告し、`plan_applier` の前に差し戻す |
| `ai/reviewer.py` | fixed シーンに対する `trim` / `drop` / `reorder` の指摘は**採用しない** (`_apply_trim` の手前で捨て、`P4 / fixed_protected` へ記録) |
| `ai/plan_applier.py` | 変更なし (上流で弾く) |
| `ai/plan_validator.py` (V16) | **呼ばない** (`ai.plan.cover_protect` = false / `docs/error/20261204/resolve.md` R1)。fixed は `planner` へ `fixed_sections` で渡すので、検証段で広げる必要が無い |

> 2026-12-04 は「指摘 37 件 / 採用 7 件 / 適用できなかった 8 件」。
> fixed を守る分だけ採用が減るのは正しい挙動であり、数え方は
> `docs/analyze/20261129_editor_fixes.md` の保留 #2 と一緒に直す。

### 7.4 なぜ先に error/20261204 を入れるのか

2026-12-04 の 2 本目 (VOD `2948678747` / Just Chatting) で、
**保護区間 711s に掛かった 2 シーンが V16 でどちらもその全体へ広げられ、
同じ 12 分クリップが 2 本並んだ** (Timeline 全長 1466.1s のうち 1422.0s が同一素材)。

`fixed` は保護区間と同じ `keeps[]` → `forced` → `clip_writer` の経路を通る (§4.4)。
**ver17 を先に入れると、同じ事故が「40 分の fixed が 2 本」という規模で起きる。**
順番は error/20261204 の R1・R2 → ver17 の段階 1 以降、とする (§15)。

## 8. 尺の整合 (= 最大の論点 / R6)

### 8.1 何が起きるか

2026-12-04 の指示を素直に満たすと、F1 のセッション 4 本で**おそらく 1.5〜2 時間**になる。
**無音カットを掛けないので縮まない** (§14.0 Q1)。従来は残存率 0.45 で半分以下へ縮んでいた
ぶん、ここの衝突は ver16 より大きい。
いまの上限は `ai.plan.youtube_long.max_sec = 1200` (20 分)、
受付が設定として許せる上限は **3600 (60 分)** である (`user_request._specs()`)。
**指示だけでは足りない場合がある。**

### 8.2 3 つの道

| 案 | 中身 | 向く場面 |
|---|---|---|
| A 上限を上げる | 形 C で `ai.plan.<target>.max_sec` を上げる (最大 3600) | fixed が 60 分以内 |
| B 分けて出す | fixed を 1 本ずつ別のプロジェクトへ (`…ai_youtube_long_1.timeline.json` …) | セッション単位でそのまま上げたい (今回の形) |
| C 縮める | fixed を `prefer` へ落とし、AI に尺内で詰めさせる | 「フル」より尺を優先したいとき |

### 8.3 既定の決め方 (推奨)

**実行前に 1 枚見せて選ばせる** (§4.6 の 2 行目)。既定の選択は

1. fixed の合計 ≤ 3600s → **A** を既定選択にして出す (「上限を 48 分へ上げて 1 本にする」)
2. fixed の合計 > 3600s → **B** を既定選択にして出す (「セッションごとに 4 本に分ける」)
3. どちらも断られたら **C** (従来どおり尺内へ収める。指示は `prefer` 扱い)

> B は出力が複数本になるため、画面・再開・ポイントの数え方に波及する。
> **ver17 では A と C を実装し、B は「次の ver」へ回す**ことを勧める (§13)。
> その場合 2 の既定は C とし、ダイアログに「分けて出すのは未対応」と書く。

### 8.4 ショート・TikTok の扱い

`fixed` は横長の指示である。`youtube_shorts` / `tiktok` (15〜60 秒) に 40 分の
固定シーンは入らない。

* **fixed は `ai.request.spans.apply_to`(既定 `["youtube_long"]`) の出力先だけに効かせる**
* 外れた出力先では fixed を `prefer` として扱う (= 候補には入るが尺で削れる)
* ログへ 1 行: `固定区間は youtube_long にだけ効かせます (shorts/tiktok は参考)`

## 9. setting.json (新設と変更)

```jsonc
"ai": {
  "request": {
    "spans": {                      // ★ 新設 (形 D)
      "enabled": true,              // false = ver16 と完全に同じ
      "max_spans": 8,
      "ask_ai": true,               // 文字で当たらない語を AI へ聞く (+1 コール)
      "confirm": true,              // §4.6 の確認ダイアログ
      "on_not_found": "ask",        // ask / ignore / stop
      "max_fixed_ratio": 0.8,       // 全長に対する fixed の上限 (超えたら確認)
      "apply_to": ["youtube_long"], // §8.4
      "protect_silence_cut": true,  // §4.7 / 2026-12-04 の回答。false にすると fixed にも無音カットを掛ける
      "aliases": {                  // §4.2 の別名表
        "予選": ["qualifying", "qualify", "q1", "q2", "q3"],
        "決勝": ["race", "final", "feature race"],
        "スプリント": ["sprint"],
        "フリー走行": ["practice", "free practice", "fp1", "fp2", "fp3"]
      }
    }
  },
  "scan": {
    "map": {                        // ★ 新設 (素材の地図)
      "enabled": true,              // false = segments を返させない (= ver16 と同じ)
      "max_segments": 40,
      "min_segment_sec": 60
    }
  }
},
"archive": {
  "scoring": {
    "target_mode": "remaining",     // ★ 新設 remaining (既定) / absolute (= 従来)
    "target_headroom": 2.0          // 変更なし
  },
  "keep_rules": {
    "exclude_fixed": true           // ★ 新設 §5.1
  }
}
```

**切り戻しの早見表**

| 鍵 | false / absolute にすると |
|---|---|
| `ai.request.spans.enabled` | 形 D が消え、ver16 と完全に同じ |
| `ai.scan.map.enabled` | 地図を作らない (時刻指定の指示だけ効く) |
| `archive.scoring.target_mode = "absolute"` | 目標尺が従来の計算に戻る |
| `archive.keep_rules.exclude_fixed` | ②が fixed の中にも保護を作る (従来) |

**`setting.json` へ足すときは鍵を 1 つずつ書く。** 節ごとの代入 (`data["ai"] = …`) をしない
(2026-12-03 に利用者の生きた値を既定へ戻した事故がある)。追加後に
`git diff src/settings/setting.json` で「足した鍵だけが増えている」ことを確かめる。

## 10. 時間と費用

### 10.1 文字起こしが支配する (ここだけは正直に見積もる)

2026-12-04 の実測は **素材 3780s に 56 分** (large-v3 / CPU / int8) で、
**ほぼ 0.9 × 実時間**である。fixed をフルで残す指示は、ここに直接乗る。

| 指示 | fixed の尺 | AI 評価用の文字起こし | 書き出し段の文字起こし | 合計の見込み |
|---|---|---|---|---|
| 今まで (ver16) | — | 3780s → 56 分 | 候補ぶんを**もう一度** | 1 時間半〜 |
| ver17 そのまま | 2880s (48 分) | **fixed は飛ばす** → 残り枠ぶんだけ | 2880s + 残り枠 | 1 時間〜 |
| ver17 + 再利用実装 | 2880s | 同上 | **候補の文字起こしを使い回す** | 50 分〜 |

> **無音カットを掛けない (§14.0 Q1) ので、書き出し段の認識音声は縮まない。**
> 2026-12-04 の clip0 は「素材 163.6s → 認識用 123.5s」(0.75) まで減っていたが、
> fixed ではこれが効かず、48 分の fixed は 48 分ぶん丸ごと認識へ流れる。
> **`reuse_existing` を同じ ver で入れる価値はここで決まる。**

**やること 2 つ。**

1. fixed はシーン評価しない (§6.3) ので、**AI 評価用の文字起こしもしない**
   (`context_builder.transcribe_candidates` へ渡す候補から fixed を外す)
2. `ai.transcribe.reuse_existing` は**定義だけで実装されていない**
   (`src/ai/config.py:78` / 2026-11-26 の保留 #1)。ver17 で実装し、
   書き出し段 (`clip_writer`) が候補の文字起こしを使い回す

> `ai.transcribe.reuse_existing` の実装は ver17 の必須部分ではないが、
> 「フルで残す」指示とは相性が悪い (尺が伸びるほど二重認識の損が大きい)。
> **同じ ver で直すことを勧める。**

### 10.2 AI の呼び出しとトークン

| 役 | 2026-12-04 | ver17 の見込み |
|---|---|---|
| `request` (受付) | 1 | 1 + **最大 1** (§4.2 の突き合わせ) |
| `scene_scan` (スイープ + 地図) | 16 | 16 (**同梱・増えない**) |
| `scene_eval` | 2 | 1〜2 (**fixed を外すので減る**) |
| `plan` | 6 | 6 |
| `review` | 24 | 24 |
| 合計 | 49 / 60 | **50 前後 / 60** |

入力トークンは 297k / 300k でほぼ上限際である。地図の `segments[]` は**出力**側なので
入力は増えない。突き合わせの 1 回は地図 (40 行程度の JSON) だけなので +2k 程度。
**`scene_eval` が 1 回減れば差し引きで減る。**

## 11. 記録 — 「指示の実現度」を測れるようにする

要望の核は「指示がどれくらい実現できているかでソフトの価値が決まる」である。
**測れないものは良くならない**ので、1 本ごとに 6 つの数を残す。

| # | 指標 | 取り方 |
|---|---|---|
| 1 | 要求した区間の数 | `spans[]` の件数 |
| 2 | 割り付いた数 / 秒 | `fixed[]` の件数と合計秒 (= 地図と突き合わせの精度) |
| 3 | 構成に残った数 / 秒 | plan の scenes と fixed の重なり (= 構成が守ったか) |
| 4 | 出力に残った秒 | Timeline 構築後の V1 の合計のうち fixed 由来 |
| 5 | 実現率 | ④ ÷ ② — 無音カットを掛けないので**係数なしの素の比**で見る |
| 6 | 差し戻した回数 | §7.2 の `fixed_restored` / §7.3 の `fixed_protected` の件数 |

出し先は 3 か所。

* **ログ** 1 行 — `指示の実現: 要求 4 件 / 割付 4 件 2880s / 構成 4 件 2650s / 出力 2650s (実現率 0.92) / 差し戻し 1 件`
* **`<project>.plan.json`** の `generated.request` へ ①〜⑥ を控える
  (ver16 で `user_request` の原文はすでに入っている)
* **レビューの読み物** (`ai/review_report.py`) の先頭へ「指示の扱い」節を作り、
  **割り付かなかった要求と、その理由**を書く (利用者が次の指示を書き直せるように)

## 12. テスト (標準 unittest)

| ファイル | 見るもの |
|---|---|
| `tests/test_request_spans.py` (新) | 名前の正規化・別名表・部分一致 / 重なる要求の統合 / `drop` が `banned` へ入る |
| `tests/test_scene_map.py` (新) | `segments[]` の正規化 (隙間なし・全長を覆う) / チャンク境界の結合 / 章が優先されること |
| `tests/test_pipeline_target.py` (新) | `target_mode="remaining"` の計算 / `remaining<=0` で機械候補 0 件 / `absolute` で**従来と同値** |
| `tests/test_scoring_forced.py` (追記) | fixed と重なる窓を飛ばす / fixed がパディングされない / 印が merge で OR される |
| `tests/test_keep_events.py` (追記) | `exclude_fixed` で fixed の中の保護が消える / 部分的な重なりの切り落とし / `source="request"` が総量の上限に数えられない |
| `tests/test_clip_writer_keeps.py` (追記) | fixed が `protect_ranges` へ渡り、**その区間に編集点が立たない** / `protect_silence_cut=false` で従来どおり切られる |
| `tests/test_plan_validator.py` (追記) | fixed が V16 で広げられない / 畳み込み → 差し戻し → `_fit_duration` の順になっている (詳細は `docs/error/20261204/resolve.md` §8) |
| `tests/test_planner.py` (追記) | `fixed_sections` が落ちたら差し戻す / 縮められたら戻す |
| `tests/test_reviewer.py` (追記) | fixed に対する trim / drop / reorder が採用されない |
| `tests/test_ai_config.py` (追記) | 新しい鍵の既定値。**既存の厳密一致テストは 2026-12-03 時点で既知の失敗**であり、ver17 で直すものではない |

**回帰の本体**: `ai.request.spans.enabled=false` かつ `ai.scan.map.enabled=false` かつ
`target_mode="absolute"` のとき、**呼び出し回数・payload・候補の秒数が ver16 と一致する**こと。

## 13. 採らなかった案

| 案 | 採らない理由 |
|---|---|
| 全長を候補にして AI に全部見せる | 文字起こしが 3 時間級・入力トークンが上限 (300k) を超える。地図 → 割付 のほうが安い |
| 指示を文 (`text_rules`) だけで効かせる | **2026-12-04 に失敗した方法そのもの**。候補に無い区間は構成が選べない (`prompts.py:76` の規約) |
| 構成 AI に時刻を作らせる (規約を外す) | 存在しない秒・素材の外を指す指示が出る。ver14 までの「適用できませんでした」が増える |
| 優先順位を設定で入れ替えられるようにする | 「機械が指示より優先」は要望と逆で、作っても使わない。段ごとの on/off で足りる |
| 分割出力 (§8.2 B) を ver17 で作る | 画面・再開・ポイント・結合の全部に波及する。ver17 は A と C で成立するので分ける |
| 地図を専用の AI 呼び出しで作る | +16 回。スイープへ同梱すれば 0 回で済む |
| `keep_rules` に「セッション」の種類を足して表現する | ver15 は**点イベントの前後を守る**仕組みで、尺の長い区間は設計が合わない (`max_protect_sec` 180s) |

## 14. Q&A (実装前に確認したいこと)

### 14.0 回答済み (2026-12-04)

* **Q1 「フルで残す」に無音カットは掛けるか** → **掛けない** (利用者の回答)。
  fixed は ver15 の `keep` と同じく無音カットの対象外とし、素材の尺のまま残す。
  反映先: §4.4 (`keeps[]` へ合流・`source` を持たせる) / §4.5 (目標尺は 1:1 で引く) /
  §4.7 (定義の表) / §5.3 (総量の上限の対象外) / §8.1 (尺が縮まない) /
  §9 (`protect_silence_cut` の既定を true へ) / §10.1 (認識音声が縮まない) /
  §11 (実現率は係数なし) / §12 (テスト 2 件)

### 14.1 設計の既定で進められるもの (回答があれば上書きする)

* **Q3 指示したセッションが見つからないとき** → 既定: **確認ダイアログを出し、既定選択は「続ける」**
  (`on_not_found="ask"`)。地図の一覧を見せ、区間を手で選べる口も付ける
* **Q4 fixed にテロップ・レビュー・縦動画を掛けるか** → 既定: **テロップとレビューは掛ける**
  (テロップは ver14 の最優先事項)。**縦は fixed を効かせない** (§8.4)
* **Q5 「雑談は既存の処理で」のような残り枠への指示** → 既定: `text_rules` へ落とす
  (= 構成への文の指示)。残り枠の採点は ③ のまま変えない
* **Q6 優先順位を設定で変えられるようにするか** → 既定: **しない** (§13)

### 14.2 回答が欲しいもの

* **Q2 fixed の合計が完成尺の上限を超えたとき、どうしたいか** (§8.2)
  * **A** 上限を上げて 1 本にする (最大 60 分)
  * **B** セッションごとに分けて複数本にする ← 波及が大きいので ver18 を勧める
  * **C** 従来どおり尺内へ収める (指示は「優先」扱いに落ちる)
  * 設計の既定は「実行前に A / C を選ばせ、60 分を超えるときは C」
* **Q7 ver17 をどこまで一度に入れるか** (§15 の段階のどこで止めるか)

## 15. 実装順と影響範囲

**段階 0 — 先に入れる (別件・独立)**
`docs/error/20261204/resolve.md` の **R1 (V16 廃止)** と **R2 (V17 畳み込み)**。
R3 (素材の使い回し) と R4 (ログ・警告) は ver17 と並行でよい。

**段階 1 — 器だけ (指示の形 D と forced の受け皿)**
`ai/plan_schema.py` (`spans` のスキーマ) / `ai/user_request.py` (`Directive.spans`・
`apply_keep` の歯止め) / `ai/request_spans.py` (新) / `archive/pipeline.py` (`fixed` を
`forced` へ) / `archive/scoring.py` (重なりの除外・印) / `prompts.USER_REQUEST`
→ **この段階だけで「時刻を書いた指示」が効くようになる** (地図なしでも動く)

**段階 2 — 地図**
`ai/scene_scanner.py` (`segments[]` の同梱・`scene_scan-v2`) / `prompts.SCENE_SCAN` /
`ai/plan_schema.normalize_scan` / 章との優先 (`archive/category.py` の隣に置く)
→ **名前で書いた指示が効くようになる**

**段階 3 — 残り枠の計算と②の除外**
`archive/pipeline.candidate_target_sec` / `archive/keep_events.py` (`exclude`) /
`archive/config.py` (新しい鍵)
→ **指示の区間が尺の都合で消えなくなる**

**段階 4 — 構成・検証・レビュー・確認ダイアログ**
`ai/planner.py` (`fixed_sections` と差し戻し) / `prompts.PLAN` / `_USER_REQUEST_RULE` /
`ai/plan_validator.py` / `ai/reviewer.py` / `gui/ai_request_dialog.py` (形 B も見せる) /
`gui/archive_tab.py` (確認のブリッジ) / `ai/review_report.py` (指示の扱い節)

**段階 5 — 時間の回収 (任意)**
`ai/context_builder.py` (fixed を文字起こしから外す) / `ai.transcribe.reuse_existing` の実装

**触らないもの**: `timeline/` (編集情報の持ち方) / `modules/` (FFmpeg・Whisper の単機能) /
`export/` / `services/`。レンダリング以降は経路 A/B/C と同一のまま。

## 16. `docs/design/design.md` への反映 (実装後に行う)

* **付録 B (AI 処理) へ**: 形 D「区間の要求」・素材の地図・割付・固定シーンの扱い・
  指示の実現度の指標。AI を使うかどうかが未定の部分はここへ閉じる
* **本文へ**: `archive.scoring.target_mode` (= 候補の積み上げの目標尺) と
  `archive.keep_rules.exclude_fixed`、`keeps[]` の `source` と
  「総量の上限は `category` 由来だけで数える」こと。
  **AI を使わない実行でも効く**部分であり、切り戻しの鍵つきで本文の設定一覧へ足す
* 付録 B.6「AI を使わなくても効く部分」へ `target_mode` の 1 行を追記する

## 17. 実装 (2026-12-04 / 完了)

設計のとおり **段階 0〜4 と段階 5 の前半**を入れた。
試験は **3545 件が通る** (既知の 2 件を除く / §17.6)。

段階 0 (`docs/error/20261204/resolve.md` の R1〜R4) は先に入れてある
(同 §8.5)。V16 が既定で広げなくなり、V17 が同一区間のシーンを畳むため、
ここから下の「固定シーン」は**広げられも増えもしない**土台の上に乗っている。

### 17.1 段階 1 — 素材の地図 (§3)

| 入れた場所 | 中身 |
|---|---|
| `src/ai/plan_schema.py` | `scene_scan_schema` へ `segments` を足し、`normalize_segments()` を新設 (チャンクの外は丸める / 壊れた範囲と短すぎる区切りは落とす / 件数の上限。記録は **M1 / M2**) |
| `src/ai/prompts.py` | `SCENE_SCAN` へ地図の節を足した (**画面の文字をそのまま写す**・種類は match/menu/talk/replay/unknown・渡した範囲を覆う)。前置きが変わるため `scene_scanner._CACHE_PREFIX` を `scene_scan-v2` へ上げた |
| `src/ai/scene_scanner.py` | `scan(..., segments_out=…)` が各チャンクの地図を集め、`join_segments()` で**境界で切れた同じ見出しを 1 本へ**繋いでから返す (上限を超えるときは長い区間を優先) |
| `src/archive/pipeline.py` | `_run_scan()` が `(moments, segments)` を返すようになり、`_material_map()` が章・ジャンル区間・AI の地図を 1 本の地図へまとめる (何も無ければ全長 1 件)。`analyze()` の戻り値へ `segments` を足した |

**呼び出しは増えていない** (同じスイープの応答に同梱 / §3.2)。

### 17.2 段階 2 — 形 D と割付 (§4 / §5)

| 入れた場所 | 中身 |
|---|---|
| `src/ai/plan_schema.py` | `user_request_schema` へ 形 D (`spans[]` = `action` / `match{by,value,start,end}` / `why`) を足し、`normalize_user_request(..., max_spans=8)` が **U5** で件数と形を揃える |
| `src/ai/prompts.py` | `USER_REQUEST` を 4 つの入れ物へ振り分ける形へ書き直した (**区間の要求を最初に見る**・`keep` は種類だけ・`off` は明示されたときだけ・**秒を推測して作らない**)。`user_request._CACHE_PREFIX` → `user_request-v2` |
| `src/ai/user_request.py` | `Directive.spans` を足した。`apply_keep()` は**区間の要求があるとき `keep=off` を当てない** (2026-12-04 の事故の直接の原因) |
| `src/ai/request_spans.py` (新) | 名前 → 秒の突き合わせ。`normalize()` (NFKC + 小文字 + 区切り落とし) / 別名表の双方向引き / 部分一致 / `resolve_spans()` → `{fixed, banned, prefer, missing}` / `merge_ranges()` (**接するものは繋ぐが離れたものは繋がない**) / `achievement()` (§11)。Qt にも AI にも依存しない |
| `src/archive/pipeline.py` | `analyze(..., request_spans=…)` の順番を **地図 → 指示の割付 (優先①) → カテゴリー規則 (優先②) → 機械採点 (優先③)** へ組み替えた。割り付いた区間は `kind="fixed"` の強制区間として候補へ入り、`keep_events.from_fixed()` で無音カットの保護へも入る |
| `src/archive/scoring.py` | `select_top_events(..., avoid=…)` が指示・禁止の区間と重なる窓を飛ばす。`kind="fixed"` の強制区間は `fixed` / `fixed_labels` を持ち (マーカーや保護とは**別の印**)、`_merge_time_sections` で OR される |
| `src/gui/archive_tab.py` | 採点のワーカーが `request_spans=directive.spans` を運ぶ |

### 17.3 段階 3 — 残り枠と②の除外 (§4.4 / §5.3)

| 入れた場所 | 中身 |
|---|---|
| `src/archive/pipeline.py` | `candidate_target_sec(settings, kept, fixed_sec, machine_kept)`。`target_mode="remaining"` のとき **完成尺 - 指示の秒**だけ集め、指示だけで足りていれば **0.0** を返す (`top_n` へ落とさない)。割り戻しは保護を含めない残存率 (`machine_kept`) で行う |
| `src/archive/keep_events.py` | `detect(..., exclude=…)` が**指示の区間の中のアンカーを落とす** (もう残るため)。`to_protect_ranges(..., exclude_sec=…)` は総量の上限の母数を「全長 − 指示」にする。`ORIGIN_CATEGORY` / `ORIGIN_REQUEST` と `by_origin()` で出どころを分けた |
| `src/archive/config.py` | `keep_rules` に `exclude_fixed` (+ 段階 0 の `warn_ratio` / `warn_sec`) |

### 17.4 段階 4 — 構成・検証・レビュー・確認 (§6 / §7 / §8)

| 入れた場所 | 中身 |
|---|---|
| `src/ai/planner.py` | `fixed_sections()` が固定区間を**シーンを跨がない形** (`scene_ref` + `must_use_full`) で構成へ渡す。`restore_fixed()` が落とされた節を差し戻し、縮められた節を元の幅へ戻す (**P5 `fixed_restored`**)。`_fit_sections` は尺を詰める**前**に差し戻し、`fallback_video_plan(..., fixed=…)` は縮退でも固定の枠を先に取る。`_CACHE_PLAN` → `plan-v2` |
| `src/ai/prompts.py` | `PLAN` へ「`fixed_sections` は必ず全部使う」、`_USER_REQUEST_RULE` へ **優先順 ①指示 → ②カテゴリー → ③既定** と「固定区間は切らない」 |
| `src/ai/plan_validator.py` | `validate(..., fixed=…)` が畳み込みの後・尺調整の**前**に `_restore_fixed()` を通す (**V18**: 一致 → 印だけ / 一部 → 覆う側へ広げる / 欠落 → 挿し直す)。固定シーンは **V10 の間引きと末尾切りから外す** |
| `src/ai/reviewer.py` | `apply_issues(..., fixed=…)` が固定区間に掛かる `trim` / `drop` を当てず、`reorder` は固定があるとき一切当てない (**P4 `fixed_protected`**) |
| `src/pipeline/ai_runner.py` | `run_plan(..., fixed=…)` と `reviewer.review(..., fixed=…)` へ運ぶ。`_fixed_applies()` が `apply_to` に無い出力先 (縦など) では固定を効かせない |
| `src/gui/archive_tab.py` | `_confirm_fixed()` = 実行前の確認 **1 枚** (① 見つからない語 ② 完成尺の上限超え ③ ほぼ全部が固定)。②は 3 択 — **A 上限を上げる** (`_raise_max_sec` / この実行だけ / 3600 秒まで)、**C 尺内に収める** (固定を外し呼び名を文の指示へ移す)、やめる。**B 分けて出すは未対応**と画面に書いてある (§13) |
| `src/gui/ai_request_dialog.py` / `ai_request_settings_dialog.py` | 形 B (必ず残す区間の規則) を形 C と同じ 1 枚に並べて許可を取る。断られたら**両方**捨てる |
| `src/ai/review_report.py` | 読み物の先頭へ「**指示の扱い**」節 (実現度の 1 行 + 割り付いた区間の表 + **割り付かなかった語とその理由**) |

### 17.5 段階 5 — 時間の回収 (§10.1)

| 入れた場所 | 中身 |
|---|---|
| `src/pipeline/ai_runner.py` | `_candidates_outside_fixed()` — **固定区間に丸ごと入る候補は評価用の文字起こしをしない**。評価せずに残すことが決まっており、48 分の固定は認識だけで約 43 分掛かる。半分だけ掛かる候補は残す。全部が固定の中なら 1 件だけ残す |
| 同上 | `_record_achievement()` — §11 の 6 指標をログ 1 行と `<project>.plan.json` の `generated.request` へ。出力の秒は `prepared` の `keep_segments` を VOD の秒へ戻して数える |

**入れなかったもの**: `ai.transcribe.reuse_existing` (書き出し段が候補の文字起こしを使い回す)。
固定区間を評価用の認識から外した結果、**固定は 1 回だけ認識される**ようになり、
二重認識が残るのは固定でない候補だけになった。ここの使い回しはテロップの本文に
直接効く部分であり (テロップ自動化が最優先 / `docs/request/ver14`)、
**別の ver で単体で入れたい**。

### 17.6 設定 (3 か所を同じ値で)

`src/ai/config.py` / `src/settings/settings_window.py` / `src/settings/setting.json`。
`setting.json` は生きた設定のため**鍵を 1 つずつ**足した。構造比較 (`git show HEAD` と
の葉の突き合わせ) で、増えた葉は **24 件** (段階 0 の 5 件 `ai.plan.cover_protect` /
`ai.plan.dedupe.*` と、段階 0 の警告 2 件を含む)、**消えた鍵は 0 件**、値が変わったのは
アプリ自身が書く生きた状態だけ (`ai.consent.accepted_version` / `timeline.project.recent*` /
画面の位置) であることを確かめた。

| キー | 既定 |
|---|---|
| `ai.request.spans.enabled` / `.max_spans` / `.ask_ai` / `.confirm` | `true` / `8` / `true` / `true` |
| `ai.request.spans.on_not_found` / `.max_fixed_ratio` / `.apply_to` | `"ask"` / `0.8` / `["youtube_long"]` |
| `ai.request.spans.protect_silence_cut` | `true` (= Q1 の回答「無音カットはしない」) |
| `ai.request.spans.aliases` | 予選 / 決勝 / スプリント / フリー走行 の 4 語 |
| `ai.scan.map.enabled` / `.max_segments` / `.min_segment_sec` | `true` / `40` / `60` |
| `archive.scoring.target_mode` | `"remaining"` |
| `archive.keep_rules.exclude_fixed` | `true` |

**切り戻し**: `ai.request.spans.enabled=false` + `ai.scan.map.enabled=false` +
`archive.scoring.target_mode="absolute"` で ver16 の振る舞いへ戻る。

### 17.7 テスト

| ファイル | 足した組 |
|---|---|
| `tests/test_request_spans.py` (新) | 14 件 — 正規化・別名・部分一致・種類・時刻・地図なし・`prefer` が枠を取らない・接する/離れた区間・実現度 |
| `tests/test_scene_map.py` (新) | 9 件 — `normalize_segments` 6 件 / `join_segments` 3 件 |
| `tests/test_pipeline_target.py` (新) | 13 件 — 残り枠の計算・`absolute` が ver16 と同値・`machine_kept` で割り戻す・指示と重なる窓を飛ばす・固定はパディングされない・指示の中の保護を作らない |
| `tests/test_archive_tab_fixed.py` (新) | 9 件 — 何も当たらなければ聞かない / 見つからない語 / `on_not_found` / `confirm=false` / 上限はこの実行だけ上げる / 尺内に収めると呼び名が文の指示へ移る |
| `tests/test_ai_planner.py` (追記) | 8 件 — 固定の渡し方・`apply_to`・差し戻し・広げ直し・縮退でも先に確保 |
| `tests/test_ai_plan_validator.py` (追記) | 6 件 — V18 の 3 通り・素材の外は丸める・尺の上限でも落とさない・固定なしでは何も起きない |
| `tests/test_ai_reviewer.py` (追記) | 5 件 — `trim` / `drop` / `reorder` を当てない・無関係なシーンは直す・固定なしでは従来どおり |
| `tests/test_ai_runner.py` (追記) | 5 件 — 固定の中の候補を認識しない・全部固定なら 1 件残す・`apply_to` の絞り込み |

### 17.8 既知の失敗 2 件 (この変更とは無関係)

`docs/error/20261204/resolve.md` §8.6 と同じ 2 件。

* `test_ai_config.test_setting_json_matches_default_settings` — 生きた
  `setting.json` の値 (`ai.enabled` / `consent.accepted_version` /
  `max_output_tokens`) が既定と違うため。**鍵の一覧は一致している**
  (今回足した 21 件を含む)
* `test_updater_verify.test_hash_mismatch_removes_file` — `%TEMP%` に残る
  実際の更新取得物を試験が拾うため

### 17.9 判断したこと (§14.2 の未回答分)

* **Q2 指示の尺が完成尺の上限を超えたとき** → 設計の勧め (A + C を 1 枚で選ばせ、
  B は未対応と書く) をそのまま実装した。**長い工程 (取得・認識) の前に出る**
* **Q7 実装範囲** → 段階 0〜4 と段階 5 の前半 (固定を認識から外す) までを入れた。
  `reuse_existing` は §17.5 の理由で別の ver へ回した
