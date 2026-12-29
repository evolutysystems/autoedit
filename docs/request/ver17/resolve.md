# ver17 resolve — 取得データの置き場 (archive_work) を設定画面から変える (設計)

要望: `docs/request/ver17/request.md`
作成: 2026-12-19 / 対象 v1.8.6 (main) / 調査対象: `src/` `tests/` `docs/`

**実装状況: 実装済み (2026-12-19)。** §13 の Q1〜Q5 は §14 のとおり決めて進めた。
画面デザイン (`docs/layout/settings_window.html`) にも反映済み。
現行仕様は `docs/design/design.md` §3.4・§6 を正とする。

---

## 0. 現状調査

### 0.1 何が起きているか

利用者は設定画面の一般タブ「作業フォルダ」に 500GB 空いている `D:/stretheus/work` を
指定しているが、VOD 取得は必ず `%LOCALAPPDATA%\Stretheus\archive_work` (C:) を見て
「空き容量が足りません」で止まる。**設定が効いていないのではなく、別のフォルダである。**

```
設定画面「作業フォルダ」      general.work_directory      → パイプラインの中間ファイルだけ
(画面に欄が無い)              archive.download.work_dir   → VOD 取得・断片キャッシュ・
                                                            チャット JSON・Twitch トークン
```

容量確認 (`twitch_source.py:370` の `disk.ensure_free(work_dir, …, label="VOD取得")`) が
測るのは後者であり、`general.min_free_space_gb` (既定 20 GB) を**C: に対して**要求する。

### 0.2 「作業フォルダ」は 2 つある (ver15 §0.3 の引き直し)

| 呼び名 | 設定キー | 既定 | 実体 | 設定画面 |
|---|---|---|---|---|
| 作業フォルダ (一時保存先) | `general.work_directory` | 空 | 空なら `%TEMP%`。中間ファイル (正規化後の音声・映像) (`pipeline_runner.py:281`) | **ある** (一般タブ) |
| 取得データの置き場 | `archive.download.work_dir` | `archive_work` | 相対指定は `work_base_dir()` = `%LOCALAPPDATA%\Stretheus` 基準 (`archive/config.py:156,171`) | **無い ← 本件** |
| プロジェクト保存先 | `timeline.project_dir` | 空 | 空なら `general.output_directory` → それも空なら**入力動画と同じ場所** (`project_io.py:59`) | ある (一般タブ / ver15 D1) |
| 動画出力先 | `general.output_directory` | インストーラが選ばせた値 | 空なら入力動画と同じ場所 | ある (一般タブ) |

ver15 §0.3 は「3 つは別物である」と説明して終わっている。本件は**その説明では済まない**
ことが分かった時点の続きであり、`archive.download.work_dir` へ UI を与える作業にあたる。

### 0.3 `work_dir` を読んでいる経路 (全部)

| 置かれるもの | 置き場 | 経路 |
|---|---|---|
| 取得した VOD `vod_<id>.mp4` (10〜25 GB) | `work_dir/` | `archive_tab.py:175` → `twitch_source.download_vod` (`:330`) |
| 取得中の断片 `.ts` | `work_dir/cache/<id>/<quality>/` | `twitch_source.py:343` (`--cache-dir`) |
| チャット `chat_<id>.json` | `work_dir/` | `twitch_source.download_chat` (`:772`) |
| Twitch トークン `twitch_token.json` | `work_dir/` | `config.twitch_token_path` (`:209`) |
| 区間取り直しの作業 `vod_range_<tag>/` | `work_dir/` | `vod_range.fetch_range` (`:226` で容量確認) |
| イントロカードの素 `<id>_intro.mp4` | `work_dir/` | `intro_source.py:145` |
| **アーカイブ用プロジェクト一式** (`*.timeline.json` / `*.media/` / `*_review.html` / `*.plan.json`) | `work_dir/` ※ | `project_io.default_project_path` のふしどころ |
| 編集画面の一時ファイル | `work_dir` を渡す | `archive_tab.py:994,1142` → `archive_result_window` / `archive_timeline_dialog` |

※ `timeline.project_dir` と `general.output_directory` が**どちらも空**のときだけ、
プロジェクトは取得した VOD の隣 (= `work_dir`) に落ちる (ver15 §0.3 と同じ経路)。
開発端末の `archive_work` に `vod_2958490918.ai_youtube_long.timeline.json` などが
並んでいるのはこのためで、**置き場を変えるなら一緒に移す対象になる**。

さらに `source_usage` (`config.py:217`) / `sweep_old_sources` (`:245`) /
`vod_retention.find_unneeded` (`:75`) / アーカイブタブの「取得データを削除」
(`archive_tab.py:656`) は、すべて `resolve_work_dir` の結果を見る。
つまり**置き場を変えると、これらの見る先も一斉に変わる**。

### 0.4 いま手編集で絶対パスにすると壊れるもの

設定ファイルを直接書き換えれば置き場は変えられるが、次の 3 つが黙って壊れる。
UI を足すだけでは不十分で、ここまで面倒を見る必要がある。

| 壊れるもの | 理由 |
|---|---|
| **Twitch のログインが外れる** | トークンは `work_dir/twitch_token.json`。引き継ぎ `_migrate_token` (`config.py:191`) は旧側を `legacy_work_dir` で探すが、`legacy_work_dir` は **`work_dir` が絶対のとき `""` を返す** (`:180-184`、「絶対指定の利用者は移行の対象外」)。よって新しい置き場にトークンが現れない |
| **旧データが見えなくなる** | 「取得データを削除」も `source_usage` も新しい置き場しか見ない。旧フォルダの 10〜25 GB は誰も数えず誰も消さない |
| **「編集の続き」から開けなくなる** | 履歴 `timeline.project.recent` / `recent_archive` は絶対パスで持つ。プロジェクトを一緒に移すと履歴が旧パスを指したままになり、一覧 (`scan_projects` の `os.path.isfile` 判定) から消える |

### 0.5 足がかりになる既存の仕組み

| 既存 | 使いどころ |
|---|---|
| `_make_dir_picker` / `_make_column_label` / `_make_note_label` / `_choose_directory` (`settings_window.py:3398,3330,3495`) | アーカイブタブへ足す行そのもの |
| `_update_work_dir_note` (`:3317`) | 「空き 〇〇 GB」の注記の書き方。同じ作法で取得物の使用量も出せる |
| `config.source_usage` (`:217`) | 「いまここに何 GB あるか」を測る既存関数 |
| `legacy_cache.find_reclaimable` / `reclaim` + `main_window._offer_legacy_cleanup` (`:1643`) | **無断で消さない・一度答えたら覚える**という既存の作法。移さなかった旧フォルダの回収もこれに乗せる |
| `utils/trash.send_to_trash` | 元を消すときは完全削除ではなくゴミ箱 (45 GB を `os.remove` で失った事故の教訓) |
| `project_io.forget_recent(settings, path, new_path)` (`:944`) | 履歴のパス張り替え。**引数に新パスを渡せる形が既にある** |
| `project_io._rewrite_media_paths` (`:836`) | 改名時に JSON 内の素材パスを張り替える処理。フォルダ移動でも同じことが要る |
| `media_recovery._by_relative_path` (`:121`) + 保存時の `path_rel` 併記 (`project_io.py:215`) | プロジェクトと `.media/` を**丸ごと**移せば、絶対パスが古くても開ける |
| `QProgressDialog` + `QThread` ワーカー (`archive_timeline_dialog.py:720` / `archive_tab.py:130` ほか) | 10〜25 GB のコピーを進捗付きで走らせる前例 |

---

## 1. 方針

* **D1. 既存キー `archive.download.work_dir` にそのまま UI を与える。**
  新しいキーを作って二重管理にしない。ver15 D1 (「ウィザードだけが書ける隠し設定を
  増やさない」) と同じ考えで、**手編集でしか触れない設定を無くす**のが本件の目的である。
* **D2. 既定値と既定の場所は変えない。** 欄が空のときは `archive_work` (相対) として
  保存し、`%LOCALAPPDATA%\Stretheus\archive_work` のまま動く。更新した既存利用者の
  置き場が勝手に動かないことを最優先する。
* **D3. 置き場を変えたら、中身をどうするかを必ず尋ねる。**
  「移す / 移さない / やめる」の 3 択。無断で移さない・無断で消さない
  (`_offer_legacy_cleanup` と同じ作法)。
* **D4. 移動は取り消せる形で行う。** 同一ドライブなら `os.replace` で一瞬、
  別ドライブならコピー → 照合 → 元をゴミ箱。**元を先に消さない。**
* **D5. 移したら履歴とプロジェクト内のパスも張り替える。** 移動の完了条件に含める
  (開けなくなったら移動は失敗と同じである)。
* **D6. 容量不足の案内文を、実際に直せる欄の名前に直す。** これが本件の発端である。

---

## 2. `setting.json` の定義

### 2.1 既存キー (意味を明確化するだけ / 値は変えない)

| キー | 既定 | 意味 |
|---|---|---|
| `archive.download.work_dir` | `"archive_work"` | 取得データの置き場。**相対なら `%LOCALAPPDATA%\Stretheus` 基準**、絶対ならそのまま (`config.resolve_work_dir`) |

### 2.2 新規キー

| キー | 既定 | 意味 |
|---|---|---|
| `archive.download.work_dir_previous` | `""` | **直前の置き場** (絶対パス)。中身を移さずに置き場だけ変えたときに、旧フォルダを見失わないために覚える。回収できた / 利用者が「残す」と決めたら空に戻す |

`_fill_archive_nested_defaults` (`settings_window.py:1783` から呼ばれる補完) に
`download` の新規キーが乗るため、既存 `setting.json` でも次回起動で補完される
(入れ子のセクションは浅いマージでは埋まらないため、ここを通す必要がある)。

### 2.3 欄の値 ↔ 保存値の対応 (正規化)

欄には**解決後の絶対パス**を出す (利用者に `archive_work` という相対値を見せても
どこを指すのか分からない)。保存の向きは次のとおり。

| 欄 | 保存される `work_dir` |
|---|---|
| 空 | `"archive_work"` (既定へ戻す) |
| 既定の解決先と同じ絶対パス | `"archive_work"` (相対へ畳む。更新で `%LOCALAPPDATA%` が変わっても追従させるため) |
| それ以外の絶対パス | その絶対パスをそのまま |
| 相対パス | **受け付けない** (検証で弾く。§4.2) |

---

## 3. 画面 (設定画面 アーカイブタブ)

### 3.1 足す行

`_build_archive_tab` (`settings_window.py:3121`) の「取得データ」節、
`archive_keep_vod_check` (`:3162`) の**直前**へ 2 行を足す。
「元動画 (VOD) を残す」と同じ節に置くのは、どちらも「取得データの扱い」だからである。

```
取得データ
  （説明）取得した配信 (VOD)・チャット・Twitch のログイン情報を置く場所です。
          1 本 10〜25 GB になるため、空きの大きいドライブを指定できます。
  置き場   [ D:\stretheus\archive_work            ] [参照…]
           C:\Users\…\AppData\Local\Stretheus\archive_work （空き 6.3 GB / 取得物 9.5 GB）
  取得データ ☑ 元動画 (VOD) を残す
```

* 入力欄: `self.archive_work_dir_edit` (`_make_dir_picker` で参照ボタン付き)
* 置換え前の注記: `self.archive_work_dir_note` (`_make_note_label`)
  * `textChanged` で `_update_archive_work_dir_note()` を呼び、
    **いま有効な置き場・空き容量・そこに在る取得物の量**を出す
    (`disk.free_bytes` + `config.source_usage`。`_update_work_dir_note` と同じ作法)。
  * 空欄のときは既定の場所を薄字で出す (`setPlaceholderText`)。
* `source_usage` は `os.listdir` を伴うため、**欄を打つたびには測らない**
  (タブを開いたときと、参照ボタンで選んだときだけ)。打鍵のたびに測ると
  ネットワークドライブで画面が固まる。

### 3.2 コーチマークのアンカー

`tutorial_registry.register_targets` (`settings_window.py:2421`) へ
`"settings.archive.work_dir": self.archive_work_dir_edit` を足す。
C3 (設定画面の章) に段を増やすかどうかは §13 Q4。

### 3.3 読み込み・収集

| 場所 | 変更 |
|---|---|
| `_load_settings` (`:3658` 付近) | `archive.download.work_dir` を解決して欄へ入れる (相対なら絶対へ直して表示) |
| `_collect_settings` (`:3911` 付近) | `download["work_dir"]` を §2.3 の正規化で書く。`keep_vod` と同じ `download` 辞書に乗せる |

---

## 4. 置き場を変えたときの流れ

### 4.1 手順

保存ボタンで `_collect_settings` の前に割り込む (`_on_save` の中)。
**設定を書くのは移動が終わってから**である (途中で落ちても設定とデータがずれない)。

```
① 欄の値を検証する                     → 駄目なら知らせて保存を中止 (§4.2)
② 解決後の置き場が今と同じ             → 何もしない (従来どおり保存)
③ 旧フォルダに中身があるか測る         → 空なら尋ねずに切り替えるだけ
④ 「移しますか?」を尋ねる (3 択)        → やめる = 保存そのものを中止
⑤ 移す     : 進捗付きで移動 (§4.3) → 履歴とプロジェクトを張り替え (§4.4)
   移さない : work_dir_previous へ旧パスを覚え、legacy_cache_checked を false へ戻す (§4.5)
⑥ setting.json を保存する
```

### 4.2 検証 (`archive/work_dir_move.py` の純ロジック側に置く)

| 条件 | 文言の向き |
|---|---|
| 相対パスが入力された | 絶対パスで指定してください |
| 作れない / 書けない場所 | その場所にはフォルダを作れません (`_looks_writable` と同じ判定) |
| 新旧が同じ (大文字小文字・区切り・`normcase` で比較) | 変更なしとして扱う (尋ねない) |
| **新が旧の配下 / 旧が新の配下** | 入れ子の指定はできません (移動が自分自身を飲み込む) |
| 移動に必要な空きが無い (旧フォルダの合計サイズ > 新側の空き) | 不足量を具体的に出して中止 |
| `MAX_PATH` を超える | ゴミ箱へ送れないため移動後の後始末ができない (`trash._reject_reason` と同じ制限) |

### 4.3 中身の移し方

**フォルダの中身を丸ごと移す。選り分けない。**
プロジェクト・`.media/`・`_review.pdf`・`.plan.json` は互いに名前で結び付いており、
一部だけ移すと対応が崩れるためである。

| 相手 | やり方 |
|---|---|
| 同一ドライブ | `os.replace` (瞬時・原子的) |
| 別ドライブ | ① 新側へコピー (`shutil.copy2`) → ② **サイズを照合** → ③ 元をゴミ箱へ (`trash.send_to_trash`) |

* **元を先に消さない。** 照合できたものだけを消す。
* `cache/` (取得途中の `.ts`) は移さず**ゴミ箱へ送る**。取り直せるうえ、
  48 GB 級になりうる (`src/archive/legacy_cache.py` 冒頭の実測)。これだけは例外として扱う。
* GUI 側は `QProgressDialog` + `QThread` ワーカー。キャンセルしたら
  **新側に書いた分を消して元を残す** (巻き戻し)。
* ゴミ箱を使えない環境 (`trash.is_available()` が偽) では、
  コピーしたうえで**元は消さずに残す**。黙って完全削除はしない。
  そのときは「元のフォルダが残っています」と知らせる。

### 4.4 プロジェクトと履歴の張り替え (移動の完了条件)

| 対象 | 処理 |
|---|---|
| 履歴 `timeline.project.recent` / `recent_archive` | 旧フォルダ配下のパスを新パスへ。既存の `project_io.forget_recent(settings, old, new_path=new)` をそのまま使う |
| `timeline.project.library.extra_dirs` | 旧フォルダそのものが入っていたら新パスへ |
| プロジェクト JSON 内の素材パス (`media_pool[].path` / `source.media_path`) | `project_io._rewrite_media_paths` と同じ張り替えを、移した `*.timeline.json` すべてに行う。公開関数 (`rewrite_media_root(project_path, old_dir, new_dir)`) として切り出して共用する |

`path_rel` が併記されているため**張り替えに失敗しても開ける**
(`media_recovery._by_relative_path` が拾う)。ただし「素材が見つかりません」の経路を
通るぶん遅くなるので、張り替えは行う。張り替えの失敗は WARNING に留め、移動自体は成功とする。

### 4.5 「移さない」と答えたとき

* `archive.download.work_dir_previous` に旧フォルダの絶対パスを覚える。
* `archive.download.legacy_cache_checked` を **false へ戻す**。
  次回起動の `_offer_legacy_cleanup` (`main_window.py:1643`) が
  「以前の保存先に残った配信データ 〇〇 GB をゴミ箱へ送りますか?」と尋ねる。
* そのために `legacy_cache.find_reclaimable` の探索先へ
  `work_dir_previous` を足す (いまは `legacy_work_dir` = インストール先配下だけ)。
* 利用者が「いいえ」と答えたら `work_dir_previous` を空に戻す
  (= 残すと決めた。二度と尋ねない)。

### 4.6 実行中は変えない

取得・採点の最中に足元を変えると、書いている途中のファイルが行方不明になる。
設定画面は実行中かどうかを自分では知らないため、呼び出し側 (`MainWindow`) から
受け取る必要がある (§13 Q1)。

---

## 5. 容量不足の文言 (発端の是正)

`disk.shortage_message` (`utils/disk.py`) は今こう言う。

> 不要なファイルを削除するか、設定画面で**作業フォルダ**を別のドライブへ変更してください。

VOD 取得で出たときは**その欄では直らない**。`ensure_free` は既に `label`
(`"VOD取得"` / `"区間取得"` / `"作業フォルダ"` / `"出力先"`) を受けているので、
**どの欄を直せばよいかを文言へ入れる**。

| label | 案内する欄 |
|---|---|
| `VOD取得` / `区間取得` | 設定画面「アーカイブ」タブの**「取得データの置き場」** |
| `作業フォルダ` | 設定画面「一般」タブの**「作業フォルダ」** |
| `出力先` | 設定画面「一般」タブの**「出力ディレクトリ」** |

実装は `shortage_message(path, free, required, hint="")` の引数を 1 つ増やし、
`ensure_free` が label から hint を引いて渡す形にする
(label → hint の対応表は `disk.py` に持つ。ハードコードの分散を避ける)。

---

## 6. トークンと旧フォルダの引き継ぎ

`legacy_work_dir` (`config.py:180`) は「`work_dir` が絶対なら移行対象外」として
`""` を返す。この判断は「絶対指定 = 自分で決めている上級者」という前提だったが、
**設定画面から変えられるようになると全員が絶対指定になる**ため前提が崩れる。

| 関数 | 変更 |
|---|---|
| `legacy_work_dir(settings)` | 絶対指定でも**インストール先配下の `archive_work`** を返す (この実行中のアプリ自身の場所として常に解決できる)。旧版の置き土産の回収という役目は変わらない |
| `_migrate_token(new_work_dir, settings)` | 探す順を ① `work_dir_previous` → ② `legacy_work_dir` とする。**置き場を変えてもログアウトしない**ことがここの目的である |

トークンは「移さない」を選んでも**これだけは引き継ぐ** (小さく、無いと利用者が困る。
`_migrate_token` の既存コメントと同じ理由)。

---

## 7. 既存実装への影響

| 既存 | 影響 |
|---|---|
| `config.resolve_work_dir` | **変更なし**。絶対指定を既に扱える |
| `twitch_source.download_vod` / `download_chat` / `vod_range.fetch_range` / `intro_source` | **変更なし** (渡される `work_dir` が変わるだけ) |
| `source_usage` / `sweep_old_sources` / `vod_retention` / 「取得データを削除」 | **変更なし**。見る先が新しい置き場になる |
| `project_io.default_project_path` | **変更なし**。`project_dir` も `output_directory` も空の利用者は、新しい置き場の隣にプロジェクトが落ちるようになる |
| 開いている編集画面 | `work_dir` を構築時に受け取っている (`archive_tab.py:994,1142`)。**変更は次の実行から有効**。開いている画面は旧値のまま動かす (途中で差し替えない) |
| チュートリアル W3 (`wizard.py:309`) | 「`%LOCALAPPDATA%\Stretheus\archive_work` に置かれます」という**固定文**になっている。設定で変えられる旨へ書き換える (i18n の対訳も) |
| ver15 resolve §0.3 の表 | 「設定画面: 無い」が偽になる。履歴文書のため**追記はせず**、現行文書 (`design.md`) 側を正とする |

---

## 8. 文言 (i18n)

`src/i18n/catalog_en.py` へ対訳を足す。新規はおおむね次の 12 文言。

| 日本語 | 用途 |
|---|---|
| 取得データの置き場 | 欄の見出し |
| 取得した配信 (VOD)・チャット・Twitch のログイン情報を置く場所です。… | 説明 |
| (空欄 = %LOCALAPPDATA%\\Stretheus\\archive_work) | プレースホルダ |
| {path}（空き {free} / 取得物 {used}） | 注記 |
| 絶対パスで指定してください。 | 検証 |
| 入れ子になった場所は指定できません。 | 検証 |
| 取得データの置き場を変えます。\n今ある {size} のデータを新しい場所へ移しますか? | 確認 (3 択) |
| 移す / 移さない / やめる | ボタン |
| 取得データを移しています… | 進捗 |
| 移動を取り消したため、元の場所に残しました。 | キャンセル |
| 元のフォルダが残っています: {path} | ゴミ箱が使えないとき |
| 不要なファイルを削除するか、設定画面「{tab}」タブの「{field}」を別のドライブへ変更してください。 | §5 |

---

## 9. ログ

* 置き場の変更: `INFO` で**旧 → 新のパスを出す** (`disk` が既に実パスを出しており、
  障害切り分けにはパスが要る。ウィザードの「指定/空」方式はここでは採らない)。
* 移動の結果: 件数・バイト数・所要時間を `INFO`。
  失敗したファイルは `WARNING` で 1 件ずつ (理由付き)。
* 張り替え: 履歴 n 件・プロジェクト n 件を `INFO`。失敗は `WARNING` (止めない)。

---

## 10. テスト

### 10.1 unittest

| ファイル | 観点 |
|---|---|
| `tests/test_archive_work_dir.py` (新規) | §2.3 の正規化 (空 / 既定と同じ / 別の絶対 / 相対) / §4.2 の検証 (入れ子・同一・空き不足) / 同一ドライブと別ドライブの移動 (`tmp_path` 2 つ) / コピー失敗時に元が残ること / `cache/` を移さないこと |
| `tests/test_archive_work_dir_rewrite.py` (新規) | 移動後に履歴 (`recent` / `recent_archive` / `extra_dirs`) と JSON 内の素材パスが張り替わること / 張り替えに失敗しても `path_rel` で開けること |
| `tests/test_legacy_cache.py` (既存へ追記) | `work_dir_previous` が探索先に入ること / 「いいえ」で空に戻ること |
| `tests/test_disk_space.py` (既存へ追記) | label ごとに案内する欄が変わること (§5) |
| `tests/test_settings_migration.py` (既存へ追記) | `work_dir_previous` が既存 `setting.json` へ補完されること |

### 10.2 手動チェック (`docs/design/test_matrix.md` へ追記)

1. 既定のまま更新した利用者の置き場が動かないこと。
2. D: のフォルダを指定 → 「移す」→ VOD・プロジェクト・`.media/` が移り、
   **Twitch のログインが外れない**こと。
3. 移動後に「編集の続き」から同じプロジェクトを開けること (素材が見つかること)。
4. 「移さない」→ 次回起動で旧フォルダの回収を尋ねられること。
5. 移動中にキャンセル → 元が無傷で残り、設定も元のままであること。
6. C: が足りない状態で VOD 取得 → 文言が「アーカイブ」タブの欄を案内すること。
7. ネットワークドライブ・存在しないドライブ指定で固まらないこと。

---

## 11. 現行文書への反映 (実装後)

| 文書 | 直すところ |
|---|---|
| `docs/design/design.md` | 設定一覧の `archive.download` (`work_dir` の意味 + `work_dir_previous`)、容量確認の節 |
| `docs/design/design.html` | 同じ設定一覧 |
| `docs/design/test_matrix.md` | §10.2 の 7 項目 |
| `docs/howto/howtouse.md` | 「取得データの置き場」の変え方と、移動の案内 |
| `docs/layout/settings_window.html` | アーカイブタブに行が増えた図 |
| `docs/README.md` | ver17 を履歴一覧へ追加 |

---

## 12. 作業の順番 (実装の指示が出たあと)

| 手順 | 中身 |
|---|---|
| S1 | `setting.json` の新規キー (`work_dir_previous`) と補完・テスト |
| S2 | `src/archive/work_dir_move.py` (Qt 非依存): 検証・移動計画・移動・張り替え。unittest はここで完結させる |
| S3 | 設定画面の行 (§3) と注記・アンカー |
| S4 | 保存時の割り込み (§4.1) と確認ダイアログ・進捗ダイアログ |
| S5 | `legacy_cache` / `_migrate_token` / `legacy_work_dir` の手当て (§4.5・§6) |
| S6 | 容量不足の文言 (§5) と対訳 |
| S7 | 現行文書への反映 (§11) |

S2 までで「移せること」をテストで確かめてから画面に繋ぐ。
10〜25 GB を扱う処理なので、GUI から試す前に純ロジックを固める。

---

## 13. 確認したいこと (推測で実装しないための質問)

* **Q1. 実行中の変更をどう止めるか。** 設定画面は実行中かを知らない。
  `MainWindow` から「実行中フラグ」を渡す形にしてよいか
  (渡せないなら「変更は次の実行から有効」の注記だけにして、欄は常に触れる形にする)。
* **Q2. 移動の既定の答えはどちらか。** 10〜25 GB のコピーは数分かかる。
  確認ダイアログの既定ボタンを「移す」にするか「移さない」にするか。
* **Q3. プロジェクトも一緒に移してよいか。** `project_dir` が空の環境では
  プロジェクトが取得データと同じフォルダに積もっている。丸ごと移す前提で設計したが、
  「プロジェクトはこの機会に `project_dir` へ分けたい」なら設計を変える
  (そのほうが本来の姿ではある)。
* **Q4. チュートリアル C3 (設定画面の章) に段を足すか。** 足すと 7 段 → 8 段になる。
* **Q5. 既定の置き場そのものを変えるか。** 本設計は既定を
  `%LOCALAPPDATA%\Stretheus\archive_work` のまま据え置いた。
  「初回ウィザード W3 で取得データの置き場も決めさせる」案もあるが、
  ver15 の決定 (W3 は 3 つだけ) を覆すことになるため本書では採っていない。

---

## 14. §13 の答え (実装時の決定 / 2026-12-19)

| 問い | 決定 | 理由 |
|---|---|---|
| Q1 実行中の変更 | `MainWindow` から `is_busy` (呼び出し可能オブジェクト) を渡す形にした。実行中に置き場を変えて保存すると、理由を出して**保存ごと中止**する | メイン画面は既に `_running_tabs` を持ち、実行中は設定ボタン自体を無効にしている。開いたまま実行を始めた場合だけが穴で、そこを塞ぐのに新しい状態は要らなかった。渡されないとき (単独起動・テスト) は「走っていない」とみなす |
| Q2 確認ダイアログの既定 | **「移す」** | 置き場を変える動機は「取得データを空きのあるドライブへ置くこと」であり、移さないと新旧 2 箇所に散らばる。コピー中は「中止」でき、中止すれば巻き戻るため、取り返しのつかない既定ではない |
| Q3 プロジェクトも一緒に移すか | **丸ごと移す** (設計のまま) | `*.timeline.json` / `*.media/` / `*_review` / `*.plan.json` は名前で結び付いており、一部だけ移すと対応が崩れる。`project_dir` へ分ける案は「置き場を変える」操作に混ぜると説明がつかないため採らなかった (分けたい利用者は一般タブの「プロジェクト保存先」で分けられる) |
| Q4 チュートリアル C3 に段を足すか | **足さない** (7 段のまま)。コーチマークのアンカー `settings.archive.work_dir` だけ登録した | ver15 の章は「初めて使う人に決めごとを伝える」ためのもので、置き場の変更はそこに入らない。欄の意味は画面の説明文と注記で足りる |
| Q5 既定の置き場 | **据え置き** (設計のまま) | 更新した既存利用者の置き場が勝手に動かないことを最優先した (D2) |

### 14.1 設計からの差分 (実装で足したもの)

| 箇所 | 差分 |
|---|---|
| `utils/trash.reject_reason_for_length` | **まだ無いパス**の長さだけを見る判定を切り出した (§4.2 の `MAX_PATH` 検証は、移す前に新しい置き場を測る必要があるため) |
| `archive/config.source_usage_in(work_dir)` | 副作用の無い計測を切り出した。`source_usage` は `resolve_work_dir` 経由でフォルダを作ってしまうため、**まだ有効でない置き場**を測れない (§3.1 の注記で使う) |
| `timeline/project_io.rewrite_media_root` | `_rewrite_media_paths` の公開版 (§4.4 の予定どおり)。張り替えたかどうかを返すようにして、件数を数えられるようにした |
| `archive/legacy_cache.find_reclaimable` | 現行の置き場と同じものは挙げない明示の判定を足した (§6 で `legacy_work_dir` が常にパスを返すようになったため) |
| §4.2 の空き容量の検証 | **別ドライブへコピーするときだけ**測ることにした。同一ドライブ内は `os.replace` で済み余分な空きは要らないため、measure すると「C: が手狭だから C: 内の広い場所へ移す」操作を自分で塞いでしまう |
| 移動の単位 | フォルダごとの `os.replace` ではなく**ファイル単位**にした。新しい置き場が既に在る / 空でない場合にも同じ道で通せ、進捗と巻き戻しも細かく効く (同一ドライブならファイル単位でも `os.replace` のままで瞬時) |

---

## 15. 追補: 初回ウィザード W3 にも欄を置く (2026-12-29)

§13 Q5 / §14 で「W3 は 3 つのまま」と決めたが、**その決定を覆す**。利用者からの指摘:

> 大事なのは取得データの置き場です。ここがネック。ここも設定できるようにしてください。

### 15.1 なぜ覆すか

ウィザードで保存先を 3 つとも D: に決めたのに、**いちばん大きい取得データ
(1 本 10〜25 GB) だけが C: のまま**で、取得のたびに「空き容量が足りません」で
止まっていた。W3 の注記は「置き場は設定画面で変えられます」と書いてあったが、
決めごとを尋ねる画面で**そこだけ尋ねない**のは筋が通らない。
ver15 の「W3 は 3 つだけ」は、置き場が画面から変えられなかった時代の決定である。

### 15.2 置いたもの

| 事項 | 決定 |
|---|---|
| 欄 | 4 つめの行として「取得データの置き場」。参照ボタンつき |
| 初期値 | **いまの置き場を絶対パスで見せる** (他の 3 つのような空欄表示にしない)。空欄だと「C: に 25 GB 置かれる」ことに気づけないため |
| 注記 | 置き場の空き容量を 1 行。入力が壊れていればその理由 |
| 中身の移動 | **しない**。10〜25 GB の移動は、途中で閉じられる画面でやることではない。旧フォルダに中身があれば `work_dir_previous` に覚えて、次回起動の回収の問い合わせに載せる (`legacy_cache_checked` も false へ戻す) |
| 移さない旨 | 旧フォルダに中身があるときだけ注記に出す (「いまの置き場に {size} あります。ここでは移しません」) |
| ログイン | `work_dir_move.copy_token` で引き継ぐ。置き場を変えた瞬間にログアウトさせない |
| 壊れた入力 | 知らせるだけで**書かない**。ウィザードは進行を止めない (ver15 §6.3) |
| 書き込み | `settings_window.save_directory_settings` に `archive_work_dir` / `archive_work_dir_previous` / `legacy_cache_checked` を足した。ウィザードだけが書ける隠し設定は作らない (D1) |

### 15.3 変更したファイル

| ファイル | 変更 |
|---|---|
| `src/gui/tutorial/wizard.py` | W3 に `archive_row` を追加。`_archive_note` / `_archive_work_dir_change` を新設し、`_save_paths` から書く |
| `src/settings/settings_window.py` | `save_directory_settings` に archive 節の 3 キーを追加 |
| `src/i18n/catalog_en.py` | 新文言 4 件の対訳 |
| `docs/layout/tutorial_wizard.html` | W3 の図と説明を 4 行に |
| `tests/test_tutorial_wizard.py` | 既存 2 件を新しい呼び方へ。新規 5 件 (初期値 / 保存 / 旧フォルダの記憶 / ログイン引き継ぎ / 壊れた入力) |

### 15.4 確認

* `python -m unittest discover -s tests` → 2769 件中 失敗 1
  (失敗は既知の環境依存 `test_updater_verify`。実 `%TEMP%` の `stretheus_update_*`
  残骸を数える作りで、この変更とは無関係)
* offscreen で W3 を描画し、4 行 + 空き 2 行が収まることを確認した
