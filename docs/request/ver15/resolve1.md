# ver15 resolve1 — 配信カテゴリーごとに「必ず残す区間」を決める (設計)

対象要望: `docs/request/ver15/request1.md` (2026-12-03)
関連: `docs/AiEditor/resolve2.md` (採点スイープ) / `docs/request/ver3/resolve16.md`
(ストリームマーカー = 「必ず残す区間」の前例) / `docs/quality/resolve1.md` §2.3

> **この文書は設計である。実装はレビュー後** (`docs/CLAUDE.md`「実装前に設計を行うこと」)。
> 現行仕様へ反映する分は `docs/design/design.md` の**付録 B** へ入れる (本文へは入れない /
> AI 処理は採否未定のため)。

## 0. 結論 (何を作るか)

5 段に分ける。**前の段が落ちても後ろの段は従来どおり動く**ことを全段の条件にする。

| 段 | 作るもの | AI | 落ちたときの挙動 |
|---|---|---|---|
| R1 | カテゴリー取得 (`twitch_source.video_meta`) | 不要 | カテゴリー無し = 従来と同一 |
| R2 | ジャンル判定 (`archive/category.py`) | 任意 | `unknown` ジャンルの規則で動く |
| R3 | ジャンル別の保護規則 (設定) | 不要 | 規則が空 = 保護なし = 従来と同一 |
| R4 | イベント検出 (`archive/keep_events.py`) | 一部 | 音とコメントだけで検出する |
| R5 | 保護の適用 (候補選択 / 無音カット / AI / 編集画面) | 不要 | 保護 0 件 = 従来と同一 |

**R1〜R3 は確実に作れる。R4 の「キル/デス/クラッシュをフレームから当てる」だけが
本質的に難しい** (§6 で費用と精度まで含めて設計し、代替の退避を置く)。

> **2026-12-03 の回答で確定した 4 点**(詳細は §13.1):
> ① 点イベントの前後は**一律 10 秒**。連続発生時は**重ねる** (§5.1 / §5.1.1)
> ② IRL の「周辺 2 分」は**前後 1 分ずつ** (§5.1)
> ③ **AI の映像イベント検出 (D3) を使う** = 既定 ON (§6.3)
> ④ **機械式採点だけの実行では保護しない。AI 採点が走った実行でだけ行う** (§7.0)

### 0.1 要望との対応

| 要望 | 実現 |
|---|---|
| カテゴリーを取得する | R1 (`twitch-dl info --json` の `game` / `chapters`) |
| FPS: キル・デス | R4 の D3 (映像イベント / **使用する** = 既定 ON)。使えない日は D1 の音で代替 |
| レース: スタート・ゴール・クラッシュ・危ないシーン | R4 の D3。「危ない」の定義は設定文で持つ (§6.3.3) |
| LOL: キル・デス・交戦 | R4 の D3 (`fight` は区間イベント) |
| IRL: 大きいリアクション | R4 の D1 (音) + D2 (コメント) — **AI 無しで成立する** |
| 「前後 1 分」「周辺 2 分」 | R3 の前後パディング (点イベントは一律 10 秒 / リアクションと交戦は前後 60 秒) |
| **ここは無音カットをしたくない** | R5-2 (`silence_cutter` へ保護区間を渡す) |

---

## 1. 現状調査 (この設計の根拠)

### 1.1 カテゴリーは取れる (実測)

`src/archive/twitch_source.py:212 _info_json()` が `twitch-dl info --json` を叩いており、
今は**画質一覧 (`list_qualities`) と全長 (`video_length_sec`) にしか使っていない**。
応答には `twitchdl/twitch.py VIDEO_FIELDS` のとおり `game {id name}` が入る。

```
$ python -m twitchdl info 2938816056 --json
{"id": "2938816056", "title": "rd2", "game": {"id": "93798731", "name": "F1 25"},
 "broadcastType": "HIGHLIGHT", "lengthSeconds": 6524, …, "chapters": []}
```

* `game` は VOD 全体の 1 件。**配信中にゲームを変えた回は `chapters[]`**
  (`node.game` / `positionMilliseconds` / `durationMilliseconds`) に区間ごとで入る。
  `chapters` は `VideoPlayer_ChapterSelectButtonVideo` の persisted query で取るため、
  Twitch 側の仕様変更で**空になりうる** (twitch-dl 自身も失敗を警告だけで流す)。
* 追加の通信は**無い**。`_info_json` は VOD 取得の前にすでに 1 回走っている (画質一覧)。
  1 回の応答を使い回せば、カテゴリー取得のための往復は 0 回で済む (§3.1)。
* Helix (`archive/twitch_auth.py`) は使わない。`GET /helix/videos` にゲーム名は無く、
  マーカー用スコープとも関係しない。

### 1.2 置き場は既にあり、今は空のまま通っている

| 口 | 現状 |
|---|---|
| `modules/subtitle_generator.py:3027` | `vod_title=getattr(context,"vod_title","")` / `vod_game=…` を読むが、**`context.vod_title` / `vod_game` をセットするコードがどこにも無い** (grep で代入 0 件)。`build_initial_prompt` は常に空 = Whisper の initial_prompt にゲーム名が乗っていない |
| `pipeline/ai_runner.py:374 run_ai(source=…)` | `{"video_id","title","game",…}` を受ける仕様。呼び出し元 `gui/archive_tab.py:1165` は **`{"video_id": …}` しか作っていない** |
| `ai/context_builder.py:346` / `ai/planner.py:109` / `ai/review_report.py:120` | `source["game"]` を AI の payload とレビュー読み物へ流す口は**できている** |

→ **R1 は「新しい配線」ではなく「空いている口を埋める」作業**である。
副産物として、文字起こしの initial_prompt にゲーム名・配信タイトルが入る
(固有名詞の誤認識は ver14 で実測した手直しの原因の 1 つだった)。

### 1.3 「必ず残す区間」の前例 = ストリームマーカー

`ver3/resolve16` が同じ形を実装済みで、**今回はこの道をそのまま広げる**。

```
markers → marker_source.to_sections(前後 N 秒, duration)
        → pipeline.analyze(forced=…) → scoring.select_top_events(forced=…)
        → 枠 (top_n) を消費せずに候補へ合流し、重なりは _merge_time_sections が統合
        → clip 辞書の marker / marker_labels → clip_writer → Timeline の clip_meta
```

* `scoring.py:374` の時点で**パディングを付け直さない** (前後 N 秒の指定そのものが余白)。
* 採点には混ぜない (点を歪めない)。合流だけ行う。

**ただしマーカーは「セクションとして必ず入れる」までで、無音カットは普通に掛かる。**
今回の要望はここが違う (§5.2 / §7.2)。

### 1.4 無音カットの口

| 場所 | 役割 |
|---|---|
| `modules/silence_cutter.py:103 build_keep_segments(silence_ranges, total, min_segment_sec)` | 無音区間 → 残す区間。**ここが唯一の算出元** |
| `silence_cutter.py:451 run(context)` | 実カット (従来画面経路) |
| `silence_cutter.py:535 detect_edit_points(context)` | 実カットせず編集点だけ (Timeline 経路 / 経路 B・D の本線) |
| `archive/clip_writer.py:741` | `_prepare_edit_points` 経由で上を呼ぶ。素材は**クリップごとの `normalized.mp4`** |
| `archive/clip_writer.py:709 media_vod_start` | 素材の先頭が VOD の何秒か (`cut_origin.measure` の実測値) |

→ 保護区間は **VOD の絶対秒**で作り、`build_keep_segments` へ渡す直前に
`素材内の秒 = VOD 秒 − media_vod_start` へ直す (§7.2)。

### 1.5 使える測定と、使えない測定

| 材料 | 粒度 | 出どころ | 判定に使えるか |
|---|---|---|---|
| RMS / Peak の **1 秒値** | 1 秒 | `archive/features.py:99 scan_audio()` の `per_sec` (全長 1 パス・既に走っている) | ◎ リアクション検出に十分 |
| セル (音量・無音率・コメント数・ｗ数) | `slide_sec` = 60 秒 | `features.extract_cells` | △ 粗い。イベントには使えない |
| コメント (時刻・本文・エモート) | 1 件単位 | `archive/comment_source.py` | ○ 急増の検出に使える |
| **静止画フレーム** | **30 秒間隔** | `ai/config.py scan.frame_interval_sec = 30` / `max_frames = 400` | ✗ **キル 1 回 (数秒) は原理的に写らない** |

**ここが本件の核心である。** 既存の採点スイープのフレームは 30 秒に 1 枚であり、
「キルした瞬間」「クラッシュした瞬間」は**ほぼ必ずフレームの間に落ちる**。
要望を満たすには、密なフレームを**どこかに限って**抜く必要がある (§6.3)。

---

## 2. 全体の流れ

```
[Twitch]
  twitch-dl info --json ──┬─ playlists → 画質 (従来)
                          ├─ game / chapters ─→ R1 video_meta()
                          └─ title ───────────┘
                                   │
                  R2 category.genre_timeline(meta, duration, settings)
                                   │  [{start,end,genre,game}]
                                   ▼
  features.scan_audio (既存/1 パス) ──→ per_sec RMS/Peak
  comment_source (既存) ─────────────→ comments
  ai/scene_scanner (既存/30 秒フレーム) → moments
                                   │
                  R4 keep_events.detect(...)      ← D1 音 / D2 コメント / D3 AI 映像
                                   │  [{start,end,kind,genre,score,label}]
                                   ▼
                  R3 規則で前後パディング → keep_events.to_protect_ranges()
                                   │  保護区間 (VOD 絶対秒・統合済み)
            ┌──────────────────┼───────────────────┬────────────────┐
            ▼                  ▼                   ▼                ▼
 R5-1 候補選択へ合流    R5-2 無音カットの保護   R5-3 AI へ知らせる  R5-4 編集画面へ表示
 (forced / 枠を消費      (build_keep_segments     (payload の        (clip_meta /
  しない)                 の protect)              keep_ranges)       保存)
```

---

## 3. R1 — カテゴリーの取得

### 3.1 `twitch_source.video_meta()` (新設)

```python
# VOD のメタ情報 (タイトル・カテゴリー・章) を返す (ver15 resolve1 §3.1)
#
# `twitch-dl info --json` の 1 応答から取れるものだけを写す。**追加の通信はしない**
# (画質一覧 list_qualities と同じ _info_json を使う)。
# 取れなければ空の辞書を返す。カテゴリーは「あれば使う」ものであり、
# 取れないことで VOD 取得も採点も止めてはならない (コメント取得と同じ規約)。
#
# 戻り値:
#   {"video_id","title","game","game_id","length_sec","broadcast_type",
#    "chapters":[{"start":秒,"end":秒,"game","game_id","description"}]}
def video_meta(video_id, twitch_dl_path="twitch-dl", ffmpeg_dir=None, data=None):
```

* `data` を渡せば既に取った JSON を渡せる (**1 本の VOD で `info` を 2 回叩かない**)。
  `download_vod` は内部で `list_qualities` を呼ぶため、そこで取った JSON を
  `details` 経由で返す口を足す (`_fill_source_details` に `title`/`game`/`chapters` を追加)。
* `chapters[].start` は `positionMilliseconds / 1000`、`end` は
  `start + durationMilliseconds / 1000`。**VOD 先頭からの相対秒**であり、
  マーカーの `offset_sec` と同じ基準 (`resolve16` §2.4)。
* 章が全長を覆っていない隙間 (配信断・取得範囲外) は `game` を VOD 全体の値で埋める。

### 3.2 どこから呼ぶか

```
gui/archive_tab.py  AnalyzeWorker._fetch_twitch()
  ├ twitch_source.download_vod(..., details=vod_source)     ← 既存
  │    └ _fill_source_details が title/game/game_id/chapters も詰める  ← 追加
  ├ twitch_source.download_chat(...)                        ← 既存
  └ _fetch_markers(video_id)                                ← 既存
  → return input_path, comments, markers, vod_source
```

* ローカル動画経路 (`mode != twitch`) では `vod_source` が `None` のまま
  = **カテゴリー無しで従来どおり動く**。
* 「続きから」(`project_resume`) では保存済みプロジェクトの
  `source.archive.vod_source` から読む (§3.3)。再取得はしない。

### 3.3 保存 (プロジェクトへ残す)

`archive/timeline_builder.py:220 _trim_vod_source()` が保存用の欄を絞っているため、
ここへ 3 欄を足す (既存プロジェクトとの差分を増やさないため、**値があるときだけ書く**)。

```
source.archive.vod_source = {
  provider, video_id, quality, vod_duration_sec, fetched_at,   # 既存
  title, game, game_id,                                        # 追加
}
source.archive.category = {"genre": "race", "game": "F1 25",
                           "chapters": [...], "decided_by": "map"}   # 追加 (§4.4)
```

カテゴリーを保存する理由は 3 つ。① 再編集・セクション追加で再取得せずに同じ規則を使う
② 保護区間が「なぜ残っているか」を後から説明できる ③ VOD を手放した後も残る。

### 3.4 副産物 — 文字起こしの initial_prompt

`clip_writer.prepare_one_clip` が作る `PipelineContext` へ
`vod_title` / `vod_game` を立てる (§1.2 の死んだ口を生かす)。
`subtitle.initial_prompt_from_vod` は既定 true なので、**設定を増やさずに効く**。

> 注: これは AI を使わない経路 B でも効く。付録 B 側ではなく
> `design.md` 本文の文字起こしの節へ 1 行足す対象である (§15)。

---

## 4. R2 — ジャンル判定

### 4.1 ジャンルの語彙

| ジャンル | 要望の呼び方 | 例 |
|---|---|---|
| `fps` | FPS系 | Apex Legends / VALORANT / Call of Duty / Counter-Strike / Overwatch 2 / Fortnite / PUBG / Rainbow Six Siege |
| `race` | レース系 | **F1 25** / Gran Turismo 7 / Assetto Corsa / Forza Horizon / iRacing / Mario Kart 8 Deluxe |
| `moba` | LOL系 | League of Legends / Dota 2 / Pokémon UNITE / Heroes of the Storm |
| `irl` | IRL・JustChatting系 | Just Chatting / IRL / Travel & Outdoors / ASMR / Talk Shows & Podcasts / Music / Special Events |
| `unknown` | (どれでもない) | 上に無いゲーム全部 |

`lol` ではなく `moba` と名付ける。LoL 以外の同型 (Dota 2 等) を同じ規則に入れたいが、
`lol` という名前だと「LoL 専用」と読めてしまうため。要望の「LOL系」= `moba`。

### 4.2 対応表は `setting.json` に持つ (ハードコード禁止)

`docs/CLAUDE.md`「ハードコードは禁止し、設定可能な値は setting.json で管理する」に従う。
ゲームは毎月増えるため、**利用者が設定画面から足せる**ことが要件になる。

```jsonc
"archive": {
  "category": {
    "enabled": true,
    "use_chapters": true,          // 配信中のゲーム切替を区間として扱う
    "default_genre": "unknown",    // 判定できなかったとき
    "classify_with_ai": false,     // 未知のゲーム名を AI(classify) で判定する (§4.3)
    "genre_map": {
      "fps":  {"ids": [], "names": ["Apex Legends", "VALORANT", …],
               "keywords": ["call of duty", "counter-strike", "battlefield", "halo"]},
      "race": {"ids": ["93798731"], "names": ["F1 25", "Gran Turismo 7", …],
               "keywords": ["f1 2", "forza", "assetto", "racing", "mario kart"]},
      "moba": {"ids": [], "names": ["League of Legends", "Dota 2", …], "keywords": []},
      "irl":  {"ids": [], "names": ["Just Chatting", "IRL", …],
               "keywords": ["chatting", "podcast", "asmr", "travel"]}
    }
  }
}
```

判定の順序 (**先に当たったもので確定**):

1. `game_id` が `ids` に一致 (Twitch の ID は改名でも変わらないため最も強い)
2. ゲーム名が `names` に一致 (比較は小文字化 + 空白/記号を詰めた正規化で行う)
3. 正規化した名前が `keywords` のどれかを**含む** (シリーズ物を 1 行で拾う)
4. `classify_with_ai` が true かつプロバイダーが使えるなら AI へ 1 回聞く (§4.3)
5. `default_genre` (= `unknown`)

### 4.3 未知のゲーム名を AI へ聞く (任意・既定 OFF)

`ai/config.py` に `ROLE_CLASSIFY = "classify"` と
`models.classify = "claude-haiku-5-5"` / `effort.classify = "low"` が**既に定義済みで、
どこからも使われていない**。サーバーの役の許可リストにも `classify` は入っている
(`ai/scene_scanner.py:133` の注記)。ここを初めて使う。

* 送るのは**ゲーム名だけ** (`{"game": "F1 25", "genres": ["fps","race","moba","irl"]}`)。
  VOD ID・タイトル・パス・利用者の情報は送らない (`ai/context_builder.py` §5.5 の方針)。
* 応答は `{"genre": "race", "confidence": 0.0-1.0}` の JSON スキーマ 1 件。
* 1 本あたり**最大 1 回**。結果は `%LOCALAPPDATA%\Stretheus\ai\genres.json` へ
  `{"<game_id または 正規化名>": {"genre","confidence","at"}}` で控え、次回は聞かない
  (置き場と読み書きは `ai/store.py` の `load_json` / `save_json` を使う)。
* `confidence` が `category.classify_min_confidence` (既定 0.7) 未満なら `unknown`。
* **既定 OFF** にする理由: カテゴリーの誤判定は「残す区間の規則が丸ごと変わる」
  ため、黙って推測させない。利用者が表へ 1 行足すほうが確実である。
  **これは §6.3 の映像イベント検出 (D3 / Q4 で「使用する」と決まった) とは別の鍵**である。
  D3 は「画面を見て出来事を拾う」、こちらは「ゲーム名からジャンルを当てる」であり、
  後者は外した場合の影響 (規則ごと入れ替わる) が大きいため分けて持つ。

### 4.4 ジャンルの時間割 (`genre_timeline`)

```python
# ジャンルの時間割を返す (ver15 resolve1 §4.4)
# 章 (chapters) があればゲームの切替ごとに区間を作り、無ければ全長 1 区間。
# 戻り値: [{"start","end","genre","game","game_id","decided_by"}] (start 昇順・隙間なし)
def genre_timeline(meta, duration_sec, settings):
```

ジャンルごとの規則は**この時間割に重なる区間だけ**へ適用する。
FPS とレースを続けて配信した回でも、前半に FPS の規則、後半にレースの規則が効く。

---

## 5. R3 — ジャンル別「必ず残す区間」の定義

### 5.1 イベント種別と前後パディング

**2026-12-03 の回答で確定した値**(Q1 = 一律 10 秒 / Q2 = 前後 1 分ずつ)。

| ジャンル | イベント `kind` | 前 (秒) | 後 (秒) | 要望の文 |
|---|---|---|---|---|
| `fps` | `kill` | 10 | 10 | キルしたシーンを残す |
| `fps` | `death` | 10 | 10 | キルされたシーンを残す |
| `fps` | `reaction` | 60 | 60 | その周辺でリアクションしているシーン前後 1 分 |
| `race` | `start` | 10 | 10 | スタートのシーンを必ず残す |
| `race` | `goal` | 10 | 10 | ゴールのシーンを必ず残す |
| `race` | `crash` | 10 | 10 | クラッシュシーンを残す |
| `race` | `danger` | 10 | 10 | 危ないシーンを残す |
| `race` | `reaction` | 60 | 60 | リアクションしているシーンの前後 1 分 |
| `moba` | `kill` / `death` | 10 | 10 | キルした/された |
| `moba` | `fight` | 60 | 60 | 交戦しているシーン + その前後 1 分 |
| `irl` | `reaction` | 60 | 60 | 大きくリアクションを取っている周辺 2 分 (= 前後 1 分) |
| `unknown` | `reaction` | 60 | 60 | (保険。ジャンル不明でも音の山は守る) |

* **点イベント (キル・デス・クラッシュ・スタート・ゴール・危ない) は前後 10 秒**で一律。
  種類ごとに違う値を持たせない (利用者の指示)。設定で個別に変えることはできる (§8)。
* `fight` は**区間イベント** (開始と終了を持つ) として扱い、その両端へ 60 秒を足す。
  他は**点イベント** (時刻 1 点) として前後を足す。
* `irl` の「周辺 2 分」は**前後 1 分ずつ** (= 合計 2 分)。

### 5.1.1 連続して起きたときは重ねる (Q1 の後半)

> 「例えば連続でクラッシュ、キルが発生した場合は重複するようにする」

* 前後 10 秒を足した区間が重なったら**和集合として 1 つの区間へ繋ぐ**。
  片方を捨てたり、短いほうへ詰めたりしない。
  例: クラッシュが 100s / 115s / 128s に続いたとき
  → `90-110` + `105-125` + `118-138` = **`90-138` (48 秒) の 1 区間**。
* したがって `max_protect_sec` (§5.3) は**1 件のイベント**に掛ける上限であり、
  **繋がった結果の区間には掛けない**。連続発生で長くなるのは意図どおりである。
* イベントの種類が違っても繋ぐ (キル → クラッシュ → リアクションの連鎖も 1 区間)。
  区間のラベルは**繋いだ全部を並べる** (`["キル", "クラッシュ"]`)。

### 5.2 保護区間 = 「候補に入れる」+「無音カットしない」

要望の「ここは無音カットをしたくない」を、既存のマーカーと**別の性質**として定義する。

| 性質 | マーカー (ver3 resolve16) | カテゴリーの保護区間 (本件) |
|---|---|---|
| 候補 (セクション) へ必ず入る | ○ | ○ |
| 枠 (`top_n`) を消費しない | ○ | ○ |
| 採点へ混ぜる | × | × |
| **無音カットを掛けない** | × (普通に掛かる) | **○ 掛けない** |

### 5.3 保護の上限 (暴走の止め方)

保護は尺を伸ばす方向にしか働かない。検出が誤爆したとき 1 本が無限に伸びないよう、
**素材尺に対する保護の割合**で頭を打つ。

* `keep_rules.max_protect_ratio` (既定 0.35) を超えたら、**点 (`score`) の低い
  イベントから落とす**。落とした件数はログと AI レポートへ残す。
* **1 件のイベント**から作る区間の上限 `max_protect_sec` (既定 180)。超えたら中心から
  前後へ切る。**繋がった結果の区間には掛けない** (§5.1.1 / 連続発生は重ねるのが要望)。
* 保護区間同士の隙間が `merge_gap_sec` (既定 5) 以内なら 1 つへ繋ぐ
  (細かい穴で素材が刻まれるのを防ぐ。`section_add.used_gap_merge_sec` と同じ考え方)。
  重なっている場合は隙間に関係なく繋ぐ (和集合)。

---

## 6. R4 — イベントの検出

**3 層に分ける。下の層だけでも要望の一部 (リアクション) は満たせる。**

| 層 | 名前 | 取れるもの | 費用 | AI |
|---|---|---|---|---|
| D1 | 音のリアクション | `reaction` | 0 (既存の 1 パス解析を読むだけ) | 不要 |
| D2 | コメントの急増 | `reaction` の裏づけ | 0 | 不要 |
| D3 | AI の映像イベント | `kill` `death` `crash` `start` `goal` `danger` `fight` | 呼び出し 最大 12 回 | 要 |

### 6.1 D1 — 音のリアクション検出 (`keep_events.detect_reactions`)

材料は `features.scan_audio()` の `per_sec[i] = {"rms","peak"}` (**1 秒値・全長**)。
採点のために**既にもう測ってある**ので、追加のデコードは発生しない
(`analysis["audio_scan"]` として `pipeline.analyze` の戻り値に入っており、
書き出しへも引き継がれている)。

```
baseline(t) = median(rms[t-baseline_sec … t-1])        # 既定 baseline_sec = 60
rise(t)     = rms[t] - baseline(t)
立ち上がり  : rise(t) >= rise_db                        # 既定 6.0 dB
イベント    : 立ち上がりが min_sec 以上続く             # 既定 1.0 秒
同一視      : 直前のイベント終端から cooldown_sec 以内は同じイベントへ畳む  # 既定 10 秒
点 (score)  : max(rise) を 0..100 へ正規化 (rise_db..rise_db+12dB を 0..100 に写す)
```

* 欠損秒 (`None`) は中央値の計算から外す (`features` が穴を `None` で残す仕様)。
* **絶対音量ではなく直近との差で測る**。配信ごとのマイク音量差を吸収するためで、
  `scoring.loudness_norm` が全長で正規化しているのと同じ理由。
* ラウドネス正規化 (`loudness_scope = "vod"`) は**全体へ同じゲイン**を掛けるので、
  差分で測るこの式は正規化の前後で変わらない。
* 上限 `max_reactions` (既定 60 件 / 1 本)。超えたら点の高い順に残す。

### 6.2 D2 — コメントの急増 (`keep_events.detect_comment_spikes`)

`comment_source` の正規化済みコメントを 10 秒窓で数え、
**平均件数/分の `ratio` 倍** (既定 3.0) を超え、かつ `min_count` (既定 5) 件以上の窓を
イベントとする。平均は `comment_source.average_comments_per_min` (既存) を使う。

* D2 単独では保護しない。**D1 と重なったときに `score` を `bonus` (既定 +15) 足す**だけ。
  視聴者が騒いだ所は配信者のリアクションと一致しやすいが、
  コメントだけで騒ぐ場面 (雑談への反応) を保護まで広げると誤爆が増える。
* `count_laugh_words` / `count_laugh_emotes` (既存) の語も数に入れる。

### 6.3 D3 — AI の映像イベント検出 (`ai/event_scan.py` 新設)

#### 6.3.1 なぜ既存の採点スイープでは足りないか

`ai.scan.frame_interval_sec = 30` は「山のある区間」を探すための粒度である。
キル 1 回 (約 2〜4 秒)・クラッシュ (約 2 秒) は 30 秒の隙に落ちるため、
**今のフレームからは当てられない** (§1.5)。
一方、全長を 2 秒間隔で抜くと 6,500 秒の VOD で 3,250 枚 = 1 コール 16 枚で 203 回。
`ai.cost.max_calls_per_project = 60` を大きく超え、実費も合わない。

#### 6.3.2 アンカー方式 (採る案)

**D1 が見つけた「音の山」を手がかりに、その周りだけ密に見る。**
ゲームのイベント (キル・クラッシュ) は配信者の声の立ち上がりを伴うという前提に立つ。
声が動いていない所のキルは拾えないが、**そこは切り抜きの価値も低い**ので割り切る。

```
アンカー   = D1 のイベント (点の高い順に max_anchors 件 / 既定 14)
密フレーム = アンカーの ±anchor_span_sec (既定 12 秒) を
             frame_interval_sec (既定 2 秒) で抜く → 1 アンカー 13 枚
1 コール   = images_per_request (既定 16 枚) ごと → 1 アンカー 1 コール
呼び出し   = 最大 max_calls (既定 12) 回
```

| 費用の見積り | 値 |
|---|---|
| 送るフレーム | 12 コール × 13 枚 = **156 枚** (既存のスイープは 400 枚までなので同等) |
| 1 本の総呼び出し | 既存 32〜44 回 (`error/20261125c`) + 12 = **最大 56 回** |
| `ai.cost.max_calls_per_project` | 60 (**超えない**) |

* フレーム抽出は `ai/vision.py` を使う。
  現状の `frames_every` は全長を等間隔で抜く形なので、
  **区間を指定して抜く入口** (`frames_in_ranges(input_path, ranges, interval, …)`) を足す。
  1 回のデコードで全アンカー分をまとめて抜く (ffmpeg の起動を 1 回に抑える)。
* 役 (`role`) は**新設しない**。`scene_scanner._roles_for()` と同じ考え方で、
  線の上では許可済みの `sceneEval` として送り、モデルと effort は
  `ai.models.event_scan` / `ai.effort.event_scan` から引く
  (サーバーが `eventScan` を許可したら自動で切り替わる)。

#### 6.3.3 プロンプトと payload (キャッシュを壊さない形)

`ai/prompts.py` の決まりは「**前置きは呼び出しごとに変えない**」(前方一致で
プロンプトキャッシュへ乗せるため / `resolve1.md` §6.4)。
**ジャンルごとの指示を前置きへ入れると、ジャンルの数だけキャッシュが割れる。**
`REVIEW` が役ごとの視点を `payload.role_instruction` へ入れているのと同じ作法を採る。

```python
EVENT_SCAN = """あなたはゲーム配信の画面を見て、切り抜きで必ず残すべき出来事を拾う担当である。
渡された静止画 (秒つき) と音量の数値だけを根拠に、出来事を列挙する。

拾う出来事の種類は入力の event_kinds に挙がったものだけである。
その配信のジャンルと、各種類の意味は入力の genre / event_guide を見る。

守ること:
・画面に写っていることだけを書く。**写っていない出来事を推測で作らない。**
・1 件につき at (起きた秒) を 1 つ返す。範囲を持つ出来事は start / end も返す。
・確信が持てないものは返さない。**何も無い区間には空の配列を返す。**
・kind は event_kinds にある語だけを使う。
・why は {max_reason_chars} 文字以内。
・出力は {language} で書く。
{time_rules}"""
```

payload (可変部分):

```json
{"genre": "race",
 "event_kinds": ["start","goal","crash","danger"],
 "event_guide": {"crash": "自車が壁や他車へ衝突して走行が止まる/大きく姿勢を崩す",
                 "danger": "接触しかけ・コースアウトしかけ・スピン後の復帰"},
 "range": {"start": 3540.0, "end": 3564.0},
 "frames": [3540.0, 3542.0, …],
 "levels": [{"at": 3540, "rms": -24.1, "peak": -6.0}, …]}
```

* `event_guide` の文は**ジャンルごとに `setting.json` へ持つ** (`keep_rules.<genre>.guide`)。
  ゲームによって「危ない」の意味が違うため、利用者が直せる所に置く。
* 応答スキーマ (`plan_schema.event_scan_schema`):
  `{"events":[{"kind","at","start?","end?","confidence","why"}]}`。
  `confidence < event_scan.min_confidence` (既定 0.6) は捨てる。
  `at` がアンカー範囲の外のものは捨てる (`normalize_scan` と同じ規約)。

#### 6.3.4 D3 が使えないとき (必ず起きる前提で設計する)

| 状況 | 挙動 |
|---|---|
| `ai.enabled = false` / 未ログイン / プロバイダー無し | D1+D2 のみ。`reaction` だけ保護する |
| `event_scan.enabled = false` (**既定は true** / 2026-12-03 の回答) | 同上 |
| ジャンルが `irl` | **D3 を呼ばない** (映像から拾う出来事が無い) |
| ジャンルが `unknown` | 呼ばない (何を探すか決まらないため) |
| 呼び出しが失敗・スキーマ違反 | その区間だけ捨てて続行 (`scene_scanner` と同じ / `resolve2.md` §9) |
| `ai.cost.max_calls_per_project` に当たる | 以降の区間を呼ばない。ログへ残す |

**既定 ON** (2026-12-03 の回答「使用する」)。実費と的中率は未実測のため、
1 本目を §11.4 の手順で測り、`max_anchors` / `anchor_span_sec` /
`frame_interval_sec` の既定はその実測で見直す。
**止めるときは `ai.event_scan.enabled = false` 1 つで D1+D2 だけへ戻る** (切り戻し鍵)。

### 6.4 検出結果の形

```python
{"start": 3550.0,        # イベント本体の区間 (点イベントは at と同値)
 "end":   3553.0,
 "at":    3551.0,        # 代表時刻 (点)
 "kind":  "crash",       # §5.1 の種類
 "genre": "race",
 "source": "ai",         # "audio" | "comment" | "ai"
 "score": 78.0,          # 上限に当たったときに落とす順を決める
 "label": "クラッシュ",   # 編集画面とログに出す短い名前
 "why":   "自車が壁に接触して停止"}
```

---

## 7. R5 — 保護の適用

### 7.0 いつ適用するか (Q5 の回答)

> 「従来の機械式採点には使用しない。AI採点が行われた際に行う。」

**判定は「経路 D かどうか」ではなく「AI の採点スイープが走ったか」で行う。**
`archive/pipeline.analyze()` は AI を import せず `scan` を**関数として**受け取る形
(`resolve1.md` §4 の依存の向き) なので、そこに判定材料がそのまま在る。

```python
# 保護区間を作るのは AI の採点が走った実行だけ (ver15 resolve1 §7.0 / 利用者の指示)。
# scan is None = 機械採点 (方式 A) だけの実行 = 従来と完全に同一の結果にする。
use_keeps = (scan is not None) and keep_rules_cfg["enabled"]
```

| 実行 | `scan` | 保護区間 |
|---|---|---|
| 経路 B / ローカル動画 (`ai.enabled = false`) | `None` | **作らない** |
| `ai.scan.enabled = false` | `None` (`ai_runner._scan_runner` が None を返す) | **作らない** |
| AI の同意を断った (`_ensure_ai_consent` が false) | `None` | **作らない** |
| AI 採点が走った (経路 D の本線 / `scoring_mode` は問わない) | 関数 | **作る** |
| AI 採点が走ったが山が 0 件 / 呼び出しが全滅 | 関数 | **作る** (D1/D2 は AI と無関係に効く) |

* 最後の行だけ補足する。山が 0 件でも「AI 採点を選んだ実行」である以上、
  音のリアクション (D1) による保護は行う。要望は「AI 編集のときに残してほしい」
  であり、AI の応答が薄いことは理由にならない。
* 設定で上書きできる。`archive.keep_rules.apply_to`:
  * `"ai_scan"` (**既定**) … 上の表どおり
  * `"all"` … 経路 B・ローカル動画でも保護する (D3 は AI が要るので自動的に外れる)
  * `"off"` … 保護しない (`keep_rules.enabled = false` と同じ。切り戻し用)

### 7.1 候補選択へ合流する (マーカーと同じ道)

`archive/pipeline.analyze()` のマーカー処理の直後へ足す。

```python
# カテゴリー由来の「必ず残す区間」(ver15 resolve1 §7.1)。
# マーカーと同じく採点へは混ぜず、候補へ合流させるだけ。
# use_keeps は §7.0 の判定 (scan is not None かつ設定が有効)。
protect = []
if use_keeps and keeps:                      # keep_events.to_protect_ranges の結果
    protect = [{"start": k["start"], "end": k["end"], "label": k["label"],
                "kind": "keep"} for k in keeps]
clips = scoring.select_top_events(
    curve, cfg["top_n"], cfg["clip_pad_sec"], duration,
    forced=forced + protect, target_total_sec=target_sec)
```

* `forced` へ混ぜるので `select_top_events` は**変更しない**
  (`marker` フラグが立つ道をそのまま使う)。ただし
  `_merge_time_sections` が統合したあとに「どちらが由来か」が分からなくなるため、
  `forced` の要素へ `kind` を持たせ、`select_top_events` が
  `clip["marker_labels"]` と別に `clip["keep_labels"]` を立てるよう 1 か所だけ足す。
* 検出が 0 件なら `protect = []` = **従来と完全に同じ結果**になる。

### 7.2 無音カットを掛けない (要望の中心)

#### 7.2.1 `silence_cutter.build_keep_segments(..., protect=())`

```python
# 残すべき有音区間を算出する
#
# protect: 「無音でも必ず残す」区間 [(start, end), …] (入力動画の相対秒 / ver15 §7.2)。
#   無音判定の結果と**和集合**を取る。空なら従来と完全に同一の結果になる。
#   min_segment_sec の下限は protect 由来の区間には掛けない
#   (利用者が明示した区間を長さで落としてはならない)。
def build_keep_segments(silence_ranges, total_duration, min_segment_sec=_MIN_KEEP_SEC,
                        protect=()):
    keep = [...]                               # 既存の算出 (変更しない)
    kept = [seg for seg in keep if (seg[1] - seg[0]) > limit]
    if not protect:
        return kept                            # ← 既存の経路と 1 ビットも変わらない
    return _union_ranges(kept + _clamped(protect, total_duration))
```

* `_union_ranges` は start 昇順に並べて重なり・隣接を潰すだけの純粋関数
  (`scoring._merge_time_sections` と同じ規約。**規則を 2 つ持たないため**、
  実装はどちらかへ寄せる。`silence_cutter` は Qt も archive も引かないので
  こちらへ `_union_ranges` を置き、`scoring` 側は現状維持とする)。
* 和集合を取ると区間が長くなるだけで、**区間数は増えない** (減ることはある)。
  Timeline のクリップ下限 (`min_clip_sec`) に抵触する新しい片は生まれない。

#### 7.2.2 保護区間をどこから渡すか (座標変換が核心)

保護区間は **VOD の絶対秒**で作る。無音カットが走るのは**クリップごとの
`normalized.mp4`** であり、その先頭は VOD の `media_vod_start` 秒に当たる
(`cut_origin.measure` の実測値。`clip["start"]` では最大 1 GOP ずれる /
`ver13 resolve2 §3`)。

```
VOD 絶対秒 ──(− media_vod_start)──→ 素材内の秒 ──→ build_keep_segments の protect
```

```python
# clip_writer.prepare_one_clip(..., protect_ranges=None)
#   protect_ranges : VOD 絶対秒の [(start, end), …]。素材内の秒へ直してから渡す。
local = [(max(s - media_vod_start, 0.0), min(e - media_vod_start, normalized_duration))
         for s, e in (protect_ranges or [])]
local = [(s, e) for s, e in local if e - s > 0]
ctx.set_protect_ranges(local)        # PipelineContext へ (keep_segments と同じ作法)
```

* `PipelineContext` へ `protect_ranges` / `set_protect_ranges()` を足し、
  `detect_edit_points` と `run` は `getattr(context, "protect_ranges", None)` で読む
  (既存の `set_keep_segments` と同じ「実装差に備えた存在確認」/ `silence_cutter.py:503`)。
* 渡す側は 2 か所。
  * 経路 B: `clip_writer._prepare_clips`
  * 経路 D: `pipeline/ai_runner.run_plan` の `make(...)` 呼び出し
    (差し替えた `prepare` が引数を取らない場合に備え、
    ver14 の `comments` と同じく**値があるときだけ渡す**)。
* `silence_cut.enabled = false` のときは全長 1 区間になるので保護は無関係 (何もしない)。
* 保護区間が**クリップの外**にある分は捨てる (素材に無いものは守れない)。
  クリップに入らなかった保護区間は §7.1 で必ずセクションになっているので、
  落ちることはない。

#### 7.2.3 「保護した所の無音」は本当に残る

`detect_edit_points` は「残す区間」を Timeline のクリップとして並べるため、
和集合を取った区間はそのまま 1 本のクリップになる。
編集画面では**普通のクリップとして出る**ので、利用者が後から手で切ることもできる
(保護は「自動で切らない」であって「切れなくする」ではない)。

### 7.3 残存率 (`kept_ratio`) の補正

`archive/pipeline.kept_ratio()` は「無音を除いて残る割合」を `silence_ratio` から
見積もり、`ai/config.source_sec()` が**出力尺 → 素材尺**の換算に使っている。
保護区間は切られないので、ここを直さないと**素材を集めすぎて尺が溢れる**。

```
kept = (保護された秒 + 保護外の秒 × 従来の残存率) ÷ 全長
```

* 下限 `MIN_KEPT_RATIO` (0.45) はそのまま掛ける。
* 保護が 0 秒なら従来式と一致する。
* これは既知の課題「無音カットで尺が約 51% に縮む」
  (`archive-log-analysis-20261126-pending` #5 / `20261129_editor_fixes.md` §8) と
  **同じ所を触る**。本件では式へ保護分を足すだけにとどめ、
  残存率そのものの実測更新は別件のままにする。

### 7.4 AI へ保護区間を知らせる

AI が保護区間の内側で `trim` / `drop` を指示すると、適用段で弾かれて
「N 件を適用できませんでした」が増える (既知の課題 #2 と同じ症状)。

* `ai/context_builder.build()` の payload へ `keep_ranges`
  (`[{"start","end","kind","label"}]`、`source` と並ぶ位置) を足す。
* `prompts.PLAN` / `EDIT_PLAN` の前置きは**変えない** (キャッシュを割らない)。
  代わりに `plan_payload` の `limits` の隣へ置き、
  前置きには既に「渡されたシーンの中からだけ選ぶ」規約があるので、
  **検証側で担保する** (下)。
* `ai/plan_validator.py` へ検査を 1 つ足す:
  シーンの `source_start`/`source_end` が保護区間を**部分的に**切っている場合、
  保護区間を覆う側へ広げる (`ACTION_WRAP` として記録)。
  覆えないときは記録だけ残して通す (**落とさない**)。
* `ai/review_report.py` の表へ「保護区間 (カテゴリー)」の行を足す
  = なぜ尺が伸びたのかがレポートで分かる。

### 7.5 編集画面と保存

* `clip_writer` の `entry` へ `keep_labels` を足し、
  `timeline_builder` が `clip_meta` へ運ぶ (`marker` / `marker_labels` と同じ道)。
* 編集画面のセクション見出しに「🛡 クラッシュ」のような印を出す
  (マーカー由来の表示と同じ場所。i18n は `src/i18n` の ja/en へ 1 語ずつ)。
* 保存は §3.3 の `source.archive.category` + `clip_meta`。
  開き直したときに「この区間はカテゴリー規則で残っている」ことが分かる。

---

## 8. 設定の一覧 (追加分)

既定値の出どころは `settings_window.DEFAULT_SETTINGS` 1 か所
(`ai/config.py` と同じく、入れ子の欠落は `archive/config.py` の読み出しで埋める)。

| 鍵 | 既定 | 意味 |
|---|---|---|
| `archive.category.enabled` | `true` | カテゴリーを取得して使う |
| `archive.category.use_chapters` | `true` | 配信中のゲーム切替を区間として扱う |
| `archive.category.default_genre` | `"unknown"` | 判定できなかったとき |
| `archive.category.classify_with_ai` | `false` | 未知のゲーム名を AI へ 1 回聞く (§4.3) |
| `archive.category.classify_min_confidence` | `0.7` | これ未満は `unknown` |
| `archive.category.genre_map` | §4.2 の表 | ジャンル → ids / names / keywords |
| `archive.keep_rules.enabled` | `true` | 保護区間を作る |
| `archive.keep_rules.apply_to` | `"ai_scan"` | `"ai_scan"` = **AI 採点が走った実行だけ** (§7.0) / `"all"` / `"off"` |
| `archive.keep_rules.protect_silence_cut` | `true` | **保護区間へ無音カットを掛けない** |
| `archive.keep_rules.max_protect_ratio` | `0.35` | 素材尺に対する保護の上限 (§5.3) |
| `archive.keep_rules.max_protect_sec` | `180` | **イベント 1 件**から作る区間の上限 (繋いだ結果には掛けない) |
| `archive.keep_rules.merge_gap_sec` | `5.0` | この隙間以内の保護区間は 1 つへ繋ぐ |
| `archive.keep_rules.reaction.rise_db` | `6.0` | 直近中央値からの立ち上がり (§6.1) |
| `archive.keep_rules.reaction.baseline_sec` | `60` | 中央値を取る窓 |
| `archive.keep_rules.reaction.min_sec` | `1.0` | 立ち上がりが続く最小秒 |
| `archive.keep_rules.reaction.cooldown_sec` | `10` | 同一イベントへ畳む間隔 |
| `archive.keep_rules.reaction.max_events` | `60` | 1 本あたりの上限 |
| `archive.keep_rules.comment_spike.ratio` | `3.0` | 平均件数/分の何倍で急増とみなすか |
| `archive.keep_rules.comment_spike.min_count` | `5` | 10 秒窓の最低件数 |
| `archive.keep_rules.comment_spike.bonus` | `15` | D1 と重なったときの加点 |
| `archive.keep_rules.<genre>.events.<kind>` | §5.1 の表 | `[前の秒, 後の秒]`。点イベントは `[10, 10]`、`reaction` / `fight` は `[60, 60]` |
| `archive.keep_rules.<genre>.guide.<kind>` | §6.3.3 | AI へ渡す出来事の説明 |
| `ai.event_scan.enabled` | **`true`** | AI の映像イベント検出 (§6.3 / 2026-12-03 の回答で ON) |
| `ai.event_scan.frame_interval_sec` | `2` | アンカー周りのフレーム間隔 |
| `ai.event_scan.anchor_span_sec` | `12` | アンカーの前後に見る秒数 |
| `ai.event_scan.max_anchors` | `14` | 密に見るアンカーの数 |
| `ai.event_scan.images_per_request` | `16` | 1 コールの画像枚数 |
| `ai.event_scan.max_calls` | `12` | 1 本あたりの呼び出し上限 |
| `ai.event_scan.min_confidence` | `0.6` | これ未満の出来事は捨てる |
| `ai.event_scan.frame_edge_px` | `512` | 送る画像の長辺 |
| `ai.models.event_scan` | `"claude-sonnet-5-5"` | 既存の `scan` と同じ |
| `ai.effort.event_scan` | `"medium"` | |

既存の鍵は**変えない**。`archive.markers.*` も触らない (別の機能として並べる)。

---

## 9. ログ

既存の書式に合わせ、**何をどう判断したかが 1 行で追える**ようにする
(`archive-log-analysis` の解析はログだけを材料に行っているため)。

```
# 追加
カテゴリー: F1 25 (id 93798731) → ジャンル race (判定: names)      # archive/category
カテゴリーを取得できませんでした (ジャンル unknown で続けます): …    # 取得失敗
章: 2 件 (0-1800s Apex Legends / 1800-6524s F1 25)                 # chapters あり
リアクション検出: 23 件 (立ち上がり 6.0dB / 基準窓 60s)              # D1
コメント急増: 8 件 (平均 4.2 件/分 の 3.0 倍以上) → 5 件が加点       # D2
映像イベント: アンカー 14 件 → 呼び出し 12 回 → 出来事 9 件
  (crash 3 / danger 4 / goal 2)                                     # D3
映像イベントを行いません (設定 false / プロバイダー None)            # D3 を行わない
保護区間: 17 件 / 合計 1,240.0s (素材 6,524.0s の 19.0%)
保護区間を 3 件落としました (上限 35% を超過)
clip3: 保護 2 件 [クラッシュ / リアクション]
編集点検出: 無音 412 件 / 残す区間 96 件 → 保護により 88 件
  (保護で残した無音 61.2s)                                           # silence_cutter
残存率の補正: 0.51 → 0.58 (保護 1,240.0s)                            # kept_ratio
```

`_logger.warning` を使うのは「利用者が設定で直せる失敗」だけにする
(カテゴリー取得の失敗は `info`、権限・設定の不足は `warning`)。

---

## 10. エラー処理方針

`docs/design/design.md` のアーカイブ経路の方針 (「取れなくても採点は止めない」) を踏襲する。

| 失敗 | 挙動 |
|---|---|
| `twitch-dl info` が失敗 / `game` が `null` | ジャンル `unknown`。保護は `reaction` のみ |
| `chapters` が取れない | VOD 全体の `game` で全長 1 区間 |
| ジャンル判定が付かない | `default_genre`。**推測で FPS 等へ寄せない** |
| `scan_audio` の `per_sec` が空 | D1 を行わない (保護 0 件 = 従来と同一) |
| コメント未取得 | D2 を行わない |
| AI が使えない / 失敗 | D3 を行わない。D1+D2 の結果で続ける |
| 保護が上限超過 | 点の低い順に落とす。**処理は止めない** |
| 座標変換で素材外になった | その保護区間は捨てる (セクションとしては残る) |

**保護区間が原因で処理が止まる経路を作らない。** 例外を投げるのは
`InputError` 相当 (保護区間の設定値が壊れている = 利用者が直せる) だけに限り、
それも「既定へ落として続行 + warning」を基本とする。

---

## 11. テスト

標準 `unittest` (`python -m unittest discover -s tests`)。ffmpeg と通信は呼ばない。

| ファイル | 見るもの |
|---|---|
| `tests/test_archive_category.py` | `video_meta` の JSON 解釈 (実測の応答を固定データで)、`chapters` の秒変換、ids/names/keywords の判定順、未知 → `default_genre`、章の隙間埋め |
| `tests/test_keep_events_audio.py` | D1: 立ち上がり・連続・クールダウン・`None` 穴・上限件数。**同じ入力で件数が決まる** (乱数なし) |
| `tests/test_keep_events_comments.py` | D2: 急増の閾値、D1 と重なったときの加点 |
| `tests/test_keep_rules_protect.py` | §5.1 のパディング (点イベントが前後 10 秒)、**§5.1.1 の重ね合わせ** (100/115/128s のクラッシュ 3 件 → `90-138` の 1 区間・`count=3`。
  ラベルは同じ種類を 1 つへまとめ、件数は `count` で残す = 見出しが読める)、`merge_gap_sec` の統合、`max_protect_sec` が**繋いだ結果には掛からない**こと、`max_protect_ratio` の打ち切り順 |
| `tests/test_keep_rules_apply_to.py` | **§7.0 の適用条件**: `scan=None` の `analyze` では保護が 0 件で**従来と完全に同一の `clips`** になること / `scan` を渡した実行では保護が乗ること / `apply_to` の 3 値 |
| `tests/test_silence_cut_protect.py` | **`build_keep_segments(protect=…)` の和集合**。`protect=()` で**従来と完全一致**すること (回帰の本体)、`min_segment_sec` が保護へ掛からないこと |
| `tests/test_archive_prepare.py` (既存へ追加) | VOD 絶対秒 → 素材内の秒の変換 (`media_vod_start` の引き算)、素材外の切り捨て |
| `tests/test_ai_event_scan.py` | D3: payload の形 (前置きが変わらないこと)、`min_confidence` の棄却、範囲外の `at` の棄却、`max_calls` の打ち切り、プロバイダー `None` で空 |
| `tests/test_ai_plan_validator.py` (既存へ追加) | 保護区間を部分的に切る `scene` が覆う側へ広がること |
| `tests/test_archive_pipeline_kept_ratio.py` | §7.3 の補正式 (保護 0 で従来式と一致) |

### 11.4 実測で決める値 (実装後に 1 本測る)

`docs/analyze/` へ 1 本ぶんの記録を残し、次の 5 つを見る。

1. D1 の検出件数と、そのうち編集者が実際に残した割合
2. 保護区間の合計秒 / 素材尺 (= `max_protect_ratio` の妥当性)
3. 無音カットで消えずに残った無音の合計秒 (= 「間」が増えすぎていないか)
4. D3 を ON にしたときの呼び出し回数・実費・出来事の的中率
5. ver14 §13.4 の 6 指標 (テロップ側へ悪影響が出ていないこと)

---

## 12. 採らなかった案

| 案 | 採らない理由 |
|---|---|
| **キルフィード / HUD の OCR** | ゲームごと・解像度ごと・言語ごとにテンプレートが要り、更新で壊れる。`docs/CLAUDE.md`「不要なライブラリを追加しない」にも触れる (OCR の追加が必要) |
| **全長を 2 秒間隔でフレーム抽出して AI へ送る** | 6,500 秒で 3,250 枚 = 約 203 コール。`ai.cost.max_calls_per_project` (60) の 3 倍以上で実費も合わない (§6.3.1) |
| **ゲーム側の API / リプレイ (Riot API 等)** | 配信者のアカウント連携が必要で、VOD の時刻との同期も取れない。LoL 以外に広がらない |
| **ジャンル表をコードへ持つ** | ゲームは毎月増える。`setting.json` で利用者が足せることが要件 (`docs/CLAUDE.md`) |
| **採点スイープ (`scene_scan`) の `frame_interval_sec` を 2 秒へ下げる** | 採点の精度には寄与せず、全長で枚数が 15 倍になる。**役割が違う** ので別の段として分ける |
| **保護区間を Timeline のロック機能にする** | 「自動で切らない」だけが要望であり、手で切れなくする必要はない。Timeline のモデルを触らずに済ませる |
| **無音カット自体を切る (`silence_cut.enabled=false`)** | 保護したい所以外は従来どおり詰めたい。全部を残すと尺が倍になる |

---

## 13. 不明点と回答

`docs/CLAUDE.md`「不明点がある場合は推測実装せず設計書へ記載すること」に従って挙げた質問と、
その回答。**Q1 / Q2 / Q4 / Q5 は 2026-12-03 に回答済み**で、本文へ反映してある。

### 13.1 回答済み (2026-12-03)

| # | 確認したこと | 回答 | 反映先 |
|---|---|---|---|
| Q1 | キル / デス / クラッシュ / スタート / ゴールの**前後の秒数** | **一律 10 秒**。連続して起きた場合は**重複 (和集合) する** | §5.1 / §5.1.1 / §5.3 |
| Q2 | IRL の「周辺 2 分」の読み方 | **前後 1 分ずつ** | §5.1 |
| Q4 | AI の映像イベント検出 (D3) を使うか | **使用する** (= `ai.event_scan.enabled` の既定を true) | §6.3.4 / §8 / §14 |
| Q5 | どの実行で保護を効かせるか | **従来の機械式採点には使わない。AI 採点が行われた際に行う** | §7.0 (`apply_to = "ai_scan"`) |

### 13.2 まだ回答待ち (既定案で進める)

| # | 確認したいこと | 既定案 |
|---|---|---|
| Q3 | 「**危ないシーン**」(レース) の定義。接触しかけ / コースアウト / スピン / 追突されかけのどこまでか | 「接触しかけ・コースアウトしかけ・スピン後の復帰」(§6.3.3 の `guide`)。**設定文なので後から直せる** |
| Q6 | 要望の 4 ジャンル以外 (格闘・ホラー・RPG・麻雀など) を今回作るか | 作らない (`unknown` = リアクションのみ) |
| Q7 | 配信中にゲームを切り替えた回で、**カテゴリーが変わる所をセクションの境目にするか** | しない (ジャンル規則の切替だけ) |
| Q8 | 保護区間が多すぎて尺が溢れたとき、**落とす優先順位**は「点の低い順」でよいか | 点の低い順 |

Q3 は `keep_rules.race.guide.danger` の文字列 1 つであり、D3 のプロンプトの payload へ
そのまま入る (前置きは変えない / §6.3.3)。**実装を止める不明点ではない**ため、
既定案で入れて 1 本目の結果を見てから言い回しを直す。

---

## 14. 実装順と影響範囲 (2026-12-03 実装済み / 段 1〜9)

| 段 | 触るファイル | 新規 | 既存への影響 |
|---|---|---|---|
| 1 | `archive/twitch_source.py` (`video_meta` / `_fill_source_details`)<br>`archive/timeline_builder.py` (`_trim_vod_source`)<br>`gui/archive_tab.py` (`_fetch_twitch` / `_start_ai` の `source`) | — | 無し (値が増えるだけ) |
| 2 | `archive/category.py` | ○ | 無し |
| 3 | `settings/settings_window.py` (`DEFAULT_SETTINGS`)<br>`settings/setting.json`<br>`archive/config.py` (`category_config` / `keep_rules_config`) | — | 無し (新しい節) |
| 4 | `archive/keep_events.py` | ○ | 無し |
| 5 | `archive/pipeline.py` (`analyze` へ合流 / `kept_ratio` 補正)<br>`archive/scoring.py` (`keep_labels` の 1 か所) | — | **保護 0 件なら従来と同一**を単体テストで固定する |
| 6 | `modules/silence_cutter.py` (`protect` 引数)<br>`pipeline/pipeline_context.py` (`protect_ranges`)<br>`archive/clip_writer.py` (座標変換 / `entry`) | — | **既定引数のため `protect` を渡さない既存の呼び出しは不変** |
| 7 | `pipeline/ai_runner.py` (`run_plan` から `prepare` へ渡す)<br>`ai/context_builder.py` (`keep_ranges`)<br>`ai/plan_validator.py` (保護を切る `scene` の是正)<br>`ai/review_report.py` (表の 1 行) | — | 経路 D のみ |
| 8 | `ai/event_scan.py` / `ai/prompts.py` (`EVENT_SCAN`) / `ai/plan_schema.py` (`event_scan_schema`) / `ai/vision.py` (`frames_in_ranges`) | ○ | **既定 ON** (Q4)。1 本あたりの呼び出しが最大 +12 回 (合計 56 回 ≤ `ai.cost.max_calls_per_project` 60) |
| 9 | `gui/timeline/*` (セクション見出しの印) / `src/i18n` | — | 表示のみ |

**先に 1〜3 だけ入れても単体で価値がある** (カテゴリーが AI の payload とレビュー、
文字起こしの initial_prompt に乗る)。

Q4 / Q5 は回答済みなので **1 → 9 まで通して実装できる**。
ただし段 8 (D3) は実費が増えるため、**段 7 まで入れた時点で 1 本流して
D1/D2 だけの保護が妥当か見る**ことを勧める (保護区間の合計秒と、
編集者がそこを実際に残したかは §11.4 の 1・2 で測れる)。
段 8 を入れた 1 本目で呼び出し回数と的中率を測り、`max_anchors` を決める。

---

## 15. `docs/design/design.md` への反映

2026-11-30 の方針 (AI 処理は本文に混ぜず付録 B へ分ける) どおり、**本文へは入れない**。

| 反映先 | 内容 |
|---|---|
| **付録 B** に新節 | カテゴリー → ジャンル → 保護区間の流れ、`ai.event_scan`、`keep_ranges` の payload、`plan_validator` の是正 |
| **付録 B.6**「AI を使わなくても効く部分」へ追記 | ① カテゴリー取得と `vod_title` / `vod_game` (= 文字起こしの initial_prompt)<br>② `archive.keep_rules` の D1/D2 と `silence_cutter` の `protect`<br>いずれも切り戻し鍵つきで載せる (`category.enabled` / `keep_rules.enabled` / `keep_rules.protect_silence_cut`) |
| **本文の設定セクション一覧 (全 19)** | 数え方を変えない。`archive.category` / `archive.keep_rules` は `archive` 節の内側として数える |
| `design.html` | 付録 B への導線だけ (本文へは入れない) |

> 本文の無音カットの節には「保護区間があれば和集合を取る」ことだけ 1 行で足す。
> `build_keep_segments` は経路 A (通常の 1 本編集) も通る唯一の算出元であり、
> **`protect` を渡さない経路の挙動が変わらない**ことを明記する。

---

## 16. 実装して分かったこと (2026-12-03)

段 1〜9 を通して実装した。設計から変えた点と、実装中に決めた点を残す。

### 16.1 設計から変えた点

| 事項 | 設計 | 実装 | 理由 |
|---|---|---|---|
| 繋いだ保護区間のラベル | 「ラベルが 3 件ぶん並ぶ」(§11) | **同じ種類は 1 つへまとめ、畳んだ件数は `count`** | 編集画面の見出しへ「🛡 クラッシュ クラッシュ クラッシュ」と出ると読めない。件数は `count` で残るため情報は失われない |
| ジャンル判定の AI 呼び出し口 | `category.genre_of(classify=…)` の契約は `classify(game)` | `classify(game_name, game_id)` | 控えの鍵を `game_id` にできる (§4.3 の「`<game_id` または正規化名`>`」どおり)。Twitch の ID は改名でも変わらない |
| D3 へ渡すもの | `event_scan(input_path, spans, anchors, duration)` | 第 5 引数に **1 秒値 (`per_sec`)** を足した | payload の `levels` (音量の数値) を添えるため。前置きは変えていない |
| `ai/genre_classify.py` | 段の表に無い (§4.3 の仕様だけ) | **新規に作った** | 作らないと `archive.category.classify_with_ai` が効かない死んだ設定になる。既定 OFF は変えていない |
| 検査の `where` | 保護区間の是正は未命名 | **`V16`** (`plan_validator`)。D3 の棄却は `E1`〜`E4` (`plan_schema.normalize_events`) | 既存の採番 (`V6`〜`V10` / `P4`) と並べた |

### 16.2 実装中に決めた点

* **役の退避**: サーバーの役の許可リストに `eventScan` はまだ無い。
  `event_scan._roles_for()` が `sceneEval` として送る (`scene_scanner` と同じ退避)。
  モデルと effort は `ai.models.event_scan` / `ai.effort.event_scan` から引く。
* **プロバイダーは 1 つ**: `gui/archive_tab.AnalyzeWorker` が採点スイープ・映像イベント・
  ジャンル判定で同じプロバイダーを使い回す (`_provider()` が `_UNSET` で 1 回だけ作る)。
* **フレームは送信後に消す**: `event_scan._cleanup()`。作業フォルダへ溜めない。
* **D3 のアンカーに AI 由来のイベントは使わない** (`source == "ai"` は外す)。
  二度見になって費用だけ増えるため。

### 16.3 テスト (すべて追加済み / `python -m unittest discover -s tests` で 3,372 件)

| ファイル | 件数 |
|---|---|
| `tests/test_archive_category.py` | 16 |
| `tests/test_keep_events_audio.py` | 10 |
| `tests/test_keep_events_comments.py` | 8 |
| `tests/test_keep_rules_protect.py` | 16 |
| `tests/test_keep_rules_apply_to.py` | 10 |
| `tests/test_silence_cut_protect.py` | 10 |
| `tests/test_archive_pipeline_kept_ratio.py` | 8 |
| `tests/test_ai_event_scan.py` | 20 |
| `tests/test_ai_genre_classify.py` | 11 |
| `tests/test_archive_prepare.py` (追加) | +8 |
| `tests/test_ai_plan_validator.py` (追加) | +6 |

既存の `tests/test_ai_runner.py` の差し替え `analyze` には `meta` / `event_scan` /
`classify` の受け口を足した (`analyze` の契約が増えたため)。

> `tests/test_ai_config.test_setting_json_matches_default_settings` は
> **この実装の前から失敗している** (利用者が動かしている `setting.json` の
> `ai.enabled` / `max_output_tokens` / `consent.accepted_version` が
> 既定と違う = 実際に AI を使っている状態)。ver15 の変更とは無関係。

### 16.4 まだ測っていないこと

§11.4 の 5 点は**実測が必要**で、1 本流すまで決められない。
特に `reaction.rise_db` (6.0) と `max_anchors` (14) は、
実測なしに決めた値である (§6.1 / §6.3.2 に根拠を書いたが、配信者の声量で変わる)。
