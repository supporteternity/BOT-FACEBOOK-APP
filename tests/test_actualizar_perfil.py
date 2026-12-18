"""Actualizar y volver atrás en la computadora del perfil (bot/agente/actualizar.py). Adaptado de
tests/test_actualizar.py de TikTok, más la descarga con SHA-256, la carpeta nueva y la vuelta atrás.

Sin red ni sistema de verdad: la descarga y `uv sync` son falsos, y el arranque automático solo se apunta.
Los módulos se cargan por su ruta (importlib).
"""

import hashlib
import importlib.util
import io
import os
import stat
import subprocess
import sys
import urllib.error
import zipfile
from datetime import datetime
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1]
TOKEN = "k" * 40 + "TOKEN-SECRETO"
PANEL = "https://bot.salvaje.com"


def cargar(nombre: str):
    clave = f"bot.agente.{nombre}"
    if clave not in sys.modules:
        spec = importlib.util.spec_from_file_location(clave, APP / "bot" / "agente" / f"{nombre}.py")
        modulo = importlib.util.module_from_spec(spec)
        sys.modules[clave] = modulo
        spec.loader.exec_module(modulo)
    return sys.modules[clave]


inst = cargar("instalador")
act = cargar("actualizar")


def test_actualizar_usa_el_mismo_instalador():
    assert act.instalador is inst


# ---------------------------------------------------------------- utilidades


def zip_del_bot(version="0.2.0", carpeta="BOT-FACEBOOK-APP/", extra=None) -> bytes:
    memoria = io.BytesIO()
    with zipfile.ZipFile(memoria, "w") as zf:
        zf.writestr(f"{carpeta}pyproject.toml", "[project]\nname='bot-facebook'\n")
        zf.writestr(f"{carpeta}bot/__init__.py", f'__version__ = "{version}"\n')
        zf.writestr(f"{carpeta}bot/__main__.py", "")
        zf.writestr(f"{carpeta}bot/agente/instalador.py", "# nuevo\n")
        info = zipfile.ZipInfo(f"{carpeta}MAC/INSTALAR.command")
        info.external_attr = (0o100644 << 16)
        zf.writestr(info, "#!/bin/bash\n")
        for nombre, contenido in (extra or {}).items():
            zf.writestr(nombre, contenido)
    return memoria.getvalue()


class Respuesta(io.BytesIO):
    status = 200


def vps(contenido: bytes, peticiones=None):
    def abrir(peticion, timeout):
        if peticiones is not None:
            peticiones.append(peticion)
        return Respuesta(contenido)

    return abrir


def sha(contenido: bytes) -> str:
    return hashlib.sha256(contenido).hexdigest()


@pytest.fixture
def entorno(tmp_path, monkeypatch):
    """Casa falsa con una versión instalada en la carpeta segura, la computadora vinculada y servicios falsos."""
    casa = tmp_path / "casa"
    casa.mkdir()
    monkeypatch.setenv("HOME", str(casa))
    monkeypatch.setenv("LOCALAPPDATA", str(casa / "AppData" / "Local"))
    monkeypatch.setenv(inst.VAR_CARPETA_DATOS, str(tmp_path / "datos"))
    datos = inst.carpeta_datos(crear=True)
    raiz = inst.carpeta_programas()
    vieja = raiz / "BOT-FACEBOOK-APP-0.1.0-20261101-100000"
    python_falso(vieja)
    inst.guardar_versiones(datos, vieja, None)
    inst.guardar_vinculo(datos, PANEL, TOKEN)
    hechos = []
    monkeypatch.setattr(inst, "registrar", lambda app, d, sistema=None: hechos.append(("registrar", app)))
    monkeypatch.setattr(inst, "parar", lambda nombre, sistema=None: hechos.append(("parar", nombre)))
    monkeypatch.setattr(act, "ruta_uv", lambda: "/usr/local/bin/uv")
    monkeypatch.setattr(inst, "ruta_chrome", lambda app=None, sistema=None: Path("/chrome"))  # Google Chrome ya está
    return {"datos": datos, "raiz": raiz, "vieja": vieja, "hechos": hechos}


def python_falso(app: Path) -> None:
    python = inst.python_venv(app)
    python.parent.mkdir(parents=True, exist_ok=True)
    python.write_text("")


def uv_falso(llamadas=None, codigo=0):
    def ejecutar(orden, cwd=None, **_k):
        if llamadas is not None:
            llamadas.append((orden, cwd))
        if codigo == 0:
            python_falso(Path(cwd))
        return subprocess.CompletedProcess(orden, codigo, "", "error: No solution found" if codigo else "")

    return ejecutar


# ---------------------------------------------------------------- descarga con SHA-256


def test_descarga_con_token_y_sha256_correcto(tmp_path):
    contenido = b"zip" * 1000
    peticiones = []
    destino = act.descargar(f"{PANEL}/api/perfil/actualizacion", sha(contenido).upper(), tmp_path / "bot.zip",
                            TOKEN, vps(contenido, peticiones))
    assert destino.read_bytes() == contenido
    assert peticiones[0].get_header("Authorization") == f"Bearer {TOKEN}"
    assert not (tmp_path / "bot.zip.parcial").exists()


def test_sha256_que_no_coincide_no_deja_nada(tmp_path):
    with pytest.raises(act.ErrorActualizacion, match="SHA-256"):
        act.descargar(f"{PANEL}/z", sha(b"otro"), tmp_path / "bot.zip", TOKEN, vps(b"manipulado"))
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("malo", ["", "abc", "z" * 64, sha(b"x")[:-1]])
def test_sha256_con_mal_formato(tmp_path, malo):
    with pytest.raises(act.ErrorActualizacion, match="formato"):
        act.descargar(f"{PANEL}/z", malo, tmp_path / "bot.zip", TOKEN, vps(b"x"))


def test_descarga_demasiado_grande(tmp_path):
    with pytest.raises(act.ErrorActualizacion, match="grande"):
        act.descargar(f"{PANEL}/z", sha(b"x" * 100), tmp_path / "bot.zip", TOKEN, vps(b"x" * 100), maximo=50)
    assert list(tmp_path.iterdir()) == []


def test_descarga_con_error_del_panel(tmp_path):
    def abrir(peticion, timeout):
        raise urllib.error.HTTPError(peticion.full_url, 401, "Unauthorized", {}, None)

    with pytest.raises(act.ErrorActualizacion, match="401"):
        act.descargar(f"{PANEL}/z", sha(b"x"), tmp_path / "bot.zip", TOKEN, abrir)


def test_descarga_sin_internet(tmp_path):
    def abrir(peticion, timeout):
        raise urllib.error.URLError("Network is unreachable")

    with pytest.raises(act.ErrorActualizacion, match="conexión"):
        act.descargar(f"{PANEL}/z", sha(b"x"), tmp_path / "bot.zip", TOKEN, abrir)


def test_las_redirecciones_no_se_siguen():
    """Una redirección llevaría el token (cabecera Authorization) a otra dirección."""
    import urllib.request

    peticion = urllib.request.Request(f"{PANEL}/z", headers={"Authorization": "Bearer x"})
    assert act._SinRedirecciones().redirect_request(peticion, None, 302, "Found", {}, "https://otro.com/z") is None


@pytest.mark.parametrize(("url", "esperada"), [
    ("/api/perfil/actualizacion?v=2", f"{PANEL}/api/perfil/actualizacion?v=2"),
    (f"{PANEL}/api/perfil/actualizacion", f"{PANEL}/api/perfil/actualizacion"),
])
def test_url_del_zip_en_el_mismo_panel(url, esperada):
    assert act.url_del_zip(url, PANEL) == esperada


@pytest.mark.parametrize("url", ["https://otro.com/bot.zip", "http://bot.salvaje.com/z", "//otro.com/z", "",
                                 "https://bot.salvaje.com.otro.com/z"])
def test_url_del_zip_de_otro_sitio_se_rechaza(url):
    with pytest.raises(act.ErrorActualizacion, match="no viene del panel"):
        act.url_del_zip(url, PANEL)


# ---------------------------------------------------------------- descomprimir en una carpeta nueva


AHORA = datetime(2026, 12, 2, 9, 30, 0)


def _zip_en(tmp_path, contenido: bytes) -> Path:
    ruta = tmp_path / "bot.zip"
    ruta.write_bytes(contenido)
    return ruta


def test_descomprime_en_una_carpeta_nueva_con_version_y_fecha(tmp_path):
    raiz = tmp_path / "programas"
    raiz.mkdir()
    nueva = act.descomprimir(_zip_en(tmp_path, zip_del_bot("0.2.0")), raiz, AHORA)
    assert nueva == raiz / "BOT-FACEBOOK-APP-0.2.0-20261202-093000"
    assert (nueva / "pyproject.toml").is_file() and (nueva / "bot" / "agente" / "instalador.py").is_file()
    assert os.access(nueva / "MAC" / "INSTALAR.command", os.X_OK)  # los botones de Mac se pueden abrir
    assert [p.name for p in raiz.iterdir()] == [nueva.name]  # sin carpetas a medias


def test_zip_sin_carpeta_de_arriba_tambien_vale(tmp_path):
    nueva = act.descomprimir(_zip_en(tmp_path, zip_del_bot(carpeta="")), tmp_path, AHORA)
    assert (nueva / "bot" / "__main__.py").is_file()


@pytest.mark.parametrize("nombre", ["../fuera.txt", "BOT-FACEBOOK-APP/../../fuera.txt", "/etc/fuera.txt",
                                    "C:/fuera.txt", "BOT-FACEBOOK-APP\\..\\fuera.txt"])
def test_zip_con_rutas_peligrosas_se_rechaza_entero(tmp_path, nombre):
    raiz = tmp_path / "programas"
    raiz.mkdir()
    with pytest.raises(act.ErrorActualizacion, match="peligrosa"):
        act.descomprimir(_zip_en(tmp_path, zip_del_bot(extra={nombre: "malo"})), raiz, AHORA)
    assert list(raiz.iterdir()) == [] and not (tmp_path / "fuera.txt").exists()


def test_zip_con_enlace_simbolico_se_rechaza(tmp_path):
    memoria = io.BytesIO(zip_del_bot())
    with zipfile.ZipFile(memoria, "a") as zf:
        info = zipfile.ZipInfo("BOT-FACEBOOK-APP/enlace")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(info, "/etc/passwd")
    with pytest.raises(act.ErrorActualizacion, match="enlace"):
        act.descomprimir(_zip_en(tmp_path, memoria.getvalue()), tmp_path, AHORA)


def test_zip_que_no_es_el_bot(tmp_path):
    memoria = io.BytesIO()
    with zipfile.ZipFile(memoria, "w") as zf:
        zf.writestr("fotos/playa.jpg", "x")
    raiz = tmp_path / "programas"
    raiz.mkdir()
    with pytest.raises(act.ErrorActualizacion, match="no es el bot"):
        act.descomprimir(_zip_en(tmp_path, memoria.getvalue()), raiz, AHORA)
    assert list(raiz.iterdir()) == []


def test_zip_danado(tmp_path):
    with pytest.raises(act.ErrorActualizacion, match="dañado"):
        act.descomprimir(_zip_en(tmp_path, b"esto no es un zip"), tmp_path, AHORA)


def test_no_pisa_una_carpeta_que_ya_existe(tmp_path):
    (tmp_path / "BOT-FACEBOOK-APP-0.2.0-20261202-093000").mkdir()
    with pytest.raises(act.ErrorActualizacion, match="Ya existe"):
        act.descomprimir(_zip_en(tmp_path, zip_del_bot()), tmp_path, AHORA)
    assert not list(tmp_path.glob(".nueva-*"))


# ---------------------------------------------------------------- uv sync


def test_sincronizar_con_las_dependencias_del_agente(tmp_path, monkeypatch):
    monkeypatch.setattr(act, "ruta_uv", lambda: "/u/uv")
    llamadas = []
    act.sincronizar(tmp_path, uv_falso(llamadas))
    assert llamadas == [(["/u/uv", "sync", "--frozen", "--no-dev", "--group", "perfil"], str(tmp_path))]


def test_sincronizar_sin_uv(tmp_path, monkeypatch):
    monkeypatch.setattr(act, "ruta_uv", lambda: None)
    with pytest.raises(act.ErrorActualizacion, match="INSTALAR"):
        act.sincronizar(tmp_path, uv_falso())


def test_sincronizar_que_falla(tmp_path, monkeypatch):
    monkeypatch.setattr(act, "ruta_uv", lambda: "/u/uv")
    with pytest.raises(act.ErrorActualizacion, match="No solution found"):
        act.sincronizar(tmp_path, uv_falso(codigo=1))


# ---------------------------------------------------------------- cambiar y volver atrás


def test_cambiar_apunta_el_arranque_a_la_nueva_y_guarda_la_anterior(entorno):
    nueva = entorno["raiz"] / "BOT-FACEBOOK-APP-0.2.0-x"
    python_falso(nueva)
    assert act.cambiar_a(nueva, entorno["datos"], "darwin") == 0
    assert entorno["hechos"] == [("parar", "agente"), ("parar", "despierto"), ("registrar", nueva)]
    assert inst.leer_versiones(entorno["datos"]) == {"actual": str(nueva), "anterior": str(entorno["vieja"])}
    assert entorno["vieja"].is_dir()  # la anterior se queda para volver atrás
    acceso = Path(os.environ["HOME"]) / "Desktop" / "Iniciar sesión de Facebook del bot.command"
    assert str(nueva / "MAC" / "INICIAR-SESION.command") in acceso.read_text()


def test_si_falla_el_cambio_vuelve_a_la_que_habia(entorno, monkeypatch, capsys):
    nueva = entorno["raiz"] / "BOT-FACEBOOK-APP-0.2.0-x"
    python_falso(nueva)

    def registrar(app, datos, sistema=None):
        entorno["hechos"].append(("registrar", app))
        if app == nueva:
            raise OSError("launchctl: Input/output error")

    monkeypatch.setattr(inst, "registrar", registrar)
    assert act.cambiar_a(nueva, entorno["datos"], "darwin") == 1
    assert entorno["hechos"][-2:] == [("registrar", nueva), ("registrar", entorno["vieja"])]
    assert inst.leer_versiones(entorno["datos"])["actual"] == str(entorno["vieja"])
    assert "versión que había" in capsys.readouterr().out


def test_en_mac_instala_google_chrome_antes_de_parar_nada(entorno, monkeypatch):
    """5 dic: la versión nueva usa Google Chrome en Mac (antes, Chrome for Testing). Si falta, se instala primero."""
    nueva = entorno["raiz"] / "BOT-FACEBOOK-APP-0.2.0-x"
    python_falso(nueva)
    monkeypatch.setattr(inst, "ruta_chrome", lambda app=None, sistema=None: None)
    monkeypatch.setattr(inst, "instalar_chrome", lambda app=None, sistema=None: entorno["hechos"].append(("chrome", sistema)))
    assert act.cambiar_a(nueva, entorno["datos"], "darwin") == 0
    assert entorno["hechos"][:2] == [("chrome", "darwin"), ("parar", "agente")]


def test_en_mac_sin_poder_instalar_google_chrome_se_queda_la_que_habia(entorno, monkeypatch, capsys):
    nueva = entorno["raiz"] / "BOT-FACEBOOK-APP-0.2.0-x"
    python_falso(nueva)
    monkeypatch.setattr(inst, "ruta_chrome", lambda app=None, sistema=None: None)

    def sin_red(app=None, sistema=None):
        raise inst.ErrorChrome("No se pudo descargar Google Chrome (¿hay internet?).")

    monkeypatch.setattr(inst, "instalar_chrome", sin_red)
    assert act.cambiar_a(nueva, entorno["datos"], "darwin") == 1
    assert entorno["hechos"] == []  # ni siquiera se para el bot
    assert inst.leer_versiones(entorno["datos"])["actual"] == str(entorno["vieja"])
    assert "sigue con la versión que tenía" in capsys.readouterr().out


def test_en_windows_no_se_comprueba_chrome_al_actualizar(entorno, monkeypatch):
    nueva = entorno["raiz"] / "BOT-FACEBOOK-APP-0.2.0-x"
    python = inst.python_venv(nueva, sistema="win32")
    python.parent.mkdir(parents=True, exist_ok=True)
    python.write_text("")
    monkeypatch.setattr(inst, "ruta_chrome", lambda app=None, sistema=None: None)
    monkeypatch.setattr(inst, "instalar_chrome", lambda app=None, sistema=None: pytest.fail("no toca Chrome"))
    monkeypatch.setattr(inst, "accesos_directos", lambda *a, **k: None)
    assert act.cambiar_a(nueva, entorno["datos"], "win32") == 0


def test_no_cambia_a_una_carpeta_sin_preparar(entorno):
    assert act.cambiar_a(entorno["raiz"] / "a-medias", entorno["datos"], "darwin") == 1
    assert entorno["hechos"] == []  # ni siquiera se para el bot


def test_restaurar_vuelve_a_la_anterior_y_otra_vez_adelante(entorno):
    nueva = entorno["raiz"] / "BOT-FACEBOOK-APP-0.2.0-x"
    python_falso(nueva)
    act.cambiar_a(nueva, entorno["datos"], "darwin")
    assert act.restaurar(entorno["datos"], "darwin") == 0
    assert inst.leer_versiones(entorno["datos"]) == {"actual": str(entorno["vieja"]), "anterior": str(nueva)}
    assert act.restaurar(entorno["datos"], "darwin") == 0
    assert inst.leer_versiones(entorno["datos"])["actual"] == str(nueva)


def test_restaurar_sin_anterior(entorno, capsys):
    assert act.restaurar(entorno["datos"], "darwin") == 1
    assert entorno["hechos"] == [] and "No hay una versión anterior" in capsys.readouterr().out


def test_cambiar_dos_veces_a_la_misma_no_pierde_la_anterior(entorno):
    nueva = entorno["raiz"] / "BOT-FACEBOOK-APP-0.2.0-x"
    python_falso(nueva)
    act.cambiar_a(nueva, entorno["datos"], "darwin")
    act.cambiar_a(nueva, entorno["datos"], "darwin")
    assert inst.leer_versiones(entorno["datos"])["anterior"] == str(entorno["vieja"])


def test_limpiar_deja_solo_la_actual_y_la_anterior(entorno):
    viejisima = entorno["raiz"] / "BOT-FACEBOOK-APP-0.0.9-y"
    nueva = entorno["raiz"] / "BOT-FACEBOOK-APP-0.2.0-x"
    for carpeta in (viejisima, nueva):
        python_falso(carpeta)
    ajena = entorno["raiz"] / "fotos"
    ajena.mkdir()
    inst.guardar_versiones(entorno["datos"], nueva, entorno["vieja"])
    assert act.limpiar_viejas(entorno["datos"], entorno["raiz"]) == [viejisima]
    assert nueva.is_dir() and entorno["vieja"].is_dir() and ajena.is_dir()


def test_limpiar_nunca_fuera_de_la_carpeta_segura(entorno, tmp_path):
    otra = tmp_path / "Descargas"
    (otra / "BOT-FACEBOOK-APP-0.0.1").mkdir(parents=True)
    assert act.limpiar_viejas(entorno["datos"], otra) == []
    assert (otra / "BOT-FACEBOOK-APP-0.0.1").is_dir()


# ---------------------------------------------------------------- todo junto, desde el panel


def test_actualizar_desde_el_panel(entorno, capsys):
    contenido = zip_del_bot("0.2.0")
    llamadas = []
    codigo = act.actualizar_desde_vps("/api/perfil/actualizacion", sha(contenido), entorno["datos"],
                                      vps(contenido), uv_falso(llamadas), "darwin")
    assert codigo == 0
    nuevas = list(entorno["raiz"].glob("BOT-FACEBOOK-APP-0.2.0-*"))
    assert len(nuevas) == 1 and llamadas[0][1] == str(nuevas[0])  # uv sync en la carpeta nueva
    assert inst.leer_versiones(entorno["datos"]) == {"actual": str(nuevas[0]), "anterior": str(entorno["vieja"])}
    assert entorno["vieja"].is_dir()
    assert not (entorno["datos"] / "actualizaciones" / "bot.zip").exists()
    assert not (entorno["datos"] / "actualizando.lock").exists()
    assert ("registrar", nuevas[0]) in entorno["hechos"]
    assert TOKEN not in capsys.readouterr().out


def test_sha256_malo_no_para_nada_ni_deja_carpeta(entorno, capsys):
    antes = sorted(entorno["raiz"].iterdir())
    codigo = act.actualizar_desde_vps("/z", sha(b"otro"), entorno["datos"], vps(zip_del_bot()), uv_falso(), "darwin")
    assert codigo == 1
    assert entorno["hechos"] == [] and sorted(entorno["raiz"].iterdir()) == antes
    assert "sigue con la versión que tenía" in capsys.readouterr().out
    assert not list((entorno["datos"] / "actualizaciones").iterdir())


def test_uv_sync_que_falla_borra_la_carpeta_nueva_y_no_para_nada(entorno):
    contenido = zip_del_bot()
    antes = sorted(entorno["raiz"].iterdir())
    assert act.actualizar_desde_vps("/z", sha(contenido), entorno["datos"], vps(contenido), uv_falso(codigo=1),
                                    "darwin") == 1
    assert entorno["hechos"] == [] and sorted(entorno["raiz"].iterdir()) == antes
    assert inst.leer_versiones(entorno["datos"])["actual"] == str(entorno["vieja"])


def test_zip_de_otro_sitio_no_se_descarga(entorno):
    peticiones = []
    contenido = zip_del_bot()
    assert act.actualizar_desde_vps("https://otro.com/bot.zip", sha(contenido), entorno["datos"],
                                    vps(contenido, peticiones), uv_falso(), "darwin") == 1
    assert peticiones == []  # el token nunca sale hacia otro sitio


def test_sin_vincular_no_se_actualiza(entorno):
    inst.borrar_vinculo(entorno["datos"])
    contenido = zip_del_bot()
    assert act.actualizar_desde_vps("/z", sha(contenido), entorno["datos"], vps(contenido), uv_falso(),
                                    "darwin") == 1


def test_una_sola_actualizacion_a_la_vez(entorno, capsys):
    (entorno["datos"] / "actualizando.lock").write_text("")
    contenido = zip_del_bot()
    assert act.actualizar_desde_vps("/z", sha(contenido), entorno["datos"], vps(contenido), uv_falso(),
                                    "darwin") == 1
    assert "Ya hay una actualización en marcha" in capsys.readouterr().out
    assert (entorno["datos"] / "actualizando.lock").exists()  # el candado del otro se queda


def test_candado_abandonado_se_quita(entorno):
    candado = entorno["datos"] / "actualizando.lock"
    candado.write_text("")
    viejo = candado.stat().st_mtime - act.CANDADO_CADUCA_S - 10
    os.utime(candado, (viejo, viejo))
    contenido = zip_del_bot()
    assert act.actualizar_desde_vps("/z", sha(contenido), entorno["datos"], vps(contenido), uv_falso(),
                                    "darwin") == 0


def test_lanzar_en_segundo_plano_sobrevive_al_agente_y_no_lleva_el_token(entorno):
    lanzados = []

    def popen(orden, **opciones):
        lanzados.append((orden, opciones))
        return "proceso"

    assert act.lanzar_en_segundo_plano("/api/perfil/actualizacion", "A" * 64, entorno["datos"], popen) == "proceso"
    orden, opciones = lanzados[0]
    assert orden[0] == sys.executable and orden[1].endswith(os.path.join("bot", "agente", "actualizar.py"))
    assert orden[2:] == ["desde-vps", "--url", "/api/perfil/actualizacion", "--sha256", "a" * 64]
    assert TOKEN not in " ".join(orden)  # el token lo lee el proceso de agente.env, nunca va en la orden
    if sys.platform != "win32":
        assert opciones["start_new_session"] is True  # otra sesión: launchd no lo mata al parar el agente
    assert (entorno["datos"] / "logs" / "actualizar.log").exists()


def test_lanzar_con_sha256_malo_no_lanza_nada(entorno):
    with pytest.raises(act.ErrorActualizacion):
        act.lanzar_en_segundo_plano("/z", "malo", entorno["datos"], lambda *a, **k: pytest.fail("no"))


def test_main_rechaza_ordenes_desconocidas():
    with pytest.raises(SystemExit):
        act.main(["borrar"])


def test_restaurar_no_exige_google_chrome(entorno, monkeypatch):
    """Auditoría (5 dic): la versión anterior trae su propio navegador; volver atrás no depende de Google Chrome."""
    nueva = entorno["raiz"] / "BOT-FACEBOOK-APP-0.2.0-x"
    python_falso(nueva)
    assert act.cambiar_a(nueva, entorno["datos"], "darwin") == 0
    monkeypatch.setattr(inst, "ruta_chrome", lambda app=None, sistema=None: None)
    monkeypatch.setattr(inst, "instalar_chrome", lambda app=None, sistema=None: pytest.fail("no toca Chrome"))
    assert act.restaurar(entorno["datos"], "darwin") == 0
    assert inst.leer_versiones(entorno["datos"])["actual"] == str(entorno["vieja"])


# ---------------------------------------------------------------- auditoría 17 dic (A9): Windows sin breakaway


def test_windows_sin_breakaway_lanza_el_actualizador_como_tarea_propia(entorno, monkeypatch):
    """Si la tarea del agente no deja salir de su grupo, un hijo normal moriría con el /End de `_parar_todo` y las
    tareas quedarían desactivadas: se lanza como tarea aparte del Programador de tareas."""
    monkeypatch.setattr(act.sys, "platform", "win32")
    for nombre in ("DETACHED_PROCESS", "CREATE_NEW_PROCESS_GROUP", "CREATE_NO_WINDOW", "CREATE_BREAKAWAY_FROM_JOB"):
        monkeypatch.setattr(subprocess, nombre, 1, raising=False)
    llamadas = []
    monkeypatch.setattr(act.instalador, "_schtasks", lambda *a, **k: llamadas.append(a))
    monkeypatch.setattr(act.instalador, "usuario_windows", lambda: "PC\\cliente")

    def popen(orden, **opciones):
        raise PermissionError("Acceso denegado")  # CREATE_BREAKAWAY_FROM_JOB no permitido

    assert act.lanzar_en_segundo_plano("/api/perfil/actualizacion", "A" * 64, entorno["datos"], popen) == \
        act.TAREA_ACTUALIZAR
    assert [a[0] for a in llamadas] == ["/Create", "/Run"]
    xml = (entorno["datos"] / "tarea-actualizar.xml").read_text(encoding="utf-16")
    assert "desde-vps" in xml and "--registro" in xml and "a" * 64 in xml and TOKEN not in xml
    assert "<Triggers>" not in xml  # solo se lanza con /Run


def test_main_con_registro_escribe_en_el_archivo(entorno, monkeypatch, tmp_path):
    registro = tmp_path / "actualizar.log"
    monkeypatch.setattr(act.sys, "stdout", sys.stdout)
    monkeypatch.setattr(act.sys, "stderr", sys.stderr)
    monkeypatch.setattr(act, "actualizar_desde_vps", lambda url, sha, datos: print("bajando", url) or 0)
    assert act.main(["desde-vps", "--url", "/z", "--sha256", "a" * 64, "--registro", str(registro)]) == 0
    act.sys.stdout.flush()
    assert "bajando /z" in registro.read_text(encoding="utf-8")
