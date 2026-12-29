# 更新しても古いままになる (「新しいバージョン v1.8.9 が公開されています」が消えない) 原因と修正設計書

現象の報告: `docs/error/20261229/error.md`
> v1.8.9 のインストールが完了して Stretheus を開くと、また「新しいバージョン v1.8.9 が公開されています」と出る。
> v1.8.9 の設定画面の修正 (字幕タブの 2 列ならべ) も適用されていない。

本書は `docs/CLAUDE.md`「実装前に設計を行うこと」に従う **設計書** である。
**実装状況は §10 を参照** (R1〜R6 は実装済み。R4 の長期案「payload の受け渡し」は別タスクとして残した)。

調査対象:
- インストール版 `%LOCALAPPDATA%\Programs\AutoEdit`
- アプリログ `%LOCALAPPDATA%\Programs\AutoEdit\logs\autoedit_20261229.log`
- 配布物 `evolutysystems/autoedit` の `v1.8.9` (`Stretheus-v1.8.9.zip` / `StretheusSetup.exe`)
- `installer/AutoEdit.iss` / `src/utils/updater.py` / `src/gui/main_window.py`

---

## 1. 結論（先に要点）

**リリース物は正しい。壊れているのはインストーラの展開である。**

インストーラは payload (`Stretheus-v1.8.9.zip`) をインストール先へ上書き展開するが、
**`Stretheus.exe` だけが更新されず、古い v1.8.7 のまま残っていた。**
PyInstaller onedir では **アプリの Python コード一式 (PYZ) が `Stretheus.exe` の中にある**ため、
exe が古いままだと `_internal` をいくら入れ替えても**動くコードは旧版のまま**になる。

その結果、同じ 1 つの原因から報告の 2 症状が同時に出る。

| 症状 | 理由 |
|---|---|
| 「新しいバージョン v1.8.9 が公開されています」が毎回出る | 旧 exe の `__version__` が `1.8.7` のため、`updater.is_newer("v1.8.9", "1.8.7")` が真を返し続ける |
| 設定画面 (字幕タブ) の修正が入っていない | 修正コードは v1.8.9 の exe 内の PYZ にあり、その exe が置かれていない |

**なぜ exe だけ置き換わらないか**: 展開のとき **Stretheus が起動中**で、Windows は実行中の exe を
上書き/削除できない。`ExtractZip()` は tar.exe が 1 ファイル失敗して `rc=1` を返すと PowerShell
`Expand-Archive -Force` へフォールバックするが、**PowerShell はロック済みファイルの失敗を終了コードに反映せず 0 を返す**。
インストーラはこれを成功とみなし、**「インストール完了」と表示して終わる** (展開結果の検証が無い)。

| # | 原因 | 影響 |
|---|---|---|
| A | 起動中のインストール先へ上書き展開しており、実行中 exe の置換に失敗する | 更新が**まるごと無効**になる (§3) |
| B | `ExtractZip()` が PowerShell の `rc=0` を成功と信じ、展開結果を検証していない | 失敗が**利用者にもログにも出ない** (§4) |
| C | 起動中アプリを検知する仕掛け (AppMutex 等) が無い | 「閉じてから再実行」を促せない (§4) |
| D | アプリ側に「中途半端な更新」を気づく手段が無い | 更新ダイアログが**無限に出続ける** (§6-R5) |

---

## 2. 証拠

### 2-1. アプリ自身が 1.8.7 だと言っている

`%LOCALAPPDATA%\Programs\AutoEdit\logs\autoedit_20261229.log` (インストール直後の起動)

```
2026-12-29 10:37:23,476 [INFO] src.utils.updater: 更新あり: 1.8.7 -> v1.8.9
2026-12-29 10:38:27,744 [INFO] src.utils.updater: 更新あり: 1.8.7 -> v1.8.9
2026-12-29 10:39:56,426 [INFO] src.utils.updater: 更新あり: 1.8.7 -> v1.8.9
```

`v1.8.8` も `v1.8.9` も入っていない。**Dec 4 (= v1.8.7) の exe がそのまま動き続けている。**

### 2-2. インストール先は exe だけが古い

`Stretheus-v1.8.9.zip` の中央ディレクトリ (586 エントリ) の CRC-32 と、インストール先の実ファイルを全件照合した結果:

```
entries=586 match=567 differ=2 missing=0
  DIFFER _internal\src\settings\setting.json  zip=30911 installed=30677   ← 仕様どおり (利用者設定を復元)
  DIFFER Stretheus.exe                        zip=12976580 installed=12884603 ← 置き換わっていない
```

タイムスタンプも符合する。

| ファイル | 更新日時 | 由来 |
|---|---|---|
| `_internal\*` (大半) | 2026-12-27 17:51 | v1.8.9 ビルド (= zip 内の格納時刻) |
| `Stretheus.exe` | **2026-12-04 10:05** | **v1.8.7 ビルド** |
| `unins000.exe` / `licenses` | 2026-12-29 10:38-10:39 | 今回のインストール |

### 2-3. リリース物は正しい

`Stretheus-v1.8.9.zip` から `Stretheus.exe` を取り出し、埋め込み PYZ の `src.version` を復号した結果:

```
released build src.version consts: ('1.8.9', None)
```

`src/version.py` = `1.8.9`、`installer/AutoEdit.iss` の `MyAppVersion` = `1.8.9`、
GitHub の最新タグ = `v1.8.9`、payload の SHA-256 = `.iss` の `PayloadSHA256` と一致。
**リリース手順側のミスではない。**

### 2-4. 再現実験 (ロック中のファイルを含む zip の展開)

ロックしたファイル `b.exe` を含む展開先に、同名ファイルを持つ zip を展開した。

```
--- tar ---
b.exe: Can't unlink already-existing object: Permission denied
tar.exe: Error exit delayed from previous errors
tar exit=1
a.txt = NEW-A   b.exe = OLD-B   c.txt = NEWC      ← ロック対象だけ旧版のまま

--- Expand-Archive (フォールバック) ---
Remove-Item : Cannot remove item ...\b.exe because it is being used by another process.
ps exit=0                                          ← 失敗しているのに 0
a.txt = NEW-A   b.exe = OLD-B   c.txt = NEWC
```

**本番で起きたことと完全に一致する** (= 他は全部入れ替わり、exe だけ旧版、インストーラは成功と表示)。

### 2-5. 実行中の exe は「名前を変える」ことはできる (修正方針の裏付け)

```
running pid=26752 exited=False
RENAME OK (running exe renamed)   ← 実行中のまま改名できる
NEW FILE PLACED OK                ← 空いた元パスへ新しい exe を置ける
still running? True               ← 旧プロセスはそのまま動き続ける
```

Windows は実行中イメージの**上書き・削除**を拒むが、**改名は許す**。これが §6-R2 の根拠である。

---

## 3. なぜ「起動中」に展開が走るのか

アプリ内自動更新の手順は次のとおり (`src/gui/main_window.py`)。

```
起動 → 更新チェック → 「更新しますか」→ DL (約 350MB / 数十秒〜数分)
     → 「更新プログラムを起動します」→ launch_installer() → QApplication.quit()
```

インストーラ側は起動後に**もう一度 payload を 350MB ダウンロード**してから展開する。
つまり**展開が始まるのは数分後**で、その間にアプリを開き直せば簡単に重なる。
実際 §2-1 のログは 10:37/10:38/10:39/10:42 と**展開中 (10:38-10:39) にアプリが起動していた**ことを示す。

重なる経路はほかにもある。いずれも利用者から見れば普通の操作である。

1. ダウンロード中に暇なのでアプリを開き直す (今回これ)
2. 自動更新を使わず、ホームページから落とした `StretheusSetup.exe` をアプリを開いたまま実行する
3. インストーラ末尾の「Stretheus を起動する」で起動 → 続けてもう一度インストーラを流す

> 補足: `QApplication.quit()` 後にプロセスが残る可能性もあるが、今回のログは
> **10:38:25 頃に新しいプロセスが起動している** (新規の起動ログが出ている) ため、
> 「終了しなかった」ではなく「開き直した」と読める。どちらにせよ **§6 の対策で両方とも塞がる**。

---

## 4. 失敗が黙って通る仕掛け (`installer/AutoEdit.iss`)

```pascal
{ 第一候補: tar.exe }
if Exec(sysTar, '-xf "' + ZipFile + '" -C "' + DestDir + '"', '', SW_HIDE, ewWaitUntilTerminated, rc) and (rc = 0) then
begin Result := True; Exit; end
else Log('tar.exe 展開失敗 (rc=...)。PowerShell へフォールバックします。');

{ フォールバック: PowerShell Expand-Archive -Force }
if Exec(psExe, '... Expand-Archive ... -Force', '', SW_HIDE, ewWaitUntilTerminated, rc) and (rc = 0) then
  Result := True        { ← ロック失敗でも rc=0 なのでここに来る }
```

問題は 3 つある。

1. **判定が終了コードだけ**。PowerShell の `rc=0` は「全ファイル置けた」を意味しない (§2-4)。
2. **展開後の検証が無い**。`PrepareToInstall` は `ExtractZip` が True を返した時点で先へ進み、
   `Stretheus.exe` が本当に新しくなったか見ていない。
3. **ログが残らない**。`[Setup]` に `SetupLogging` が無いため、Inno のログは `/LOG` 指定時しか出ない。
   `Log()` で書いている診断情報が**既定では消える**ので、再現調査のとっかかりが無い。

加えて `AppMutex` が無いため、Inno 標準の「アプリを終了してください」も出ない。

> なお `_internal` 配下の DLL も、起動中なら同じ理由で置換に失敗しうる。
> 今回たまたま全件一致したのは、Python/PySide6 の版が v1.8.7 から変わっておらず
> **中身が同一だった**ためで、「ロックされていなかった」証拠ではない。
> 版を上げたリリースでは **exe と DLL が食い違った壊れ方**になり得る (起動不能)。

---

## 5. 影響範囲

- **今回だけの事故ではない**。この端末は v1.8.8 のインストールでも exe が置き換わっておらず、
  Dec 4 (v1.8.7) のまま 2 回連続で「更新したのに古い」状態だった。
- **利用者全員に起こりうる**。自動更新経路ではダウンロードに数分かかるため、その間にアプリを
  開き直せば誰でも踏む。しかも**失敗の表示が一切無い**ため、本人は更新済みだと思い込む。
- **サポートから見えない**。アプリログの `更新あり: 1.8.7 -> v1.8.9` が唯一の手掛かりで、
  インストーラ側の証跡は残らない。
- **「更新しても直らない」不具合報告の原因になる**。修正を入れたつもりの版が実際には動いていない。

---

## 6. 修正設計

優先度 R1 → R5 の順。R1〜R3 は `installer/AutoEdit.iss` だけで完結し、アプリ側の変更を要しない
(= 既に壊れている端末も、次のインストーラから救える)。

### R1 (必須) 展開の前に exe を退避してから展開する

実行中 exe は上書きできないが**改名はできる** (§2-5)。展開前に元パスを空ければ、
**アプリが起動したままでも新しい exe を置ける**。

`PrepareToInstall` の「4) インストール先へ展開」の直前に入れる。

```pascal
{ 旧 exe を退避して展開先の元パスを空ける (error 20261229 §6-R1)。
  実行中の exe は上書き・削除できないが改名はできる。これをしないと
  「起動中のまま更新 → exe だけ旧版」という半端な状態で完了扱いになる。 }
function StashRunningExe(const AppDir: String; var StashPath: String): Boolean;
var
  exePath: String;
begin
  Result := True;
  StashPath := '';
  exePath := AppDir + '\{#MyAppExeName}';
  if not FileExists(exePath) then Exit;          { 新規インストールは何もしない }

  StashPath := exePath + '.old';
  DeleteFile(StashPath);                          { 前回の退避物が残っていれば消す (失敗は無視) }
  if not RenameFile(exePath, StashPath) then
  begin
    StashPath := '';
    Result := False;                              { 改名すら通らない = 想定外。呼び出し側で中止 }
  end;
end;
```

- 退避名は `Stretheus.exe.old` 固定とし、**次回インストール時と アンインストール時に消す**
  (`[UninstallDelete]` は既に `{app}` を丸ごと消すので追加不要)。
- 旧プロセスは退避後も `.old` を掴んだまま動き続ける。削除に失敗しても害は無い (次回消える)。

### R2 (必須) 展開後に exe が置けたことを検証し、ダメなら中止する

R1 で元パスを空けてあるので、**展開後に `Stretheus.exe` が存在するか**だけで判定できる
(新規に作られた = 確かに展開された)。失敗時は退避を**戻してから**中止し、
壊れた状態 (exe が無い) で放置しない。

```pascal
{ 4) インストール先へ展開 }
ForceDirectories(appDir);
if not StashRunningExe(appDir, stashPath) then
begin
  Result := '更新の準備に失敗しました。Stretheus を終了してから、もう一度実行してください。';
  Exit;
end;

if not ExtractZip(mergedZip, appDir) then
begin
  if stashPath <> '' then RenameFile(stashPath, appDir + '\{#MyAppExeName}');   { 元に戻す }
  Result := 'インストールファイルの展開に失敗しました。空き容量・権限を確認してください。';
  Exit;
end;

{ 展開結果の検証: 本体 exe が確かに置かれたか (error 20261229 §6-R2)。
  tar/PowerShell は個々のファイルの失敗を終了コードに反映しないことがあるため、
  終了コードではなく「置けたか」を見る。 }
if not FileExists(appDir + '\{#MyAppExeName}') then
begin
  if stashPath <> '' then RenameFile(stashPath, appDir + '\{#MyAppExeName}');
  Log('展開後に本体 exe がありません。展開が失敗しています。');
  Result := '本体ファイルを更新できませんでした。Stretheus を終了してから、もう一度実行してください。';
  Exit;
end;
```

> 期待ハッシュで照合する案 (`#define PayloadExeSHA256` を足す) も検討したが、
> **リリース毎に手で書き写す値が 1 つ増える**ため採らない。
> R1 で元パスを空けてから存在を見れば、同じ強さの検証になる。

### R3 (必須) 起動中なら利用者に閉じてもらう + 失敗を必ず記録する

R1/R2 で exe は救えるが、**`_internal` の DLL は救えない** (§4 末尾)。
「閉じてから入れ替える」を基本線にする。

1. `[Setup]` に `AppMutex=StretheusAppMutex` を足し、アプリ起動時に同名の mutex を作る
   (`src/gui/main_window.py` の `main()` で `ctypes.windll.kernel32.CreateMutexW(None, False, "StretheusAppMutex")`。
   セッション内で足りるので `Global\` は付けない = 標準権限で作れる)。
   これで Inno 標準の「アプリを終了してください」ダイアログが出る。
   - ただし **mutex を作るのは新しい版だけ**なので、今回のような旧版からの更新では出ない。
     だからこそ R1/R2 を必須にしている。
2. `[Setup]` に `SetupLogging=yes` を足し、`%TEMP%\Setup Log*.txt` を常に残す。
   `Log()` で書いている診断がサポート時に読める。
3. `ExtractZip` のフォールバック時は、PowerShell の `rc` を信じきらない旨をコメントに明記し、
   `Log()` へ `rc` と採用した経路を残す。

### R4 (推奨) インストーラが二重ダウンロードしないようにする (重なる時間を短くする)

アプリ内自動更新は `StretheusSetup.exe` を落とし、その `StretheusSetup.exe` がさらに payload 350MB を落とす。
**この数分がそのまま「アプリを開き直せる時間」**になっている。

短期の案 (今回の修正に含めてよい):
- 更新完了ダイアログ (`_on_update_downloaded`) の文言を
  「更新中は Stretheus を開かないでください」と明示する。
- `launch_installer` の後、`QApplication.quit()` ではなく**ウィンドウを閉じて終了を確実にする**
  (`QApplication.quit()` 単独ではワーカー次第でプロセスが残り得るため、終了経路を一本化する)。

長期の案 (別タスク):
- アプリ側が落とした payload をインストーラへ渡し、二重ダウンロードを無くす
  (`/PAYLOAD=<path>` を受け取り、あればダウンロードページを省く)。

### R5 (推奨) 半端な更新をアプリ自身が気づく

exe (コード) と `_internal` (データ) の版が食い違っている状態を、アプリが検知して伝える。
検知できれば、同じ事故が再発しても**「更新ダイアログが毎回出る」で終わらせずに原因へ誘導できる**。

1. `src/main_window.spec` の `datas` に**ビルド版数の目印**を同梱する
   (`_build_shipped_settings()` と同じ作りで `src/version.txt` を生成し `'src'` へ入れる)。
2. 起動時に `__version__` (exe 内) と `_internal/src/version.txt` (展開物) を比べ、
   食い違っていたら更新チェックより先に案内を出す。

```python
# 更新が中途半端に終わっていないか確かめる (error 20261229 §6-R5)
# exe (コード) と _internal (同梱データ) の版がずれているときは、
# 展開に失敗した痕跡である。更新を勧める前にこちらを伝える。
def _detect_broken_update():
    if not getattr(sys, "frozen", False):
        return None
    path = os.path.join(getattr(sys, "_MEIPASS", ""), "src", "version.txt")
    ...  # 読めなければ None (判定しない)
```

文言案:
> 前回の更新が完了していません (本体 1.8.7 / 同梱物 1.8.9)。
> Stretheus をすべて終了してから、インストーラをもう一度実行してください。

このとき**通常の更新ダイアログは出さない** (同じダイアログを押し続ける無限ループを止める)。

### R6 (任意) 置き去りのゴミを片づける

`%LOCALAPPDATA%\Programs\AutoEdit` には旧名時代の `AutoEdit.exe` (66MB) と
`AutoEdit.exe.pyz.tmp` (65MB) が残っている。展開では消えないので、
インストーラの展開前に**旧名の残骸を削除**してよい (`AutoEdit.exe` / `AutoEdit.exe.pyz.tmp`)。

---

## 7. 変更対象ファイル

| ファイル | 変更内容 | 対応 |
|---|---|---|
| `installer/AutoEdit.iss` | `StashRunningExe` 追加 / `PrepareToInstall` に退避・検証・復旧 / `AppMutex` / `SetupLogging=yes` / `ExtractZip` のログ | R1 R2 R3 R6 |
| `src/gui/main_window.py` | mutex 作成 (`main()`) / 半端更新の検知と案内 / 更新時の文言・終了経路 | R3 R4 R5 |
| `src/main_window.spec` | `src/version.txt` を `datas` へ同梱 | R5 |
| `installer/README.md` | 「起動中は更新できない」前提と検証ステップを手順へ明記 | R3 |
| `docs/design/test_matrix.md` | §8 の確認項目を追加 | — |

`src/utils/updater.py` は**変更しない**。版の比較もハッシュ検証も正しく動いており、今回の原因ではない。

---

## 8. 確認項目 (test matrix 追加分)

| # | 条件 | 期待 |
|---|---|---|
| 1 | アプリを**終了**して更新インストール | 従来どおり成功。`Stretheus.exe` の日時が新ビルドになる |
| 2 | アプリを**起動したまま**更新インストール | 完了後に `Stretheus.exe` が新版へ置き換わる (`.old` が残ってよい) |
| 3 | 2 の直後にアプリを開く | 更新ダイアログが**出ない**。設定画面に当該版の修正が入っている |
| 4 | 展開を人為的に失敗させる (展開先を読み取り専用等) | 「展開に失敗しました」で**中止**し、旧 exe が元に戻って起動できる |
| 5 | 新規インストール | 出力先選択ページが出る。`.old` は作られない |
| 6 | exe だけ旧版へ差し替えて起動 (R5 の確認) | 「前回の更新が完了していません」が出て、通常の更新ダイアログは出ない |
| 7 | インストール後 `%TEMP%\Setup Log*.txt` | 常に生成され、展開経路 (tar / PowerShell) と rc が読める |

---

## 9. いま壊れている端末の復旧手順 (実装を待たずにできる)

1. Stretheus をすべて終了する (タスクマネージャーで `Stretheus.exe` が無いことを確認する)。
2. `StretheusSetup.exe` (v1.8.9) をもう一度実行する。
3. `%LOCALAPPDATA%\Programs\AutoEdit\Stretheus.exe` の更新日時が **2026-12-27 17:51** になっていることを確認する。
4. 起動して更新ダイアログが出なければ復旧。アプリログに `更新あり` が出ないことでも確認できる。

設定 (`setting.json`) は退避・復元されるため、この操作で失われない。

> 本対応を入れた版 (次回リリース) 以降は、アプリを開いたままでも
> インストーラが本体 exe を退避してから置き換えるため、この手順は不要になる。

---

## 10. 実装状況 (2026-12-29)

| # | 内容 | 状態 | 実体 |
|---|---|---|---|
| R1 | 展開前に本体 exe を `.old` へ退避 | 実装済み | `installer/AutoEdit.iss`: `StashPathFor` / `StashRunningExe` / `RestoreStashedExe` |
| R2 | 展開後に本体 exe が置けたか検証し、ダメなら退避を戻して中止 | 実装済み | `installer/AutoEdit.iss`: `PrepareToInstall` の「4-2) 展開結果の検証」 |
| R3 | 起動中検知 (`AppMutex`) / インストールログ常時出力 / 展開経路のログ | 実装済み | `[Setup] AppMutex=StretheusAppMutex` `SetupLogging=yes`、`updater.hold_app_mutex()`、`ExtractZip` のログ |
| R4 | 「更新中は開かないで」の明示と終了経路の確実化 | 実装済み | `main_window._on_update_downloaded` (`self.close()` → `QApplication.quit()`) |
| R4 (長期) | payload をインストーラへ渡して二重ダウンロードを無くす | **未実施 (別タスク)** | — |
| R5 | 版の食い違い検知と案内 | 実装済み | `main_window.spec` の `_build_version_marker` → `_internal/src/version.txt`、`updater.find_broken_update` / `bundled_version`、`MainWindow._warn_broken_update` |
| R6 | 旧名 (AutoEdit) の残骸削除 | 実装済み | `installer/AutoEdit.iss`: `RemoveLegacyLeftovers` |

### 確認した内容

| 確認 | 結果 |
|---|---|
| `ISCC.exe` で `AutoEdit.iss` をコンパイル | 成功 (警告は既存の 2 件のみ: `x64` 識別子・`FileCopy` 改称) |
| `pyinstaller main_window.spec --clean --noconfirm` | 成功。`_internal/src/version.txt` に `1.8.9` が入ることを確認 |
| 凍結ビルドで目印を `1.9.9` に差し替えて起動 | ログに `更新が完了していません: 本体(exe)=1.8.9 同梱物(_internal)=1.9.9` が出て、**更新チェックは走らない** |
| 起動中の `StretheusAppMutex` を外部プロセスから `OpenExisting` | 取得できた (インストーラの `AppMutex` が効く) |
| `python -m unittest discover -s tests` | 2713 件中 1 件失敗。失敗は `test_updater_verify.test_hash_mismatch_removes_file` で、**本件とは無関係の環境依存** (§10-1) |

新規の単体テスト: `tests/test_updater_broken_update.py` (7 件)
— 版の食い違い検知・表記ゆれ・目印なし/非凍結での不判定・**mutex 名が `.iss` の `AppMutex` と一致していること**。

### 10-1. 既知のテスト失敗 (本件と無関係)

`test_updater_verify.DownloadInstallerTest.test_hash_mismatch_removes_file` は
「`%TEMP%` に `stretheus_update_*` が残っていないこと」を実 `%TEMP%` 全体に対して確かめる。
この端末には **今回の更新作業でアプリ自身が作った** `stretheus_update_0orn31_d` /
`stretheus_update_y0j5m90r` (10:37 / 10:38 作成) が残っているため落ちる。
`download_installer` は変更していない。消せば通る。
テスト側を「実行前後の差分だけを見る」形へ直すのが本筋だが、本件の範囲外とした。

