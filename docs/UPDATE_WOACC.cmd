@echo off
setlocal
echo Close the old Tracker and stop its service before continuing.
echo Chiudi il vecchio Tracker e ferma il servizio prima di continuare.
echo Fermez l'ancien Tracker et arretez son service avant de continuer.
echo Cierre el Tracker anterior y detenga su servicio antes de continuar.
choice /C YN /M "Continue / Continua / Continuer / Continuar"
if errorlevel 2 exit /b 1
"%~dp0WOACC Tracker Engine\WOACC Tracker Engine.exe" --upgrade-profile %*
set "result=%errorlevel%"
pause
exit /b %result%
