; 像话 XiangHua · Inno Setup 6 安装器（证书封装前准备）
;
; 流程（评估文档 §10-§11）：
;   1) pwsh -File build.ps1 -Mode portable        # 便携布局（本机体验/调试用）
;      pwsh -File build_installer.ps1             # 安装版：干净 stage（不含 torch/模型，首启下载）
;   2) pwsh -File sign.ps1 -Dir <stage>           # 签掉 stage 内全部 exe（正式分发前）
;   3) ISCC installer.iss                         # 默认打 build\portable（兼容旧流程）
;      ISCC /DStage=build\installer\stage installer.iss   # 安装版 stage
;   4) pwsh -File sign.ps1 -Files build\installer\XiangHua-<Version>-setup.exe
;
; 注意：per-user 安装（{autopf} = %LOCALAPPDATA%\Programs，可写）；数据目录分离到
; %LOCALAPPDATA%\XiangHua（conf home= 显式指定）。卸载默认不碰用户数据，但会在
; 卸载开始前弹「卸载选项」勾选窗（InitializeUninstall），可勾选同时清理：
;   ☑ 引擎与模型（默认勾）：GPT-SoVITS 引擎与底模、Whisper、SenseVoice、下载缓存、NLTK
;   ☐ 我的声音数据（不可恢复）：自训权重、训练录音/切片/转写、声线卡、参考音、词典
;   ☐ 配置与输出：config/history/任务记录/output 音频
; 取消勾选窗 = 取消卸载；静默卸载（/S）不弹窗且保留全部数据根。

#ifndef Stage
#define Stage "build\portable"
#endif
#ifndef Version
#define Version "1.0.0 beta"
#endif
; 文件名不带空格（"1.0.0 beta" → "1.0.0-beta"），与 build_installer.ps1 的 $slug 保持一致
#define VersionSlug StringChange(Version, " ", "-")

[Setup]
; AppId：未定义时 Inno 按 AppName 自动生成（与历史安装一致）；
; 卸载选型 e2e 测试用 /DTestAppId=... 给测试实例一个独立身份，避免覆盖真机注册表项。
#ifdef TestAppId
AppId={#TestAppId}
#endif
AppName=像话 XiangHua
AppVersion={#Version}
AppVerName=像话 XiangHua {#Version}
; 展示版本允许带阶段标签（1.0.0 beta），但 exe 属性里的「文件版本」必须是纯数字
VersionInfoVersion=1.0.0.0
AppPublisher=XiangHua
; per-user 安装：无需管理员权限；{autopf} 自动映射到 %LOCALAPPDATA%\Programs
PrivilegesRequired=lowest
DefaultDirName={autopf}\XiangHua
DefaultGroupName=像话 XiangHua
DisableProgramGroupPage=yes
OutputDir=build\installer
OutputBaseFilename=XiangHua-{#VersionSlug}-setup
Compression=lzma2
SolidCompression=yes
ArchitecturesInstallIn64BitMode=x64compatible
; LicenseFile：AGPL 分发需随附许可文本（§8.2）
LicenseFile=..\..\LICENSE
SetupIconFile=assets\xianghua.ico
UninstallDisplayIcon={app}\XiangHua.exe

[Files]
; —— 瘦身安装集（2026-11-23 定案：环境/模型/引擎首启下载）——
Source: "{#Stage}\XiangHua.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Stage}\xianghua.conf"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Stage}\app\*"; DestDir: "{app}\app"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "__pycache__;*.pyc;.pytest_cache"
Source: "{#Stage}\runtime\*"; DestDir: "{app}\runtime"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "__pycache__;*.pyc"
; 壳的 fastapi/uvicorn 隔离库（B3：与 site-packages 隔离，后端装 requirements 不碰壳的 .pyd）
Source: "{#Stage}\shell_libs\*"; DestDir: "{app}\shell_libs"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "__pycache__;*.pyc"
; 引擎/模型/ffmpeg 由首启引导下载到 %LOCALAPPDATA%\XiangHua（conf home= 显式指定）

[Icons]
Name: "{group}\像话 XiangHua"; Filename: "{app}\XiangHua.exe"
Name: "{autodesktop}\像话 XiangHua"; Filename: "{app}\XiangHua.exe"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加："

[Run]
Filename: "{app}\XiangHua.exe"; Description: "立即启动像话 XiangHua"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; 卸载清空整个程序目录：首启装的运行时包（torch 等约 4-7GB，e2e 实测残留 4.4GB）
; 不在 Inno 安装日志里，必须显式删除。安全性：全部用户资产（引擎/模型/声线卡/
; 历史）按设计位于数据根（conf home= 指向 %LOCALAPPDATA%\XiangHua 或自选目录），
; 本目录内没有任何用户数据；便携形态（build.ps1 的 zip）不走本卸载器。
; 注意：若用户手工把 conf home= 指进本目录，卸载会连带删除——属自担配置。
Type: filesandordirs; Name: "{app}"

[Code]
// ============================================================================
// 卸载选型清理（2026-12-01，用户反馈：卸载时应当给出引擎/数据等清理勾选项）
//
// {app} 整删仍由 [UninstallDelete] 负责；本段只处理数据根（conf home=，默认
// %LOCALAPPDATA%\XiangHua）。数据根按磁盘真实布局分三组：
//   GPT-SoVITS\        引擎代码 + pretrained_models 底模 + 自训权重
//                      （GPT_weights*/SoVITS_weights*）+ custom_data 训练录音
//   .guangpu_webui\    config/history/voice_cards/reference_audio/timbre/
//                      models（Whisper/SenseVoice）/jobs/train_*/词典等
//   output\、downloads\、nltk_data\
// 安全边界：所有 DelTree 前都校验目标位于数据根之下；勾选窗取消即取消卸载；
// 静默卸载或数据根不存在时不弹窗、不额外删除任何东西。
// 视觉：跟随产品「浅色纸面」设计令牌（tokens.css）——纸面底、无卡片、
// 发丝分隔线（TPanel 1px）、三级墨色、红色警示；标题短句化。
// 排版经验：10pt 雅黑每行实际占 ≈ ScaleY(22)、9pt ≈ ScaleY(20)，控件高度必须按此给。
// ============================================================================

const
  USER_WEIGHT_PREFIX_GPT = 'GPT_weights';     // GPT_weights_v2Pro / v2ProPlus
  USER_WEIGHT_PREFIX_SOVITS = 'SoVITS_weights';
  ENGINE_DIR_NAME = 'GPT-SoVITS';
  WEBUI_DIR_NAME = '.guangpu_webui';
  { 设计令牌（frontend/src/styles/tokens.css 浅色纸面）；TColor 为 $00BBGGRR 序 }
  COLOR_PAPER = $F6F9FA;   // --bg #FAF9F6
  COLOR_BORDER = $DBE2E4;  // --border #E4E2DB
  COLOR_INK   = $171819;   // --text #191817
  COLOR_INK2  = $4E5457;   // --text2 #57544E
  COLOR_INK3  = $7F878B;   // --text3 #8B877F
  COLOR_ERR   = $363B9A;   // --err #9A3B36

var
  DataRoot, EngRoot, WebuiDir: String;
  ChkEngine, ChkVoice, ChkConfig: TNewCheckBox;
  { 勾选状态快照：窗体 Form.Free() 会连带销毁 Chk* 控件，卸载阶段只能读这些布尔量
    （首版直接读 ChkEngine.Checked → 释放后访问 → 卸载必弹 Error，实测抓到） }
  CleanEngine, CleanVoice, CleanConfig: Boolean;
  OptionsCaptured: Boolean;

function TrimStr(const S: String): String;
var
  Start, Ends: Integer;
begin
  Start := 1;
  Ends := Length(S);
  while (Start <= Ends) and (Pos(S[Start], ' '#9#13#10) > 0) do
    Start := Start + 1;
  while (Ends >= Start) and (Pos(S[Ends], ' '#9#13#10) > 0) do
    Ends := Ends - 1;
  Result := Copy(S, Start, Ends - Start + 1);
end;

function ReadConfHome(): String;
var
  Lines: TArrayOfString;
  I, P: Integer;
  Raw, Key: String;
begin
  Result := '';
  if not FileExists(ExpandConstant('{app}\xianghua.conf')) then
    Exit;
  LoadStringsFromFile(ExpandConstant('{app}\xianghua.conf'), Lines);
  for I := 0 to GetArrayLength(Lines) - 1 do begin
    Raw := TrimStr(Lines[I]);
    if (Raw = '') or (Raw[1] = '#') or (Raw[1] = ';') then
      Continue;
    P := Pos('=', Raw);
    if P <= 1 then
      Continue;
    Key := Lowercase(TrimStr(Copy(Raw, 1, P - 1)));
    if Key = 'home' then begin
      Result := TrimStr(Copy(Raw, P + 1, Length(Raw)));
      Exit;
    end;
  end;
end;

function ResolveDataRoot(): String;
var
  Home: String;
begin
  Home := ReadConfHome();
  if Home = '' then
    Home := ExpandConstant('{localappdata}\XiangHua');
  { 安装器写出的 home 用 %VAR%；本机已知变量做映射，其余原样保留（找不到目录 → 安全不删） }
  StringChangeEx(Home, '%LOCALAPPDATA%', ExpandConstant('{localappdata}'), True);
  StringChangeEx(Home, '%APPDATA%', ExpandConstant('{userappdata}'), True);
  { 相对路径（便携 conf 风格）按安装目录落位；绝对路径（盘符或 UNC）原样 }
  if (Home <> '') and (Copy(Home, 2, 1) <> ':') and (Copy(Home, 1, 2) <> '\\') then
    Home := ExpandConstant('{app}\') + Home;
  { 去尾斜杠 }
  if (Length(Home) > 2) and (Copy(Home, Length(Home), 1) = '\') then
    Home := Copy(Home, 1, Length(Home) - 1);
  Result := Home;
end;

function UnderDataRoot(const Dir: String): Boolean;
var
  Root: String;
begin
  Root := Lowercase(DataRoot);
  if Copy(Root, Length(Root), 1) <> '\' then
    Root := Root + '\';
  Result := (Copy(Lowercase(Dir), 1, Length(Root)) = Root);
end;

procedure SafeDelTree(const Dir: String; const DelFiles, DelSubdirs, DelRoot: Boolean);
begin
  if (Dir = '') or not DirExists(Dir) or not UnderDataRoot(Dir) then
    Exit;
  Log('卸载清理：' + Dir);
  DelTree(Dir, DelFiles, DelSubdirs, DelRoot);
end;

procedure SafeDeleteFile(const AFile: String);
begin
  if (AFile = '') or not FileExists(AFile) or not UnderDataRoot(AFile) then
    Exit;
  Log('卸载清理：' + AFile);
  DeleteFile(AFile);
end;

procedure DelWebui(const Rel: String);
begin
  SafeDelTree(WebuiDir + '\' + Rel, True, True, True);
end;

{ .guangpu_webui 下的单文件项（DirExists 对文件为 False，必须走文件删除） }
procedure DelWebuiFile(const Rel: String);
begin
  SafeDeleteFile(WebuiDir + '\' + Rel);
end;

{ 引擎目录内属于用户声音资产的项：custom_data 与 GPT_weights*/SoVITS_weights* }
function IsEngineUserAsset(const AName: String): Boolean;
var
  N: String;
begin
  N := Lowercase(AName);
  Result := (N = 'custom_data') or
    (Copy(N, 1, Length(USER_WEIGHT_PREFIX_GPT)) = Lowercase(USER_WEIGHT_PREFIX_GPT)) or
    (Copy(N, 1, Length(USER_WEIGHT_PREFIX_SOVITS)) = Lowercase(USER_WEIGHT_PREFIX_SOVITS));
end;

{ 删引擎：KeepUserAssets=True 时保留目录内的自训权重与训练录音 }
procedure DeleteEngine(const KeepUserAssets: Boolean);
var
  Fr: TFindRec;
  P: String;
begin
  if not DirExists(EngRoot) then
    Exit;
  if not KeepUserAssets then begin
    SafeDelTree(EngRoot, True, True, True);
    Exit;
  end;
  if FindFirst(EngRoot + '\*', Fr) then begin
    try
      repeat
        if (Fr.Name = '.') or (Fr.Name = '..') then
          Continue;
        P := EngRoot + '\' + Fr.Name;
        if IsEngineUserAsset(Fr.Name) then
          Continue;
        if (Fr.Attributes and FILE_ATTRIBUTE_DIRECTORY) <> 0 then
          SafeDelTree(P, True, True, True)
        else
          SafeDeleteFile(P);
      until not FindNext(Fr);
    finally
      FindClose(Fr);
    end;
  end;
end;

{ 只删引擎目录内的用户资产（引擎保留时由「我的声音数据」勾选触发） }
procedure DeleteEngineUserAssets();
var
  Fr: TFindRec;
  P: String;
begin
  if not DirExists(EngRoot) then
    Exit;
  if FindFirst(EngRoot + '\*', Fr) then begin
    try
      repeat
        if (Fr.Name = '.') or (Fr.Name = '..') then
          Continue;
        if not IsEngineUserAsset(Fr.Name) then
          Continue;
        P := EngRoot + '\' + Fr.Name;
        if (Fr.Attributes and FILE_ATTRIBUTE_DIRECTORY) <> 0 then
          SafeDelTree(P, True, True, True)
        else
          SafeDeleteFile(P);
      until not FindNext(Fr);
    finally
      FindClose(Fr);
    end;
  end;
end;

{ 删 .guangpu_webui 根上的 history.json.bak-*（DelTree 不支持通配） }
procedure DeleteHistoryBackups();
var
  Fr: TFindRec;
  P: String;
begin
  if not DirExists(WebuiDir) then
    Exit;
  if FindFirst(WebuiDir + '\history.json.bak-*', Fr) then begin
    try
      repeat
        P := WebuiDir + '\' + Fr.Name;
        if (Fr.Attributes and FILE_ATTRIBUTE_DIRECTORY) = 0 then
          SafeDeleteFile(P);
      until not FindNext(Fr);
    finally
      FindClose(Fr);
    end;
  end;
end;

{ 空目录收尾。注意：实测本版 Inno 的 DelTree(dir, False, False, True) 不删根目录
  （连空目录也不删），必须用 RemoveDir——它只移除空目录，非空自动安全失败 }
procedure RemoveIfEmpty(const Dir: String);
begin
  if (Dir = '') or not DirExists(Dir) or not UnderDataRoot(Dir) then
    Exit;
  Log('卸载收尾：移除空目录 ' + Dir);
  RemoveDir(Dir);
end;

procedure PerformDataCleanup();
begin
  if not OptionsCaptured then
    Exit;
  if CleanEngine then begin
    DeleteEngine(not CleanVoice);
    DelWebui('models');
    SafeDelTree(DataRoot + '\nltk_data', True, True, True);
    SafeDelTree(DataRoot + '\downloads', True, True, True);
  end;
  if CleanVoice then begin
    DeleteEngineUserAssets();
    DelWebui('voice_cards');
    DelWebui('reference_audio');
    DelWebui('timbre');
    DelWebui('train_logs');
    DelWebui('train_runs');
    DelWebuiFile('train_state.json');
    DelWebuiFile('train_checkpoints.json');
    DelWebuiFile('lexicon.json');
  end;
  if CleanConfig then begin
    DelWebuiFile('config.json');
    DelWebuiFile('history.json');
    DeleteHistoryBackups();
    DelWebuiFile('downloads.json');
    DelWebuiFile('provenance.key');
    DelWebui('jobs');
    SafeDelTree(DataRoot + '\output', True, True, True);
  end;
  RemoveIfEmpty(WebuiDir);
  RemoveIfEmpty(DataRoot);
end;

{ 勾选窗。返回 False = 用户取消 → InitializeUninstall 返回 False 中止卸载 }
function ShowCleanupOptions(): Boolean;
var
  Form: TSetupForm;
  Head1, Head2, Note: TNewStaticText;
  Desc: TNewStaticText;
  Div1, Div2: TPanel;
  BtnOk, BtnCancel: TNewButton;
  W, Y: Integer;
begin
  Result := False;
  Form := CreateCustomForm(ScaleX(540), ScaleY(420), False, True);
  try
    Form.Caption := '像话 XiangHua · 卸载选项';
    { 设计令牌（frontend/src/styles/tokens.css 浅色纸面）；TColor 为 BGR 序。
      版式：纯纸面 + 发丝分隔线（无卡片），文案极简 }
    Form.Color := COLOR_PAPER;

    Head1 := TNewStaticText.Create(Form);
    Head1.Parent := Form;
    Head1.Left := ScaleX(12);
    Head1.Top := ScaleY(14);
    Head1.Width := Form.ClientWidth - ScaleX(24);
    Head1.Height := ScaleY(44);   // 2 行 × 10pt 雅黑行高（实测每行 ≈ ScaleY(22)）
    Head1.AutoSize := False;
    Head1.WordWrap := True;
    Head1.Font.Name := 'Microsoft YaHei';
    Head1.Font.Size := 10;
    Head1.Font.Color := COLOR_INK;
    Head1.Caption :=
      '程序与运行环境（约 5–8 GB）将从安装目录完全移除：' + #13#10 +
      ExpandConstant('{app}');

    Head2 := TNewStaticText.Create(Form);
    Head2.Parent := Form;
    Head2.Left := ScaleX(12);
    Head2.Top := Head1.Top + Head1.Height + ScaleY(10);
    Head2.Width := Form.ClientWidth - ScaleX(24);
    Head2.Height := ScaleY(44);   // 2 行 × 10pt 行高
    Head2.AutoSize := False;
    Head2.WordWrap := True;
    Head2.Font.Name := 'Microsoft YaHei';
    Head2.Font.Size := 10;
    Head2.Font.Color := COLOR_INK2;
    Head2.Caption :=
      '数据根（引擎与声音数据）默认保留——可按需勾选一并清理：' + #13#10 +
      DataRoot;

    Div1 := TPanel.Create(Form);
    Div1.Parent := Form;
    Div1.Color := COLOR_BORDER;
    Div1.BevelOuter := bvNone;
    Div1.Left := ScaleX(12);
    Div1.Top := Head2.Top + Head2.Height + ScaleY(12);
    Div1.Width := Form.ClientWidth - ScaleX(24);
    Div1.Height := ScaleY(1);

    Y := Div1.Top + Div1.Height + ScaleY(16);

    ChkEngine := TNewCheckBox.Create(Form);
    ChkEngine.Parent := Form;
    ChkEngine.Left := ScaleX(12);
    ChkEngine.Top := Y;
    ChkEngine.Width := Form.ClientWidth - ScaleX(24);
    ChkEngine.Height := ScaleY(24);
    ChkEngine.Checked := DirExists(EngRoot);
    ChkEngine.Font.Name := 'Microsoft YaHei';
    ChkEngine.Font.Size := 10;
    ChkEngine.Font.Color := COLOR_INK;
    ChkEngine.Caption := '引擎与模型（约 5–8 GB）';

    Desc := TNewStaticText.Create(Form);
    Desc.Parent := Form;
    Desc.Left := ScaleX(28);
    Desc.Top := ChkEngine.Top + ChkEngine.Height + ScaleY(4);
    Desc.Width := Form.ClientWidth - ScaleX(40);
    Desc.Height := ScaleY(22);
    Desc.AutoSize := False;
    Desc.WordWrap := True;
    Desc.Font.Name := 'Microsoft YaHei';
    Desc.Font.Size := 9;
    Desc.Font.Color := COLOR_INK2;
    Desc.Caption := 'GPT-SoVITS、Whisper、SenseVoice、下载缓存、NLTK 数据，可重新下载。';

    Y := Desc.Top + Desc.Height + ScaleY(16);

    ChkVoice := TNewCheckBox.Create(Form);
    ChkVoice.Parent := Form;
    ChkVoice.Left := ScaleX(12);
    ChkVoice.Top := Y;
    ChkVoice.Width := Form.ClientWidth - ScaleX(24);
    ChkVoice.Height := ScaleY(24);
    ChkVoice.Font.Name := 'Microsoft YaHei';
    ChkVoice.Font.Size := 10;
    ChkVoice.Font.Color := COLOR_INK;
    ChkVoice.Caption := '我的声音数据（不可恢复）';

    Desc := TNewStaticText.Create(Form);
    Desc.Parent := Form;
    Desc.Left := ScaleX(28);
    Desc.Top := ChkVoice.Top + ChkVoice.Height + ScaleY(4);
    Desc.Width := Form.ClientWidth - ScaleX(40);
    Desc.Height := ScaleY(22);
    Desc.AutoSize := False;
    Desc.WordWrap := True;
    Desc.Font.Name := 'Microsoft YaHei';
    Desc.Font.Size := 9;
    Desc.Font.Color := COLOR_ERR;
    Desc.Caption := '自训权重、训练录音、声线卡、参考音、发音词典。';

    Y := Desc.Top + Desc.Height + ScaleY(16);

    ChkConfig := TNewCheckBox.Create(Form);
    ChkConfig.Parent := Form;
    ChkConfig.Left := ScaleX(12);
    ChkConfig.Top := Y;
    ChkConfig.Width := Form.ClientWidth - ScaleX(24);
    ChkConfig.Height := ScaleY(24);
    ChkConfig.Font.Name := 'Microsoft YaHei';
    ChkConfig.Font.Size := 10;
    ChkConfig.Font.Color := COLOR_INK;
    ChkConfig.Caption := '配置与输出';

    Desc := TNewStaticText.Create(Form);
    Desc.Parent := Form;
    Desc.Left := ScaleX(28);
    Desc.Top := ChkConfig.Top + ChkConfig.Height + ScaleY(4);
    Desc.Width := Form.ClientWidth - ScaleX(40);
    Desc.Height := ScaleY(22);
    Desc.AutoSize := False;
    Desc.WordWrap := True;
    Desc.Font.Name := 'Microsoft YaHei';
    Desc.Font.Size := 9;
    Desc.Font.Color := COLOR_INK2;
    Desc.Caption := 'config、合成历史、任务记录、output 音频。';

    Note := TNewStaticText.Create(Form);
    Note.Parent := Form;
    Note.Left := ScaleX(12);
    Note.Top := Desc.Top + Desc.Height + ScaleY(14);
    Note.Width := Form.ClientWidth - ScaleX(24);
    Note.Height := ScaleY(22);
    Note.AutoSize := False;
    Note.WordWrap := True;
    Note.Font.Name := 'Microsoft YaHei';
    Note.Font.Size := 9;
    Note.Font.Color := COLOR_INK3;
    Note.Caption := '注：数据根或引擎在别处时，不会被本卸载器触碰。';

    Div2 := TPanel.Create(Form);
    Div2.Parent := Form;
    Div2.Color := COLOR_BORDER;
    Div2.BevelOuter := bvNone;
    Div2.Left := ScaleX(12);
    Div2.Top := Note.Top + Note.Height + ScaleY(12);
    Div2.Width := Form.ClientWidth - ScaleX(24);
    Div2.Height := ScaleY(1);

    BtnOk := TNewButton.Create(Form);
    BtnOk.Parent := Form;
    BtnOk.Caption := '开始卸载';
    BtnOk.ModalResult := mrOk;
    BtnOk.Default := True;

    BtnCancel := TNewButton.Create(Form);
    BtnCancel.Parent := Form;
    BtnCancel.Caption := '取消';
    BtnCancel.ModalResult := mrCancel;
    BtnCancel.Cancel := True;

    W := Form.CalculateButtonWidth([BtnOk.Caption, BtnCancel.Caption]);
    BtnOk.Width := W;
    BtnCancel.Width := W;
    BtnOk.Top := Form.ClientHeight - ScaleY(23 + 12);
    BtnCancel.Top := BtnOk.Top;
    BtnCancel.Left := Form.ClientWidth - ScaleX(12) - W;
    BtnOk.Left := BtnCancel.Left - ScaleX(6) - W;

    { 在窗体仍存活时把勾选状态快照到全局布尔量（Form.Free 后 Chk* 不可再访问） }
    if Form.ShowModal() = mrOk then begin
      CleanEngine := ChkEngine.Checked;
      CleanVoice := ChkVoice.Checked;
      CleanConfig := ChkConfig.Checked;
      OptionsCaptured := True;
      Result := True;
    end;
  finally
    Form.Free();
  end;
end;

function InitializeUninstall(): Boolean;
begin
  Result := True;
  CleanEngine := False;
  CleanVoice := False;
  CleanConfig := False;
  OptionsCaptured := False;
  DataRoot := ResolveDataRoot();
  { 静默卸载或数据根不存在：不弹窗、不额外删除，行为与旧版一致 }
  if UninstallSilent() or not DirExists(DataRoot) then
    Exit;
  EngRoot := DataRoot + '\' + ENGINE_DIR_NAME;
  WebuiDir := DataRoot + '\' + WEBUI_DIR_NAME;
  if not ShowCleanupOptions() then
    Result := False;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if (CurUninstallStep = usUninstall) and OptionsCaptured then
    PerformDataCleanup();
end;

