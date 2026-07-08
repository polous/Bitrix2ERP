@echo off
cd /d "%~dp0\.."
v8unpack.exe -B "внешняя обработка\src" "внешняя обработка\B24_ClientExportExternal.epf"
pause
