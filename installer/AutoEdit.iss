; =====================================================================
;  Stretheus インストーラー (Inno Setup スクリプト)
;  docs/request/resolve8.md に基づくダウンローダ型インストーラー。
;
;  役割:
;    1. GitHub Releases から本体ペイロード(分割zip)をダウンロード   (R2/§4.2)
;    2. 分割partを結合し、SHA256で破損検知                          (§8)
;    3. インストール先へ展開 (onedir 構成をそのまま配置)            (§4)
;    4. 編集動画の出力先フォルダをユーザーに選ばせ setting.json へ反映 (R3/§6)
;    5. デスクトップショートカット作成の可否を選ばせる              (R4/§5.2)
;
;  前提:
;    - Inno Setup 6.1 以上 (CreateDownloadPage / DownloadTemporaryFile を使用)
;    - 配布は CUDA 不使用の CPU 版 (resolve8.md §4.2.1)。GPU版は配布しない。
;    - インストール先は既定でユーザー領域 ({localappdata}) とし管理者昇格不要 (§9-5)
;
;  リリース担当が編集する箇所は下記 #define (バージョン/part一覧/SHA256)。
; =====================================================================

; ---- リリース毎に更新するパラメータ -------------------------------
#define MyAppName        "Stretheus"
#define MyAppVersion     "1.9.0"
#define MyAppPublisher   "Evoluty Systems"
#define MyAppExeName     "Stretheus.exe"

; GitHub Releases の配布元 (resolve8.md §4 / R5)
#define RepoOwner        "evolutysystems"
; 配布チャネル: payload を匿名DLさせるため public リポジトリ(autoedit)を使用する。
; (homepage は private でリリースアセットの匿名取得ができないため / 2026-07)
#define RepoName         "autoedit"
#define ReleaseTag       "v" + MyAppVersion
#define ReleaseBaseUrl   "https://github.com/" + RepoOwner + "/" + RepoName + "/releases/download/" + ReleaseTag

; 本体ペイロードのファイル名(カンマ区切り)。
;  - CPU版で 2GiB 未満に収まる場合は単一ファイル: "Stretheus-v1.0.0.zip"
;  - 2GiB を超える場合は分割: "Stretheus-v1.0.0.zip.001,Stretheus-v1.0.0.zip.002"
;    (各 part は GitHub Releases の 2GiB 上限未満であること)
#define PayloadParts     "Stretheus-v1.9.0.zip"

; 結合後zipの期待 SHA-256 (大文字16進・空文字なら検証スキップ)。
;  リリース時に Get-FileHash で取得して設定する (installer/README.md 参照)。
#define PayloadSHA256    "A4A17D7997AD88CBCB337D3CD6CE40529EB911FCA3D9B8B01EAE0B9D3497A523"
; -------------------------------------------------------------------

[Setup]
; AppId はアンインストール識別子。バージョン跨ぎで固定 (絶対に再利用・流用しないこと)
AppId={{8F3A1C2E-6B7D-4E91-A0C5-2D9F4B6E1A33}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
; 既定インストール先: ユーザー領域 (昇格不要・setting.json 書込が容易 / §9-5)
DefaultDirName={localappdata}\Programs\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
; 起動中の本体を検知して「終了してください」を出す (error 20261229 §6-R3)。
;  アプリ側 (src/gui/main_window.py main()) が同名の mutex を作る。セッション内で足りるため
;  Global\ は付けない (標準権限で作れる名前にする)。
;  ※ mutex を作るのは本対応以降の版だけなので、これだけに頼らず
;    展開前の退避と展開後の検証 ([Code] StashRunningExe / PrepareToInstall) も必ず行う。
AppMutex=StretheusAppMutex
; インストールログを常に残す (error 20261229 §4-3)。
;  %TEMP%\Setup Log*.txt に出る。Log() で書いた診断 (展開経路・rc) が後から読める。
SetupLogging=yes
; 64bit 環境ではインストーラ自身を 64bit で動作させる ({sys}\tar.exe を正しく解決するため)
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
; 生成されるインストーラ
OutputDir=Output
OutputBaseFilename=StretheusSetup
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; コード署名 (sec2 S2)。
;  証明書を持っていないビルドでも通るよう、既定では署名しない。
;  署名するときは ISCC へ /DSIGN を渡す:
;    ISCC.exe /DSIGN installer\AutoEdit.iss
;  あらかじめ Inno Setup の [Tools]-[Configure Sign Tools] に名前 "stretheus" で
;  signtool のコマンドラインを登録しておくこと (手順は HowToRelease §7.2)。
;  SignedUninstaller はアンインストーラにも同じ署名を付ける
;  (未署名のままだと削除時にだけ SmartScreen が出るため)。
#ifdef SIGN
SignTool=stretheus
SignedUninstaller=yes
#endif
; アンインストーラ
Uninstallable=yes
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
; インストーラー(Setup.exe)自身のアイコン。本体exe(app.ico埋め込み)と揃える。
; デスクトップ/スタートメニューのショートカットは exe 埋め込みアイコンを継承するため
; [Icons] 側の IconFilename は指定しない。
SetupIconFile=..\src\gui\app.ico

[Languages]
Name: "japanese"; MessagesFile: "compiler:Languages\Japanese.isl"

[Tasks]
; デスクトップショートカット作成の可否 (R4/§5.2)。既定でチェックON。
Name: "desktopicon"; Description: "デスクトップにショートカットを作成する"; GroupDescription: "追加タスク:"

[Icons]
; スタートメニュー(常時) と デスクトップ(タスク選択時)。
; WorkingDir={app} でログ等のカレント相対出力をインストール先基準に固定 (§5.2)
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"
Name: "{group}\{cm:UninstallProgram,{#MyAppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
; インストール完了後の起動オプション
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#MyAppName}}"; WorkingDir: "{app}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; [Code] で展開したファイルは Inno のアンインストールログに含まれないため、
; インストール先フォルダ一式を明示削除する。ユーザー指定の出力先(別フォルダ)は残す (§9-11)。
Type: filesandordirs; Name: "{app}"
; 作業フォルダ (取得した配信データ・Twitch のログイン情報) は
; docs/error/fromUser/resolve.md §6-6-6 でインストール先の外へ移した。
; 外へ出したぶんアンインストールでは自動で消えなくなるため、ここで明示削除する。
; 取得物は 1 本 10〜25 GB になり得るので、残すと「消したのに容量が戻らない」ことになる。
; ※ 編集結果 (プロジェクト) と出力動画は利用者が選んだ別フォルダにあり、対象外。
Type: filesandordirs; Name: "{localappdata}\{#MyAppName}\archive_work"
Type: dirifempty; Name: "{localappdata}\{#MyAppName}"

[Code]
var
  OutputDirPage: TInputDirWizardPage;   { 編集動画の出力先を選ぶカスタムページ (R3) }
  DownloadPage: TDownloadWizardPage;     { ペイロードのダウンロード進捗ページ (R2) }

{ カンマ区切り文字列を配列へ分割する (空要素は除外) }
function SplitString(const S, Delim: String): TArrayOfString;
var
  tmp, part: String;
  p, n: Integer;
begin
  tmp := S;
  n := 0;
  SetArrayLength(Result, 0);
  repeat
    p := Pos(Delim, tmp);
    if p > 0 then
    begin
      part := Copy(tmp, 1, p - 1);
      tmp := Copy(tmp, p + Length(Delim), Length(tmp));
    end
    else
    begin
      part := tmp;
      tmp := '';
    end;
    part := Trim(part);
    if part <> '' then
    begin
      n := n + 1;
      SetArrayLength(Result, n);
      Result[n - 1] := part;
    end;
  until p = 0;
end;

{ 分割part群を1ファイルへバイナリ結合する (単一partでも可) }
function MergeFiles(const Parts: TArrayOfString; const OutFile: String): Boolean;
var
  outStream, inStream: TFileStream;
  i: Integer;
begin
  Result := False;
  try
    outStream := TFileStream.Create(OutFile, fmCreate);
    try
      for i := 0 to GetArrayLength(Parts) - 1 do
      begin
        inStream := TFileStream.Create(Parts[i], fmOpenRead);
        try
          { Count=0 でソース全体、第3引数 BufferSize は Inno Setup 6.7+ で必須 (推奨 $100000) }
          outStream.CopyFrom(inStream, 0, $100000);
        finally
          inStream.Free;
        end;
      end;
    finally
      outStream.Free;
    end;
    Result := True;
  except
    Log('ペイロード結合エラー: ' + GetExceptionMessage);
  end;
end;

{ zip を展開先へ解凍する。標準同梱の tar.exe を優先し、失敗時は PowerShell へフォールバック。
  **この関数の戻り値だけで「全ファイルを置けた」と判断してはならない** (error 20261229 §4)。
   ・tar.exe は 1 ファイルでも書けないと rc=1 を返すが、残りは展開済みである
   ・PowerShell Expand-Archive は書けないファイルがあっても **rc=0 を返す**
     (起動中の exe を掴んでいる場合など。Remove-Item のエラーは終了コードへ出ない)
  そのため呼び出し側 (PrepareToInstall) が展開結果そのものを検証する。 }
function ExtractZip(const ZipFile, DestDir: String): Boolean;
var
  rc: Integer;
  sysTar, psExe: String;
begin
  Result := False;

  { 第一候補: Windows 同梱の tar.exe (libarchive)。大容量zipを streaming 展開でき高速 }
  sysTar := ExpandConstant('{sys}\tar.exe');
  if FileExists(sysTar) then
  begin
    if Exec(sysTar, '-xf "' + ZipFile + '" -C "' + DestDir + '"', '',
            SW_HIDE, ewWaitUntilTerminated, rc) and (rc = 0) then
    begin
      Log('tar.exe で展開しました: ' + DestDir);
      Result := True;
      Exit;
    end
    else
      Log('tar.exe 展開失敗 (rc=' + IntToStr(rc) + ')。PowerShell へフォールバックします。');
  end
  else
    Log('tar.exe が見つかりません。PowerShell で展開します。');

  { フォールバック: PowerShell Expand-Archive (Windows 標準・追加依存なし) }
  psExe := ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe');
  if Exec(psExe,
          '-NoProfile -ExecutionPolicy Bypass -Command "Expand-Archive -LiteralPath ''' +
          ZipFile + ''' -DestinationPath ''' + DestDir + ''' -Force"',
          '', SW_HIDE, ewWaitUntilTerminated, rc) and (rc = 0) then
  begin
    { rc=0 でも個々のファイルは失敗しうる (関数先頭のコメント参照)。
      ここでは「起動した」ことだけを True とし、中身は呼び出し側で検証する。 }
    Log('PowerShell Expand-Archive で展開しました (rc=0)。展開結果は呼び出し側で検証します。');
    Result := True;
  end
  else
    Log('PowerShell 展開失敗 (rc=' + IntToStr(rc) + ')。');
end;

{ setting.json の "output_directory" の値をユーザー選択パスへ書き換える (§6.2)。
  JSON パーサを持ち込まず、当該行の値(ダブルクォート間)のみを置換する堅牢な方式。
  プレースホルダ @@OUTPUT_DIR@@ でも実パスでも、現在値に関わらず置換できる。 }
function PatchOutputDir(const SettingsFile, OutDir: String): Boolean;
var
  raw: AnsiString;
  content, jsonPath, afterKey, afterQ1, prefix, suffix: String;
  kp, r1, r2: Integer;
begin
  Result := False;
  if not FileExists(SettingsFile) then
  begin
    Log('setting.json が見つかりません: ' + SettingsFile);
    Exit;
  end;

  { UTF-8 を破壊しないため byte-exact に読み書きする (error 20260707)。
    ANSI 版(LoadStringsFromFile/SaveStringsToFile)はシステムコードページ(CP932)で
    変換し日本語を含む setting.json を壊す。AnsiString で生バイトを読み、Utf8Decode で
    正しい Unicode へ復元し、置換後に Utf8Encode で UTF-8 バイトへ戻して書き出す。 }
  if not LoadStringFromFile(SettingsFile, raw) then
  begin
    Log('setting.json の読み込みに失敗しました: ' + SettingsFile);
    Exit;
  end;
  content := Utf8Decode(raw);   { UTF-8 生バイト -> Unicode(日本語を正しく保持) }

  { Windows パスの '\' を JSON で安全な '/' へ変換 (既存設定も '/' 区切り) }
  jsonPath := OutDir;
  StringChangeEx(jsonPath, '\', '/', True);

  { "output_directory" の値(最初の " 以降、次の " まで)を jsonPath へ置換する。
    値はダブルクォートで囲まれた ASCII/日本語いずれも安全に差し替えられる。 }
  kp := Pos('"output_directory"', content);
  if kp = 0 then
  begin
    Log('setting.json 内に output_directory が見つかりませんでした。');
    Exit;
  end;
  afterKey := Copy(content, kp + Length('"output_directory"'), Length(content));
  r1 := Pos('"', afterKey);                       { 値の開始クォート }
  if r1 = 0 then Exit;
  afterQ1 := Copy(afterKey, r1 + 1, Length(afterKey));
  r2 := Pos('"', afterQ1);                         { 値の終了クォート }
  if r2 = 0 then Exit;
  prefix := Copy(content, 1, kp + Length('"output_directory"') - 1) + Copy(afterKey, 1, r1);
  suffix := Copy(afterQ1, r2, Length(afterQ1));
  content := prefix + jsonPath + suffix;

  { Utf8Encode で UTF-8 バイトへ戻し byte-exact 保存 (日本語・パスとも UTF-8 で保存) }
  Result := SaveStringToFile(SettingsFile, Utf8Encode(content), False);
end;

{ ダウンロード進捗コールバック (UI 用) }
function OnDownloadProgress(const Url, FileName: String; const Progress, ProgressMax: Int64): Boolean;
begin
  if ProgressMax > 0 then
    Log(Format('ダウンロード中 %s : %d / %d', [FileName, Progress, ProgressMax]));
  Result := True;  { True = 続行 }
end;

{ ウィザード初期化: 出力先ページとダウンロードページを準備する }
procedure InitializeWizard;
begin
  { 編集動画の出力先フォルダ選択 (R3/§5.1)。インストール先選択ページの直後に配置 }
  OutputDirPage := CreateInputDirPage(wpSelectDir,
    '編集した動画の出力先',
    '自動編集した動画の保存先フォルダを選んでください。',
    '自動編集した動画はこのフォルダに出力されます。' + #13#10 +
    '後からアプリの「設定」でも変更できます。' + #13#10#13#10 +
    '「次へ」をクリックして続行します。',
    False, '');
  OutputDirPage.Add('');
  { 既定は書込可能なユーザー領域 (§9-7) }
  OutputDirPage.Values[0] := ExpandConstant('{userdocs}\Stretheus\output');

  { ペイロードのダウンロード進捗ページ }
  DownloadPage := CreateDownloadPage(
    SetupMessage(msgWizardPreparing), SetupMessage(msgPreparingDesc), @OnDownloadProgress);
end;

{ [準備完了]→[次へ] でペイロードをダウンロードする (R2/§4.2)。
  ダウンロード失敗・ユーザー中止時は False を返しページに留まる (§10)。 }
function NextButtonClick(CurPageID: Integer): Boolean;
var
  parts: TArrayOfString;
  i: Integer;
begin
  Result := True;
  if CurPageID = wpReady then
  begin
    parts := SplitString('{#PayloadParts}', ',');
    DownloadPage.Clear;
    for i := 0 to GetArrayLength(parts) - 1 do
      { 第3引数(各partのSHA256)は空。検証は結合後zip全体で行う (§8) }
      DownloadPage.Add('{#ReleaseBaseUrl}/' + parts[i], parts[i], '');

    DownloadPage.Show;
    try
      try
        DownloadPage.Download;   { 失敗・中止時は例外送出 }
        Result := True;
      except
        if DownloadPage.AbortedByUser then
          Log('ダウンロードがユーザーにより中止されました。')
        else
          SuppressibleMsgBox(AddPeriod(GetExceptionMessage), mbCriticalError, MB_OK, IDOK);
        Result := False;
      end;
    finally
      DownloadPage.Hide;
    end;
  end;
end;

{ 指定インストール先ディレクトリ配下の setting.json のパスを返す }
function SettingsPathFor(const BaseDir: String): String;
begin
  Result := BaseDir + '\_internal\src\settings\setting.json';
end;

{ 本体 exe の退避先 (起動中でも改名はできるため、ここへ逃がしてから展開する) }
function StashPathFor(const AppDir: String): String;
begin
  Result := AppDir + '\{#MyAppExeName}.old';
end;

{ 展開の前に本体 exe を退避し、展開先の元パスを空ける (error 20261229 §6-R1)。
  Windows は **実行中の exe を上書き・削除できないが、改名はできる**。
  これをしないと「アプリを開いたまま更新 → exe だけ旧版のまま」という
  半端な状態になり、しかも tar/PowerShell の終了コードには出ないため
  «更新したのに古い» まま完了扱いになる (本件の原因)。
  戻り値 False は改名すら通らなかった場合 (呼び出し側でインストールを中止する)。
  StashPath には退避先を返す (展開に失敗したとき書き戻すため)。 }
function StashRunningExe(const AppDir: String; var StashPath: String): Boolean;
var
  exePath: String;
begin
  Result := True;
  StashPath := '';
  exePath := AppDir + '\{#MyAppExeName}';
  if not FileExists(exePath) then
    Exit;                                     { 新規インストールでは何もしない }

  StashPath := StashPathFor(AppDir);
  { 前回の更新で残った退避物を片づける。旧プロセスが掴んでいると消せないが、
    その場合は下の改名が失敗する (改名は既存ファイルを上書きしない) ので、
    «起動中のまま更新しようとした» として中止へ倒れる。 }
  if FileExists(StashPath) then
    if not DeleteFile(StashPath) then
      Log('前回の退避ファイルを削除できませんでした: ' + StashPath);

  if not RenameFile(exePath, StashPath) then
  begin
    Log('本体 exe を退避できませんでした: ' + exePath);
    StashPath := '';
    Result := False;
    Exit;
  end;
  Log('本体 exe を退避しました: ' + StashPath);
end;

{ 退避した本体 exe を元へ戻す (展開に失敗したとき、起動できない状態で放置しないため) }
procedure RestoreStashedExe(const AppDir, StashPath: String);
begin
  if StashPath = '' then Exit;
  if not FileExists(StashPath) then Exit;
  if FileExists(AppDir + '\{#MyAppExeName}') then Exit;   { 新しい exe が置けていれば戻さない }
  if RenameFile(StashPath, AppDir + '\{#MyAppExeName}') then
    Log('展開に失敗したため、退避した本体 exe を戻しました。')
  else
    Log('退避した本体 exe を戻せませんでした: ' + StashPath);
end;

{ 旧名 (AutoEdit) 時代の残骸を片づける (error 20261229 §6-R6)。
  インストール先は AppId 据え置きのため旧 Programs\AutoEdit のままの端末があり、
  そこには使われない AutoEdit.exe (約 66MB) と AutoEdit.exe.pyz.tmp (約 65MB) が残っている。
  展開では消えないのでここで消す。消せなくてもインストールは続行する。 }
procedure RemoveLegacyLeftovers(const AppDir: String);
var
  i: Integer;
  names: TArrayOfString;
  target: String;
begin
  names := SplitString('AutoEdit.exe,AutoEdit.exe.pyz.tmp', ',');
  for i := 0 to GetArrayLength(names) - 1 do
  begin
    target := AppDir + '\' + names[i];
    if FileExists(target) then
      if DeleteFile(target) then
        Log('旧名の残骸を削除しました: ' + target)
      else
        Log('旧名の残骸を削除できませんでした: ' + target);
  end;
end;

{ 更新インストール(既存 setting.json あり)では出力先選択ページをスキップする。
  既存の output_directory (ユーザー値) を維持するため (request_autoupdate.md §8.1)。 }
function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := False;
  if (OutputDirPage <> nil) and (PageID = OutputDirPage.ID) then
    Result := FileExists(SettingsPathFor(WizardDirValue));
end;

{ インストール直前: 結合→検証→展開→(新規)出力先パッチ/(更新)設定復元 を実施する (§4/§6)。
  非空文字列を返すとインストールを中止しメッセージ表示する。 }
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  parts, partPaths: TArrayOfString;
  i: Integer;
  mergedZip, appDir, settingsPath, backupPath, expectedHash, actualHash, outDir: String;
  stashPath: String;
  isUpdate: Boolean;
begin
  Result := '';

  parts := SplitString('{#PayloadParts}', ',');
  SetArrayLength(partPaths, GetArrayLength(parts));
  for i := 0 to GetArrayLength(parts) - 1 do
    partPaths[i] := ExpandConstant('{tmp}\') + parts[i];

  mergedZip := ExpandConstant('{tmp}\Stretheus-payload.zip');

  { 1) 分割partを結合 (単一partでも結合関数で1ファイル化) }
  if not MergeFiles(partPaths, mergedZip) then
  begin
    Result := 'ダウンロードしたファイルの結合に失敗しました。再実行してください。';
    Exit;
  end;

  { 2) SHA256 検証 (#define PayloadSHA256 指定時のみ。破損・改ざん検知 / §8) }
  expectedHash := Uppercase(Trim('{#PayloadSHA256}'));
  if expectedHash <> '' then
  begin
    actualHash := Uppercase(GetSHA256OfFile(mergedZip));
    if actualHash <> expectedHash then
    begin
      Log('SHA256 不一致: expected=' + expectedHash + ' actual=' + actualHash);
      Result := 'ダウンロードしたファイルが破損しています(ハッシュ不一致)。再実行してください。';
      Exit;
    end;
  end
  else
    Log('PayloadSHA256 が未設定のため整合性検証をスキップしました。');

  { 3) 更新判定 + 既存 setting.json の退避 (展開前)。
       更新時はユーザー設定を保持するため、展開で上書きされる前に退避する
       (request_autoupdate.md §8.1)。 }
  appDir := ExpandConstant('{app}');
  settingsPath := SettingsPathFor(appDir);
  backupPath := ExpandConstant('{tmp}\setting.user.json');
  isUpdate := FileExists(settingsPath);
  if isUpdate then
    if not FileCopy(settingsPath, backupPath, False) then
      Log('既存 setting.json の退避に失敗しました。設定が既定に戻る可能性があります。');

  { 4) インストール先へ展開 (onedir 構成をそのまま配置 / §4)。
       payload の既定 setting.json でユーザー設定が上書きされる。

       展開の前に本体 exe を退避して元パスを空ける (error 20261229 §6-R1)。
       アプリが起動中でも新しい exe を置けるようにするためで、これが無いと
       exe だけ旧版のまま «更新したのに古い» 状態で完了してしまう。 }
  ForceDirectories(appDir);
  RemoveLegacyLeftovers(appDir);
  if not StashRunningExe(appDir, stashPath) then
  begin
    Result := '更新の準備に失敗しました。Stretheus を終了してから、もう一度実行してください。';
    Exit;
  end;

  if not ExtractZip(mergedZip, appDir) then
  begin
    RestoreStashedExe(appDir, stashPath);   { 起動できない状態で放置しない }
    Result := 'インストールファイルの展開に失敗しました。空き容量・権限を確認してください。';
    Exit;
  end;

  { 4-2) 展開結果の検証 (error 20261229 §6-R2)。
         tar/PowerShell は個々のファイルの失敗を終了コードに反映しないことがあるため
         (ExtractZip 先頭のコメント参照)、終了コードではなく
         «本体 exe が実際に置かれたか» で判定する。
         §6-R1 で元パスを空けてあるので、存在すれば確かに展開されたと言える。 }
  if not FileExists(appDir + '\{#MyAppExeName}') then
  begin
    Log('展開後に本体 exe がありません。展開が失敗しています: ' + appDir);
    RestoreStashedExe(appDir, stashPath);
    Result := '本体ファイルを更新できませんでした。' + #13#10 +
              'Stretheus を終了してから、もう一度実行してください。';
    Exit;
  end;

  { 退避した旧 exe を片づける。旧プロセスが起動中だと削除できないが、
    新しい exe は既に置けているので実害は無い (次回インストール/削除時に消える)。 }
  if (stashPath <> '') and FileExists(stashPath) then
    if not DeleteFile(stashPath) then
      Log('退避した旧 exe を削除できませんでした (起動中の可能性)。次回のインストールで削除します: '
          + stashPath);

  { 5) 設定の確定 }
  if isUpdate then
  begin
    { 更新: 退避した既存 setting.json をそのまま復元し、既存値を一切上書きしない。
      新バージョンで増えた新規キーはアプリ起動時に _merge_with_defaults が補完する
      (request_autoupdate.md §8.2)。出力先パッチ・作成は行わない (既存値を維持)。 }
    if not FileCopy(backupPath, settingsPath, False) then
      Log('既存 setting.json の復元に失敗しました。設定が既定に戻る可能性があります。');
  end
  else
  begin
    { 新規インストール: output_directory をユーザー選択値へパッチし、出力先を作成する。
      失敗してもインストールは継続する (既定値のまま / §10)。 }
    outDir := OutputDirPage.Values[0];
    if not PatchOutputDir(settingsPath, outDir) then
      Log('setting.json のパッチに失敗しました。アプリの設定画面で出力先を変更してください。');
    if not ForceDirectories(outDir) then
      Log('出力先フォルダの作成に失敗しました: ' + outDir);
  end;
end;
