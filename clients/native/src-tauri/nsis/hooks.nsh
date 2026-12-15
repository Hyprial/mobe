; Keep the live status and progress bar without appending a row per resource.
!macro NSIS_HOOK_PREINSTALL
  SetDetailsPrint textonly
!macroend

!macro NSIS_HOOK_POSTINSTALL
  SetDetailsPrint both
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  SetDetailsPrint textonly
!macroend

!macro NSIS_HOOK_POSTUNINSTALL
  SetDetailsPrint both
!macroend
