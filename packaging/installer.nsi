Unicode true
RequestExecutionLevel user
Name "LANPrep"
OutFile "..\dist\LANPrep-Setup.exe"
InstallDir "$LOCALAPPDATA\Programs\LANPrep"
BrandingText "LANPrep 1.0.0"
SetCompressor /SOLID lzma
VIProductVersion "1.0.0.0"
VIAddVersionKey "ProductName" "LANPrep"
VIAddVersionKey "ProductVersion" "1.0.0"
VIAddVersionKey "FileVersion" "1.0.0"
VIAddVersionKey "FileDescription" "LANPrep for Windows x64"
VIAddVersionKey "LegalCopyright" "LANPrep contributors"
!include "MUI2.nsh"
!include "x64.nsh"
!define UNKEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\LANPrep"
!define MUI_ICON "lanprep.ico"
!define MUI_UNICON "lanprep.ico"
!define MUI_WELCOMEPAGE_TEXT "Install LANPrep for this Windows account. No administrator access is required.$\r$\n$\r$\nClose any running copies of LANPrep before installing."
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\LANPrep.exe"
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

Function .onInit
  ${IfNot} ${RunningX64}
    MessageBox MB_OK "LANPrep requires 64-bit Windows."
    Abort
  ${EndIf}
FunctionEnd

Section
  SetShellVarContext current
  SetOutPath "$INSTDIR"
  File /r "..\dist\LANPrep\*"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateShortcut "$SMPROGRAMS\LANPrep.lnk" "$INSTDIR\LANPrep.exe"
  CreateShortcut "$DESKTOP\LANPrep.lnk" "$INSTDIR\LANPrep.exe"
  WriteRegStr HKCU "${UNKEY}" "DisplayName" "LANPrep"
  WriteRegStr HKCU "${UNKEY}" "Publisher" "LANPrep"
  WriteRegStr HKCU "${UNKEY}" "DisplayIcon" "$INSTDIR\LANPrep.exe"
  WriteRegStr HKCU "${UNKEY}" "DisplayVersion" "1.0.0"
  WriteRegStr HKCU "${UNKEY}" "URLInfoAbout" "https://brocoder007.github.io/LANPrep/"
  WriteRegStr HKCU "${UNKEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegDWORD HKCU "${UNKEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNKEY}" "NoRepair" 1
SectionEnd

Section "Uninstall"
  SetShellVarContext current
  Delete "$SMPROGRAMS\LANPrep.lnk"
  Delete "$DESKTOP\LANPrep.lnk"
  !include "..\build\uninstall.nsh"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
  DeleteRegKey HKCU "${UNKEY}"
SectionEnd
