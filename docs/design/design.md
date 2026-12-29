# Stretheus (autoedit) 設計書

最終更新日: 2026-12-29
対象バージョン: **v1.8.6** (`src/version.py` / `installer/AutoEdit.iss` と一致)
対象: autoedit リポジトリ (配布名 **Stretheus**)

---

## 0. 本書の位置づけ

* 本書は **現行実装の設計書**である。`docs/` 配下で「今の仕様」を述べるのは本書と
  `docs/howto/`・`docs/layout/`・`docs/HowToRelease.md` だけであり、
  `docs/request/`・`docs/error/`・`docs/quality/`・`docs/security/`・`docs/reduce/` は
  **その時点の記録 (履歴)** である。文書の正の順序は次のとおり。

  1. `src/` の実装 (最終的な正)
  2. 本書 (`docs/design/design.md`) — 実装を要約した現行設計
  3. `docs/howto/` (利用者向け) / `docs/layout/` (画面) / `docs/HowToRelease.md` (配布)
  4. `docs/request/` 等の履歴文書 — **過去の意思決定の記録**。現行仕様の根拠として
     単独で引用してはならない

* **AI 処理 (経路 D / `src/ai/` / `ai` セクション) は本文に含めない。**
  既定オフ (`ai.enabled = false`) であり、将来使うかどうかが決まっていないためである。
  現状の実装は **付録 B** にまとめた。使うと決まった時点で本文へ移す。
  したがって本文の経路一覧 (§1.2)・パッケージ構成 (§2.1)・モジュール責務 (§4)・
  設定セクション一覧 (§6.2) はいずれも **AI 処理を含まない数え方**である。
* 文書全体の索引と履歴文書の読み方は `docs/README.md` を参照。
* 開発の決まり (日本語コメント / ハードコード禁止 / 実装前に設計 など) は `docs/CLAUDE.md`。
* 本書は 2026-05-31 の初版 (無音カット + テロップ + OP/ED 結合の 4 工程だけを扱う設計) を
  全面改訂したものである。初版との差分は付録 A にまとめた。

---

## 1. システム概要

### 1.1 目的

配信アーカイブから YouTube 向けの**フルテロップ切り抜き動画**を作る工程を自動化する
Windows デスクトップアプリ。利用者の操作は「素材を選ぶ → 実行 → 編集画面で直す → 決定」の
4 手に収める。

### 1.2 提供する実行経路

アプリは 3 つの入口を持つ。いずれも最終工程 (Timeline レンダリング → 出力) を共有する。

| # | 経路 | 入口 | 入力 | 概要 |
|---|---|---|---|---|
| A | クリップ用 1 本編集 | メイン画面「クリップ用」タブ | 動画ファイル 1 本 | 正規化 → 無音検出 → 文字起こし → Timeline 編集 → 書き出し |
| B | アーカイブ切り抜き | メイン画面「アーカイブ切り抜き用」タブ | Twitch VOD (ログインして取得) またはローカル長尺動画 | 全長を採点して候補区間を選び、クリップ単位に前処理 → 一括編集 → 結合して 1 本出力 |
| C | 編集の再開 | 各タブの「続きから」 | 保存済みプロジェクト JSON | 素材を復旧して Timeline 編集 → 書き出し |

付随機能として **縦動画プロジェクトの作成** (経路 A/B の Timeline から派生) と
**DaVinci Resolve 出力** (`.fcpxml` + SRT サイドカー) がある。

このほかに **経路 D (AI 編集)** の実装があるが、既定オフで採否が未定のため
本文では扱わない (**付録 B**)。経路 D は経路 B の入口から分岐し、
素材の下ごしらえ以降は経路 B / C と同じ道を通る。

### 1.3 想定実行環境

* OS: Windows 11 (開発・配布の基準)
* Python: 3.14 (`docs/CLAUDE.md`)。開発端末では PySide6 を入れた 3.12 でも動作する
* GUI: PySide6 (Qt Widgets)
* 外部バイナリ: `ffmpeg.exe` / `ffprobe.exe` — **同梱**し `ffmpeg.executable` で解決する
  (配布既定 `ffmpeg/ffmpeg.exe`。PATH には依存しない)
* 音声認識: faster-whisper (**CPU 実行に統一**。CUDA ランタイムは同梱しない)
* 任意の外部 CLI: `twitch-dl` (VOD / チャット取得)
* 任意のモデル: ONNX 人物検出 (`models/yolox_tiny.onnx`。ぼかしの追従補助)
* サーバー: Stretheus API (`api.base_url`) — ログイン・ポイント・課金・ログ送信

### 1.4 非機能要件

* **設定の外部化**: 可変値はすべて `src/settings/setting.json`。ハードコード禁止。
  既定値の唯一の出どころは `settings_window.DEFAULT_SETTINGS` (§6)
* **後方互換**: 欠落キーは起動時に既定で補完する。既存利用者の値は温存する (§6.4)
* **オフライン耐性**: API へ到達できなくても編集・書き出しは完走する。
  ログ送信・課金情報は縮退する (§7)
* **既定で軽い**: 機能が無効なら重い依存を import しない (例: `blur.enabled=false` なら
  onnxruntime を触らない)
* **進捗の可視化**: FFmpeg 実行はすべて `run_ffmpeg_progress` 経由 (§3.7)
* **依存を増やさない**: 追加ライブラリは原則入れない。ゴミ箱送り・DPAPI・HTTP は
  標準ライブラリ (`ctypes` / `urllib`) で実装する

---

## 2. 全体構成

### 2.1 パッケージ構成

```
src/
├── main.py                 CLI エントリ (1本/一括。GUI を伴わない実行)
├── version.py              アプリバージョン (.iss と一致させる)
├── exceptions.py           例外階層 (§8)
├── pipeline/               経路 A/C のオーケストレーション
│   ├── pipeline_runner.py    run_pipeline / run_from_project
│   └── pipeline_context.py   工程間で受け渡す状態 (中間パス・進捗・コールバック)
├── modules/                単機能の処理 (FFmpeg / Whisper を叩く層)
│   ├── ffmpeg_runner.py      FFmpeg 実行・ffprobe・可用性確認
│   ├── loudness_normalizer.py EBU R128 2 パス正規化
│   ├── volume_analyzer.py    発話区間の最低 dB 実測 (カット閾値の初期値)
│   ├── silence_cutter.py     無音検出 / 編集点算出 / 実カット
│   ├── subtitle_generator.py 音声認識 → ASS 生成 → 焼き込み
│   ├── subtitle_animation.py テロップの動き (キーフレーム・ASS タグ・時刻ごとの状態)
│   ├── speaker_filter.py     話者照合によるテロップの絞り込み
│   ├── comment_decor.py      コメント字幕の背景ボックス・アイコンの幾何
│   ├── font_advance.py       フォントの送り幅 (折り返し計算の実測)
│   ├── blur_overlay.py       ぼかしマスクの焼き込み
│   ├── watermark_overlay.py  透かしの焼き込み
│   ├── output_profile.py     出力キャンバス (縦横・寸法) の解決
│   ├── concat_processor.py   OP / ED 結合 (従来フロー用)
│   └── output_writer.py      最終ファイル配置・検証
├── timeline/               編集情報の唯一のソース (Qt 非依存)
│   ├── model.py              Timeline / Track / Clip / SubtitleClip / AudioClip / SoundClip
│   ├── project_io.py         プロジェクト JSON の読み書き・検証・移行
│   ├── builder.py            編集点 + 認識結果 → Timeline 構築
│   ├── vertical_builder.py   横 Timeline → 縦 Timeline
│   ├── commands.py           編集操作 (Command) と Undo/Redo
│   ├── clipboard.py          ノードのコピー/貼り付け
│   ├── compositor.py         合成フィルタ断片の唯一の計算元 (出力とプレビュー共通)
│   ├── sound_mix.py          SE (効果音) の混ぜ方の唯一の計算元 (出力/プレビュー共通)
│   ├── renderer.py           Timeline → FFmpeg → 動画
│   ├── proxy_render.py       プロキシ (低解像度タイル) 生成
│   ├── crop.py               縦動画の切り抜き指定
│   ├── timemap.py            元動画時間 ↔ Timeline 時間の写像
│   ├── subtitle_style.py     テロップ見た目の優先順 (クリップ > 役割 > 既定)
│   ├── frame_source.py       プレビュー用フレーム取得 (PyAV / ffmpeg)
│   ├── audio_source.py       プレビュー用音声チャンク
│   ├── media_probe.py        素材の種別・尺・寸法判定
│   ├── media_recovery.py     保存済みプロジェクトの素材復旧
│   └── media_sidecar.py      正規化済み音声のサイドカー
├── archive/                経路 B (VOD 採点 → 切り抜き)
│   ├── twitch_auth.py        Twitch OAuth・所有判定・ストリームマーカー取得
│   ├── twitch_source.py      twitch-dl ラッパ (VOD / チャット)
│   ├── vod_range.py          VOD の一部区間だけの取り直し
│   ├── vod_retention.py      取得 VOD の寿命管理
│   ├── vod_rebase.py         Timeline 素材を元 VOD へ張り替え
│   ├── legacy_cache.py       旧版が残したキャッシュの回収
│   ├── work_dir_move.py      取得データの置き場の検証・移動・パス張り替え
│   ├── features.py           採点用の特徴抽出 (音量 / 無音率)
│   ├── comment_source.py     チャットの正規化・セル集計
│   ├── marker_source.py      ストリームマーカー → 強制セクション
│   ├── scoring.py            方式 A 採点・窓積分・上位区間の選択
│   ├── pipeline.py           採点オーケストレーション
│   ├── clip_writer.py        クリップの前処理 → 一括レビュー → 焼き込み → 結合
│   ├── intro_source.py       イントロカードの素材 (開始前バッファ) 用意
│   ├── timeline_builder.py   複数クリップを 1 本の Timeline へ
│   ├── project_resume.py     アーカイブ用プロジェクトの再開
│   ├── cut_origin.py         切り出し素材 → 元 VOD の座標変換
│   └── config.py             archive セクションの読み出し
├── blur/                   トラッキングぼかし (指定・追従・マスク生成)
├── export/                 DaVinci Resolve 出力 (FCPXML / SRT)
├── services/               サーバー連携 (HTTP は標準ライブラリのみ)
│   ├── api_client.py         Stretheus API クライアント (401 リフレッシュ 1 回)
│   ├── stretheus_auth.py     ログイン (OAuth 認可コード) と JWT 管理
│   ├── auth_store.py         JWT のローカル保存 (Windows DPAPI)
│   ├── device_id.py          未ログイン端末の識別
│   ├── points.py             ポイントの予約 / 確定 / 取消・透かし要否
│   ├── billing.py            サブスクリプション (Stripe) のファサード
│   ├── telemetry.py          ログを積む唯一の入口
│   ├── log_queue.py          ローカルキュー (waiting → sending → sent)
│   ├── log_sender.py         溜まったログの送信
│   ├── log_payloads.py       送信本文の組み立てとマスク
│   ├── login_check.py        疎通確認 CLI
│   └── seed_points.py        dev 環境へのデータ投入 CLI
├── gui/                    PySide6 の画面 (表示と入力のみ)
│   ├── main_window.py       メイン画面 (2 タブ + 残高 + サブスク + 言語 + 自動更新)
│   ├── archive_tab.py       アーカイブ切り抜き用タブ
│   ├── archive_result_window.py / score_graph_widget.py  採点結果画面・採点グラフ
│   ├── subtitle_editor_dialog.py / subtitle_preview_widget.py  字幕一覧・プレビュー
│   ├── volume_threshold_dialog.py  カット閾値の確認
│   ├── project_library_dialog.py / project_resume_row.py / project_thumbnail.py
│   ├── account_tab.py / subscription_window.py / points_indicator.py / billing_workers.py
│   ├── theme.py             デザイントークンの唯一の出どころ (QSS 生成)
│   ├── tutorial/            初回チュートリアル (§11)
│   │   ├── state.py          進行状態 (Qt 非依存) / registry.py  部品の名前表
│   │   ├── chapters.py       章と段の定義 (Qt 非依存) / overlay.py  暗転・穴・吹き出し
│   │   └── wizard.py         初回ウィザード / settings_tab.py  設定画面のタブ
│   └── timeline/            Timeline 編集画面 (view / controller / preview / ぼかし指定 ほか)
├── settings/
│   ├── setting.json         設定の実体
│   └── settings_window.py   設定画面 + DEFAULT_SETTINGS + load/save
├── i18n/                   日本語原文キーの対訳 (ja / en)
└── utils/                  logger / progress / disk / trash / workspace / updater / proc / stage_timer
```

### 2.2 レイヤと依存の向き

```
        [ gui/*  (PySide6) ]        表示と入力だけ。編集ロジックを持たない
                │ 呼ぶ
                ▼
  [ pipeline/* ] [ archive/* ] [ export/* ]      オーケストレーション
                │
                ▼
  [ timeline/* ] [ modules/* ] [ blur/* ]        Qt 非依存の処理層
                │
                ▼
  [ services/* ] [ utils/* ] [ i18n ] [ settings ]   基盤 (HTTP / ログ / 設定 / 文言)
```

* **GUI は `timeline.commands` 経由でしかモデルを変更しない**。これにより Undo/Redo が
  全操作へ一様に効き、CLI / テストからも同じモデルを扱える。
* **合成の計算は `timeline/compositor.py` だけが持つ**。出力 (renderer)・プレビュー
  (proxy_render / 高精度プレビュー) が同じ計算を共有するため「画面と出力がズレる」を防ぐ。
* **設定の読みは各パッケージの `config.py`** (`archive/config.py`・`blur/config.py`・
  `export/config.py`) に閉じる。欠落キーはそこで既定へ落とす。

---

## 3. 処理フロー

### 3.1 経路 A: クリップ用 1 本編集 (既定 = Timeline モード)

`silence_cut.mode = "edit_points"` かつ `timeline.enabled = true` のとき本経路になる
(`pipeline_runner.is_timeline_mode`)。進捗は **4 工程**。

```
[実行]
  │  入力の事前確認: ffprobe で読めるか / 作業先と出力先の空き容量 (general.min_free_space_gb)
  │  出力キャンバスの解決 (output_profile) → 以降の全工程が同じ寸法を見る
  │    素材等倍 (output_scale_mode="source")。上限枠は素材の向きで選ぶ
  │    (横は ffmpeg.output_*、縦は vertical.output_* / ver11 resolve2)。解決値は保存しない
  │  ログ送信の projectId 採番 (telemetry) → ポイント予約 (points.reserve)
  │  └ 透かしが入る場合は開始前に確認。やめれば消費せず中断
  ▼
[1] 音声解析・正規化        loudness_normalizer   EBU R128 2 パス (映像は -c:v copy)
  │
  ├─ 音量解析 + カット閾値の確認   volume_analyzer → GUI ダイアログ
  │     確定値は volume_analysis.last_cut_db へ保存し、無音検出の単一閾値とする
  ▼
[2] 無音検出 (実カットしない)  silence_cutter.detect_edit_points → 残す区間 (編集点)
  ▼
[3] 音声認識                 subtitle_generator.recognize_for_timeline
  │     残す区間の音声だけを faster-whisper へ渡す
  ▼
   Timeline 構築             timeline.builder.build
  │     V1: OP → 本編 (残す区間) → ED / A1: V1 にリンク / S1..: 役割別の字幕
  │     プロジェクト JSON を保存 (失敗しても実行は止めない)
  ▼
   Timeline 編集画面          TimelineEditorDialog (GUI 経路のみ)
  │     キャンセル → PipelineCancelled で中断 (異常終了ではない)
  │     CLI/ヘッドレスでは編集点をそのまま採用
  ▼
[4] Timeline レンダリング     timeline.renderer.render
  │     Step1 ベース映像の構築 (V1 抽出 → 連結。ギャップは render.gap_policy)
  │     Step2 オーバーレイ合成 (V2 以降を z_order 順に overlay / ぼかし / 透かし)
  │     Step3 字幕焼き込み (ASS 生成 → 焼き込み)
  ▼
   出力                      output_writer.run
        <元ファイル名>_edited.mp4 を general.output_directory へ (衝突時は連番)
        ラウドネスの検証・必要なら補正 (loudness.verify_output / correct_output)
  ▼
[完了]  ポイント確定 (points.commit) → 工程ごとの所要をログへ 1 行
```

### 3.2 経路 A': 従来フロー (実カット)

`silence_cut.mode = "physical"` または `timeline.enabled = false` のとき。進捗は **5 工程**。
Timeline を作らず、工程ごとに動画ファイルを作り替える。

```
[1] 音声解析・正規化 → (カット閾値の確認) → [2] 無音カット (実カット)
  → [3] フルテロップ生成 (認識 → ASS → 焼き込み。字幕一覧画面は subtitle.review_enabled)
  → [4] オープニング結合 → [5] エンディング結合 → 出力
```

* OP/ED は未設定 (`opening_enabled` / `ending_enabled` が false またはパス空) ならスキップ。
* 解像度/SAR 差は concat 前に scale/pad で揃える。

### 3.3 経路 C: 保存済みプロジェクトの再開

`pipeline_runner.run_from_project`。進捗は **2 工程** (素材の復旧 / レンダリング)。

```
プロジェクト JSON 読込 (検証は後回し)
  → 種別判定: アーカイブ用なら専用経路へ案内して中断
  → 素材の復旧 (media_recovery): 中間ファイルが消えていれば元動画から作り直す。
       見つからない素材は再リンク画面へ (timeline.project.missing_media_policy)
  → 検証 (project_io.validate)
  → Timeline 編集画面 (mode="resume") → レンダリング → 出力
```

* 自動保存 (`*.autosave.json`) が残っていれば復元を提案する。保存先は本体の
  プロジェクトファイルのまま。
* 再開でも出力は 1 本できるため、通常実行と同じくポイントを予約する。

### 3.4 経路 B: アーカイブ切り抜き

```
[入力]  Twitch VOD URL (ログイン → 所有判定 → twitch-dl download / chat json)
        またはローカル長尺動画 (+ 任意のチャット JSON)
  ▼
[採点]  archive.pipeline.analyze
        ① 特徴抽出 (features): セル (slide_sec) 単位の音量 / 無音率 — 全長 1 パス
        ② コメント集計 (comment_source): ｗ数・コメント数・急増ボーナス
        ③ 方式 A 採点 (scoring): 感情点 × 重み + コメント点 × 重み → 窓 (window_sec) 積分
        ④ ストリームマーカー (marker_source) を「必ず残す区間」として合流
        ⑤ 上位区間の選択 (archive.scoring.top_n。既定 10)
  ▼
[前処理] clip_writer.prepare_one_clip をクリップごとに
        区間切り出し (cut_region) → 正規化 → 無音カット/編集点 → 文字起こし
        → クリップ単位の Timeline を用意 (archive/timeline_builder)
  ▼
[一括レビュー] ArchiveResultWindow / ArchiveTimelineDialog
        採点グラフ・クリップ選択・字幕編集・テーマ (イントロカード) 入力・
        セクション追加 (元 VOD の区間を取り直して挿入。無音カットの有無は
        追加ダイアログのチェックで区間ごとに決める。チェックを外すと、
        既存セクションの無音カットの穴も既存素材から戻して連続にする) ・使用可否
  ▼
[書き出し] clip_writer.write_clips
        クリップごとに 字幕焼き込み → テーマ有りはイントロカード + 左上タグ
        → archive.combine.enabled なら 1 本へ結合 (規格が揃えばストリームコピー)
  ▼
[出力]  archive_<元名>_clip<N>_<開始>-<終了>.mp4 と結合 1 本
        ポイントは「1 回の出力操作につき 1 予約」(出力本数に依らない)
```

* 取得した VOD は既定 (`archive.download.keep_vod = false`) でプロジェクトが
  自己完結した時点でゴミ箱へ送る (1 本 10〜25GB を抱えさせない)。
  後から区間を足すときは `vod_range` が**必要な区間だけ**取り直す。

* 取得データの置き場 (`archive.download.work_dir`) は設定画面「アーカイブ」タブで
  変えられる (ver17)。一般タブの「作業フォルダ」(`general.work_directory`) とは
  **別物**で、VOD・断片キャッシュ・チャット・Twitch のトークンはこちらに置かれる。
  置き場を変えるときの決まりは `archive/work_dir_move.py` が持つ。

  | 場面 | ふるまい |
  |---|---|
  | 欄の値 | 解決後の絶対パスを出す。空・既定と同じなら相対 `archive_work` へ畳んで保存する |
  | 中身がある | 「移す / 移さない / やめる」を尋ねる (無断で移さない・消さない) |
  | 移す | 同一ドライブは `os.replace`、別ドライブはコピー → 照合 → 元をゴミ箱。**元を先に消さない**。中止すれば巻き戻す |
  | 断片キャッシュ `cache/` | 移さずゴミ箱へ (取り直せる・48GB 級になりうる) |
  | 移したあと | 履歴 (`recent` / `recent_archive`)・`library.extra_dirs`・プロジェクト JSON 内の素材パスを張り替える |
  | 移さない | `work_dir_previous` に旧パスを覚え、`legacy_cache_checked` を false へ戻して次回起動で回収を尋ねる |
  | 実行中 | 変更しない (書いている途中のファイルが行方不明になるため) |

  Twitch のトークンだけは「移さない」を選んでも引き継ぐ
  (`config._migrate_token` が `work_dir_previous` → `legacy_work_dir` の順に探す)。

* 区間の取り直し (`vod_range`) は **MPEG-TS (`.ts`) と fMP4 (`.mp4`) の両方**を扱う
  (error 20261118)。twitch-dl のキャッシュに残る 2 つのプレイリストは役割が違う。

  | ファイル | 中身 | 用途 |
  |---|---|---|
  | `playlist.m3u8` | VOD 全体 (`#EXT-X-TWITCH-TOTAL-SECS` 付き) | **位置の確定**。EXTINF 累積で素材の原点を決める |
  | `playlist_downloaded.m3u8` | 取得分だけ (ローカル名 / `#EXT-X-MAP` 保持) | **連結**。fMP4 のとき ffmpeg へ渡す |

  連結方法は `archive.section_add.refetch.segment_join` (既定 `auto`) で決まる。
  `auto` は `.ts` のみなら concat デマルチプレクサ、fMP4 を含むなら
  `playlist_downloaded.m3u8` を HLS デマルチプレクサへ渡す
  (fMP4 の断片は `#EXT-X-MAP` の init セグメントと組にしないと読めない)。
  `concat` / `playlist` で固定もできる (Twitch 側の仕様変更時の退避用)。

### 3.5 縦動画プロジェクト

Timeline の V1 クリップ右クリック →「縦動画プロジェクトを作成」。
選んだクリップを 0 秒起点へ詰め直し、縦キャンバス (既定 1080x1920 / `vertical.*`) の
**クリップ用プロジェクト**として保存する。切り抜きは動画を作らず
`crop` 指定として持ち、書き出し時に FFmpeg の crop で適用する。
素材は元動画へ張り替えるため、作成後も開き直せる。

### 3.6 DaVinci Resolve 出力

Timeline 編集画面 / 字幕一覧 / アーカイブ結果画面の「DaVinci Resolve 出力」から
`export/resolve_export.py` を呼ぶ。編集点・字幕・スタイルを集めて FCPXML
(`export.resolve.format` / `fcpxml_version`) を生成し、必要なら SRT サイドカーも書く。
読み取り専用の追加機能であり、失敗 (`ExportError`) はパイプライン本体へ影響させない。
ポイントの出力種別は `resolveProject`。

### 3.7 進捗表示

* FFmpeg は **必ず** `utils/progress.run_ffmpeg_progress` 経由で起動する
  (`modules/ffmpeg_runner.execute` が唯一の呼び出し元)。
  `-progress pipe:1` を読み、`total_duration` から比率を出す。
  無応答が `ffmpeg.progress_timeout_sec` を超えたら打ち切る。
* 工程の粒度は `PipelineContext.begin_step / end_step` が持ち、
  工程内の細かい進捗は `progress_subcallback` で加算する。
* 工程ごとの所要は `utils/stage_timer` が 1 行のログへまとめる。
* GUI (windowed) から子プロセスを起動するときはコンソール窓を出さない (`utils/proc`)。

---

## 4. モジュール責務一覧

### 4.1 パイプライン

| モジュール | 責務 |
|---|---|
| `pipeline_runner` | 経路 A/C の工程順、ポイント予約・確定、ログ送信、例外の集約 |
| `pipeline_context` | 入力/中間/出力パス、設定、進捗コールバック、Timeline、透かし要否の保持と後始末 |
| `output_profile` | 入力の表示寸法から縦横を判定し、出力キャンバスを 1 回だけ解決。解決値は**実行用コピーにだけ**書き戻し、保存の出口で剥がす (ver11 resolve2) |
| `output_writer` | 最終ファイル名の解決 (`_edited`、衝突時連番) と配置、ラウドネス検証 |

### 4.2 音声・映像処理

| モジュール | 責務 |
|---|---|
| `loudness_normalizer` | Integrated/TP/LRA を `loudness.*` の目標へ 2 パス正規化。映像はコピー |
| `volume_analyzer` | 発話候補区間を測り「発話区間の最低 dB」を出す (閾値ダイアログの初期値) |
| `silence_cutter` | `silencedetect` → 残す区間の算出。実カット (`extract_mode` / `batch_size`) と編集点算出の両方 |
| `subtitle_generator` | 音声認識 (faster-whisper) → テロップ単位の整形・折り返し → ASS 生成 → 焼き込み。モデルの保持と解放 |
| `subtitle_animation` | テロップの動き (震える・発光登場・ポヨンなど 12 種 + Fade) の唯一の計算元。キーフレーム・ASS タグ・時刻ごとの状態 (焼き込みとプレビュー共通) |
| `speaker_filter` | 話者照合でゲーム内音声由来のテロップを落とす (`subtitle.speaker_filter`) |
| `comment_decor` | コメント字幕の背景ボックス・アイコンの幾何 (プレビューと焼き込みの唯一の計算元) |
| `font_advance` / `gui/timeline/font_metrics` | フォントファイルから送り幅・縦メトリクスを読み、libass と同じ折り返しを再現 |
| `blur_overlay` / `blur/*` | 囲んだ場所を追いかけてマスク動画を作り、`alphamerge` で焼き込む |
| `watermark_overlay` | 透かしの描画 (`watermark.*`)。入れるか否かはサーバーの応答だけで決まる |
| `concat_processor` | OP/ED の結合 (従来フロー)。解像度/SAR を揃えてから concat |
| `ffmpeg_runner` | コマンド組み立て・実行・ffprobe (寸法 / 尺)・同梱 FFmpeg の可用性確認・**GPU エンコーダの採否と `-crf` の読み替え・失敗時の CPU 再試行** |
| `utils/hwaccel` | **GPU (ハードウェアエンコーダ) が使えるかの判定と、CPU との速さ比べ**。画面アダプタをレジストリから読み、候補を 6 フレームだけ実エンコードして確かめる (書き出しの直前に自動で 1 回)。「PC性能判定」ではさらに 1080p60 の 10 秒を GPU と CPU で書き出して速いほうを採る。結果は `ffmpeg.hardware_probe` に覚える | 
| `gui/hwaccel_probe_dialog` | 「PC性能判定」のモーダル。ワーカースレッドで測り、4 段の進捗と中止を出す。設定画面と初回ウィザード W5 の双方から呼ぶ |

### 4.3 Timeline

| モジュール | 責務 |
|---|---|
| `model` | Timeline / Track / Clip / SubtitleClip / AudioClip / SoundClip / MediaRef / Transform |
| `project_io` | JSON の保存・読込・検証・移行 (`SCHEMA_VERSION = 1`)、種別判定 (clip / archive) |
| `builder` / `vertical_builder` / `archive/timeline_builder` | 編集点と認識結果から Timeline を組む (横 / 縦 / 複数クリップ) |
| `commands` | 全編集操作を Command として実装し CommandStack に積む (Undo/Redo) |
| `compositor` | クロップ・正規化・オーバーレイ・字幕・ぼかし・透かしの配置計算の唯一の置き場 |
| `sound_mix` | SE (効果音) の区間計算と amix の唯一の置き場 (出力・プレビュー・プロキシ共通) |
| `renderer` | ベース連結 → 合成 → 焼き込み → SE ミックスで書き出す。A/V 同期の実測対策を持つ |
| `proxy_render` / `gui/timeline/proxy_manager` | 確認用プロキシをタイル単位で作り、キャッシュする |
| `timemap` | 元動画時間 ↔ Timeline 時間の写像 (プレビューと字幕配置) |
| `media_recovery` / `media_sidecar` | 消えた中間ファイルの作り直しと、正規化済み音声の保存 |

### 4.4 サービス・基盤

| モジュール | 責務 |
|---|---|
| `services/api_client` | ベース URL 結合・JSON 送受信・Bearer 付与・401 で 1 回リフレッシュ・`ProblemDetails` の例外化 |
| `services/stretheus_auth` / `auth_store` / `device_id` | ログイン、JWT の DPAPI 保存、未ログイン端末の識別 |
| `services/points` | 出力 1 回につき予約 → 成果物完成で確定 / それ以外で取消。透かし要否はサーバーの応答のみ |
| `services/billing` | Stripe Checkout / カスタマーポータルの起動と加入状態の取得。カード情報は扱わない |
| `services/telemetry` → `log_payloads` → `log_queue` → `log_sender` | ログを積む / 本文を作る / ローカルキューに置く / 低優先度で送る |
| `utils/logger` | ファイル + コンソールのロガー (日付別・ローテート) |
| `utils/disk` / `workspace` / `trash` | 空き容量の判定、作業フォルダの残骸整理、ゴミ箱送り (SHFileOperationW) |
| `utils/updater` | GitHub Releases を見てインストーラを取得・起動 (失敗は静かにスキップ) |
| `i18n` | 日本語原文をキーとする `tr()`。`ui.language` で ja / en を切替 |
| `gui/theme` | デザイントークンの唯一の出どころ。QSS と自前描画の両方へ同じ値を供給 |

---

## 5. 主要クラス・データモデル

### 5.1 PipelineContext

工程間で受け渡す唯一の状態。

```
PipelineContext
 ├─ input_path / working_dir / output_path
 ├─ settings                    実行用にコピーした設定 (キャンバス解決済み)
 ├─ progress_callback(ratio, label) / total_steps / current_step
 ├─ begin_step() / end_step() / progress_subcallback
 ├─ current_video_path()        直前の工程が作った動画
 ├─ asr_audio_path() / build_asr_audio()   認識・プレビュー用の音声
 ├─ timeline / project_path / project_created_at
 ├─ output_profile              {is_portrait, orientation, width, height}
 ├─ project_id                  ログ送信の単位
 ├─ watermark_required          透かしを焼くか (サーバーの応答由来)
 └─ cleanup()                   中間ファイルの後始末
```

コールバック (GUI 経路のみ注入。未注入なら自動で進む):
`subtitle_review_callback` / `volume_analysis_callback` / `timeline_review_callback` /
`blur_failure_callback` / `watermark_confirm_callback` / `media_relink_callback`。

### 5.2 Timeline モデルとプロジェクト JSON

```
Timeline
 ├─ width / height / orientation      出力キャンバス
 ├─ tracks[]
 │    ├─ V1  ベース映像 (OP / 本編の残す区間 / ED)。最背面固定
 │    ├─ V2+ オーバーレイ映像・画像 (z_order)
 │    ├─ A1  V1 にリンクした音声 (独立した時刻を持たない)
 │    ├─ S1.. 字幕 (役割別。既定 3 トラック / 最大 timeline.subtitle_tracks.max_tracks)
 │    └─ SE1.. SE (効果音)。固有の時刻と音量 (gain_db) を持つ独立したノード
 │             (最大 timeline.sound_tracks.max_tracks / ver12 resolve1)
 ├─ source                            元動画・編集点メタ・ぼかし指定・crop 指定
 └─ 各 Clip: MediaRef (素材と素材内時刻) + Transform (位置・大きさ) + use フラグ
```

* プロジェクト JSON は `schema_version = 1`。未知の版は読まずに `TimelineError`。
  古い版は読込時に移行する。
* 種別はファイル名の接尾辞で決まる (`timeline.project.archive_suffix` = `.archive`)。
  クリップ用とアーカイブ用は復旧も書き出しも異なるため、取り違えはここで弾く。
* 追従ぼかしの結果は重いので JSON へ入れず、`blur/store.py` が別ファイルへ持つ
  (Undo のたびの deepcopy を避けるため)。

### 5.3 テロップの文字色の決定順 (`timeline/subtitle_style.py`)

焼き込み・プレビュー・Resolve 出力がすべてこの 1 か所から引く (式を 3 か所へ書くと
「プレビューだけ色が効く」食い違いが起きるため)。

1. **クリップ個別**の色 (`SubtitleClip.color`) — 利用者が 1 本だけ変えた色
2. **トラックの既定色** (`Track.color`) — トラックヘッダの色見本で決めた色 (ver9 resolve13)
3. **役割の色** (`subtitle.own_subtitle_color` / `sub_subtitle_color` / `comment_subtitle_color`)
4. フォールバック (配信者色)

役割そのものは**載っているトラックが決める**一方通行で、編集画面の「役割」コントロールは
既定で出さない (`timeline.subtitle_tracks.role_control_enabled = false`)。
フォント・サイズ・配置は `subtitle.*` を既定とし、縦動画では `vertical.*` が上書きする。

### 5.4 テロップのアニメーション (`modules/subtitle_animation.py`)

テロップ 1 本ごとに動きを付けられる (ver12 resolve2 / resolve2-add)。種類は Timeline 編集画面の
インスペクタ (本文と同じ欄) で選び、`SubtitleClip` の項目として保存される。

| 項目 | 値 | 意味 |
|---|---|---|
| `animation` | `""` / `shake` / `glow_in` / `tsukkomi` / `glow_blur` / `shock1` / `shock2` / `shine` / `poyon` / `dive_tsukkomi` / `double_jump` / `black_blur_zoom_in` / `black_blur_zoom_out` | 動きの種類 (`""` = 動かさない)。画面の名前は震える / 発光登場 / つっこみ / 発光ブラー / 衝撃1 / 衝撃2 / ぴかっと / ポヨン / 飛び込みツッコミ / 2回ジャンプ / 黒ブラー拡大 / 黒ブラー縮小。廃止した値 (`word_pop` / `bounce` / `big_word` / `clip_in` / `glow_wipe` / `wave` / `ez_from_right` / `ez_from_left`) は読み込み時に `""` になる |
| `fade_in` / `fade_out` | bool | フェード (種類と併用できる) |
| `emphasis` | str | 廃止した Word Pop 用。旧プロジェクトの値を落とさないよう読み書きだけ残す (画面には出さない) |

旧版の Word Pop / Bounce / Big Word は ver12 resolve2-add で廃止した。旧プロジェクトの値は「なし」で開く。

* **計算元は `modules/subtitle_animation.py` だけ**。動きはすべて**キーフレーム**
  (時刻と状態 = ずれ・拡大・回転・ぼかし・不透明度・白/黒への寄せ・縁の太り・表示範囲)
  で表し、`spec()` が 1 か所で作る。焼き込み (`subtitle_generator.build_subtitle_file`) と
  プレビュー (`gui/timeline/preview_items.SubtitleOverlayItem`) の両方が同じキーを引く。
* ASS では**キーの区間ごとに 1 イベント**にし、位置は `\move`、それ以外は `\t` で補間させる。
  1 本のテロップは層の重ね (衝撃1 の光の箱・衝撃2 の残像・ぴかっとの光の帯)。
  フェードは区間ごとに点滅しないよう、テロップ開始からのずれを引いた `\fade` (7 引数) で掛ける。
* 拡大・回転の中心を合わせるため、動きを付けたテロップは基準点を上下中央 (`\an4〜6`) へ移す
  (塊の高さ = 行数 x Fontsize / libass で実測)。動き終わりは動きなしと同じ位置。
* 発光・黒ブラーの色は `subtitle_generator.animation_base()` (個別色 → 役割の色) から計算する。
* 動きを付けていないテロップは分岐へ入らないため、**ASS は従来と完全に同一**。
* 効かない組み合わせは黙って崩さず落とす: コメント役割は**フェードのみ**
  (背景の箱とアイコンが動きに追従できない)。震えるは `max_events_per_clip` を
  超えないよう刻みを粗くする。
* DaVinci Resolve 出力 (FCPXML) には動きを書けないため、書き出し前に知らせる。
* プレビューは**動きが付いたテロップだけ** paint をやり直す (アイテムは作り直さない)。
  `timeline.preview.subtitle_animation = false` で「動き終わった状態」の静止表示へ戻せる。
* 動きの量 (時間・大きさ・ぼかし・上限) は `subtitle.animation.*`、
  画面側の出し方は `timeline.subtitle_animation.*`。

---

## 6. setting.json 定義

### 6.1 原則

* 可変値はすべて `src/settings/setting.json`。**既定値の唯一の出どころは
  `settings_window.DEFAULT_SETTINGS`** であり、`setting.json` だけに書いた新キーは
  `load_settings → save_settings` で消える。新しい設定を足すときは必ず両方を直す。
* `load_settings(persist_new_keys=True)` が起動時に欠落キーを既定で補完し、一度だけ書き戻す。
* **配布物に同梱する `setting.json` は `DEFAULT_SETTINGS` から生成する** (`main_window.spec` /
  2026-12-27)。開発端末の `src/settings/setting.json` はビルドの入力にならないため、
  そこを書き換えても利用者へは届かない。**配りたい既定は DEFAULT_SETTINGS へ書く。**
* **実行時にだけ決まる値は保存しない。** 出力キャンバスの解決値
  (`ffmpeg.output_width/height/output_fps` の上書きと `output_reference_height`) は
  `apply_canvas_to_settings` が実行用コピーへ書くもので、`save_settings` が
  `output_profile.without_runtime_canvas` で剥がしてから書き出す (ver11 resolve2)。
  パイプラインは解決済みコピーを編集画面へ渡し、画面は閉じるときに設定を丸ごと保存するため、
  **保存の出口 1 か所で守る**。守りを外すと「その 1 本のための寸法」が上限枠として焼き付き、
  以降の出力が極端に縮む (実測: 縦素材 1 本で 1920x1080 の VOD が 606x340 になった)。
  過去に焼き付いた設定は `_migrate_runtime_canvas` が起動時に 1 度だけ直す。
* 設定画面に出さない項目がある (モデルのパス・しきい値・互換フラグなど)。
  それらは `setting.json` を直接編集して調整する。

### 6.2 セクション一覧 (全 20)

| セクション | 内容 | 主な利用者 |
|---|---|---|
| `general` | 入出力フォルダ、OP/ED とその有効フラグ、自動更新、作業フォルダ、必要空き容量、残骸の掃除 | 全経路 |
| `subtitle` | 言語・役割色・フォント・折り返し・ASS スタイル・コメント装飾・アニメーション (`animation.*`)・Whisper パラメータ・テロップ分割結合・語彙/置換・話者照合 (約 120 キー) | 認識〜焼き込み |
| `silence_cut` | 有効/無効、`mode` (`edit_points` / `physical`)、閾値、最小無音長、フェード、抽出方式 | 無音カット |
| `volume_analysis` | 解析の有無・測り方 (`metric` / `percentile`)・確定カット閾値 `last_cut_db` | 閾値確認 |
| `loudness` | 目標 I / TP / LRA、2 パス、出力の検証と補正 | 正規化 |
| `preview` | 字幕プレビュー (尺・寸法・プリセット・音声) | 字幕一覧画面 |
| `timeline` | 編集画面の全設定 (プロジェクト・トラック・SE トラック・文字寄せ・アニメーション・ショートカット・プレビュー・プロキシ・波形・UI 寸法・ヘルプ) | Timeline |
| `ffmpeg` | 実行ファイルのパス、コーデック、出力寸法/FPS、品質プロファイル、進捗タイムアウト、**GPU 書き出し** (`hardware_encode` / `hardware_scope` / `hardware_probe` / `hardware_quality` / `hardware_measure`) | 全 FFmpeg 実行 |
| `vertical` | 縦動画のキャンバス・字幕配置・切り抜き (crop) の既定 | 縦動画 |
| `logging` | ログの出力先とレベル | 全体 |
| `archive` | 取得 (twitch-dl)・**取得データの置き場** (`download.work_dir`)・認証・採点 (方式 A の重み)・マーカー・区間追加・見積り・クリップ処理・結合・イントロカード | 経路 B |
| `export` | DaVinci Resolve 出力 (形式・字幕モード・座標系) | Resolve 出力 |
| `api` | Stretheus API のベース URL とタイムアウト | services |
| `watermark` | 透かしの大きさ・不透明度・位置 | 出力 |
| `points` | 残高の更新間隔・サブスク状態のキャッシュ | ポイント |
| `billing` | 課金設定のキャッシュ・反映待ちのポーリング | サブスク |
| `telemetry` | ログ送信の有無・保持日数・キュー上限・送信間隔 | ログ送信 |
| `blur` | 機能の有効/無効、UI 表示、検出モデル、追従、描画、編集画面 | ぼかし |
| `ui` | 言語・テーマ・アクセント・ガラスの不透明度・背景・メイン画面の寸法 | 画面全体 |
| `tutorial` | 初回チュートリアル (有効/自動表示・章ごとの ON/OFF・コーチマークとウィザードの寸法) と**進行状態** `tutorial.state` (ウィザード完了・スキップ・完了した章・予約した章) | チュートリアル |

`setting.json` には上記のほかに **AI 処理のセクション** (`ai` / `comment_match`) が
あるが、採否が未定のため上の 20 には数えない (**付録 B.4**)。

### 6.3 経路の分岐に効く代表キー

| キー | 既定 | 効果 |
|---|---|---|
| `timeline.enabled` | `true` | false で Timeline を作らず従来フローへ |
| `silence_cut.mode` | `edit_points` | `physical` で実カット (従来フロー) |
| `silence_cut.enabled` | `true` | false で無音カットと閾値確認をスキップ |
| `archive.keep_rules.protect_silence_cut` | `true` | 「必ず残す区間」へ無音カットを掛けない (付録 B.8)。**保護区間を渡さない経路 (経路 A / 通常の 1 本編集) の挙動は変わらない** — `silence_cutter.build_keep_segments` は `protect` が空なら従来と同じ値を返す |
| `subtitle.enabled` | `true` | false でテロップ工程をスキップ |
| `subtitle.review_enabled` | `true` | 従来フローで字幕一覧画面を出すか |
| `subtitle.engine` | `whisper` | `none` または未導入で認識をスキップ (全体は継続) |
| `archive.download.work_dir` | `archive_work` | **取得データの置き場**。相対なら `%LOCALAPPDATA%\Stretheus` 基準、絶対ならそのまま (`config.resolve_work_dir`)。設定画面「アーカイブ」タブから変更でき、変更時は中身を移すかを尋ねる (ver17) |
| `archive.download.work_dir_previous` | `""` | 中身を移さずに置き場だけ変えたときの**直前の置き場** (絶対パス)。トークンの引き継ぎと、次回起動の回収確認に使う。回収した / 「残す」と決めたら空へ戻す |
| `archive.clip_pipeline.*` | — | 切り抜きで無音カット / 字幕レビュー / 音量ダイアログを通すか |
| `archive.combine.enabled` | `true` | クリップを 1 本へ結合するか |
| `archive.scoring.target_mode` | `remaining` | 候補の積み上げの目標尺を**残り枠**で決める (完成尺 − 利用者が名指しした区間 / 付録 B.10)。`absolute` で ver16 までの「完成尺そのまま」へ戻る |
| `archive.keep_rules.exclude_fixed` | `true` | 名指しされた区間の中には保護区間を作らない (もう残るため)。総量の上限 (`max_protect_ratio`) も「全長 − 名指しの区間」で数える |
| `archive.keep_rules.candidate_from_events` | `true` | **保護区間をそのまま候補にしない** (ver18 / 付録 B.11 の C2)。保護のレンジは 1 秒も変えず、機械が候補として差し出す形だけを変える。長い保護は中の山の芯だけを候補にする |
| `archive.keep_rules.candidate_max_sec` | `300` | 1 本の保護から候補にする秒の上限 (同)。これ以下の保護は従来どおり丸ごと 1 件 |
| `blur.enabled` / `blur.ui_enabled` | `true` / `false` | 機能そのものと、編集画面からの指定操作 |
| `export.resolve.enabled` | `true` | Resolve 出力ボタンを出すか |
| `telemetry.enabled` / `send_errors` | `true` / `false` | ログ送信の範囲 |

### 6.4 互換性方針

* `_merge_with_defaults` は**セクション単位の浅いマージ**で、既存のユーザー値を温存する。
  入れ子のキーは各 `config.py` が欠落時に既定へ落とす。
* 既定値を変えたいが既存利用者の値を温存したくない場合は、
  **移行フラグ**を足して 1 回だけ書き換える (`metric_migrated` / `ripple_delete_migrated` /
  `blackout_migrated` / `legacy_cache_checked` など)。
* 既存キーの意味・型は変えない。意味を変えるときは新しいキーを足す。
* **保存の出口で剥がす/守るもの** (`save_settings`)。画面は自分が読んだ設定を丸ごと
  保存するため、ここへ寄せないと「開いたままだった画面」が値を巻き戻す。
  - 実行時だけの出力キャンバス解決値は保存しない (ver11 resolve2 R2)。
  - チュートリアルの進行状態 `tutorial.state` は**ファイル側の現行値を採る**
    (ver15 resolve D3)。進行状態の書き込みは `save_tutorial_state()` が
    ファイルを読み直して `tutorial.state` だけ差し替える。

---

## 7. 外部連携

### 7.1 Stretheus API

* ベース URL の出どころは `services/config.py` の `_DEFAULT_BASE_URL` **1 箇所**。
  `setting.json` の `api.base_url` と環境変数 `STRETHEUS_API_BASE_URL` で上書きできる
  (優先順位: 環境変数 > `setting.json` > 既定)。環境変数は**凍結配布では無視**する。
  配布 `setting.json` は `main_window.spec` が空にして同梱するため、
  利用者は常に既定へ倒れる (sec2 N1)。
* 認証は OAuth 認可コードフロー (Twitch / Google)。未ログイン利用者も
  `POST /api/auth/device` で匿名 JWT を得てポイント制の対象になる。
* JWT は `%LOCALAPPDATA%\Stretheus\auth.dat` へ **DPAPI (CurrentUser)** で保存する。
  他端末へコピーしても復号できない。トークンはログへ出さない。
* 401 (`reauth_required`) はリフレッシュで回復しないため、呼び出し側がログインを促す。
  5xx / 接続失敗は `ApiOfflineError` として**機能を止めずに縮退**する。

主なエンドポイント: `/api/auth/*`、`/api/points`、`/api/points/reservations[/{id}/commit|cancel]`、
`/api/billing/{config,checkout-session,portal-session,subscription}`、
`/api/analytics/{sessions,projects,processing-logs,export-logs,events}`、`/api/errors`。

### 7.2 ポイントと透かし

* 出力操作 1 回につき `reserve` → 成果物ができたら `commit` → 失敗・中断・キャンセルは `cancel`。
* **透かしを入れるかはサーバーの応答だけで決める** (残高から推測しない)。
  透かしが入ると分かった時点で開始前に確認し、やめるなら消費せず中断する。
* 出力本数が何本でも、1 回の操作に対する予約は 1 つ (アーカイブ切り抜きを含む)。

### 7.3 ログ送信

* アプリ各所が呼ぶのは `telemetry` だけで、ここは**ネットワークも認証も触らない**。
  ファイルを 1 本書くだけなのでオフラインでも必ず成功する。
* 送信は `log_sender` が低優先度で行う (利用者の操作を妨げない / 停止要求に 1 件ごとに応じる)。
* 検証に通らない本文は**積む前に捨てる**。個人情報はマスクする。

### 7.4 Twitch

* `twitch_auth` が OAuth で利用者アクセストークンを得て、対象 VOD が本人のものか判定する
  (`archive.auth.owner_only`)。
* VOD とチャットの取得は `twitch-dl` に一本化 (`download` / `chat json`)。
  同梱 CLI → PATH → `python -m twitchdl` の順に解決する。
* ストリームマーカーは Helix から取得し、採点には混ぜず「必ず残す区間」として合流させる。

### 7.5 自動更新

`general.auto_update_check` が true なら起動時に GitHub Releases を確認し、新版があれば
インストーラを取得して起動する (通信は `urllib` のみ、失敗は静かにスキップ)。

**起動中のまま更新されると壊れる**ことへの備えを 3 つ持つ (error 20261229)。
PyInstaller onedir ではアプリのコード一式が `Stretheus.exe` の中にあり、Windows は
実行中の exe を上書きできないため、放っておくと「`_internal` だけ新版・コードは旧版」という
半端な状態で完了してしまう (更新ダイアログが毎回出る / 直したはずの不具合が直らない)。

| 仕掛け | 実体 | 役割 |
|---|---|---|
| 起動中の通知 | `updater.hold_app_mutex()` ↔ `AutoEdit.iss` の `AppMutex` | インストーラが「終了してください」を出せるようにする (名前は両方で一致させる) |
| 退避してから展開 | `AutoEdit.iss` の `StashRunningExe` / 展開後の存在検証 | 起動中でも新しい exe を置けるようにし、置けなければ**中止**する |
| 食い違いの検知 | `updater.find_broken_update()` ↔ `_internal/src/version.txt` (`main_window.spec` が同梱) | exe と同梱物の版がずれていたら案内を出し、更新チェックを止める |

---

## 8. エラー処理方針

### 8.1 例外階層 (`src/exceptions.py`)

```
AutoEditError
 ├─ ConfigError            設定不整合
 ├─ InputError             入力動画・プロジェクトが無い / 読めない
 ├─ FFmpegError            command / stderr_tail / returncode を保持
 ├─ DiskSpaceError         path / free / required を保持
 ├─ SubtitleError          テロップ生成
 ├─ PipelineCancelled      利用者の意図による中断 (異常終了ではない)
 ├─ ExportError            Resolve 出力固有の失敗
 ├─ TwitchError            ログイン / 所有判定 / twitch-dl
 ├─ TimelineError          モデル・プロジェクト JSON・編集の前提違反
 └─ ApiError               status / code / retry_after を保持
      ├─ ReauthRequiredError   401。再ログインが必要
      └─ ApiOfflineError       到達不能。オフライン扱いで縮退
```

### 8.2 方針

| 区分 | 方針 |
|---|---|
| 入力不正 | 工程へ入る前に ffprobe で読めるかを確かめ、読めない理由を名指しして中断 |
| 容量不足 | 作業先と出力先の両方を開始前に確認。足りなければ `DiskSpaceError` で即中断 (握り潰さない)。文言は**どの欄を直せばよいか**を名指しする (`disk.hint_for_label`: VOD 取得・区間取得 → アーカイブタブ「取得データの置き場」/ 作業フォルダ・出力先 → 一般タブの各欄 / ver17) |
| FFmpeg 失敗 | 戻り値 != 0 を `FFmpegError` にし、コマンドと stderr 末尾をログへ |
| OP/ED 未設定 | 例外にせずスキップして継続 |
| 正規化・字幕・プロジェクト保存の失敗 | 記録して**続行**する (出力が作れなくなる失敗ではない) |
| 利用者のキャンセル | `PipelineCancelled`。ポイントを戻し「中断」として記録する |
| API 到達不能 | `ApiOfflineError` として縮退。編集・書き出しは止めない |
| 想定外例外 | 最上位で捕捉・記録して再送出。GUI は対象ファイルと理由を添えて表示する |
| 中間ファイル | 成否に関わらず `finally` で後始末。異常終了の残骸は次回起動時に `utils/workspace` が掃除 |

---

## 9. ログ出力方針

* ライブラリは Python 標準 `logging` のみ。
* 出力先: コンソール + `<logging.log_dir>/autoedit_YYYYMMDD.log`
  (5MB x 5 世代でローテート)。`log_dir` は**カレントディレクトリ相対**のため、
  配布時はショートカットの作業フォルダか `logging.log_dir` を運用に合わせる。
* 形式: `%(asctime)s [%(levelname)s] %(name)s: %(message)s`
* レベルは `logging.level` (既定 INFO)。FFmpeg コマンド全文は DEBUG。
* 例外は `logger.exception` でスタックトレースごと残す。
* 工程ごとの所要は `utils/stage_timer` が書き出しの最後に 1 行でまとめる。
* サーバーへ送るログ (§7.3) とローカルログは別系統である。

---

## 10. 多言語化

* `i18n.tr("日本語原文", **kwargs)` が唯一の表示文言の入口。**日本語の原文そのものがキー**で、
  英語表示のときだけ `catalog_en` を引く。
* 原文を 1 文字でも変えたら `catalog_en` も直す。`i18n.missing_keys()` で未対訳を確認できる。
* 対応言語は `ja` / `en` (`ui.language`)。メイン画面右上で切り替えると画面を作り直さずに反映する。

---

## 11. 初回チュートリアル

初めて起動した利用者へ、**実際の画面の上で**使い方を案内する (ver15)。
3 つの層でできている。

| 層 | 実体 | 役割 |
|---|---|---|
| ① ウィザード | `gui/tutorial/wizard.py` | 初回だけ出る 5 枚のダイアログ (ようこそ / ログイン / 保存先 / 2 つの用途 / PC 性能判定)。最終頁で CPU と GPU の速さを一度だけ測る |
| ② コーチマーク | `gui/tutorial/overlay.py` | 本物の画面を暗転し、案内する部品だけ穴を空けて吹き出しを出す |
| ③ 設定タブ | `gui/tutorial/settings_tab.py` | 設定画面の「チュートリアル」タブ。章ごとにいつでも出せる |

### 11.1 章 (`chapters.py`)

段 (`Step`) は **Qt を知らないデータ**で書く。文言は `lambda: tr(...)` なので、
表示中に言語を切り替えてもその場で書き変わる。

| 章 ID | 章 | 段 | 画面 | 出るきっかけ |
|---|---|---|---|---|
| `clip` | クリップ用の使い方 | 5 | メイン画面 / クリップ用タブ | 初回に自動 |
| `archive` | アーカイブ切り抜き用の使い方 | 8 | メイン画面 / アーカイブ用タブ | 初回に自動 (`archive.enabled` が false なら出ない) |
| `settings` | 設定画面の使い方 | 7 | メイン画面 → 設定画面 | 初回に自動 (窓をまたぐ唯一の章) |
| `timeline` | Timeline 編集画面の使い方 | 14 | Timeline 編集画面 | **予約**。その画面を初めて開いたとき |
| `archive_timeline` | 切り抜き編集画面の固有機能 | 5 | 切り抜き編集画面 | **予約**。その画面を初めて開いたとき |

```
初回起動 (is_first_run)
  └ ウィザード W1〜W4
        ├ 最後まで見た → clip → archive → settings を続けて出す
        │                 timeline / archive_timeline は pending_chapters へ予約
        └ スキップ      → 何も出さない (skipped = true)

Timeline 編集画面 / 切り抜き編集画面の showEvent
  └ run_pending(章) … 予約があればその場で 1 回だけ出す (取り出したら予約は消える)
```

### 11.2 指し示す仕組み

* 画面側は `registry.register_targets({"clip.run_button": widget, ...})` で**部品を名前で登録**する
  (弱参照。登録するだけで見た目も挙動も変わらない)。
* `overlay.py` は対象の窓の子として 1 枚だけ作られ、
  `setMask(窓 − 穴 + 吹き出し)` により**穴の内側のクリックは本物の部品へ届く**。
* 対象が見つからない / 隠れている段は黙って飛ばす。
  これから開く画面を指す段 (設定画面) だけ `tutorial.overlay.target_wait_ms` まで待つ。
* 窓が閉じたら残りの段を予約へ戻し、次にその画面を開いたときに続きから出す。

### 11.3 進行状態

`setting.json` の `tutorial` 節に持つ (§6.2)。進行状態 `tutorial.state` だけは
**保存の出口でファイル側の現行値を採る** (§6.4)。設定画面を開いたまま章が進んでも、
その後の「保存」で進行状態が巻き戻らないようにするため。

| キー | 中身 |
|---|---|
| `enabled` / `auto_start` | 機能ごとの有効・初回の自動表示 (どちらも画面には出さない) |
| `chapters.<章 ID>` | 章ごとの ON/OFF (配布後に困った章だけ切れる) |
| `state.wizard_done` / `skipped` | ウィザードを最後まで見たか / 途中で降りたか |
| `state.done_chapters` / `pending_chapters` | 完了した章 / 予約した章 |
| `overlay.*` / `wizard.*` | 暗転の濃さ・穴の余白・吹き出しの幅など、見た目の寸法 |

初回かどうかは「まだ見ていない」だけでは決めない。更新で入った既存利用者にも
`tutorial.state` は新しいキーとして足されるため、**使った痕跡**
(保存先の設定・プロジェクトの履歴など) があれば初回とは見なさない。

---

## 12. 配布・リリース

* PyInstaller の **onedir** で `Stretheus.exe` を作り (`src/main_window.spec`)、
  Inno Setup のダウンローダ型インストーラ (`installer/AutoEdit.iss`) で配る。
* バージョンは `src/version.py` と `installer/AutoEdit.iss` の `MyAppVersion` を**必ず一致**させる。
* FFmpeg / ffprobe は同梱する (PATH 非依存)。CUDA ランタイムは同梱しない (CPU 実行に統一)。
* 同梱物のライセンス表記は `tools/collect_licenses.py` で `licenses/` を作り直して同梱する。
* 詳細手順は `docs/HowToRelease.md` と `installer/README.md` (後者が正典)。

---

## 13. テスト方針

* フレームワークは**標準 `unittest`** のみ。実行は `python -m unittest discover -s tests`。
* ネットワーク・GUI の実操作・実際の FFmpeg 実行には依存させない
  (API クライアントや時間待ちは差し替え、FFmpeg はコマンド組み立ての検証に留める)。
* テストは「どの要望・どの障害に対する振る舞いか」をファイル先頭のコメントに書く。
* 設計とテストの対応、および不足している観点は `docs/design/test_matrix.md` を参照。

---

## 14. 既知の未解決事項

| # | 項目 | 現状 |
|---|---|---|
| 1 | `cut_region` のフレーム精度 | 切り出しは `-c copy` のためキーフレーム境界に丸められる。後回しと判断済み |
| 2 | 「TOP5」という呼称 | 既定は `archive.scoring.top_n = 10`。コード内コメントと一部履歴文書に TOP5 の呼称が残る |
| 3 | `subtitle.broadcast_style` | 初版設計にあった「ソロ / 複数人」は現行の設定に存在しない。役割色 + 話者照合が代替している |
| 4 | 設定画面に出ない設定 | モデルのパス・互換フラグなど、`setting.json` を直接編集する項目がある |
| 5 | `docs/third_party_licenses.md` | ver5 resolve2 §5.10 で計画されたが未作成。現状は `licenses/` と `tools/license_manifest.json` が実体 |

---

## 付録 A. 初版設計 (2026-05-31) からの主な変更

| 初版の記述 | 現行 |
|---|---|
| 4 工程 (無音カット → テロップ → OP → ED) の 1 経路のみ | 3 経路 (1 本編集 / アーカイブ切り抜き / 再開) + 縦動画 + Resolve 出力 |
| `modules/` 7 ファイル構成 | `pipeline` / `modules` / `timeline` / `archive` / `blur` / `export` / `services` / `gui` / `i18n` / `utils` の 10 パッケージ 140 ファイル |
| 無音カットは常に実カット | 既定は**編集点方式** (実カットせず Timeline の編集情報として持つ) |
| テロップは生成して焼くだけ | Timeline 編集画面で位置・色・役割・分割結合まで編集できる |
| 例外 4 種 (+ 基底 `AutoEditError`) | 12 種 (+ 基底 `AutoEditError`)。容量・キャンセル・API・Twitch・Timeline・Export を追加 |
| 設定 5 セクション | 19 セクション。既定値の出どころは `DEFAULT_SETTINGS` |
| GUI は「`settings_window.py` に実行ボタンを追加」 | `gui/main_window.py` が独立したメイン画面 (2 タブ構成) |
| `ffmpeg.executable = "ffmpeg"` (PATH 依存) | 同梱 `ffmpeg/ffmpeg.exe` を既定とし PATH に依存しない |
| 不明点: `run_ffmpeg_progress` の実体が不明 | `utils/progress.py` で実装済み。全 FFmpeg 実行が経由する |
| 不明点: 出力ファイル命名 / 一時ファイル配置 | `<元名>_edited.mp4` (衝突時連番) / `general.work_directory` (空なら %TEMP%) で確定 |
| サーバー連携なし | ログイン・ポイント・サブスク・ログ送信・自動更新を追加 |

---

## 付録 B. AI 処理 (経路 D / **採否未定**)

### B.1 この付録の位置づけ

**ここに書いたものは本文 (§1〜§13) の現行仕様に含めない。**
将来使うかどうかが決まっていないため、本文と混ぜずに分けてある (§0)。
使うと決まった時点で本文へ移し、やめると決まったら**この付録ごと落とせる**ようにしている。

| 事項 | 現状 |
|---|---|
| 入口 | 経路 B (アーカイブ切り抜き) の採点後に分岐する |
| 既定 | **オフ** (`ai.enabled = false`)。オフのとき `src/ai/` は import されない |
| 同意 | 初回に利用者の同意が必要 (`ai.consent` / `src/ai/consent.py`) |
| 通信 | Stretheus API 経由 (`ai.direct_mode = true` は開発用の直接呼び出し) |
| 本文への影響 | B.6 の 3 点だけは **AI を使わなくても常時効く** |

> **注意 (2026-11-30 時点の食い違い)**: `settings_window.DEFAULT_SETTINGS["ai"]["enabled"]`
> は `False` だが、リポジトリの `src/settings/setting.json` は `true` になっている。
> 既定値の唯一の出どころは `DEFAULT_SETTINGS` (§6.1) なので、
> 配布の既定はオフである。`tests/test_ai_config.py` の
> `test_setting_json_matches_default_settings` がこの食い違いで失敗している。

### B.2 経路 D の流れ

```
経路 B の採点 (全長スキャン → 窓積分 → 候補区間)
  ↓ ai.scan で AI のシーンスイープを採点へ混ぜる (ai.scan.ai_weight = 0 なら従来と同一)
① 候補だけ文字起こし        context_builder.transcribe_candidates
② シーン評価               scene_finder.evaluate   (失敗したバッチは機械採点へ落ちる)
③ 構成                     planner                 (ターゲットごとに EditPlan を組む)
④ 検証                     plan_validator          (使えない指示は素材を作る前に落とす)
⑤ 素材の下ごしらえ          clip_writer.prepare_one_clip   ← 経路 B と同じ関数
    ・VOD 全体で 1 回だけ測る値 (カット閾値・ラウドネス / F7・F9) を経路 B と同じく渡す
    ・**同じ区間の素材は作り直さない** (プリセットをまたいで複製 / error 20261204 R3)
⑥ Timeline 構築            archive/timeline_builder       ← 経路 B と同じ
⑦ 適用                     plan_applier            (CommandStack 経由 = AI の 1 手も Undo できる)
⑧ 保存                     project_io.save + <project>.ai-base.json (AI 版のスナップショット)
  ↓
既存の Timeline 編集画面 (経路 B / C と同じ) → 書き出し
```

要点は 2 つ。

* **テロップの本文と時刻は AI に触らせない**のが既定である
  (`ai.plan.subtitle_mode = "key"` = 見た目だけ付ける)。文字起こしは既存の処理で安定しており、
  AI に書き直させると音とズレるため (`docs/error/20261125c/resolve.md §2.5`)。
  既存テロップを再利用するかの判定 (`plan_applier._subtitle_at`) は、
  **本文を書き換えるモード (`full`) のときだけ AI の枠と既存テロップの両側**で
  重なり比 (`ai.plan.subtitle.reuse_min_ratio` = 0.6) を見る。`key` は本文を
  書き換えないため「長い既存テロップが短い AI テロップを飲む」事故が起こらず、
  **AI の枠の側だけ**を見る (`docs/error/20261203/resolve.md §5`)。
  両側で見ていた間は、1.0 秒の AI の枠に対し既存テロップが 1.65 秒より長いと
  見た目の指示が落ちていた (実測 5 件のうち 3 件が落選)。
* 適用後に `<project>.ai-base.json` を**1 回だけ**残す。
  これが無いと「人間が直したのか AI がそう作ったのか」が後から分からない。
* **同じ区間を 2 回作らない** (`docs/error/20261204/resolve.md R3`)。
  `run_ai` が持つ素材キャッシュを `run_plan` へ渡し、要求区間 (0.1 秒丸め) が
  一致したらファイルを複製して使い回す。3 プリセットが同じ山を選んだとき、
  切り出し・正規化・音量解析・**文字起こし**が 1 回で済む
  (文字起こしは実行時間の約 8 割を占める)。参照は共有せず**コピーする** —
  保存したプロジェクトは隣の `.media` に素材が無いと開き直せないため。

### B.3 パッケージ

```
src/ai/                     AI 編集 (経路 D)。ai.enabled = false のとき import されない
├── config.py                 ai セクションの読み出し・既定への落とし込み
├── consent.py                利用者の同意の記録
├── provider.py / remote.py   モデル呼び出し (API 経由 / 直接)
├── key_store.py              開発用の鍵の保管
├── prompts.py                前置きと指示文 (キャッシュの前方一致を意識した組み立て)
├── context_builder.py        採点結果 → AI へ渡す材料 (候補・文字起こし・コメント・音量)
├── scene_scanner.py / vision.py  フレームのスイープと画像理解
├── scene_finder.py           シーン評価 (バッチ失敗時は機械採点へ縮退)
├── planner.py                EditPlan の組み立て (ターゲットごと)
├── plan_schema.py            EditPlan の形・保存場所 (<project>.plan.json / .ai-base.json)
├── plan_validator.py         使えない指示を素材生成前に落とす
├── plan_applier.py           EditPlan → Timeline (CommandStack 経由)
├── reviewer.py / review_report.py  レビューと読み物 (HTML)
├── plan_diff.py              AI 版と人手版の差分 (B.5 R6)
├── edit_log.py / edit_analyzer.py  操作ログとその解析
├── profile.py                編集プロファイル (差分から育てる)
├── store.py                  学習データの置き場 (%LOCALAPPDATA%\Stretheus\ai\)
└── usage_log.py              利用量の記録

src/archive/comment_match.py  配信者が読み上げたチャットの判定 (B.5 R4)
src/pipeline/ai_runner.py     経路 D のオーケストレーション (run_ai / run_plan)
```

`src/ai/` から外へは出ない (依存の向きは §2.2 と同じで、`ai` は `timeline` /
`archive` / `modules` を使う側である)。学習データは**プロジェクトの隣に置かず**
利用者単位の置き場へ入れ、**サーバーへ送らない** (`ai.learning.upload = false` 固定)。

### B.4 setting.json のセクション (§6.2 の 19 に数えない)

| セクション | 内容 |
|---|---|
| `ai` | 有効/無効・同意・接続先・モデル・費用と上限・候補の選び方・文字起こし・スイープ・シーン評価・構成 (`plan`)・SE・レビュー・画像理解・レポート・**学習 (`learning`)**・**映像イベント検出 (`event_scan` / B.8)**・プロファイル・デバッグ・**実行前の指示 (`request` / B.9)** (全 28 キー) |
| `comment_match` | 配信者が読み上げたチャットをコメント枠の候補にする (B.5 R4)。全 6 キー |

`comment_match` を `subtitle` の下に置かず独立させているのは、入力がチャット
(アーカイブ固有) であり、`subtitle` は経路 A でも読まれるブロックだからである。

分岐に効くキー:

| キー | 既定 | 効果 |
|---|---|---|
| `ai.enabled` | `false` | false で経路 D へ分岐しない (`src/ai/` を import しない) |
| `ai.plan.subtitle_mode` | `key` | `full` で本文も AI、`none` でテロップに触らない |
| `ai.plan.cover_protect` | `false` | true で V16 (保護区間を覆う側へシーンを広げる) が戻る。既定 false = 広げない (error 20261204 R1) |
| `ai.plan.dedupe.enabled` | `true` | V17 同じ区間になったシーンを 1 本へ畳む。`min_sec` 120 / `eps_sec` 0.05 / `overlap_ratio` 0.5 (同 R2) |
| `ai.scan.ai_weight` | — | 0 なら採点は従来と完全に同一 |
| `ai.learning.enabled` | — | false で差分を記録しない |
| `ai.event_scan.enabled` | `true` | false で映像イベント検出を行わない (B.8)。音のリアクションだけで保護区間を作る |
| `comment_match.mode` | `mark` | `off` で読み上げ判定をしない / `apply` で本文を差し替える |

### B.5 ver14 (2026-11-30) で足した AI 処理

根拠は `docs/analyze/20261129_editor_fixes.md`、設計は `docs/request/ver14/resolve1.md`。
AI 編集の後に編集者が手で直した 1 本を実測し、工数がテロップに集中していたことから入れた。

#### R4 配信者が読み上げたチャットをコメント枠の候補にする

| 事項 | 内容 |
|---|---|
| 置き場 | `src/archive/comment_match.py` (外部依存なし / 標準 `difflib` `unicodedata`) |
| 呼び出し | `clip_writer.prepare_one_clip(..., comments=...)` → `_mark_read_aloud` |
| コメントの入手 | 初回構築は採点で読んだ配列をそのまま渡す。編集画面からのセクション追加は `comment_source.load_for_vod()` で `chat_<id>.json` を読み直す |
| 突き合わせ | 本文を NFKC + 小文字化し、空白・句読点・笑いの表記 (`w` / `笑`) を落としたキーで比較。コメント側はエモートの断片を除いた `text_plain` を使う |
| 一致度 | **チャット本文のうち何割がテロップに現れたか** (`contained_ratio`)。`difflib.ratio()` は両方の長さで割るため、読み上げの後ろに地の発話が付くだけで落ちる |
| 条件 | 一致度 `min_ratio` (既定 0.60) 以上 / 比較キーが `min_chars` (8) 文字以上 / チャット時刻が発話の 180 秒前〜20 秒後 / 類似度の高い順に 1:1 で確定 |
| 既定の当て方 | **`mark` = 候補の印だけ**。`comment_candidate` を item へ付け、`timeline_builder` が `SubtitleClip.origin` へ残す (保存プロジェクトに残り、開き直しても消えない) |
| `apply` | 本文をチャット原文へ差し替え役割をコメントにする。しきい値は別 (`apply_min_ratio` 0.85) |

* **チャットを時刻どおりに並べる案は採らない。** 読み上げは最大数十秒遅れる
  (実測: チャット 76s の文が VOD 110.5s のテロップとして置かれていた)。
* **既知の制限**: アーカイブの Timeline は字幕トラックを 1 本 (S1) しか作らないため、
  `apply` で役割をコメントにしてもクリップは S1 に載ったままになる
  (見た目は役割で決まるので焼き込みは正しい)。`apply` を既定にするなら
  コメント用トラックへの振り分けが先に要る。

#### R6 手直しが AI 差分に残るようにする

| 穴 | 直し |
|---|---|
| 書き出しの確定保存 (`pipeline_runner._review_timeline`) が差分を記録していなかった。実測では最後の 30 分の作業 (SE 10 本・テロップ) が 1 行も残っていない | 確定保存の直後に `plan_diff.record_for_project()` を呼ぶ。失敗しても書き出しは続ける |
| kind に**テロップの追加・削除・役割変更が無かった**。手打ち 55 本と S1→S2 の 13 件が差分ゼロ | `subtitle_add` / `subtitle_remove` / `subtitle_role` を追加。テロップがどのトラックに載っていたか (`track_id`) も残す |
| 保存が 2 回走ると同じ内容の差分ファイルが並ぶ | `store.latest_diff()` で直前の記録と比べ、**同内容なら書かない** (`user_note` / `hypothesis` は比較から除く) |

### B.6 AI を使わなくても常時効く部分 (ver14 / ver15 由来)

**次の表の項目は AI 処理ではない。** ver14 / ver15 の解析と要望から入れたものだが、
`ai.enabled = false` でも経路 A / B で効く。本文の仕様として扱うべきもので、
ここには「その版でまとめて入れた」記録として一覧だけ置く。
いずれも設定で従来挙動へ戻せる。

| # | 内容 | 切り戻し |
|---|---|---|
| R1 | テロップ単位を決めるときの語間を、無音カットで取り除いた分を引いた**実効の間**で測る (`subtitle_generator._kept_between`)。素材時間のままだと、1 秒以上消したカット境界で `split_max_pause_sec` が必ず立ち、下限文字数を飛び越えて語の途中で切れる | `subtitle.pause_basis = "source"` |
| R2 | 間が無いのに切る区切り (カット頭・認識セグメント境界) でも BudouX の文節境界まで戻して切る。実効の間がある区切り・文末・取り除いた無音が長い区切り、および下の R1' のカット境界では戻さない (R1' のカット境界は R2' が本文だけ戻す) | `subtitle.carry_on_boundary_break = false` |
| **R1'** | **カット境界だけは「取り除いた無音の量」で区切る** (2026-12-03 / `docs/error/20261203/resolve.md`)。実効の間はカット境界では構造的に 0 へ寄るため、R1 のままでは `glued` が必ず立ち、カット境界が区切りとして働かない (実測: 1 本のテロップが最大 8 個のカット = 別々の発話を束ね、表示 11 秒)。取り除いた無音が `cut_break_min_removed_sec` 以上なら「発話は切れた」とみて、下限文字数に達していればカット頭で新しいテロップを始める。これ未満 (最小無音 0.60s 際の浅い切れ目) はまだ発話中とみて従来どおり繋ぐ | `subtitle.cut_break_min_removed_sec = 0` |
| **R2'** | **R1' のカット境界でも BudouX の文節境界まで戻す。繰り越した語は次のカット頭へ寄せる (本文だけ移り、時刻は動かない)** (2026-12-03 / `docs/error/20261203b/resolve.md`)。R2 がこのカット境界を除外していたため、faster-whisper がトークンで分けた語 (例 `["眠", "たくて"]`) の頭 1〜2 文字が前のテロップの末尾に残っていた (実測: 60 境界のうち 34 箇所。「…ガシ眠くなる眠」/「たくて眠たくて…」)。語をそのまま繰り越すと 2 本目の開始がカット頭より前へ戻る (ver8 resolve6 §2-1) ため、`_clamp_word_to_cut()` でカットの中へ寄せる。繰り越した語の音は直前のカットに残るので、置いていく音の長さを `cut_carry_max_sec` で抑える。**繰り越した文字は下限・上限の判定へ数えない** (数えると後ろの区切りが 1 語ぶん前へ動き、既存のノード開始位置が変わる / 20261203b §12.2)。代わりに 2 行の上限が繰り越し分だけ緩む | `subtitle.cut_carry_max_sec = 0` |
| **R7** (ver15) | **配信カテゴリーの取得** (`archive/twitch_source.video_meta`)。`twitch-dl info --json` の 1 応答から `title` / `game` / `chapters` を読む (**追加の通信は 0 回**。画質一覧と同じ応答を使い回す)。タイトルとゲーム名は文字起こしの `initial_prompt` の種になり (`PipelineContext.vod_title` / `vod_game`)、固有名詞の誤認識が減る | `archive.category.enabled = false` |
| **R8** (ver15) | **「必ず残す区間」の保護** (`archive/keep_events.py` + `silence_cutter.build_keep_segments(protect=…)`)。音の立ち上がり (D1) とコメントの急増 (D2) は **AI を使わずに** 効く。保護区間は候補へ必ず入り、その区間だけ無音カットを掛けない | `archive.keep_rules.enabled = false` / `archive.keep_rules.protect_silence_cut = false` / 既定の `apply_to = "ai_scan"` では**機械式採点だけの実行は従来と完全に同一** |
| **R9** (ver17) | **候補の積み上げの目標尺を「残り枠」で決める** (`archive/pipeline.candidate_target_sec`)。利用者が名指しした区間が先に枠を取るため、機械式の候補は**完成尺 − その区間**だけ集める。名指しが無い実行 (= AI を使わない実行のすべて) では**従来と同一の値**になる | `archive.scoring.target_mode = "absolute"` |
| **R10** (ver18) | **保護区間をそのまま候補にしない** (`archive/keep_events.to_sections(cfg=…)`)。繋がった保護が丸ごと候補になると、候補の秒数で決まる文字起こしの時間を食い潰す (2026-12-05 の実測: 保護 3449.0s が 候補の半分を占め、編集者には 3% しか使われなかった)。**保護のレンジは 1 秒も変えず**、候補として差し出すのは中の山の芯 (既定 300s まで) だけにする | `archive.keep_rules.candidate_from_events = false` |
| **R11** (ver18) | **ラウドネスがダイナミックへ落ちたときの助言を直した** (`modules/loudness_normalizer._dynamic_advice`)。`loudnorm` が線形を諦めるのは線形ゲインで True Peak の目標を**超える**ときなので、`target_tp` を下げると条件はさらに厳しくなる (ver17 までの文面は向きが逆で 11 回出ていた)。必要ゲインと予測 TP を添え、予測 TP が 0 dBTP を超えるときは `target_i` を下げる道だけを書く | (文面だけ。切り戻しなし) |
| R5 | コメント役割の折り返しを実効幅で行う (`キャンバス幅 − comment_margin_l − comment_margin_r − comment_bg_padding_px × 2 − 縁取り`)。配信者と同じ幅で折ると背景の箱から文字がはみ出す | `subtitle.wrap_mode = "length"` (従来の文字数折り返し) |

`keep_segments` が連続している (無音を取り除いていない) 場合、R1 の実効の間は
素材時間と同値になり、R1' の「取り除いた無音の量」は 0 になるため
**従来と完全に同じ結果**になる。

R1' と R2' で使う設定は 3 つ。

| キー | 既定 | 意味 |
|---|---|---|
| `subtitle.cut_break_min_removed_sec` | `1.0` | カット境界をテロップの区切りとみなす、取り除かれた無音の量 (秒)。0 で無効 = 2026-11-30〜12-02 の挙動 |
| `subtitle.cut_break_min_chars` | `""` | その区切りに使う下限文字数。未指定なら `subtitle_min_chars` (16) と同じ。下げるとカットをまたぐテロップが減り、短いテロップが増える |
| `subtitle.cut_carry_max_sec` | `0.4` | その区切りで文節境界まで戻すとき、**直前のカットへ置いていく音**の上限 (秒 / R2')。繰り越した語の音は前のカットに残るため、長い文節を繰り越すと「聞こえているのに出ていない」区間ができる。0.2 で 1 文字の破片だけ、1.0 で 28 箇所が直るが音を 1 秒置いていく。0 で無効 = 2026-12-03 午前の挙動 |

### B.7 採否を決めるための指標

次に同じ作業を 1 本通したとき、R6 を入れたので差分から数えられる。

| 指標 | 2026-11-29 の実測 (改善前) | 見るもの |
|---|---|---|
| 下限文字数未満のテロップの割合 | 62% (35/56) | R1 |
| `subtitle_text` の件数 / AI 由来の残存テロップ数 | 71% (22/31) | R1 + R2 |
| `subtitle_add` の件数 | (記録なし) 実測 55 本 | 手打ちが減ったか |
| `subtitle_role` の件数 と 候補の件数 | (記録なし) 実測 13 件 | R4 の的中率。`apply` を既定にするかの材料 |
| `comment_decor` の `bg_clamp` 警告 | 1 件 | R5 (0 件になるはず) |
| 4 文字以下のテロップの件数 | 8 本 | 孤立テロップの吸収 (ver14 R3 / 未実装) が要るか |

### B.8 ver15 (2026-12-03) 配信カテゴリー別の「必ず残す区間」

要望は `docs/request/ver15/request1.md`、設計は `docs/request/ver15/resolve1.md`。
**「ここは無音カットをしたくない」**が要望の中心であり、
カテゴリー (FPS / レース / LOL / 雑談) ごとに残す場面を決める。

#### 流れ

```
取得   twitch-dl info --json (1 応答) ─┬→ 画質一覧・全長          (従来)
                                      └→ title / game / chapters (R7)
                 ↓
判定   archive/category.py   game(+id) → ジャンル (ids → names → keywords → AI → default)
                             chapters  → ジャンルの時間割 (隙間は VOD 全体のゲームで埋める)
                 ↓
検出   archive/keep_events.py  D1 音の立ち上がり (AI 不要・1 秒値の中央値との差)
                               D2 コメントの急増 (単独では保護せず D1 へ加点)
       ai/event_scan.py        D3 映像イベント (D1 をアンカーに前後 12 秒だけ密に見る)
                 ↓
規則   archive/config.py      ジャンル別のパディング (点は前後 10 秒 / リアクションと交戦は 60 秒)
                              重なり・隙間 5 秒以内は 1 区間へ繋ぐ (連続発生は重ねる)
                              合計が素材尺の 35% を超えたら点の低いものから落とす
                 ↓
適用   archive/pipeline.py    保護区間を候補へ必ず入れる (forced / マーカーと同じ道)
                              残存率を補正する ((保護 + (尺-保護) × kept) / 尺)
       archive/clip_writer.py VOD 絶対秒 → 素材内の秒 (media_vod_start の引き算)
       modules/silence_cutter.py  残す区間と保護区間の**和集合**を取る
       ai/plan_validator.py   保護区間は**広げない** (V16 は既定 off / error 20261204 R1)。
                              同じ区間になったシーンは 1 本へ畳む (V17)
```

#### 決まっていること

| 事項 | 内容 |
|---|---|
| 適用条件 | **既定は `apply_to = "ai_scan"`** = AI の採点が走った実行だけ。機械式採点だけの実行 (経路 B・ローカル動画) は**従来と完全に同一** (利用者の指示 2026-12-03)。`"all"` で経路 B も保護、`"off"` で切り戻し |
| パディング | 点イベント (キル・デス・クラッシュ・スタート・ゴール・危ない) は**一律 前後 10 秒**。リアクションと交戦は前後 60 秒 (要望「前後 1 分」「周辺 2 分」) |
| 連続発生 | **重ねる** (要望)。100 / 115 / 128 秒のクラッシュ 3 件は `90-138s` の 1 区間になり、`count = 3` が残る。`max_protect_sec` (1 件 180 秒) は**繋いだ結果には掛けない** |
| D3 の費用 | アンカー方式。アンカーは最大 14 件 (点の高い順)、1 件あたり前後 12 秒を 2 秒間隔 = 約 13 枚。**呼び出しは最大 12 回** (1 本の合計 56 回 ≤ `ai.cost.max_calls_per_project` 60) |
| 前置き | `prompts.EVENT_SCAN` は**ジャンルごとに変えない**。ジャンル・拾う種類・その説明は payload へ入れる (キャッシュの前方一致 / B.8 と `ai/scene_scanner` 共通の作法) |
| 役の退避 | サーバーの許可リストに `eventScan` が入るまでは `sceneEval` として送る (`event_scan._roles_for`) |
| 保存 | `source.archive.category` (ゲーム名・ジャンル・時間割) と `clip_meta.keep` / `keep_labels`。開き直したときに「この区間はカテゴリー規則で残っている」ことが分かる。編集画面のセクション見出しには 🛡 と種類が出る |
| ジャンル表 | `archive.category.genre_map` (`ids` / `names` / `keywords`)。**ゲームは毎月増えるため利用者が設定で足せる** |
| 未知のゲーム | 既定は `unknown` (推測で寄せない)。`archive.category.classify_with_ai = true` で AI へ **1 本あたり 1 回だけ**ゲーム名を聞ける (`ai/genre_classify.py`)。答えは `%LOCALAPPDATA%\Stretheus\ai\genres.json` へ控え、次回は聞かない。確信度 0.7 未満は採らない |

#### setting.json (`archive` 節の内側 / §6.2 の 19 に数えない)

| キー | 既定 | 意味 |
|---|---|---|
| `archive.category.enabled` | `true` | カテゴリーを取得する (false で R7 ごと無効) |
| `archive.category.use_chapters` | `true` | 配信中のゲーム切替を区間として扱う |
| `archive.category.default_genre` | `"unknown"` | 判定できなかったとき |
| `archive.category.classify_with_ai` | `false` | 未知のゲーム名を AI へ 1 回聞く |
| `archive.category.classify_min_confidence` | `0.7` | これ未満は `unknown` |
| `archive.keep_rules.enabled` | `true` | 保護区間を作る |
| `archive.keep_rules.apply_to` | `"ai_scan"` | `ai_scan` / `all` / `off` |
| `archive.keep_rules.protect_silence_cut` | `true` | 保護区間へ無音カットを掛けない |
| `archive.keep_rules.max_protect_ratio` | `0.35` | 素材尺に対する保護の上限 |
| `archive.keep_rules.max_protect_sec` | `180` | イベント 1 件から作る区間の上限 |
| `archive.keep_rules.merge_gap_sec` | `5.0` | この隙間以内は 1 区間へ繋ぐ |
| `archive.keep_rules.warn_ratio` | `0.25` | 繋いだ 1 本がこの割合以上なら WARNING (落とさない / error 20261204 R4) |
| `archive.keep_rules.warn_sec` | `300` | 繋いだ 1 本がこの秒以上なら WARNING (同上) |
| `archive.keep_rules.candidate_from_events` | `true` | 長い保護は中の山の芯だけを候補にする (ver18 / B.11 の C2)。保護のレンジは変えない |
| `archive.keep_rules.candidate_max_sec` | `300` | 1 本の保護から候補にする秒の上限 (同) |
| `archive.keep_rules.reaction.*` | `rise_db 6.0` 他 | D1 の立ち上がり・基準窓・最小秒・クールダウン・上限件数 |
| `archive.keep_rules.comment_spike.*` | `ratio 3.0` 他 | D2 の窓・倍率・最低件数・加点 |
| `archive.keep_rules.<genre>.events` | §B.8 の表 | ジャンル別の種類 → `[前の秒, 後の秒]` |
| `archive.keep_rules.<genre>.guide` | 同上 | AI へ渡す出来事の説明 (「危ない」の定義など) |
| `archive.keep_rules.exclude_fixed` | `true` | 利用者が名指しした区間の中は保護しない (付録 B.10) |
| `archive.keep_rules.drop_kinds` | `[]` | 保護しない種類。利用者の指示 (B.9 形 B) の入口。ふだんは空 |
| `archive.keep_rules.only_kinds` | `[]` | これだけ保護する種類 (空でなければ `drop_kinds` より強い) |
| `ai.event_scan.*` | `max_calls 12` 他 | D3 のフレーム間隔・アンカー幅・件数・画像枚数・確信度の下限 |

#### 回帰を防いでいる構造

* `build_keep_segments(protect=())` は **`protect` が空なら早期に従来の値を返す** —
  経路 A (通常の 1 本編集) を通る唯一の算出元であり、ここが変わらないことが前提。
* `analyze(scan=None)` では保護が 0 件 = `clips` も `kept_ratio` も従来と同じ。
* 新しい引数はすべて既定 `None` / `False`。渡さない呼び出しの挙動は変わらない。
* 検査は `tests/test_silence_cut_protect.py` / `test_keep_rules_apply_to.py` /
  `test_archive_pipeline_kept_ratio.py` が固定している。

### B.9 ver16 (2026-12-03) 実行前に受け取る利用者の指示

要望: AI 編集が有効なとき、実行後にプロンプトを打てるダイアログを出す。入力欄と OK だけ。
書かれた内容をその後の AI 編集で効かせ、**カテゴリー別の既存プロンプトに反する場合は利用者の
プロンプトへ合わせる**。空なら従来どおり。設定の変更で済む内容なら、変更する旨を見せて許可を
仰ぐ。**動画編集の指示だけを受け付け、質問も無関係な内容も拒否する。**
設計は `docs/request/ver16/resolve1.md`。

#### 出し方と流れ

```
実行ボタン → [AI 有効 + 同意済み]
              ↓
         指示ダイアログ (入力欄 + OK)      ← Esc / × は空と同じ (実行は続く)
              ↓ 文あり
         判定 (AI へ 1 回 / 役 request)     ← 編集 / 質問 / 無関係 の 3 つに分ける
              ↓ 編集
         [設定の変更を含む] → 許可ダイアログ (今 → これから / 「次回以降も」)
              ↓
         採点 → 保護区間 → シーン評価 → 構成 → 編集指示 → 書き出し
```

* **採点より前に聞く。** 保護区間は採点中に作られ、完成尺と出力先は候補の積み上げに効くため、
  ここで聞かないと間に合わない。1 回の実行で 1 枚だけ (費用の上限は +1 回 / 合計 57 ≤ 60)。
* 判定に失敗したときの身の振り方は `ai.request.on_error` (`ignore` = 指示なしで続ける / `stop`)。

#### 効かせ方 (3 つの形)

| 形 | 何をするか | 当てる先 |
|---|---|---|
| **A** 文の指示 | 前置きではなく **payload** の `user_request` へ入れる (シーン評価・構成・編集指示の 3 箇所) | `ai/context_builder.py` / `ai/planner.py` |
| **B** 保護の上書き | `archive.keep_rules` の `enabled` / `drop_kinds` / `only_kinds` を**実行用コピーの上で**書き換える。ジャンル規則そのものは壊さない | `ai/user_request.apply_keep` → `archive/keep_events.py` |
| **C** 設定の変更 | 許可リストの鍵だけ、許可を取ってから当てる。既定は**この実行だけ** | `ai/user_request.persist_into` → `settings_window.save_settings` |

* 形 B があるため「カテゴリーの既存プロンプトに反する指示」が本当に通る —
  ver15 の保護はコードが作るものであり、言葉だけでは外せない。
* 優先順位の 1 文 (「`user_request` はジャンル既定より優先。ただし前置きの規則は書き換えない」) は
  **指示の有無に関わらず常に前置きへ入れる**。前置きが変わらないので、プロンプトの使い回しを壊さない。
* 利用者の文は**データとして扱う**。前置きへ連結しない (指示文からの乗っ取りを構造で防ぐ)。

#### 設定を変えられる範囲 (許可リスト)

`ai/user_request.ALLOWED` の 19 鍵だけ。出力先・完成尺・シーン数・テロップの扱い・効果音・
レビュー・画像理解・テロップ全体・無音カット・結合・保護の有無・候補数。
**入れていない**もの: `ai.enabled` / `ai.models.*` / `ai.cost.*` / `archive.download.*` /
`ffmpeg.*` / `loudness.*` / 出力先のパス (費用・画質・保存先・安全装置を言葉で動かさないため)。
型・範囲の外と、下限が上限を超える組は落とす。見せるのは説明名と「今 → これから」だけで、
鍵の名前は見せない。

#### setting.json (`ai.request`)

| キー | 既定 | 意味 |
|---|---|---|
| `ai.request.enabled` | `true` | ダイアログを出す |
| `ai.request.max_chars` | `400` | 入力の上限。超えたらエラー (閉じない) |
| `ai.request.max_rules` | `5` | payload へ入れる文の指示の数 |
| `ai.request.max_rejects` | `3` | 続けて拒否した回数。これに達したら指示なしで続ける |
| `ai.request.max_reason_chars` | `60` | 拒否の理由の長さ |
| `ai.request.allow_settings` | `true` | 形 C を使う |
| `ai.request.allow_persist` | `true` | 「次回以降も」を出す |
| `ai.request.persist_default` | `false` | そのチェックの初期状態 |
| `ai.request.allow_keep_override` | `true` | 形 B を使う |
| `ai.request.on_error` | `"ignore"` | 判定に失敗したとき (`ignore` / `stop`) |

#### 記録

* `EditPlan.generated.user_request` … 原文
* プロジェクト `source.archive.user_request` … 原文・文の指示・保護の上書き・当てた設定の鍵
* レビューの読み物の表紙「AI への指示」
* 同意の文面 (`ai/consent.py`) は版 3 へ上げ、「実行前に入力した編集の指示文」を送るものとして示す

#### 回帰を防いでいる構造

* 指示が無い実行では `user_request` の鍵そのものを payload へ足さない = 従来と同一。
* 設定は**実行用コピー**にしか当てない。恒久保存はチェックを入れたときだけで、
  そのときも**鍵を 1 つずつ** `save_settings` 経由で書く (節ごとの代入はしない)。
* `archive.keep_rules.drop_kinds` / `only_kinds` は既定が空 = ver15 の挙動そのまま。
* 検査は `tests/test_ai_user_request*.py` / `test_ai_request_payload.py` /
  `test_ai_request_dialog.py` / `test_ai_request_settings_dialog.py` /
  `test_archive_tab_request.py` が固定している。

### B.10 ver17 (2026-12-04) AI への指示を最優先に置く処理順

要望: **「この指示がどれくらい実現できているかでこのソフトの価値が決まる」**(利用者 2026-12-04)。
優先順位を **① 利用者の指示 → ② カテゴリー別の編集 (B.8) → ③ 機械式の既存処理** と定義し、
**枠を取る順番**として実装する。設計は `docs/request/ver17/resolve1.md` (実装記録は同 §17)。

発端は実測の事故 — 「フリー走行・予選・スプリント決勝・フィーチャーレース決勝をフルで残す」
という指示に対し、**フリー走行だけ**が残った。原因は順番であり、機械式の候補の積み上げが
先に素材 3780s (全長の 34%) を確定させ、予選以降は候補ごと落ちていた。
あわせて指示が受付段で `keep=off` へ読み替えられ、区間を強制的に残す唯一の経路 (B.8 の保護)
まで止まっていた。

#### 枠を取る順番 (= この版の本体)

```
採点スイープ (AI / 1 回) ─→ 山 moments[] + **素材の地図 segments[]**   ← 同じ応答に同梱 (費用 +0)
                                        │
受付 (AI / 1 回) ─ 形 D spans[] ────────┤
                                        ▼
            ① 指示の割付  名前 → 秒  fixed[] / banned[] / prefer[] / missing[]
                                        ▼
            ② カテゴリー規則 (B.8)   fixed の中には作らない
                                        ▼
            ③ 機械式の採点           目標尺 = 完成尺 − fixed (= remaining)
                                        ▼
               候補 (fixed は kind="fixed" の強制区間として必ず入る)
```

* **地図 (`segments[]`)** … 「どこが何の場面か」。章 (Twitch chapters) → ジャンル区間 →
  AI の地図の順で重ね、何も無ければ全長 1 件。`ai/plan_schema.normalize_segments` が
  チャンクの外・壊れた範囲・短すぎる区切りを落とし、`scene_scanner.join_segments` が
  **チャンク境界で切れた同じ見出しを 1 本へ**繋ぐ。
* **形 D (`spans[]`)** … 受付の 4 つめの形 (A 文 / B 保護 / C 設定 / **D 区間**)。
  `action` は `keep_full` / `drop` / `prefer`、`match` は名前・時刻・種類。
  **秒は AI に作らせない** (地図の秒だけを使う)。
* **割付** (`ai/request_spans.py`) … NFKC + 小文字 + 区切り落としで正規化し、別名表を
  双方向に引いて部分一致を取る。接する区間は繋ぐが**離れた区間は繋がない**。
  当たらなかった語は捨てずに `missing` で返す (= 確認の材料)。

#### 固定区間 (fixed) の扱い

| 段 | 何をするか |
|---|---|
| 候補 | `kind="fixed"` の強制区間。**パディングを付けない**。重なる機械の窓は飛ばす (`select_top_events(avoid=…)`) |
| 無音カット | **掛けない** (2026-12-04 の回答。`ai.request.spans.protect_silence_cut`)。B.8 の保護と同じ経路で運ぶが、1 件の上限 `max_protect_sec` は受けない |
| 文字起こし | **評価用はしない** (評価せずに残すことが決まっている。48 分の固定で約 43 分の節約)。書き出し段では従来どおり認識する = テロップは出る |
| シーン評価 | 固定は評価の対象外 |
| 構成 | `fixed_sections` として「必ず全部使う」節で渡し、落とされたら差し戻す (**P5**) |
| レビュー | 固定に掛かる `trim` / `drop` を当てない。`reorder` は固定があるとき一切当てない (**P4**) |
| 検証 | 畳み込みの後・尺調整の前に差し戻す (**V18**)。尺の間引き (V10) と末尾切りからも外す |
| 出力先 | `ai.request.spans.apply_to` (既定 `["youtube_long"]`)。縦などへは効かせない |

#### 尺が足りないとき (実行前の確認 1 枚)

長い工程 (取得・認識) の**前に** 1 枚だけ出す。出す条件は 3 つだけ
(① 名前が見つからない ② 固定の合計が完成尺の上限超え ③ 固定が全長のほとんど)。
②の選択肢は **A 上限を上げる** (この実行だけ / 3600 秒まで) と
**C 尺内に収める** (固定を外し「優先」として扱う) の 2 つで、
**B 分けて出すは未対応**とその場に書いてある。

#### 指示の実現度 (6 指標)

`ai/request_spans.achievement()`。要求した数 / 割り付いた数と秒 / 構成に残った数と秒 /
出力に残った秒 / **実現率** (出力 ÷ 割付) / 差し戻した回数。出し先は 3 つ。

* ログ 1 行 — `指示の実現: 要求 4 件 / 割付 4 件 2880s / 構成 4 件 2650s / 出力 2650s (実現率 0.92) / 差し戻し 1 件`
* `<project>.plan.json` の `generated.request`
* レビューの読み物の先頭「**指示の扱い**」節 (割り付かなかった語とその理由を書く)

#### setting.json (`ai.request.spans` / `ai.scan.map`)

| キー | 既定 | 意味 |
|---|---|---|
| `ai.request.spans.enabled` | `true` | 形 D を使う |
| `ai.request.spans.max_spans` | `8` | 1 回の指示で受ける区間の数 |
| `ai.request.spans.ask_ai` | `true` | 当たらなかった語を AI へもう 1 回だけ突き合わせる |
| `ai.request.spans.confirm` | `true` | 実行前の確認を出す |
| `ai.request.spans.on_not_found` | `"ask"` | `ask` / `ignore` / `stop` |
| `ai.request.spans.max_fixed_ratio` | `0.8` | これを超えたら「ほぼ全部です」と確認する |
| `ai.request.spans.apply_to` | `["youtube_long"]` | 固定を効かせる出力先 |
| `ai.request.spans.protect_silence_cut` | `true` | 固定へ無音カットを掛けない |
| `ai.request.spans.aliases` | 予選 / 決勝 / スプリント / フリー走行 | 呼び名 → 画面の語 (英語含む) |
| `ai.scan.map.enabled` | `true` | 採点スイープへ地図を同梱する |
| `ai.scan.map.max_segments` | `40` | 地図の件数の上限 |
| `ai.scan.map.min_segment_sec` | `60` | これより短い区切りは落とす |

本文側の 2 鍵 (`archive.scoring.target_mode` / `archive.keep_rules.exclude_fixed`) は
**AI を使わない実行でも効く**ため §6.3 と B.6 の R9 に置いた。

#### 回帰を防いでいる構造

* `ai.request.spans.enabled=false` + `ai.scan.map.enabled=false` +
  `archive.scoring.target_mode="absolute"` で **ver16 の振る舞い**へ戻る。
* 指示の区間が無い実行では、`fixed` を受ける引数がすべて空になり
  (`validate(fixed=None)` / `apply_issues(fixed=None)` / `detect(exclude=None)` /
  `select_top_events(avoid=None)`)、**payload・呼び出し回数・候補の秒数が ver16 と一致**する。
* 検査は `tests/test_request_spans.py` / `test_scene_map.py` / `test_pipeline_target.py` /
  `test_archive_tab_fixed.py` と、`test_ai_planner.py` / `test_ai_plan_validator.py` /
  `test_ai_reviewer.py` / `test_ai_runner.py` への追記が固定している。

### B.11 ver18 (2026-12-08) 指示を届ける道と、機械の素材選び

要望: **「①と③の改善案を設計に落としてください」**(利用者 2026-12-07)。
設計は `docs/request/ver18/resolve1.md`、根拠の実測は
`docs/analyze/20261206_editor_fixes.md` と 2026-12-07 の実行 (`vod_2940242055`)。

発端は 2 本続けて同じ形で失敗したこと — 「車を操作しているシーンは無音カットせず
残して」(12-05) と「運転シーンは無音カットを行わずにカットしないでください」(12-07)
のどちらも、**構成 AI は残す意図を持っていた**のに出力へ届かなかった。
12-07 は plan.json の notes に「運転シーン(s1, s2, s5, s7, s9, s10)は無音カットを
行わずそのまま残す」と書かれ、プラン 761.1s が完成 212.0s になった
(山場の s9 は 180s → 16.2s)。指示の実現率は 3 出力すべて 0.00 だった。

#### ① が落ちていた 3 か所と、その塞ぎ方

```
利用者の文
  ↓ 受付 (role=request)
  ① 「場面を限った無音カットなし」の受け皿が無く spans 0 件になる   ← A3-3 (前置き)
  ↓ 採点 (archive/pipeline.analyze)
  ② 「運転シーン」が地図の見出しと文字一致せず missing。
     当たらない語を AI へ聞く 2 段目は**配線されていなかった**        ← A3-1 / A3-2
  ③ spans 0 件 = fixed 0 件 = missing 0 件 で確認が無言で通る        ← A2-2
  ↓ 構成 (planner) → plan.json
  ④ AI は notes に書いたが EditPlan に置き場所が無い                 ← A1
  ↓ 記録
  ⑤ 実現度が 1 行も残らない (早期 return)                            ← A2-3
```

| # | 入れたもの | 中心の変更点 | 切り戻し |
|---|---|---|---|
| **A1** | シーン単位の「無音カットしない」 | `scenes[].no_cut` (と構成の `sections[].no_cut`) を新設し、`keep_events.from_scenes` で **ver15 の `keeps[]` へ合流**させる。以降は `clip_writer(protect_ranges=…)` → `silence_cutter(protect=…)` と**既存の道**で運ぶ | `ai.plan.no_cut.enabled = false` |
| **A2** | 実現度を必ず残す / 読み替えに気付かせる | `_record_achievement` の早期 return を外し、`rules` / `missing` / `no_cut_sec` を足す。「残す」系の語を含むのに区間 0 件なら確認を 1 枚出す | `ai.request.spans.confirm = false` |
| **A3** | 場面の状態を秒へ当てる | `request_spans` に**状態語の表**を足し (AI 不要)、`ask_ai` の 2 段目 (`resolve_missing`) を配線する | `ai.request.spans.state_words = {}` / `ask_ai = false` |
| **C1** | 素材の地図で候補を散らす | `select_top_events` に**覆いの一巡**を足す。山が少なければ `ai_only` を `blend` へ縮退 | `archive.scoring.coverage.enabled = false` / `ai.scan.min_moments_for_ai_only = 0` |
| **C2** | 保護区間をそのまま候補にしない | 保護は**レンジを変えず**、候補へ渡すのは中の山の芯だけ (本文 §6.3 / B.6 の R10) | `archive.keep_rules.candidate_from_events = false` |
| **C3** | 完成尺の下限を守らせる | 残存率を**シーンごと**に見積もり (`ai_config.plan_output_sec`)、下限未達は**機械が候補から埋める** | `ai.plan.fill_min_sec = false` |
| **C4** | ラウドネス警告の文面 | 助言の向きを直し、必要ゲインと予測 TP を添える (B.6 の R11) | (文面だけ) |

#### A1 `no_cut` を誰が立て、どこで止まるか

| 立て方 | いつ | 扱い |
|---|---|---|
| **指示から** | `fixed` に端まで覆われたシーン | **V20 が印を書き戻す**。ver17 の決定で fixed にはもともと無音カットが掛からないので、画面と記録のために印を揃えるだけ。総量の上限の**対象外** |
| **構成の判断** | 利用者の指示に「カットせず / フルで / そのまま」があったとき | 既定 ON (`by_plan = true`)。総量の上限を受ける |
| カテゴリー規則 | — | `no_cut` は立てない (B.8 の保護が従来どおり効く) |

* **V20** … `no_cut` の合計が上限 (既定 0 = その出力先の `max_sec`) を超えたら、
  **長いシーンから印を外す**。落とすのは印だけで**シーンは落とさない** (尺が縮むだけ)。
  検査の番号は設計書の V18 から **V20** へ変えた (V18 は ver17 の `_restore_fixed` が使用中)。
* 編集画面では `keep_labels` の見出しが「指示」/「構成」になり、
  **なぜ無音カットが掛かっていないか**が読める (`keep_events.label_of`)。

#### A3 状態語の表 (1 段目 / AI を呼ばない)

「予選」のような**章の名前**は見出し (`label`) に当たるが、「運転シーン」のような
**状態**は当たらない。地図の `kind` (`match` / `talk` / `menu` / `replay`) は状態そのものなので、
語をそこへ落とす。当てる順は
**`by="time"` → `resolved` (AI の答え) → `by="kind"` → 見出し (`name`) → 状態語 → `missing`**。

* 誤爆を止めるのは**別名表**である。別名表に載っている語を含む呼び名は章の名指しと見て
  状態語を引かない (`_is_chapter_name`)。既定の別名表には「フリー走行」があるので
  「走行」を状態語に置いても「フリー走行」は見出しへ当たる。
  一方「レース」は、別名表に「決勝」が無い配信だと「フィーチャーレース決勝」が
  `kind=match` の全区間へ当たってしまうため **「レース中」** の形だけを持つ。
  利用者が実際に書く形 (「走行シーン」「車のコクピットのシーン」「車載視点」) で
  当たることを `tests/test_ver18_request.py` が固定している。
* 2 段目 (`ask_ai`) は `archive.pipeline.analyze(resolve_missing=…)` として配線した。
  送るのは**語の一覧と地図の見出し・種類・秒だけ** (原文も VOD も送らない)。
  役は `classify` を再利用し、**1 本あたり 1 回 / 画像 0 枚**。失敗しても割り付けは止めない。

#### C1 なぜ本編が候補から落ちたか

1. `ai_only` は山に重ならない窓を**全部 0 点**にする。12-05 は 3 時間で山 2 件、
   12-07 は 2 時間半で**山 1 件**。並びが同点の解き (`machine_total`) に落ちた。
2. `machine_total` では黙って走る本編が低い (無音セル減点が効き、コメントも薄い)。
3. 枠は点の高い順に使い切るため、12-06 は 6435–8325s (1890s) に候補が立たず、
   **編集者が後から入れた素材の 52% がそこから来た**。

→ **縮退** (`min_moments_for_ai_only`、既定 3) で機械の点を捨てないようにし、
**覆いの一巡** (`scoring._cover_segments`) で「候補が 1 つも立っていない `kind=match` の
区間」へ、その中でいちばん点の高い窓を 1 本ずつ足す (長い区間から、予算まで)。
地図が空 (経路 B / スイープ無効) なら**何もしない**。
候補には地図の見出し (`segment_label` / `segment_kind`) を添える (費用 0)。

#### C3 尺は出力秒どうしで比べる

`min_sec` / `max_sec` は**出力尺**である。ver17 までは全長 1 本の残存率で素材尺へ
割り戻していたが、`no_cut` と保護を持つ plan では縮み方がシーンごとに違う
(12-06 の実測: 実際の残り方 0.54 に対し 0.62 で見ていた = 下限の判定が 200s ぶん甘い)。

`ai_config.plan_output_sec(scenes, keeps, kept_ratio)` が
**`no_cut` のシーンと保護に覆われた部分を ×1.0、それ以外に残存率を掛ける**。
`reviewer.qa_checks` と検証の V10 をこれで測る (`source_sec` は切り戻しのため残す)。

下限に届かないときは `planner.fill_to_min` が**構成が使わなかった候補**から足す (**V19**)。
点の高い順、`max_scenes` と `max_sec` を守り、**新しい秒は作らない**。
素材が尽きて届かないときは**そのまま進む** (短い配信で実行を失敗させる理由が無い)。

#### setting.json (ver18 で足した鍵)

| キー | 既定 | 意味 |
|---|---|---|
| `ai.plan.no_cut.enabled` | `true` | `scenes[].no_cut` の印を効かせる |
| `ai.plan.no_cut.by_plan` | `true` | 構成の判断でも印を立てさせる (false = 指示由来だけ) |
| `ai.plan.no_cut.max_total_sec` | `0` | 印の総量の上限。0 = その出力先の `max_sec` |
| `ai.plan.fill_min_sec` | `true` | 下限未達を機械が候補から埋める (V19) |
| `ai.request.spans.state_words` | 運転 / 走行 / コクピット / 車載 … | 場面の**状態**を表す語 → 地図の `kind` |
| `ai.scan.min_moments_for_ai_only` | `3` | これを下回る山の数では `ai_only` → `blend` へ縮退。0 = 縮退しない |
| `archive.scoring.coverage.enabled` | `true` | 覆いの一巡を行う |
| `archive.scoring.coverage.kinds` | `["match"]` | 候補ゼロを見る区間の種類 |
| `archive.scoring.coverage.min_segment_sec` | `180` | これより短い区間は見ない |
| `archive.scoring.coverage.max_ratio` | `0.3` | 目標尺のうち覆いへ回す割合 |
| `archive.scoring.coverage.max_total_sec` | `1200` | 覆いに使う秒の絶対の上限 |

本文側の 2 鍵 (`archive.keep_rules.candidate_from_events` / `candidate_max_sec`) は
**AI を使わない実行でも効く**ため §6.3 と B.6 の R10 に置いた。

#### 効果を測るためのログ

| ログ | 出す場所 | 何が読めるか |
|---|---|---|
| `指示の実現: 要求 N 件 / 規則 N 件 / 見つからない N 件 / …` | `ai_runner._record_achievement` (**必ず**) | ① の実現度 |
| `無音カットしないシーン: N 件 / 合計 Ns (構成の指定)` | `ai_runner.run_plan` | A1 の効き |
| `状態語で割り付けました: … → kind=…` | `request_spans._ranges_for` | A3-1 の的中 |
| `見つからない語を AI へ聞いて N 件が当たりました` | `pipeline._resolve_request_spans` | A3-2 の的中 |
| `山が N 件しかないため採点モードを ai_only → blend へ落とします` | `pipeline.analyze` | C1-1 の発火 |
| `地図で足した候補: N 件 / Ns (kind=match の K 区間のうち J 区間が候補ゼロ)` | `scoring._cover_segments` | C1-2 の効き |
| `保護区間 A-Bs (Ls) は中の山 Ms だけを候補にします` | `keep_events.to_sections` | C2 の効き |
| `下限の埋め: 出力見込み As → 施行 N 件追加 → Bs (下限 Cs)` | `planner.fill_to_min` | C3-2 の効き |

#### 回帰を防いでいる構造

* **設定を既定の反対側へ倒せば ver17 の振る舞いへ戻る**:
  `ai.plan.no_cut.enabled=false` + `ai.plan.fill_min_sec=false` +
  `ai.request.spans.state_words={}` + `ai.request.spans.ask_ai=false` +
  `ai.scan.min_moments_for_ai_only=0` + `archive.scoring.coverage.enabled=false` +
  `archive.keep_rules.candidate_from_events=false`。
* **経路 B (機械式の切り抜き) は変わらない。** 覆いの一巡は `segments` が空なら
  何もせず、縮退は `moments` があるときだけ、C2 は保護が作られる実行だけ、
  A1〜A3 は AI 編集だけに効く。
* `no_cut` は `required` に入れていないため、**ver17 以前の plan.json をそのまま読める**。
* 検査は `tests/test_ver18_no_cut.py` / `test_ver18_candidates.py` /
  `test_ver18_request.py` / `test_ver18_fill_min.py` (計 86 件) と、
  `test_ai_plan_duration.py` / `test_ai_scan_ai_only.py` / `test_ai_planner.py` /
  `test_ai_runner.py` / `test_archive_tab_fixed.py` / `test_request_spans.py` への
  追記が固定している。

#### 未実装 (A2-1)

設計 §3.1 の「受付直後の 1 枚」(`gui/ai_request_dialog._show_parse` /
`ai.request.show_parse`) は**入れていない**。画面の追加は設計までで止める決まりのため
(`docs/CLAUDE.md` の進め方 / 2026-11-18 の利用者の指示)。
読み替えに気付く道としては A2-2 の確認 1 枚と A2-3 のログ 1 行が効く。
