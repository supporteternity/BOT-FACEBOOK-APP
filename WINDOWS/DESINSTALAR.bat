@echo off
rem Bot del perfil de Facebook para Windows: DESINSTALAR. Doble clic aqui.
rem Quita el arranque automatico, los accesos directos y el programa. Pregunta antes de borrar la sesion y,
rem en el modo "todo en esta computadora", antes de borrar la base y los leads (por defecto se quedan).
if not exist "%~dp0..\pyproject.toml" goto sin_descomprimir
if not exist "%~dp0..\bot\agente\instalador.py" goto sin_descomprimir
if not exist "%~dp0_lugar_seguro.bat" goto sin_descomprimir
cd /d "%~dp0.."
set "PATH=%USERPROFILE%\.local\bin;%PATH%"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" "bot\agente\instalador.py" desinstalar || goto error
  goto fin
)
where uv >nul 2>nul
if errorlevel 1 goto sin_instalar
uv run --no-project --python 3.12 python "bot\agente\instalador.py" desinstalar || goto error
goto fin

:sin_instalar
echo El bot aun no esta instalado en esta computadora: abre primero WINDOWS\INSTALAR.
goto error

:fin
echo.
pause
exit /b 0

:sin_descomprimir
echo.
echo Primero hay que descomprimir el archivo .zip del bot:
echo   1. Clic derecho sobre el .zip y "Extraer todo..." y despues "Extraer".
echo   2. En la carpeta que se abre, entra en WINDOWS y haz doble clic en DESINSTALAR.
echo.
pause
exit /b 1

:error
echo.
echo Algo ha fallado. Haz una captura de esta ventana y enviala al soporte.
pause
exit /b 1
