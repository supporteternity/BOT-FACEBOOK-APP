@echo off
rem Se llama (call) desde INSTALAR.bat y ACTUALIZAR.bat, con la carpeta del bot como carpeta actual.
rem El bot trabaja siempre desde la carpeta segura, una carpeta por version:
rem %LOCALAPPDATA%\Programs\Bot Facebook Perfil\BOT-FACEBOOK-APP-<fecha>. Si esta carpeta no esta ahi, se copia
rem y se sigue desde la copia (cd). La carpeta original no se toca.
rem Tambien quita la marca "descargado de internet" para que los demas botones se abran sin aviso.
rem Sin setlocal: el cambio de carpeta (cd) tiene que llegar al script que llama.
set "BOT_FECHA="
for /f %%F in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd-HHmmss"') do set "BOT_FECHA=%%F"
if "%BOT_FECHA%"=="" set "BOT_FECHA=copia"
set "BOT_SEGURO=%LOCALAPPDATA%\Programs\Bot Facebook Perfil"
set "BOT_DESTINO=%BOT_SEGURO%\BOT-FACEBOOK-APP-%BOT_FECHA%"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0_lugar_seguro.ps1" -App "%CD%" -Seguro "%BOT_SEGURO%" -Destino "%BOT_DESTINO%"
if errorlevel 2 exit /b 1
if errorlevel 1 cd /d "%BOT_DESTINO%"
exit /b 0
