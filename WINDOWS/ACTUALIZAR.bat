@echo off
rem Bot del perfil de Facebook para Windows: ACTUALIZAR. Doble clic aqui.
rem Lo usa soporte. Desde la carpeta de la version NUEVA. Para volver a la anterior: ACTUALIZAR.bat --restaurar
if not exist "%~dp0..\pyproject.toml" goto sin_descomprimir
if not exist "%~dp0..\bot\agente\instalador.py" goto sin_descomprimir
if not exist "%~dp0_lugar_seguro.bat" goto sin_descomprimir
if /i "%~1"=="--restaurar" goto restaurar
cd /d "%~dp0.."
call "%~dp0_lugar_seguro.bat" || goto error
set "PATH=%USERPROFILE%\.local\bin;%PATH%"
where uv >nul 2>nul
if not errorlevel 1 goto hay_uv
echo Instalando uv (el programa que prepara Python para el bot)...
powershell -NoProfile -ExecutionPolicy ByPass -Command "irm https://astral.sh/uv/install.ps1 | iex"
where uv >nul 2>nul
if not errorlevel 1 goto hay_uv
echo.
echo No se pudo instalar uv. Comprueba la conexion a internet y vuelve a abrir este boton.
goto error
:hay_uv
echo Instalando lo que necesita el bot (la primera vez tarda unos minutos)...
uv sync --frozen --no-dev --extra perfil || goto error
".venv\Scripts\python.exe" "bot\agente\actualizar.py" cambiar || goto error
echo.
pause
exit /b 0

:restaurar
cd /d "%~dp0.."
set "PATH=%USERPROFILE%\.local\bin;%PATH%"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" "bot\agente\actualizar.py" restaurar || goto error
  goto fin
)
where uv >nul 2>nul
if errorlevel 1 goto sin_instalar
uv run --no-project --python 3.12 python "bot\agente\actualizar.py" restaurar || goto error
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
echo   2. En la carpeta que se abre, entra en WINDOWS y haz doble clic en ACTUALIZAR.
echo.
pause
exit /b 1

:error
echo.
echo Algo ha fallado. Haz una captura de esta ventana y enviala al soporte.
pause
exit /b 1
