"""Instalador del agente del perfil en la computadora del cliente (DISENO-PERFIL.md §6.2). Adaptado del bot de TikTok.

Los botones de `MAC/` y `WINDOWS/` copian el bot a una carpeta segura, instalan uv y las dependencias y llaman a:

    python bot/agente/instalador.py instalar | iniciar-sesion | desinstalar | despierto | mostrar

`instalar`:
1. Carpeta de datos de la computadora (solo para su usuario). No hay base de datos.
2. El navegador del bot: Chrome for Testing en Mac, Google Chrome en Windows.
3. Vinculación: la persona escribe la dirección del panel y el código de un solo uso. El token que devuelve el VPS
   se guarda solo en `agente.env`, dentro de la carpeta de datos. Nunca en la carpeta del programa ni en los logs.
4. Accesos directos en el Escritorio.
5. Ventana para entrar en Facebook (la persona, delante de la computadora).
6. Arranque automático: «agente» (`python -m bot agente`) y «despierto» (la computadora no se duerme).
   Mac: LaunchAgents. Windows: Programador de tareas. Si el agente muere o su vigilante lo cierra por estar colgado,
   el arranque automático lo vuelve a abrir.

Solo usa la biblioteca estándar: funciona aunque falten las dependencias del agente (por ejemplo, al desinstalar).
"""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit
from xml.sax.saxutils import escape

APP = Path(__file__).resolve().parents[2]
NOMBRE = "Bot Facebook Perfil"
PREFIJO_MAC = "com.botfacebook.perfil"
PREFIJO_WIN = "BotFacebookPerfil"
VAR_CARPETA_DATOS = "BOT_FB_AGENTE_DATOS"  # la misma que usa el agente (bot/agente/__init__.py)
ARCHIVO_VINCULO = "agente.env"
ARCHIVO_VERSIONES = "versiones.json"
PROTOCOLO = 1
URL_FACEBOOK = "https://www.facebook.com/"
EXTRA_UV = "perfil"  # `uv sync --group perfil`: las dependencias del agente (Playwright), grupo de pyproject
CLAVE_URL, CLAVE_TOKEN = "PERFIL_VPS_URL", "PERFIL_AGENTE_TOKEN"  # las que lee el agente (bot/agente/__init__.py)
ARGS_PERFIL = ["--use-mock-keychain", "--password-store=basic", "--no-first-run", "--no-default-browser-check"]
SERVICIOS = ("agente", "despierto")
ACCESO_PANEL = "Panel del bot de Facebook"  # «de Facebook»: el cliente puede tener también el bot de TikTok
ACCESO_SESION = "Iniciar sesión de Facebook del bot"

Preguntar = Callable[[str], str]


def _sistema(sistema: str | None) -> str:
    return sistema or sys.platform


def version_app(app: Path = APP) -> str:
    """La versión de esa carpeta del bot (sin importarla: puede ser otra versión)."""
    try:
        texto = (app / "bot" / "__init__.py").read_text(encoding="utf-8")
    except OSError:
        return "desconocida"
    encontrada = re.search(r'__version__\s*=\s*"([^"]+)"', texto)
    return encontrada.group(1) if encontrada else "desconocida"


# ---------------------------------------------------------------- carpetas


def carpeta_datos(crear: bool = False, sistema: str | None = None) -> Path:
    """Datos de la computadora: perfil de Chrome, agente.env (token), capturas, logs y diario. Sin base de datos."""
    propia = os.environ.get(VAR_CARPETA_DATOS)
    if propia:
        ruta = Path(propia)
    elif _sistema(sistema) == "win32":
        ruta = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / NOMBRE
    else:
        ruta = Path.home() / "Library" / "Application Support" / NOMBRE
    if crear:
        ruta.mkdir(mode=0o700, parents=True, exist_ok=True)
        (ruta / "logs").mkdir(exist_ok=True)
    return ruta


def carpeta_programas(sistema: str | None = None) -> Path:
    """La carpeta segura donde viven las versiones del programa (una carpeta por versión)."""
    if _sistema(sistema) == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "Programs" / NOMBRE
    return Path.home() / "Applications" / NOMBRE


def python_venv(app: Path = APP, sin_consola: bool = False, sistema: str | None = None) -> Path:
    if _sistema(sistema) == "win32":
        return app / ".venv" / "Scripts" / ("pythonw.exe" if sin_consola else "python.exe")
    return app / ".venv" / "bin" / "python"


# ---------------------------------------------------------------- versiones instaladas (para actualizar y volver atrás)


def leer_versiones(datos: Path) -> dict[str, str]:
    try:
        valores = json.loads((datos / ARCHIVO_VERSIONES).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in valores.items() if k in ("actual", "anterior") and isinstance(v, str)}


def guardar_versiones(datos: Path, actual: Path, anterior: Path | None) -> None:
    valores = {"actual": str(actual)}
    if anterior is not None and anterior != actual:
        valores["anterior"] = str(anterior)
    temporal = datos / f"{ARCHIVO_VERSIONES}.tmp"
    temporal.write_text(json.dumps(valores, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temporal, datos / ARCHIVO_VERSIONES)


def app_instalada(datos: Path) -> Path:
    """La carpeta del programa a la que apunta el arranque automático (o esta, si aún no se instaló)."""
    actual = leer_versiones(datos).get("actual")
    return Path(actual) if actual and Path(actual).is_dir() else APP


# ---------------------------------------------------------------- qué arranca cada servicio


def orden_servicio(nombre: str, app: Path, sistema: str | None = None) -> list[str]:
    """Programa y argumentos de cada servicio.
    - agente: el bucle de la computadora (`python -m bot agente`).
    - despierto: que la computadora no se duerma, aunque el agente se reinicie. En Mac, `caffeinate -i` (la pantalla
      sí se puede apagar); en Windows, este archivo con la orden `despierto` (SetThreadExecutionState)."""
    win = _sistema(sistema) == "win32"
    if nombre == "agente":
        return [str(python_venv(app, sin_consola=win, sistema=sistema)), "-m", "bot", "agente"]
    if nombre == "despierto":
        if win:
            return [str(python_venv(app, sin_consola=True, sistema=sistema)),
                    str(app / "bot" / "agente" / "instalador.py"), "despierto"]
        return ["/usr/bin/caffeinate", "-i"]
    raise ValueError(f"servicio desconocido: {nombre}")


# ---------------------------------------------------------------- Mac (launchd)


def ruta_plist(nombre: str) -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{PREFIJO_MAC}.{nombre}.plist"


def plist_mac(nombre: str, app: Path, logs: Path) -> bytes:
    return plistlib.dumps({
        "Label": f"{PREFIJO_MAC}.{nombre}",
        "ProgramArguments": orden_servicio(nombre, app, "darwin"),
        "WorkingDirectory": str(app),
        "RunAtLoad": True,  # al iniciar sesión en la Mac
        "KeepAlive": True,  # si muere (o su vigilante lo cierra por estar colgado), se vuelve a abrir
        "ThrottleInterval": 30,
        "ProcessType": "Interactive",  # Chrome con ventana en la sesión del usuario
        "StandardOutPath": str(logs / f"{nombre}.salida.log"),
        "StandardErrorPath": str(logs / f"{nombre}.errores.log"),
        "EnvironmentVariables": {"PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"},
    })


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], check=False, capture_output=True, text=True)


def _bootstrap(dominio: str, ruta: Path, intentos: int = 10) -> None:
    """launchd tarda un momento en soltar un servicio recién parado: se reintenta hasta ~10 s."""
    r = None
    for _ in range(intentos):
        r = _launchctl("bootstrap", dominio, str(ruta))
        if r.returncode == 0:
            return
        time.sleep(1)
    raise subprocess.CalledProcessError(r.returncode, r.args, r.stdout, r.stderr)


def _dominio_mac() -> str:
    return f"gui/{os.getuid()}"


def registrar_mac(app: Path, logs: Path) -> list[Path]:
    rutas = []
    for nombre in SERVICIOS:
        ruta = ruta_plist(nombre)
        ruta.parent.mkdir(parents=True, exist_ok=True)
        _launchctl("bootout", f"{_dominio_mac()}/{PREFIJO_MAC}.{nombre}")  # si ya estaba (otra carpeta), fuera
        ruta.write_bytes(plist_mac(nombre, app, logs))
        _bootstrap(_dominio_mac(), ruta)
        rutas.append(ruta)
    return rutas


# ---------------------------------------------------------------- Windows (Programador de tareas)


def sin_ventana() -> dict:
    """En Windows, sin ventana negra para las órdenes del sistema."""
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}


def usuario_windows() -> str:
    dominio, usuario = os.environ.get("USERDOMAIN", ""), os.environ.get("USERNAME", "")
    return f"{dominio}\\{usuario}" if dominio else usuario


def _argumentos_windows(argumentos: list[str]) -> str:
    return " ".join(f'"{a}"' if " " in a else a for a in argumentos)


def xml_windows(nombre: str, app: Path, usuario: str | None = None) -> str:
    """Tarea al iniciar sesión DE ESTE USUARIO y, además, cada minuto: si el proceso sigue vivo no hace nada
    (IgnoreNew); si murió (o su vigilante lo cerró por estar colgado), lo vuelve a lanzar."""
    usuario = usuario if usuario is not None else usuario_windows()
    programa, *argumentos = orden_servicio(nombre, app, "win32")
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Bot Facebook perfil: {escape(nombre)}</Description></RegistrationInfo>
  <Triggers>
    <LogonTrigger><Enabled>true</Enabled><UserId>{escape(usuario)}</UserId></LogonTrigger>
    <TimeTrigger>
      <Enabled>true</Enabled>
      <StartBoundary>2026-01-01T00:00:00</StartBoundary>
      <Repetition><Interval>PT1M</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>
    </TimeTrigger>
  </Triggers>
  <Principals><Principal id="Usuario"><UserId>{escape(usuario)}</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <RestartOnFailure><Interval>PT1M</Interval><Count>999</Count></RestartOnFailure>
    <StartWhenAvailable>true</StartWhenAvailable>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Usuario">
    <Exec>
      <Command>"{escape(programa)}"</Command>
      <Arguments>{escape(_argumentos_windows(argumentos))}</Arguments>
      <WorkingDirectory>{escape(str(app))}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


class ErrorTareas(RuntimeError):
    pass


def _schtasks(*args: str, comprobar: bool = False) -> subprocess.CompletedProcess:
    r = subprocess.run(["schtasks", *args], check=False, capture_output=True, text=True, errors="replace", **sin_ventana())
    if comprobar and r.returncode != 0:
        raise ErrorTareas("El Programador de tareas de Windows no dejó registrar el bot: "
                          f"{(r.stderr or r.stdout).strip()}")
    return r


def registrar_windows(app: Path, datos: Path) -> list[Path]:
    rutas = []
    for nombre in SERVICIOS:
        tarea = f"{PREFIJO_WIN}-{nombre}"
        ruta = datos / f"tarea-{nombre}.xml"
        ruta.write_text(xml_windows(nombre, app), encoding="utf-16")
        _schtasks("/End", "/TN", tarea)
        _schtasks("/Create", "/F", "/TN", tarea, "/XML", str(ruta), comprobar=True)
        _schtasks("/Run", "/TN", tarea, comprobar=True)
        rutas.append(ruta)
    return rutas


# ---------------------------------------------------------------- control de los servicios


def registrar(app: Path, datos: Path, sistema: str | None = None) -> None:
    """Apunta el arranque automático a `app` y arranca los servicios."""
    sistema = _sistema(sistema)
    if sistema == "darwin":
        registrar_mac(app, datos / "logs")
    elif sistema == "win32":
        registrar_windows(app, datos)
    else:
        raise ErrorTareas("Este sistema no tiene arranque automático: el bot de la computadora es para Mac o Windows.")


def servicio_instalado(nombre: str, sistema: str | None = None) -> bool:
    """Con otra carpeta de datos (pruebas) siempre False: nunca se para ni se arranca el bot de verdad."""
    if os.environ.get(VAR_CARPETA_DATOS):
        return False
    sistema = _sistema(sistema)
    if sistema == "darwin":
        return ruta_plist(nombre).is_file()
    if sistema == "win32":
        return _schtasks("/Query", "/TN", f"{PREFIJO_WIN}-{nombre}").returncode == 0
    return False


def parar(nombre: str, sistema: str | None = None) -> None:
    sistema = _sistema(sistema)
    if sistema == "darwin":
        _launchctl("bootout", f"{_dominio_mac()}/{PREFIJO_MAC}.{nombre}")
    elif sistema == "win32":
        # Se desactiva además de terminarla: si no, el disparador de cada minuto la volvería a lanzar.
        _schtasks("/Change", "/TN", f"{PREFIJO_WIN}-{nombre}", "/DISABLE")
        _schtasks("/End", "/TN", f"{PREFIJO_WIN}-{nombre}")


def arrancar(nombre: str, sistema: str | None = None) -> None:
    sistema = _sistema(sistema)
    if sistema == "darwin":
        _bootstrap(_dominio_mac(), ruta_plist(nombre))
    elif sistema == "win32":
        _schtasks("/Change", "/TN", f"{PREFIJO_WIN}-{nombre}", "/ENABLE")
        _schtasks("/Run", "/TN", f"{PREFIJO_WIN}-{nombre}")


def quitar_servicios(sistema: str | None = None) -> None:
    """Para los servicios y quita su arranque automático."""
    sistema = _sistema(sistema)
    for nombre in SERVICIOS:
        if sistema == "darwin":
            _launchctl("bootout", f"{_dominio_mac()}/{PREFIJO_MAC}.{nombre}")
            ruta_plist(nombre).unlink(missing_ok=True)
        elif sistema == "win32":
            _schtasks("/End", "/TN", f"{PREFIJO_WIN}-{nombre}")
            _schtasks("/Delete", "/TN", f"{PREFIJO_WIN}-{nombre}", "/F")


# ---------------------------------------------------------------- despierto (servicio «despierto» en Windows)


ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


def mantener_despierto(vueltas: int | None = None, pausa: float = 3600) -> int:  # pragma: no cover — Windows real
    """Windows: la computadora no se duerme mientras viva este proceso (la pantalla sí puede apagarse)."""
    if sys.platform != "win32":
        print("Solo hace falta en Windows. En Mac lo hace «caffeinate».")
        return 1
    import ctypes

    ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
    hechas = 0
    while vueltas is None or hechas < vueltas:
        time.sleep(pausa)
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
        hechas += 1
    return 0


# ---------------------------------------------------------------- vinculación con el panel (token)


class ErrorVinculo(RuntimeError):
    """Los mensajes nunca llevan el código ni el token."""


def normalizar_url(texto: str) -> str:
    """La dirección del panel, tal como la escribe una persona → «https://dominio[:puerto]»."""
    texto = (texto or "").strip()
    if not texto:
        raise ErrorVinculo("Falta la dirección del panel.")
    if "://" not in texto:
        texto = "https://" + texto
    partes = urlsplit(texto)
    local = partes.hostname in ("localhost", "127.0.0.1")
    if partes.scheme not in ("https", "http") or not partes.hostname or (partes.scheme == "http" and not local):
        raise ErrorVinculo("La dirección del panel tiene que empezar por https://")
    if partes.username or partes.password or any(c.isspace() for c in texto):
        raise ErrorVinculo("La dirección del panel no es válida. Cópiala tal cual del navegador.")
    try:
        puerto = f":{partes.port}" if partes.port else ""
    except ValueError as e:
        raise ErrorVinculo("La dirección del panel no es válida. Cópiala tal cual del navegador.") from e
    return f"{partes.scheme}://{partes.hostname.lower()}{puerto}"


def normalizar_codigo(texto: str) -> str:
    codigo = re.sub(r"\s+", "", texto or "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{4,64}", codigo):
        raise ErrorVinculo("Ese código no tiene buen formato. Cópialo tal cual del panel.")
    return codigo


def leer_env(ruta: Path) -> dict[str, str]:
    valores = {}
    try:
        lineas = ruta.read_text(encoding="utf-8").splitlines()
    except OSError:
        return valores
    for linea in lineas:
        if "=" in linea and not linea.lstrip().startswith("#"):
            clave, valor = linea.split("=", 1)
            valores[clave.strip()] = valor.strip()
    return valores


def guardar_vinculo(datos: Path, url: str, token: str) -> Path:
    """`agente.env` en la carpeta de datos, solo legible por el usuario. Se escribe entero de una vez."""
    datos.mkdir(mode=0o700, parents=True, exist_ok=True)
    ruta = datos / ARCHIVO_VINCULO
    temporal = datos / f"{ARCHIVO_VINCULO}.tmp"
    contenido = ("# Vinculación con el panel. No lo compartas: con este token se piden trabajos al bot.\n"
                 f"{CLAVE_URL}={url}\n{CLAVE_TOKEN}={token}\n")
    descriptor = os.open(temporal, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as f:
        f.write(contenido)
    os.replace(temporal, ruta)
    if sys.platform != "win32":
        ruta.chmod(0o600)
    return ruta


def leer_vinculo(datos: Path) -> tuple[str, str] | None:
    """(dirección del panel, token) o None si la computadora no está vinculada. Lo usa el agente."""
    valores = leer_env(datos / ARCHIVO_VINCULO)
    url, token = valores.get(CLAVE_URL), valores.get(CLAVE_TOKEN)
    return (url, token) if url and token else None


def borrar_vinculo(datos: Path) -> bool:
    ruta = datos / ARCHIVO_VINCULO
    if ruta.exists():
        ruta.unlink()
        return True
    return False


Enviar = Callable[[str, dict], tuple[int, dict]]


def _post_json(url: str, cuerpo: dict) -> tuple[int, dict]:  # pragma: no cover — red real
    peticion = urllib.request.Request(url, data=json.dumps(cuerpo).encode(), method="POST",
                                      headers={"Content-Type": "application/json", "Accept": "application/json",
                                               "User-Agent": f"bot-facebook-agente/{version_app()}"})
    try:
        with urllib.request.urlopen(peticion, timeout=20) as r:
            estado, texto = r.status, r.read(65536)
    except urllib.error.HTTPError as e:
        estado, texto = e.code, e.read(65536)
    try:
        respuesta = json.loads(texto or b"{}")
    except ValueError:
        respuesta = {}
    return estado, respuesta if isinstance(respuesta, dict) else {}


def vincular(url: str, codigo: str, datos: Path, enviar: Enviar = _post_json) -> str:
    """Cambia el código de un solo uso del panel por el token de esta computadora y lo guarda. Devuelve la URL."""
    url = normalizar_url(url)
    codigo = normalizar_codigo(codigo)
    cuerpo = {"codigo": codigo, "protocolo": PROTOCOLO, "version": version_app(), "sistema": sys.platform}
    try:
        estado, respuesta = enviar(f"{url}/api/perfil/alta", cuerpo)
    except (urllib.error.URLError, OSError) as e:
        raise ErrorVinculo(f"No se pudo conectar con {url}. Revisa la dirección y la conexión a internet.") from e
    if estado == 429:
        raise ErrorVinculo("Demasiados intentos. Espera unos minutos y vuelve a probar.")
    if estado in (400, 401, 403, 404, 409, 410):
        raise ErrorVinculo("El código no vale o ya caducó. Pide uno nuevo en el panel "
                           "(Computadora del perfil → Vincular).")
    if estado not in (200, 201):
        raise ErrorVinculo(f"El panel respondió con un error (código {estado}). Vuelve a probar en un rato.")
    token = respuesta.get("token")
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_\-.~+/=]{32,512}", token):
        raise ErrorVinculo("El panel no devolvió un token válido. Avisa a soporte.")
    guardar_vinculo(datos, url, token)
    return url


def pedir_vinculo(datos: Path, preguntar: Preguntar = input, enviar: Enviar = _post_json, intentos: int = 3) -> str | None:
    """Pregunta la dirección y el código. Si ya estaba vinculada, solo vuelve a vincular si la persona lo pide."""
    ya = leer_vinculo(datos)
    if ya:
        print(f"    Esta computadora ya está vinculada con {ya[0]}.")
        if not _respuesta_si(preguntar("    ¿Vincularla otra vez con un código nuevo? (s/N) ")):
            return ya[0]
    print("    En el panel: Computadora del perfil → Vincular. Sale un código que vale 30 minutos.")
    for _ in range(intentos):
        try:
            url = preguntar("    Dirección del panel (por ejemplo https://bot.tudominio.com): ")
            codigo = preguntar("    Código de vinculación: ")
            url = vincular(url, codigo, datos, enviar)
        except ErrorVinculo as e:
            print(f"    {e}")
            continue
        print(f"    Vinculada con {url}.")
        return url
    return None


def _respuesta_si(texto: str | None) -> bool:
    return (texto or "").strip().lower() in ("s", "si", "sí", "y", "yes")


# ---------------------------------------------------------------- navegador


def ruta_chrome(app: Path | None = None, sistema: str | None = None) -> Path | None:
    """El navegador del bot. Mac: Chrome for Testing de Playwright (se pregunta a la venv del bot).
    Windows: Google Chrome instalado."""
    sistema = _sistema(sistema)
    if sistema == "win32":
        candidatos = [Path(os.environ[v]) / "Google/Chrome/Application/chrome.exe"
                      for v in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA") if os.environ.get(v)]
        return next((c for c in candidatos if c.exists()), None)
    python = python_venv(app or APP, sistema=sistema)
    if not python.exists():
        return None
    codigo = "from playwright.sync_api import sync_playwright\nwith sync_playwright() as p: print(p.chromium.executable_path)"
    r = subprocess.run([str(python), "-c", codigo], check=False, capture_output=True, text=True)
    if r.returncode != 0 or not r.stdout.strip():
        return None
    ruta = Path(r.stdout.strip().splitlines()[-1])
    return ruta if ruta.exists() else None


def instalar_chrome(app: Path = APP, sistema: str | None = None) -> None:
    """Mac: Chrome for Testing (app aparte, no toca el Chrome personal). Windows: Google Chrome (puede pedir
    permisos de administrador)."""
    nombre = "chrome" if _sistema(sistema) == "win32" else "chromium"
    subprocess.run([str(python_venv(app, sistema=sistema)), "-m", "playwright", "install", nombre], check=True)


def cerrar_chrome_del_bot(perfil: Path, sistema: str | None = None) -> None:
    """Cierra el Chrome que use el perfil del bot. El Chrome personal no se toca."""
    if _sistema(sistema) == "win32":
        filtro = str(perfil).replace("'", "''")
        orden = ("Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
                 f"Where-Object {{ $_.CommandLine -like '*{filtro}*' }} | "
                 "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }")
        subprocess.run(["powershell", "-NoProfile", "-Command", orden], check=False,
                       capture_output=True, **sin_ventana())
    else:
        # «--»: sin él, macOS toma el patrón (empieza por «--») por una opción y no cierra nada.
        subprocess.run(["pkill", "-f", "--", f"--user-data-dir={perfil}"], check=False, capture_output=True)


def _cerrar_con_cuidado(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()  # cierre normal: Chrome guarda las cookies antes de salir
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()


def iniciar_sesion(datos: Path | None = None, preguntar: Preguntar = input) -> int:
    """Abre un Chrome normal (sin Playwright) con el perfil del bot para entrar en Facebook a mano: contraseña,
    código de verificación, «Confiar en este navegador» y PIN de los chats. Mientras tanto, el agente se para."""
    datos = datos or carpeta_datos(crear=True)
    chrome = ruta_chrome(app_instalada(datos))
    if chrome is None:
        print("No encuentro el navegador del bot. Abre otra vez INSTALAR.")
        return 1
    perfil = datos / "perfil"
    perfil.mkdir(parents=True, exist_ok=True)
    instalado = servicio_instalado("agente")
    if instalado:
        parar("agente")
        cerrar_chrome_del_bot(perfil)
        time.sleep(2)  # que Chrome suelte el perfil
    pid = datos / "sesion_chrome.pid"
    proc = subprocess.Popen([str(chrome), f"--user-data-dir={perfil}", *ARGS_PERFIL, URL_FACEBOOK],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        pid.write_text(str(proc.pid), encoding="utf-8")
        print("Se ha abierto Chrome con el perfil del bot.")
        print("1. Entra en Facebook con la cuenta del perfil. Resuelve tú los códigos y verificaciones.")
        print("2. Marca «Confiar en este navegador». Si te pide el PIN de los chats, ponlo.")
        print("3. Cuando veas tu perfil, vuelve aquí y pulsa Enter.")
        try:
            preguntar("")
        except EOFError:
            proc.wait()
    finally:
        _cerrar_con_cuidado(proc)
        pid.unlink(missing_ok=True)
        if instalado:
            try:
                arrancar("agente")
            except Exception as e:  # noqa: BLE001 — se dice y se sigue: el arranque automático lo reintenta
                print(f"No se pudo volver a arrancar el bot: {e}")
    print("Listo. La sesión queda guardada en el perfil del bot.")
    return 0


# ---------------------------------------------------------------- accesos directos


def _escritorio_windows() -> Path | None:  # pragma: no cover — Windows real
    """Carpeta real del Escritorio (OneDrive suele moverla a ...\\OneDrive\\Escritorio)."""
    try:
        import ctypes
        import uuid
        from ctypes import wintypes

        class GUID(ctypes.Structure):
            _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                        ("Data4", ctypes.c_ubyte * 8)]

        u = uuid.UUID("{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}")  # FOLDERID_Desktop
        guid = GUID(u.fields[0], u.fields[1], u.fields[2], (ctypes.c_ubyte * 8).from_buffer_copy(u.bytes[8:]))
        ruta = ctypes.c_wchar_p()
        if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(ruta)) != 0:
            return None
        try:
            return Path(ruta.value) if ruta.value else None
        finally:
            ctypes.windll.ole32.CoTaskMemFree(ruta)
    except Exception:  # noqa: BLE001 — si algo falla, se usa la carpeta de siempre
        return None


def escritorio() -> Path:
    if sys.platform == "win32":
        real = _escritorio_windows()
        if real and real.is_dir():
            return real
    return Path.home() / "Desktop"


def accesos_directos(app: Path, url_panel: str | None, sistema: str | None = None) -> list[Path]:
    destino = escritorio()
    destino.mkdir(exist_ok=True)
    creados = []
    if _sistema(sistema) == "win32":
        sesion = destino / f"{ACCESO_SESION}.bat"
        # chcp 65001 antes de la ruta (puede llevar ñ); «%» doblado (si no, cmd lo toma por una variable).
        ruta_bat = str(app / "WINDOWS" / "INICIAR-SESION.bat").replace("%", "%%")
        sesion.write_text(f'@echo off\r\nchcp 65001 >nul\r\n"{ruta_bat}"\r\n', encoding="utf-8")
        creados.append(sesion)
        if url_panel:
            panel = destino / f"{ACCESO_PANEL}.url"
            panel.write_text(f"[InternetShortcut]\r\nURL={normalizar_url(url_panel)}\r\n", encoding="utf-8")
            creados.append(panel)
    else:
        sesion = destino / f"{ACCESO_SESION}.command"
        # shlex.quote: ni «$» ni las comillas invertidas ni «"» se interpretan.
        sesion.write_text(f'#!/bin/bash\nexec /bin/bash {shlex.quote(str(app / "MAC" / "INICIAR-SESION.command"))}\n',
                          encoding="utf-8")
        sesion.chmod(0o755)
        creados.append(sesion)
        if url_panel:
            panel = destino / f"{ACCESO_PANEL}.webloc"
            panel.write_bytes(plistlib.dumps({"URL": normalizar_url(url_panel)}))
            creados.append(panel)
    return creados


def quitar_accesos_directos() -> list[Path]:
    destino = escritorio()
    quitados = []
    for nombre in (f"{ACCESO_SESION}.bat", f"{ACCESO_SESION}.command", f"{ACCESO_PANEL}.url", f"{ACCESO_PANEL}.webloc"):
        ruta = destino / nombre
        if ruta.exists():
            ruta.unlink()
            quitados.append(ruta)
    return quitados


# ---------------------------------------------------------------- instalar


AVISO_ENERGIA_MAC = """Para que el bot no se pare tras un apagón o un reinicio:
  - Ajustes del Sistema → Usuarios y grupos → «Iniciar sesión automáticamente» con este usuario.
  - En una Mac de escritorio: Ajustes del Sistema → Energía → «Arrancar automáticamente tras un corte de luz».
  - En una portátil: déjala enchufada y con la tapa abierta."""
AVISO_ENERGIA_WINDOWS = """Para que el bot no se pare tras un apagón o un reinicio:
  - Que Windows entre solo en este usuario al encenderse (o que alguien entre después de cada reinicio).
  - En una portátil: déjala enchufada y con la tapa abierta."""


def instalar(preguntar: Preguntar = input, enviar: Enviar = _post_json, sistema: str | None = None) -> int:
    sistema = _sistema(sistema)
    if sistema not in ("darwin", "win32"):
        print("El bot del perfil se instala en una Mac o en un Windows.")
        return 1
    app = APP
    print("1/6 Preparando la carpeta de datos…")
    datos = carpeta_datos(crear=True, sistema=sistema)
    anterior = leer_versiones(datos).get("actual")
    print("2/6 Comprobando el navegador del bot…")
    if ruta_chrome(app, sistema) is None:
        print("    No está instalado: instalándolo (unos minutos)…")
        try:
            instalar_chrome(app, sistema)
        except (subprocess.CalledProcessError, OSError):
            if sistema == "darwin":
                print("\nNo se pudo descargar el navegador del bot. Comprueba la conexión a internet "
                      "y vuelve a abrir INSTALAR.")
            else:
                print("\nNo se pudo instalar Google Chrome (en Windows a veces pide permisos de administrador).")
                print("Instálalo a mano desde https://www.google.com/chrome/ y vuelve a abrir INSTALAR.")
            return 1
    print("3/6 Vinculando esta computadora con el panel…")
    url = pedir_vinculo(datos, preguntar, enviar)
    if url is None:
        print("\nNo se pudo vincular. Pide un código nuevo en el panel y vuelve a abrir INSTALAR.")
        return 1
    print("4/6 Creando los accesos directos en el Escritorio…")
    accesos_directos(app, url, sistema)
    print("5/6 Entrar en Facebook con la cuenta del perfil…")
    if _respuesta_si(preguntar("    ¿Abrir ahora la ventana para entrar en Facebook? (S/n) ") or "s"):
        iniciar_sesion(datos, preguntar)
    else:
        print(f"    Más tarde: doble clic en «{ACCESO_SESION}» en el Escritorio.")
    print("6/6 Registrando el arranque automático…")
    try:
        registrar(app, datos, sistema)
    except (ErrorTareas, subprocess.CalledProcessError, OSError) as e:
        print(f"\n{e}")
        print("Prueba a cerrar sesión en la computadora, volver a entrar y abrir de nuevo INSTALAR. "
              "Si sigue igual, manda una captura de esta ventana al soporte.")
        return 1
    guardar_versiones(datos, app, Path(anterior) if anterior else None)
    print("\nListo. El bot del perfil ya trabaja en esta computadora y arranca solo al encenderla.")
    print(f"En el panel ({url}) verás «Computadora conectada» en un minuto.")
    print("No cierres la ventana de Chrome del bot. Mirarla no molesta; no escribas ni hagas clic dentro.")
    print(AVISO_ENERGIA_MAC if sistema == "darwin" else AVISO_ENERGIA_WINDOWS)
    return 0


def mostrar(sistema: str | None = None) -> int:
    """Lo que registraría el instalador, sin tocar nada."""
    sistema = _sistema(sistema)
    datos = carpeta_datos(sistema=sistema)
    print(f"Carpeta del bot:   {APP}")
    print(f"Carpeta de datos:  {datos}")
    for nombre in SERVICIOS:
        if sistema == "win32":
            print(f"\n--- Tarea {PREFIJO_WIN}-{nombre} ---\n{xml_windows(nombre, APP)}")
        else:
            print(f"\n--- {ruta_plist(nombre)} ---\n{plist_mac(nombre, APP, datos / 'logs').decode()}")
    return 0


# ---------------------------------------------------------------- desinstalar


def carpetas_del_programa(sistema: str | None = None) -> list[Path]:
    raiz = carpeta_programas(sistema)
    return sorted(p for p in raiz.glob("BOT-FACEBOOK-APP-*") if p.is_dir()) if raiz.is_dir() else []


def borrar_programa(sistema: str | None = None) -> Path | None:
    """Borra la carpeta segura con todas las versiones del programa. Nunca otra carpeta (la descargada, por
    ejemplo, la decide la persona). En Windows se borra al cerrar esta ventana: los archivos están en uso."""
    sistema = _sistema(sistema)
    raiz = carpeta_programas(sistema)
    if not raiz.is_dir() or raiz.name != NOMBRE:
        return None
    if sistema == "win32":  # pragma: no cover — Windows real
        destino = str(raiz).replace("'", "''")
        orden = (f"Wait-Process -Id {os.getppid()} -ErrorAction SilentlyContinue; Start-Sleep 2; "
                 f"Remove-Item -LiteralPath '{destino}' -Recurse -Force -ErrorAction SilentlyContinue")
        banderas = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", orden],
                         creationflags=banderas, close_fds=True)
    else:
        shutil.rmtree(raiz, ignore_errors=True)
    return raiz


def desinstalar(preguntar: Preguntar = input, sistema: str | None = None) -> int:
    sistema = _sistema(sistema)
    datos = carpeta_datos(sistema=sistema)
    print("Esto desinstala el bot del perfil de Facebook de esta computadora.")
    borrar_sesion = _respuesta_si(preguntar(
        "¿Borrar también la sesión de Facebook y los datos del bot en esta computadora "
        "(sesión, capturas y registros)? (s/N) "))
    print("1/4 Parando el bot y quitando el arranque automático…")
    quitar_servicios(sistema)
    cerrar_chrome_del_bot(datos / "perfil", sistema)
    print("2/4 Quitando los accesos directos del Escritorio…")
    quitar_accesos_directos()
    print("3/4 Datos de esta computadora…")
    borrar_vinculo(datos)
    print("    El token de vinculación se ha borrado. Desvincula también la computadora en el panel.")
    if borrar_sesion and datos.is_dir():
        time.sleep(2)  # que Chrome suelte los archivos
        shutil.rmtree(datos, ignore_errors=True)
        print("    Sesión de Facebook, capturas y registros borrados.")
    else:
        print(f"    La sesión de Facebook se queda en: {datos}")
    print("4/4 Quitando el programa…")
    raiz = borrar_programa(sistema)
    print(f"    Borrado: {raiz}" if raiz else "    No había programa en la carpeta segura.")
    if APP.parent != carpeta_programas(sistema):
        print(f"    Esta carpeta descargada se puede llevar a la papelera: {APP}")
    print("\nListo: el bot del perfil está desinstalado y ya no arranca solo.")
    return 0


# ---------------------------------------------------------------- orden principal


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="instalador.py", description="Instalador del bot del perfil (computadora)")
    parser.add_argument("orden", choices=["instalar", "iniciar-sesion", "desinstalar", "despierto", "mostrar"])
    args = parser.parse_args(argv)
    if args.orden == "instalar":
        return instalar()
    if args.orden == "iniciar-sesion":
        return iniciar_sesion()
    if args.orden == "desinstalar":
        return desinstalar()
    if args.orden == "despierto":
        return mantener_despierto()
    return mostrar()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
