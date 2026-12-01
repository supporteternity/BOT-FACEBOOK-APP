@echo off
rem Bot del perfil de Facebook para Windows: INSTALAR. Doble clic aqui.
rem Copia el bot a una carpeta segura, instala uv, Python, Google Chrome si falta y el arranque automatico.
rem Pregunta el modo: 1) todo en esta computadora (panel, Pagina y perfil; sin VPS) o 2) solo el navegador del perfil.
rem Si se abre desde dentro del .zip sin descomprimir, Windows solo saca este archivo: se avisa y se para.
if not exist "%~dp0..\pyproject.toml" goto sin_descomprimir
if not exist "%~dp0..\bot\agente\instalador.py" goto sin_descomprimir
if not exist "%~dp0_lugar_seguro.bat" goto sin_descomprimir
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
uv sync --frozen --no-dev --group perfil || goto error
".venv\Scripts\python.exe" "bot\agente\instalador.py" instalar || goto error
echo.
pause
exit /b 0

:sin_descomprimir
echo.
echo Primero hay que descomprimir el archivo .zip del bot:
echo   1. Clic derecho sobre el .zip y "Extraer todo..." y despues "Extraer".
echo   2. En la carpeta que se abre, entra en WINDOWS y haz doble clic en INSTALAR.
echo.
pause
exit /b 1

:error
echo.
echo Algo ha fallado. Haz una captura de esta ventana y enviala al soporte.
pause
exit /b 1
