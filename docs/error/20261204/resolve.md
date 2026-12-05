# resolve 20261204 — 同じ 12 分クリップが 2 本並ぶ: 原因と修正設計

現象報告: `docs/error/20261204/error.md`
対象: `src/ai/plan_validator.py` / `src/pipeline/ai_runner.py` /
`src/archive/clip_writer.py` / `src/archive/keep_events.py`
関連設計: `docs/request/ver17/resolve1.md` (優先順位の組み替え) — **§6 で結合する**

## 0. 直すもの (利用者の指示 2026-12-04: 1・2・4 を採る)

| 記号 | 直すもの | 元の案 | 独立性 | 優先 |
|---|---|---|---|---|
| **R1** | **V16 (保護区間を覆う) をやめる** — 保護は書き出し段で効かせる | 案 2 (本筋) | 単独で入れられる | **最優先。本件の本体** |
| **R2** | **V17 シーンの畳み込み** — 同じ区間になったシーンを 1 本へ | 案 1 (最小) | 単独で入れられる | R1 と同時 (保険) |
| **R3** | **同じ区間の素材を 2 回作らない** — プリセットをまたいで使い回す | 案 4 | 完全に独立 | R1/R2 の後 |
| **R4** | 保護区間のログを「効いたクリップだけ」に絞る / 大きすぎる保護区間を**警告**する | 新 (調査中に発見) | 完全に独立・振る舞いは変えない | いつでも |

**R1 と R2 は同時に入れる。** R1 だけでは「構成が偶然ほぼ同じ区間を 2 つ出した」ときに
素通りし、R2 だけでは V16 が広げ続けるので毎回 1 本に畳まれて**構成の意図 (climax と
ending を別に見せる) が失われる**。

**採らなかった案 3** (繋いだ保護区間に上限を付ける / `irl` の ±60 秒を縮める) は
**ver15 の 2026-12-03 の決定** (「連続発生時は重ねる」「IRL は前後 1 分ずつ」) に触るため、
**振る舞いは変えずに R4 の警告だけ出す**。判断の材料が溜まってから §7 で改めて相談する。

## 1. 原因の整理 (報告の要約)

```
V16 が保護区間に掛かったシーンを**保護区間の全体へ**広げる (plan_validator.py:171 / 236)
  → 1327.0-2038.0 (711s) に掛かっていた 2 シーンが**同一の区間**になる
    → 広げた後に畳む工程が無い (_check_scenes は 1 件ずつ独立に見るだけ)
      → 同じ素材を 2 回切り、2 回 Whisper を回し (+8 分)、同じ 12 分クリップが 2 本並ぶ
```

## 2. R1 — V16 (保護区間を覆う) をやめる

### 2.1 V16 の前提がいま成立していない

V16 のコメントはこう書いている。

> 「必ず残す」と決めた区間の途中でシーンを切ると、適用段で弾かれて
> 「適用できませんでした」が増えるだけなので、作る前に直す。

**その「適用段で弾かれる」検査は存在しない。**

* `src/ai/plan_applier.py` と `src/ai/reviewer.py` に `keep` を見る箇所は **0 件** (grep)
* 保護を実際に効かせているのは書き出し段の
  `clip_writer._protect_for_media()` (681 行) → `silence_cutter.build_keep_segments(protect=…)`
* `_protect_for_media` は保護区間を**素材内の秒へ直し、はみ出す分は `silence_cutter` が
  実測の尺でクランプする**。つまり**シーンが保護区間の途中で切れていても、
  重なっている部分の無音カット除外は正しく効く**

→ V16 は守るものが無いまま、区間を書き換える副作用だけを出している。

### 2.2 直し方

```python
# src/ai/plan_validator.py _check_scenes()
# ver17/error20261204 R1: V16 (保護区間を覆う) は既定で行わない。
# 保護は書き出し段 (clip_writer._protect_for_media → silence_cutter) で
# 「シーンと重なっている部分だけ」効く。構成が決めた区間は書き換えない。
if protect and cfg["cover_protect"]:          # 既定 false
    start, end, widened = _cover_protect(start, end, protect, duration)
    if widened:
        report.add("V16", where, schema.ACTION_WRAP, "…")
```

* `_cover_protect()` は**消さずに残す** (鍵で呼び分ける / 切り戻し用)
* 新しい鍵 `ai.plan.cover_protect` (既定 **false**)。true で従来の挙動へ戻る
* `keeps` は引数として残す。R2 の判定と、下の V16' の記録に使う

### 2.3 代わりに入れる記録 (V16')

振る舞いは変えないが、**保護区間をシーンが跨いだことは残す**。

```
V16' scenes[2] note=partial-keep 1327.0-2038.0 (使う 1327.0-1460.0 / 残り 578.0s は使わない)
```

後段で「保護したのに使われなかった区間」を数えられるようにする
(ver17 §11 の「指示の実現度」と同じ考え方。カテゴリー規則の効き具合が測れる)。

## 3. R2 — V17 シーンの畳み込み

### 3.1 どこへ入れるか

`_check_scenes()` が返した `kept` に対して、**`_fit_duration()` の前**に 1 工程挟む。

```python
scenes = _check_scenes(...)
scenes = _dedupe_scenes(scenes, limits, report)      # ★ V17 (新設)
scenes = _fit_duration(scenes, limits, report)
```

### 3.2 畳む条件 (意図的な使い回しを壊さない)

`prompts.PLAN` は「**同じシーンを 2 回使ってよい** (冒頭で山を見せ、後で全部見せる構成など)」と
明記していて、`ai.plan.allow_reuse_scene` も true である。**短い山の再利用は正しい構成**なので
残す。畳むのは次の 2 つだけ。

| # | 条件 | 処理 |
|---|---|---|
| A | **order が隣接**していて、区間が**同一** (±`dedupe_eps_sec` 0.05s) または**包含** | 広い方を残し、狭い方を落とす |
| B | order が離れていて、区間が**同一**かつ尺が `dedupe_min_sec` (既定 **120s**) 以上 | 先に出る方を残す |
| — | 上記以外 (短い山を離れた位置で 2 回見せる) | **残す** |

部分的な重なり (同一でも包含でもない) は畳まない。**隣接していて 50% 以上重なるときは、
後ろのシーンの `source_start` を前のシーンの `source_end` へ寄せる** (`ACTION_CUT`)。
寄せた結果が `min_clip_sec` を割るときだけ落とす。

### 3.3 落とすときに必ずやること — テロップと効果音の付け替え

`plan_schema` の `subtitles[]` / `sounds[]` は **`scene_id` 参照**で、
`_check_subtitles()` / `_check_sounds()` は `by_id` に無い `scene_id` を**落とす**。
**付け替えないとテロップが消える。**

```python
# 落としたシーンへ向いていたテロップ・効果音は、残したシーンへ付け替える。
# 時刻 (source_start/source_end) は触らない (残した側の区間に含まれるため)。
for item in subtitles + sounds:
    if item["scene_id"] in dropped_ids:
        item["scene_id"] = kept_id_of[item["scene_id"]]
```

同じ本文が 2 本重なるため、**付け替えた後に「同じ scene_id・同じ時刻・同じ本文」の
テロップを 1 本へ畳む** (`V17 / dedupe-subtitle`)。今回の 122 + 122 件がこれで 122 件になる。

### 3.4 記録

```
V17 scenes[3] drop=same-range 1327.0-2038.0 (scenes[2] へ畳んだ / テロップ 122 件を付け替え)
```

`PlanReport` に残すので、レビューの読み物 (`ai/review_report.py`) と
「適用できませんでした」の数え方へ自動的に乗る。

### 3.5 既定値

| 鍵 | 既定 | 意味 |
|---|---|---|
| `ai.plan.dedupe.enabled` | true | false = 従来 (畳まない) |
| `ai.plan.dedupe.min_sec` | 120 | 条件 B の尺の下限 |
| `ai.plan.dedupe.eps_sec` | 0.05 | 「同一」とみなす誤差 |
| `ai.plan.dedupe.overlap_ratio` | 0.5 | 隣接シーンの寄せを行う重なりの割合 |

## 4. R3 — 同じ区間の素材を 2 回作らない

### 4.1 無駄の実測 (2 か所ある)

| 場面 | 実測 | 無駄 |
|---|---|---|
| **同じプリセットの中** (本件) | `log:903` と `log:933` が同じ原点 1325.973s | 切り出し + 正規化 + 音量解析 + Whisper が丸ごと 2 回 = **約 8 分** |
| **プリセットをまたぐ** (毎回起きている) | 12/04 1 本目の `log:475` (shorts) と `log:585` (tiktok) がどちらも原点 4712.000s | 同じ数秒〜数十秒の素材を 3 プリセットで**作り直している** |

R1 と R2 が入れば前者は起きない。**後者は毎回起きている**ので、R3 の主戦場はこちらである。

### 4.2 直し方 — 実行全体で共有する素材キャッシュ

`pipeline/ai_runner.run_ai()` は 3 プリセットを順に回す。
**ループの外**にキャッシュを持ち、`run_plan()` へ渡す。

```python
# キー: (round(start,1), round(end,1))  … 要求値で引く (実測原点ではない)
# 値  : prepared 1 件ぶん (素材パス・実測原点・編集点・字幕・保護の印)
media_cache = {}
for target in chosen:
    run = run_plan(..., media_cache=media_cache)
```

**2 回目は作り直さず、素材ファイルを新しいプロジェクトの `.media` へコピーし、
prepared を複製して使う。**

* **なぜコピーするのか**: 保存したプロジェクトを開いたときに素材が隣に無いと開けない
  (`project_io.media_dir_path` の規約)。参照の共有はしない
* コピーは数十 MB で一瞬。省けるのは Whisper (数分) と正規化と切り出し
* 字幕は**そのまま使える**。素材が同一なので実測原点も編集点も同じ
* キャッシュは実行が終われば捨てる (`run_ai` のローカル。永続化はしない)

### 4.3 やらないこと

* **プロジェクトをまたいだ再利用はしない** (前回の実行の素材を拾うと、設定変更が効かない)
* `ai.transcribe.reuse_existing` (= 候補の文字起こしを書き出し段で使い回す) は**別件**。
  こちらは `docs/request/ver17/resolve1.md` §10.1 に残してある。R3 とは独立に入れられる

## 5. R4 — ログと警告 (振る舞いは変えない)

### 5.1 「保護区間 1 件」が全クリップに出る

`_protect_for_media()` は素材の外にある保護区間も落とさずに返すため、
clip0 (228.9-237.9s) にも「保護区間 1 件 [カテゴリー規則]」と出ていた (`log:874`)。

```python
# 素材と重なっていない保護区間は落とす (ログと数が合うように)。
# 重なりの判定だけで、クランプは従来どおり silence_cutter に任せる。
if local_end <= 0.0 or local_start >= media_sec:
    continue
```

`media_sec` を取れない経路では**従来どおり渡す** (尺を測りに行かない)。

### 5.2 大きすぎる保護区間を警告する

```
[WARNING] 保護区間 1 件が素材の 34.9% (711.0s) を占めます。
          連なったリアクションが 1 本に繋がった可能性があります
          (ジャンル irl / reaction 前後 60s)。
          無音は 502.2s 残ります
```

* しきい値 `archive.keep_rules.warn_ratio` (既定 0.25) / `warn_sec` (既定 300)
* **警告だけで落とさない。** ver15 の決定は触らない (§0 の案 3)
* 併せて `保護で残した無音 502.2s` を同じ行に出し、**中身が薄い保護**を見つけられるようにする

## 6. ver17 (優先順位) との結合

ver17 は「① 指示 → ② カテゴリー → ③ 機械」の順に**枠を予約する**設計で、
指示が取った区間 (`fixed`) を保護区間と**同じ経路** (`keeps[]` → `forced` →
`clip_writer`) で運ぶ。**この修正を入れないまま ver17 を実装すると、同じ事故が
`fixed` で起きる** (しかも fixed は 40 分級なので被害が大きい)。

### 6.1 ver17 の「段の契約」へ 1 行足す

`resolve1.md` §2.2 の表に、どの段も守る禁止事項として足す。

> **どの段も、構成が決めた区間 (`scenes[].source_start/source_end`) を書き換えない。**
> 保護は書き出し段で「重なっている部分だけ」効かせる (R1)。

### 6.2 fixed に wrap は要らない

ver17 では `fixed` を **`planner` へ `fixed_sections` として渡し、構成がその区間ごと
採用する** (resolve1.md §7.1)。検証段で広げる必要が無い。
守りは §7.2 の差し戻し (落ちていたら機械が挿し直す) で足りる。

### 6.3 差し戻しと畳み込みの順番

ver17 §7.2 の差し戻しは **V17 (R2) の後**に行う。

```
_check_scenes (V16 は呼ばない)
  → _dedupe_scenes (V17 / R2)
    → _restore_fixed (ver17 §7.2: 落ちた fixed を挿し直す)
      → _fit_duration (V10: 合計尺と本数)
```

差し戻しを先にすると、挿し直した fixed が V17 で畳まれて消える順番が生まれる。
**畳んでから挿し直す。** 挿し直した fixed は V17 の対象外とする (印を持たせる)。

## 7. 残課題 (今回は触らない)

| # | 件 | なぜ今やらないか |
|---|---|---|
| 1 | 繋いだ保護区間の上限 (`max_merged_sec` の新設) | ver15 の「連続発生時は重ねる」に触る。R4 の警告でデータを集めてから |
| 2 | `irl` の `reaction` を前後 60 秒から縮める | 同上 (「IRL は前後 1 分ずつ」は 2026-12-03 の決定) |
| 3 | 保護区間の無音率が高いときの扱い (711s のうち 502s が無音) | 「無音を残す」が保護の目的そのもの。別の指標 (発話密度) で切るべきで、設計が別件 |
| 4 | 候補の文字起こしの使い回し (`ai.transcribe.reuse_existing`) | ver17 §10.1 に既に起票済み |

## 8. テスト (標準 unittest)

| ファイル | 見るもの |
|---|---|
| `tests/test_plan_validator.py` (追記) | **R1**: 保護区間に掛かるシーンが広げられない / `cover_protect=true` で従来どおり広がる |
| 同上 | **R2-A**: 隣接・同一の 2 シーンが 1 本になる / 包含は広い方が残る |
| 同上 | **R2-B**: 離れた位置の 150s 同一シーンは畳まれ、**20s の同一シーンは 2 本のまま残る** (意図的な使い回し) |
| 同上 | **R2**: 落としたシーンのテロップが残した側へ付け替わる / 同一本文が 1 本へ畳まれる |
| 同上 | 畳み込み → fixed の差し戻し → `_fit_duration` の順になっている (§6.3) |
| `tests/test_ai_runner.py` (追記) | **R3**: 同じ (start,end) が 2 回来ても prepare が 1 回しか呼ばれない / 2 本目はコピーで済む / プリセットをまたいで効く |
| `tests/test_clip_writer_keeps.py` (追記) | **R4**: 素材の外の保護区間がログに出ない / 重なる保護は従来どおり効く |
| `tests/test_keep_events.py` (追記) | **R4**: `warn_ratio` 超過で WARNING が 1 行出る (区間は落とさない) |

**回帰の本体**: `ai.plan.cover_protect=true` かつ `ai.plan.dedupe.enabled=false` の
とき、検証の結果が 2026-12-04 の実行と**一致**すること (V16 が 2 件 wrap する)。

## 8.5 実装 (2026-12-04 / 完了)

設計どおり R1〜R4 を入れた。試験は 3476 件が通る (既知の 2 件を除く / §8.6)。

| 設計 | 入れた場所 | 中身 |
|---|---|---|
| **R1** | `src/ai/plan_validator.py` | V16 を `limits["cover_protect"]` の後ろへ入れた (既定 `false` = 広げない)。`_cover_protect()` は切り戻し用に残す。広げない代わりに `_protect_overlap()` で「保護区間を部分的にしか使っていない」ことを **V16' (`action=default` / `partial-keep 120.0/711.0s`)** として記録する |
| **R2** | 同上 | `_dedupe_scenes()` (V17) を **`_check_scenes` の後・`_fit_duration` の前**へ入れた。畳む条件は設計のまま (隣接の同一/包含、離れた同一は `min_sec` 以上)。隣接で `overlap_ratio` 以上重なるときは後ろの `source_start` を前の `source_end` へ寄せる (寄せると最短尺を割る場合は落とす)。`_remap_scene_ids()` でテロップ・効果音を残した側へ付け替え、`_dedupe_subtitles()` で同じ本文・同じ時刻になったテロップを 1 本へ畳む。付け替えと重複落としの記録は**まとめて 1 行** (`V17 subtitles shift=re-point 122 件`) — 1 件ずつ残すとログとレビューの読み物が埋まるため (§3.4 の書式から変更) |
| **R3** | `src/pipeline/ai_runner.py` | `run_ai` がプリセットのループの**外**で `media_cache` を持ち、`run_plan(media_cache=…)` へ渡す。鍵は `_media_key()` = 要求区間の 0.1 秒丸め。当たったら `_reuse_prepared()` が `prepared` を深いコピーし、素材を新しい `.media/clipN/` へ**コピー**してパスを差し替える (参照は共有しない)。複製に失敗したら普通に作り直す |
| **R3+** | 同上 | `_vod_analysis()` を足し、**経路 D でも VOD 全体で 1 回だけ測る値 (F7 / F9) を使う**ようになった。経路 B は昔から渡していたが経路 D は渡しておらず、`cut_db_scope` / `loudness_scope = "vod"` の設定が効いていなかった (`docs/reduce/20261204_ai_waste.md §2-F`)。採点時の全長 1 パス解析は `features.scan_matches` が一致したときだけ使い回す。測っていない (スコープが `per_clip`) ときは `None` = 従来と完全に同一。Timeline へ渡す `vod_analysis` もこの戻り値になった (これまで渡していた生の全長スキャンは形が違い、`_trim_vod_analysis` が何も拾えていなかった) |
| **R4** | `src/archive/clip_writer.py` | `_protect_for_media(..., media_end_vod_sec=clip["end"])`。素材と重なっていない保護区間を落とすため、「clipN 保護区間 1 件」が重なったクリップにだけ出る |
| **R4** | `src/archive/keep_events.py` / `archive/config.py` | `_warn_large()` が `warn_ratio` (0.25) / `warn_sec` (300) を超えた 1 本を WARNING で出す。**落とさない** (ver15 の決まりには触らない) |

足した設定 (`src/ai/config.py` / `settings_window.py` / `setting.json` の 3 か所):

| キー | 既定 |
|---|---|
| `ai.plan.cover_protect` | `false` |
| `ai.plan.dedupe.enabled` / `.min_sec` / `.eps_sec` / `.overlap_ratio` | `true` / `120` / `0.05` / `0.5` |
| `archive.keep_rules.warn_ratio` / `.warn_sec` | `0.25` / `300` |

試験は既存ファイルへ追記した (設計の表のファイル名は実在するものへ読み替え)。

| ファイル | 足した組 |
|---|---|
| `tests/test_ai_plan_validator.py` | `ProtectedRangeTest` を書き換え (既定は広げない / `_COVER` で従来どおり広がる / 同じ保護区間へ 2 シーンでも同一区間にならない) + `DedupeSceneTest` 7 件 |
| `tests/test_ai_runner.py` | 素材の使い回し 3 件 (prepare が 1 回 / 複製が `.media` にある / キャッシュ無しなら従来どおり) |
| `tests/test_archive_prepare.py` | `_protect_for_media` の素材外除去 2 件 |
| `tests/test_keep_rules_protect.py` | `WarnTest` 2 件 (大きい 1 本で WARNING / ふだんは出さない) |

### 8.6 既知の失敗 2 件 (この変更とは無関係)

* `test_ai_config.test_setting_json_matches_default_settings` — 生きた `setting.json`
  の値 (`ai.enabled = true` / `consent.accepted_version` / `max_output_tokens`) が
  既定と違うため。**キーの一覧は一致している** (今回足した 7 つを含む)
* `test_updater_verify.test_hash_mismatch_removes_file` — `%TEMP%` に
  今日 10:55 の `stretheus_update_*` (実際の更新の取得物) が残っており、
  試験が `%TEMP%` 全体を見るため落ちる

## 9. 実装順と影響範囲

1. **R1** `src/ai/plan_validator.py` (+ `ai/config.py` の既定に `cover_protect`)
2. **R2** `src/ai/plan_validator.py` (`_dedupe_scenes` 新設・subtitles/sounds の付け替え)
3. **R4** `src/archive/clip_writer.py` / `src/archive/keep_events.py` / `archive/config.py`
4. **R3** `src/pipeline/ai_runner.py` (`media_cache` を `run_ai` → `run_plan` → `clip_writer` へ)

**触らないもの**: `timeline/` / `modules/` / `export/` / `services/` / `gui/`。
`archive/pipeline.py` も触らない (保護区間の作り方は変えない)。

## 10. Q&A

* **Q1 R2 の「離れた同一シーン」の下限 (`dedupe_min_sec`) は 120 秒で良いか**
  → 設計の既定は 120 秒。「2 分以上の区間を丸ごと 2 回見せる構成は無い」という前提。
  短い山の使い回し (数秒〜十数秒) は残る
* **Q2 R4 の警告のしきい値 (素材の 25% / 300 秒) で良いか**
  → 今回の 34.9% / 711s は確実に引っかかる。緩すぎれば毎回鳴るので、
  1 本流して鳴り方を見てから決めたい
* **Q3 案 3 (繋いだ保護区間の上限) をいつ判断するか**
  → R4 の警告が何本で鳴るかを見てから。`irl` の配信が続くなら早めに相談したい
