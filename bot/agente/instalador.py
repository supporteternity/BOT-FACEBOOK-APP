"""Instalador del bot en la computadora del cliente (DISENO-PERFIL.md §6.2). Adaptado del bot de TikTok.

Los botones de `MAC/` y `WINDOWS/` copian el bot a una carpeta segura, instalan uv y las dependencias y llaman a:

    python bot/agente/instalador.py instalar | iniciar-sesion | desinstalar | despierto | mostrar | copia

`instalar` pregunta primero el modo (decisión del usuario, 1 dic: sin VPS). Se guarda en `modo.json`, en la carpeta
de datos de la computadora, para que ACTUALIZAR, DESINSTALAR, `mostrar` y la actualización desde el panel sepan qué
servicios hay.

1) «Todo en esta computadora» (`todo`, el recomendado): panel, Página y perfil.
   - Servicios: web (panel + API del perfil en 127.0.0.1:8766), trabajar (cola de la Página), perfil (cerebro del
     perfil), tunel (puerta pública 127.0.0.1:8767 + cloudflared, para los avisos de Meta), agente, despierto y copia
     (copia diaria de bot.db). Primero «web», y se espera a que responda /salud; luego el resto.
   - La base, los leads y el `.env` viven en la carpeta de datos del servidor (`bot.config.carpeta_datos()`:
     BOT_FB_DATOS o ~/.bot-facebook). cloudflared se baja a `<esa carpeta>/bin/`.
   - Vinculación automática: el instalador crea el código él mismo sobre la base local y hace el alta contra
     http://127.0.0.1:8766. El código nunca se imprime ni se guarda.
2) «Solo el navegador del perfil» (`perfil`, lo de antes): agente y despierto, vinculados a un panel en un VPS con la
   dirección y el código que escribe la persona.

En los dos modos:
- El token del agente se guarda solo en `agente.env`, en la carpeta de datos de la computadora. Nunca en la carpeta del
  programa ni en los logs.
- El navegador del bot: Google Chrome, en Mac y en Windows (decisión del usuario, 5 dic: antes, en Mac, Chrome for
  Testing, que Facebook ve como «dispositivo desconocido»). En Mac la computadora es para el bot: la persona
  navega con Safari, no con Google Chrome (macOS juntaría su Chrome con el del bot).
- Arranque automático. Mac: LaunchAgents. Windows: Programador de tareas. Si un servicio muere, se vuelve a abrir.

Solo usa la biblioteca estándar: funciona aunque falten las dependencias del bot (por ejemplo, al desinstalar). Lo
único que importa del bot (`bot.config`, `bot.db`, `bot.perfil.vinculo`) se importa dentro de las funciones del modo
«todo», que siempre corren con el Python de la carpeta del bot.
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import platform
import plistlib
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import datetime, timedelta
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
ACCESO_PANEL = "Panel del bot de Facebook"  # «de Facebook»: el cliente puede tener también el bot de TikTok
ACCESO_SESION = "Iniciar sesión de Facebook del bot"

# Modos de instalación (decisión del usuario, 1 dic).
MODO_TODO = "todo"  # todo en esta computadora, sin VPS
MODO_PERFIL = "perfil"  # solo el navegador del perfil, con el panel en un VPS (lo de antes)
ARCHIVO_MODO = "modo.json"
SERVICIOS = ("agente", "despierto")  # modo «perfil»
# Modo «todo». Nombres distintos de los de TikTok (otro prefijo; su panel usa 8765, el nuestro 8766 y la puerta 8767).
SERVICIOS_SERVIDOR = ("web", "trabajar", "perfil", "tunel", "copia")
SERVICIOS_TODO = ("web", "trabajar", "perfil", "tunel", "agente", "despierto", "copia")
SERVICIOS_CON_PYTHON_BOT = ("web", "trabajar", "perfil", "tunel", "agente")  # `python -m bot <nombre>`
URL_PANEL_LOCAL = "http://127.0.0.1:8766"
ESPERA_PANEL_S = 300  # la primera vez «web» crea la base: puede tardar un poco
HORA_COPIA = (3, 30)  # copia diaria de bot.db a las 3:30 (hora de la computadora)
DIAS_COPIAS = 14
VAR_DATOS_SERVIDOR = "BOT_FB_DATOS"  # la de bot/config.py

Preguntar = Callable[[str], str]


def _sistema(sistema: str | None) -> str:
    return sistema or sys.platform


def _bot_importable(app: Path | None = None) -> None:
    """Este archivo se ejecuta como script (sys.path[0] = bot/agente): para importar `bot` hace falta su carpeta."""
    raiz = str(app or APP)
    if raiz not in sys.path:
        sys.path.insert(0, raiz)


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
    """Datos de la computadora: perfil de Chrome, agente.env (token), capturas, logs, diario y modo.json.
    La base del modo «todo» NO va aquí: va en la carpeta de datos del servidor (`carpeta_datos_servidor`)."""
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


def soporta_modo_todo(app: Path) -> bool:
    """¿La versión de `app` sabe trabajar con todo el bot en la computadora (sin VPS)? Trae el túnel (bot/tunel.py)
    y su instalador tiene la orden `copia` (la que usa el servicio «copia»). Las de antes, no: volver a ellas en modo
    «todo» dejaría el bot sin Página y sin copias."""
    try:
        texto = (app / "bot" / "agente" / "instalador.py").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    return (app / "bot" / "tunel.py").is_file() and re.search(r'choices=\[[^\]]*"copia"', texto) is not None


def app_instalada(datos: Path) -> Path:
    """La carpeta del programa a la que apunta el arranque automático (o esta, si aún no se instaló)."""
    actual = leer_versiones(datos).get("actual")
    return Path(actual) if actual and Path(actual).is_dir() else APP


# ---------------------------------------------------------------- modo de instalación


def leer_modo(datos: Path) -> dict[str, str]:
    """{"modo": "todo" | "perfil", "datos_servidor": ruta (solo en «todo»)}. Sin archivo: «perfil» (las
    instalaciones de antes de existir los modos eran todas así)."""
    try:
        valores = json.loads((datos / ARCHIVO_MODO).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        valores = {}
    if not isinstance(valores, dict):
        valores = {}
    modo = valores.get("modo") if valores.get("modo") in (MODO_TODO, MODO_PERFIL) else MODO_PERFIL
    resultado = {"modo": modo}
    servidor = valores.get("datos_servidor")
    if modo == MODO_TODO and isinstance(servidor, str) and servidor:
        resultado["datos_servidor"] = servidor
    return resultado


def guardar_modo(datos: Path, modo: str, datos_servidor: Path | None = None) -> None:
    if modo not in (MODO_TODO, MODO_PERFIL):
        raise ValueError(f"modo desconocido: {modo}")
    valores = {"modo": modo}
    if modo == MODO_TODO:
        if datos_servidor is None:
            raise ValueError("el modo «todo» necesita la carpeta de datos del servidor")
        valores["datos_servidor"] = str(datos_servidor)
    datos.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporal = datos / f"{ARCHIVO_MODO}.tmp"
    temporal.write_text(json.dumps(valores, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temporal, datos / ARCHIVO_MODO)


def modo_instalado(datos: Path) -> str:
    return leer_modo(datos)["modo"]


def carpeta_servidor(datos: Path) -> Path | None:
    """La carpeta de datos del servidor guardada al instalar en modo «todo» (None en el modo «perfil»)."""
    guardada = leer_modo(datos).get("datos_servidor")
    return Path(guardada) if guardada else None


def carpeta_datos_servidor() -> Path:
    """La carpeta de datos del servidor (base, leads, `.env`): la misma función que usa el bot (`bot.config`)."""
    _bot_importable()
    from bot import config

    return config.carpeta_datos(crear=True)


def servicios_del_modo(modo: str) -> tuple[str, ...]:
    return SERVICIOS_TODO if modo == MODO_TODO else SERVICIOS


def orden_de_parada(modo: str) -> list[str]:
    """Primero lo que usa el panel (trabajar, perfil, agente…) y el panel («web») el último."""
    return [n for n in servicios_del_modo(modo) if n != "web"] + (["web"] if modo == MODO_TODO else [])


# ---------------------------------------------------------------- qué arranca cada servicio


def orden_servicio(nombre: str, app: Path, sistema: str | None = None,
                   datos_servidor: Path | None = None) -> list[str]:
    """Programa y argumentos de cada servicio.
    - agente: el bucle de la computadora (`python -m bot agente`).
    - despierto: que la computadora no se duerma, aunque el agente se reinicie. En Mac, `caffeinate -i` (la pantalla
      sí se puede apagar); en Windows, este archivo con la orden `despierto` (SetThreadExecutionState).
    - web, trabajar, perfil, tunel (modo «todo»): `python -m bot <nombre>`. En Windows, sin ventana (pythonw).
    - copia (modo «todo»): este archivo con la orden `copia` (copia diaria de bot.db)."""
    win = _sistema(sistema) == "win32"
    if nombre in SERVICIOS_CON_PYTHON_BOT:
        return [str(python_venv(app, sin_consola=win, sistema=sistema)), "-m", "bot", nombre]
    if nombre == "despierto":
        if win:
            return [str(python_venv(app, sin_consola=True, sistema=sistema)),
                    str(app / "bot" / "agente" / "instalador.py"), "despierto"]
        return ["/usr/bin/caffeinate", "-i"]
    if nombre == "copia":
        orden = [str(python_venv(app, sin_consola=win, sistema=sistema)),
                 str(app / "bot" / "agente" / "instalador.py"), "copia"]
        return orden + (["--datos", str(datos_servidor)] if datos_servidor else [])
    raise ValueError(f"servicio desconocido: {nombre}")


def _carpeta_logs(nombre: str, logs: Path, datos_servidor: Path | None) -> Path:
    """Los servicios del servidor dejan su salida junto a los logs del bot (web.log, bot.log, perfil.log…)."""
    return datos_servidor / "logs" if datos_servidor and nombre in SERVICIOS_SERVIDOR else logs


# ---------------------------------------------------------------- Mac (launchd)


def ruta_plist(nombre: str) -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{PREFIJO_MAC}.{nombre}.plist"


def plist_mac(nombre: str, app: Path, logs: Path, datos_servidor: Path | None = None) -> bytes:
    logs = _carpeta_logs(nombre, logs, datos_servidor)
    entorno = {"PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
    if datos_servidor and nombre in SERVICIOS_SERVIDOR:
        entorno[VAR_DATOS_SERVIDOR] = str(datos_servidor)  # la misma base que preparó el instalador
    valores = {
        "Label": f"{PREFIJO_MAC}.{nombre}",
        "ProgramArguments": orden_servicio(nombre, app, "darwin", datos_servidor),
        "WorkingDirectory": str(app),
        "RunAtLoad": True,  # al iniciar sesión en la Mac
        "KeepAlive": True,  # si muere (o su vigilante lo cierra por estar colgado), se vuelve a abrir
        "ThrottleInterval": 30,
        "ProcessType": "Interactive",  # Chrome con ventana en la sesión del usuario; el panel, sin frenos
        "StandardOutPath": str(logs / f"{nombre}.salida.log"),
        "StandardErrorPath": str(logs / f"{nombre}.errores.log"),
        "EnvironmentVariables": entorno,
    }
    if nombre == "copia":  # una vez al día, no siempre vivo
        del valores["ThrottleInterval"]
        valores.update({"RunAtLoad": False, "KeepAlive": False, "ProcessType": "Background",
                        "StartCalendarInterval": {"Hour": HORA_COPIA[0], "Minute": HORA_COPIA[1]}})
    return plistlib.dumps(valores)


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


def registrar_mac(app: Path, logs: Path, nombres: tuple[str, ...] | list[str] = SERVICIOS,
                  datos_servidor: Path | None = None) -> list[Path]:
    rutas = []
    for nombre in nombres:
        ruta = ruta_plist(nombre)
        ruta.parent.mkdir(parents=True, exist_ok=True)
        _carpeta_logs(nombre, logs, datos_servidor).mkdir(parents=True, exist_ok=True)
        _launchctl("bootout", f"{_dominio_mac()}/{PREFIJO_MAC}.{nombre}")  # si ya estaba (otra carpeta), fuera
        ruta.write_bytes(plist_mac(nombre, app, logs, datos_servidor))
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


def _disparadores_windows(nombre: str, usuario: str) -> str:
    if nombre == "copia":  # una vez al día; si la computadora estaba apagada a esa hora, en cuanto se pueda
        hora = f"{HORA_COPIA[0]:02d}:{HORA_COPIA[1]:02d}:00"
        return f"""<CalendarTrigger>
      <Enabled>true</Enabled>
      <StartBoundary>2026-01-01T{hora}</StartBoundary>
      <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
    </CalendarTrigger>"""
    return f"""<LogonTrigger><Enabled>true</Enabled><UserId>{escape(usuario)}</UserId></LogonTrigger>
    <TimeTrigger>
      <Enabled>true</Enabled>
      <StartBoundary>2026-01-01T00:00:00</StartBoundary>
      <Repetition><Interval>PT1M</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>
    </TimeTrigger>"""


def xml_windows(nombre: str, app: Path, usuario: str | None = None, datos_servidor: Path | None = None) -> str:
    """Tarea al iniciar sesión DE ESTE USUARIO y, además, cada minuto: si el proceso sigue vivo no hace nada
    (IgnoreNew); si murió (o su vigilante lo cerró por estar colgado), lo vuelve a lanzar. La copia, una vez al día."""
    usuario = usuario if usuario is not None else usuario_windows()
    programa, *argumentos = orden_servicio(nombre, app, "win32", datos_servidor)
    limite = "PT1H" if nombre == "copia" else "PT0S"
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Bot Facebook perfil: {escape(nombre)}</Description></RegistrationInfo>
  <Triggers>
    {_disparadores_windows(nombre, usuario)}
  </Triggers>
  <Principals><Principal id="Usuario"><UserId>{escape(usuario)}</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>{limite}</ExecutionTimeLimit>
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


def registrar_windows(app: Path, datos: Path, nombres: tuple[str, ...] | list[str] = SERVICIOS,
                      datos_servidor: Path | None = None) -> list[Path]:
    rutas = []
    for nombre in nombres:
        tarea = f"{PREFIJO_WIN}-{nombre}"
        ruta = datos / f"tarea-{nombre}.xml"
        ruta.write_text(xml_windows(nombre, app, datos_servidor=datos_servidor), encoding="utf-16")
        _schtasks("/End", "/TN", tarea)
        _schtasks("/Create", "/F", "/TN", tarea, "/XML", str(ruta), comprobar=True)
        if nombre != "copia":  # la copia, a su hora
            _schtasks("/Run", "/TN", tarea, comprobar=True)
        rutas.append(ruta)
    return rutas


# ---------------------------------------------------------------- el panel local responde


Abrir = Callable[..., object]


def es_local(url: str) -> bool:
    """¿La dirección es esta computadora (127.0.0.1, localhost, ::1)? Ahí nunca se usa el proxy del sistema."""
    import ipaddress

    host = (urlsplit(url).hostname or "").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _abrir_local(url: str, timeout: float):  # pragma: no cover — red real (127.0.0.1)
    """Sin proxy: 127.0.0.1 es esta computadora, aunque el sistema tenga un proxy puesto."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=timeout)


def panel_responde(abrir: Abrir = _abrir_local) -> bool:
    """¿Responde nuestro panel en 127.0.0.1:8766? /salud tiene que decir {"ok": true}."""
    try:
        with abrir(f"{URL_PANEL_LOCAL}/salud", 5) as r:
            if getattr(r, "status", 200) != 200:
                return False
            datos = json.loads(r.read(65536) or b"{}")
    except (urllib.error.URLError, OSError, ValueError):
        return False
    return isinstance(datos, dict) and datos.get("ok") is True


def esperar_panel(espera: float = ESPERA_PANEL_S, pausa: float = 2, abrir: Abrir = _abrir_local) -> bool:
    limite = time.monotonic() + espera
    while True:
        if panel_responde(abrir):
            return True
        if time.monotonic() >= limite:
            return False
        time.sleep(pausa)


# ---------------------------------------------------------------- control de los servicios


def registrar(app: Path, datos: Path, sistema: str | None = None, nombres: list[str] | tuple[str, ...] | None = None,
              ) -> None:
    """Apunta el arranque automático a `app` y arranca los servicios del modo instalado (o solo `nombres`).
    En el modo «todo», primero «web»: se espera a que el panel responda antes de arrancar el resto (si no responde,
    ErrorTareas: quien llama decide, por ejemplo volver a la versión que había)."""
    sistema = _sistema(sistema)
    if sistema not in ("darwin", "win32"):
        raise ErrorTareas("Este sistema no tiene arranque automático: el bot de la computadora es para Mac o Windows.")
    modo = modo_instalado(datos)
    servidor = carpeta_servidor(datos) if modo == MODO_TODO else None
    nombres = list(nombres) if nombres is not None else list(servicios_del_modo(modo))
    grupos = [["web"], [n for n in nombres if n != "web"]] if "web" in nombres else [nombres]
    for grupo in grupos:
        if not grupo:
            continue
        if sistema == "darwin":
            registrar_mac(app, datos / "logs", grupo, servidor)
        else:
            registrar_windows(app, datos, grupo, servidor)
        if grupo == ["web"] and not esperar_panel():
            donde = (servidor or datos) / "logs"
            raise ErrorTareas(f"El panel del bot no arranca (no responde en {URL_PANEL_LOCAL}). "
                              f"Mira los registros en {donde} (web.errores.log y web.log).")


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
    if nombre == "tunel":
        cerrar_cloudflared(sistema)


def arrancar(nombre: str, sistema: str | None = None) -> None:
    sistema = _sistema(sistema)
    if sistema == "darwin":
        _bootstrap(_dominio_mac(), ruta_plist(nombre))
    elif sistema == "win32":
        _schtasks("/Change", "/TN", f"{PREFIJO_WIN}-{nombre}", "/ENABLE")
        _schtasks("/Run", "/TN", f"{PREFIJO_WIN}-{nombre}")


def quitar_servicios(sistema: str | None = None, nombres: list[str] | tuple[str, ...] = SERVICIOS) -> None:
    """Para los servicios y quita su arranque automático."""
    sistema = _sistema(sistema)
    for nombre in nombres:
        if sistema == "darwin":
            _launchctl("bootout", f"{_dominio_mac()}/{PREFIJO_MAC}.{nombre}")
            ruta_plist(nombre).unlink(missing_ok=True)
        elif sistema == "win32":
            _schtasks("/End", "/TN", f"{PREFIJO_WIN}-{nombre}")
            _schtasks("/Delete", "/TN", f"{PREFIJO_WIN}-{nombre}", "/F")
        if nombre == "tunel":
            cerrar_cloudflared(sistema)


# ---------------------------------------------------------------- cloudflared (el túnel de la Página)


URL_CLOUDFLARED = "https://github.com/cloudflare/cloudflared/releases/latest/download/"
TAMANO_MAXIMO_CLOUDFLARED = 200 * 1024 * 1024
# Primeros bytes de un programa de verdad: Mach-O (64 bits, 32 bits o universal) y Windows (MZ).
MAGIA_MAC = (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xfe\xed\xfa\xcf", b"\xfe\xed\xfa\xce")
MAGIA_WINDOWS = (b"MZ",)
AVISO_SIN_CLOUDFLARED = ("la Página no recibirá comentarios hasta que haya internet; ACTUALIZAR lo vuelve a "
                         "intentar. El perfil no lo necesita.")


# La firma de cloudflared (revisión independiente, D7): sin ella no se instala.
# Mac: el equipo de Apple (Team ID) de «Developer ID Application: Cloudflare Inc.», con el que Cloudflare firma y
# notariza los binarios darwin de github.com/cloudflare/cloudflared. Sale de `codesign -dv` sobre un cloudflared
# oficial (línea TeamIdentifier=…; comprobado el 1 dic 2026 con cloudflared-darwin-arm64 de releases/latest). Si
# Cloudflare cambiara de equipo, aquí es donde se cambia.
EQUIPO_CLOUDFLARE_MAC = "68WVV388M8"
# Windows: Authenticode válido y el certificado a nombre de la empresa (campo O= del sujeto).
RE_SUJETO_CLOUDFLARE = re.compile(r'(?:^|,\s*)O="?Cloudflare,? Inc\.?"?\s*(?:,|$)')
VAR_RUTA_FIRMA = "BOT_FB_FIRMA_RUTA"  # la ruta va a PowerShell por el entorno, nunca pegada en la orden
ORDEN_FIRMA_WINDOWS = (f"$f = Get-AuthenticodeSignature -LiteralPath $env:{VAR_RUTA_FIRMA}; $f.Status.ToString(); "
                       "if ($f.SignerCertificate) { $f.SignerCertificate.Subject }")


class ErrorCloudflared(RuntimeError):
    pass


_ejecutar_firma = subprocess.run  # los tests lo cambian por un codesign / PowerShell falso


def verificar_firma(programa: Path, sistema: str | None = None, ejecutar: Callable | None = None) -> None:
    """Comprueba que `programa` lo firmó Cloudflare. Si no se puede comprobar, ErrorCloudflared (no se instala)."""
    sistema = _sistema(sistema)
    ejecutar = ejecutar or _ejecutar_firma
    no_es = ErrorCloudflared("La firma de lo descargado no es la de Cloudflare: no se instala cloudflared.")
    try:
        if sistema == "darwin":
            r = ejecutar(["codesign", "--verify", "--strict", str(programa)], capture_output=True, text=True,
                         timeout=120)
            if r.returncode != 0:
                raise no_es
            r = ejecutar(["codesign", "-dv", "--verbose=2", str(programa)], capture_output=True, text=True,
                         timeout=120)
            equipo = re.search(r"^TeamIdentifier=(\S+)\s*$", f"{r.stdout or ''}\n{r.stderr or ''}", re.MULTILINE)
            if r.returncode != 0 or not equipo or equipo.group(1) != EQUIPO_CLOUDFLARE_MAC:
                raise no_es
        elif sistema == "win32":
            r = ejecutar(["powershell", "-NoProfile", "-NonInteractive", "-Command", ORDEN_FIRMA_WINDOWS],
                         capture_output=True, text=True, timeout=120,
                         env={**os.environ, VAR_RUTA_FIRMA: str(programa)}, **sin_ventana())
            lineas = [x.strip() for x in (r.stdout or "").splitlines() if x.strip()]
            if (r.returncode != 0 or len(lineas) < 2 or lineas[0] != "Valid"
                    or not RE_SUJETO_CLOUDFLARE.search(lineas[1])):
                raise no_es
        else:
            raise ErrorCloudflared("cloudflared solo se instala en Mac o Windows.")
    except (OSError, subprocess.SubprocessError) as e:
        raise ErrorCloudflared("No se pudo comprobar la firma de cloudflared: no se instala.") from e


def archivo_cloudflared(sistema: str | None = None, maquina: str | None = None) -> str:
    """El archivo de las releases oficiales de cloudflare/cloudflared para esta computadora."""
    sistema = _sistema(sistema)
    if sistema == "win32":
        return "cloudflared-windows-amd64.exe"  # en Windows ARM también funciona (emulación)
    if sistema == "darwin":
        maquina = (maquina or platform.machine()).lower()
        return "cloudflared-darwin-arm64.tgz" if maquina in ("arm64", "aarch64") else "cloudflared-darwin-amd64.tgz"
    raise ErrorCloudflared("cloudflared solo se instala en Mac o Windows.")


def ruta_cloudflared(datos_servidor: Path, sistema: str | None = None) -> Path:
    """Donde lo busca `python -m bot tunel`: `<datos del servidor>/bin/cloudflared(.exe)`."""
    return datos_servidor / "bin" / ("cloudflared.exe" if _sistema(sistema) == "win32" else "cloudflared")


Bajar = Callable[[str, Path], None]


def _bajar(url: str, destino: Path, maximo: int = TAMANO_MAXIMO_CLOUDFLARED) -> None:  # pragma: no cover — red real
    """Descarga por HTTPS (GitHub redirige a su almacén, también HTTPS)."""
    if not url.startswith("https://"):
        raise ErrorCloudflared("Solo se descarga por HTTPS.")
    peticion = urllib.request.Request(url, headers={"User-Agent": f"bot-facebook-instalador/{version_app()}"})
    total = 0
    try:
        with urllib.request.urlopen(peticion, timeout=60) as r:
            if not r.geturl().startswith("https://"):
                raise ErrorCloudflared("La descarga de cloudflared no fue por HTTPS.")
            with open(destino, "wb") as f:
                while bloque := r.read(1024 * 1024):
                    total += len(bloque)
                    if total > maximo:
                        raise ErrorCloudflared("La descarga de cloudflared es demasiado grande.")
                    f.write(bloque)
    except (urllib.error.URLError, OSError) as e:
        raise ErrorCloudflared("No se pudo descargar cloudflared (¿hay internet?).") from e


def _sacar_de_tgz(tgz: Path, destino: Path) -> None:
    """Saca solo el archivo «cloudflared» (un archivo normal, sin rutas raras) del .tgz."""
    try:
        with tarfile.open(tgz, "r:gz") as tar:
            for miembro in tar.getmembers():
                if miembro.isfile() and Path(miembro.name).name == "cloudflared" and ".." not in Path(miembro.name).parts:
                    if miembro.size > TAMANO_MAXIMO_CLOUDFLARED:
                        raise ErrorCloudflared("cloudflared es demasiado grande.")
                    origen = tar.extractfile(miembro)
                    with origen, open(destino, "wb") as f:
                        shutil.copyfileobj(origen, f)
                    return
    except (tarfile.TarError, OSError, EOFError) as e:
        raise ErrorCloudflared("El archivo descargado de cloudflared está dañado.") from e
    raise ErrorCloudflared("El archivo descargado no trae cloudflared.")


def instalar_cloudflared(datos_servidor: Path, sistema: str | None = None, bajar: Bajar = _bajar,
                         maquina: str | None = None) -> Path:
    """Descarga cloudflared a un temporal y, solo si es un programa de verdad y lo firmó Cloudflare, lo mueve a
    `<datos>/bin/`."""
    sistema = _sistema(sistema)
    archivo = archivo_cloudflared(sistema, maquina)
    final = ruta_cloudflared(datos_servidor, sistema)
    final.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=final.parent, prefix=".bajando-") as temporal:
        bajado = Path(temporal) / archivo
        bajar(URL_CLOUDFLARED + archivo, bajado)
        programa = Path(temporal) / final.name
        if archivo.endswith(".tgz"):
            _sacar_de_tgz(bajado, programa)
        else:
            bajado.replace(programa)
        with open(programa, "rb") as f:
            cabeza = f.read(4)
        magia = MAGIA_WINDOWS if sistema == "win32" else MAGIA_MAC
        if not any(cabeza.startswith(m) for m in magia):
            raise ErrorCloudflared("Lo descargado no es el programa cloudflared.")
        programa.chmod(0o755)
        verificar_firma(programa, sistema)
        os.replace(programa, final)
    return final


def asegurar_cloudflared(datos_servidor: Path, sistema: str | None = None, bajar: Bajar = _bajar) -> bool:
    """Si falta, lo baja. Si no se puede, avisa y sigue: el perfil no lo necesita."""
    if ruta_cloudflared(datos_servidor, sistema).is_file():
        return True
    try:
        instalar_cloudflared(datos_servidor, sistema, bajar)
    except (ErrorCloudflared, OSError) as e:
        print(f"    No se pudo instalar cloudflared: {e}")
        print(f"    Aviso: {AVISO_SIN_CLOUDFLARED}")
        return False
    print("    cloudflared instalado.")
    return True


def cerrar_cloudflared(sistema: str | None = None) -> None:
    """Cierra el cloudflared del bot (el de `<datos del servidor>/bin/`), por si siguiera vivo al parar «tunel».
    Ningún otro cloudflared (el del bot de TikTok, por ejemplo) se toca."""
    if os.environ.get(VAR_CARPETA_DATOS):  # pruebas: nunca se cierra nada de verdad
        return
    servidor = carpeta_servidor(carpeta_datos(sistema=sistema))
    if servidor is None:
        return
    programa = ruta_cloudflared(servidor, sistema)
    if _sistema(sistema) == "win32":  # pragma: no cover — Windows real
        filtro = str(programa).replace("'", "''")
        orden = ("Get-CimInstance Win32_Process -Filter \"Name='cloudflared.exe'\" | "
                 f"Where-Object {{ $_.ExecutablePath -eq '{filtro}' }} | "
                 "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }")
        subprocess.run(["powershell", "-NoProfile", "-Command", orden], check=False, capture_output=True,
                       **sin_ventana())
    else:  # pragma: no cover — Mac real
        subprocess.run(["pkill", "-f", "--", str(programa)], check=False, capture_output=True)


# ---------------------------------------------------------------- copia diaria de la base (modo «todo»)


def copia_seguridad(datos_servidor: Path, copias: Path | None = None, dias: int = DIAS_COPIAS,
                    ahora: datetime | None = None, etiqueta: str = "") -> Path:
    """Como despliegue/copia-seguridad.sh del VPS: copia de bot.db con la API de copia de SQLite (segura aunque el bot
    esté escribiendo: la base va en WAL; nunca se copia el archivo a pelo), comprobada con integrity_check y
    comprimida. Guarda también la última copia del `.env` (permisos 600) y borra las copias de más de `dias` días."""
    base = datos_servidor / "bot.db"
    if not base.is_file():
        raise FileNotFoundError(f"No existe la base: {base}")
    copias = copias or datos_servidor / "copias"
    copias.mkdir(mode=0o700, parents=True, exist_ok=True)
    ahora = ahora or datetime.now()
    nombre = f"bot-{ahora:%Y-%m-%d_%H%M%S}{etiqueta}.db"
    destino, comprimida = copias / f".{nombre}.tmp", copias / f"{nombre}.gz"
    temporal_gz = copias / f".{nombre}.gz.tmp"
    try:
        origen = sqlite3.connect(base, timeout=30)
        copia = sqlite3.connect(destino)
        try:
            origen.backup(copia)
            estado = copia.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            copia.close()
            origen.close()
        if estado != "ok":
            raise RuntimeError(f"La copia no pasa integrity_check: {estado}")
        with open(destino, "rb") as f, gzip.open(temporal_gz, "wb") as g:
            shutil.copyfileobj(f, g)
        os.replace(temporal_gz, comprimida)
        if sys.platform != "win32":
            comprimida.chmod(0o600)
    finally:  # nada a medias en copias/ que se pueda confundir con una copia buena
        for sobra in (destino, temporal_gz, Path(f"{destino}-journal")):
            sobra.unlink(missing_ok=True)
    env = datos_servidor / ".env"
    if env.is_file():
        ultimo = copias / "env.ultimo"
        shutil.copyfile(env, ultimo)
        if sys.platform != "win32":
            ultimo.chmod(0o600)
    limite = (ahora - timedelta(days=dias)).timestamp()
    for vieja in copias.glob("bot-*.db.gz"):
        try:
            if vieja.stat().st_mtime < limite:
                vieja.unlink()
        except OSError:
            pass
    return comprimida


def copia_programada(datos_servidor: Path | None = None) -> int:
    """La orden `copia` (servicio diario «copia»)."""
    servidor = datos_servidor or carpeta_servidor(carpeta_datos())
    if servidor is None:
        print("No hay carpeta de datos del servidor: esta computadora no está instalada en modo «todo».")
        return 1
    try:
        hecha = copia_seguridad(servidor)
    except (OSError, sqlite3.Error, RuntimeError) as e:
        print(f"{datetime.now():%Y-%m-%d %H:%M:%S} No se pudo hacer la copia: {e}", file=sys.stderr)
        return 1
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S} Copia hecha: {hecha}")
    return 0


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
    # El panel local (127.0.0.1) sin proxy, aunque el sistema tenga uno puesto.
    manejadores = [urllib.request.ProxyHandler({})] if es_local(url) else []
    try:
        with urllib.request.build_opener(*manejadores).open(peticion, timeout=20) as r:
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


def _codigo_local() -> str:
    """Modo «todo»: el código de un solo uso, creado sobre la base local con la misma función que el botón
    «Vincular» del panel. Nunca se imprime ni se guarda (en la base solo queda su resumen)."""
    _bot_importable()
    from datetime import UTC

    from bot import db
    from bot.perfil import vinculo

    conn = db.preparar()
    try:
        return vinculo.nuevo_codigo(conn, datetime.now(UTC))
    finally:
        conn.close()


def _token_local_vale(token: str) -> bool:
    """¿El panel local reconoce este token? (Si se borró la carpeta del servidor, ya no.)"""
    _bot_importable()
    from bot.perfil import vinculo

    return vinculo.token_valido(token)


def vincular_local(datos: Path, preguntar: Preguntar | None = None, enviar: Enviar = _post_json) -> str | None:
    """Modo «todo»: vincula el agente con el panel de esta misma computadora, sin pedir dirección ni código.
    Si ya estaba vinculada con él (y el token vale), no se rehace salvo que la persona lo pida."""
    ya = leer_vinculo(datos)
    if ya and ya[0] == URL_PANEL_LOCAL and _token_local_vale(ya[1]):
        print("    Esta computadora ya está vinculada con su panel.")
        if preguntar is None or not _respuesta_si(preguntar("    ¿Vincularla otra vez? (s/N) ")):
            return ya[0]
    try:
        url = vincular(URL_PANEL_LOCAL, _codigo_local(), datos, enviar)
    except ErrorVinculo as e:
        print(f"    {e}")
        return None
    print("    Vinculada con el panel de esta computadora.")
    return url


def _respuesta_si(texto: str | None) -> bool:
    return (texto or "").strip().lower() in ("s", "si", "sí", "y", "yes")


# ---------------------------------------------------------------- navegador


# 5 dic (decisión del usuario): en Mac el bot usa el Google Chrome normal, no Chrome for Testing. Facebook veía
# Chrome for Testing como «tipo de dispositivo desconocido» y bloqueaba el inicio de sesión. Se busca donde lo deja
# su instalador: /Applications o, si la cuenta no puede escribir ahí, ~/Applications.
NOMBRE_APP_CHROME_MAC = "Google Chrome.app"
BINARIO_CHROME_MAC = Path("Contents/MacOS/Google Chrome")
URL_CHROME_MAC = "https://dl.google.com/chrome/mac/universal/stable/GGRO/googlechrome.dmg"  # la de Google
TAMANO_MAXIMO_CHROME = 1024 * 1024 * 1024
# El equipo de Apple (Team ID) de Google LLC, con el que firma Google Chrome. Sale de `codesign -dv` sobre
# /Applications/Google Chrome.app (comprobado el 5 dic 2026). Sin esa firma no se instala.
EQUIPO_GOOGLE_MAC = "EQHXZ8M8AV"


AVISO_SAFARI_MAC = ("En esta computadora navega con Safari, no con Google Chrome: Google Chrome es del bot y macOS "
                    "mezclaría tus ventanas con las suyas.")


class ErrorChrome(RuntimeError):
    pass


def carpetas_apps_mac() -> list[Path]:
    return [Path("/Applications"), Path.home() / "Applications"]


def ruta_chrome(app: Path | None = None, sistema: str | None = None) -> Path | None:
    """El navegador del bot: Google Chrome instalado (Mac y Windows). None si falta."""
    sistema = _sistema(sistema)
    if sistema == "win32":
        candidatos = [Path(os.environ[v]) / "Google/Chrome/Application/chrome.exe"
                      for v in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA") if os.environ.get(v)]
    else:
        candidatos = [c / NOMBRE_APP_CHROME_MAC / BINARIO_CHROME_MAC for c in carpetas_apps_mac()]
    return next((c for c in candidatos if c.is_file()), None)


def firmado_por_google(app_chrome: Path, ejecutar: Callable | None = None) -> bool:
    """Mac: firma válida (toda la app, `--deep`) y del equipo de Google. Si no se puede comprobar, False.
    Sin `--strict`: con él, codesign rechaza el Google Chrome oficial del dmg de Google («resource fork, Finder
    information, or similar detritus not allowed» en sus Helpers; comprobado el 5 dic 2026). Sin él se sigue
    exigiendo que la firma y el sello de todos los archivos sean válidos."""
    ejecutar = ejecutar or _ejecutar_firma
    try:
        r = ejecutar(["codesign", "--verify", "--deep", str(app_chrome)], capture_output=True,
                     text=True, timeout=600)
        if r.returncode != 0:
            return False
        r = ejecutar(["codesign", "-dv", "--verbose=2", str(app_chrome)], capture_output=True, text=True,
                     timeout=120)
    except (OSError, subprocess.SubprocessError):
        return False
    equipo = re.search(r"^TeamIdentifier=(\S+)\s*$", f"{r.stdout or ''}\n{r.stderr or ''}", re.MULTILINE)
    return r.returncode == 0 and equipo is not None and equipo.group(1) == EQUIPO_GOOGLE_MAC


def _destino_chrome_mac() -> Path:
    """/Applications si se puede escribir ahí (cuenta de administrador); si no, ~/Applications."""
    sistema_apps, propias = carpetas_apps_mac()
    if os.access(sistema_apps, os.W_OK):
        return sistema_apps
    propias.mkdir(parents=True, exist_ok=True)
    return propias


def instalar_chrome_mac(bajar: Bajar | None = None, ejecutar: Callable | None = None) -> Path:
    """Baja Google Chrome de Google, comprueba que lo firmó Google y lo copia a Aplicaciones. Nunca borra ni pisa
    un Google Chrome que ya esté: si aparece uno mientras tanto, se usa ese. Devuelve la ruta del programa."""
    ejecutar = ejecutar or subprocess.run
    destino = _destino_chrome_mac()
    final = destino / NOMBRE_APP_CHROME_MAC
    with tempfile.TemporaryDirectory(prefix="bot-fb-chrome-") as temporal:
        dmg = Path(temporal) / "googlechrome.dmg"
        try:
            if bajar is None:
                _bajar(URL_CHROME_MAC, dmg, TAMANO_MAXIMO_CHROME)
            else:
                bajar(URL_CHROME_MAC, dmg)
        except (ErrorCloudflared, OSError) as e:  # _bajar habla de cloudflared: aquí, mensaje propio
            raise ErrorChrome("No se pudo descargar Google Chrome (¿hay internet?).") from e
        montaje = Path(temporal) / "volumen"
        r = ejecutar(["hdiutil", "attach", "-nobrowse", "-readonly", "-noautoopen",
                      "-mountpoint", str(montaje), str(dmg)], capture_output=True, text=True, check=False)
        if r.returncode != 0:
            raise ErrorChrome("El archivo descargado de Google Chrome está dañado.")
        try:
            origen = montaje / NOMBRE_APP_CHROME_MAC
            if not origen.is_dir() or not firmado_por_google(origen):
                raise ErrorChrome("Lo descargado no es Google Chrome firmado por Google: no se instala.")
            if final.exists():
                return final / BINARIO_CHROME_MAC
            a_medias = destino / f".{NOMBRE_APP_CHROME_MAC}.bot-fb-{os.getpid()}"
            r = ejecutar(["ditto", str(origen), str(a_medias)], capture_output=True, text=True, check=False)
            if r.returncode != 0:
                shutil.rmtree(a_medias, ignore_errors=True)
                raise ErrorChrome(f"No se pudo copiar Google Chrome a {destino}.")
            if not firmado_por_google(a_medias):  # la copia, tal como queda en el disco
                shutil.rmtree(a_medias, ignore_errors=True)
                raise ErrorChrome("La copia de Google Chrome no tiene la firma de Google: no se instala.")
            if final.exists():  # alguien lo instaló mientras tanto: se queda el suyo
                shutil.rmtree(a_medias, ignore_errors=True)
            else:
                os.rename(a_medias, final)
        finally:
            ejecutar(["hdiutil", "detach", "-quiet", "-force", str(montaje)], capture_output=True, text=True,
                     check=False)
    programa = final / BINARIO_CHROME_MAC
    if not programa.is_file():
        raise ErrorChrome("Google Chrome no quedó bien instalado.")
    return programa


def instalar_chrome(app: Path = APP, sistema: str | None = None) -> None:
    """Google Chrome. Mac: descarga de Google con la firma comprobada. Windows: el instalador de Playwright (puede
    pedir permisos de administrador)."""
    if _sistema(sistema) == "darwin":
        instalar_chrome_mac()
        return
    subprocess.run([str(python_venv(app, sistema=sistema)), "-m", "patchright", "install", "chrome"], check=True)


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
        if sys.platform == "win32":
            # En Windows `terminate()` es TerminateProcess: mata a Chrome de golpe y la sesión recién iniciada puede
            # perderse sin guardar. `taskkill` sin /F es como pulsar la X: Chrome guarda las cookies y sale.
            subprocess.run(["taskkill", "/PID", str(proc.pid)], capture_output=True, check=False, **sin_ventana())
        else:
            proc.terminate()  # cierre normal: Chrome guarda las cookies antes de salir
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()


def _pid_vivo(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class _ChromeAparte:
    """Chrome abierto por macOS (no es hijo nuestro): lo mínimo de Popen que usa `_cerrar_con_cuidado`."""

    def __init__(self, pid: int):
        self.pid = pid

    def poll(self) -> int | None:
        return None if _pid_vivo(self.pid) else 0

    def terminate(self) -> None:
        import signal

        os.kill(self.pid, signal.SIGTERM)

    def kill(self) -> None:
        import signal

        os.kill(self.pid, signal.SIGKILL)

    def wait(self, timeout: float | None = None) -> int:
        limite = time.monotonic() + (timeout if timeout is not None else 10**9)
        while self.poll() is None:
            if time.monotonic() >= limite:
                raise subprocess.TimeoutExpired("chrome", timeout or 0)
            time.sleep(0.5)
        return 0


def _abrir_chrome(chrome: Path, perfil: Path, espera_pid_s: float = 30):
    """En Mac, por macOS (`open -n -a`): así el «responsable» del proceso es Chrome y no la Terminal, y macOS le
    pide a Chrome el permiso de Bluetooth. Sin él, el QR de Facebook (passkey del celular, que conecta por
    Bluetooth) salía pero el celular nunca conectaba (5 dic). El pid se lee del `SingletonLock` del perfil."""
    # Windows: un Chrome corriente, sin las banderas del llavero de Mac (Facebook no dejaba entrar con el QR).
    orden = [f"--user-data-dir={perfil}", *(["--no-first-run", "--no-default-browser-check"] if sys.platform == "win32"
                                            else ARGS_PERFIL), URL_FACEBOOK]
    app = next((p for p in chrome.parents if p.suffix == ".app"), None)
    if sys.platform != "darwin" or app is None:
        return subprocess.Popen([str(chrome), *orden], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    r = subprocess.run(["open", "-n", "-a", str(app), "--args", *orden], capture_output=True, text=True, check=False)
    if r.returncode != 0:
        raise RuntimeError(f"macOS no pudo abrir el navegador del bot: {(r.stderr or '').strip()}")
    limite = time.monotonic() + espera_pid_s
    while time.monotonic() < limite:
        try:
            pid = int(os.readlink(perfil / "SingletonLock").rsplit("-", 1)[1])
            if _pid_vivo(pid):
                return _ChromeAparte(pid)
        except (OSError, ValueError, IndexError):
            pass
        time.sleep(0.2)
    raise RuntimeError("El navegador del bot no llegó a abrirse. Vuelve a intentarlo.")


# Proceso principal de Google Chrome (no los Helpers ni Chrome for Testing). Igual que en sesion.py, aquí sin
# importar el bot (este archivo solo usa la biblioteca estándar).
_RE_CHROME_PRINCIPAL = re.compile(r"Google Chrome\.app/Contents/MacOS/Google Chrome(?:\s|$)")


def _otro_chrome_abierto(perfil: Path) -> bool:
    """Mac: ¿hay un Google Chrome abierto que no es el del perfil del bot? Entonces macOS activa ese y la ventana
    de Facebook queda detrás. Nunca se cierra el Chrome de la persona."""
    try:
        r = subprocess.run(["ps", "-axww", "-o", "pid=,command="], capture_output=True, text=True, check=False)
    except OSError:
        return False
    propio = f"--user-data-dir={perfil}"
    return any(_RE_CHROME_PRINCIPAL.search(x) and propio not in x for x in (r.stdout or "").splitlines())


def _traer_chrome_al_frente(intentos: int = 3, pausa_s: float = 1) -> None:
    """Mac: `open -n -a` no trae la ventana al frente; `activate` por bundle id sí (5 dic). Con reintentos."""
    for _ in range(intentos):
        time.sleep(pausa_s)
        subprocess.run(["osascript", "-e", 'tell application id "com.google.Chrome" to activate'],
                       capture_output=True, check=False)


def iniciar_sesion(datos: Path | None = None, preguntar: Preguntar = input) -> int:
    """Abre un Chrome normal (sin Playwright) con el perfil del bot para entrar en Facebook a mano: contraseña,
    código de verificación, «Confiar en este navegador» y PIN de los chats. Mientras tanto, el agente se para."""
    datos = datos or carpeta_datos(crear=True)
    chrome = ruta_chrome(app_instalada(datos))
    if chrome is None and _sistema(None) == "darwin" and _comprobar_navegador(app_instalada(datos), "darwin"):
        chrome = ruta_chrome(app_instalada(datos))  # 5 dic: faltaba Google Chrome (actualizado desde el panel)
    if chrome is None:
        print("No encuentro el navegador del bot. Abre otra vez INSTALAR.")
        return 1
    perfil = datos / "perfil"
    perfil.mkdir(parents=True, exist_ok=True)
    instalado = servicio_instalado("agente")
    if instalado:
        if _sistema(None) == "win32":
            # CONTRATOS §16: solo terminarla, no desactivarla. Si la persona cierra esta ventana negra, Windows mata
            # Python sin pasar por el `finally` y la tarea quedaba desactivada para siempre. El agente que relanza el
            # disparador de cada minuto ve sesion_chrome.pid y no abre su Chrome mientras esta ventana siga abierta.
            _schtasks("/End", "/TN", f"{PREFIJO_WIN}-agente")
        else:
            parar("agente")
        cerrar_chrome_del_bot(perfil)
        time.sleep(2)  # que Chrome suelte el perfil
    pid = datos / "sesion_chrome.pid"
    try:
        proc = _abrir_chrome(chrome, perfil)
    except RuntimeError as e:
        print(str(e))
        if instalado:
            arrancar("agente")
        return 1
    try:
        pid.write_text(str(proc.pid), encoding="utf-8")
        if isinstance(proc, _ChromeAparte):  # Mac: abierto por macOS, no sale delante solo (5 dic)
            if _otro_chrome_abierto(perfil):
                print("Tienes otro Google Chrome abierto: ciérralo (Cmd+Q) para que la ventana de Facebook salga delante.")
            _traer_chrome_al_frente()
        print("Se ha abierto Chrome con el perfil del bot.")
        print("1. Entra en Facebook con la cuenta del perfil. Resuelve tú los códigos y verificaciones.")
        print("   Mejor con correo y contraseña que con el código QR. Si usas el QR: Bluetooth encendido en los")
        print("   dos y, si la Mac pregunta si «Google Chrome» puede usar Bluetooth, pulsa «Permitir».")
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


def abrir_panel_en_navegador() -> None:  # pragma: no cover — abre el navegador de verdad
    import webbrowser

    try:
        webbrowser.open(URL_PANEL_LOCAL)
    except Exception:  # noqa: BLE001 — si no se puede, la persona usa el acceso directo
        print(f"No se pudo abrir el navegador. Abre {URL_PANEL_LOCAL} o el acceso directo del Escritorio.")


# ---------------------------------------------------------------- instalar


AVISO_ENERGIA_MAC = """Para que el bot no se pare tras un apagón o un reinicio:
  - Ajustes del Sistema → Usuarios y grupos → «Iniciar sesión automáticamente» con este usuario.
  - En una Mac de escritorio: Ajustes del Sistema → Energía → «Arrancar automáticamente tras un corte de luz».
  - En una portátil: déjala enchufada y con la tapa abierta."""
AVISO_ENERGIA_WINDOWS = """Para que el bot no se pare tras un apagón o un reinicio:
  - Que Windows entre solo en este usuario al encenderse (o que alguien entre después de cada reinicio).
  - En una portátil: déjala enchufada y con la tapa abierta."""


def elegir_modo(preguntar: Preguntar = input, intentos: int = 3) -> str:
    print("¿Cómo quieres instalar el bot?")
    print("  1) Todo en esta computadora (sin VPS): panel, Página y perfil. Recomendado.")
    print("  2) Solo el navegador del perfil, conectado a un panel en un VPS.")
    for _ in range(intentos):
        respuesta = (preguntar("Escribe 1 o 2 y pulsa Enter (si no escribes nada, 1): ") or "").strip()
        if respuesta in ("", "1"):
            return MODO_TODO
        if respuesta == "2":
            return MODO_PERFIL
        print("    Escribe solo 1 o 2.")
    print("    Sigo con la 1: todo en esta computadora.")
    return MODO_TODO


def instalar(preguntar: Preguntar = input, enviar: Enviar = _post_json, sistema: str | None = None,
             bajar: Bajar = _bajar) -> int:
    sistema = _sistema(sistema)
    if sistema not in ("darwin", "win32"):
        print("El bot se instala en una Mac o en un Windows.")
        return 1
    if elegir_modo(preguntar) == MODO_TODO:
        return _instalar_todo(preguntar, enviar, sistema, bajar)
    return _instalar_perfil(preguntar, enviar, sistema)


def _comprobar_navegador(app: Path, sistema: str) -> bool:
    if ruta_chrome(app, sistema) is not None:
        return True
    print("    No está instalado: instalándolo (unos minutos)…")
    try:
        instalar_chrome(app, sistema)
    except (subprocess.CalledProcessError, OSError, ErrorChrome) as e:
        if sistema == "darwin":
            print("\nNo se pudo instalar Google Chrome, el navegador del bot.")
            if isinstance(e, ErrorChrome):
                print(str(e))
            print("Comprueba la conexión a internet y vuelve a abrir INSTALAR. O instálalo a mano desde "
                  "https://www.google.com/chrome/ y vuelve a abrir INSTALAR.")
        else:
            print("\nNo se pudo instalar Google Chrome (en Windows a veces pide permisos de administrador).")
            print("Instálalo a mano desde https://www.google.com/chrome/ y vuelve a abrir INSTALAR.")
        return False
    return True


def _error_arranque(e: Exception) -> int:
    print(f"\n{e}")
    print("Prueba a cerrar sesión en la computadora, volver a entrar y abrir de nuevo INSTALAR. "
          "Si sigue igual, manda una captura de esta ventana al soporte.")
    return 1


def _instalar_perfil(preguntar: Preguntar, enviar: Enviar, sistema: str) -> int:
    """Modo «perfil» (lo de antes): solo el navegador del perfil, vinculado a un panel en un VPS."""
    app = APP
    print("1/6 Preparando la carpeta de datos…")
    datos = carpeta_datos(crear=True, sistema=sistema)
    anterior = leer_versiones(datos).get("actual")
    previo = modo_instalado(datos)
    print("2/6 Comprobando el navegador del bot…")
    if not _comprobar_navegador(app, sistema):
        return 1
    print("3/6 Vinculando esta computadora con el panel…")
    if leer_vinculo(datos) and leer_vinculo(datos)[0] == URL_PANEL_LOCAL:
        borrar_vinculo(datos)  # venía del modo «todo»: ese panel local ya no se usa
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
    if previo == MODO_TODO:  # antes estaba todo aquí: el panel local y los suyos, fuera (sus datos se quedan)
        quitar_servicios(sistema, [n for n in orden_de_parada(MODO_TODO) if n not in SERVICIOS])
    guardar_modo(datos, MODO_PERFIL)
    try:
        registrar(app, datos, sistema)
    except (ErrorTareas, subprocess.CalledProcessError, OSError) as e:
        return _error_arranque(e)
    guardar_versiones(datos, app, Path(anterior) if anterior else None)
    print("\nListo. El bot del perfil ya trabaja en esta computadora y arranca solo al encenderla.")
    print(f"En el panel ({url}) verás «Computadora conectada» en un minuto.")
    print("No cierres la ventana de Chrome del bot. Mirarla no molesta; no escribas ni hagas clic dentro.")
    if sistema == "darwin":
        print(AVISO_SAFARI_MAC)
    print(AVISO_ENERGIA_MAC if sistema == "darwin" else AVISO_ENERGIA_WINDOWS)
    return 0


def _instalar_todo(preguntar: Preguntar, enviar: Enviar, sistema: str, bajar: Bajar) -> int:
    """Modo «todo» (decisión del usuario, 1 dic): panel, Página y perfil en esta computadora, sin VPS."""
    app = APP
    print("1/8 Preparando las carpetas de datos…")
    datos = carpeta_datos(crear=True, sistema=sistema)
    anterior = leer_versiones(datos).get("actual")
    servidor = carpeta_datos_servidor()
    guardar_modo(datos, MODO_TODO, servidor)
    print(f"    Base del bot, leads y ajustes: {servidor}")
    if sistema == "win32" and os.environ.get(VAR_DATOS_SERVIDOR):
        print(f"    Aviso: {VAR_DATOS_SERVIDOR} está puesta. En Windows los servicios solo la ven si es una variable "
              "de entorno del usuario (no solo de esta ventana).")
    print("2/8 Comprobando el navegador del bot…")
    if not _comprobar_navegador(app, sistema):
        return 1
    print("3/8 Descargando cloudflared (para que Facebook avise de los comentarios de la Página)…")
    asegurar_cloudflared(servidor, sistema, bajar)
    print(f"4/8 Arrancando el panel en {URL_PANEL_LOCAL} …")
    try:
        registrar(app, datos, sistema, ["web"])
    except (ErrorTareas, subprocess.CalledProcessError, OSError) as e:
        return _error_arranque(e)
    print("5/8 Vinculando el navegador del perfil con el panel…")
    if vincular_local(datos, preguntar, enviar) is None:
        print("\nNo se pudo vincular el navegador del perfil con el panel. Vuelve a abrir INSTALAR. "
              "Si sigue igual, manda una captura de esta ventana al soporte.")
        return 1
    print("6/8 Creando los accesos directos en el Escritorio…")
    accesos_directos(app, URL_PANEL_LOCAL, sistema)
    # 11 dic: el arranque automático va ANTES de entrar en Facebook. Antes iba después, y si la persona cerraba el
    # instalador en ese paso (o el Chrome de inicio de sesión no se cerraba), solo quedaba el panel: sin Página, sin
    # perfil y sin agente, y nadie detectaba la cuenta. `iniciar_sesion` ya para el agente y lo vuelve a arrancar.
    print("7/8 Registrando el arranque automático de todo el bot…")
    if anterior:
        # Reinstalación: lo de la versión de antes se para justo ahora, no antes (revisión independiente, D5). Si la
        # vinculación fallaba o la persona cerraba la ventana entre medias, el bot se quedaba parado (en Windows,
        # con las tareas desactivadas) y nadie lo volvía a arrancar.
        for nombre in orden_de_parada(MODO_TODO):
            if nombre != "web":
                parar(nombre, sistema)
    try:
        registrar(app, datos, sistema, [n for n in SERVICIOS_TODO if n != "web"])
    except (ErrorTareas, subprocess.CalledProcessError, OSError) as e:
        return _error_arranque(e)
    # Como «anterior», solo una versión a la que se pueda volver en modo «todo» (D4).
    volver = Path(anterior) if anterior and soporta_modo_todo(Path(anterior)) else None
    guardar_versiones(datos, app, volver)
    print("8/8 Entrar en Facebook con tu cuenta. Si quieres que el bot conteste como tu Página, cambia a la Página "
          "dentro de esa ventana antes de cerrarla…")
    if _respuesta_si(preguntar("    ¿Abrir ahora la ventana para entrar en Facebook? (S/n) ") or "s"):
        iniciar_sesion(datos, preguntar)
    else:
        print(f"    Más tarde: doble clic en «{ACCESO_SESION}» en el Escritorio.")
    print("\nListo. Todo el bot (panel, Página y perfil) trabaja en esta computadora y arranca solo al encenderla.")
    print(f"Abro el panel en el navegador: {URL_PANEL_LOCAL}")
    print(f"Más tarde: doble clic en «{ACCESO_PANEL}» en el Escritorio.")
    print("Lo primero en el panel: crea la contraseña del panel (la del Dueño). Guárdala bien.")
    print("Y ya: el bot lee los comentarios nuevos, manda el mensaje privado y contesta el comentario. Mientras esté "
          "el «modo de prueba» (Ajustes), solo escribe a los usuarios de prueba.")
    print("El panel solo se abre en esta computadora, no desde internet.")
    print("No apagues esta computadora: si se apaga o se queda sin internet, ni la Página ni el perfil contestan.")
    print("No cierres la ventana de Chrome del bot. Mirarla no molesta; no escribas ni hagas clic dentro.")
    if sistema == "darwin":
        print(AVISO_SAFARI_MAC)
    print(f"Cada noche se guarda una copia de la base en {servidor / 'copias'} (se guardan 14 días).")
    print(AVISO_ENERGIA_MAC if sistema == "darwin" else AVISO_ENERGIA_WINDOWS)
    abrir_panel_en_navegador()
    return 0


def mostrar(sistema: str | None = None) -> int:
    """Lo que registraría el instalador, sin tocar nada."""
    sistema = _sistema(sistema)
    datos = carpeta_datos(sistema=sistema)
    modo = modo_instalado(datos)
    servidor = carpeta_servidor(datos)
    print(f"Modo:              {'todo en esta computadora' if modo == MODO_TODO else 'solo el navegador del perfil'}")
    print(f"Carpeta del bot:   {APP}")
    print(f"Carpeta de datos:  {datos}")
    if servidor:
        print(f"Datos del panel:   {servidor}")
    for nombre in servicios_del_modo(modo):
        if sistema == "win32":
            print(f"\n--- Tarea {PREFIJO_WIN}-{nombre} ---\n{xml_windows(nombre, APP, datos_servidor=servidor)}")
        else:
            print(f"\n--- {ruta_plist(nombre)} ---\n{plist_mac(nombre, APP, datos / 'logs', servidor).decode()}")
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


def _se_puede_borrar(servidor: Path) -> bool:
    """Nunca la casa, la raíz ni una carpeta que no sea de este bot."""
    try:
        servidor = servidor.resolve()
    except OSError:
        return False
    return (servidor.is_dir() and servidor != Path.home().resolve() and len(servidor.parts) > 2
            and (servidor / "bot.db").exists())


def desinstalar(preguntar: Preguntar = input, sistema: str | None = None) -> int:
    sistema = _sistema(sistema)
    datos = carpeta_datos(sistema=sistema)
    modo = modo_instalado(datos)
    servidor = carpeta_servidor(datos)
    if modo == MODO_TODO:
        print("Esto desinstala el bot de Facebook de esta computadora: panel, Página y perfil.")
    else:
        print("Esto desinstala el bot del perfil de Facebook de esta computadora.")
    borrar_sesion = _respuesta_si(preguntar(
        "¿Borrar también la sesión de Facebook y los datos del bot en esta computadora "
        "(sesión, capturas y registros)? (s/N) "))
    borrar_servidor = False
    if modo == MODO_TODO and servidor is not None and servidor.is_dir():
        print(f"La base del bot, los leads, los ajustes y las copias están en: {servidor}")
        print("Si los borras, se pierden para siempre. Lo normal es dejarlos.")
        borrar_servidor = (preguntar("Para BORRARLOS escribe BORRAR. Para conservarlos, pulsa Enter: ") or "") \
            .strip().upper() == "BORRAR"
    print("1/4 Parando el bot y quitando el arranque automático…")
    quitar_servicios(sistema, orden_de_parada(modo))
    if sistema == "win32":  # la tarea de una vez que usa actualizar.py si Windows no deja salir del grupo del agente
        _schtasks("/Delete", "/TN", f"{PREFIJO_WIN}-actualizar", "/F")
    cerrar_chrome_del_bot(datos / "perfil", sistema)
    print("2/4 Quitando los accesos directos del Escritorio…")
    quitar_accesos_directos()
    print("3/4 Datos de esta computadora…")
    borrar_vinculo(datos)
    (datos / ARCHIVO_MODO).unlink(missing_ok=True)
    if modo == MODO_TODO:
        print("    El token de vinculación se ha borrado.")
    else:
        print("    El token de vinculación se ha borrado. Desvincula también la computadora en el panel.")
    if borrar_sesion and datos.is_dir():
        time.sleep(2)  # que Chrome suelte los archivos
        shutil.rmtree(datos, ignore_errors=True)
        print("    Sesión de Facebook, capturas y registros borrados.")
    else:
        print(f"    La sesión de Facebook se queda en: {datos}")
    if servidor is not None:
        if borrar_servidor and _se_puede_borrar(servidor):
            shutil.rmtree(servidor, ignore_errors=True)
            print("    Base del bot, leads, ajustes y copias borrados.")
        else:
            print(f"    La base del bot, los leads y los ajustes se quedan en: {servidor}")
    print("4/4 Quitando el programa…")
    raiz = borrar_programa(sistema)
    print(f"    Borrado: {raiz}" if raiz else "    No había programa en la carpeta segura.")
    if APP.parent != carpeta_programas(sistema):
        print(f"    Esta carpeta descargada se puede llevar a la papelera: {APP}")
    print("\nListo: el bot está desinstalado y ya no arranca solo.")
    return 0


# ---------------------------------------------------------------- orden principal


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="instalador.py", description="Instalador del bot de Facebook (computadora)")
    parser.add_argument("orden", choices=["instalar", "iniciar-sesion", "desinstalar", "despierto", "mostrar", "copia"])
    parser.add_argument("--datos", help="copia: carpeta de datos del servidor (la de bot.db)")
    args = parser.parse_args(argv)
    if args.orden == "instalar":
        return instalar()
    if args.orden == "iniciar-sesion":
        return iniciar_sesion()
    if args.orden == "desinstalar":
        return desinstalar()
    if args.orden == "despierto":
        return mantener_despierto()
    if args.orden == "copia":
        return copia_programada(Path(args.datos) if args.datos else None)
    return mostrar()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
