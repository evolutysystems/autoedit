# ver15 resolve — 初回起動チュートリアル (設計)

要望: `docs/request/ver15/request.md`
作成: 2026-12-02 / 対象 v1.8.6 (main) / 調査対象: `src/` `tests/` `docs/`

**実装状況 (2026-12-09)**: 利用者の指示により **S1 〜 S9 (全部) を実装した** (§15)。

| 済 | 中身 |
|---|---|
| S1 | `setting.json` の `tutorial` 節 (§8) / 入れ子キーの補完 `_fill_tutorial_nested_defaults` (§2.3) / 保存の出口の守り `_keep_tutorial_state_from_file` + `save_tutorial_state` (§2.4 D3) / `src/gui/tutorial/state.py` (進行状態の純ロジック) / `tests/test_tutorial_state.py` (28 件) |
| S2 | `src/gui/tutorial/registry.py` (部品の名前表) と、メイン画面・クリップ用タブ・アーカイブ用タブ・設定画面・Timeline 編集画面・切り抜き編集画面の `register_targets` (§3.1)。あわせて Timeline のズーム 3 ボタンと設定画面の「フォント追加」を属性にした (名前で指せるようにするため) |
| S3 | `src/gui/tutorial/overlay.py` — コーチマーク本体 (`TutorialOverlay` = 暗転・穴・吹き出し / `CoachRunner` = 段送り・追従・スキップ・中断)。`tests/test_tutorial_overlay.py` (13 件) |
| S4 | `src/gui/tutorial/chapters.py` — 章と段の定義 (Qt 非依存)。**C1 (クリップ用の使い方) の 5 段のみ**。`tests/test_tutorial_chapters.py` (12 件) と `src/i18n/catalog_en.py` の対訳 15 文言 |
| S5 | `src/gui/tutorial/wizard.py` — 初回ウィザード W1〜W4 (§6)。`main_window._main()` の `start_if_first_run` / 章を続けて出す `overlay.start_sequence` / 設定画面の一般タブへ**プロジェクト保存先**の欄 (D1) と `save_directory_settings` (§6.3)。`tests/test_tutorial_wizard.py` (17 件) と対訳 36 文言 |
| S6 | `src/gui/tutorial/settings_tab.py` — 設定画面の「チュートリアル」タブ (§7)。章の一覧と「もう一度」「取り消す」/「最初からやり直す」/ ウィザードを開く。`tests/test_tutorial_settings_tab.py` (12 件) と対訳 14 文言 |
| S7 | `chapters.py` へ **C2 アーカイブ (8 段)** と **C3 設定画面 (7 段)** を追加 (§4.2)。窓をまたぐ章のために「これから開く画面を待つ」仕掛け (`Step.wait` / `target_wait_ms`) と、タブ番号を実行時に決める仕掛け (関数の `tab_index`) を足した。テスト 5 件追加と対訳 34 文言 |
| S8 | `chapters.py` へ **C4 Timeline 編集 (14 段)** と **C5 切り抜き編集 (5 段)** を追加 (§4.2) し、両画面の `showEvent` から予約を取り出す (`run_pending` / §4.3)。画面ごとの章は `_tutorial_chapter()` フックで分ける。吹き出しが穴に重なる不具合も直した (§5.1)。`tests/test_tutorial_deferred.py` (6 件) と対訳 41 文言 |
| S9 | 現行文書への反映 (§16): `docs/design/design.md` へ **§11「初回チュートリアル」**、`design.html` の設定一覧、`test_matrix.md` へ手動チェック 10 項目、`docs/howto/howtouse.md` へ **3 章「はじめてのチュートリアル」**、`docs/README.md` と `docs/layout/` の「未実装」表記の更新 |

**ここでアプリの挙動が変わる。**

* **まだ見ていない人が起動するとウィザードが出る** (`_offer_legacy_cleanup` の隣)。
  更新で入った既存利用者にも、更新後の初回起動で一度だけ出る
  (2026-12-14 に Q3 を変更 / §11)。最後まで見ると C1 (クリップ用) の案内へ続く。
* **設定画面に「チュートリアル」タブが増えた** (アカウントの次)。初回でなくても
  ここから章を出せる。`tutorial.enabled` が false ならタブごと出ない。
* **初回は C1 → C2 → C3 まで続けて出る** (Q4 / S7 で C2・C3 が入った)。
* **Timeline 編集画面と切り抜き編集画面を初めて開くと、予約していた C4 / C5 が出る**
  (S8)。出るのは最初の 1 回だけで、2 度目からは静かに開く。
  長い処理の直後に開く画面なので、`showEvent` のシングルショットで呼び、
  先読みや初回描画に割り込まない。

S3 / S4 の通し確認は、本物の `MainWindow` をオフスクリーンで起こして C1 を 5 段とも
走らせ、段ごとの穴・吹き出しの位置と画像を目視した (穴は対象 + 余白、吹き出しは
下 → 上の順で収まった)。S5 は W1〜W4 を日本語と English で描かせて目視した
(保存先の候補・空き容量の行・「はじめる」への変化を確認)。

見た目は `docs/layout/tutorial_wizard.html` / `tutorial_coach.html` と、
`settings_window.html` のチュートリアルタブに起こした (§13)。

> **S5 以降 (ウィザード・設定タブ・C2〜C5) は未着手である。**

---

## 0. 現状調査

### 0.1 いま何が無いか

* `src/` に初回起動の判定・チュートリアル・案内の仕組みは**1 つも無い**
  (`first_run` / `onboard` / `tutorial` に該当する実装が存在しない)。
* 利用者向けの説明は**文書としては揃っている** (`docs/howto/howtouse.md`,
  `docs/howto/timeline_features.md`)。アプリの中からは読めない。
* アプリ内の案内は 2 つだけ。
  | 既存 | 中身 |
  |---|---|
  | Timeline 編集画面の「？」ボタン (`src/gui/timeline/help_dialog.py` / ver9 resolve19) | 説明**画像** (`src/t1.jpg` `t2.jpg`) を縦に並べて見せるビューア。設定 `timeline.help` |
  | ボタンのツールチップ | 「実行」「採点開始」など |
* つまり**初めて起動した利用者が最初に見る画面には、何の案内も無い**。
  メイン画面はタブ 2 つ + D&D 領域 + 丸い実行ボタンだけで、
  何を落とせばいいか・どちらのタブを使うのかは画面から分からない。

### 0.2 足がかりになる既存の仕組み

| 仕組み | 場所 | チュートリアルでの使い道 |
|---|---|---|
| 起動直後に 1 度だけ尋ねる前例 | `main_window._main()` → `_offer_legacy_cleanup(settings, window)` (画面を出してから呼ぶ) | 初回ウィザードの起動点をここへ足す |
| 設定の読み書き | `settings_window.load_settings()` / `save_settings()` | 進行状態の保存先 |
| 不足キーの自動補完と永続化 | `_merge_with_defaults()` + `_has_new_keys()` → 初回読み込みで `save_settings` | `tutorial` 節は更新後の初回起動で勝手に書かれる |
| 入れ子キーの補完 | `_fill_timeline_nested_defaults()` (`_normalize_legacy_values` から呼ばれる) | `tutorial` も**入れ子**を持つため同じ処置が要る (§2.3) |
| 言語切替 | `i18n.tr()` / `i18n.subscribe()` / `src/i18n/catalog_en.py` | 文言はすべて `tr()` 経由 |
| テーマ | `theme.mark_panel()` `mark_title()` `mark_note()` `mark_primary()` `install_window_background()` | ウィザード・吹き出しの見た目 |
| ログ送信 | `telemetry.event(name)` | 章ごとの到達・スキップの記録 |
| ログイン | `points_indicator.LoginWorker(auth, provider=...)` / `StretheusAuth.login(provider="twitch"|"google")` / `billing.google_available()` | ウィザードのログイン段 (§6.2) |

### 0.3 利用者の疑問への回答 — 「一時保存先」と `archive_work` と「プロジェクト保存先」

**3 つは別物である。**現状は次のとおり。

| 呼び名 | 設定キー | 既定 | 実体 | 設定画面 |
|---|---|---|---|---|
| **一時保存先 (作業フォルダ)** | `general.work_directory` | 空 | 空のときは **Windows の `%TEMP%`**。中間ファイル (正規化後の音声・映像) を置く。作れない指定なら `%TEMP%` へ倒す (`pipeline_runner._work_directory`) | **ある** (一般タブ「作業フォルダ」) |
| **VOD 取得物の置き場** | `archive.download.work_dir` | `archive_work` | 相対指定は `%LOCALAPPDATA%\Stretheus` 基準 → **`%LOCALAPPDATA%\Stretheus\archive_work`** (`archive/config.py: resolve_work_dir` / `work_base_dir`)。取得した VOD (1 本 10〜25 GB)・チャット JSON・Twitch トークンが入る | **無い** (アーカイブタブには「取得データを削除」だけ) |
| **プロジェクト保存先** | `timeline.project_dir` | 空 | 空なら `general.output_directory` → それも空なら**入力動画と同じ場所** (`timeline/project_io.py: default_project_path`) | **無い** (キーだけ存在する) |
| 動画出力先 | `general.output_directory` | インストーラが選ばせた値 (更新インストールでは引き継ぎ) | 空なら入力動画と同じ場所 | **ある** (一般タブ「出力ディレクトリ」) |

**よって「一時保存先は指定できる」が答えであり、`archive_work` はプロジェクト保存先ではない。**

いま `archive_work` の中にプロジェクト (`vod_*.timeline.json`) が並んでいるのは、次の経路の結果である。

```
timeline.project_dir = ""            ← 空
general.output_directory = ""        ← 空 (この環境では未設定)
        ↓ default_project_path のふしどころ
入力動画と同じ場所 = 取得した VOD の隣 = %LOCALAPPDATA%\Stretheus\archive_work
```

ここが**チュートリアルで保存先を決めさせる理由**そのものである。放っておくと

* プロジェクトが VOD と同じフォルダに積もる (取得データの削除と見分けが付きにくい)、
* `timeline.project.library.extra_dirs` の既定が「`project_dir` / `output_directory` のみ」のため
  **「続きから」の一覧の走査先が 1 つも無い**状態になり、履歴から外れたプロジェクトが見えなくなる
  (`project_io.py:921` が指摘している状態)、

という不都合が起きる。

**設計上の決定 (D1)**: `timeline.project_dir` を**設定画面の一般タブへ欄として出す**
(いまはキーだけで UI が無い)。チュートリアルはその欄と同じ値を書く。
ウィザードだけが書ける隠し設定を増やさない。

---

## 1. 方針

### 1.1 3 つの層に分ける

```
① 初回ウィザード (別ウィンドウ・順送り)        ← ログイン / 保存先 / 2 つの用途
        ↓ 終わったら閉じて、本物のメイン画面へ
② コーチマーク (本物の画面を暗転 + 穴 + 吹き出し) ← 使い方 (クリップ / アーカイブ / 設定 / Timeline)
        ↓ いつでも
③ 設定画面の「チュートリアル」タブ               ← 章ごとの再実行・やり直し・自動表示の ON/OFF
```

* ① は**決めごと**(ログインするか、どこへ保存するか) を扱う。入力が要るためウィザードが向く。
* ② は**使い方**を扱う。説明したい対象が実際の画面の部品であるため、
  本物の画面へ当てる (§1.2)。
* ③ は要望「設定画面に配置するチュートリアル画面から再度チュートリアルを行える」に対応する。

### 1.2 なぜ「本物の画面にコーチマークを当てる」のか (D2)

Timeline 編集画面を「ゲームのように実際に触らせる」案も考えたが、**採らない**。

| 案 | 却下の理由 |
|---|---|
| サンプル動画を同梱してチュートリアル専用の編集を体験させる | 同梱物が増える (インストーラは本体を都度ダウンロードする作り)。サンプルでも**無音カット + 文字起こしが走る**ため数分待たせる。書き出しまでやらせると**ポイントを消費する** |
| チュートリアル専用の偽 Timeline 画面を作る | 本物と二重実装になり、`timeline_view.py` (1,915 行) の変更に追従できず**必ず古くなる**。ver9 resolve19 で「？」が画像ビューアに留めたのと同じ判断 |
| **本物の画面へコーチマークを当てる** (採用) | 追加実装はオーバーレイ 1 つ。説明対象が実物なので古くならない。処理を 1 秒も走らせない |

ただし本物の Timeline 編集画面は**処理が終わってからしか開かない**。
そのため Timeline の章は**予約**しておき、「その画面が初めて開いたとき」に出す (§4.3)。
初回起動の流れの中で無理に見せようとしない。

### 1.3 守ること

* **操作を奪わない**: コーチマークは穴の内側のクリックを下の部品へ通す (§5.2)。
  「次へ」を押さずに本人が先へ進んでも破綻しない。
* **いつでも止められる**: どの段でも `Esc` / 「スキップ」。スキップしたら
  **その回は以降の章も出さない** (しつこくしない)。再開は設定タブから。
* **処理中は出さない**: 実行中 (`running_changed` が真) は自動起動しない。
* **壊さない**: 対象の部品が無い・隠れている・機能が OFF (アーカイブ/ぼかし) の章と段は
  **黙って飛ばす** (ログに INFO)。チュートリアルの失敗でアプリを止めない。
* **ハードコードしない**: 寸法・不透明度・待ち時間・章の ON/OFF は `setting.json` (§8)。
* **文言はすべて `tr()`**: 日本語を原文にし、`catalog_en` へ対訳を足す (§9)。

---

## 2. 進行状態

### 2.1 どこに持つか

`setting.json` の新しい `tutorial` 節に持つ (`src/settings/setting.json` は
インストーラが更新時に退避 → 復元するため、更新をまたいで残る /
`installer/README.md` の「更新時の setting.json 保持」)。

別ファイル (`%LOCALAPPDATA%` 配下など) は作らない。設定の出どころを増やさない。

### 2.2 値

```jsonc
"tutorial": {
    "enabled": true,              // false で機能ごと無効 (自動起動もタブも出さない)
    "auto_start": true,           // 初回の自動起動 (画面には出さない / 設定ファイルだけの元栓)
    "version": 1,                 // 章立ての版。上げると「新しい章がある」判定に使える
    "state": {
        "wizard_done": false,     // ウィザードを最後まで見たか
        "skipped": false,         // スキップで降りたか (真のあいだ自動では出さない)
        "done_chapters": [],      // 完了した章 ID
        "pending_chapters": [],   // 予約した章 ID (その画面が開いたら出す)
        "seen_version": 0         // 最後に見た version
    }
}
```

* 「初回かどうか」は `state.wizard_done == false and state.skipped == false` で判定する。
  フラグを 1 つにせず 2 つ持つのは、**スキップした人に毎回出さない**ためと、
  **タブからやり直した人を初回扱いに戻さない**ため。

### 2.3 入れ子キーの補完が要る (注意点)

`settings_window._merge_with_defaults()` は**セクション → キーの 1 段だけ**を補完する。
`tutorial.state` のような入れ子は、`tutorial` 節が既にあると**中の新規キーが補完されない**。
既存の `_fill_timeline_nested_defaults()` と同じ流儀で
`_fill_tutorial_nested_defaults(merged)` を `_normalize_legacy_values()` へ足す。

### 2.4 書き戻しの競合 (注意点)

進行状態は「章が終わった瞬間」に書く。ところが

* 設定画面は**自分が読んだ settings を丸ごと** `save_settings()` する、
* Timeline 編集画面も閉じるときに `save_settings()` する、

ため、**設定画面を開いたままチュートリアルが進むと、画面が持つ古い `tutorial` 節で
上書きされる**。ver11 resolve2 R2 (出力キャンバスの焼き付き) と同じ形の事故である。

**決定 (D3)**: 守りを**保存の出口 1 か所**へ寄せる。

1. 状態の書き込みは `tutorial/state.py: save_state()` に閉じ、
   **`setting.json` を読み直して `tutorial` 節だけ差し替えて書く** (read-modify-write)。
2. `settings_window.save_settings()` の出口で、`output_profile.without_runtime_canvas()` と
   並べて **`tutorial` 節はファイル側の現行値を採る** (`_keep_tutorial_from_file(payload)`)。
   こうすれば `save_settings` を呼ぶ画面が増えても再発しない。
   例外は設定タブの「自動表示」チェックと「やり直す」ボタンで、こちらは
   `state.py` 経由で書く (画面の収集関数は `tutorial` を触らない)。

---

## 3. モジュール構成

新規は `src/gui/tutorial/` に閉じる。Qt 非依存の純ロジック (state / chapters) を分け、
unittest で回せるようにする (§12)。

```
src/gui/tutorial/
    __init__.py      公開口。start_if_first_run() / start_chapter() / register_targets()
    state.py         進行状態の読み書き (Qt 非依存)。load_state / save_state /
                     is_first_run / mark_done / mark_skipped / arm / take_pending / reset
    chapters.py      章と段の定義 (Qt 非依存のデータ + 文言は tr() で包む)。
                     CHAPTERS / chapter(id) / steps_for(screen, settings)
    registry.py      対象部品の名前 → ウィジェットの弱参照表。register / target / forget_window
    overlay.py       コーチマーク本体 (TutorialOverlay / CoachRunner)
    wizard.py        初回ウィザード (TutorialWizard + 各ページ)
    settings_tab.py  設定画面の「チュートリアル」タブ (章一覧・再実行・やり直し)
```

### 3.1 既存ファイルへ入れる変更 (最小限)

| ファイル | 変更 |
|---|---|
| `src/gui/main_window.py` | `_main()` の `_offer_legacy_cleanup` の隣で `tutorial.start_if_first_run(settings, window)`。`MainWindow._build_ui` / `ClipTabWidget._build_ui` / `ArchiveTabWidget._build_ui` の末尾で `tutorial.register_targets({...})` |
| `src/settings/settings_window.py` | ①「チュートリアル」タブを `addTab` (アカウントの次)。② 一般タブへ「プロジェクト保存先」欄 (D1)。③ `DEFAULT_SETTINGS["tutorial"]` と `_fill_tutorial_nested_defaults`。④ `save_settings` の `tutorial` 節の守り (D3)。⑤ 字幕タブの色欄・「フォント追加」ボタンの `register_targets` |
| `src/gui/timeline/timeline_editor_dialog.py` | `show` のあとで `tutorial.run_pending("timeline", self)`。部品の `register_targets` |
| `src/gui/timeline/archive_timeline_dialog.py` | 同じく `run_pending("archive_timeline", self)` (クリップバー・セクション追加・採点グラフ) |
| `src/i18n/catalog_en.py` | 文言の対訳 (§9) |

`register_targets` は**ウィジェットを渡すだけ**で、呼び忘れても落ちない
(その段が飛ばされるだけ)。既存の挙動は変わらない。

---

## 4. 章立て

要望の項目をすべて段へ割り付ける。`画面` は段を出す場所、`進行` は次へ進む条件
(`manual` = 「次へ」を押す / `click` = その部品を押す / `signal` = 画面が開く等)。

### 4.1 ウィザードの章 (初回のみ・別ウィンドウ)

| 章 | 段 | 中身 | 進行 |
|---|---|---|---|
| **W1 ようこそ** | 1 | 何ができるアプリか 3 行 + 「所要 3 分 / いつでもスキップ」 | manual |
| **W2 ログイン** | 1 | Twitch / Google / **あとで** の 3 択。拒否可を明記。ポイントと透かしの関係を 2 行 | ログイン完了 or 「あとで」 |
| **W3 保存先** | 1 | **プロジェクト保存先** (`timeline.project_dir`) | 入力 |
| | 2 | **動画出力先** (`general.output_directory`。インストーラで選んだ値が既定で入る) | 入力 |
| | 3 | **一時保存先 (作業フォルダ)** (`general.work_directory`。空なら `%TEMP%`) と、`archive_work` は VOD の置き場で別物である説明 (§0.3) | manual |
| **W4 2 つの用途** | 1 | **クリップ用** = 手元の動画 1 本を フルテロップ + 無音カット で仕上げる | manual |
| | 2 | **アーカイブ切り抜き用** = 長い配信を採点して盛り上がりだけを切り出す | manual |

* W2 は `billing.google_available()` が偽なら Google を出さない (既存の
  `subscription_window` と同じ判定)。ログインは `LoginWorker(provider=...)` を使い回す。
* W3 の 3 つの欄は**その場で保存する**(§6.3)。空のまま進めるのも許す (既定の挙動へ倒れるだけ)。

### 4.2 コーチマークの章 (本物の画面)

#### C1 クリップ用の使い方 (実行まで) — 画面: メイン画面 / クリップ用タブ

| 段 | 対象 (registry キー) | 中身 | 進行 |
|---|---|---|---|
| 1 | `main.tab.clip` | ここが「クリップ用」 | manual |
| 2 | `clip.drop_area` | 動画をここへ落とす (対応形式を併記)。「参照...」でも選べる | manual |
| 3 | `clip.run_button` | **実行**を押すと、音量解析 → カット閾値の確認 → 無音カット → 文字起こし → Timeline 編集画面 の順に進む | manual |
| 4 | `clip.progress_bar` / `clip.status_label` | 進捗が止まって見えてもスピナーが回っていれば動いている | manual |
| 5 | `clip.resume_button` | 保存したプロジェクトは**続きから**で開ける | manual |

> **実行はさせない** (要望の「実行まで」)。段 3 は押し方の説明で終わる。

#### C2 アーカイブ切り抜き用の使い方 (実行まで) — 画面: メイン画面 / アーカイブ切り抜き用タブ

| 段 | 対象 | 中身 | 進行 |
|---|---|---|---|
| 1 | `main.tab.archive` | タブを押して切り替える | click |
| 2 | `archive.mode_combo` | 入力ソース: ローカル動画 / Twitch VOD | manual |
| 3 | `archive.login_button` | Twitch ログインで**自分の VOD** が一覧に出る (他人の配信は対象外。マーカーも使える) | manual |
| 4 | `archive.drop_area` (ローカル時) | 動画 + 任意のコメント JSON | manual |
| 5 | `archive.silence_cut_check` | 無音カットの有無 | manual |
| 6 | `archive.analyze_button` | **採点開始**。VOD取得中 → 採点中 → 文字起こし中 と進み、終わると切り抜き編集画面が開く | manual |
| 7 | `archive.clear_sources_button` | 取得データ (1 本 10〜25 GB) はここから回収できる | manual |
| 8 | `archive.resume_button` | アーカイブ用プロジェクトはこちらの「続きから」 | manual |

* `archive.enabled` が偽 (タブが「無効です」の案内だけ) のときは**章ごと飛ばす**。

**実装で変えた点 (S7)**

| 設計 | 実装 | 理由 |
|---|---|---|
| `main.tab.archive` | `main.tab_bar` + `tab_index=1` | タブ 1 枚ごとの部品は無い (§5.4 と同じ) |
| `archive.drop_area` | `archive.input_edit` + `browse_button` + `chat_browse_button` | アーカイブ用タブにドロップ領域は無く、パス欄と参照ボタンで入力する |
| `archive.resume_button` | `archive.resume_row` | 「続きから」は行ごと (`ProjectResumeRow`) で登録されている |

* 段 3 (Twitch ログイン) と段 4 (手元の動画) は**入力ソースで入れ替わる**。出ていない方は
  §5.3 の経路で黙って飛ばされるため、どちらのモードでも筋が通る
  (ローカル選択で通すと 1→2→4→5→6→7→8 の 7 段になることを確認した)。

#### C3 設定画面 — 画面: メイン画面 → 設定画面

| 段 | 対象 | 中身 | 進行 |
|---|---|---|---|
| 1 | `main.settings_button` | **設定の開き方**。歯車はタブの外 (右上) にあり、どちらのタブからでも開ける | click (設定画面が開いたら次へ) |
| 2 | `settings.tabs` | タブの地図 (一般 / 字幕 / 縦動画 / アーカイブ / ぼかし / アカウント / チュートリアル) | manual |
| 3 | `settings.subtitle.colors` | **一括で文字の色を変えるならここ** (配信者 / サブ / コメント)。1 本ずつの上書きは Timeline 側 | manual |
| 4 | `settings.subtitle.font_add` | **フォントの追加**ができる (`.ttf` `.otf` `.ttc` を `settings/fonts` へ取り込む) | manual |
| 5 | `settings.save_button` | 変更は**保存**を押すまで反映されない | manual |
| 6 | `settings.tab.tutorial` | このチュートリアルはここからやり直せる | manual |

**実装で変えた点 (S7)**

| 設計 | 実装 | 理由 |
|---|---|---|
| 6 段 | **7 段** (段 3 に「字幕タブを押す」を追加 / click) | 段 3・4 の対象 (文字色・フォント追加) は字幕タブの中にあり、他のタブを見ているあいだは §5.3 で飛ばされてしまう。こちらでタブを切り替えると §1.3「操作を奪わない」に反するため、**本人に押してもらう** (C2 段 1 と同じ形) |
| `settings.tabs` | `settings.tab_bar` | `settings.tabs` は中身を含む全体で、穴が画面いっぱいになる。タブバーだけを指す |
| `settings.subtitle.colors` | `color_edit` + `sub_color_edit` + `comment_color_edit` の和 | 3 欄をまとめて囲む |
| `settings.tab.tutorial` | `settings.tab_bar` + **番号を返す関数** | ぼかしタブの有無でタブ番号が動くため、`SettingsWindow._tutorial_tab_index` を実行時に読む (§5.4) |

* 段 1 で歯車を押すと設定画面が**これから開く**。段 2 は `wait=True` を持ち、
  対象が現れるまで `tutorial.overlay.target_wait_ms` (既定 2000ms) だけ待つ (§5.3)。
  待っているあいだはメイン画面側の吹き出しを隠す。
* 窓をまたぐ章はこれだけ。オーバーレイは `widget.window()` で毎回たどり直すので、
  段 2 以降は自動で設定画面の上へ移る (実機で 1→2 で `MainWindow` → `SettingsWindow` に
  移り、7 段すべて出ることを確認した)。

#### C4 Timeline 画面の使い方 — 画面: Timeline 編集画面 (予約)

> 段 7〜9 は**既定のトラック構成** (S1 = 配信者 / S2 = コメント / S3 = サブ色) を前提に書く。
> `timeline.subtitle_tracks.role_control_enabled` (旧「役割」選択へ戻す設定) には**触れない** (Q2)。

| 段 | 対象 | 中身 | 進行 |
|---|---|---|---|
| 1 | `timeline.preview` | 上がプレビュー。テロップ・画像はここで**ドラッグして位置**を決める | manual |
| 2 | `timeline.view` | 下が Timeline。トラックの並び (字幕 S1… / オーバーレイ V2… / 本編 V1 / 音声 A1 / SE1…) | manual |
| 3 | `timeline.view` | **`W` でカット**(再生ヘッドで分割) | manual |
| 4 | `timeline.view` | **`A` で前をリップル削除 / `D` で後ろをリップル削除** (再生ヘッドがクリップ上にあるときだけ) | manual |
| 5 | `timeline.view` | **`Delete` で選択中のクリップをリップル削除** (`BackSpace` は空白を残す削除) | manual |
| 6 | `timeline.inspector` | **テロップの編集**: 本文・**フォント**・**サイズ (大きさ)**・文字寄せ・**アニメーション** (12 種 + フェード)・**文字色 / 縁の色** | manual |
| 7 | `timeline.track_header.s2` | **トラックを移動させると役割が変わる**: コメント用トラック (既定 S2) へ落とせば**コメント**、サブ色のトラック (既定 S3) へ落とせば**サブ**になる | manual |
| 8 | `timeline.track_header.s1` | **字幕トラックは増やせる** (ヘッダの右クリック → 追加。`timeline.subtitle_tracks.max_tracks` まで) | manual |
| 9 | `timeline.track_header.s1` | **トラックごとに文字色**を決められる (ヘッダの色見本)。クリップ個別の指定が無ければこの色が効く | manual |
| 10 | `timeline.zoom_buttons` | **ズーム**: `－` / `＋` / `全体` と `Ctrl+ホイール` で時間軸の拡大・縮小 | manual |
| 11 | `timeline.track_header.se1` | **SE はドラッグ&ドロップ**で置ける (落とした時刻へ)。音量は右クリックの段かインスペクタのスライダ | manual |
| 12 | `timeline.view` | **画像・動画もドラッグ&ドロップ**で足せる (オーバーレイ V2 以上。四隅で拡大縮小) | manual |
| 13 | `timeline.help_button` | もっと詳しくは「？」 | manual |
| 14 | `timeline.decide_button` | **決定**で書き出し。**保存**しておけば「続きから」で再開できる | manual |

#### C5 切り抜き編集画面の固有機能 — 画面: 切り抜き編集 (アーカイブ Timeline・予約)

| 段 | 対象 | 中身 | 進行 |
|---|---|---|---|
| 1 | `archive_timeline.clip_combo` | クリップの切り替え (`clip1 0:00:10→0:01:20 点82.5`) | manual |
| 2 | `archive_timeline.score_graph` | 採点グラフ (`G` で表示切替) | manual |
| 3 | `archive_timeline.section_button` | **セクション追加**: 元動画の区間を指定して候補を足す。元動画の時系列へ挿入され、重なれば 1 つに統合される。区間ごとに無音カットの有無も選べる (ver13) | manual |
| 4 | `timeline.view` | **クリップを複数選択 → 右クリック → 「選んだ N クリップから縦動画プロジェクトを作成...」** | manual |
| 5 | — (吹き出しのみ) | 作った縦動画プロジェクトは**「クリップ用」の「続きから」**に出る (種別は clip として覚える)。素材は元 VOD へ張り替わるので開き直せる | manual |

### 4.3 自動で出る順番

```
初回起動
  └ W1 → W2 → W3 → W4   (ウィザード。閉じる)
        └ C1 (クリップ用タブ)  → C2 (アーカイブタブ) → C3 (設定画面)
                ここまでで「初回」は完了 = wizard_done = true
        └ C4 / C5 は pending_chapters へ**予約**
              → Timeline 編集画面が初めて開いたとき C4
              → 切り抜き編集画面が初めて開いたとき C5
```

* **C1 → C2 → C3 まで続けて出す** (Q4)。配布後に困った章が出たら
  `tutorial.chapters.*` を false にしてその章だけ切れる (§8)。
* 予約した章は、その画面が開いた**最初の 1 回**だけ出す。
  長い処理の直後に出るため、**プレビューの初回再生より先に出さない**
  (`run_pending` は画面の `show` 後にシングルショットで呼ぶ)。

---

## 5. コーチマークの仕様 (`overlay.py`)

### 5.1 見た目

* 対象の**窓全体を覆う子ウィジェット** (`QWidget`, frameless, 親 = 対象の最上位窓)。
* 外側は暗転 (`tutorial.overlay.dim_opacity`、既定 0.55)。
* 対象の矩形 + 余白 (`hole_padding_px`) を角丸 (`hole_radius_px`) で**抜く**。縁を 2px 光らせる。
* 吹き出し (`bubble_width_px` 既定 360) に **見出し / 本文 / `3 / 7` の進み / 「次へ」「スキップ」**。
  置き場は穴の下 → 入らなければ上 → 右 → 左の順に選び、窓の外へは出さない。
  **最後の段だけ「次へ」を「完了」にする** (あと何回押すのか分からないまま終わらせない / S3)。
* 見た目は `theme.mark_panel(strong=True)` / `mark_title` / `mark_note` / `mark_primary` を使う
  (ガラスモーフィズムの既存トークンに乗る。配色の切り替えは `theme.refresh_all_windows` で追随)。

### 5.2 操作を奪わない (重要)

`setMask()` で**穴の内側と吹き出し以外を透明領域にしない**のではなく、
**マスクから穴を除く**。マスクの外にはウィジェットが存在しないため、
マウスイベントは**そのまま下の本物の部品へ届く**。

```
mask = QRegion(窓全体) - QRegion(穴, 角丸) ... 吹き出しの矩形は mask に含める
```

* よって段 1 で「タブを押す」と言われたら**本当に押せる**。押したら `click` 条件で次へ進む。
* 吹き出しの上だけはオーバーレイが受け取る (「次へ」「スキップ」を押せる)。
* キー: `Enter` / `→` で次へ、`Esc` でスキップ (確認を 1 回出す)。`advance_keys` は設定。
  キーは `QApplication` へ取り付けた `eventFilter` で拾う (穴の中の部品を押すと
  フォーカスがそちらへ移るため、オーバーレイ自身の `keyPressEvent` だけでは足りない)。
  ただし**文字を打っている最中は進めない** (`QLineEdit` / `QTextEdit` /
  `QPlainTextEdit` / 数値欄 / 編集できる `QComboBox` にフォーカスがあるときは素通し)。
  入力の確定の `Enter` を奪わないため (S3)。
* 「本人の操作を待つ段」(`advance="click"`) では「次へ」もキーも効かない。
  待っている操作そのものだけが段を進める (`CoachRunner.advance(force=True)`)。

**吹き出しの置き場所 (S8 で直した)**

下 → 上 → 右 → 左の順に試すとき、はみ出しの判定を**関係ある軸だけ**で見るようにした。
以前は「上なら高さは足りているのに左右へはみ出している」だけで候補が落ち、
最後の押し込みで**穴の上に吹き出しが重なって**いた (画面の隅にある部品で起きる。
Timeline のズームボタンで確認した)。いまは候補ごとに窓の中へ寄せてから、
穴と重ならないかを見る。どこにも逃げられない大きな穴のときは、上下で広い方へ寄せる。

---

### 5.3 対象の追従と例外

| 事情 | ふるまい |
|---|---|
| 対象が registry に無い / `isVisible()` が偽 | その段を飛ばす (`_logger.info`)。章は続ける |
| 対象が**これから開く画面**にある (C3 段 2 の設定画面) | 段が `wait=True` を持つときだけ、`tutorial.overlay.target_wait_ms` (既定 2000ms) まで待つ。待つあいだは前の段の吹き出しを隠す。現れなければ上と同じく飛ばす (S7 で追加) |
| 対象が別タブにある | `isVisible()` が偽になるため、上と同じ経路で飛ばす (`require_tab` は置かなかった / §5.4) |
| 段の途中で対象が消えた (手でタブを切り替えた等) | 追従のたびに測り直しているので気付ける。その段を打ち切って**次の段へ送る** |
| 窓が動く・大きさが変わる・タブが切り替わる | 親窓に `eventFilter` (Resize / Move) + `QTimer(follow_interval_ms 既定 200ms)` で矩形を測り直す |
| 窓が閉じた | オーバーレイを破棄し、残りの段は**予約へ戻す** (次にその画面を開いたら続きから) |
| 章の全段が飛ばされた | 章を完了にしない (未実施のまま。設定タブに「未」と出る) |
| 処理が実行中 (`running`) | 自動起動しない。実行が終わってから出す |

### 5.4 進行条件の表し方 (`chapters.py`)

段は Qt を知らないデータで書く。

```python
Step(
    keys=("clip.run_button",),         # registry のキー (空なら吹き出しだけ出す)
    title=lambda: tr("実行する"),       # 文言は呼ぶたびに tr() する (言語切替に追随)
    body=lambda: tr("…"),
    advance="manual",                  # manual / click
    signal="",                         # advance="click" で待つシグナル名 (空なら自動で探す)
    tab_index=None,                    # 対象がタブバーのとき、穴を空けるタブの番号
                                       # (タブバーを受けて番号を返す関数も可 / S7 で追加。
                                       #  ぼかしタブの有無で動く「チュートリアル」タブ用)
    wait=False,                        # 真なら対象が現れるまで待つ (S7 で追加 / §5.3)
    require=lambda s: True,            # 設定による出し分け (例: archive.enabled)
    image="",                          # 吹き出しへ添える図 (src/ 相対。既定は空 = 文字だけ / Q11)
)
```

**実装で変えた点 (2026-12-09 / S4)**

| 設計 | 実装 | 理由 |
|---|---|---|
| `key=` 1 つ | `keys=` の並び | 設定画面の文字色 3 欄のように「横並びで 1 つの意味」を持つ場所があるため、**見つかったものをまとめた範囲**を 1 つの穴にする (§3.1 の登録コメントが前提にしていた形) |
| `require_tab="clip"` | **置かない** | `registry.visible_target()` が `isVisible()` で判定するため、**別タブにある部品は自動的に「無い」扱い**になる。同じ判定を二重に書かない |
| `advance` に `signal` | `manual` / `click` の 2 つ | 「画面が開いたら次へ」は予約 (§4.3 / `run_pending`) で表せる。`click` は対象の `clicked` → `currentChanged` → `activated` → `toggled` の順にシグナルを自動で探し、`signal=` で名指しもできる |
| タブ 1 枚の指し方 | `tab_index` | `QTabWidget` はタブごとのウィジェットを持たないため、タブバー + 番号で 1 枚を指す (`tabRect`) |

**本人に押させる段の直し (2026-12-09 の報告 / S8 のあと)**

アーカイブ用タブを**既に開いた状態**で C2 を始めると、1 段目
「タブを押して切り替えてください」から先へ進めなかった。待っていたのが
`currentChanged` (タブが**変わった**ときだけ出る) だけで、既にそのタブなら
押しても何も起きないため。次の 3 点を直した。

| 直した点 | 中身 |
|---|---|
| もう満たしているなら「次へ」 | 段を出すときに `CoachRunner._is_satisfied()` で「指しているタブが開いているか」を見る。満たしていれば `click` の段でも「次へ」を押せる状態で出す |
| 開いているタブを押しても進む | シグナルは当てはまるものを**全部**繋ぐ。タブバーは `currentChanged` と `tabBarClicked` の 2 本 (前者だけでは現在のタブを押したときに何も出ず、後者だけでは押す以外の切り替えに気付けない) |
| 違うタブでは進まない | `tab_index` を持つ段は、**指しているタブが開いたときだけ**進む。以前はどのタブへ変えても進んでいた |

あわせて文言を「まだ開いていなければ、タブを押して切り替えてください」に変え、
どちらの状態でも読めるようにした (C3 の字幕タブの段も同じ)。

`image` は**器だけ用意する** (Q11: まずは文字だけで出す)。解決は既存の
`help_dialog.resolve_image_path()` を使い回す (`src/` の外を指す指定は受け付けない。
読めなければ図を出さずに文字だけで表示する)。

文言を `lambda` で持つのは、`i18n.subscribe()` で言語が変わったときに
**開いているオーバーレイを貼り替えられる**ようにするため (既存画面の `retranslate` と同じ流儀)。

---

## 6. 初回ウィザードの仕様 (`wizard.py`)

### 6.1 窓

* `QDialog` (モーダル)。大きさは `tutorial.wizard.width_px` / `height_px` (既定 720x520)。
* `theme.install_window_background(self)` + `mark_panel` で本体と同じ見た目。
* 下段は `戻る / 次へ / スキップ`。`スキップ` は確認を 1 回出し、
  「はい」なら `state.mark_skipped()` → 以降は自動で出さない。
* 進み表示 (`●○○○`) を上段へ。

### 6.2 ログインの段 (W2)

* ボタン: `Twitch でログイン` / `Google でログイン` / `あとで` の 3 つ。
* `Google でログイン` は `billing.google_available()` が真のときだけ出す
  (`GoogleAvailableWorker` を使い回す。応答が来るまでは隠す)。
* ログイン処理は `points_indicator.LoginWorker(auth, provider=...)` をそのまま使う
  (新しい認証経路を作らない)。待ち時間は `tutorial.wizard.login_timeout_sec` (既定 180)。
* 成否はどちらでも**次へ進める**。文言で「未ログインでも使えます / この端末ぶんのポイントを使います」
  を明示する (要望「拒否も可能」)。
* 成功したら `points_indicator.reload()` へ繋ぎ、メイン画面の残高表示を更新する。

### 6.3 保存先の段 (W3)

| 欄 | 書き込み先 | 既定値の作り方 |
|---|---|---|
| プロジェクト保存先 | `timeline.project_dir` | 現在値 → 空なら `general.output_directory` → 空なら `%USERPROFILE%\Videos\Stretheus\projects` を**候補として提示** (作成はしない) |
| 動画出力先 | `general.output_directory` | 現在値 (インストーラが入れた値) → 空なら `%USERPROFILE%\Videos` を提示 |
| 一時保存先 | `general.work_directory` | 現在値 → 空なら「空 = Windows の一時フォルダ」と表示したまま |

* 各欄に「参照...」。選んだら**その段で `state.py` 経由ではなく通常の
  read-modify-write で `setting.json` へ保存する** (ウィザードを閉じ忘れても残る)。
* 検証: 作れないパス (ドライブが無い等) は赤字で案内し、**進行は止めない**
  (空へ戻せば既定の挙動へ倒れる)。
* 空き容量の案内を 1 行出す (`utils/disk.human` を使う。`general.min_free_space_gb` は既定 20GB)。
* `archive_work` の説明をこの段に入れる (§0.3 の表の 2 行目)。
  「取得した VOD の置き場で、プロジェクトの保存先ではない」「削除はアーカイブタブから」。

**実装の補足 (2026-12-09 / S5)**

* 保存は `settings_window.save_directory_settings(project_dir=, output_dir=, work_dir=)`
  に閉じた。ファイルを読み直して**この 3 キーだけ**差し替える (`save_tutorial_state` と同じ作法)。
  書いた値は手元の `settings` へも入れる (開いている画面が古い値を持たないように)。
* 書くのは**この段を出るとき**である (「次へ」「戻る」「スキップ」「×」のどれでも)。
  1 欄ごとに書かないのは、入力の途中の値を残さないため。
* 「作れない」の判定は、**存在する一番近い親フォルダまで遡って書けるか**で見る
  (`_looks_writable`)。ドライブごと無い指定だけが落ちるので、これから作るフォルダを
  指定しても咎めない。
* ウィザードを**閉じる経路はすべてスキップ扱い**にした (`×` と `Esc` を含む)。
  `Esc` だけは確認を 1 回出す (`QDialog` の既定は確認なしに閉じるため受け止めている)。
  「最後まで見た」= 「はじめる」を押したときだけで、ここだけが C1 の案内へ続く。
* ログイン済みの状態で開いた場合は、ログインの 2 ボタンを出さずに「ログイン済み」を
  表示する (すでに済んでいることを勧めない)。

---

## 7. 設定画面の「チュートリアル」タブ (`settings_tab.py`)

`SettingsWindow._build_ui` の `addTab` 列へ、アカウントの次に加える。

| 部品 | 中身 |
|---|---|
| 見出し + 説明 | 「章ごとに、実際の画面の上で案内します」 |
| ~~**自動で表示する** (チェック)~~ | **置かない** (2026-12-09 / 利用者の判断)。初めて使う人のための仕組みであり、設定画面を見に来た時点でもう初回ではないため使い道が無い。`tutorial.auto_start` のキーは配布後に止める口として残す (§8) |
| 章の一覧 (表) | 章名 / 対象画面 / 状態 (**完了 / 未 / 予約中**) / ボタン |
| 章ごとのボタン | その画面が**開いていれば即実行**、開いていなければ「次に開いたときに実行」= 予約し、案内を出す |
| **最初からやり直す** | `state.reset()` → `wizard_done=false` `skipped=false` `done_chapters=[]`。押すと確認を 1 回。次の起動でウィザードから |
| **いますぐウィザードを開く** | その場で `TutorialWizard` を開く (設定画面を親にする) |
| マニュアルへの導線 | **当面は置かない** (Q13)。`tutorial.manual_url` のキーだけ用意し、**空のあいだはリンクを出さない**。URL が決まったら値を入れるだけで 1 行出る作りにする |

C3 段 6 でこのタブを指すため、`settings.tab.tutorial` を registry へ登録する。

**実装の補足 (2026-12-09 / S6)**

* タブを並べるのは `tutorial.enabled` が真のときだけ。偽なら `_build_tutorial_tab()` が
  `None` を返し、**タブごと出ない** (「押しても何も起きない口」を残さない)。
* 一覧に出すのは**実装済みの章だけ**である (`chapters.CHAPTERS` にあるもの)。
  いまはウィザードの行 + C1 の 2 行。章を足せば行も増える (このファイルは変えなくてよい)。
* **「自動で表示する」のチェックは外した** (2026-12-09 / 動作確認のうえでの利用者の判断)。
  画面からチュートリアルの設定を変える口は無くなったため、`_collect_settings()` は
  `tutorial` 節を読み込んだまま運ぶ。進行状態 (`tutorial.state`) だけは保存の出口で
  ファイル側の現行値へ戻す (D3) ので、設定画面を開いたまま章が進んでも消えない。
* 「もう一度」は、その章の窓 (`Chapter.window_key`) が**見えていれば即実行**、
  無ければ予約して知らせる。即実行のときは**設定画面を先に閉じる**
  (閉じないとコーチマークが設定画面の裏に隠れて操作できない)。
  章の窓が設定画面自身 (C3) の場合は閉じない。
* 予約中の章はボタンが「取り消す」になる (`state.disarm_chapter`)。
* **注意 (この製品の従来からの作り)**: `load_settings()` は、設定ファイルに**無い**節を
  `DEFAULT_SETTINGS` と**同じ辞書**のまま返す。そのため読み込んだ設定へ書き込むと、
  その節が既定値ごと書き換わる (同じプロセスのあいだ)。ウィザードの `_save_paths` は
  手元の設定へも値を入れるため、ここに触れる。
  実機では `setting.json` に `tutorial` 節があるので起きないが、
  **単体テストでは既定値そのままの設定ファイルを置いてから読ませること**
  (置かないと後続のテストまで巻き添えになる)。
* `settings.tab.tutorial` には**タブのページ**を登録した。タブバーの 1 枚を指すには
  タブ番号が要るが、この番号はぼかしタブの有無で動く。
  S7 では `SettingsWindow._tutorial_tab_index` (`addTab` の戻り値) を覚えておき、
  段の `tab_index` に**タブバーを受けて番号を返す関数**を渡す形にした。
  ページ自身 (`settings.tab.tutorial`) は、そのタブを開いていないと見えないため指せない。

---

## 8. `setting.json` の定義 (新規)

```jsonc
"tutorial": {
    "enabled": true,
    "auto_start": true,           // 画面には出さない (§7 / 2026-12-09 の判断)
    "version": 1,
    "manual_url": "",             // 空ならリンクを出さない (Q13。URL が決まったら入れる)
    "state": {
        "wizard_done": false,
        "skipped": false,
        "done_chapters": [],
        "pending_chapters": [],
        "seen_version": 0
    },
    "chapters": {                 // 章ごとの ON/OFF (配布後に困った章だけ切れるように)
        "clip": true,
        "archive": true,
        "settings": true,
        "timeline": true,
        "archive_timeline": true
    },
    "overlay": {
        "dim_opacity": 0.55,
        "hole_padding_px": 8,
        "hole_radius_px": 10,
        "bubble_width_px": 360,
        "bubble_margin_px": 16,
        "follow_interval_ms": 200,
        "target_wait_ms": 2000,   // これから開く画面を待てる時間 (§5.3 / S7 で追加)
        "advance_keys": ["Return", "Enter", "Right"],
        "skip_key": "Escape"
    },
    "wizard": {
        "width_px": 720,
        "height_px": 520,
        "login_timeout_sec": 180,
        "suggest_project_subdir": "Stretheus/projects"
    }
}
```

* 既存キーの既定値は**変えない**。`timeline.project_dir` も既定 `""` のまま
  (ウィザードで決めた人だけ値が入る)。
* `DEFAULT_SETTINGS["tutorial"]` を足すと、更新後の初回読み込みで
  `_has_new_keys` → `save_settings` により 1 度だけ永続化される (既存の仕組み)。

---

## 9. 文言 (i18n)

* 原文は日本語。すべて `tr()` 経由にする。段の文言は**1 段あたり 見出し 1 行 + 本文 2〜4 行**に収める
  (吹き出しが窓を覆わない上限)。
* 追加される文言は概算 **90 前後** (ウィザード 25 / C1〜C5 で 60 / 設定タブ 10)。
  `src/i18n/catalog_en.py` へ章ごとにまとめて足す。
  未訳は `tr()` が原文へ落ちる (`_logger.info` が出るだけ) ため、英語版が壊れることはない。
* 文言の中で**キー名を書くときは記号で囲む**。実装では**角括弧**にした
  (`[W]` / `[A]` / `[D]` / `[Delete]`、拡張子も `[.mp4]`)。画面の文言は素のテキストで
  (この製品は QLabel にリッチテキストを使っていない)、囲みが翻訳対象かどうかの
  目印も兼ねる。対訳表では囲みごと原文のまま残す。
* 言語切替中にオーバーレイが開いていたら、`i18n.subscribe()` で受けて貼り替える (§5.4)。

---

## 10. ログ

| 事象 | 記録 |
|---|---|
| 章の開始・完了・スキップ | `_logger.info` と `telemetry.event("tutorial_<章ID>_<start|done|skip>")` |
| 段を飛ばした | `_logger.info` のみ (対象が無い理由つき)。送らない |
| ウィザードの保存先の決定 | `_logger.info` に**値は出さない** (パスは個人情報を含む)。「決めた / 空のまま」だけ |

`telemetry.event()` は既存 API (`src/services/telemetry.py:239`)。
送信の ON/OFF は既存の設定に従う。チュートリアル専用の送信口は作らない。

---

## 11. 既存実装への影響

| 心配 | 手当て |
|---|---|
| 既存利用者 (更新組) にいきなりウィザードが出る | **一度だけ出す** (2026-12-14 に方針変更)。ver15 のリリース後は全利用者に一度チュートリアルを見せる、という判断による。判定は `tutorial.state` だけで行い (`wizard_done` / `skipped` のどちらかが真なら出さない)、更新組の `setting.json` には `tutorial.state` が新規キーとして足される (`wizard_done=false`) ため、更新後の初回起動で一度だけ開く。見てもスキップしても以降は出ない。判定は `state.is_first_run(settings)` に閉じる<br>**旧方針 (§14 Q3 で決定・2026-12-14 まで)**: 出さない。`timeline.project.recent` / `recent_archive` のいずれかが空でない、または `general.output_directory` が空でなく `%USERPROFILE%\Videos` 以外なら「使った痕跡」ありとして初回と見なさなかった (`has_usage_traces`。同関数は本変更で削除) |
| オーバーレイが操作を邪魔する | 穴の内側はイベントを通す (§5.2)。`Esc` で即終了 |
| 実行中に出て処理を邪魔する | `running` のあいだ自動起動しない (§1.3) |
| Timeline 画面が重くなる | オーバーレイは**開いている 1 枚だけ**。`follow_interval_ms` のタイマ 1 本以外は常駐しない。章が終われば破棄する |
| registry が窓を掴んで解放されない | `WeakValueDictionary` + 窓の `destroyed` で `forget_window()` |
| アーカイブ / ぼかしが OFF の環境 | 章と段の `require` で飛ばす |
| `setting.json` の肥大 | `tutorial` 節は 30 行程度。`done_chapters` は章 ID の列 (最大 5) |

**既存の処理 (パイプライン・Timeline・出力) には一切触れない。**
チュートリアルは画面の上に乗るだけで、編集情報 (`src/timeline`) も設定の既存キーも読み書きしない。

---

## 12. テスト

### 12.1 unittest (`tests/test_tutorial_state.py` / `test_tutorial_chapters.py` / `test_tutorial_overlay.py`)

Qt を起こさずに回せる範囲を全部回す。オーバーレイだけは実物を見ないと確かめられない
(穴とマスク) ため、`QT_QPA_PLATFORM=offscreen` で本当に出して測る。

| 観点 | 期待 |
|---|---|
| `is_first_run` | 新規設定 → 真 / `wizard_done` 真 → 偽 / `skipped` 真 → 偽 / 使用履歴あり → **真** (2026-12-14 の方針変更。履歴があっても `wizard_done`・`skipped` が真なら偽) |
| `save_state` の read-modify-write | 別プロセスが書いた他の節を壊さない。`tutorial` 節だけ差し替わる |
| `save_settings` の守り (D3) | 古い `tutorial` を持つ settings を保存しても、ファイル側の `tutorial` が残る |
| `_fill_tutorial_nested_defaults` | `tutorial` があり `state` の一部キーが無い設定を読んで補完される |
| `mark_done` / `arm` / `take_pending` | 予約は 1 回で取り出される。重複しない |
| `chapters.steps_for` | `archive.enabled=false` で C2 が消える。`chapters.timeline=false` で C4 が消える |
| `reset` | 3 つのフラグが初期へ戻る |
| 段のキー (S4 で追加) | 段が指す registry キーが、画面側の `register_targets` に**実在する**こと (ソースを突き合わせる。食い違うと段が黙って飛ばされ、気付けないまま配布される) |
| 穴とマスク (S3 で追加) | 穴 = 対象 + `hole_padding_px` / **穴の内側はマスクの外** (= クリックが下の部品へ届く) / 暗転側と吹き出しはマスクの内 |
| 段送り (S3 で追加) | 対象が無い段は飛ばして章は続く / 全段飛ばしたら章を完了にしない / `click` の段は本物を押すまで進まない / スキップは確認が「はい」のときだけ書く / 窓を閉じたら予約へ戻る / オーバーレイは同時に 1 枚 |

### 12.2 手動チェックリスト (`docs/design/test_matrix.md` へ追記)

1. まっさらな `setting.json` で起動 → ウィザードが出る → 全段を進める → 2 回目の起動では出ない。
2. ウィザードの各段で `Esc` → 確認 → 以降の起動で出ない → 設定タブ「最初からやり直す」で戻る。
3. ログインを「あとで」 → 残高表示が端末ぶんのまま。Twitch / Google で入ると表示が変わる。
4. 保存先を 3 つ決める → `setting.json` に入る → 設定画面の一般タブと同じ値が出る →
   その後に作ったプロジェクトが指定フォルダへ保存される。
5. C1〜C3: 穴の内側を押せる / 窓を動かしても穴が追う / タブを手で切り替えても破綻しない。
6. 設定画面を開いたまま章を終える → 設定画面で「保存」 → `done_chapters` が消えない (D3)。
7. C4: 実際に 1 本流して Timeline が開いた最初の 1 回だけ出る。2 回目は出ない。
8. C5: 切り抜き編集画面で出る。複数選択 → 縦動画プロジェクト作成 → クリップ用の「続きから」に出る。
9. 表示言語を English にして一通り (未訳は原文で出る / 落ちない)。
10. `tutorial.enabled=false` で何も出ない。`chapters.archive=false` で C2 だけ出ない。

---

## 13. 画面デザイン

本書では**配置と文言の設計まで**とする。見た目は `docs/layout/` へ

* `docs/layout/tutorial_wizard.html` (ウィザード 4 段)
* `docs/layout/tutorial_coach.html` (コーチマークの暗転・穴・吹き出し)
* `docs/layout/settings_window.html` へ「チュートリアル」タブを追記

を**設計確認用の HTML として**起こし (既存の `docs/layout/` と同じ流儀)、
それを見てからの指示を待つ。
`docs/layout/theme.css` の既存トークンに乗せる (新しい色を増やさない)。

---

## 14. 確認済みの決定 (2026-12-02 / 利用者回答)

本節は**判断の記録**である。以下はすべて利用者が回答済みで、本文 (§4〜§10) は
この決定どおりに書いてある。推測で決めた箇所は残っていない。

| # | 問い | 決定 |
|---|---|---|
| **Q1** | 「クリップをズーム」の意味 | **(a) Timeline の時間軸ズーム** (`－` / `＋` / `全体` / `Ctrl+ホイール`)。映像側の拡大 (縦動画の切り抜き・オーバーレイの大きさ) は章へ入れない → C4 段 10 |
| **Q2** | 「トラック移動でサブになる」の説明の仕方 | 既定の S1 = 配信者 / S2 = コメント / S3 = サブ色を前提に「**S3 へ移すとサブになる**」と説明する。`timeline.subtitle_tracks.role_control_enabled` (旧「役割」選択へ戻す設定) は**チュートリアルでは触れない** |
| **Q3** | 更新で入った既存利用者への自動表示 | ~~**(a) 出さない**。使用痕跡で「初回でない」と判定する~~ → **2026-12-14 変更: 一度だけ出す**。ver15 のリリース後は全利用者に一度見せる。判定は `tutorial.state` だけで行う (§11) |
| **Q4** | 初回に自動で続ける範囲 | **(a) ウィザード → C1 → C2 → C3 まで連続**。C4 / C5 は予約 (§4.3) |
| **Q5** | C4 / C5 の予約方式と「C5 が永遠に出ない人」 | **(a) 予約方式のまま・放置**。設定タブに「画面を開かずに読む」口は作らない |
| **Q6** | ログインを断った人への再勧奨 | **(a) 勧めない** |
| **Q7** | スキップしたときの扱い | **(a) その回は以降の章も出さず、次回起動でも出さない**。再開は設定タブから |
| **Q8** | `timeline.project_dir` を設定画面へ出すか | **出す** (D1 / §0.3)。既存利用者の値は空のままで挙動は変わらない |
| **Q9** | ウィザードが提示する既定パス | **(a) プロジェクト = `%USERPROFILE%\Videos\Stretheus\projects` / 出力 = `%USERPROFILE%\Videos`**。提示だけで、フォルダは「参照」か保存時に作る (§6.3) |
| **Q10** | 一時保存先をウィザードで決めさせるか | **(a) 段として入れるが空のままでも進める** (「空 = Windows の一時フォルダ」と説明。`archive_work` との違いも同じ段で) |
| **Q11** | 吹き出しに画像を併用するか | **(a) まず文字だけ**。段へ画像 1 枚を付けられる構造だけ用意する (`Step.image` / §5.4) |
| **Q12** | 文言量 | **1 段 = 見出し 1 行 + 本文 2〜4 行 / 全体 約 90 文言**のまま |
| **Q13** | 設定タブに取説リンクを置くか | **(a) 置かない**。`tutorial.manual_url` はキーだけ用意し、**空のあいだはリンクを出さない** (URL が決まったら値を入れるだけで出る) |
| **Q14** | 到達状況のログ送信 | **(a) 送る**。`telemetry.event("tutorial_<章>_<start/done/skip>")`。パスなどの個人情報は送らない (§10) |

---

## 15. 作業の順番 (実装の指示が出たあと)

```
S1 設定の土台      tutorial 節 + 入れ子補完 + save_settings の守り + state.py + unittest   ← 済
S2 registry        各画面の register_targets (出し先だけ。見た目は何も変わらない)         ← 済
S3 overlay         コーチマーク 1 枚 (穴・吹き出し・追従・スキップ)                       ← 済
S4 chapters C1     クリップ用の章だけで通し確認                                            ← 済
S5 wizard          W1〜W4 (ログイン・保存先・用途) + 一般タブのプロジェクト保存先 (D1)  ← 済
S6 settings_tab    章一覧・やり直し (自動表示の切り替えは置かない / §7)                 ← 済
S7 chapters C2/C3  アーカイブ / 設定画面 (窓をまたぐ章の待ち合わせを含む)              ← 済
S8 chapters C4/C5  予約の取り出し + Timeline / 切り抜き編集                           ← 済
S9 i18n + 文書     catalog_en、docs/design/design.md への反映、howtouse.md に 1 節      ← 済
```

S1〜S2 は画面の見た目を何も変えない (状態の土台と、部品を名前で引ける表を足すだけ) ため、
見た目の決定を待たずに進められる。S3 以降は §13 の HTML を見てからの指示で着手する。

S8 まで済んだ時点で、**初回起動ならウィザード → C1 → C2 → C3 の案内** (Q4)、
**編集画面を初めて開けば C4 / C5**、**設定画面の「チュートリアル」タブからはいつでも**
章を出せる。章は 5 つとも揃った。残るのは文書の反映 (S9) だけ。

`catalog_en` への対訳は S9 まで溜めず、
**章を足すたびにその場で足す** (ソースの `tr()` を突き合わせる検査があり、
溜めると落ちたままになる / `tests/test_i18n.py`)。

---

## 16. 現行仕様への反映先 (実装後) — S9 で反映済み

| 文書 | 反映した内容 |
|---|---|
| `docs/design/design.md` | **§11「初回チュートリアル」を新設** (3 つの層・章の一覧・指し示す仕組み・進行状態)。以降の節は §12 配布 / §13 テスト方針 / §14 既知の未解決事項へ繰り下げ。§2.1 のパッケージ構成に `gui/tutorial/` の中身を追記 |
| `docs/design/design.html` | 設定項目一覧へ `tutorial` 節 (全 20)、代表キーへ `tutorial.enabled`、互換性方針へ `tutorial.state` の但し書き、モジュール構成図へ `gui/tutorial/*` |
| `docs/design/test_matrix.md` | §1 の対応表へ §11 の行、**§3「手動で確かめること」** (§12.2 の 10 項目) を新設。実測値を 2026-12-09 (138 ファイル / 2598 件) に更新 |
| `docs/howto/howtouse.md` | **3 章「はじめてのチュートリアル」を新設** (以降の章を繰り下げ、目次と章リンクも更新)。設定画面のタブ表と「チュートリアルタブ」の説明、一般タブの**プロジェクト保存先**、困ったときの 2 行 |
| `docs/layout/` | `index.html` / `README.md` の「設計案・未実装」という断りを外した (3 ファイルは S1 以前に作成済み) |
| `docs/README.md` §3.1 | ver15 の行を「設計のみ・未実装」から実装済みへ。章の構成 (5 章の段数と、予約で出る 2 章) を追記 |
