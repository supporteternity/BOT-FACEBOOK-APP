"""Actualizar y volver atrás en la computadora del cliente (DISENO-PERFIL.md §6.6). Adaptado del bot de TikTok.

Desde el panel (Soporte → Actualizar), el agente recibe el trabajo `actualizar` con la URL del zip y su SHA-256 y
llama a `lanzar_en_segundo_plano(url, sha256)`. Ese proceso aparte, que sobrevive a que se pare el agente:
1. descarga el zip del panel con el token de la computadora y comprueba el SHA-256;
2. lo descomprime en una carpeta NUEVA al lado de la actual y hace `uv sync`;
3. apunta el arranque automático a la carpeta nueva y arranca;
4. la carpeta anterior se queda. Para volver atrás: ACTUALIZAR `--restaurar`.

Si algo falla antes del paso 3, no se para nada y se borra la carpeta a medias. Si falla el paso 3, se vuelve a
apuntar el arranque a la carpeta que había.

Los servicios que se paran y se vuelven a apuntar son los del modo instalado (`instalador.leer_modo`):
- modo «perfil»: agente y despierto. En la computadora no hay base de datos.
- modo «todo» (sin VPS): web, trabajar, perfil, tunel, agente, despierto y copia. Antes de arrancar la versión nueva
  se hace una copia de bot.db (`copias/bot-…-antes-de-actualizar.db.gz`). La base se pone al día sola al arrancar
  «web» (y también «trabajar» y «perfil»: los tres llaman a `db.preparar`, y la migración va en una sola transacción
  BEGIN IMMEDIATE, así que da igual quién llegue primero). «web» arranca primero y se espera a que responda: si no
  responde, se vuelve a la versión que había. Si falta cloudflared, se vuelve a intentar bajarlo.
  Volver atrás a una versión con una base más vieja no es posible: esa versión no arranca («base más nueva») y se
  queda la que había. Tampoco a una versión de antes del modo «todo» (sin bot/tunel.py o sin la orden `copia`): se
  explica y no se toca nada; y una versión así no se guarda como «anterior». Los leads nunca se tocan.

A mano (soporte, zip por AnyDesk), como en TikTok: ACTUALIZAR desde la carpeta de la versión nueva
(`actualizar.py cambiar`).

Solo usa la biblioteca estándar.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import importlib.util
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Self
from urllib.parse import urljoin, urlsplit


def _hermano(nombre: str):
    """Carga `bot/agente/<nombre>.py` por su ruta: funciona aunque `bot.agente` no se pueda importar entero."""
    clave = f"bot.agente.{nombre}"
    if clave in sys.modules:
        return sys.modules[clave]
    spec = importlib.util.spec_from_file_location(clave, Path(__file__).with_name(f"{nombre}.py"))
    modulo = importlib.util.module_from_spec(spec)
    sys.modules[clave] = modulo
    spec.loader.exec_module(modulo)
    return modulo


instalador = _hermano("instalador")

PREFIJO_CARPETA = "BOT-FACEBOOK-APP-"
TAMANO_MAXIMO_ZIP = 300 * 1024 * 1024
TAMANO_MAXIMO_DESCOMPRIMIDO = 1024 * 1024 * 1024
ARCHIVOS_MAXIMOS = 20000
CANDADO_CADUCA_S = 3600
UV_SYNC_MAXIMO_S = 1800


class ErrorActualizacion(RuntimeError):
    pass


# ---------------------------------------------------------------- descarga con SHA-256


class _SinRedirecciones(urllib.request.HTTPRedirectHandler):
    """Una redirección llevaría el token a otra dirección: se rechaza."""

    def redirect_request(self, *args, **kwargs):
        return None


def _manejadores(url: str) -> list:
    """Sin redirecciones; y si el panel es esta computadora (modo «todo»), sin el proxy del sistema: la petición
    lleva el token y 127.0.0.1 no tiene que pasar por ningún proxy."""
    if instalador.es_local(url):
        return [_SinRedirecciones, urllib.request.ProxyHandler({})]
    return [_SinRedirecciones]


def _abrir(peticion: urllib.request.Request, timeout: float):
    return urllib.request.build_opener(*_manejadores(peticion.full_url)).open(peticion, timeout=timeout)


Abrir = Callable[[urllib.request.Request, float], object]


def url_del_zip(url: str, panel: str) -> str:
    """La URL del zip, absoluta y en el MISMO panel con el que está vinculada la computadora (lleva el token)."""
    completa = urljoin(panel.rstrip("/") + "/", url or "")
    a, b = urlsplit(completa), urlsplit(panel)
    if (a.scheme, a.netloc.lower()) != (b.scheme, b.netloc.lower()) or not url:
        raise ErrorActualizacion("La actualización no viene del panel con el que está vinculada esta computadora.")
    return completa


def normalizar_sha256(texto: str) -> str:
    sha = (texto or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise ErrorActualizacion("El SHA-256 de la actualización no tiene buen formato.")
    return sha


def descargar(url: str, sha256: str, destino: Path, token: str, abrir: Abrir = _abrir,
              maximo: int = TAMANO_MAXIMO_ZIP) -> Path:
    """Descarga a `destino` comprobando el SHA-256 mientras baja. Si no coincide, borra lo descargado."""
    sha256 = normalizar_sha256(sha256)
    destino.parent.mkdir(parents=True, exist_ok=True)
    peticion = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}",
                                                    "User-Agent": f"bot-facebook-agente/{instalador.version_app()}"})
    resumen = hashlib.sha256()
    total = 0
    parcial = destino.with_name(destino.name + ".parcial")
    try:
        with abrir(peticion, 60) as respuesta:
            if getattr(respuesta, "status", 200) != 200:
                raise ErrorActualizacion(f"El panel respondió con el código {respuesta.status} al descargar.")
            with open(parcial, "wb") as f:
                while bloque := respuesta.read(1024 * 1024):
                    total += len(bloque)
                    if total > maximo:
                        raise ErrorActualizacion("La actualización es demasiado grande.")
                    resumen.update(bloque)
                    f.write(bloque)
    except urllib.error.HTTPError as e:
        parcial.unlink(missing_ok=True)
        raise ErrorActualizacion(f"El panel respondió con el código {e.code} al descargar.") from e
    except (urllib.error.URLError, OSError) as e:
        parcial.unlink(missing_ok=True)
        raise ErrorActualizacion("No se pudo descargar la actualización. Revisa la conexión a internet.") from e
    except ErrorActualizacion:
        parcial.unlink(missing_ok=True)
        raise
    if not hmac.compare_digest(resumen.hexdigest(), sha256):
        parcial.unlink(missing_ok=True)
        raise ErrorActualizacion("El archivo descargado no coincide con su SHA-256: no se instala.")
    os.replace(parcial, destino)
    return destino


# ---------------------------------------------------------------- descomprimir en una carpeta nueva


def _nombres_seguros(zf: zipfile.ZipFile) -> list[tuple[zipfile.ZipInfo, PurePosixPath]]:
    entradas = []
    total = 0
    for info in zf.infolist():
        nombre = info.filename
        ruta = PurePosixPath(nombre)
        if "\\" in nombre or nombre.startswith("/") or re.match(r"^[A-Za-z]:", nombre) or ".." in ruta.parts:
            raise ErrorActualizacion(f"El zip tiene una ruta peligrosa: {nombre!r}")
        if stat.S_ISLNK(info.external_attr >> 16):
            raise ErrorActualizacion(f"El zip tiene un enlace simbólico: {nombre!r}")
        total += info.file_size
        entradas.append((info, ruta))
    if total > TAMANO_MAXIMO_DESCOMPRIMIDO or len(entradas) > ARCHIVOS_MAXIMOS:
        raise ErrorActualizacion("La actualización es demasiado grande.")
    return entradas


def _prefijo_comun(rutas: list[PurePosixPath]) -> PurePosixPath | None:
    """Si todo cuelga de una sola carpeta (`BOT-FACEBOOK-APP/...`), se quita: el bot queda en la raíz."""
    primeras = {r.parts[0] for r in rutas if r.parts}
    if len(primeras) != 1:
        return None
    unica = PurePosixPath(primeras.pop())
    return unica if any(r == unica / "pyproject.toml" for r in rutas) else None


def descomprimir(zip_ruta: Path, raiz: Path, ahora: datetime | None = None) -> Path:
    """Descomprime en `raiz/.nueva-…` y, solo si está completa y es un bot, la renombra a
    `raiz/BOT-FACEBOOK-APP-<versión>-<fecha>`. Nunca deja una carpeta a medias con el nombre bueno."""
    fecha = (ahora or datetime.now()).strftime("%Y%m%d-%H%M%S")
    temporal = raiz / f".nueva-{fecha}"
    shutil.rmtree(temporal, ignore_errors=True)
    try:
        try:
            zf = zipfile.ZipFile(zip_ruta)
        except zipfile.BadZipFile as e:
            raise ErrorActualizacion("El archivo de la actualización está dañado.") from e
        with zf:
            entradas = _nombres_seguros(zf)
            prefijo = _prefijo_comun([r for _, r in entradas])
            for info, ruta in entradas:
                if prefijo is not None:
                    if ruta == prefijo:
                        continue
                    ruta = ruta.relative_to(prefijo)
                destino = temporal.joinpath(*ruta.parts)
                if info.is_dir():
                    destino.mkdir(parents=True, exist_ok=True)
                    continue
                destino.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as origen, open(destino, "wb") as f:
                    shutil.copyfileobj(origen, f)
                modo = (info.external_attr >> 16) & 0o777
                if modo & 0o100 or destino.suffix in (".command", ".sh"):
                    destino.chmod(0o755)
        for necesario in ("pyproject.toml", "bot/__main__.py", "bot/agente/instalador.py"):
            if not (temporal / necesario).is_file():
                raise ErrorActualizacion(f"La actualización no es el bot del perfil (falta {necesario}).")
        version = re.sub(r"[^0-9A-Za-z.]+", "-", instalador.version_app(temporal))
        final = raiz / f"{PREFIJO_CARPETA}{version}-{fecha}"
        if final.exists():
            raise ErrorActualizacion(f"Ya existe la carpeta {final.name}.")
        os.rename(temporal, final)
        return final
    except BaseException:
        shutil.rmtree(temporal, ignore_errors=True)
        raise


# ---------------------------------------------------------------- dependencias (uv sync)


def ruta_uv() -> str | None:
    extra = str(Path.home() / ".local" / "bin")
    return shutil.which("uv", path=os.pathsep.join([os.environ.get("PATH", ""), extra]))


Ejecutar = Callable[..., subprocess.CompletedProcess]


def sincronizar(app: Path, ejecutar: Ejecutar = subprocess.run) -> None:
    uv = ruta_uv()
    if uv is None:
        raise ErrorActualizacion("No encuentro uv en esta computadora. Abre otra vez INSTALAR.")
    try:
        r = ejecutar([uv, "sync", "--frozen", "--no-dev", "--group", instalador.EXTRA_UV], cwd=str(app),
                     capture_output=True, text=True, timeout=UV_SYNC_MAXIMO_S)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ErrorActualizacion("No se pudo instalar lo que necesita la versión nueva.") from e
    if r.returncode != 0:
        detalle = (r.stderr or r.stdout or "").strip().splitlines()[-1:] or [""]
        raise ErrorActualizacion(f"No se pudo instalar lo que necesita la versión nueva. {detalle[0]}".strip())
    if not instalador.python_venv(app).exists():
        raise ErrorActualizacion("La versión nueva quedó sin Python. No se instala.")


# ---------------------------------------------------------------- cambiar de carpeta y volver atrás


def _parar_todo(datos: Path, sistema: str | None) -> None:
    for nombre in instalador.orden_de_parada(instalador.modo_instalado(datos)):
        try:
            instalador.parar(nombre, sistema)
        except Exception as e:  # noqa: BLE001 — registrar vuelve a intentarlo
            print(f"    No se pudo parar «{nombre}»: {e}")


def _copia_antes(servidor: Path) -> None:
    """Modo «todo»: copia de bot.db antes de que la versión nueva la ponga al día. Si no se puede, se avisa y se
    sigue: la migración va en una transacción y la base no se borra nunca."""
    if not (servidor / "bot.db").is_file():
        return
    try:
        hecha = instalador.copia_seguridad(servidor, etiqueta="-antes-de-actualizar")
        print(f"    Copia de la base: {hecha}")
    except Exception as e:  # noqa: BLE001
        print(f"    Aviso: no se pudo hacer la copia de la base antes de actualizar: {e}")


def cambiar_a(nueva: Path, datos: Path, sistema: str | None = None,
              bajar: instalador.Bajar | None = None, comprobar_chrome: bool = True) -> int:
    """Apunta el arranque automático a `nueva` y arranca. Si falla, lo vuelve a apuntar a la que había."""
    anterior = instalador.app_instalada(datos)
    if not instalador.python_venv(nueva, sistema=sistema).exists():
        print(f"La carpeta {nueva} no está preparada (falta su Python). No se cambia nada.")
        return 1
    servidor = instalador.carpeta_servidor(datos) if instalador.modo_instalado(datos) == instalador.MODO_TODO else None
    if servidor is not None and not instalador.soporta_modo_todo(nueva):
        print(f"La versión de {nueva} no sabe trabajar con todo el bot en esta computadora (es de antes del modo sin "
              "VPS: le falta el túnel de la Página o la copia diaria de la base). No se cambia nada: el bot sigue "
              "con la versión que tenía.")
        return 1
    if comprobar_chrome and instalador._sistema(sistema) == "darwin":
        # 5 dic: desde esta versión el bot usa Google Chrome en Mac (antes, Chrome for Testing). Si falta, se instala
        # ANTES de parar nada; si no se puede, se queda la versión que había (esa sigue con su navegador).
        print("Comprobando Google Chrome, el navegador del bot…")
        if not instalador._comprobar_navegador(nueva, "darwin"):
            print("No se cambia nada: el bot sigue con la versión que tenía.")
            return 1
    print("Parando el bot…")
    _parar_todo(datos, sistema)
    if servidor is not None:
        _copia_antes(servidor)
    print("Apuntando el arranque automático a la carpeta nueva y arrancando…")
    try:
        instalador.registrar(nueva, datos, sistema)
    except Exception as e:  # noqa: BLE001 — nunca dejar el bot apagado sin avisar
        print(f"\nERROR al apuntar el arranque automático: {e}")
        try:
            instalador.registrar(anterior, datos, sistema)
            print(f"Se ha vuelto a arrancar la versión que había ({anterior}). Avisa a soporte.")
            if servidor is not None:
                print("Si era volver a una versión anterior: no arranca con una base ya puesta al día por una versión "
                      "más nueva. La base y los leads no se han tocado.")
        except Exception as e2:  # noqa: BLE001
            print(f"Tampoco se pudo volver a arrancar la versión que había: {e2}. Avisa a soporte.")
        return 1
    if anterior == nueva:  # la misma carpeta otra vez: se conserva la anterior que hubiera
        guardada = instalador.leer_versiones(datos).get("anterior")
        anterior = Path(guardada) if guardada else None
    if servidor is not None and anterior is not None and not instalador.soporta_modo_todo(anterior):
        anterior = None  # en modo «todo» no se podría volver a ella: no se guarda como anterior
    instalador.guardar_versiones(datos, nueva, anterior)
    if servidor is not None:
        instalador.asegurar_cloudflared(servidor, sistema, bajar or instalador._bajar)
    vinculo = instalador.leer_vinculo(datos)
    try:
        instalador.accesos_directos(nueva, vinculo[0] if vinculo else None, sistema)
    except OSError as e:
        print(f"    No se pudieron rehacer los accesos directos: {e}")
    print(f"Listo. Carpeta en uso: {nueva}")
    if anterior is not None:
        print(f"La anterior se queda en {anterior}. Para volver a ella: ACTUALIZAR --restaurar")
    return 0


def restaurar(datos: Path, sistema: str | None = None) -> int:
    """Vuelve a la versión anterior que se guardó al actualizar."""
    anterior = instalador.leer_versiones(datos).get("anterior")
    if not anterior or not Path(anterior).is_dir():
        print("No hay una versión anterior guardada a la que volver.")
        return 1
    print(f"Volviendo a la versión anterior: {anterior}")
    return cambiar_a(Path(anterior), datos, sistema, comprobar_chrome=False)  # la anterior trae su navegador


def limpiar_viejas(datos: Path, raiz: Path) -> list[Path]:
    """Deja solo la versión en uso y la anterior. Solo dentro de la carpeta segura y con el nombre del bot."""
    if raiz != instalador.carpeta_programas():
        return []
    guardar = {Path(v) for v in instalador.leer_versiones(datos).values()}
    borradas = []
    for carpeta in raiz.glob(f"{PREFIJO_CARPETA}*"):
        if carpeta.is_dir() and carpeta not in guardar and carpeta != instalador.APP:
            shutil.rmtree(carpeta, ignore_errors=True)
            borradas.append(carpeta)
    return borradas


# ---------------------------------------------------------------- todo junto (desde el panel)


class Candado:
    """Una sola actualización a la vez. Un candado de hace más de una hora se da por abandonado."""

    def __init__(self, datos: Path):
        self.ruta = datos / "actualizando.lock"

    def __enter__(self) -> Self:
        try:
            if time.time() - self.ruta.stat().st_mtime > CANDADO_CADUCA_S:
                self.ruta.unlink(missing_ok=True)
        except OSError:
            pass
        try:
            os.close(os.open(self.ruta, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError as e:
            raise ErrorActualizacion("Ya hay una actualización en marcha.") from e
        return self

    def __exit__(self, *_exc) -> None:
        self.ruta.unlink(missing_ok=True)


def actualizar_desde_vps(url: str, sha256: str, datos: Path | None = None, abrir: Abrir = _abrir,
                         ejecutar: Ejecutar = subprocess.run, sistema: str | None = None) -> int:
    datos = datos or instalador.carpeta_datos(crear=True)
    vinculo = instalador.leer_vinculo(datos)
    if vinculo is None:
        print("Esta computadora no está vinculada con el panel. Abre otra vez INSTALAR.")
        return 1
    panel, token = vinculo
    raiz = instalador.app_instalada(datos).parent
    zip_ruta = datos / "actualizaciones" / "bot.zip"
    nueva = None
    try:
        with Candado(datos):
            print("1/3 Descargando la versión nueva y comprobando su SHA-256…")
            descargar(url_del_zip(url, panel), sha256, zip_ruta, token, abrir)
            print("2/3 Descomprimiendo en una carpeta nueva e instalando lo que necesita…")
            nueva = descomprimir(zip_ruta, raiz)
            sincronizar(nueva, ejecutar)
    except ErrorActualizacion as e:
        if nueva is not None:
            shutil.rmtree(nueva, ignore_errors=True)
        print(f"\nNo se ha actualizado: {e}")
        print("No se ha tocado nada: el bot sigue con la versión que tenía.")
        return 1
    finally:
        zip_ruta.unlink(missing_ok=True)
    print("3/3 Cambiando a la versión nueva…")
    codigo = cambiar_a(nueva, datos, sistema)
    if codigo == 0:
        limpiar_viejas(datos, raiz)
    return codigo


def desde_trabajo(datos: dict) -> dict:
    """Trabajo `actualizar` del panel (lo llama el agente, PROTOCOLO.md): lanza la actualización aparte y responde
    enseguida. El resultado de verdad se ve en el siguiente latido (versión nueva) y en logs/actualizar.log."""
    url, sha256 = (datos or {}).get("url"), (datos or {}).get("sha256")
    if not isinstance(url, str) or not url or not isinstance(sha256, str) or not sha256:
        return {"error": "no_empezado", "detalle": "falta la dirección o el SHA-256 de la versión nueva"}
    try:
        normalizar_sha256(sha256)
    except ErrorActualizacion as e:
        return {"error": "no_empezado", "detalle": str(e)}
    lanzar_en_segundo_plano(url, sha256)
    return {"ok": True, "lanzada": True}


def lanzar_en_segundo_plano(url: str, sha256: str, datos: Path | None = None,
                            abrir_proceso: Callable[..., object] = subprocess.Popen) -> object:
    """Para el agente: lanza la actualización en un proceso aparte que sobrevive a que se pare el agente
    (otra sesión en Mac; fuera del grupo de la tarea en Windows). Lo que diga va a logs/actualizar.log."""
    datos = datos or instalador.carpeta_datos(crear=True)
    (datos / "logs").mkdir(parents=True, exist_ok=True)
    orden = [sys.executable, str(Path(__file__).resolve()), "desde-vps", "--url", url,
             "--sha256", normalizar_sha256(sha256)]
    registro = open(datos / "logs" / "actualizar.log", "ab")  # noqa: SIM115 — lo hereda el proceso hijo
    opciones: dict = {"stdin": subprocess.DEVNULL, "stdout": registro, "stderr": subprocess.STDOUT,
                      "close_fds": True, "cwd": str(datos)}
    try:
        if sys.platform == "win32":  # pragma: no cover — Windows real
            banderas = (getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                        | getattr(subprocess, "CREATE_NO_WINDOW", 0))
            try:
                return abrir_proceso(orden, creationflags=banderas | getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0),
                                     **opciones)
            except OSError:
                # La tarea del agente no deja salir de su grupo: un hijo normal moriría con el /End de `_parar_todo`
                # y dejaría las tareas desactivadas. Se lanza como tarea propia del Programador de tareas.
                return lanzar_como_tarea(orden, datos)
        return abrir_proceso(orden, start_new_session=True, **opciones)
    finally:
        registro.close()


TAREA_ACTUALIZAR = f"{instalador.PREFIJO_WIN}-actualizar"


def xml_tarea_actualizar(orden: list[str], datos: Path, usuario: str) -> str:
    """Tarea sin disparadores (solo `/Run`), una instancia y como mucho 1 h. Con pythonw: sin ventana."""
    programa = Path(orden[0])
    sin_ventana = programa.with_name("pythonw.exe")
    programa = sin_ventana if sin_ventana.is_file() else programa
    argumentos = [*orden[1:], "--registro", str(datos / "logs" / "actualizar.log")]
    e = instalador.escape
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Bot Facebook perfil: actualizar</Description></RegistrationInfo>
  <Principals><Principal id="Usuario"><UserId>{e(usuario)}</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT1H</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Usuario">
    <Exec>
      <Command>"{e(str(programa))}"</Command>
      <Arguments>{e(instalador._argumentos_windows(argumentos))}</Arguments>
      <WorkingDirectory>{e(str(datos))}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def lanzar_como_tarea(orden: list[str], datos: Path) -> str:
    """Windows sin CREATE_BREAKAWAY_FROM_JOB: registra y lanza la tarea `TAREA_ACTUALIZAR` (fuera del grupo del agente).
    Devuelve su nombre; ErrorTareas si Windows no la deja registrar o lanzar."""
    ruta = datos / "tarea-actualizar.xml"
    ruta.write_text(xml_tarea_actualizar(orden, datos, instalador.usuario_windows()), encoding="utf-16")
    instalador._schtasks("/Create", "/F", "/TN", TAREA_ACTUALIZAR, "/XML", str(ruta), comprobar=True)
    instalador._schtasks("/Run", "/TN", TAREA_ACTUALIZAR, comprobar=True)
    return TAREA_ACTUALIZAR


# ---------------------------------------------------------------- orden principal


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="actualizar.py", description="Actualizar el bot del perfil (computadora)")
    sub = parser.add_subparsers(dest="orden", required=True)
    sub.add_parser("cambiar", help="Usar esta carpeta (ACTUALIZAR a mano desde la versión nueva)")
    sub.add_parser("restaurar", help="Volver a la versión anterior")
    vps = sub.add_parser("desde-vps", help="Descargar del panel, comprobar el SHA-256 y cambiar")
    vps.add_argument("--url", required=True)
    vps.add_argument("--sha256", required=True)
    vps.add_argument("--registro", help="Escribir la salida en este archivo (lanzado como tarea, sin consola)")
    args = parser.parse_args(argv)
    if getattr(args, "registro", None):
        sys.stdout = sys.stderr = open(args.registro, "a", encoding="utf-8", buffering=1)  # noqa: SIM115
    datos = instalador.carpeta_datos(crear=True)
    print(f"--- {datetime.now():%Y-%m-%d %H:%M:%S} {args.orden}", flush=True)
    if args.orden == "cambiar":
        return cambiar_a(instalador.APP, datos)
    if args.orden == "restaurar":
        return restaurar(datos)
    return actualizar_desde_vps(args.url, args.sha256, datos)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
