# リリース手順書 (HowToRelease)

`src/gui/main_window.py` をメイン画面とする GUI アプリケーションを、**Web からダウンロードして実行する**
配布物（Windows 向け実行ファイル）としてリリースするための手順書。

> 対象 OS は Windows 11（開発環境）を基準とする。Python は `docs/CLAUDE.md` 準拠で **Python 3.14**。
> パッケージングには既存採用の **PyInstaller** を用い、新規依存は増やさない。
> GUI 版の spec は `src/main_window.spec`（`src/main.spec` は CLI 版の旧 spec）。

> **本書の位置づけ**: ビルドと同梱物の考え方をまとめた手引きである。
> **実際のリリース作業の正典は `installer/README.md`**（§10 の作業フロー参照）。
> 現行のアーキテクチャは `docs/design/design.md`、文書全体の索引は `docs/README.md`。

> **【重要・CUDA 不使用方針（`docs/request/ver1/resolve8.md`）】**
> 音声認識は **CPU 実行に統一**し、**CUDA ランタイム（`nvidia-*-cu12`）の同梱は廃止**した
> （配布ペイロードを約1.93GB 削減し、GitHub Releases の 2GiB 上限へ収めやすくするため）。
> 本書中の **CUDA / GPU 同梱に関する記述（§2.2・§3.5・§4 の CUDA 収集・§6・§9 の該当行）は
> 歴史的経緯として残すが、現行ビルドには適用しない**。GPU 配布は行わない。

---

## 1. 配布物の全体像

ユーザーは「ダウンロード → 解凍 → exe をダブルクリック」で起動できることを目標とする。
GUI のメイン画面は `src/gui/main_window.py` の `MainWindow`（入力動画選択・実行・進捗・字幕編集の橋渡し）。

最終的に配布パッケージへ**同梱が必要なもの**は次のとおり。

| 区分 | 内容 | 理由・注意 |
|---|---|---|
| 実行ファイル | `Stretheus.exe`（PyInstaller 生成） | GUI ランチャ（`main_window.py`）を起点に起動 |
| Python ランタイム/依存 | PyInstaller が同梱（PySide6 等） | ユーザー環境に Python 不要にする |
| 外部バイナリ | `ffmpeg.exe` / `ffprobe.exe` | **PATH 非依存**にするため必ず同梱（§3.2） |
| 設定ファイル | `setting.json` | 初期設定。書込先の扱いに注意（§3.3） |
| 音声認識モデル | faster-whisper モデル（任意） | 同梱 or 初回起動時にダウンロード（§3.4） |
| 付属物 | `README` / ライセンス / チェックサム | Web 配布の信頼性確保（§7） |

---

## 2. 依存関係の確認と固定

### 2.1 ランタイム依存

| 依存 | 用途 | 取得 |
|---|---|---|
| PySide6 | GUI（`main_window.py` / `settings_window.py` / `subtitle_editor_dialog.py`） | pip |
| faster-whisper | 音声認識（`subtitle_generator.py` で**遅延 import**） | pip（任意。未導入でもモジュール読込は可能） |
| budoux | テロップ文節改行（`subtitle_generator.py` で**遅延 import** / request11） | pip（任意。未導入時は文字数改行へ自動フォールバック。モデルJSONは spec で同梱） |
| CUDA ランタイム（cuBLAS/cuDNN/cudart/nvrtc） | **GPU 実行時**に ctranslate2 が動的ロード | pip wheel（`nvidia-*-cu12`。GPU 同梱配布時のみ。§3.5） |
| FFmpeg / ffprobe | 無音カット・焼き込み・結合・尺取得 | 外部バイナリ（pip 不可） |
| PyInstaller | パッケージング（ビルド時のみ） | pip |
| torch / torchaudio | 話者照合（`speaker_filter.py` で**遅延 import**） | pip（**配布物には同梱しない**。`main_window.spec` の `excludes` で外している / sec2 S6）。この機能は実測で不成立・既定 `off` のため、凍結配布では素通りする |
| transformers ほか | **使っていない**（`faster-whisper` の conversion extra などが推移的に引くだけ） | 同上。`excludes` で外す |

### 2.2 依存の固定（推奨）

リリースの再現性を担保するため、ビルドに用いた版を `requirements.txt`（無ければ新規作成）へ固定する。

```text
PySide6==<ビルドで使用した版>
faster-whisper==<ビルドで使用した版>
budoux==<ビルドで使用した版>   # テロップ文節改行 (request11)。spec で collect_data_files('budoux') を同梱すること
# GPU 同梱配布を行う場合のみ (CUDA ランタイムを wheel から同梱・§3.5/§4)
# ctranslate2 の要求版に合わせる (例: ct2 4.7.1 → CUDA 12 / cuDNN 9)
nvidia-cublas-cu12==<版>
nvidia-cuda-runtime-cu12==<版>
nvidia-cudnn-cu12==<版>
nvidia-cuda-nvrtc-cu12==<版>
# ビルド専用
pyinstaller==<ビルドで使用した版>
```

```powershell
# クリーンな仮想環境でビルドするのが望ましい
py -3.14 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

> FFmpeg/ffprobe は pip では入らない。公式配布（または同等のビルド）から `ffmpeg.exe` / `ffprobe.exe` を入手する。
>
> **配置先（必須）**: 入手した `ffmpeg.exe` / `ffprobe.exe` を `src/ffmpeg/` に置く（git 管理外）。`main_window.spec` が
> この2ファイルを `datas` として同梱し、実行時は `_internal/ffmpeg/` に展開される。未配置だとビルドは通るが
> 同梱が欠落し、FFmpeg 未導入PCで「FFmpeg 実行ファイルが見つかりません」となる（error 20260708）。

---

## 3. パッケージング上の重要事項（事前設計）

ビルド前に必ず押さえるべき、**Web ダウンロード配布特有**の論点。

### 3.1 GUI エントリポイント

`src/gui/main_window.py` は `main()`（`QApplication` 起動 → `MainWindow` 表示）を持ち、
パッケージ実行/単独実行の両対応（先頭の `sys.path` 補完ブロック）を備える。PyInstaller の
スクリプトに**この `main_window.py` を直接指定**できる（既存 `main.spec` が `main.py` を指定するのと同方針）。

GUI のため **ウィンドウモード（`console=False`）** でビルドする（コンソール窓を出さない）。

### 3.2 FFmpeg/ffprobe を PATH 非依存にする（必須）

**【実装済み・error 20260708】** 以下は対応済み。`ffmpeg_runner._resolve_exe()` が実行ファイルを PATH 非依存で解決する
（絶対パス → 凍結配布物の同梱物(exe/`_internal` 隣接) → PATH → 設定値、の順）。既定値も同梱相対パスを指す。

- `setting.json` / `DEFAULT_SETTINGS` の既定値は同梱パス:
  ```json
  "ffmpeg": {
      "executable": "ffmpeg/ffmpeg.exe",
      "ffprobe_executable": "ffmpeg/ffprobe.exe"
  }
  ```
- `main_window.spec` の `datas` が `src/ffmpeg/` の2ファイルを同梱し、実行時 `_internal/ffmpeg/` に展開する。
- `_resolve_exe` は `sys._MEIPASS`(=`_internal`) と exe 直下の双方を探索するため、`datas` 同梱・手動配置いずれのレイアウトでも解決できる。
- 非凍結(開発)実行では `shutil.which("ffmpeg.exe")` により従来どおり PATH の FFmpeg を解決する（後方互換）。

> 教訓: 旧構成は exe を同梱しつつ `setting.json` の値が裸の `"ffmpeg"` のままで PATH 依存だったため、
> FFmpeg 未導入PCで起動失敗した。**同梱と設定値の両方**を揃えること。

### 3.3 setting.json・ログの書込先（凍結時の注意）

`settings_window.py` は設定ファイルの場所を `__file__` 基準で解決する
（`SETTINGS_DIR = dirname(abspath(__file__))` → `setting.json`）。**PyInstaller で凍結すると `__file__`
の位置が変わる**ため、配布形態により以下の注意がある。

- **onefile（単一 exe）**: 実行時に一時展開先（`_MEIxxxx`）へ `__file__` が向く。ここは**読み取り専用かつ
  実行終了で消える**ため、`save_settings()` の保存が**失われる/失敗**する。→ GUI で設定変更を保存できない。
- **onedir（フォルダ配布）＝推奨**: exe と同階層に依存一式が展開される。設定ファイルを exe 隣／書込可能な
  場所に置く運用にしやすく、トラブルが少ない。

**本手順では onedir を推奨**する。さらに堅牢にするなら、設定・ログを書込可能な領域
（例: `%APPDATA%\Stretheus\`）へ寄せる改修が望ましい（別タスク）。ログも `logger.get_logger(log_dir="logs")`
が**カレントディレクトリ相対**で出力するため、ショートカット起動時の作業フォルダによっては想定外の場所に出る。
配布時は exe のあるフォルダを作業ディレクトリにするショートカットを用意するか、`setting.json` の
`logging.log_dir` を運用に合う値にする。

> 解消済み: かつて `settings_window.py` にあった「開始」ボタン（`MAIN_SCRIPT` =
> `src/main.py` を `sys.executable` で起動する実装）は、凍結版で機能しないため**削除された**。
> 現在の設定画面に当該ボタンは無く、実行はメイン画面（`src/gui/main_window.py`）の
> 「実行」／「採点開始」がワーカースレッドでプロセス内実行する。
> `src/main.py` は CLI 実行用として残っている（凍結版からは呼ばれない）。

### 3.4 音声認識モデル（faster-whisper）

`subtitle_cfg.whisper_model`（既定 `large-v3`）は初回利用時に HuggingFace から自動ダウンロードされ、
ユーザーのキャッシュ（`%USERPROFILE%\.cache\huggingface`）に保存される。**初回はネット接続と相応の
ダウンロード時間/容量**が必要。配布方針を選ぶ。

- **既定（推奨・配布物軽量）**: モデルは初回起動時にダウンロード。README に「初回はネット必須・時間がかかる」旨を明記。
- **オフライン配布**: モデルを同梱し、`setting.json` で軽量モデル（例 `small`/`medium`）やローカルパスを指す。
  配布サイズが大きくなるためトレードオフを判断する。

### 3.5 GPU(CUDA) 実行と CUDA ランタイムの同梱（重要）

`subtitle.whisper_device` は既定 `"auto"`。NVIDIA GPU 搭載PCでは `cuda` に解決され、音声認識を GPU 実行する。
ただし ctranslate2（faster-whisper のバックエンド）は **CUDA ランタイム DLL を実行時に動的ロード**するため、
**配布物に CUDA ランタイムを同梱しないと、GPU 搭載PCで `cublas64_12.dll is not found` 等で失敗する**
（詳細・経緯: `docs/error/20260628/resolve.md`）。

配布方針を選ぶ。

- **GPU 同梱配布（A案・本手順の既定）**: CUDA ランタイム一式を wheel から取得して同梱する（§4 の spec が自動収集）。
  - 必要 wheel（ctranslate2 の要求版に整合。**ct2 4.7.1 → CUDA 12 / cuDNN 9**）:
    `nvidia-cublas-cu12` / `nvidia-cuda-runtime-cu12` / `nvidia-cudnn-cu12` / `nvidia-cuda-nvrtc-cu12`
  - 同梱量の目安: **15 DLL / 約 1.93GB**（`nvblas`・`*.alt.dll` は ct2 未使用のため除外）。配布物総量は **約 3.9GB**。
- **CPU のみ配布（軽量）**: 上記 wheel を導入しない。§4 の spec は未導入時 CUDA 収集を自動スキップする。
  `whisper_device` を `"cpu"` にすると GPU 判定自体を行わない（CPU は `large-v3` で処理が重い点に注意）。

> **同梱しても回避できない前提**（いずれも実行時に**自動で CPU フォールバック**＝対策B が受け止める）:
> - **NVIDIA ドライバ**: ターゲットPCのドライバが CUDA 12 対応（Windows R525 以降）であること。ドライバ本体（`nvcuda.dll`）は**再配布不可で同梱不可**。
> - **VRAM/世代**: `large-v3`(float16) は約 3GB+ の VRAM が必要。

#### CPU フォールバック（対策B）

`subtitle_generator.py` の `extract()` は、GPU 実行が**構築時・デコード時のいずれで失敗しても** CPU で 1 回だけ再試行する。
これにより、CUDA 未整備・古いドライバ・VRAM 不足のPCでも**クラッシュせず CPU で完走**する（`docs/error/20260628/resolve.md` 対策B）。

---

## 4. ビルド用 spec ファイル（GUI 版）

既存 `src/main.spec`（CLI・`console=True`）とは別に、GUI 版 spec を用意する。
`src/main_window.spec` として新規作成する例（onedir・windowed）。

実際の `src/main_window.spec`（**CUDA 不使用・CPU 版** / resolve8.md）は以下。

```python
# -*- mode: python ; coding: utf-8 -*-
# GUI ランチャ(main_window.py)を起点にした windowed/onedir ビルド設定
# (docs/HowToRelease.md §4 準拠)
# 注: アイコン(gui/app.ico)を EXE へ埋め込み、実行時用に datas でも同梱する(下記参照)。
#     setting.json の同梱先は settings_window.py が __file__ 基準で参照する
#     'src/settings' に合わせる(実行時に初期設定を解決できるようにするため)。
#
# CUDA 不使用方針 (docs/request/ver1/resolve8.md): 音声認識は CPU 実行に統一したため、
# CUDA ランタイム DLL (nvidia-*-cu12) の同梱は廃止した。これにより配布ペイロードを
# 大幅に削減し、GitHub Releases の 1ファイル 2GiB 上限に収めやすくする。

a = Analysis(
    ['gui/main_window.py'],          # GUI エントリポイント
    pathex=['..'],                   # 'from src.xxx' 解決のためリポジトリルートを追加
    binaries=[],                     # CUDA 同梱は廃止 (CPU 実行のため不要 / resolve8.md)
    datas=[
        # 初期設定を実行時参照先へ同梱。開発端末のローカルパスを空へ落とした
        # 複製を作って入れる (spec 内の _build_shipped_settings / security.md F5)
        (_build_shipped_settings(), 'src/settings'),
    ],
    hiddenimports=[
        'faster_whisper',            # 遅延 import のため明示
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,           # onedir: バイナリは COLLECT 側へ
    name='Stretheus',                 # 生成される実行ファイル名
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,                       # AV 誤検知を避けるため UPX は無効
    console=False,                   # GUI: コンソール窓を出さない
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='Stretheus',                 # 出力フォルダ名 dist/Stretheus/
)
```

ポイント:
- `console=False`：GUI のためコンソール非表示。
- onedir（`exclude_binaries=True` + `COLLECT`）：§3.3 の理由で onefile より安定。
- `pathex=['..']`：エントリ `gui/main_window.py` 内の `from src.xxx` を解決するためリポジトリルートを追加（§3.1）。
- `datas` の `setting.json` 同梱先は **`src/settings`**：`settings_window.py` が `__file__` 基準で `_internal/src/settings/setting.json` を参照するため（`settings` 直下では実行時に見つからない）。FFmpeg は §5.3 で exe 隣へ手動配置。
- **開発端末の `settings/setting.json` はビルドに一切関わらない** (2026-12-27 変更)。同梱する初期設定は `_build_shipped_settings()` が **`settings_window.DEFAULT_SETTINGS` から生成**する。
  - 旧方式は開発端末のファイルを読み、危ないキーだけ空へ戻した複製を入れていたが、「空へ戻すキー」を数え上げる方式は取りこぼす。実際 **v1.8.9 までの配布物には開発端末のウィンドウ位置・分割位置・移行済みフラグ・自動保存 0 秒が載っていた** (どれも絶対パスを含まないため検査をすり抜けた)。
  - 配布物に載せたい調整値は **`DEFAULT_SETTINGS` へ書く**。setting.json を書き換えても配布物は変わらない。
  - 保険として、生成した内容に絶対パス / `api.base_url` / `archive.auth.client_secret` があればビルドを止める (`StretheusPlan/security.md` F5 / sec2 N1)。
  - インストーラは展開後にこのファイルの `output_directory` を利用者の選択で書き換えるため、**キー自体は残す**必要がある (`installer/AutoEdit.iss` §6.2)。
- `binaries=[]`：**CUDA ランタイムの同梱は廃止（CUDA 不使用・CPU 版 / resolve8.md）**。`nvidia-*-cu12` は導入・同梱しない。音声認識は CPU で実行する。
- `upx=False`：圧縮は SmartScreen/AV 誤検知を招きやすいため無効（§7）。
- `icon='gui/app.ico'` を `EXE(...)` に指定し exe へアイコンを埋め込む。実行時のウィンドウ/タスクバー用に
  `datas` へ `('gui/app.ico', 'src/gui')` を同梱し、`main_window._resolve_app_icon_path` が `sys._MEIPASS` 基準で解決して
  `QApplication.setWindowIcon` する。アイコン素材 `src/gui/app.ico` はマルチ解像度(16/32/48/64/128/256)を内包した単一 `.ico`。
- `hiddenimports` の `faster_whisper` は遅延 import のため明示。

---

## 5. ビルド手順

### 5.1 クリーンビルド

```powershell
# リポジトリ直下で実施。仮想環境を有効化済みとする
# spec を src/ に置いた場合は src を作業フォルダにして実行
Set-Location src
pyinstaller main_window.spec --clean --noconfirm
```

成功すると `src/dist/Stretheus/` に `Stretheus.exe` と依存一式が生成される
（`src/build/` は中間生成物。配布対象外）。

### 5.2 動作前提の整備（FFmpeg 同梱）

> **【現行】手で配置する必要はない。** `main_window.spec` の `datas` が
> `('ffmpeg/ffmpeg.exe', 'ffmpeg')` / `('ffmpeg/ffprobe.exe', 'ffmpeg')` を拾い、
> ビルド時に **`dist/Stretheus/_internal/ffmpeg/` へ自動で入る**
> （`src/ffmpeg/` へ置いてあることが前提・§2.2）。
> 下記のように exe 隣へ `ffmpeg/` を作ってコピーすると
> **2 重に入り、payload の zip が約 170MB 膨らむ**（2026-10-28 / v1.7.0 作業で実際に踏んだ）。

```powershell
# 同梱を確かめる（ここに 2 つあれば OK。exe 隣に ffmpeg/ を作ってはいけない）
Get-ChildItem "dist/Stretheus/_internal/ffmpeg"
# spec が拾う前の置き場所。未配置ならここへ入手した exe を置いてからビルドする
Get-ChildItem "ffmpeg"
```

同梱 `setting.json` のパスは既定で同梱相対（`ffmpeg/ffmpeg.exe`）を指しており、
`ffmpeg_runner._resolve_exe()` が `_internal/` 基準で解決する（§3.2）。

### 5.2.1 ライセンス表記の同梱（ver5 resolve2 §5.10）

同梱している第三者ソフトウェア（FFmpeg / Qt / モデルなど）は、いずれも
**再配布にあたって著作権表示とライセンス全文を添えること**を条件にしている。
`licenses/` を **exe と同じ階層**へ置く。`_internal/` の下は利用者が開く場所ではないため、
PyInstaller の `datas` ではなく**コピーで配置する**（同梱 FFmpeg と同じ理由）。

```powershell
# 1. リポジトリの licenses/ を作り直す（依存を増やした後は必ず実行する）
python tools/collect_licenses.py

# 2. 不足が無いか確認する（不足があれば終了コード 1）
python tools/collect_licenses.py --check
#    凍結配布に入っているのに manifest へ載っていない同梱物を探す
python tools/collect_licenses.py --scan-bundle

# 3. 配布フォルダへコピーする（zip 化の前）
Copy-Item -Recurse -Force "licenses" "src/dist/Stretheus/licenses"
```

> **FFmpeg は GPL ビルド**（gyan.dev full build / `--enable-gpl --enable-version3`）。
> 全文とソース入手先を `licenses/FFmpeg/` に入れている。LGPL ビルドへ替える場合は
> `tools/license_manifest.json` の該当項目も直すこと。

### 5.2.2 トラッキングぼかしのモデル同梱（ver5 resolve8 §9.4）

`main_window.spec`（と CLI 用 `main.spec`）の `datas` が **`src/models/yolox_tiny.onnx` だけ**を拾って
`_internal/src/models/` へ入れる。ver5 resolve8 で人物同定（OSNet）と身体の輪郭（MobileSAM）を
廃止したため、`src/models/` に古い `.onnx` が残っていても同梱されない（残っていれば削除してよい）。

| ファイル | 大きさの目安 | 入手 |
| --- | --- | --- |
| `yolox_tiny.onnx` | 約 20MB | YOLOX 公式配布の ONNX をそのまま置く |

**モデルが無くてもビルドは通り、アプリは通常どおり起動する。**
ぼかし機能も使える（囲んだ場所を模様の変化だけで追うようになり、追従が途切れやすくなるだけ /
ver5 resolve8 §5.13）。詳細は `src/models/README.md`。

### 5.3 配布フォルダのレイアウト（例）

```
Stretheus/                      ← これを zip 化して配布
├─ Stretheus.exe                ← メイン画面(main_window.py)起点の実行ファイル
├─ _internal/ または依存 dll 群 ← PyInstaller 生成(変更不可)
├─ settings/
│   └─ setting.json            ← 初期設定(ffmpeg パス等を配布構成に合わせる)
├─ ffmpeg/
│   ├─ ffmpeg.exe
│   └─ ffprobe.exe
├─ licenses/                   ← 同梱物のライセンス全文（§5.2.1 でコピー）
│   ├─ README.txt              ← 日本語の一覧（何が入っているか）
│   ├─ FFmpeg/LICENSE.txt
│   ├─ PySide6/LICENSE.txt
│   └─ …（依存ごとに 1 フォルダ）
├─ README.txt                  ← 動作要件・初回DL・使い方・連絡先
└─ LICENSE / サードパーティライセンス表記
```

> `licenses/` はアプリの「設定 → ぼかし → ライセンス表記を開く」からも開ける。
> アンインストール時は `{app}` ごと消えるため `AutoEdit.iss` の変更は要らない。

---

## 6. リリース前の動作確認チェックリスト

**ビルド環境ではなく、クリーンな別 PC（できれば Python 未導入）** で確認するのが理想。

- [ ] `Stretheus.exe` をダブルクリックでメイン画面（`MainWindow`）が表示される。
- [ ] 「参照...」で入力動画を選択できる。
- [ ] 「設定...」ボタンで設定画面（`SettingsWindow`）が開く。字幕タブのカラーピッカーが動作する。
- [ ] 「実行」でパイプラインが進捗バー付きで進む（無音カット→テロップ→OP/ED 結合→出力）。
- [ ] 字幕編集画面（レビュー）が出て、編集・字幕決定・キャンセルが想定どおり動く。
- [ ] FFmpeg/ffprobe が同梱パスで解決され、PATH 非依存で動作する。
- [ ] 出力ファイルが生成される。ログが想定の場所に出る（§3.3）。
- [ ] 音声認識が初回 DL（または同梱モデル）で機能する。
- [ ] GPU 搭載PCで CUDA 実行が**同梱ランタイム**で動作する（§3.5）。
- [ ] CUDA 未整備／古いドライバ／非 NVIDIA のPCで、音声認識が**CPU へ自動フォールバックして完走**する（対策B・§3.5）。
- [ ] 設定変更→保存→再起動で保持される（onedir 前提。§3.3 の制約を確認）。
- [ ] **同梱される `setting.json` の `api.base_url` が空である**（sec2 N1）。
      接続先は `src/services/config.py` の `_DEFAULT_BASE_URL` **1 箇所**で決まる仕組みに
      変わった（2026-11-07）。`main_window.spec` が同梱時に空へ落とすため通常は手当て不要。
      ビルド後の確認:
      `python -c "import json;print(repr(json.load(open(r'src/dist/Stretheus/_internal/src/settings/setting.json',encoding='utf-8-sig'))['api']['base_url']))"`
      （`''` が出れば正しい。URL が出たら spec の空へ落とす処理が効いていない）
- [ ] **`config._DEFAULT_BASE_URL` が配布先の接続先になっている**。
      現在は dev（`https://stretheusapi-dev.azurewebsites.net`）が実運用を担う（prod は未デプロイ）。
      切り替えるときは **2 か所**で済む（旧 3 か所手順は `StretheusPlan/plan.md` §7.8.4。
      同項は autoedit 側の変更に追従していないため、こちらを正とする）。
      ① `services/config.py` の `_DEFAULT_BASE_URL` を新しい URL へ。
      ② `settings_window._MANAGED_API_BASE_URLS` へ**切り替え前の URL を足す**
      （**既存の利用者**。更新インストールでは旧 `setting.json` が復元され既存値が
      温存されるため、ここを足さないと旧接続先のまま残る）。
- [ ] 開発端末で別の環境を試すときは環境変数 `STRETHEUS_API_BASE_URL` を使う
      （`setting.json` へ書くと git と配布物の両方へ載る）。凍結配布では無視される。
- [ ] **同梱される `setting.json` が `DEFAULT_SETTINGS` と一致する**（開発端末の値が混ざっていない / `StretheusPlan/security.md` F5）。
      `main_window.spec` が `general` の 4 つのパスを空へ落とした複製を同梱し、想定外の場所に
      絶対パスが残っていればビルドを止める。ビルド後の確認:
      `python -c "import json;print(json.load(open(r'src/dist/Stretheus/_internal/src/settings/setting.json',encoding='utf-8-sig'))['general'])"`
- [ ] 未ログインのまま出力しても、従来どおりポイントを消費せず透かしも入らない（ver5 resolve.md §4-5）。
- [ ] ログイン後、残高インジケータ（メイン画面右上）に残高と次回リセット日が出る。
- [ ] 残高不足のアカウントで出力すると確認ダイアログが出て、続行すると透かしが入る（R4 / R12）。

---

## 7. Web 配布特有の注意（信頼性・安全性）

ダウンロード実行型は OS/ブラウザ/AV の保護機構に引っかかりやすい。次を考慮する。

### 7.1 Windows SmartScreen / Defender

- 署名なしの新規 exe は **SmartScreen 警告**（「WindowsによってPCが保護されました」）が出る。
  README に回避手順（詳細情報 → 実行）を記載するか、**コード署名**で軽減する。
- PyInstaller 製 exe は **AV 誤検知**が起きやすい。`upx=False`（§4）、不要な hiddenimports を避ける、
  署名する、で低減する。誤検知が出たら各ベンダーへ誤検知報告を行う。

### 7.2 コード署名（**未実施**。sec2 S2 の本丸）

**現状は未署名である。** インストール先が `%LOCALAPPDATA%\Programs\Stretheus`（ユーザー書込可能）
のため、`Stretheus.exe` や `_internal\*.dll` を同一ユーザー権限で差し替えられるが、
**署名が無いので差し替えられても気づけない**（sec2 S2）。これを塞げるのは署名だけである。

証明書を調達したら、以下の手順で署名する。**証明書が無い間はビルド手順を変えなくてよい**
（`.iss` の署名設定は `/DSIGN` を渡したときだけ有効になる）。

**① signtool を Inno Setup へ登録する**（初回のみ）

Inno Setup Compiler の `[Tools]` → `[Configure Sign Tools...]` で、名前 `stretheus` として登録する。

```
"C:\Program Files (x86)\Windows Kits\10\bin\<ver>\x64\signtool.exe" sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 /a $f
```

`$f` は Inno Setup が署名対象のパスへ置き換える。`/tr`（タイムスタンプ）は**必須**で、
これが無いと**証明書の期限が切れた時点で既存の配布物まで無効になる**。

**② 本体 exe に署名する**（zip 化の前。§5.2.1 のライセンスコピーと同じ段）

```powershell
$sign = "C:\Program Files (x86)\Windows Kits\10\bin\<ver>\x64\signtool.exe"
& $sign sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 /a "src/dist/Stretheus/Stretheus.exe"
& $sign verify /pa "src/dist/Stretheus/Stretheus.exe"
```

**③ インストーラをビルドする**（`/DSIGN` を付けると `.iss` の `SignTool` が効く）

```powershell
ISCC.exe /DSIGN installer\AutoEdit.iss
```

**④ 署名を確認する**

```powershell
Get-AuthenticodeSignature "installer/Output/StretheusSetup.exe" | Format-List Status, SignerCertificate
# Status が Valid であること (NotSigned なら /DSIGN の渡し忘れ)
```

> 署名を導入したら、**自動更新にも署名検証を重ねる**こと（sec1 S1 の案 B）。
> 現在の更新は SHA-256 で検証しているが（§8.1）、ハッシュも GitHub 経由で取るため
> **配布元アカウントの侵害には無力**である。それを塞げるのは署名の検証だけである。

### 7.3 配布パッケージとチェックサム

- 配布は **インストーラ方式**（`StretheusSetup.exe`）を基本とする（`docs/request/ver1/resolve8.md`）。
  ユーザーは小さいインストーラーをDL→実行し、インストーラーが本体ペイロードを GitHub Releases から取得する。
  zip 直配布は後方互換の代替として残す。
- 改ざん検知用に **SHA-256** を公開する。
  ```powershell
  Compress-Archive -Path "dist/Stretheus/*" -DestinationPath "Stretheus-v1.0.0.zip"
  Get-FileHash "Stretheus-v1.0.0.zip" -Algorithm SHA256   # ← インストーラの PayloadSHA256 に設定
  ```
- ダウンロードページにバージョン・SHA-256・動作要件・変更点（リリースノート）を明記する。

> **インストーラ配布の詳細手順は `installer/README.md` を参照**（`.iss` の #define 設定、
> payload の zip 化/分割、`gh release create/upload` による GitHub Releases 公開、検証）。
> 配布チャネルは `evolutysystems/homepage` の Releases、ダウンロード導線は同サイト
> `src/pages/dev/Dev.tsx`（インストーラー URL へ差し替え）。

---

## 8. バージョニングとリリースノート

- セマンティックバージョニング（`vMAJOR.MINOR.PATCH`）を推奨。zip 名・exe バージョン情報・配布ページで一致させる。
- リリースノートに記載する項目: 新機能/修正、動作要件（OS/FFmpeg/ネット要否）、既知の不具合、SHA-256。
- 配布ファイル名例: `Stretheus-v1.0.0-win64.zip`。

### 8.1 インストーラのハッシュを必ず添える（**必須**。sec2 S1）

**自動更新はハッシュが無いリリースへは更新しない。** `src/utils/updater.py` は
取得したインストーラの SHA-256 を照合し、一致しないものは実行しない。
期待ハッシュは次の順で探す。

| # | 出どころ | 備考 |
| --- | --- | --- |
| 1 | GitHub API が返すアセットの `digest`（`sha256:<hex>`） | GitHub が自動で付ける。**この場合は何もしなくてよい** |
| 2 | `StretheusSetup.exe.sha256` アセット | 1 が無い場合に使う。**リリースへ一緒に上げる** |

どちらも無いと、利用者のアプリは「更新あり」を**無視して何も言わずに見送る**
（ログに `WARNING` が残る）。**利用者は更新に気づけない**ため、添え忘れは実害になる。

```powershell
# インストーラをビルドした後、リリースへ上げる前に作る
$exe = "installer/Output/StretheusSetup.exe"
(Get-FileHash $exe -Algorithm SHA256).Hash.ToLower() + "  StretheusSetup.exe" |
    Out-File -Encoding ascii "installer/Output/StretheusSetup.exe.sha256"

# アセットを 2 つとも上げる
gh release upload v1.8.3 $exe "installer/Output/StretheusSetup.exe.sha256"
```

上げ終えたら、**API から digest かアセットが見えることを確かめる**。

```powershell
gh api repos/evolutysystems/autoedit/releases/latest --jq '.assets[] | {name, digest}'
```

> このハッシュは GitHub 経由で取るため、**配布元アカウントの侵害には無力**である
> （経路上の改ざん・取り違え・TOCTOU の検知が目的）。
> 配布元の侵害まで塞ぐにはコード署名が要る（§7.2）。
>
> **移行について**: v1.8.2 以前のアプリは検証を持たない古い updater で動いているため、
> 次のリリースまではハッシュの有無にかかわらず従来どおり更新される。
> 検証が効くのは「この仕組みを載せた版から、さらに次の版へ」の更新からである。

---

## 9. 既知の注意点・トラブルシューティング

| 症状 | 原因 | 対処 |
|---|---|---|
| 設定を保存しても次回反映されない | onefile で `setting.json` が一時展開先に書かれ消える（§3.3） | onedir でビルドする／設定を書込可能領域へ寄せる改修 |
| FFmpeg 関連でエラー | PATH に FFmpeg が無い | `ffmpeg.exe`/`ffprobe.exe` を同梱し `setting.json` のパスを設定（§3.2） |
| 初回の字幕生成が遅い/失敗 | Whisper モデル未取得・ネット不通 | ネット接続を確認、または軽量/同梱モデルへ変更（§3.4） |
| 字幕生成が遅い | **CPU 実行**（CUDA 不使用方針 / resolve8.md）で `large-v3` を処理 | 仕様。必要に応じ軽量モデル（`medium`/`small`）へ変更（§3.4）。GPU(CUDA) 配布は廃止 |
| SmartScreen 警告 | 署名なし新規 exe | コード署名、または README に実行手順記載（§7） |
| AV に削除される | PyInstaller 製 exe の誤検知 | `upx=False`・署名・誤検知報告（§7.1） |
| ログが見つからない | `log_dir` がカレント相対（§3.3） | exe フォルダを作業ディレクトリにするショートカット、または `logging.log_dir` を調整 |

---

## 10. リリース作業フロー（まとめ）

> CUDA は不使用（CPU 版）。配布は**インストーラ方式**（`installer/README.md` が正典手順）。

1. クリーン仮想環境を作成し依存をインストール（§2）。**`nvidia-*-cu12` は導入しない**（CPU 版 / resolve8.md）。
2. GUI 版 spec（`main_window.spec`）でビルド（§4・§5.1。`binaries=[]`＝CUDA 非同梱）。
3. FFmpeg を同梱し `setting.json` のパスを配布構成へ合わせる（§5.2・§3.2）。
4. 本体を zip 化し SHA-256 を取得（§7.3）。2GiB 超なら分割（`installer/README.md §1.1`）。
5. `installer/AutoEdit.iss` の #define（バージョン／`PayloadParts`／`PayloadSHA256`）を設定し ISCC でコンパイル（`installer/README.md §2-3`）。
6. `gh release create/upload` でインストーラー＋payload を GitHub Releases へ公開（`installer/README.md §4`）。
7. **`setting.json` の `api.base_url` を確認する**（§6 / ver5 resolve.md §9-5）。本番 API を立てたら prod へ戻す。
8. homepage `Dev.tsx` のダウンロード URL をインストーラーへ差し替え（別リポジトリ・`installer/README.md §5`）。
9. クリーン PC で動作確認（§6・`installer/README.md §6`）。
10. （推奨）インストーラー・本体のコード署名（§7.2）。
