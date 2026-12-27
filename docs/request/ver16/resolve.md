# ver16 resolve — GPU 処理の自動判定 (設計)

作成日: 2026-12-14 / 対象 v1.8.7 (main) / 要望: `docs/request/ver16/request.md`

本書は**設計のみ**。実装は本書のレビュー後に指示を受けてから行う (`docs/CLAUDE.md`)。

---

## 0. 現状調査

### 0.1 いまのエンコード経路

書き出しのエンコード指定は、ほぼすべて `src/modules/ffmpeg_runner.py` の
`build_encode_options()` / `build_intermediate_encode_options()` の 2 関数を通る。

| 呼び出し元 | 用途 |
|---|---|
| `modules/silence_cutter.py:166, 218, 373` | 無音カット |
| `modules/subtitle_generator.py:1690` | テロップ焼き込み |
| `modules/concat_processor.py:75` | オープニング・エンディング結合 |
| `modules/blur_overlay.py:154` | ぼかし焼き込み |
| `modules/watermark_overlay.py:268` | 透かし |
| `timeline/renderer.py:442, 492` | Timeline の中間ファイル |
| `timeline/renderer.py:784` | Timeline の最終出力 |
| `archive/clip_writer.py:151, 378, 407` | アーカイブ切り抜き・結合 |

**入れ替え口が 1 か所に寄っている**ため、ここへハードウェアエンコーダの分岐を入れれば
全経路に効く。ただし次の 2 か所だけは `libx264` をベタ書きしている。

* `timeline/proxy_render.py:472` — プレビュー用プロキシ (preset は `ultrafast` 既定)
* `gui/subtitle_preview_widget.py:399` — テロッププレビュー

現行の出力指定は `-c:v libx264 -preset medium -crf 20`、出力は 1920x1080@60
(`setting.json` の `ffmpeg` セクション)。デコード側に `-hwaccel` は一切付いていない。

### 0.2 実測 (開発機 / Intel 内蔵 GPU / 1080p60 の 10 秒素材)

| 処理 | 現行 (CPU) | GPU | 比 |
|---|---|---|---|
| エンコードのみ | 8.9 秒 | 2.6 秒 (`h264_qsv`) | **3.4 倍** |
| 焼き込み + エンコード | 10.7 秒 | 5.4 秒 | **2.0 倍** |
| デコードのみ | 1.2 秒 (8 倍速) | — | 律速ではない |
| 焼き込み (libass) のみ | 3.4 秒 | GPU 化できない | — |

**焼き込みパスの上限は 2 倍**である。GPU へ移した後は 5.4 秒のうち 4.6 秒が
デコード + libass の字描きで、libass は CPU でグリフを描くため GPU では縮まない。

### 0.3 同梱 FFmpeg が持つハードウェアエンコーダと、実機での判定結果

同梱の `src/ffmpeg/ffmpeg.exe` には `qsv` / `nvenc` / `amf` / `mf` / `vulkan` / `vaapi` /
`d3d11va` / `dxva2` / `opencl` が**すでに入っている**。つまり**エンコーダ自体は追加同梱が不要**。

開発機で 640x360 の 6 フレームを各エンコーダへ流した結果:

| エンコーダ | 結果 | 所要 | 必要なもの |
|---|---|---|---|
| `h264_qsv` | **成功** | 1571 ms | Intel GPU ドライバ |
| `h264_mf` | **成功** | 393 ms | Windows (Media Foundation) |
| `h264_nvenc` | 失敗 `Cannot load nvcuda.dll` | 230 ms | NVIDIA ドライバ |
| `h264_amf` | 失敗 `DLL amfrt64.dll failed to open` | 226 ms | AMD ドライバ |
| `libx264` (基準) | 成功 | 250 ms | — |

**重要 — NVENC は CUDA の同梱を必要としない。** `nvcuda.dll` は CUDA Toolkit ではなく
**NVIDIA ディスプレイドライバに同梱される DLL** で、NVIDIA GPU の PC には既に在る。
`-hwaccel cuda` (CUDA でのデコード・フィルタ) とは別物である。したがって ver16 request の
「CUDA のように同梱が必要なものは使わない」に **NVENC は抵触しない** (→ §14 Q1 で確認)。

**使えない環境では 230 ms 前後で即座に失敗する**ため、判定は安い。

### 0.4 GPU の識別

`HKLM\SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}\NNNN`
の `DriverDesc` / `DriverVersion` を `winreg` で読むと **0.2 ms** で取れた
(開発機: `Intel(R) Graphics` / `32.0.101.8991`)。WMI (`Win32_VideoController`) は 1 秒前後
かかるため使わない。追加ライブラリも不要。

### 0.5 GPU 化できないもの

| 対象 | 事情 |
|---|---|
| 文字起こし (`faster-whisper` large-v3 / int8) | **ctranslate2 のバックエンドは CPU と CUDA のみ**。Intel / AMD GPU で回すには OpenVINO 版 whisper か whisper.cpp (Vulkan) へエンジンごと差し替えになる。ver16 の対象外とする |
| 焼き込み (libass) | CPU でグリフを描く。§0.2 のとおり上限 2 倍 |
| プレビューのフレーム取得 (`timeline/frame_source.py` / PyAV) | GPU デコードしても `QImage` へ戻すため転送で相殺される |

---

## 1. 方針

1. **判定するのは「エンコーダ」1 点に絞る。** 効果が最も大きく (§0.2)、入れ替え口が
   1 か所に寄っていて (§0.1)、追加同梱が要らない (§0.3)。
2. **判定結果は `setting.json` に覚えさせ、毎回は測らない。** GPU・ドライバ・FFmpeg・
   アプリのいずれかが変わったときだけ測り直す (§2.3)。
3. **失敗したら必ず CPU へ戻す。** 配布先の構成は分からないため、判定が通っても実ジョブで
   落ちる場合がある。落ちたら `libx264` でやり直し、その結果を覚える (§5)。
4. **既定の挙動は変えない。** 初期値は `hardware_encode: "auto"` だが、判定で使えると
   確認できるまでは今までどおり `libx264` で動く。
5. **推論 (ぼかし) の GPU 化は行わない** (§7 / §14 Q2 で決定)。唯一「同梱物が増える」項目で
   あり、request の制約に沿って見送る。画面描画 (OpenGL) は設計だけ置き、実装は後続とする (§8)。

---

## 2. 判定の設計 (新規 `src/utils/hwaccel.py`)

### 2.1 いつ測るか

**アプリ起動時には測らない** (起動が 2〜3 秒遅くなるため)。

* **最初の書き出しの直前**に 1 回だけ測る。進捗表示は「出力環境を確認しています」。
* 設定画面の「GPU で書き出す」欄に **「いま判定する」ボタン**を置き、手動でも測れる (§13)。

### 2.2 どう測るか

候補を**順に試し、最初に成功したものを採る**。候補の並び順は §0.4 で読んだ `DriverDesc`
から決める。

| 検出した GPU | 候補の順 |
|---|---|
| `Intel` を含む | `h264_qsv` → CPU |
| `NVIDIA` を含む | `h264_nvenc` → CPU |
| `AMD` / `Radeon` を含む | `h264_amf` → CPU |
| 判別できない / 複数 | `h264_qsv` → `h264_nvenc` → `h264_amf` → CPU |

`h264_mf` (Media Foundation) は共通フォールバックに**入れない** (§14 Q4 で決定)。
候補表はデータとして持つため、後から 1 行足せば追加できる。

判定コマンドは **6 フレームの実エンコード**とする (初期化が通るだけでは足りないため)。

```
ffmpeg -hide_banner -loglevel error \
  -f lavfi -i color=c=black:s=640x360:r=30:d=0.2 \
  -c:v <候補> <品質指定(§3)> -f null -
```

`returncode == 0` を成功とする。全候補が失敗したら CPU (`libx264`) を採る。
実測の所要は成功 1.5 秒以下・失敗 0.3 秒以下で、**全部外れても 1 秒前後**で終わる。

> **速度は測らない。** §0.2 のとおりハードウェアエンコーダは x264 preset medium に対して
> 明確に速く、1080p60 の実測で判断できるだけの尺を測ると判定自体に 10 秒以上かかるため。
> 「使えるなら使う」で十分とする (→ 画質の扱いは §3.2)。
>
> **※ この方針は ver16 resolve2 §1 (Q1) で改めた。** 書き出しの直前に走る自動判定は
> このまま「可否だけ」を見るが、画面から走らせる「PC性能判定」は **CPU と GPU のどちらが速いかを実測する**。
> QSV はプロセス初期化に 1.4〜1.6 秒かかるため (§6)、古い内蔵 GPU では「使えるが遅い」が起こりうる。
> 「判定自体に 10 秒以上」の懸念は、CPU 側を GPU の所要で打ち切ることで解決した (実測 6 秒前後 / resolve2 §1.1)。

### 2.3 覚え方 (キャッシュ)

`setting.json` に**指紋**と結果を持つ。指紋が食い違ったら測り直す。

```
指紋 = GPU の DriverDesc + DriverVersion (§0.4)
     + FFmpeg の version 文字列
     + アプリの version (src/version.py)
```

ドライバ更新で使えるようになる / 使えなくなる、FFmpeg を差し替えた、アプリを更新した、
のいずれでも測り直しになる。

### 2.4 保存の出口

**進行状態と同じ事故がある。** 設定画面や Timeline 編集画面は自分が読み込んだ settings を
丸ごと保存するため (ver11 resolve2 R2 / ver15 D3 と同じ形)、判定結果だけを書く専用の出口を
作る。

* `settings_window.save_hardware_probe(result)` — ファイルを読み直して
  `ffmpeg.hardware_probe` だけ差し替えて書く (`save_tutorial_state()` と同じ作り)。
* `_keep_tutorial_state_from_file()` と同様に、`save_settings()` の出口で
  `ffmpeg.hardware_probe` をファイル側の現行値へ戻す守りを足す。

---

## 3. エンコーダごとの品質指定

### 3.1 `-crf` は libx264 専用

**`setting.json` の `video_codec` を `h264_qsv` に変えるだけでは画質指定が効かない。**
開発機で確認したところ、完走はする (exit 0、`-preset medium` も受け付ける) が

```
Codec AVOption crf (Select the quality for constant quality mode) has not been used for any stream.
```

と警告が出て `-crf 20` が無視され、QSV 既定のビットレート任せ (実測 8.8 Mbps / 11 MB。
x264 crf20 は 16 MB) になる。**`build_encode_options()` に品質指定の読み替えが要る。**

| エンコーダ | 品質指定 | preset |
|---|---|---|
| `libx264` (現行) | `-crf <値>` | `-preset <値>` (そのまま) |
| `h264_qsv` | `-global_quality <値>` (ICQ) | `-preset <値>` (`veryfast`〜`veryslow` を受け付ける) |
| `h264_nvenc` | `-rc vbr -cq <値>` | `-preset p1`〜`p7` へ読み替え |
| `h264_amf` | `-rc cqp -qp_i <値> -qp_p <値>` | `-quality speed/balanced/quality` へ読み替え |

(`h264_mf` は §14 Q4 で不採用。参考値は `-rate_control quality -quality <値>`。)

読み替え表は `ffmpeg_runner` に**データとして持つ** (ハードコード禁止の方針に従い、値は
`setting.json` の `ffmpeg.hardware_quality` で上書きできるようにする / §4)。

### 3.2 画質は等価にならない — 確認が要る

`crf 20` と `global_quality 20` は**同じ画質にならない**。実装時に次を実測し、既定の
読み替え値を決める (本書では値を決め打ちしない / `docs/CLAUDE.md`「推測で setting.json を
変更しない」)。

1. 同じ素材を `libx264 -crf 20` と各ハードウェアエンコーダの複数の品質値で書き出す。
2. 出力サイズと、FFmpeg の `libvmaf` (同梱 FFmpeg に在るか要確認) か SSIM で比較する。
3. **x264 crf20 と同等以上**になる最小の品質値を既定とする。
4. 中間ファイル用の値は、**中間 → 焼き込みの 2 回を通したあと**の最終画質で比べる
   (世代損失は 1 回だけ測っても分からないため)。

実機で測れる範囲: **QSV (開発機) と NVENC (利用者の NVIDIA 機 / §14 Q6) の 2 つ**。
**AMF は検証機が無い**ため、画質値は安全側 (画質を高めに取る) で入れ、実機の報告が
得られた時点で見直す。

### 3.2.1 QSV の実測結果 (2026-12-14 / 開発機・実装時に測定)

素材は実際の出力動画 (`archive_vod_*_combined.mp4`) から 10 秒 (1920x1080 60fps /
7.0 Mbps / テロップ焼き込み済み)。VMAF は**元素材に対して**測った。

| 設定 | 所要 | サイズ | VMAF |
|---|---|---|---|
| `libx264 -preset medium -crf 20` (現行・基準) | 19.9 秒 | 8.19 MB | **95.46** |
| `h264_qsv -global_quality 18` | 5.7 秒 | 17.57 MB | 96.22 |
| **`h264_qsv -global_quality 20`** | **5.7 秒** | **13.81 MB** | **95.70** |
| `h264_qsv -global_quality 22` | 5.8 秒 | 11.09 MB | 95.00 (基準割れ) |

→ **`global_quality 20` を既定とする。** 基準 (95.46) を上回る最小のサイズになる値である。
速度は 3.5 倍、サイズは 1.7 倍。

**中間 → 焼き込みの 2 回通し** (§3.2 の手順 4):

| 経路 | サイズ | VMAF |
|---|---|---|
| CPU: crf20 → crf20 (現行) | 8.16 MB | 93.89 |
| **GPU: gq18 (中間) → gq20 (最終)** | 13.75 MB | **94.64** |
| GPU: gq20 (中間) → gq20 (最終) | 13.08 MB | 94.56 |

→ **中間は `intermediate_quality: 18`** とする。2 回通しても**現行の CPU 経路より
画質が良い** (94.64 > 93.89) ため、世代損失は問題にならない。

### 3.3 中間ファイルと最終出力

`build_intermediate_encode_options()` は中間ファイル用で、直後に焼き込みで再エンコード
されるため画質を落としてよい設計になっている (quality resolve3 R3a)。

**中間も最終も GPU を使う** (§14 Q3 で決定)。ハードウェアエンコードを中間にも使うと
世代損失が 2 回重なるため、**中間には高めの画質値 (低 qp / 低 global_quality) を入れて
抑える**。中間の画質は既存の `intermediate_crf` と同じ考え方で別枠に持ち、§3.2 の実測で
決める。

> 既存の `intermediate_crf` は「中間は直後に再エンコードされるので画質を落としてよい」と
> いう前提だったが、**GPU では逆に中間を締めて世代損失を抑える**。向きが反対になるため、
> ハードウェア用の中間画質は `intermediate_crf` とは別のキーにする (§4)。

---

## 4. `setting.json` の定義 (追加)

`ffmpeg` セクションへ追加する。**既存キー (`video_codec` / `preset` / `crf`) は変更しない。**

```jsonc
"ffmpeg": {
    // 既存キーはそのまま
    "hardware_encode": "auto",        // auto | off | h264_qsv 等の明示指定 (既定 auto / §14 Q5)
    "hardware_scope": "all",          // all | intermediate_only | final_only (切り戻し用 / §3.3)
    "hardware_probe": {               // 判定の結果 (アプリが書く。手で書く値ではない)
        "fingerprint": "",
        "encoder": "",                // "" = CPU を使う
        "checked_at": "",
        "failures": 0                 // 実ジョブでの失敗回数 (§5)
    },
    "hardware_quality": {             // §3.1 の読み替え。値は §3.2 の実測で決める
        // quality = 最終出力 / intermediate_quality = 中間ファイル (世代損失を抑えるため締める)
        "h264_qsv":   { "quality_opt": "-global_quality", "quality": 20, "intermediate_quality": 18, "preset": "medium" },
        "h264_nvenc": { "quality_opt": "-cq", "quality": 23, "intermediate_quality": 20, "preset": "p4", "extra": ["-rc", "vbr"] },
        "h264_amf":   { "quality_opt": "-qp_i", "quality": 22, "intermediate_quality": 20, "quality_mode": "balanced", "extra": ["-rc", "cqp"] }
    }
}
```

**注意 — `ffmpeg` は入れ子補完の対象外。** `settings_window.py:1775-1785` を見ると
入れ子の既定補完は `timeline` / `subtitle` / `ui` / `blur` / `archive` / `tutorial` の
6 セクションにしか掛かっていない。`hardware_probe` / `hardware_quality` は入れ子なので、
**`_fill_ffmpeg_nested_defaults()` を足して 1775 行の並びへ追加しないと、更新で入った
既存利用者の `setting.json` に現れない** (ver15 resolve §2.3 と同じ落とし穴)。

**配布物のサニタイズ。** `src/main_window.spec` の `_build_shipped_settings()` は
`general` の 4 キーと `recent` 系しか空に戻さない。**`hardware_probe` は開発機の判定結果
(= `h264_qsv`) がそのまま配布物へ載るため、ここでも既定へ戻す必要がある**
(ver15 の `tutorial.state` とまったく同じ事故。パスを含まないので絶対パス検査にも掛からない)。

---

## 5. 実ジョブでの失敗とフォールバック

判定が通っても、尺・解像度・同時実行・ドライバの状態で実ジョブが落ちることがある。

* `ffmpeg_runner.run_ffmpeg_progress()` がハードウェアエンコーダで `FFmpegError` を返したら、
  **同じコマンドの `-c:v` と品質指定だけを CPU 用へ差し替えて 1 回だけやり直す。**
* やり直しが成功したら `hardware_probe.failures += 1` を記録し、
  **2 回失敗したら `encoder` を空へ戻して以後は CPU で動く** (毎回 2 度手間になるのを防ぐ)。
* 利用者には「GPU での書き出しに失敗したため CPU で続行しました」と**処理を止めずに**伝える。
* ディスク不足 (`DiskSpaceError`) とキャンセルはフォールバックの対象外 (原因が別のため)。

---

## 6. 適用範囲

| 処理 | ver16 で GPU 化 | 備考 |
|---|---|---|
| 無音カット | ○ | 中間生成。§3.3 の選択しだい |
| テロップ焼き込み | ○ | 上限 2 倍 (§0.2) |
| 結合 (OP/ED・切り抜き) | ○ | 再エンコードで繋ぐ場合のみ |
| ぼかし・透かしの焼き込み | ○ | |
| Timeline の中間 / 最終 | ○ | |
| プレビュー用プロキシ | **×** | 実装時に見送り。下記参照 |
| テロップのプレビュー | **×** | 同上 (`subtitle_preview_widget.py:399`) |
| デコード (`-hwaccel`) | **×** | 8 倍速で律速ではない (§0.2)。`d3d11va` 併用でも 3.79→3.32 秒で誤差 |
| GPU フィルタ (`scale_qsv` 等) | **×** | libass が CPU 上のフレームを要求し、`hwupload`/`hwdownload` の往復で相殺される |
| 文字起こし | **×** | §0.5 |

**プレビュー系を GPU 化しない理由 (実装時に判明 / 当初は ○ としていた)。**
`timeline.preview.proxy` は `scale 0.5` (1080p なら 960x540)・`crf 28`・`preset ultrafast`・
`tile_sec 4.0` で、**4 秒ぶんの小さなタイルを 1 本ずつ**作る作りだった。一方 QSV は
**プロセスごとの初期化に実測 1.4〜1.6 秒**かかる (§0.3 の判定時間はほぼ全部この初期化)。
つまりタイル 1 枚の実エンコードより初期化のほうが長く、**GPU にすると遅くなる**。
テロッププレビュー (`subtitle_preview_widget.py`) も同じく短い断片を作る口のため外す。
プレビューを軽くする手は §8 (OpenGL ビューポート) の側にある。

---

## 7. 推論 (ぼかし) の GPU 化 — 不採用 (記録)

`src/blur/models.py:110` の `InferenceSession` は `src/blur/config.py:59` の
`providers` 設定をそのまま渡す作りになっており、**コード側は既に対応済み**。
`blur.model.providers` を `["DmlExecutionProvider", "CPUExecutionProvider"]` にすれば
Intel / AMD / NVIDIA を問わず DirectX 12 世代の GPU で回る (CUDA 不要)。

* 現状: `onnxruntime 1.24.4` (CPU ビルド)。`get_available_providers()` は
  `['AzureExecutionProvider', 'CPUExecutionProvider']` のみ。
* 必要な変更: `onnxruntime` を **`onnxruntime-directml` へ差し替え** (両者は同一の
  `onnxruntime` 名前空間で**排他**)、`DirectML.dll` を PyInstaller で同梱。
* 同梱サイズの実測: `onnxruntime` 12.0 MB → `onnxruntime-directml` 23.9 MB (wheel)。
  **差し引き約 +12 MB。**
* 効果の見込み: YOLOX-tiny の CPU 推論が **103 ms/フレーム (約 10 fps)**。GPU 化の
  倍率は未計測。

**結論: ver16 では行わない (§14 Q2 で決定)。** ver16 で唯一「同梱物が増える」項目であり、
`blur.ui_enabled` が `false` で既定では画面に出ない機能のため、request の制約
(同梱が必要なものは使わない) に沿って見送る。`blur.model.providers` の設定は現状のまま
`["CPUExecutionProvider"]` とし、**コード側は変更しない** (将来やるときは設定値の変更と
パッケージ入れ替えだけで足りる)。

---

## 8. 画面を軽くする (OpenGL ビューポート) — 後続

`gui/timeline/preview_panel.py` の `QGraphicsView` は既定のラスタ描画のままで、
`SmoothPixmapTransform` (同 815 行) による拡大縮小が CPU に乗っている。
`setViewport(QOpenGLWidget())` で拡大縮小・スクラブ・テロップのドラッグが GPU 合成になる。

* 追加同梱なし (PySide6 に同梱。ソフトウェア OpenGL のフォールバックも持つ)。
* ただし**画面の見た目に関わる変更**のため、本書では設計までとし、実装は
  `docs/layout/timeline_editor.html` で見た目を確かめてから指示を受けて行う
  (当初は「Figma での吟味後」と書いていたが、autoedit に Figma を使う体制は無い / resolve2 前書き)。
* 古い GPU / リモートデスクトップで描画が崩れる例があるため、`ui.opengl_preview` で
  切り戻せるようにする。

---

## 9. モジュール構成

```
src/utils/hwaccel.py          [新規] GPU の識別・候補の列挙・判定の実行・指紋の生成
src/modules/ffmpeg_runner.py  [変更] build_encode_options に読み替えと分岐 / 失敗時の再試行
src/settings/settings_window.py [変更] DEFAULT_SETTINGS へ 4 キー追加 /
                                      _fill_ffmpeg_nested_defaults / save_hardware_probe /
                                      save_settings の出口の守り
src/timeline/proxy_render.py  [変更] libx264 ベタ書きを外す
src/gui/subtitle_preview_widget.py [変更] 同上
src/main_window.spec          [変更] _build_shipped_settings で hardware_probe を既定へ戻す
```

`hwaccel.py` は **Qt を import しない**。判定は `settings` の dict を受けて dict を返す
純ロジックに寄せ、保存だけ `settings_window` へ委ねる (`tutorial/state.py` と同じ作り)。

---

## 10. ログ

* 判定の開始・各候補の結果 (エンコーダ名 / returncode / 所要 ms) を INFO で残す。
* 採用したエンコーダと指紋を INFO で残す。
* 実ジョブでのフォールバックは WARNING。2 回目で CPU へ固定したことも WARNING。
* **ログ送信には GPU 名とドライバ版だけを載せ、パスや利用者情報は載せない。**

---

## 11. 既存実装への影響

| 心配 | 手当て |
|---|---|
| 画質が落ちる | §3.2 の実測で x264 crf20 と同等以上になる値を既定にする。`hardware_encode: "off"` で完全に現行へ戻せる |
| 判定で起動が遅くなる | 起動時には測らない (§2.1)。最初の書き出し前に 1 回・最大 1〜2 秒 |
| GPU が無い PC で遅くなる | 失敗は 1 候補あたり 0.3 秒以下。結果を覚えるので 2 回目以降は 0 秒 |
| 実ジョブで落ちる | 1 回だけ CPU で再試行し、2 回失敗で CPU 固定 (§5) |
| 開発機の判定結果が配布される | `_build_shipped_settings()` で既定へ戻す (§4) |
| 更新組の `setting.json` に新キーが現れない | `_fill_ffmpeg_nested_defaults()` を足す (§4) |
| 他画面の保存で判定結果が巻き戻る | 専用の保存出口と出口の守り (§2.4) |

**パイプラインの手順・編集情報 (`src/timeline`) には触れない。** 変わるのは
FFmpeg へ渡す `-c:v` と品質指定だけである。

---

## 12. テスト

Qt も GPU も要らない範囲を単体テストで固める (`tests/test_hwaccel.py` 新規)。

| 観点 | 期待 |
|---|---|
| 候補の並び | `DriverDesc` が Intel → qsv 先頭 / NVIDIA → nvenc 先頭 / 不明 → 全部 |
| 判定 (成功をモック) | 最初に成功した候補を採り、残りは試さない |
| 判定 (全部失敗) | `encoder` が空 = CPU |
| 指紋 | GPU 名・ドライバ版・FFmpeg 版・アプリ版のどれが変わっても別の指紋になる |
| `hardware_encode: "off"` | 判定を一切行わない |
| 品質の読み替え | 各エンコーダで `-crf` が出ず、表どおりのオプションが出る |
| 中間と最終の画質 | 中間は `intermediate_quality`、最終は `quality` が出る (§3.3) |
| `libx264` のとき | **現行とバイト単位で同一のオプション列**を返す (切り戻し経路) |
| フォールバック | 1 回目の失敗で CPU 用コマンドへ差し替えて再試行。`failures` が増える |
| 2 回失敗 | `encoder` が空へ戻る |
| 保存の出口 | 古い settings を丸ごと保存しても `hardware_probe` がファイル側の値のまま残る |
| 入れ子補完 | `ffmpeg` に `hardware_probe` が無い設定を読むと補完される |

手動チェック (`docs/design/test_matrix.md` へ追加): 実機 3 構成 (Intel / NVIDIA / GPU なし)
での書き出しと、出力の見た目の確認。**AMD 機は検証機が無いため対象外**とし、
AMF は安全側の画質値で出す (§14 Q6)。

---

## 13. 設定画面 (実装済み / 詳細は resolve2)

「一般」タブの出力品質の並びへ足す。

> **本節は ver16 resolve2 で置き換えた。** 「いま判定する」ボタンは「PC性能判定」という
> 独立した機能になり、可否だけではなく CPU と GPU の速さを比べる (resolve2 §3)。
> 見た目の確認は `docs/layout/settings_window.html` で行った (Figma は使わない)。
> 実装済みの画面は resolve2 §3 / §9 を正とする。

```
GPU で書き出す : (●) 自動  ( ) 使わない  ( ) 指定する [h264_qsv ▼]
                 判定結果: Intel(R) Graphics / h264_qsv を使用   [いま判定する]
```

* 「自動」が既定。判定前は「未判定」と出す。
* 「指定する」は `setting.json` を手で書く利用者向けの隠し値ではなく、**サポート時に
  切り分けるための口**として出す。

---

## 14. 確認済みの決定 (2026-12-14 / 利用者回答)

| # | 論点 | 決定 |
|---|---|---|
| **Q1** | NVENC を候補に入れてよいか | **(a) 入れる**。`nvcuda.dll` は CUDA Toolkit ではなく NVIDIA ドライバ同梱の DLL で、配布物は増えない (§0.3) |
| **Q2** | ぼかしの DirectML 化 | **(c) やらない**。ver16 で唯一同梱物が増える項目 (+12 MB) で、既定で画面に出ない機能のため。コードは変更しない (§7) |
| **Q3** | 中間ファイルにも GPU を使うか | **(a) 中間も最終も GPU**。中間は高めの画質値で締めて世代損失を抑える。値は実測で決める (§3.2 / §3.3) |
| **Q4** | `h264_mf` を共通フォールバックに入れるか | **(b) ベンダー固有のものだけ**。品質指定の幅が狭く、Intel 機では結局同じ QSV を OS 経由で叩くだけのため。候補表に 1 行足せば後から追加できる (§2.2) |
| **Q5** | 最初のリリースの既定値 | **(a) auto**。実ジョブの失敗は CPU へ自動で戻るため (§5)。ただし画質実測が済んだエンコーダから順に有効化する (§3.2) |
| **Q6** | NVENC / AMF の検証機 | **NVIDIA 機あり・AMD 機なし**。QSV と NVENC は実機で詰め、**AMF は安全側の画質値で出して実機の報告を待つ** (§3.2) |

---

## 15. 作業の順番 (実装の指示が出たあと)

| # | 作業 |
|---|---|
| S1 | `hwaccel.py` の判定ロジック + 単体テスト (GPU 不要・モックで固める) |
| S2 | `setting.json` / `DEFAULT_SETTINGS` / 入れ子補完 / 専用の保存出口 |
| S3 | `build_encode_options` の読み替えと分岐 (`libx264` のときは現行と同一) |
| S4 | §3.2 の画質実測 → 既定の品質値を決めて `hardware_quality` へ入れる。**QSV は実測済み (§3.2.1)**。NVENC は NVIDIA 機での実測が残っている。AMF は検証機が無いため安全側の値のまま |
| S5 | 実ジョブのフォールバック (§5) |
| S6 | ~~`proxy_render.py` / `subtitle_preview_widget.py` のベタ書き解消~~ → **見送り** (§6 の理由により、GPU にすると遅くなる) |
| S7 | `_build_shipped_settings()` のサニタイズ追加 |
| S8 | ~~設定画面 (Figma 吟味後)~~ → **resolve2 で「PC性能判定」として設計し直し、実装済み** (resolve2 S1-S5) |
| S9 | 現行文書への反映: `docs/design/design.md` の設定一覧・`test_matrix.md` の手動チェック |
