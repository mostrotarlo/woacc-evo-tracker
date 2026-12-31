@echo off
setlocal
echo Chiudi il Tracker. Il servizio esistente verra aggiornato e riavviato.
echo Close Tracker. The existing service will be updated and restarted.
echo Fermez Tracker. Le service existant sera mis a jour et redemarre.
echo Cierre Tracker. El servicio existente se actualizara y se reiniciara.
choice /C YN /M "Continue / Continua / Continuer / Continuar"
if errorlevel 2 exit /b 1
if not errorlevel 1 exit /b 1
"%~dp0WOACC Tracker Engine\WOACC Tracker Engine.exe" --upgrade-tracker %*
set "result=%errorlevel%"
if not "%result%"=="0" echo Aggiornamento non riuscito / Update failed. Check service-control.log.
pause
exit /b %result%
