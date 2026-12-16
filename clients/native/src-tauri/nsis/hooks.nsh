!define MOBE_NSIS_DIR "${__FILEDIR__}"
Var MobePrevious

!macro NSIS_HOOK_PREINSTALL
  SetDetailsPrint textonly
  StrCpy $MobePrevious ""
  ${If} ${FileExists} "$INSTDIR\runtime\*.*"
    System::Call 'kernel32::GetFileAttributesW(w "$INSTDIR\runtime") i .r0'
    IntOp $0 $0 & 0x400
    ${If} $0 != 0
    ${OrIfNot} ${FileExists} "$INSTDIR\runtime\runtime-manifest.json"
    ${OrIfNot} ${FileExists} "$INSTDIR\runtime\python.exe"
    ${OrIfNot} ${FileExists} "$INSTDIR\${MAINBINARYNAME}.exe"
      Abort "The runtime directory is not a recognized mobe installation. Choose an empty destination."
    ${EndIf}
    !insertmacro CheckIfAppIsRunning "$INSTDIR\${MAINBINARYNAME}.exe" "${PRODUCTNAME}"
    StrCpy $0 0
    mobe_choose_backup:
    IntOp $0 $0 + 1
    StrCpy $MobePrevious "$INSTDIR\mobe-previous-$0"
    IfFileExists "$MobePrevious" mobe_choose_backup
    ClearErrors
    Rename "$INSTDIR\runtime" "$MobePrevious"
    ${If} ${Errors}
      Abort "Could not move the previous mobe runtime. Close mobe and retry."
    ${EndIf}
  ${EndIf}
!macroend

!macro NSIS_HOOK_POSTINSTALL
  SetDetailsPrint both
  ${If} $MobePrevious != ""
    InitPluginsDir
    File /oname=$PLUGINSDIR\retire_runtime.py "${MOBE_NSIS_DIR}\retire_runtime.py"
    DetailPrint "Checking the previous mobe runtime..."
    nsExec::Exec '"$INSTDIR\runtime\python.exe" -I -S -B "$PLUGINSDIR\retire_runtime.py" "$MobePrevious"'
    Pop $0
    ${If} $0 != 0
    ${OrIf} ${FileExists} "$MobePrevious\*.*"
      DetailPrint "Previous files retained in $MobePrevious"
    ${EndIf}
  ${EndIf}
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  SetDetailsPrint textonly
!macroend

!macro NSIS_HOOK_POSTUNINSTALL
  SetDetailsPrint both
!macroend
