# テスト項目一覧と不足の精査

最終更新日: 2026-12-09 / 対象: v1.8.6 (`docs/design/design.md` と対) 

本書は「設計書に書かれている振る舞いが、どのテストで守られているか」を対応づけ、
**抜けている観点**を優先度付きで挙げたものである。

---

## 0. 実行方法と現状

```powershell
# PySide6 を入れた環境で実行する (開発端末では Python 3.12 + PySide6 6.11)
python -m unittest discover -s tests
```

| 項目 | 実測 (2026-12-09) |
|---|---|
| テストファイル | 138 (`tests/test_*.py`) |
| テストメソッド | **2598** |
| 結果 | **失敗 1 / エラー 0 / スキップ 0** 約 25 秒 |
| フレームワーク | 標準 `unittest` のみ (pytest は未導入) |
| 外部依存 | ネットワーク・実 FFmpeg 実行・実モデル推論はすべて差し替え済み |

> 唯一の失敗は `test_updater_verify.test_hash_mismatch_removes_file`。
> この検査は**システムの一時フォルダ全体**から `stretheus_update_*` を探すため、
> アプリが自動更新で取ってきたインストーラが残っていると落ちる (製品側の不具合ではない)。
> 検査の対象を「その呼び出しが作ったフォルダ」に絞れば直る。未対応。

---

## 1. 設計章 ↔ テスト対応表

| 設計書の章 | 守っているテスト (代表) | 判定 |
|---|---|---|
| §3.1 経路 A (Timeline モード) 全体 | `test_watermark_integration` (run_pipeline 通し) / `test_clip_tab_selection` / `test_pipeline_disk_guard` / `test_quality_resolve3` | ◯ |
| §3.2 経路 A' 従来フロー (physical) | `test_combine_stream_copy` (concat) / `test_settings_migration` (mode 既定) | △ 通しの検証が無い |
| §3.3 経路 C 再開 (`run_from_project`) | `test_media_recovery` / `test_archive_project_resume` / `test_timeline_project_io` / `test_autosave_default` | **△ ランナーの通しが無い** (§2-①) |
| §3.4 経路 B アーカイブ切り抜き | `test_audio_scan` / `test_quality_resolve1` / `test_archive_prepare` / `test_archive_timeline` / `test_archive_section_add` / `test_combine_stream_copy` / `test_vod_range` / `test_vod_reuse` / `test_vod_retention` / `test_legacy_cache` / `test_twitch_quality` / `test_archive_markers` / `test_intro_source_refetch` / `test_archive_intro_source` / `test_archive_work_dir` / `test_archive_work_dir_rewrite` / `test_archive_work_dir_ui` | ◯ |
| §3.5 縦動画 | `test_vertical_builder` / `test_vertical_archive` / `test_vertical_render` / `test_vertical_dialog` / `test_vertical_subtitle_layout` / `test_vertical_subtitle_tracks` / `test_vertical_media_copy` / `test_crop_layout` / `test_crop_all_media` | ◯ |
| §3.6 Resolve 出力 | `test_fcpxml_builder` / `test_resolve_export` / `test_watermark_resolve_export` / `test_subtitle_align` | ◯ |
| §3.7 進捗 (`run_ffmpeg_progress`) | `test_quality_resolve3` / `test_renderer_timing` | △ 進捗タイムアウトの検証が無い (§2-⑤) |
| §4.2 正規化 | `test_loudness_normalizer` | ◯ |
| §4.2 音量解析・カット閾値 | `test_quality_resolve1` | △ 確定値の保存経路が薄い (§2-③) |
| §4.2 無音カット / 編集点 | `test_quality_resolve1` / `test_subtitle_cut_alignment` / `test_section_add_offset` | ◯ |
| §4.2 音声認識・テロップ整形 | `test_quality_resolve1` / `test_subtitle_length_units` / `test_subtitle_time_format` / `test_subtitle_vad_params` / `test_speaker_filter` / `test_font_advance` / `test_comment_decor` / `test_comment_bg_width` / `test_comment_placement` | ◯ |
| §4.2 焼き込み・合成 | `test_compositor` / `test_render_direct_burn` / `test_renderer_timing` / `test_proxy_render` / `test_output_canvas` / `test_base_zoom` | ◯ |
| §4.2 ぼかし | `test_blur_core` / `_decisions` / `_plan` / `_track` / `_cache` / `_render` / `_preview` / `_contour` / `_dialog` / `_renderer_integration` | ◯ |
| §4.2 透かし | `test_watermark_overlay` / `test_watermark_integration` / `test_watermark_archive` / `test_watermark_resolve_export` | ◯ |
| §4.2 出力配置 (`output_writer`) | `test_watermark_integration` のみ | **△ 単体テストが無い** (§2-②) |
| §4.3 Timeline モデル・編集 | `test_timeline_model` / `test_timeline_commands` (99) / `test_timeline_clipboard` / `test_timeline_snap` / `test_command_stack_clean` / `test_timemap` | ◯ |
| §4.3 プロジェクト JSON | `test_timeline_project_io` / `test_project_library` / `test_project_media_copy` / `test_recent_project_paths` | ◯ |
| §4.3 テロップトラック | `test_subtitle_track_edit` / `test_subtitle_track_color` / `test_subtitle_new_track` / `test_subtitle_comment_track` / `test_subtitle_role_track_keep` / `test_subtitle_split_text` | ◯ |
| §4.3 プレビュー | `test_preview_playback` (53) / `test_subtitle_preview_metrics` / `test_waveform` / `test_waveform_draw` / `test_timeline_drag_perf` | ◯ |
| §5.3 文字色の優先順 | `test_subtitle_color` / `test_subtitle_track_color` | ◯ |
| §5.4 テロップのアニメーション (ver12 resolve2 / resolve2-add の 12 種) | `test_subtitle_animation` / `test_subtitle_animation_model` / `test_subtitle_animation_preview` / `test_proxy_render` (タイル鍵) | ◯ |
| §6 設定の既定値・移行 | `test_settings_migration` (47) / `test_autosave_default` / `test_theme` / `test_output_canvas` (実行時の解決値を保存しない / 焼き付いた設定の自己修復 — ver11 resolve2) | ◯ |
| §7.1 認証・JWT | `test_stretheus_auth` / `test_device_id` | △ `api_client` 単体が無い (§2-①) |
| §7.2 ポイント・透かし判定 | `test_points_service` / `test_points_ui` / `test_points_refresh_pending` / `test_points_indicator_shutdown` | ◯ |
| §7.2 サブスクリプション | `test_billing` / `test_subscription_ui` / `test_subscription_stages` / `test_subscription_reflect` | ◯ |
| §7.3 ログ送信 | `test_telemetry` / `test_log_payloads` / `test_log_queue` / `test_log_sender` | ◯ |
| §7.4 Twitch | `test_twitch_quality` / `test_archive_markers` / `test_archive_login_restore` | △ `twitch_source` の失敗系が薄い |
| §7.5 自動更新 | **なし** | **× 未テスト** (§2-①) |
| §8 例外・容量・後始末 | `test_disk_space` / `test_workspace_sweep` / `test_trash` / `test_pipeline_disk_guard` | ◯ |
| §9 ログ出力 | **なし** (`utils/logger` 未テスト) | △ 影響は小 |
| §10 多言語化 | `test_i18n` (対訳の欠落検出) | ◯ |
| §12 配布・同梱物 | `test_licenses` | △ ライセンス manifest のみ |
| §11 初回チュートリアル | `test_tutorial_state` / `test_tutorial_chapters` / `test_tutorial_overlay` / `test_tutorial_wizard` / `test_tutorial_settings_tab` / `test_tutorial_deferred` | ◯ 章の定義・進行状態・穴と吹き出し・予約の取り出しまで。実際の見え方は §3 の手動確認 |
| GPU 書き出し・PC性能判定 | `test_hwaccel` / `test_hwaccel_ui` | △ 判定・速さの測定・保存の出口・画面の出し分けまで。実 GPU は§3.1 の手動確認 |
| §13 テスト方針 | 本書 | — |

---

## 2. 不足している観点 (優先度順)

### ① 高: 一度も名前が出てこないモジュールのうち、ロジックを持つもの

テスト全文を走査した結果、**21 モジュール**が 1 度も参照されていない。
うち次の 3 つは純ロジックで検証しやすく、壊れると利用者に直接影響する。

| モジュール | 内容 | 入れるべきテスト |
|---|---|---|
| `src/services/api_client.py` | ベース URL 結合 / Bearer 付与 / **401 で 1 回だけリフレッシュ** / `ProblemDetails` の `code` を見た例外化 (`ReauthRequiredError` / `ApiOfflineError`) | 偽の opener を渡し、401 → リフレッシュ → 再送が 1 回で止まること、5xx・接続失敗が `ApiOfflineError` になること、トークンがログへ出ないこと |
| `src/utils/updater.py` | GitHub Releases の応答解析 / バージョン比較 / インストーラ取得 | `v1.8.2` と `v1.10.0` の比較 (文字列比較では誤判定する)、応答が壊れていても例外を外へ出さないこと、ダウンロード未完了時に起動しないこと (`docs/error/20260704`) |
| `src/gui/failure_message.py` | 失敗通知の文面づくり (`docs/error/fromUser/resolve.md` §6-12-3 で追加) | `FFmpegError` / `DiskSpaceError` / `TwitchError` それぞれで対象ファイル名と理由が文面へ入ること |

加えて **`pipeline_runner.run_from_project` の通しテストが無い** (`run_from_project` という
名前がテストに 1 度も出てこない)。経路 C は「アーカイブ用プロジェクトを弾く」「自動保存から
復元しても保存先は本体のまま」「再開でもポイントを予約する」という固有の約束を持つため、
`run_pipeline` と同じ流儀 (`test_watermark_integration`) の通しテストを 1 本入れるべきである。

### ② 中: 単体テストが無い主要モジュール

| モジュール | 現状 | 入れるべきテスト |
|---|---|---|
| `src/modules/output_writer.py` | `test_watermark_integration` が間接的に通るだけ | `resolve_output_path` の衝突時連番、出力先未指定時は入力と同じ場所、`finalize` の移動失敗時の扱い |
| `src/modules/volume_analyzer.py` | `test_quality_resolve1` が一部のみ | 測定値が得られないときのフォールバック、`metric` / `percentile` の切替 |
| `src/archive/comment_source.py` | `test_quality_resolve1` が笑い語の一部のみ | twitch-dl の `chat json` 形式の取り込み、セル集計、平均コメント数/分 |

### ③ 中: 「確定値が保存される」経路

カット閾値の確定値 (`volume_analysis.last_cut_db`) は無音カットの単一閾値であり、
**-102 dB へ崩壊する不具合** (`docs/error/20261102`) の震源である。
`pipeline_runner._apply_volume_analysis` の分岐 (OK / 変更しない / 解析失敗 / CLI でダイアログ未注入)
を直接検証するテストが無いため、1 本足すこと。

### ④ 中: GUI テストの `PySide6` ガードが不統一

`src/gui` を import する **30 ファイル中 10 ファイル**だけが `_QT_AVAILABLE` +
`@unittest.skipUnless` のガードを持ち、残り 20 ファイルはガード無しで import している。
そのため **PySide6 が無い環境では 20 ファイルが import エラーになる**。

```
# 設計書が標準とする Python 3.14 (PySide6 未導入) での実測
py -3.14 -m unittest tests.test_theme      → OK (skipped=39)   ガードあり
py -3.14 -m unittest tests.test_points_ui  → FAILED (errors=1) ガードなし
```

* **方針**: `src/gui` を import するテストは全ファイルで
  `os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")` + `try/except` +
  `@unittest.skipUnless(_QT_AVAILABLE, ...)` に揃える (`tests/test_theme.py` が手本)。
* 併せて、PySide6 をどの Python で入れるかを決める必要がある
  (設計上は 3.14、開発端末の実環境は 3.12)。

### ⑤ 低: タイムアウト・中断系

* `ffmpeg.progress_timeout_sec` を超えて無応答のときに打ち切ること (`utils/progress`)
* アーカイブ採点・書き出しの `cancel_cb` による中止が `PipelineCancelled` になり、
  ポイントが戻ること (ポイント側は `test_points_service` で担保済み、通しは未検証)

### ⑥ 低: テストが無くてよいもの (記録)

| 対象 | 理由 |
|---|---|
| `src/services/login_check.py` / `seed_points.py` | 開発者用の疎通確認 CLI |
| `src/gui/log_workers.py` / `billing_workers.py` | Qt のスレッド橋渡しのみ (中身は被テストのサービス層) |
| `src/utils/logger.py` / `stage_timer.py` | 標準 `logging` の薄いラッパ |
| `src/gui/color_field.py` / `file_drop_area.py` / `project_resume_row.py` ほかの小部品 | 表示のみ。振る舞いは呼び出し側のテストで通る |

### ⑦ 付随: 参照されていない画面モジュール (対応済み)

`src/gui/archive_result_dialog.py` は `src/` と `tests/` のどこからも参照されていなかった
(flow17 R1 の簡易ダイアログ。R2 の `ArchiveResultWindow` に置き換わったまま残っていた)。
`docs/reduce/Nouse.md` §2.1 でも「完全に未使用・削除の安全度 高」と判定されていたため、
**2026-11-06 に削除した** (削除後に全 2272 件のテストが成功することを確認)。
同種の残骸が出たときも、テストを足すのではなく削除の可否を判断する。

---

## 3. 手動で確かめること (初回チュートリアル / ver15)

自動テストでは「見え方」と「本物の操作で進むこと」を見られないため、ここだけ手で確かめる
(`docs/request/ver15/resolve.md` §12.2)。

| # | 確かめること |
|---|---|
| 1 | まっさらな `setting.json` で起動 → ウィザードが出る → 全段を進める → 2 回目の起動では出ない |
| 2 | ウィザードの各段で `Esc` → 確認 → 以降の起動で出ない → 設定タブ「最初からやり直す」で戻る |
| 3 | ログインを「あとで」 → 残高表示が端末ぶんのまま。Twitch / Google で入ると表示が変わる |
| 4 | 保存先を 3 つ決める → `setting.json` に入る → 設定画面の一般タブと同じ値が出る → その後のプロジェクトが指定フォルダへ保存される |
| 5 | C1〜C3: 穴の内側を押せる / 窓を動かしても穴が追う / タブを手で切り替えても破綻しない |
| 6 | 設定画面を開いたまま章を終える → 設定画面で「保存」 → `done_chapters` が消えない |
| 7 | C4: 実際に 1 本流して Timeline が開いた最初の 1 回だけ出る。2 回目は出ない |
| 8 | C5: 切り抜き編集画面で出る。複数選択 → 縦動画プロジェクト作成 → クリップ用の「続きから」に出る |
| 9 | 表示言語を English にして一通り (未訳は原文で出る / 落ちない) |
| 10 | `tutorial.enabled=false` で何も出ない。`tutorial.chapters.archive=false` で C2 だけ出ない |

---

## 3.1 手動で確かめること (GPU 書き出し / ver16)

自動テストは GPU を使わない (`docs/request/ver16/resolve.md` §12)。実機の構成でしか
確かめられないものだけをここに置く。**AMD 機は検証機が無いため対象外**。

| # | 確かめること |
|---|---|
| 1 | Intel 機: 1 本書き出す → ログに「判定: h264_qsv を使用します」 → `setting.json` の `hardware_probe.encoder` に入る → 2 回目の書き出しでは判定が走らない |
| 2 | Intel 機: 出来上がった動画の見た目が CPU のときと変わらない (テロップの縁・暗部・動きの速い場面) |
| 3 | NVIDIA 機: 同上で `h264_nvenc` が選ばれる。画質値 (`-cq 23`) が妥当かを §3.2 の手順で測る |
| 4 | GPU 無しの PC: 判定が 1 秒前後で終わり、今までどおり CPU で書き出せる |
| 5 | `hardware_encode: "off"` で判定もせず、コマンドが従来と同一になる |
| 6 | ドライバを更新 → 次の書き出しで測り直しになる (指紋が変わるため) |
| 7 | 設定画面を開いたまま書き出す → 設定画面で「保存」 → `hardware_probe` が消えない |
| 8 | GPU で落ちる状況を作る (例: `hardware_quality` に無効な値) → CPU でやり直して書き出しが完了する → 2 回目以降は CPU で動く |

### 「PC性能判定」(ver16 resolve2)

画面から走らせる実測。測っているあいだは実際に FFmpeg が 2 本走るため、
自動テストでは差し替えたものしか見ていない。

| # | 確かめること |
|---|---|
| 11 | 設定 → 一般 → 「PC性能判定を実行」。進捗が 4 段 (GPU 探し / GPU / CPU / まとめ) 進み、Intel 機で **6 秒前後**で終わる |
| 12 | 終わると 1 行の知らせが出て、結果 2 行 (「この PC:」「書き出し:」) と最終判定の日時が書き換わる |
| 13 | 判定後に設定画面を**保存せずに閉じて** → 開き直すと結果が残っている (保存ボタンとは独立に書く) |
| 14 | 測っている途中で「中止」→ 1 秒以内に止まり、FFmpeg のプロセスが残らない。結果は書き換わらず、知らせも出ない |
| 15 | 測っているあいだは設定画面を触れない (モーダル) が、アプリ全体は凍り付かない |
| 16 | GPU が無い PC: 「見つかりませんでした」と出て、CPU 側の測定には入らない (数秒で終わる) |
| 17 | 初回ウィザード W5: 「測って始める」で測り、結果を知らせてからウィザードが閉じて章の案内へ繋がる |
| 18 | 初回ウィザード W5: 「あとで測る」で測らずに閉じ、**スキップ扱いにならない** (章の案内へ繋がる) |
| 19 | 判定後に 1 本書き出す → 判定が再び走らない (指紋が一致するため) |
| 20 | CPU が勝った結果を持つ PC: 書き出しが CPU で走る (GPU が使えても採らない) |

---

## 3.2 手動で確かめること (更新インストール / error 20261229)

インストーラの展開は自動テストから触れないため、ここだけは必ず手で確かめる。
`Stretheus.exe` の中にアプリのコード一式 (PYZ) が入っているので、
**exe が置き換わらない更新は「何も直っていない更新」になる**。

単体テストは `tests/test_updater_broken_update.py` (版の食い違い検知・mutex 名の一致)。

| # | 条件 | 期待 |
|---|---|---|
| 21 | アプリを**終了**して更新インストール | 従来どおり成功。`{app}\Stretheus.exe` の更新日時が新ビルドになる |
| 22 | アプリを**起動したまま**更新インストール | 「終了してください」が出る (本対応以降の版から)。続行すると `Stretheus.exe` が置き換わる (`Stretheus.exe.old` が残ってよい) |
| 23 | 22 の直後にアプリを開く | 更新ダイアログが**出ない**。その版の修正が画面に入っている |
| 24 | 展開を人為的に失敗させる (展開先を読み取り専用など) | 「展開に失敗しました」で中止し、退避した旧 exe が戻って起動できる |
| 25 | 新規インストール | 出力先選択ページが出る。`Stretheus.exe.old` は作られない |
| 26 | `Stretheus.exe` だけ旧版へ差し替えて起動 | 「前回の更新が完了していません（本体 … / 同梱物 …）」が出て、通常の更新ダイアログは出ない |
| 27 | インストール後 `%TEMP%\Setup Log*.txt` | 常に生成され、展開経路 (tar / PowerShell)・rc・退避/検証の結果が読める |
| 28 | 旧名のまま更新した端末 (`Programs\AutoEdit`) | `AutoEdit.exe` / `AutoEdit.exe.pyz.tmp` の残骸が消えている |

---

## 3.3 手動で確かめること (取得データの置き場 / ver17)

10〜25 GB の移動・ゴミ箱・実ドライブをまたぐ動きは自動テストで差し替えているため、
実機でのふるまいはここで確かめる (`docs/request/ver17/resolve.md` §10.2)。

| # | 確かめること |
|---|---|
| 1 | 既定のまま更新した利用者の置き場が動かないこと (`setting.json` の `work_dir` が `archive_work` のまま) |
| 2 | D: のフォルダを指定 → 「移す」→ VOD・プロジェクト・`.media/` が移り、**Twitch のログインが外れない**こと |
| 3 | 移動後に「編集の続き」から同じプロジェクトを開けること (素材が見つかること) |
| 4 | 「移さない」→ 次回起動で旧フォルダの回収を尋ねられること。「いいえ」なら二度と尋ねないこと |
| 5 | 移動中に「中止」→ 元が無傷で残り、設定も元のままであること (保存されない) |
| 6 | C: が足りない状態で VOD 取得 → 文言が「アーカイブ」タブの「取得データの置き場」を案内すること |
| 7 | ネットワークドライブ・存在しないドライブを指定しても固まらないこと (打鍵のたびに測らない) |
| 8 | 初回ウィザード W3 に「取得データの置き場」が出て、いまの置き場 (絶対パス) と空きが見えること (resolve §15) |
| 9 | W3 で置き場を変える → 中身は移らず、ログインは外れず、次回起動で旧フォルダの回収を尋ねられること |

---

## 4. テストを足すときの約束

* ファイル先頭に「どの要望・どの障害に対するテストか」をコメントで書く (既存の流儀)。
* ネットワーク・実 FFmpeg・実モデルは呼ばない。差し替えで応答だけを与える。
* `src/gui` を使うテストは §2-④ のガードを必ず付ける。
* 新しい設定キーを足したら `test_settings_migration` に既定値と移行の検証を足す。
* **`SettingsWindow` を作るテストは `_write_settings_file` も差し替える。**
  `load_settings()` は新しいキーやレガシー値を見つけるとその場で保存し直すため、
  `_read_settings_file` だけ差し替えるとテスト用の設定が開発端末の `setting.json` を
  上書きする (ver16 resolve2 S4 で実際に一度壊した)。
