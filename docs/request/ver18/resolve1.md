# ver18 resolve1 — 指示 (①) と機械の素材選び (③) を直す (設計)

設計日: 2026-12-07 / 要望: `request1.md` / 実測の根拠: `docs/analyze/20261206_editor_fixes.md`

対象は **① 指示の A1〜A3** と **③ 機械の C1〜C4**。
**② (カテゴリー別) と 道具 (D1・D2) はこの ver では扱わない。**

> **読み方**: 行番号は 2026-12-07 時点の `src/` に対するものである。
> 現行仕様は `docs/design/design.md`、既定値は
> `src/settings/settings_window.py` の `DEFAULT_SETTINGS` を見ること。
> 優先順位の定義 (① → ② → ③) は `docs/request/ver17/resolve1.md` §2 にあり、
> **この設計はその枠組みを変えない**。枠の取り方の中身を直す。

---

## 0. 結論

7 件を入れる。**どれも「渡す形」と「測り方」の修正**で、工程の順番は変えない。

| # | 何を入れるか | 中心の変更点 | 切り戻し |
|---|---|---|---|
| **A1** | シーン単位の「無音カットしない」 | `scenes[].no_cut` を EditPlan へ新設し、`keeps[]` へ合流させて既存の `clip_writer → silence_cutter(protect=…)` で運ぶ | `ai.plan.no_cut.enabled=false` |
| **A2** | 読み替えを見せる / 実現度を必ず残す | 受付直後に「こう読み替えました」の 1 枚。`_record_achievement` の早期 return を外す | `ai.request.show_parse=false` |
| **A3** | 場面の状態を秒へ当てる | `request_spans` に**状態語の表**を足し (AI 不要)、`ask_ai` の 2 段目を配線する | `ai.request.spans.state_words={}` / `ask_ai=false` |
| **C1** | 素材の地図で候補を散らす | `select_top_events` に**覆いの一巡** (coverage pass) を足す。山が少なければ `ai_only` を `blend` へ縮退 | `archive.scoring.coverage.enabled=false` |
| **C2** | 保護区間をそのまま候補にしない | 保護は**レンジを変えず**、候補へ渡すのは中の山だけにする | `archive.keep_rules.candidate_from_events=false` |
| **C3** | 完成尺の下限を守らせる | 残存率を**シーンごと**に見積もり、下限未達は**機械が候補から埋める** | `ai.plan.fill_min_sec=false` |
| **C4** | ラウドネス警告の文面 | 助言の向きを直し、必要ゲインと予測 TP を添える | (文面だけ) |

### 0.1 要望との対応

| 要望 | 設計 |
|---|---|
| A1 | §2 |
| A2 | §3 |
| A3 | §4 |
| C1 | §5 |
| C2 | §6 |
| C3 | §7 |
| C4 | §8 |

### 0.2 2026-12-06 の実測をこの設計がどう変えるか

| 実測 (12-06) | この設計の後 |
|---|---|
| 指示「無音カットせず」が通ったのは 6 シーン中 **2 件** (偶然) | A1 で**シーンに書けるようになる**ので、構成が宣言したとおりに掛からない (= 6/6) |
| 指示が `区間 0 件` になったことが**画面に出ない** | A2 で受付直後に出る。「残す」と言ったのに区間 0 件なら警告が付く |
| 「車が走っているシーン」が `見つからない語` で落ちた | A3 の状態語の表で `kind=match` へ当たる。当たらなければ AI へ 1 回聞く |
| 候補 11 件のうち **9 件が点 0.0**、6435–8325s (1890s) に候補ゼロ | C1 の縮退で機械の点が生き、覆いの一巡で `kind=match` の空白へ候補が立つ |
| 保護 3449.0s がそのまま候補になり、文字起こしの 35 分を食って **3% しか使われなかった** | C2 で候補は山の芯だけになる (保護そのものは変えない) |
| AI 版 672.6s が下限 840s を **167s 下回った**。レビューは指摘したが直らなかった | C3 で見積もりが実態に合い、足りない分は機械が候補から埋める |
| 「`target_tp` を下げると線形で収まる」が逆 (11 回) | C4 で向きが正しくなる |

---

## 1. 現状調査 (この設計の根拠)

### 1.1 ① が落ちた 3 か所

```
利用者の文
  ↓ 受付 (role=request / prompts.USER_REQUEST)
  ① 「無音カットの有無は settings」が「場面の名指しは spans」より強く効き、
     spans 0 件 / text_rules 2 件になった            ← A3-3 と A1-5 で直す
  ↓ 採点 (archive/pipeline.analyze)
  ② spans 0 件 = fixed 0 件 = missing 0 件 なので
     _confirm_fixed が無言で通る (archive_tab.py:1374)  ← A2-2 で直す
  ↓ 構成 (planner) → plan.json
  ③ AI は notes に「無音カットしない」と書いたが
     EditPlan にその場所が無い (plan_schema._normalize_scene:374) ← A1 で直す
  ↓ 記録
  ④ _record_achievement が早期 return (ai_runner.py:717)  ← A2-3 で直す
```

### 1.2 ③ が本編を落とした理由 (3 段重なっている)

1. **`ai_only` は山に重ならない窓を 0 点にする** (`scoring.score_by_ai_moments`)。
   12-05 のスイープは 3 時間で**山 2 件**。候補の並びは同点の解き
   (`machine_total` = 音量とコメント / `scoring.py:362`) に落ちた。
2. **`machine_total` では黙って走る本編が低い。** `score_window` は
   「正規化音量の平均 + 大声セル加点 − 無音セル減点」と「ｗ の数」だけで点を付ける
   (`scoring.py:54`)。レース中は喋らないので無音セル減点が効き、コメントも薄い。
3. **枠は点の高い順に使い切る。** `select_top_events` は目標 3733s に達したら打ち切る。
   その結果 6435–8325s (1890s) は候補ゼロになり、**候補の秒数で決まる文字起こしの
   66 分は、編集者が 3% しか使わなかった保護 2 本に半分を使った**。

**地図はもう手元にある。** 同じスイープの応答が `segments[]` を 28 区間返しており
(`kind` = `match`/`menu`/`talk`/`replay`/`unknown`、`label` は画面の文字の写し)、
いまは区間の名指しの突き合わせにしか使っていない (`pipeline.py:382`)。
**候補の選択へ使えば、費用 0 で「本編が 1 つも入っていない」を検出できる。**

### 1.3 いま動いていない配線

| 置いてあるもの | 現状 |
|---|---|
| `ai.request.spans.ask_ai` (既定 true / `ai/config.py:209`) | **呼び出し側が無い**。`analyze(resolved_spans=…)` を渡す人がいない |
| `analyze()` の `resolved_spans` 引数 | 常に `None` |
| `request_spans` の `by="kind"` | 受付が `by="name"` を返すため当たらない |
| `reviewer.qa_checks` の下限未達 (`reviewer.py:243`) | **指摘は出るが直らない**。AI の修正が適用できなかった |
| `plan_validator` の下限 | **無い** (`max_sec` の V10 だけ) |

---

## 2. A1 シーン単位の「無音カットしない」

### 2.1 何を足すか

**EditPlan の `scenes[]` に `no_cut` (真偽 / 既定 false) を 1 つ足す。**
これが「このシーンは素材の尺のまま残す = 無音カットを掛けない」を表す。

```python
# ai/plan_schema.py  _normalize_scene (374) の戻り値へ 1 行
        "gain_db": gain,
        # 無音カットを掛けないシーン (ver18 resolve1 §2)。
        # 利用者が「カットせず残して」と言った場面を構成が印として返す。
        "no_cut": bool(raw.get("no_cut", False)),
```

```python
# ai/plan_schema.py  edit_plan_schema (1531) の scene へ 1 行
        "gain_db": _num(GAIN_MIN_DB, GAIN_MAX_DB),
        "no_cut": {"type": "boolean"},
```

`required` へは**入れない** (書かれなければ false = 従来と同一)。

### 2.2 どこで `keeps[]` へ合流させるか

**新しい経路を作らない。** ver17 が `fixed` でやったのと同じ作法で、
`keep_events` へ変換関数を 1 つ足して既存の道に乗せる。

```python
# archive/keep_events.py (from_fixed:503 の隣)
#
# EditPlan の no_cut シーンを保護区間の形へ直す (ver18 resolve1 §2.2)
#
# **出どころを 1 本に保つ**ための関数である。ver15 の keeps[] へ合流させ、
# clip_writer(protect_ranges=…) → silence_cutter(protect=…) まで同じ道で運ぶ。
# ジャンル規則の上限 (max_protect_sec / max_protect_ratio) は掛けない
# (fixed と同じ扱い / ver17 resolve1 §5.3)。
ORIGIN_PLAN = "plan"


def from_scenes(scenes):
    out = []
    for scene in scenes or []:
        if not bool(scene.get("no_cut")):
            continue
        start = float(scene.get("source_start", 0.0))
        end = float(scene.get("source_end", 0.0))
        if end - start <= _MIN_SECTION_SEC:
            continue
        out.append({"start": start, "end": end, "score": 0.0,
                    "labels": [str(scene.get("id", "") or "")],
                    "kinds": [ORIGIN_PLAN], "count": 1,
                    "source": ORIGIN_PLAN})

    return out
```

```python
# pipeline/ai_runner.py  run_plan (106) — 検証の直後、素材を作る前
    scenes = validated["scenes"]
    # 構成が「無音カットしない」と印を付けたシーン (ver18 resolve1 §2)。
    # 保護区間へ合流させ、以降は ver15 と同じ道で運ぶ。
    if ai_config.no_cut_enabled(settings):
        plan_keeps = keep_events.from_scenes(scenes)
        if plan_keeps:
            keeps = list(keeps or []) + plan_keeps
            _logger.info("無音カットしないシーン: %d 件 / 合計 %.0fs (構成の指定)",
                         len(plan_keeps), keep_events.protected_sec(plan_keeps))
```

これだけで `_protect_pairs(keeps)` (`ai_runner.py:190`) が拾い、
**シーンの素材が丸ごと 1 区間として残る**。

### 2.3 誰が `no_cut` を立てるか

| 立て方 | いつ | 根拠 |
|---|---|---|
| **① 指示から (必ず)** | `fixed` に覆われたシーン | ver17 の決定 (2026-12-04 Q1) で fixed は無音カットを掛けない。**すでにそうなっている**ので、`no_cut` の印を**結果として書き戻す**だけ (画面と記録のため) |
| **② 構成の判断 (既定 ON)** | 利用者の指示に「カットせず / フルで / そのまま」があり、形 D に落ちなかったとき | 12-05 の AI は notes に書けていた。**置き場所が無かっただけ**なので、書かせる |
| ③ カテゴリー規則 | — | ②' の保護が従来どおり効く。`no_cut` は立てない |

②を許すため、**`ai.plan.no_cut.by_plan` (既定 true)** を置く。
false にすると `fixed` 由来だけが `no_cut` になる (= A1 の効果を ① に限定する)。

### 2.4 総量の上限と検証 (V18)

`no_cut` は尺に直接効く (1 秒の素材が 1 秒の出力になる) ため、歯止めを 1 つ置く。

```
V18  no_cut の合計が上限を超えたら、長いシーンから no_cut を外す
     上限 = ai.plan.no_cut.max_total_sec (既定 0 = その出力先の max_sec を使う)
     外したら report へ ("V18", "scenes[i].no_cut", ACTION_DEFAULT, "max_total_sec")
```

* **fixed 由来の `no_cut` は V18 の対象外** (ver17 の決定 = fixed に上限を掛けない)。
* 落とすのは「`no_cut` の印」だけで、**シーンは落とさない** (尺が縮むだけ)。
* 置き場所は `ai/plan_validator.py`。`keeps` と `fixed` はすでに引数にある。

### 2.5 前置きの差分 (`prompts.PLAN`)

```
・利用者の指示に「カットせず残して」「フルで残して」「そのまま残して」とある場面は
  その section の no_cut を true にする。no_cut の section は**無音カットが掛からない**
  ため、尺の見積もりでは**素材の秒数がそのまま出力の秒数**になる。
・no_cut を立てる場面は、指示が名指ししたものだけにする。**迷ったら立てない。**
```

`limits` へ `no_cut_max_sec` を添える (上限を知らせる)。
**前置きの版番号を上げる** (`plan` のキャッシュ前方一致が変わる)。

### 2.6 受付の前置きの差分 (`prompts.USER_REQUEST`)

12-05 に `settings` と `spans` で綱引きが起きた箇所を直す。

```
・**尺・出力先・テロップの有無・効果音の有無・無音カットの有無は settings** で返す
  (文で頼んでも検証や工程の設定が優先されるため)。
  ただし「**この場面だけ**無音カットしない」のように**場面を限った指示は
  settings ではなく spans の keep_full** で返す
  (settings の無音カットは配信全体に掛かるため、場面を限れない)。
```

### 2.7 編集画面と記録への伝え方

* `archive.clips[].keep` / `keep_labels` は既存の仕組み
  (`timeline_builder` がクリップへ印を持つ)。`no_cut` 由来のクリップには
  **`keep_labels` へ「指示」または「構成」** を入れ、編集画面で理由が読めるようにする。
* `plan.json` には `scenes[].no_cut` がそのまま残る (差分の `scene_*` には影響しない)。

---

## 3. A2 読み替えを見せる / 実現度を必ず残す

### 3.1 受付直後の 1 枚 (A2-1)

いまの `ask_user_request` (`gui/ai_request_dialog.py:250`) は
**`settings` か `keep` があるときだけ** `_ask_settings` を出す。
`rules` だけ・`spans` だけの実行は**何も出ない**。

```python
# gui/ai_request_dialog.py  ask_user_request (250) の末尾
    # 読み替えの結果を 1 枚見せる (ver18 resolve1 §3.1)。
    # **長い工程 (文字起こし 60 分級) を回す前**に、利用者が言ったことが
    # どの形に入ったかを読めるようにする。
    if cfg.get("show_parse", True) and not directive.is_empty():
        if not _show_parse(parent, directive, cfg):
            return None          # やめる = 指示なしではなく「実行しない」
```

見せる内容は 4 行だけ。**原文は出さない** (利用者が書いたものなので冗長)。

```
区間として残す / 使わない   : 予選 (keep_full) / 雑談 (drop)      ← spans
選び方の希望                : 車を操作しているシーンを優先して選ぶ  ← rules
必ず残す区間の扱い          : 変更なし                             ← keep
設定の変更                  : 2 件 (別の画面で確認します)          ← settings
```

ボタンは **「この内容で続ける」/「書き直す」/「やめる」**。
「書き直す」は入力ダイアログへ戻る (既存の再入力の道をそのまま使う)。

### 3.2 「残す」と言ったのに区間 0 件のときの警告 (A2-2)

**AI は呼ばない。原文の文字だけで判定する。**

```python
# ai/user_request.py (Qt 非依存の側へ置く)
#
# 「残す」系の語を含むのに spans が 0 件か (ver18 resolve1 §3.2)
#
# 受付が settings / text_rules へ寄せたときに**利用者へ気付かせる**ためだけに使う。
# 判定を間違えても害は無い (出るのは注意の 1 行だけ)。
_KEEP_WORDS = ("残し", "残す", "フルで", "全部使", "カットせず", "カットしない",
               "切らず", "切らない", "そのまま", "ノーカット")


def looks_like_span_request(text, spans):
    if spans:
        return False
    folded = str(text or "")

    return any(word in folded for word in _KEEP_WORDS)
```

* A2-1 の 1 枚に出す注意 (1 行):
  **「『残す』という指示に見えますが、区間としては取れていません。
  場面の名前 (例: 予選 / スプリント決勝) か『試合中』『雑談中』のように
  書くと区間として取れます。」**
* 採点の後も同じ条件で `_confirm_fixed` を出す (`archive_tab.py:1374` の
  `if not fixed and not missing: return True` を条件付きにする)。
  ここは A3 の割り付けが終わった後なので、**地図の見出しを一覧で見せられる**
  (既存の `missing` の分岐と同じ文面を使う)。

### 3.3 実現度を必ず残す (A2-3)

```python
# pipeline/ai_runner.py  _record_achievement (714)
-    if not fixed and not spans:
-        return
+    # 指示があった実行では**必ず 1 行残す** (ver18 resolve1 §3.3)。
+    # spans が 0 件 = いちばん測りたい失敗なので、ここで抜けてはいけない。
+    if request is None:
+        return
```

`request_spans.achievement` の戻り値へ 3 つ足す。

| 鍵 | 意味 |
|---|---|
| `rules` | 文の指示の件数 (形 A へ落ちた数) |
| `missing` | 割り付けられなかった語の数 |
| `no_cut_sec` | `no_cut` で無音カットを掛けなかった秒 (A1 の効き) |

`achievement_line` も揃える。

```
指示の実現: 要求 0 件 / 規則 2 件 / 見つからない 0 件 / 割付 0 件 0s
          / 構成 0 件 0s / 出力 0s (実現率 0.00) / 無音カットなし 0s / 差し戻し 0 件
```

**この 1 行が 12-05 の実行で出ていれば、1 時間 40 分を回す前に気付けた。**

---

## 4. A3 場面の状態を秒へ当てる

### 4.1 状態語の表 (1 段目 / AI を呼ばない)

`request_spans._ranges_for` (`src/ai/request_spans.py:100`) は
`by="name"` のとき地図の**見出し**と突き合わせる。
「車が走っているシーン」は見出しに無いので `no_match` になる。

**見出しで当たらなかったら、`kind` の表を引く。**

```python
# ai/request_spans.py
#
# 場面の状態を表す語 → 地図の kind (ver18 resolve1 §4.1)
#
# 「予選」のような**章の名前**は見出し (label) に当たるが、
# 「車を運転しているシーン」のような**状態**は当たらない。
# 地図の kind (match / talk / menu / replay) は状態そのものなので、
# 語をそこへ落とす。表は設定で足せる (ai.request.spans.state_words)。
DEFAULT_STATE_WORDS = {
    "match": ["運転", "走行", "走って", "走ってる", "プレイ", "プレイ中", "試合",
              "試合中", "レース", "操作して", "ゲーム中", "対戦"],
    "talk": ["雑談", "トーク", "おしゃべり", "話して", "解説", "振り返り"],
    "menu": ["メニュー", "待機", "準備", "設定画面", "セットアップ"],
    "replay": ["リプレイ", "見返し", "観戦"],
}
```

突き合わせは `normalize()` 済みの**部分一致**で、当たった `kind` の区間すべてを
`fixed` にする (`_from_piece(piece, "state")`)。
`by` には `"state"` を入れ、ログと読み物で**どう当たったか**が分かるようにする。

```
指示の区間: 7 件 / 合計 3120s (素材の 27.7%)
  指示: 700.0-860.0s [RACE] (state)
```

**順番**: `by="time"` → `resolved` (AI の答え) → `by="kind"` → 見出し (`name`)
→ **状態語** → missing。状態語を最後に置くのは、
見出しに同じ語がある配信 (「雑談」という章がある等) を壊さないため。

### 4.2 2 段目 (`ask_ai`) の配線

設定と引数はあるのに呼ぶ人がいない (§1.3)。`scan` / `event_scan` / `classify` と
**同じ作法** (関数で受ける) で配線する。`archive/` は `ai/` を import しない。

```python
# archive/pipeline.py  analyze(...) の引数へ 1 つ
def analyze(..., request_spans=None, resolved_spans=None, resolve_missing=None):
```

```python
# archive/pipeline.py  _resolve_request_spans (212) の末尾
    # 文字で当たらなかった語を AI へ 1 回だけ聞く (ver17 §4.2 の 2 段目 / ver18 §4.2)。
    # **1 回だけ**。失敗しても割り付けは止めない (missing のまま確認へ出す)。
    if result["missing"] and resolve_missing is not None and cfg.get("ask_ai", True):
        try:
            answer = resolve_missing([item["value"] for item in result["missing"]],
                                     pieces) or {}
        except Exception as e:  # noqa: BLE001
            _logger.warning("見つからない語を AI へ聞けませんでした: %s", e)
            answer = {}
        if answer:
            result = request_spans_module.resolve_spans(
                spans, segments=pieces, duration_sec=duration,
                aliases=cfg.get("aliases"), resolved=answer)
            _logger.info("見つからない語を AI へ聞いて %d 件が当たりました",
                         len(spans) - len(result["missing"]))
```

呼ぶ側 (`gui/archive_tab.ArchiveAnalyzeWorker`) は `_classify()` と同じ形で
`_resolve_missing()` を組む。中身は新設の `ai/request_spans.ask()`:

* 送るのは **語の一覧と地図の見出し・kind・秒だけ** (原文も VOD も送らない)。
* 役は **`classify` を再利用** (サーバーが新しい役を受けないため。12-05 のログに
  `サーバーが request をまだ受け付けないため classify として送ります` の前例がある)。
* 応答は `{"<語>": [区間の index, ...]}` を期待し、`plan_schema` で正規化する。
* **+1 コール / 画像 0 枚**。上限 (`ai.cost.max_calls_per_project` 60) に余裕がある。

### 4.3 期待する効果

12-05 の 3 つの言い回しが**どれでも**当たる。

| 利用者が書いた語 | いま | この設計の後 |
|---|---|---|
| 「予選」 | 見出し `Q2` に別名表で当たる | 変わらず |
| 「車が走っているシーン」 | `no_match` | **状態語で `kind=match` へ** |
| 「車を操作しているシーン」 | そもそも spans にならない | 受付の前置き (§2.6) で `spans` へ。状態語で当たる |

---

## 5. C1 素材の地図で候補を散らす

### 5.1 縮退 — 山が少なければ `ai_only` をやめる (C1-1)

山 2 件で全窓を 0 点にするのは、**AI が「山が無い」と答えたときに
機械の点まで捨てている**ことになる。前置きは「山が無い区間には何も返さない」と
書いてある (`prompts.py:184`) のだから、少ないのは異常ではない。

```python
# archive/pipeline.py  analyze の `if moments:` の中 (pipeline.py:346)
    mode = scoring_mode(settings)
    # 山が少なすぎる実行で ai_only を使うと、窓の大半が 0 点になり
    # 並びが同点の解き (machine_total) に落ちる (ver18 resolve1 §5.1)。
    # そのときは blend へ縮退させ、機械の点を残す。
    floor = int(((settings.get("ai") or {}).get("scan") or {})
                .get("min_moments_for_ai_only", 3) or 0)
    if mode == MODE_AI_ONLY and floor > 0 and 0 < len(moments) < floor:
        _logger.info("山が %d 件しかないため採点モードを %s → %s へ落とします",
                     len(moments), MODE_AI_ONLY, MODE_BLEND)
        mode = MODE_BLEND
```

入れる場所は **`if moments:` の中** (`pipeline.py:344`) なので、
山が 0 件の実行はここを通らず従来どおり方式 A のままである。
`min_moments_for_ai_only=0` で縮退を止められる。

### 5.2 覆いの一巡 (coverage pass / C1-2)

**地図の区間のうち「候補が 1 つも立っていないもの」へ 1 つずつ候補を立てる。**

```python
# archive/scoring.py  select_top_events (356) の引数へ 2 つ
def select_top_events(scored, top_n, clip_pad_sec, duration, forced=None,
                      target_total_sec=0.0, avoid=None,
                      segments=None, coverage=None):
```

```python
# 貪欲な積み上げ (chosen) のあと、パディングの前に 1 回だけ回す
    chosen.extend(_cover_segments(scored, chosen, segments, coverage, banned,
                                  target))
```

```python
# 素材の地図で候補を散らす (ver18 resolve1 §5.2)
#
# 点の高い順に積むだけでは、**静かな本編**が丸ごと落ちる
# (2026-12-06 の実測: 6435-8325s に候補ゼロ。完成尺の 52% がそこから来た)。
# 地図の区間 (kind=match 等) で候補ゼロのものへ、その中でいちばん点の高い窓を
# 1 つ足す。長い区間から順に、予算まで。
#
# 地図が空 (経路 B / スイープ無効) のときは**何もしない** = 従来と同一。
def _cover_segments(scored, chosen, segments, cfg, banned, target_sec):
    cfg = cfg if isinstance(cfg, dict) else {}
    if not segments or not cfg.get("enabled", True):
        return []
    kinds = [str(k) for k in (cfg.get("kinds") or ["match"])]
    min_seg = float(cfg.get("min_segment_sec", 180.0) or 0.0)
    cap = float(cfg.get("max_total_sec", 1200.0) or 0.0)
    ratio = float(cfg.get("max_ratio", 0.3) or 0.0)
    budget = cap if target_sec <= 0 else min(cap, target_sec * ratio)
    if budget <= 0:
        return []
    wanted = [s for s in segments
              if str(s.get("kind", "")) in kinds
              and float(s["end"]) - float(s["start"]) >= min_seg]
    wanted.sort(key=lambda s: float(s["end"]) - float(s["start"]), reverse=True)
    added = []
    spent = 0.0
    for seg in wanted:
        s0, s1 = float(seg["start"]), float(seg["end"])
        if any(_overlaps(s0, s1, c["start"], c["end"]) for c in chosen + added):
            continue
        best = best_window_for_range(scored, s0, s1)
        if best is None:
            continue
        if any(_overlaps(best["start"], best["end"], a, b) for a, b in banned):
            continue
        length = max(float(best["end"]) - float(best["start"]), 0.0)
        if spent + length > budget:
            continue
        added.append(dict(best))
        spent += length

    return added
```

`pipeline.analyze` は `segments=map_segments` と
`coverage=config.coverage_config(settings)` を渡す。ログを 1 行:

```
地図で足した候補: 3 件 / 540s (kind=match の 9 区間のうち 3 区間が候補ゼロだった)
```

**12-05 の実測への当てはめ**: 目標 3733s × 0.3 = 1120s が予算、
窓は 180s なので最大 6 本。`kind=match` で候補ゼロだったのは
6435–8325s を含む数区間なので、**フィーチャー決勝に候補が立つ**。

### 5.3 候補に地図の見出しを添える (C1-3)

候補 1 件につき `segment_label` / `segment_kind` を持たせる (費用 0)。

* `clips[]` へ `"segment_label"` を足し、`context_builder` が構成へ渡す payload の
  候補にもそのまま乗せる。
* 構成が「第 2 戦 予選」のような**章の見分け**に使える。
  12-06 は章名 4 つを**全部人間が付けた**ので、材料だけは渡しておく。
* **`scenes[].theme` を作って焼くのはこの ver では行わない** (⑤ 構成の話 / §13)。

---

## 6. C2 保護区間をそのまま候補にしない

### 6.1 変える 1 点

```
いま : 保護区間 (merge 後の 1168.0s) → to_sections → forced → 候補 1168.0s
これから: 保護区間 (1168.0s) → **レンジはそのまま protect へ**
         候補は「保護の中の山の芯」だけ (既定 300s まで)
```

**保護のレンジは 1 秒も変えない。** ver15 の決定 (点イベントの前後は一律 10 秒・
連続発生時は重ねる / IRL は前後 1 分) と 2026-12-04 の決定
(繋いだ結果に上限を掛けない = 警告だけ) に**触らない**。
変えるのは「機械が候補として差し出す形」だけである。

### 6.2 実装

`_merge` が畳んだ元の区間を捨てているので、**芯を持ち歩く**。

```python
# archive/keep_events.py  _merge (448)
        merged.append({..., "source": ORIGIN_CATEGORY,
                       # 畳む前の 1 件ずつ (ver18 resolve1 §6.2)。
                       # 候補として差し出すのはこの芯だけにする
                       "parts": [{"start": span["start"], "end": span["end"],
                                  "score": span["score"]}]})
```
(畳むときは `last["parts"].extend(span["parts"])`。)

```python
# archive/keep_events.py  to_sections (485)
#
# cfg を受け、長い保護区間は**中の山の芯**だけを候補にする (ver18 resolve1 §6)。
# cfg が無い / candidate_from_events=false のときは従来どおり丸ごと 1 件。
def to_sections(ranges, cfg=None):
    cfg = cfg if isinstance(cfg, dict) else {}
    use_parts = bool(cfg.get("candidate_from_events", True))
    cap = float(cfg.get("candidate_max_sec", 300.0) or 0.0)
    sections = []
    for item in ranges or []:
        length = float(item["end"]) - float(item["start"])
        if length <= _MIN_SECTION_SEC:
            continue
        label = " / ".join(item.get("labels") or [])
        if not use_parts or cap <= 0 or length <= cap or not item.get("parts"):
            sections.append({"start": float(item["start"]), "end": float(item["end"]),
                             "label": label, "kind": "keep"})
            continue
        # 点の高い芯から、合計が cap に収まるまで
        spent = 0.0
        for part in sorted(item["parts"], key=lambda p: -float(p.get("score", 0.0))):
            span = max(float(part["end"]) - float(part["start"]), 0.0)
            if span <= _MIN_SECTION_SEC or spent + span > cap:
                continue
            sections.append({"start": float(part["start"]), "end": float(part["end"]),
                             "label": label, "kind": "keep"})
            spent += span
        _logger.info("保護区間 %.0f-%.0fs (%.0fs) は中の山 %.0fs だけを候補にします",
                     float(item["start"]), float(item["end"]), length, spent)

    return sections
```

### 6.3 何が変わるか (12-05 の実測への当てはめ)

| | いま | この設計の後 |
|---|---|---|
| 保護区間 (無音カットを掛けない範囲) | 1168.0s + 2281.0s | **同じ** |
| そこから生まれる候補 | 1168.0s + 2281.0s | **最大 300s + 300s** |
| 候補の合計 | 6509s | 約 3660s + 覆いの一巡 (§5.2) |
| 候補の文字起こし | 66 分 | **約 35 分** (半分が保護の 2 本だった) |

空いた枠と時間が C1 の覆いの一巡とレース本編へ回る。

### 6.4 `adjust_kept_ratio` を候補の中だけで測る (C2-2)

`pipeline.py:417` は**保護の全秒**で残存率を上げている。
C2 の後は保護の大半が候補の外に出るので、**候補に入った保護の秒**で測る。

```python
    protected_in_clips = keep_events.protected_sec(
        keep_events.clip_overlap(keeps, forced))   # 新設 (和集合の重なり)
    kept = adjust_kept_ratio(machine_kept, protected_in_clips, duration)
```

これで「出力 約3915s 見込み」のような外れた予報が出なくなる (§7 と対になる)。

---

## 7. C3 完成尺の下限 (`min_sec`) を守らせる

### 7.1 残存率をシーンごとに見積もる

いまは**全長 1 本の比率**で割り戻している (`ai_config.source_sec`)。
`no_cut` と保護を考えると、シーンごとに残り方が違う。

```python
# ai/config.py
#
# EditPlan の出力尺を見積もる (ver18 resolve1 §7.1)
#
#   no_cut のシーン      … 素材の秒がそのまま出る (×1.0)
#   保護に覆われた部分   … そのまま出る (×1.0)
#   それ以外             … 機械の残存率 (kept) を掛ける
#
# いまの source_sec(min_sec, kept) は「全部が同じ比率で縮む」前提で、
# 2026-12-06 の実測では plan の実際の残り方 0.54 に対し 0.62 で見ていた
# (= 下限の判定が 200s ぶん甘い)。
def plan_output_sec(scenes, keeps=None, kept_ratio=1.0):
    pairs = [(float(k["start"]), float(k["end"])) for k in keeps or []]
    kept = max(min(float(kept_ratio or 1.0), 1.0), MIN_KEPT_RATIO)
    total = 0.0
    for scene in scenes or []:
        start = float(scene.get("source_start", 0.0))
        end = float(scene.get("source_end", 0.0))
        length = max(end - start, 0.0)
        if bool(scene.get("no_cut")):
            total += length
            continue
        covered = min(sum(max(min(end, hi) - max(start, lo), 0.0)
                          for lo, hi in pairs), length)
        total += covered + (length - covered) * kept
    return total
```

使う場所を 2 つ差し替える。

| 場所 | いま | これから |
|---|---|---|
| `reviewer.qa_checks` (`reviewer.py:227`) | 素材秒の合計 vs `source_sec(min_sec, kept)` | **`plan_output_sec(...)` vs `min_sec`** (出力秒どうしで比べる) |
| `plan_validator._limits` の `max_sec` (`plan_validator.py:689`) | `source_sec(max_sec, kept)` | V10 は `plan_output_sec` で測る (`keeps` は引数にある) |

`keeps` と `kept_ratio` はどちらの関数にも既に渡っている。
**`source_sec` は消さない** (他の呼び出しと切り戻しのため)。

### 7.2 下限未達は機械が埋める (V19 / C3-2)

レビューの指摘 (`major`) は 12-05 に出ていたが**直らなかった**。
AI の善意に任せるのをやめ、**足りない分を機械が候補から足す**。

```python
# ai/planner.py (新設 / Qt 非依存)
#
# 完成尺の下限に届かない plan へ、候補の残りからシーンを足す (ver18 resolve1 §7.2)
#
# ・足すのは**構成が使わなかった候補**だけ (新しい秒を作らない / prompts.PLAN と同じ規約)
# ・点の高い順。role は "body"、order は末尾。reason は「下限を満たすため機械が追加」
# ・max_scenes と max_sec を超えない。届かなければ届く範囲で終わる (無い物は足せない)
# ・足したシーンには origin="fill" を付け、記録と読み物で見分けられるようにする
def fill_to_min(plan, candidates, settings, target, keeps=None, kept_ratio=1.0):
    ...
```

`ai_runner` の呼び出し位置は **レビューの後・`run_plan` の前**
(`ai_runner.py:533` の直後)。レビューが落としたシーンの後で測る必要がある。

```python
        plan = checked.plan
        # 下限に届かないときは機械が候補から埋める (ver18 resolve1 §7.2)
        if ai_config.fill_min_sec(settings):
            plan, filled = planner.fill_to_min(
                plan, scene_finder.top_scenes(ranked), settings, target,
                keeps=analysis.get("keeps") or [], kept_ratio=bundle.kept_ratio)
            for note in filled:
                report.add("V19", note["where"], plan_schema.ACTION_ADD, note["why"])
```

ログ 1 行:

```
下限の埋め: 出力見込み 672.6s → 施行 3 件追加 → 861.2s (下限 840s)
```

**埋められないときは警告 1 行で止めない。** 素材が尽きている実行
(短い配信) で実行を失敗させる理由が無い。

---

## 8. C4 ラウドネス警告の文面

`src/modules/loudness_normalizer.py:415` の助言は向きが逆である。
`loudnorm` が線形を諦めるのは**線形ゲインを掛けると True Peak の目標を超えるとき**で、
`target_tp` を**下げる**と条件はさらに厳しくなる。

12-06 の実測: 素材 `I=-15.0 LUFS / TP=+1.4 dBTP`、目標 `I=-14.0 / TP=-1.5`。
線形ゲインは `+1.0 dB` で、そのときの予測 TP は `+2.4 dBTP`。
**`target_tp` をどこまで上げても (上限 0) 線形にはできない。**
この素材で線形にする道は `target_i` を下げることだけである。

```python
        _logger.warning(
            "線形で適用できずダイナミック処理が掛かりました (方式=%s)。"
            "音の質感が変わります。線形ゲイン %+.1f dB / 予測 TP %+.1f dBTP に対し "
            "loudness.target_tp は %.1f dBTP です。"
            "target_tp を 0 へ近づけるか、target_i を下げると線形で収まります",
            kind, gain, predicted_tp, target_tp)
```

* 必要ゲイン = `target_i - input_i`、予測 TP = `input_tp + 必要ゲイン`
  (どちらも測定パスの JSON に入っている)。
* **予測 TP が 0 dBTP を超えるときは `target_tp` の話を書かない**
  (上げても届かないため)。`target_i` を下げるほうだけを書く。

---

## 9. setting.json (新設と変更)

**節ごとの代入をしない。鍵を 1 つずつ足す** (`src/settings/setting.json` は
利用者が動かしている生きた設定 / 2026-12-03 の事故)。
`DEFAULT_SETTINGS` (`settings_window.py`) / `ai/config.py` / `archive/config.py` の
**3 か所を同じ値**にする (既存の作法。食い違いは `tests/test_ai_config.py` が見る)。

```jsonc
"ai": {
  "plan": {
    // A1 シーン単位の無音カットなし (ver18 §2)
    "no_cut": {
      "enabled": true,        // false = 従来どおり (印を無視する)
      "by_plan": true,        // false = fixed 由来だけを no_cut にする
      "max_total_sec": 0      // 0 = その出力先の max_sec を上限に使う
    },
    // C3-2 下限未達を機械で埋める (ver18 §7.2)
    "fill_min_sec": true
  },
  "request": {
    "show_parse": true,       // A2-1 読み替えの 1 枚
    "spans": {
      // A3-1 状態語の表 (aliases と同じ作法で足せる)
      "state_words": {
        "match": ["運転", "走行", "走って", "プレイ", "試合", "レース", "操作して"],
        "talk":  ["雑談", "トーク", "解説"],
        "menu":  ["メニュー", "待機", "準備"],
        "replay": ["リプレイ", "観戦"]
      }
      // ask_ai は既存 (true)。ver18 で**初めて配線される**
    }
  },
  "scan": {
    // C1-1 山が少ない実行で ai_only をやめる (0 = 縮退しない)
    "min_moments_for_ai_only": 3
  }
},
"archive": {
  "scoring": {
    // C1-2 素材の地図で候補を散らす
    "coverage": {
      "enabled": true,
      "kinds": ["match"],
      "min_segment_sec": 180,
      "max_ratio": 0.3,
      "max_total_sec": 1200
    }
  },
  "keep_rules": {
    // C2 保護区間から候補を作るときの形
    "candidate_from_events": true,
    "candidate_max_sec": 300
  }
}
```

**全部を既定値のまま false / 0 にすれば ver17 の振る舞いへ戻る**:
`ai.plan.no_cut.enabled=false` + `ai.plan.fill_min_sec=false` +
`ai.request.show_parse=false` + `ai.request.spans.state_words={}` +
`ai.request.spans.ask_ai=false` + `ai.scan.min_moments_for_ai_only=0` +
`archive.scoring.coverage.enabled=false` +
`archive.keep_rules.candidate_from_events=false`。

---

## 10. 時間と費用

| 項目 | いま (12-05 の実測) | この設計の後 (見込み) |
|---|---|---|
| AI 呼び出し | 受付 1 + スイープ 16 + 評価 2 + 構成 2 + レビュー 8 = 29 | **+1** (A3-2 の 2 段目。当たらない語があるときだけ) |
| 画像 | 376 枚 | 変わらず (地図は同じ応答に同梱) |
| 候補の文字起こし | **66 分** (候補 6509s) | **約 35 分** (C2 で候補が約 3660s + 覆いの一巡) |
| 下ごしらえ | 17.5 分 | `no_cut` のシーンは**無音カットを掛けない**ので編集点検出が軽くなる。 文字起こしは素材が長い分だけ増える (fixed と同じ性質) |
| 書き出し | — | `no_cut` と下限の埋めで**出力尺が伸びる** (672.6s → 840s 以上)。 レンダリングは尺に比例して増える |

**費用の増分は 1 コール。** 時間はむしろ減る見込みだが、
出力尺が下限まで伸びる分だけ書き出しは長くなる。

---

## 11. 記録とログ (後から効果を測るため)

実装後の 1 本で `docs/analyze/20261206_editor_fixes.md` §11 の指標を測り直す。
そのために次を残す。

| ログ | 出す場所 | 何が読めるか |
|---|---|---|
| `指示の実現: 要求 N 件 / 規則 N 件 / 見つからない N 件 / …` | `ai_runner._record_achievement` (必ず) | ① の実現度 |
| `無音カットしないシーン: N 件 / 合計 Ns (構成の指定)` | `ai_runner.run_plan` | A1 の効き |
| `見つからない語を AI へ聞いて N 件が当たりました` | `pipeline._resolve_request_spans` | A3-2 の的中 |
| `山が N 件しかないため採点モードを ai_only → blend へ落とします` | `pipeline.analyze` | C1-1 の発火 |
| `地図で足した候補: N 件 / Ns (kind=match の K 区間のうち J 区間が候補ゼロ)` | `pipeline.analyze` | C1-2 の効き |
| `保護区間 A-Bs (Ls) は中の山 Ms だけを候補にします` | `keep_events.to_sections` | C2 の効き |
| `下限の埋め: 出力見込み As → 施行 N 件追加 → Bs (下限 Cs)` | `ai_runner` | C3-2 の効き |

`plan.json` の `generated.request` には `rules` / `missing` / `no_cut_sec` が増える。
レビューの読み物 (`review_report`) にも同じ数を載せる (既存の `achievement` の欄)。

---

## 12. テスト (標準 unittest / Qt を起こさない)

| ファイル | 見るもの |
|---|---|
| `tests/test_plan_schema.py` | `no_cut` が真偽で正規化される / 無ければ false / `edit_plan_schema` に入る |
| `tests/test_keep_events.py` | `from_scenes` が `no_cut` のシーンだけを返す / `to_sections` が長い保護を芯へ割る / `cap` 以下なら丸ごと / `parts` が畳まれても残る |
| `tests/test_plan_validator.py` | V18 が上限超えの `no_cut` を外す / fixed 由来は外さない / シーンは落ちない |
| `tests/test_request_spans.py` | 状態語で `kind=match` へ当たる / 見出しが先に当たる / `state_words={}` で従来どおり missing / `resolved` が最優先 |
| `tests/test_user_request.py` | `looks_like_span_request` が「残す」系を拾い、spans があるときは False |
| `tests/test_archive_scoring.py` | `_cover_segments` が候補ゼロの区間へ 1 本足す / 予算を超えない / `segments=None` で結果が従来と一致 / `banned` を避ける |
| `tests/test_archive_pipeline.py` | 山 2 件で `ai_only` が `blend` へ落ちる / 山 0 件では落ちない / `coverage.enabled=false` で従来と一致 |
| `tests/test_ai_config.py` | `plan_output_sec` が no_cut と保護を 1.0 で数える / 既定値が 3 か所で一致 |
| `tests/test_planner.py` | `fill_to_min` が下限へ届くまで足す / `max_scenes` と `max_sec` を守る / 候補が尽きたら届かないまま返す / 新しい秒を作らない |
| `tests/test_loudness_normalizer.py` | 予測 TP が 0 を超えるとき `target_tp` の助言を書かない |

**既存の 3545 件を壊さないこと**が条件。すべての新設は
「設定を既定の反対側へ倒せば従来と同一」になっているので、
既存の試験は引数を渡さない呼び出しのまま通る。
`tests/test_ai_config.test_setting_json_matches_default_settings` は
**2026-12-03 以前から既知の失敗** (利用者の生きた設定と既定が違う) であり、
この変更の回帰ではない。

---

## 13. 採らなかった案

| 案 | なぜ採らないか |
|---|---|
| `reaction` のパディング (全ジャンル ±60s) をジャンルごとに分ける | **② の話**。保護が巨大になった根っこはここだが、要望は ①③ に限定されている。`request1.md` の B1/B2 として別に出す |
| 繋がった保護区間に上限を掛ける | 2026-12-04 に**採らないと決まっている** (警告だけ)。C2 は保護のレンジを変えずに候補の形だけ変える |
| `scenes[].theme` を作って章名を AI に付けさせる | ⑤ 構成の話で、①③ の外。C1-3 で**材料 (見出し) だけ**渡しておく |
| 採点の重みに「映像の変化量」を足す | 方式 A の採点そのものを変えることになる。地図 (`kind`) で覆う C1-2 のほうが安く、効き方も読める |
| 下限未達で実行を失敗させる | 素材が尽きている配信で何も出なくなる。埋めて警告が妥当 |
| 受付を採点の後ろへ移す | 保護は採点中に作られ、尺と出力先は候補の積み上げに効く (ver16 の決定)。順番は変えない |
| `ai_only` をやめて `blend` を既定にする | 2026-11-26 の利用者の指示で `ai_only` が既定。**山が少ないときだけ**縮退させる |

---

## 14. Q&A (実装前に確認したいこと)

### 14.1 設計の既定で進められるもの (回答があれば上書きする)

| # | 問い | 設計の既定 |
|---|---|---|
| Q1 | `no_cut` を **AI の判断でも**立てさせるか | **立てさせる** (`by_plan=true`)。12-05 は AI が notes に書けていた |
| Q2 | `no_cut` の総量の上限 | その出力先の `max_sec` (youtube_long なら 1200s)。fixed 由来は対象外 |
| Q3 | 覆いの一巡の予算 | 目標尺の 30% / 最大 1200s |
| Q4 | 保護区間から候補にする上限 | 300s (= `warn_sec` と同じ値。警告が出る長さを候補の上限にする) |
| Q5 | 下限未達を機械で埋めるか | **埋める** (`fill_min_sec=true`)。AI へ直させる道は 12-05 に失敗している |
| Q6 | A2-1 の 1 枚を**毎回**出すか | 指示が空でないときだけ出す。空 OK / Esc の実行では出ない |

### 14.2 回答が欲しいもの

| # | 問い | 選択肢 |
|---|---|---|
| **Q7** | **実装の範囲** | (a) A1〜A3 と C1〜C4 を全部 / (b) まず A1・A2・C1・C2 (効きが大きく、尺を動かさない 4 件) / (c) 1 件ずつ |
| **Q8** | 出力尺が伸びることを受け入れるか | A1 + C3 で**完成尺は 8:38 → 14 分以上**になる。書き出し時間も比例して伸びる (12-06 は 27 分 → 45 分前後の見込み)。許容するか、下限 `min_sec 840` 自体を見直すか |
| **Q9** | C1-2 で候補が増えると**文字起こしが伸びる**。C2 の削減分 (約 30 分) を覆いの一巡へ回す配分でよいか | よい / 候補の総量に上限を置く |

---

## 15. 実装順と影響範囲

**段階ごとに単体で動く**ように並べた。各段階のあとで試験が通ること。

| 段階 | 入れるもの | 触るファイル | 単体で効くか |
|---|---|---|---|
| **1** | A2 (読み替えを見せる / 実現度を必ず残す) | `pipeline/ai_runner.py` `ai/request_spans.py` `ai/user_request.py` `gui/ai_request_dialog.py` `gui/archive_tab.py` | 効く。**次の 1 本から測れるようになる**ので最初に入れる |
| **2** | C4 (ラウドネスの文面) | `modules/loudness_normalizer.py` | 効く。1 関数 |
| **3** | A3 (状態語 + 2 段目の配線) | `ai/request_spans.py` `archive/pipeline.py` `gui/archive_tab.py` `ai/prompts.py` | 効く。A2 の 1 枚で結果が見える |
| **4** | A1 (`no_cut`) | `ai/plan_schema.py` `ai/plan_validator.py` `archive/keep_events.py` `pipeline/ai_runner.py` `ai/prompts.py` | 効く。A3 が先にある方が「指示 → no_cut」が繋がる |
| **5** | C2 (保護を候補にしない) + C2-2 | `archive/keep_events.py` `archive/pipeline.py` | 効く。候補と文字起こしが軽くなる |
| **6** | C1 (縮退 + 覆いの一巡 + 見出し) | `archive/pipeline.py` `archive/scoring.py` `archive/config.py` | 効く。C2 で空いた枠が本編へ回る |
| **7** | C3 (見積もり + 下限の埋め) | `ai/config.py` `ai/reviewer.py` `ai/plan_validator.py` `ai/planner.py` `pipeline/ai_runner.py` | **最後**。尺が伸びる変更なので、候補が直った後に入れる |

**影響範囲の確認**

* **経路 B (機械式の切り抜き) は変わらない。** C1 の覆いの一巡は
  `segments` が空なら何もせず、C1-1 の縮退は `moments` があるときだけ、
  C2 は保護が作られる実行 (`apply_to=ai_scan`) だけ、A1〜A3 は AI 編集だけ。
* **既存プロジェクトの読み込みは変わらない** (`no_cut` はプロジェクトではなく
  plan 側の鍵で、`archive.clips[].keep` は既存の形のまま)。
* `plan` の前置きを変えるので**キャッシュは 1 回外れる** (`_CACHE_PREFIX` を上げる)。

---

## 16. `docs/design/design.md` への反映 (実装後に行う)

* **付録 B** へ: A1 (`scenes[].no_cut` と `keeps[]` への合流)、A2 (読み替えの 1 枚と
  実現度の記録)、A3 (状態語と 2 段目)、C1 (縮退と覆いの一巡)、C3 (`plan_output_sec` と
  下限の埋め)。AI 処理は本文に入れない (2026-11-30 の決定)。
* **本文** へ: C2 (`archive.keep_rules.candidate_from_events` / 保護区間と候補の関係) と
  C4 (ラウドネスの警告文)。この 2 つは **AI を使わなくても効く**
  (`apply_to=all` の実行で保護が作られる場合)。付録 B.6 の
  「AI を使わなくても効く部分」へも切り戻しキーつきで 1 行足す。
* 設定セクションの一覧は**数え方を変えない** (新しい節は作らず、
  既存の `ai.plan` / `ai.request` / `ai.scan` / `archive.scoring` /
  `archive.keep_rules` へ鍵を足すだけ)。

---

## 17. 実装の記録 (2026-12-08)

利用者の指示「ver18 を実装してください」(2026-12-08) で **§14.2 の Q7 は (a) 全件**
として進めた。A1〜A3 と C1〜C4 を §15 の順 (1 A2 → 2 C4 → 3 A3 → 4 A1 → 5 C2 →
6 C1 → 7 C3) で入れた。**試験は 3633 件が通る** (新規 86 件)。
ベースラインから増えた失敗は無い (既知の 2 件 =
`test_updater_verify.test_hash_mismatch_removes_file` と
`test_ai_config.test_setting_json_matches_default_settings` のみ)。

### 17.1 設計から変えた点 (3 件)

| # | 設計 | 実装 | なぜ |
|---|---|---|---|
| **1** | 検査の番号は **V18** (§2.4) | **V20** | **V18 は ver17 の `_restore_fixed` がすでに使っている** (`plan_validator.py:457` / `:465` の「指示の区間の差し戻し」)。設計時に見落としていた。V19 は C3-2 の下限の埋めに使うため、no_cut は V20 へ回した |
| **2** | 状態語に「レース」「走行」「試合」「プレイ」を入れる (§4.1) | **「レース中」「試合中」「プレイ中」**へ改め、別名表に載る語を含む呼び名は状態語を引かない (`_is_chapter_name`)。**「走行」はそのまま入れ、「コクピット」「車載」を足した** | 裸の語は**章の名前の部分文字列**になる。既存の `tests/test_request_spans.py` が「フィーチャーレース決勝」を missing として固定しており、これが「レース」で `kind=match` の全区間 (= 配信のプレイ中すべて) に当たって落ちた。ただし「走行」は**別名表に「フリー走行」があるため `_is_chapter_name` が先に止める**ので誤爆しない。はじめ「走行中」へ狭めたところ、利用者が実際に書く「走行シーン」「走行しているシーン」が当たらなくなったため戻した (§17.7) |
| **3** | A2-1 受付直後に「こう読み替えました」の 1 枚を出す (§3.1) | **入れていない** | `gui/ai_request_dialog` への**画面の追加**になる。画面の変更は設計までで止め、実装は利用者の指示を待つ決まりである (2026-11-18 の利用者の指示)。読み替えに気付く道は A2-2 (確認 1 枚) と A2-3 (ログ 1 行) で確保した。設定 `ai.request.show_parse` も**足していない** (効かない鍵を置かない) |

### 17.2 設計どおり入れたもの

| # | 置いた場所 |
|---|---|
| **A1** | `plan_schema._normalize_scene` / `edit_plan_schema` / `video_plan_schema` / `normalize_video_plan` に `no_cut` (required には入れない) / `keep_events.from_scenes` + `ORIGIN_PLAN` / `ai_runner.run_plan` で `keeps[]` へ合流 / `plan_validator._fit_no_cut` (V20) / `prompts.PLAN` と `EDIT_PLAN` の 1 節 / `planner._limits` の `no_cut_max_sec` / `keep_events.label_of` に「指示」「構成」 |
| **A2** | `request_spans.achievement` に `rules` / `missing` / `no_cut_sec` / `achievement_line` を 9 鍵へ / `ai_runner._record_achievement` の早期 return を `if request is None` へ / `user_request.looks_like_span_request` + `span_request_hint` / `archive_tab._warn_no_span` |
| **A3** | `request_spans.DEFAULT_STATE_WORDS` + `state_kind` + `_is_chapter_name` / `resolve_spans(state_words=…)` / `_ranges_for` の 5 段目 / `unmatched_values` が状態語で当たる語を外す / `request_spans.resolver` + `ask` (役 `classify` を再利用 / 1 本 1 回 / 画像 0) / `prompts.RESOLVE_SPANS` / `plan_schema.resolve_spans_schema` + `normalize_resolved_spans` / `pipeline.analyze(resolve_missing=…)` の配線 / `ai_runner.span_resolver` / `archive_tab._resolve_missing` / `prompts.USER_REQUEST` の「場面を限った指示は spans」 |
| **C1** | `pipeline.min_moments_for_ai_only` + `analyze` の縮退 / `scoring._cover_segments` + `select_top_events(segments=…, coverage=…)` / `archive_config.coverage_config` / `pipeline._label_clips` と `context_builder` の `segment_label` / `segment_kind` |
| **C2** | `keep_events._merge` の `parts` / `to_sections(cfg=…)` / `clip_overlap` / `pipeline` の `adjust_kept_ratio` を候補内の保護で測る / `archive_config.keep_rules_config` の 2 鍵 |
| **C3** | `ai_config.plan_output_sec` / `reviewer.qa_checks(keeps=…)` と `_target_limits` の `out_min_sec` / `out_max_sec` / `plan_validator._fit_duration` を出力秒で測る (V10) / `planner.fill_to_min` + `ORIGIN_FILL` (V19) / `ai_runner` の呼び出し (レビューの後) |
| **C4** | `loudness_normalizer._dynamic_advice` (必要ゲインと予測 TP を添え、予測 TP > 0 では `target_tp` の話を書かない) |

`planner.fill_to_min` は **`ai/planner.py` へ足した** (設計は「新設」と書いたが、
このモジュールはすでにある)。

### 17.3 既存の試験へ加えた追従 (6 ファイル)

| ファイル | なぜ |
|---|---|
| `test_ai_planner.py` / `test_ai_runner.py` | 前置きの版を上げた (`plan-v2` → `plan-v3` / `edit_plan-v1` → `edit_plan-v2`)。偽のプロバイダーがこの番号で分岐している。`limits` に `no_cut_max_sec` が増えた |
| `test_ai_plan_duration.py` | 尺の判定が**出力秒どうし**になった (C3-1)。素材秒へ割り戻す前提の期待値 (1680 / 2400) を出力秒 (840 / 1200) へ。no_cut と保護の 2 件を追記 |
| `test_ai_scan_ai_only.py` | `_settings` に `min_moments_for_ai_only=0` を既定で入れた。このファイルは**モードの分岐**を見るもので、山 1 件でも `ai_only` が効く形で検証を続ける (縮退そのものは `test_ver18_candidates.DegradeTest` で見る) |
| `test_archive_tab_fixed.py` | 偽タブへ `_warn_no_span` を足した (A2-2 で `_confirm_fixed` が呼ぶ) |
| `src/i18n/catalog_en.py` | A2-2 の 2 文と `label_of` の「指示」「構成」を対訳表へ (`test_i18n` が追記を促す) |

### 17.4 新しい試験 (86 件)

| ファイル | 見るもの |
|---|---|
| `tests/test_ver18_no_cut.py` (20) | `no_cut` の正規化と既定 false / スキーマに鍵があり required ではない / `from_scenes` / V20 の 5 通り (上限超えで印だけ外す・fixed 由来は外さない・印の書き戻し・`by_plan=false`・`enabled=false`) / `plan_output_sec` の 6 通り |
| `tests/test_ver18_candidates.py` (24) | `_cover_segments` の 7 通り (候補ゼロへ 1 本・覆われた区間は飛ばす・予算・banned・短い区間・地図なし・`segments=None` で従来と一致) / 縮退の設定読み / `to_sections` の 6 通り / `clip_overlap` / `coverage_config` |
| `tests/test_ver18_request.py` (27) | 状態語の 13 通り (運転シーン・車が走っているシーン・見出し優先・**章の名前は落とさない**・`state_words={}`・差し替え・`resolved` 最優先と複数指し・範囲外の番号・2 段目の相手から外れる) / 2 段目の応答の正規化 6 通り / `looks_like_span_request` / 実現度の 4 通り |
| `tests/test_ver18_fill_min.py` (15) | `fill_to_min` の 11 通り (下限まで足す・足りていれば触らない・`max_sec`・`max_scenes`・候補切れ・重なり回避・**新しい秒を作らない**・印・残存率・下限 0) / C4 の助言の向き 4 通り |

### 17.5 まだ回答が無いもの

* **Q8** (出力尺が伸びることの可否) … A1 + C3 で完成尺が伸びる。設計の既定
  (`min_sec 840` をそのまま守らせる) で入れた。長すぎるなら
  `ai.plan.youtube_long.min_sec` を下げるか `ai.plan.fill_min_sec = false`。
* **Q9** (C2 で空いた文字起こしの時間を覆いの一巡へ回す配分) … 設計の既定
  (目標尺の 30% / 最大 1200s) で入れた。`archive.scoring.coverage.max_ratio` で変えられる。

### 17.6 次の 1 本で測ること

`docs/analyze/20261206_editor_fixes.md` §11 の指標を測り直す。
§11 のログ 8 行がそのための材料である。特に見るのは 3 つ。

1. `指示の実現: …` が**出ているか** (ver17 では 1 行も出なかった)
2. `無音カットしないシーン: N 件` と、山場のシーンが縮まずに出力へ乗ったか
3. 候補の文字起こしが半分前後へ減り、後半の本編に候補が立ったか

**テロップの反復ハルシネーション (単一文字の羅列) はこの ver の対象外**である。
2026-12-07 の実行では 53 本中 33 本 (62%) が無意味な文字列になっており、
原因は「無音カット後の断片を連結した音声」と「ラウドネス正規化の dynamic 処理」の
2 つで Whisper の反復ガード (`compression_ratio_threshold`) がすり抜けることだった。
A1 が効けば連結そのものが減るため症状は軽くなるが、
**保護が掛かったクリップでも冒頭 1 セグメントには出る**ため、
テキスト側の検査 (同一文字の連続比率・ユニーク文字数の下限) は別に要る。

### 17.7 2026-12-08 02:17 の実行で A3 が効かなかった理由 (追記)

実装直後の実行 (`vod_2940242055` / youtube_long 02:17・shorts 02:19・tiktok 02:22) で
指示が 1 件も当たらなかった。原因は**独立した 2 つ**である。

| # | 何が起きたか | 証拠 |
|---|---|---|
| **1** | **ver18 のコードが走っていない。** アプリの過程が **2026-12-07 19:08 起動のまま** (PID 20816) で、実装は 12-08 00:00〜01:07 に入れた。Python は起動時に読み込むので、この過程は ver17 を持ったままだった | 02:17 の `plan.json` の `scenes[]` に **`no_cut` の鍵が無い** (ver18 の `_normalize_scene` は必ず書く) / `generated.request` が **ver17 の 8 鍵のまま** (`rules` / `missing` / `no_cut_sec` が無い) / 作業フォルダ名 `autoedit_20261208_021256_20816` |
| **2** | **当たるはずの語が表に無かった。** 利用者が書いたのは「車のコクピットのシーン」(02:17) と「走行しているシーン」(12-07 13:50)。§17.1 の 2 で「走行」を「走行中」へ狭めたため**どちらも当たらない**。「コクピット」「車載」は初めから表に無かった | `state_kind("走行シーン") == ""` / `state_kind("車のコクピットのシーン") == ""` (修正前) |

あわせて **setting.json に ver18 の 7 鍵が 1 つも入っていなかった**
(`ai.plan.no_cut` / `ai.plan.fill_min_sec` / `ai.request.spans.state_words` /
`ai.scan.min_moments_for_ai_only` / `archive.keep_rules.candidate_from_events` /
`candidate_max_sec` / `archive.scoring.coverage`)。
既定値は `DEFAULT_SETTINGS` から読むので**挙動は正しかった**が、
利用者が切り戻しの鍵を触れない状態だった。
`tests/test_ai_config.test_setting_json_matches_default_settings` は
`ai.enabled` の既知の食い違いで**先に落ちていたため、この抜けを隠していた**。

#### 直したこと

| 直し | 中身 |
|---|---|
| 状態語を広げた | `match` に **「走行」「コクピット」「車載」**を戻す / 足す。「走行」は別名表の「フリー走行」が `_is_chapter_name` で先に止めるので誤爆しない (`tests/test_ver18_request.test_free_practice_still_goes_to_the_label` が固定)。「レース」は別名表に「決勝」が無い配信で誤爆するため**入れない** |
| setting.json | 7 鍵を追加 (利用者の値は 1 つも触っていない) |
| 試験 | `tests/test_ver18_request.py` に 2 件追加 (計 29 件 / 全体 3633 件) |

#### 確かめ方

**アプリを再起動してから**実行する。効いていれば次の 3 行が出る。

```
状態語で割り付けました: 車のコクピットのシーン → kind=match (N 件)
指示の実現: 要求 1 件 / 規則 … / 見つからない 0 件 / … / 無音カットなし Ns
無音カットしないシーン: N 件 / 合計 Ns (構成の指定)
```

表に無い言い方 (例「ピットイン中だけ」) でも、2 段目 (`ask_ai`) が地図の 29 区間と
突き合わせるため当たる見込みがある。これも**再起動後でなければ動かない**
(配線は `pipeline.analyze(resolve_missing=…)` で ver18 から)。
