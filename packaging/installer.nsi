Unicode true
!include "MUI2.nsh"
!include "nsDialogs.nsh"
!include "LogicLib.nsh"
!include "x64.nsh"
!include "FileFunc.nsh"
!include "WinVer.nsh"
!define PRODUCT "听幕 MimiCue"
!define UNKEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\MimiCue"
Name "${PRODUCT} ${VERSION}"
OutFile "..\dist\MimiCue-${VERSION}-Setup-x64.exe"
InstallDir "$LOCALAPPDATA\Programs\MimiCue"
InstallDirRegKey HKCU "${UNKEY}" "InstallLocation"
RequestExecutionLevel user
SetCompressor /SOLID lzma
SetCompressorDictSize 32
ShowInstDetails nevershow
ShowUninstDetails nevershow
AutoCloseWindow true
Icon mimicue.ico
UninstallIcon mimicue.ico
BrandingText "MimiCue  ·  v${VERSION}"
VIProductVersion "${VERSION}.0"
VIAddVersionKey /LANG=2052 "ProductName" "${PRODUCT}"
VIAddVersionKey /LANG=2052 "ProductVersion" "${VERSION}"
VIAddVersionKey /LANG=2052 "FileDescription" "听幕本地字幕安装程序"
VIAddVersionKey /LANG=2052 "FileVersion" "${VERSION}"
VIAddVersionKey /LANG=2052 "LegalCopyright" "MimiCue contributors · MIT"
!define MUI_ICON "mimicue.ico"
!define MUI_UNICON "mimicue.ico"
!define MUI_CUSTOMFUNCTION_GUIINIT InitGUI
!define MUI_INSTFILESPAGE_FINISHHEADER_TEXT "听幕已安装"
!define MUI_UNCONFIRMPAGE_TEXT_TOP "卸载本机程序和浏览器连接。下载的模型、偏好和缓存将保留在 data 文件夹内，以便重新安装。浏览器扩展请在扩展管理页移除。"
Page custom Welcome Leave
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"
Var DirText
Var Dialog
Var Heading
Var Heavy
Var Summary

Function .onInit
  SetRegView 64
  SetShellVarContext current
  ${IfNot} ${RunningX64}
  ${OrIfNot} ${AtLeastWin10}
    MessageBox MB_ICONSTOP "需要 Windows 10 或更新版本的 x64 系统。" /SD IDOK
    SetErrorLevel 3
    Abort
  ${EndIf}
FunctionEnd

Function InitGUI
  GetDlgItem $0 $HWNDPARENT 1
  SendMessage $0 ${WM_SETTEXT} 0 "STR:一键安装(&I)"
FunctionEnd

Function Welcome
  !insertmacro MUI_HEADER_TEXT "听幕 MimiCue" "为网页日语视频生成本地中文字幕"
  nsDialogs::Create 1018
  Pop $Dialog
  ${If} $Dialog == error
    Abort
  ${EndIf}
  ${NSD_CreateLabel} 0 1u 100% 17u "打开视频，跟上每一句。"
  Pop $Heading
  CreateFont $Heavy "Microsoft YaHei UI" 12 700
  SendMessage $Heading ${WM_SETFONT} $Heavy 1
  SetCtlColors $Heading 076E65 transparent
  ${NSD_CreateLabel} 0 23u 100% 31u "安装后自动检测显卡，准备本地模型和视频组件。首次需要联网下载约 1.48 至 5.92 GB，可暂停或切换档位。已有同版模型会校验后复制。"
  Pop $Summary
  ${NSD_CreateLabel} 0 57u 100% 24u "Chrome 或 Edge 首次需手动加载扩展。控制台提供扩展入口和路径。只为当前用户安装，无需管理员权限。"
  Pop $0
  ${NSD_CreateLabel} 0 88u 100% 11u "程序和模型位置"
  Pop $0
  ${NSD_CreateDirRequest} 0 103u 78% 15u "$INSTDIR"
  Pop $DirText
  ${NSD_CreateButton} 80% 102u 20% 17u "选择位置"
  Pop $0
  ${NSD_OnClick} $0 PickFolder
  ${NSD_CreateLabel} 0 129u 100% 11u "建议预留 10 GB 可用空间。请使用独立文件夹。"
  Pop $0
  GetDlgItem $0 $HWNDPARENT 1
  SendMessage $0 ${WM_SETTEXT} 0 "STR:一键安装(&I)"
  nsDialogs::Show
FunctionEnd

Function PickFolder
  Pop $0
  nsDialogs::SelectFolderDialog "选择存放听幕的上级文件夹" "$INSTDIR"
  Pop $0
  ${If} $0 != error
    ${GetFileName} "$0" $1
    ${If} $1 != "MimiCue"
      StrCpy $0 "$0\MimiCue"
    ${EndIf}
    ${NSD_SetText} $DirText "$0"
  ${EndIf}
FunctionEnd

Function Leave
  ${NSD_GetText} $DirText $INSTDIR
  ${If} $INSTDIR == ""
    MessageBox MB_ICONEXCLAMATION "请选择独立的安装文件夹。"
    Abort
  ${EndIf}
FunctionEnd

Section "听幕"
  SetRegView 64
  SetShellVarContext current
  ReadRegStr $1 HKCU "${UNKEY}" "InstallLocation"
  ${If} $1 != ""
  ${AndIf} $1 != $INSTDIR
    IfFileExists "$1\MimiCue.exe" 0 CheckFolder
    MessageBox MB_ICONSTOP "听幕已安装在 $1。请使用原位置升级，或卸载后再更换位置。" /SD IDOK
    SetErrorLevel 5
    Abort
  ${EndIf}
  CheckFolder:
  IfFileExists "$INSTDIR\.mimicue-install" Existing
  IfFileExists "$INSTDIR\*.*" 0 Ready
  FindFirst $0 $1 "$INSTDIR\*.*"
  Loop:
    StrCmp $1 "" Finished
    StrCmp $1 "." Next
    StrCmp $1 ".." Next
    FindClose $0
    MessageBox MB_ICONSTOP "为保护已有文件，请选择空文件夹，或指定听幕原有的安装目录。" /SD IDOK
    SetErrorLevel 6
    Abort
  Next:
    FindNext $0 $1
    Goto Loop
  Finished:
    FindClose $0
    Goto Ready
  Existing:
    IfFileExists "$INSTDIR\MimiCue.exe" 0 Ready
    ClearErrors
    ExecWait '"$INSTDIR\MimiCue.exe" --stop' $0
    IfErrors Busy
    StrCmp $0 0 Ready
    Busy:
      MessageBox MB_ICONSTOP "请关闭听幕控制台及正在听译的视频页后重试。" /SD IDOK
      SetErrorLevel 7
      Abort
  Ready:
  SetOutPath "$INSTDIR"
  FileOpen $0 "$INSTDIR\.mimicue-install" w
  FileWrite $0 "MimiCue/2"
  FileClose $0
  File /r "..\dist\MimiCue\*.*"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  WriteRegStr HKCU "${UNKEY}" "DisplayName" "${PRODUCT}"
  WriteRegStr HKCU "${UNKEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${UNKEY}" "Publisher" "MimiCue contributors"
  WriteRegStr HKCU "${UNKEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNKEY}" "DisplayIcon" "$INSTDIR\MimiCue.exe"
  WriteRegStr HKCU "${UNKEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegStr HKCU "${UNKEY}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
  WriteRegDWORD HKCU "${UNKEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNKEY}" "NoRepair" 1
  CreateDirectory "$SMPROGRAMS\听幕 MimiCue"
  CreateShortCut "$SMPROGRAMS\听幕 MimiCue\听幕控制台.lnk" "$INSTDIR\MimiCue.exe"
  CreateShortCut "$SMPROGRAMS\听幕 MimiCue\浏览器扩展目录.lnk" "$INSTDIR\extension"
  CreateShortCut "$DESKTOP\听幕 MimiCue.lnk" "$INSTDIR\MimiCue.exe"
  ClearErrors
  ExecWait '"$INSTDIR\MimiCue.exe" --register-native-host' $0
  IfErrors RegError
  StrCmp $0 0 Success
  RegError:
    MessageBox MB_ICONSTOP "本机连接注册失败，请打开听幕控制台检查与修复。" /SD IDOK
    SetErrorLevel 8
    Abort
  Success:
  IfSilent Done
    Exec '"$INSTDIR\MimiCue.exe" --setup'
  Done:
SectionEnd

Section "Uninstall"
  SetRegView 64
  SetShellVarContext current
  IfFileExists "$INSTDIR\.mimicue-install" +2
    Abort
  ReadRegStr $1 HKCU "${UNKEY}" "InstallLocation"
  StrCmp $1 "$INSTDIR" 0 Refuse
  IfFileExists "$INSTDIR\MimiCue.exe" 0 RemoveFiles
  ClearErrors
  ExecWait '"$INSTDIR\MimiCue.exe" --unregister-native-host' $0
  IfErrors Refuse
  StrCmp $0 0 RemoveFiles
  Refuse:
    MessageBox MB_ICONEXCLAMATION "请关闭听幕及相关视频页，并从当前安装位置卸载。" /SD IDOK
    SetErrorLevel 9
    Abort
  RemoveFiles:
  Delete "$DESKTOP\听幕 MimiCue.lnk"
  Delete "$SMPROGRAMS\听幕 MimiCue\听幕控制台.lnk"
  Delete "$SMPROGRAMS\听幕 MimiCue\浏览器扩展目录.lnk"
  RMDir "$SMPROGRAMS\听幕 MimiCue"
  DeleteRegKey HKCU "${UNKEY}"
  !include "..\build\uninstall.nsh"
  Delete "$INSTDIR\data\extension.connected"
  Delete "$INSTDIR\Uninstall.exe"
  IfFileExists "$INSTDIR\data\*.*" KeepData
    Delete "$INSTDIR\.mimicue-install"
    RMDir "$INSTDIR"
  KeepData:
SectionEnd
