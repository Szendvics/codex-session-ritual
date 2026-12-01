@echo off
setlocal DisableDelayedExpansion
set "RITUAL_STORAGE_MENU=%~dp0StorageMenu.ps1"
powershell.exe -NoLogo -NoProfile -Command "$ErrorActionPreference = 'Stop'; if (-not (Get-ExecutionPolicy -List | Where-Object ExecutionPolicy -ne Undefined)) { Set-ExecutionPolicy RemoteSigned -Scope Process -Force }; & $env:RITUAL_STORAGE_MENU"
set "RITUAL_STORAGE_EXIT=%ERRORLEVEL%"
if not "%RITUAL_STORAGE_EXIT%"=="0" pause
exit /b %RITUAL_STORAGE_EXIT%
