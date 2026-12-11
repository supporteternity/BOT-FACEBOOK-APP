"""Instalación «todo en esta computadora» (decisión del usuario, 1 dic: sin VPS). bot/agente/instalador.py y
bot/agente/actualizar.py.

Nada toca el sistema de verdad: HOME, LOCALAPPDATA, la carpeta del agente y la del servidor (BOT_FB_DATOS) van a
carpetas temporales; launchctl, schtasks, la descarga de cloudflared y el navegador son falsos. La vinculación
automática sí usa la base de verdad (temporal) y la misma función de alta que el panel (`vinculo.canjear`).
"""

import gzip
import importlib.util
import io
import os
import plistlib
import sqlite3
import stat
import subprocess
import sys
import tarfile
import threading
import urllib.error
from datetime import UTC, datetime, timedelta
from pathlib import Path
from xml.dom import minidom

import pytest

from bot import config, db
from bot.perfil import vinculo

APP = Path(__file__).resolve().parents[1]
APP_CON_ESPACIOS = Path("/Users/cliente/Applications/Bot Facebook Perfil/BOT-FACEBOOK-APP-20261201-100000")
MACHO = b"\xcf\xfa\xed\xfe" + b"\x00" * 60
EXE = b"MZ" + b"\x00" * 60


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
ESPERAR_PANEL = inst.esperar_panel  # el de verdad (el fixture pone uno falso)


@pytest.fixture(autouse=True)
def sistema_falso(tmp_path, monkeypatch):
    casa = tmp_path / "casa con espacios"
    casa.mkdir()
    monkeypatch.setenv("HOME", str(casa))
    monkeypatch.setenv("LOCALAPPDATA", str(casa / "AppData" / "Local"))
    monkeypatch.setenv(inst.VAR_CARPETA_DATOS, str(tmp_path / "datos agente"))
    monkeypatch.setenv(config.VAR_CARPETA_DATOS, str(tmp_path / "datos servidor"))
    # Google Chrome «instalado»: sin esto, en una Mac sin Chrome, ACTUALIZAR lo bajaría de internet (auditoría, 5 dic)
    monkeypatch.setattr(inst, "ruta_chrome", lambda app=None, sistema=None: Path("/chrome"))
    llamadas = []

    def launchctl(*a):
        llamadas.append(("launchctl", *a))
        return subprocess.CompletedProcess(a, 0, "", "")

    def schtasks(*a, comprobar=False):
        llamadas.append(("schtasks", *a))
        return subprocess.CompletedProcess(a, 0, "", "")

    monkeypatch.setattr(inst, "_launchctl", launchctl)
    monkeypatch.setattr(inst, "_schtasks", schtasks)
    monkeypatch.setattr(inst, "_dominio_mac", lambda: "gui/501")
    monkeypatch.setattr(inst.time, "sleep", lambda _s: None)
    monkeypatch.setattr(inst, "esperar_panel", lambda *a, **k: llamadas.append(("esperar_panel",)) or True)
    monkeypatch.setattr(inst, "abrir_panel_en_navegador", lambda: llamadas.append(("navegador",)))
    monkeypatch.setattr(inst, "_ejecutar_firma", firma_de_cloudflare)  # D7: nunca codesign ni PowerShell de verdad
    return llamadas


def firma_de_cloudflare(orden, **_k):
    """codesign / PowerShell falsos: el programa está firmado por Cloudflare."""
    if orden[0] == "codesign" and "--verify" in orden:
        return subprocess.CompletedProcess(orden, 0, "", "")
    if orden[0] == "codesign":
        return subprocess.CompletedProcess(orden, 0, "", f"Identifier=cloudflared\nTeamIdentifier={inst.EQUIPO_CLOUDFLARE_MAC}\n")
    return subprocess.CompletedProcess(orden, 0, 'Valid\nCN="Cloudflare, Inc.", O="Cloudflare, Inc.", L=San Francisco, S=California, C=US\n', "")


@pytest.fixture
def datos():
    return inst.carpeta_datos(crear=True)


@pytest.fixture
def servidor():
    return config.carpeta_datos(crear=True)


def respuestas(*valores):
    pendientes = list(valores)
    preguntas = []

    def preguntar(texto):
        preguntas.append(texto)
        return pendientes.pop(0)

    preguntar.preguntas = preguntas
    return preguntar


def panel_local():
    """Hace de POST /api/perfil/alta del panel local: canjea el código con la misma función y la misma base."""
    enviados = []

    def enviar(url, cuerpo):
        enviados.append((url, dict(cuerpo)))
        conn = db.conectar()
        try:
            token = vinculo.canjear(conn, cuerpo["codigo"], datetime.now(UTC), cuerpo)
        finally:
            conn.close()
        return (200, {"token": token}) if token else (401, {"error": "codigo"})

    enviar.enviados = enviados
    return enviar


def tgz_con(nombre: str, contenido: bytes) -> bytes:
    memoria = io.BytesIO()
    with tarfile.open(fileobj=memoria, mode="w:gz") as tar:
        info = tarfile.TarInfo(nombre)
        info.size = len(contenido)
        tar.addfile(info, io.BytesIO(contenido))
    return memoria.getvalue()


def bajar_falso(contenido: bytes, urls=None):
    def bajar(url, destino):
        if urls is not None:
            urls.append(url)
        Path(destino).write_bytes(contenido)

    return bajar


def sin_internet(url, destino):
    raise inst.ErrorCloudflared("No se pudo descargar cloudflared (¿hay internet?).")


# ---------------------------------------------------------------- modo guardado


def test_sin_archivo_de_modo_es_el_modo_de_antes(datos):
    assert inst.leer_modo(datos) == {"modo": "perfil"}
    assert inst.servicios_del_modo(inst.modo_instalado(datos)) == ("agente", "despierto")
    assert inst.carpeta_servidor(datos) is None


def test_guardar_y_leer_el_modo_todo(datos, servidor):
    inst.guardar_modo(datos, inst.MODO_TODO, servidor)
    assert inst.leer_modo(datos) == {"modo": "todo", "datos_servidor": str(servidor)}
    assert inst.carpeta_servidor(datos) == servidor
    assert inst.servicios_del_modo("todo") == ("web", "trabajar", "perfil", "tunel", "agente", "despierto", "copia")


def test_modo_estropeado_es_perfil(datos):
    (datos / "modo.json").write_text("{roto", encoding="utf-8")
    assert inst.modo_instalado(datos) == "perfil"
    (datos / "modo.json").write_text('{"modo": "raro"}', encoding="utf-8")
    assert inst.modo_instalado(datos) == "perfil"


def test_la_carpeta_del_servidor_es_la_de_bot_config(servidor):
    assert inst.carpeta_datos_servidor() == config.carpeta_datos() == servidor


@pytest.mark.parametrize(("texto", "modo"), [("", "todo"), ("1", "todo"), (" 2 ", "perfil")])
def test_elegir_modo_por_defecto_el_1(texto, modo):
    assert inst.elegir_modo(respuestas(texto)) == modo


def test_elegir_modo_respuesta_rara_pregunta_otra_vez(capsys):
    assert inst.elegir_modo(respuestas("3", "2")) == "perfil"
    assert inst.elegir_modo(respuestas("x", "y", "z")) == "todo"
    assert "Todo en esta computadora" in capsys.readouterr().out


def test_parar_deja_el_panel_para_el_final():
    assert inst.orden_de_parada("todo")[-1] == "web" and len(inst.orden_de_parada("todo")) == 7
    assert inst.orden_de_parada("perfil") == ["agente", "despierto"]


# ---------------------------------------------------------------- servicios


def test_puertos_y_nombres_distintos_de_tiktok():
    assert inst.URL_PANEL_LOCAL == "http://127.0.0.1:8766"  # TikTok usa 8765
    assert "tiktok" not in inst.PREFIJO_MAC.lower() and "tiktok" not in inst.PREFIJO_WIN.lower()


@pytest.mark.parametrize("nombre", ["web", "trabajar", "perfil", "tunel"])
def test_plist_de_los_servicios_del_servidor(nombre, tmp_path):
    servidor = tmp_path / "srv con espacios"
    d = plistlib.loads(inst.plist_mac(nombre, APP_CON_ESPACIOS, tmp_path / "logs", servidor))
    assert d["Label"] == f"com.botfacebook.perfil.{nombre}"
    assert d["ProgramArguments"] == [str(APP_CON_ESPACIOS / ".venv/bin/python"), "-m", "bot", nombre]
    assert d["RunAtLoad"] is True and d["KeepAlive"] is True
    assert d["EnvironmentVariables"]["BOT_FB_DATOS"] == str(servidor)
    assert d["StandardErrorPath"] == str(servidor / "logs" / f"{nombre}.errores.log")


def test_plist_del_agente_no_cambia_con_el_modo(tmp_path):
    d = plistlib.loads(inst.plist_mac("agente", APP_CON_ESPACIOS, tmp_path / "logs", tmp_path / "srv"))
    assert "BOT_FB_DATOS" not in d["EnvironmentVariables"]
    assert d["StandardErrorPath"] == str(tmp_path / "logs" / "agente.errores.log")


def test_plist_de_la_copia_una_vez_al_dia(tmp_path):
    servidor = tmp_path / "srv"
    d = plistlib.loads(inst.plist_mac("copia", APP_CON_ESPACIOS, tmp_path / "logs", servidor))
    assert d["KeepAlive"] is False and d["RunAtLoad"] is False
    assert d["StartCalendarInterval"] == {"Hour": 3, "Minute": 30}
    assert d["ProgramArguments"][1:] == [str(APP_CON_ESPACIOS / "bot/agente/instalador.py"), "copia",
                                         "--datos", str(servidor)]


@pytest.mark.parametrize("nombre", ["web", "trabajar", "perfil", "tunel"])
def test_tareas_windows_sin_ventana(nombre):
    xml = inst.xml_windows(nombre, APP_CON_ESPACIOS, "PC\\cliente", Path("C:/Users/cliente/.bot-facebook"))
    minidom.parseString(xml.replace('encoding="UTF-16"', 'encoding="UTF-8"').encode())
    assert "pythonw.exe" in xml and f"-m bot {nombre}" in xml and "<LogonTrigger>" in xml


def test_tarea_windows_de_la_copia_es_diaria():
    xml = inst.xml_windows("copia", APP_CON_ESPACIOS, "PC\\cliente", Path("C:/datos/.bot-facebook"))
    minidom.parseString(xml.replace('encoding="UTF-16"', 'encoding="UTF-8"').encode())
    assert "<CalendarTrigger>" in xml and "<DaysInterval>1</DaysInterval>" in xml and "T03:30:00" in xml
    assert "<LogonTrigger>" not in xml and "pythonw.exe" in xml


def test_registrar_todo_en_mac_primero_web_y_espera_al_panel(sistema_falso, datos, servidor):
    inst.guardar_modo(datos, "todo", servidor)
    inst.registrar(APP_CON_ESPACIOS, datos, "darwin")
    pasos = [(a[1], a[-1].rsplit(".", 1)[-1]) if a[0] == "launchctl" else a[0] for a in sistema_falso]
    assert pasos[:3] == [("bootout", "web"), ("bootstrap", "plist"), "esperar_panel"]
    arrancados = [Path(a[-1]).stem.rsplit(".", 1)[-1] for a in sistema_falso if a[:2] == ("launchctl", "bootstrap")]
    assert arrancados == ["web", "trabajar", "perfil", "tunel", "agente", "despierto", "copia"]
    assert (servidor / "logs").is_dir()


def test_si_el_panel_no_responde_no_arranca_el_resto(monkeypatch, sistema_falso, datos, servidor):
    inst.guardar_modo(datos, "todo", servidor)
    monkeypatch.setattr(inst, "esperar_panel", lambda *a, **k: False)
    with pytest.raises(inst.ErrorTareas, match="no arranca"):
        inst.registrar(APP_CON_ESPACIOS, datos, "darwin")
    arrancados = [a for a in sistema_falso if a[:2] == ("launchctl", "bootstrap")]
    assert len(arrancados) == 1 and arrancados[0][-1].endswith("perfil.web.plist")


def test_registrar_todo_en_windows_la_copia_no_se_lanza_ya(sistema_falso, datos, servidor):
    inst.guardar_modo(datos, "todo", servidor)
    inst.registrar(APP_CON_ESPACIOS, datos, "win32")
    lanzadas = [a[3] for a in sistema_falso if a[:2] == ("schtasks", "/Run")]
    creadas = [a[4] for a in sistema_falso if a[:2] == ("schtasks", "/Create")]
    assert lanzadas == [f"BotFacebookPerfil-{n}" for n in ("web", "trabajar", "perfil", "tunel", "agente", "despierto")]
    assert creadas[-1] == "BotFacebookPerfil-copia" and creadas[0] == "BotFacebookPerfil-web"


def test_registrar_solo_algunos(sistema_falso, datos, servidor):
    inst.guardar_modo(datos, "todo", servidor)
    inst.registrar(APP_CON_ESPACIOS, datos, "darwin", ["web"])
    assert len([a for a in sistema_falso if a[:2] == ("launchctl", "bootstrap")]) == 1


def test_mostrar_en_modo_todo_no_toca_nada(sistema_falso, datos, servidor, capsys):
    inst.guardar_modo(datos, "todo", servidor)
    sistema_falso.clear()
    assert inst.mostrar("darwin") == 0 and inst.mostrar("win32") == 0
    salida = capsys.readouterr().out
    for nombre in inst.SERVICIOS_TODO:
        assert f"com.botfacebook.perfil.{nombre}" in salida and f"BotFacebookPerfil-{nombre}" in salida
    assert "todo en esta computadora" in salida and sistema_falso == []


# ---------------------------------------------------------------- el panel responde


class Respuesta(io.BytesIO):
    def __init__(self, cuerpo: bytes, status: int = 200):
        super().__init__(cuerpo)
        self.status = status


@pytest.mark.parametrize(("respuesta", "ok"), [
    (Respuesta(b'{"ok": true, "modo": "activo"}'), True),
    (Respuesta(b'{"ok": false}'), False),
    (Respuesta(b"<html>otro programa</html>"), False),
    (Respuesta(b'{"ok": true}', 503), False),
])
def test_panel_responde(respuesta, ok):
    urls = []

    def abrir(url, timeout):
        urls.append(url)
        return respuesta

    assert inst.panel_responde(abrir) is ok
    assert urls == ["http://127.0.0.1:8766/salud"]


def test_panel_apagado():
    def abrir(url, timeout):
        raise urllib.error.URLError("Connection refused")

    assert inst.panel_responde(abrir) is False


def test_esperar_panel_reintenta_hasta_que_responde(monkeypatch):
    respuestas_ = iter([OSError("aún no"), OSError("aún no"), Respuesta(b'{"ok": true}')])

    def abrir(url, timeout):
        r = next(respuestas_)
        if isinstance(r, Exception):
            raise r
        return r

    esperas = []
    monkeypatch.setattr(inst.time, "sleep", esperas.append)
    assert ESPERAR_PANEL(espera=60, pausa=2, abrir=abrir) is True and esperas == [2, 2]


def test_esperar_panel_se_rinde(monkeypatch):
    reloj = iter(range(0, 1000, 10))
    monkeypatch.setattr(inst.time, "monotonic", lambda: next(reloj))
    monkeypatch.setattr(inst.time, "sleep", lambda _s: None)

    def abrir(url, timeout):
        raise OSError("apagado")

    assert ESPERAR_PANEL(espera=30, pausa=2, abrir=abrir) is False


# ---------------------------------------------------------------- cloudflared


def test_archivo_de_cloudflared_por_sistema():
    assert inst.archivo_cloudflared("darwin", "arm64") == "cloudflared-darwin-arm64.tgz"
    assert inst.archivo_cloudflared("darwin", "x86_64") == "cloudflared-darwin-amd64.tgz"
    assert inst.archivo_cloudflared("win32", "AMD64") == "cloudflared-windows-amd64.exe"
    assert inst.URL_CLOUDFLARED.startswith("https://github.com/cloudflare/cloudflared/releases/")


def test_cloudflared_en_mac_desde_el_tgz(servidor):
    urls = []
    ruta = inst.instalar_cloudflared(servidor, "darwin", bajar_falso(tgz_con("cloudflared", MACHO), urls), "arm64")
    assert ruta == servidor / "bin" / "cloudflared" and ruta.read_bytes() == MACHO
    assert ruta.stat().st_mode & stat.S_IXUSR
    assert urls == ["https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-darwin-arm64.tgz"]
    assert [p.name for p in (servidor / "bin").iterdir()] == ["cloudflared"]  # sin temporales


def test_cloudflared_en_windows(servidor):
    ruta = inst.instalar_cloudflared(servidor, "win32", bajar_falso(EXE))
    assert ruta == servidor / "bin" / "cloudflared.exe" and ruta.read_bytes() == EXE


@pytest.mark.parametrize("contenido", [
    tgz_con("cloudflared", b"<html>error</html>"),  # no es un programa
    tgz_con("otro", MACHO),  # no trae cloudflared
    b"esto no es un tgz",
])
def test_cloudflared_malo_no_se_instala(servidor, contenido):
    with pytest.raises(inst.ErrorCloudflared):
        inst.instalar_cloudflared(servidor, "darwin", bajar_falso(contenido), "arm64")
    assert list((servidor / "bin").iterdir()) == []


def test_asegurar_cloudflared_sin_internet_avisa_y_sigue(servidor, capsys):
    assert inst.asegurar_cloudflared(servidor, "darwin", sin_internet) is False
    salida = capsys.readouterr().out
    assert "la Página no recibirá comentarios hasta que haya internet" in salida and "ACTUALIZAR" in salida


def test_asegurar_cloudflared_si_ya_esta_no_descarga(servidor):
    (servidor / "bin").mkdir()
    (servidor / "bin" / "cloudflared").write_bytes(MACHO)
    assert inst.asegurar_cloudflared(servidor, "darwin", sin_internet) is True


# ---------------------------------------------------------------- copia diaria


def _base_con_datos(servidor: Path) -> None:
    conn = db.preparar(sembrar=False)
    with conn:
        conn.execute("INSERT INTO contactos (user_id, usuario) VALUES ('psid-ana', 'Ana')")
    conn.close()


def test_copia_de_la_base_con_la_api_de_sqlite(servidor):
    _base_con_datos(servidor)
    (servidor / ".env").write_text("SECRETO=1\n", encoding="utf-8")
    abierta = db.conectar()  # el bot escribiendo a la vez (WAL)
    with abierta:
        abierta.execute("INSERT INTO contactos (user_id, usuario) VALUES ('psid-luis', 'Luis')")
    hecha = inst.copia_seguridad(servidor, ahora=datetime(2026, 12, 1, 3, 30))
    abierta.close()
    assert hecha == servidor / "copias" / "bot-2026-12-01_033000.db.gz"
    restaurada = servidor / "restaurada.db"
    restaurada.write_bytes(gzip.decompress(hecha.read_bytes()))
    conn = sqlite3.connect(restaurada)
    assert {f[0] for f in conn.execute("SELECT usuario FROM contactos")} == {"Ana", "Luis"}
    conn.close()
    env = servidor / "copias" / "env.ultimo"
    assert env.read_text(encoding="utf-8") == "SECRETO=1\n" and stat.S_IMODE(env.stat().st_mode) == 0o600
    assert sorted(p.name for p in (servidor / "copias").iterdir()) == [hecha.name, "env.ultimo"]


def test_copia_guarda_14_dias(servidor):
    _base_con_datos(servidor)
    copias = servidor / "copias"
    copias.mkdir()
    ahora = datetime(2026, 12, 20, 3, 30)
    vieja, reciente, otra = copias / "bot-vieja.db.gz", copias / "bot-reciente.db.gz", copias / "no-tocar.txt"
    for archivo, dias in ((vieja, 15), (reciente, 13), (otra, 40)):
        archivo.write_bytes(b"x")
        momento = (ahora - timedelta(days=dias)).timestamp()
        os.utime(archivo, (momento, momento))
    inst.copia_seguridad(servidor, ahora=ahora)
    assert not vieja.exists() and reciente.exists() and otra.exists()


def test_copia_sin_base(servidor, capsys):
    assert inst.main(["copia", "--datos", str(servidor)]) == 1
    assert "No se pudo hacer la copia" in capsys.readouterr().err


def test_orden_copia(servidor, capsys):
    _base_con_datos(servidor)
    assert inst.main(["copia", "--datos", str(servidor)]) == 0
    assert "Copia hecha" in capsys.readouterr().out


def test_orden_copia_lee_la_carpeta_del_modo(datos, servidor):
    _base_con_datos(servidor)
    inst.guardar_modo(datos, "todo", servidor)
    assert inst.main(["copia"]) == 0 and len(list((servidor / "copias").glob("bot-*.db.gz"))) == 1


# ---------------------------------------------------------------- vinculación automática


def test_vincular_local_crea_el_codigo_y_hace_el_alta(datos, servidor, capsys):
    db.preparar(sembrar=False).close()
    enviar = panel_local()
    assert inst.vincular_local(datos, respuestas(), enviar) == "http://127.0.0.1:8766"
    url, cuerpo = enviar.enviados[0]
    assert url == "http://127.0.0.1:8766/api/perfil/alta"
    panel, token = inst.leer_vinculo(datos)
    assert panel == "http://127.0.0.1:8766" and vinculo.token_valido(token)
    salida = capsys.readouterr().out
    assert cuerpo["codigo"] not in salida and token not in salida
    assert not vinculo.codigo_vigente(db.conectar(), datetime.now(UTC))  # ya usado
    assert cuerpo["codigo"] not in (datos / "agente.env").read_text(encoding="utf-8")


def test_vincular_local_si_ya_estaba_no_la_rehace(datos, servidor):
    db.preparar(sembrar=False).close()
    inst.vincular_local(datos, respuestas(), panel_local())
    antes = inst.leer_vinculo(datos)
    enviar = panel_local()
    preguntar = respuestas("")
    assert inst.vincular_local(datos, preguntar, enviar) == "http://127.0.0.1:8766"
    assert enviar.enviados == [] and inst.leer_vinculo(datos) == antes and len(preguntar.preguntas) == 1


def test_vincular_local_otra_vez_si_se_pide(datos, servidor):
    db.preparar(sembrar=False).close()
    inst.vincular_local(datos, respuestas(), panel_local())
    antes = inst.leer_vinculo(datos)
    assert inst.vincular_local(datos, respuestas("s"), panel_local()) == "http://127.0.0.1:8766"
    assert inst.leer_vinculo(datos) != antes and not vinculo.token_valido(antes[1])


def test_vincular_local_rehace_si_el_panel_ya_no_conoce_el_token(datos, servidor):
    """Venía de un VPS, o se borró la carpeta del servidor: se vincula otra vez sin preguntar."""
    db.preparar(sembrar=False).close()
    inst.guardar_vinculo(datos, "https://bot.salvaje.com", "v" * 40)
    preguntar = respuestas()
    assert inst.vincular_local(datos, preguntar, panel_local()) == "http://127.0.0.1:8766"
    assert preguntar.preguntas == [] and inst.leer_vinculo(datos)[0] == "http://127.0.0.1:8766"


def test_vincular_local_si_el_alta_falla(datos, servidor, capsys):
    db.preparar(sembrar=False).close()
    assert inst.vincular_local(datos, respuestas(), lambda url, cuerpo: (401, {})) is None
    assert inst.leer_vinculo(datos) is None and "código" in capsys.readouterr().out


# ---------------------------------------------------------------- instalar en modo todo


@pytest.fixture
def instalacion(monkeypatch):
    hechos = []
    monkeypatch.setattr(inst, "ruta_chrome", lambda app=None, sistema=None: Path("/chrome"))

    def registrar(app, datos, sistema=None, nombres=None):
        hechos.append(("registrar", app, tuple(nombres or ())))
        if nombres and "web" in nombres:
            db.preparar().close()  # lo que hace «web» al arrancar

    monkeypatch.setattr(inst, "registrar", registrar)
    monkeypatch.setattr(inst, "parar", lambda nombre, sistema=None: hechos.append(("parar", nombre)))
    monkeypatch.setattr(inst, "iniciar_sesion", lambda datos, preguntar=None: hechos.append(("sesion",)) or 0)
    return hechos


def test_instalar_todo_en_mac(instalacion, sistema_falso, datos, servidor, capsys):
    enviar = panel_local()
    preguntar = respuestas("", "s")
    assert inst.instalar(preguntar, enviar, "darwin", bajar_falso(tgz_con("cloudflared", MACHO))) == 0
    resto = ("trabajar", "perfil", "tunel", "agente", "despierto", "copia")
    # 11 dic: todo registrado ANTES de entrar en Facebook. Si la persona cierra el instalador en ese paso (o Chrome
    # no se cierra), el bot ya está completo: antes se quedaba solo el panel, sin Página ni perfil.
    assert instalacion == [("registrar", inst.APP, ("web",)), ("registrar", inst.APP, resto), ("sesion",)]
    assert inst.leer_modo(datos) == {"modo": "todo", "datos_servidor": str(servidor)}
    assert inst.leer_vinculo(datos)[0] == "http://127.0.0.1:8766"
    assert (servidor / "bin" / "cloudflared").is_file()
    assert inst.leer_versiones(datos)["actual"] == str(inst.APP)
    acceso = Path(os.environ["HOME"]) / "Desktop" / "Panel del bot de Facebook.webloc"
    assert plistlib.loads(acceso.read_bytes())["URL"] == "http://127.0.0.1:8766"
    assert (Path(os.environ["HOME"]) / "Desktop" / "Iniciar sesión de Facebook del bot.command").is_file()
    assert ("navegador",) in sistema_falso  # se abre el panel al terminar
    salida = capsys.readouterr().out
    assert enviar.enviados[0][1]["codigo"] not in salida and inst.leer_vinculo(datos)[1] not in salida
    assert "contraseña del panel" in salida and "No cierres la ventana de Chrome del bot" in salida
    assert "Iniciar sesión automáticamente" in salida and "No apagues esta computadora" in salida
    assert "Dirección del panel" not in " ".join(preguntar.preguntas)  # ni dirección ni código


def test_instalar_todo_en_windows_sin_abrir_facebook(instalacion, datos, servidor):
    assert inst.instalar(respuestas("1", "n"), panel_local(), "win32", bajar_falso(EXE)) == 0
    assert [h[0] for h in instalacion] == ["registrar", "registrar"]
    acceso = Path(os.environ["HOME"]) / "Desktop" / "Panel del bot de Facebook.url"
    assert "URL=http://127.0.0.1:8766" in acceso.read_text(encoding="utf-8")
    assert (servidor / "bin" / "cloudflared.exe").is_file()


def test_instalar_todo_cerrado_al_entrar_en_facebook_deja_el_bot_completo(monkeypatch, instalacion, datos,
                                                                          servidor):
    """11 dic (Windows del cliente: solo el panel funcionaba). Si el paso de Facebook no vuelve (la persona cierra
    el instalador, Chrome no se cierra…), todo lo demás ya está registrado."""
    def cerrado(datos, preguntar=None):
        raise KeyboardInterrupt  # la ventana del instalador se cierra aquí

    monkeypatch.setattr(inst, "iniciar_sesion", cerrado)
    with pytest.raises(KeyboardInterrupt):
        inst.instalar(respuestas("1", "s"), panel_local(), "win32", bajar_falso(EXE))
    registrados = {n for h in instalacion if h[0] == "registrar" for n in h[2]}
    assert {"web", "trabajar", "perfil", "tunel", "agente"} <= registrados


def test_instalar_todo_sin_internet_para_cloudflared_sigue(instalacion, datos, servidor, capsys):
    assert inst.instalar(respuestas("", "n"), panel_local(), "darwin", sin_internet) == 0
    assert len(instalacion) == 2 and not (servidor / "bin" / "cloudflared").exists()
    assert "la Página no recibirá comentarios hasta que haya internet" in capsys.readouterr().out


def test_instalar_todo_si_el_panel_no_arranca(monkeypatch, instalacion, datos, servidor, capsys):
    def falla(app, datos, sistema=None, nombres=None):
        instalacion.append(("registrar", nombres))
        raise inst.ErrorTareas("El panel del bot no arranca (no responde en http://127.0.0.1:8766).")

    monkeypatch.setattr(inst, "registrar", falla)
    enviar = panel_local()
    assert inst.instalar(respuestas(""), enviar, "darwin", sin_internet) == 1
    assert instalacion == [("registrar", ["web"])] and enviar.enviados == []
    assert inst.leer_vinculo(datos) is None and inst.leer_versiones(datos) == {}
    assert "no arranca" in capsys.readouterr().out


def test_instalar_todo_si_no_se_puede_vincular(instalacion, datos, servidor, capsys):
    assert inst.instalar(respuestas(""), lambda u, c: (500, {}), "darwin", sin_internet) == 1
    assert [h[2] for h in instalacion] == [("web",)]  # el resto no se registra
    assert "No se pudo vincular" in capsys.readouterr().out


def test_reinstalar_todo_para_lo_de_antes_y_no_rehace_el_vinculo(instalacion, datos, servidor):
    assert inst.instalar(respuestas("", "n"), panel_local(), "darwin", sin_internet) == 0
    antes = inst.leer_vinculo(datos)
    instalacion.clear()
    enviar = panel_local()
    assert inst.instalar(respuestas("", "", "n"), enviar, "darwin", sin_internet) == 0
    resto = ("trabajar", "perfil", "tunel", "agente", "despierto", "copia")
    # D5: lo de antes se para justo antes de registrar el resto (paso 7), no en el paso 4.
    assert instalacion[-7:] == [("parar", n) for n in resto] + [("registrar", inst.APP, resto)]
    assert instalacion[0] == ("registrar", inst.APP, ("web",))
    assert enviar.enviados == [] and inst.leer_vinculo(datos) == antes


def test_reinstalar_todo_cortada_a_medias_no_deja_el_bot_parado(instalacion, datos, servidor, capsys):
    """D5: si la vinculación falla (o la persona cierra la ventana antes del paso 7), nada de lo de antes se ha
    parado: el bot sigue trabajando con la versión que tenía."""
    assert inst.instalar(respuestas("", "n"), panel_local(), "darwin", sin_internet) == 0
    inst.borrar_vinculo(datos)
    instalacion.clear()
    assert inst.instalar(respuestas(""), lambda u, c: (500, {}), "darwin", sin_internet) == 1
    assert [h for h in instalacion if h[0] == "parar"] == []
    assert "No se pudo vincular" in capsys.readouterr().out


def test_reinstalar_todo_sobre_una_version_sin_modo_todo_no_la_guarda_como_anterior(instalacion, datos, servidor,
                                                                                      tmp_path):
    """D4: la versión de antes (solo perfil, sin bot/tunel.py) no sirve para volver atrás en modo «todo»."""
    vieja = tmp_path / "BOT-FACEBOOK-APP-0.0.9"
    (vieja / "bot").mkdir(parents=True)
    inst.guardar_versiones(datos, vieja, None)
    assert inst.instalar(respuestas("", "n"), panel_local(), "darwin", sin_internet) == 0
    assert inst.leer_versiones(datos) == {"actual": str(inst.APP)}


def test_pasar_de_todo_a_solo_perfil_quita_el_panel_local(instalacion, sistema_falso, datos, servidor):
    assert inst.instalar(respuestas("", "n"), panel_local(), "darwin", sin_internet) == 0
    sistema_falso.clear()

    def vps(url, cuerpo):
        return 200, {"token": "p" * 40}

    assert inst.instalar(respuestas("2", "bot.salvaje.com", "ABCD-1234", "n"), vps, "darwin") == 0
    quitados = [a[2].rsplit(".", 1)[-1] for a in sistema_falso if a[:2] == ("launchctl", "bootout")]
    assert quitados == ["trabajar", "perfil", "tunel", "copia", "web"]
    assert inst.leer_modo(datos) == {"modo": "perfil"}
    assert inst.leer_vinculo(datos) == ("https://bot.salvaje.com", "p" * 40)
    assert (servidor / "bot.db").is_file()  # los datos se quedan


def test_instalar_solo_perfil_guarda_el_modo(instalacion, datos):
    assert inst.instalar(respuestas("2", "bot.salvaje.com", "ABCD-1234", "n"),
                         lambda u, c: (200, {"token": "p" * 40}), "darwin") == 0
    assert inst.leer_modo(datos) == {"modo": "perfil"}


# ---------------------------------------------------------------- desinstalar en modo todo


def _instalado_todo(datos, servidor):
    _base_con_datos(servidor)
    (servidor / ".env").write_text("PANEL=1\n", encoding="utf-8")
    inst.guardar_modo(datos, "todo", servidor)
    inst.guardar_vinculo(datos, "http://127.0.0.1:8766", "t" * 40)
    inst.accesos_directos(APP_CON_ESPACIOS, "http://127.0.0.1:8766", "darwin")


def test_desinstalar_todo_por_defecto_no_borra_la_base(monkeypatch, sistema_falso, datos, servidor, capsys):
    monkeypatch.setattr(inst, "cerrar_chrome_del_bot", lambda p, s=None: None)
    _instalado_todo(datos, servidor)
    preguntar = respuestas("n", "")
    assert inst.desinstalar(preguntar, "darwin") == 0
    quitados = [a[2].rsplit(".", 1)[-1] for a in sistema_falso if a[:2] == ("launchctl", "bootout")]
    assert quitados == ["trabajar", "perfil", "tunel", "agente", "despierto", "copia", "web"]
    assert (servidor / "bot.db").is_file() and (servidor / ".env").is_file()  # los leads nunca se pierden
    assert not (datos / "modo.json").exists() and not (datos / "agente.env").exists()
    assert "BORRAR" in preguntar.preguntas[1]
    assert str(servidor) in capsys.readouterr().out


def test_desinstalar_todo_un_si_no_basta_para_borrar_la_base(monkeypatch, datos, servidor):
    monkeypatch.setattr(inst, "cerrar_chrome_del_bot", lambda p, s=None: None)
    _instalado_todo(datos, servidor)
    assert inst.desinstalar(respuestas("s", "s"), "darwin") == 0
    assert (servidor / "bot.db").is_file()


def test_desinstalar_todo_borrando_la_base(monkeypatch, datos, servidor):
    monkeypatch.setattr(inst, "cerrar_chrome_del_bot", lambda p, s=None: None)
    _instalado_todo(datos, servidor)
    assert inst.desinstalar(respuestas("s", "borrar"), "darwin") == 0
    assert not servidor.exists() and not datos.exists()


def test_nunca_se_borra_la_casa(monkeypatch, datos):
    casa = Path(os.environ["HOME"])
    (casa / "bot.db").write_text("")
    assert inst._se_puede_borrar(casa) is False


# ---------------------------------------------------------------- actualizar en modo todo


def _con_modo_todo(app: Path) -> None:
    """Una versión que sabe trabajar en modo «todo»: trae bot/tunel.py y su instalador tiene la orden `copia`."""
    (app / "bot" / "agente").mkdir(parents=True, exist_ok=True)
    (app / "bot" / "tunel.py").write_text("", encoding="utf-8")
    (app / "bot" / "agente" / "instalador.py").write_text(
        'parser.add_argument("orden", choices=["instalar", "desinstalar", "copia"])\n', encoding="utf-8")


def _sin_modo_todo(app: Path) -> None:
    (app / "bot" / "tunel.py").unlink()


@pytest.fixture
def entorno_todo(tmp_path, monkeypatch, datos, servidor):
    raiz = inst.carpeta_programas()
    vieja = raiz / "BOT-FACEBOOK-APP-0.1.0-20261101-100000"
    nueva = raiz / "BOT-FACEBOOK-APP-0.2.0-20261201-100000"
    for app in (vieja, nueva):
        python = inst.python_venv(app)
        python.parent.mkdir(parents=True, exist_ok=True)
        python.write_text("")
        _con_modo_todo(app)
    inst.guardar_versiones(datos, vieja, None)
    _instalado_todo(datos, servidor)
    hechos = []
    monkeypatch.setattr(inst, "registrar", lambda app, d, sistema=None: hechos.append(("registrar", app)))
    monkeypatch.setattr(inst, "parar", lambda nombre, sistema=None: hechos.append(("parar", nombre)))
    return {"vieja": vieja, "nueva": nueva, "hechos": hechos}


def test_actualizar_todo_para_todos_copia_la_base_y_baja_cloudflared(entorno_todo, datos, servidor):
    urls = []
    assert act.cambiar_a(entorno_todo["nueva"], datos, "darwin", bajar_falso(tgz_con("cloudflared", MACHO), urls)) == 0
    paradas = [h[1] for h in entorno_todo["hechos"] if h[0] == "parar"]
    assert paradas == ["trabajar", "perfil", "tunel", "agente", "despierto", "copia", "web"]
    assert entorno_todo["hechos"][-1] == ("registrar", entorno_todo["nueva"])
    assert len(list((servidor / "copias").glob("bot-*-antes-de-actualizar.db.gz"))) == 1
    assert (servidor / "bin" / "cloudflared").is_file() and len(urls) == 1
    assert inst.leer_versiones(datos) == {"actual": str(entorno_todo["nueva"]), "anterior": str(entorno_todo["vieja"])}
    acceso = Path(os.environ["HOME"]) / "Desktop" / "Panel del bot de Facebook.webloc"
    assert plistlib.loads(acceso.read_bytes())["URL"] == "http://127.0.0.1:8766"


def test_actualizar_todo_sin_internet_para_cloudflared_sigue(entorno_todo, datos, servidor, capsys):
    assert act.cambiar_a(entorno_todo["nueva"], datos, "darwin", sin_internet) == 0
    assert "ACTUALIZAR lo vuelve a intentar" in capsys.readouterr().out


def test_restaurar_todo_con_base_mas_nueva_se_queda_la_que_habia(monkeypatch, entorno_todo, datos, capsys):
    act.cambiar_a(entorno_todo["nueva"], datos, "darwin", sin_internet)

    def registrar(app, d, sistema=None):
        entorno_todo["hechos"].append(("registrar", app))
        if app == entorno_todo["vieja"]:
            raise inst.ErrorTareas("El panel del bot no arranca (no responde en http://127.0.0.1:8766).")

    monkeypatch.setattr(inst, "registrar", registrar)
    assert act.restaurar(datos, "darwin") == 1
    assert entorno_todo["hechos"][-2:] == [("registrar", entorno_todo["vieja"]), ("registrar", entorno_todo["nueva"])]
    assert inst.leer_versiones(datos)["actual"] == str(entorno_todo["nueva"])
    assert "La base y los leads no se han tocado" in capsys.readouterr().out


def test_actualizar_modo_perfil_no_toca_nada_del_servidor(monkeypatch, tmp_path, datos, servidor):
    raiz = inst.carpeta_programas()
    nueva = raiz / "BOT-FACEBOOK-APP-0.2.0-x"
    python = inst.python_venv(nueva)
    python.parent.mkdir(parents=True)
    python.write_text("")
    hechos = []
    monkeypatch.setattr(inst, "registrar", lambda app, d, sistema=None: hechos.append(("registrar", app)))
    monkeypatch.setattr(inst, "parar", lambda nombre, sistema=None: hechos.append(("parar", nombre)))
    assert act.cambiar_a(nueva, datos, "darwin", sin_internet) == 0
    assert hechos == [("parar", "agente"), ("parar", "despierto"), ("registrar", nueva)]
    assert not (servidor / "copias").exists() and not (servidor / "bin").exists()


# ---------------------------------------------------------------- la base se pone al día sola


def test_base_vieja_con_varios_servicios_arrancando_a_la_vez(servidor):
    """«trabajar» o «perfil» pueden arrancar antes que «web» con la base de la versión anterior: los tres llaman a
    db.preparar y la migración va en una sola transacción. Nadie la repite ni la deja a medias."""
    conn = sqlite3.connect(servidor / "bot.db")
    for sentencia in db._sentencias(db.MIGRACIONES[0]):
        conn.execute(sentencia)
    conn.execute("PRAGMA user_version = 1")
    conn.commit()
    conn.close()
    errores = []

    def arrancar():
        try:
            db.preparar().close()
        except Exception as e:  # noqa: BLE001
            errores.append(e)

    hilos = [threading.Thread(target=arrancar) for _ in range(3)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    assert errores == []
    conn = sqlite3.connect(servidor / "bot.db")
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION_ESQUEMA
    conn.close()


# ---------------------------------------------------------------- D4: volver atrás a una versión sin modo «todo»


def test_esta_version_soporta_el_modo_todo():
    assert inst.soporta_modo_todo(inst.APP)


def test_restaurar_todo_a_una_version_sin_modo_todo_no_se_hace(entorno_todo, datos, capsys):
    assert act.cambiar_a(entorno_todo["nueva"], datos, "darwin", sin_internet) == 0
    _sin_modo_todo(entorno_todo["vieja"])  # (o una versión guardada antes de existir este modo)
    entorno_todo["hechos"].clear()
    assert act.restaurar(datos, "darwin") == 1
    assert entorno_todo["hechos"] == []  # no se para nada
    assert inst.leer_versiones(datos)["actual"] == str(entorno_todo["nueva"])
    assert "no sabe trabajar con todo el bot en esta computadora" in capsys.readouterr().out


def test_restaurar_todo_si_el_instalador_no_tiene_copia(entorno_todo, datos):
    assert act.cambiar_a(entorno_todo["nueva"], datos, "darwin", sin_internet) == 0
    (entorno_todo["vieja"] / "bot" / "agente" / "instalador.py").write_text(
        'parser.add_argument("orden", choices=["instalar", "desinstalar"])\n', encoding="utf-8")
    entorno_todo["hechos"].clear()
    assert act.restaurar(datos, "darwin") == 1 and entorno_todo["hechos"] == []


def test_actualizar_todo_no_guarda_como_anterior_una_version_sin_modo_todo(entorno_todo, datos):
    _sin_modo_todo(entorno_todo["vieja"])
    assert act.cambiar_a(entorno_todo["nueva"], datos, "darwin", sin_internet) == 0
    assert inst.leer_versiones(datos) == {"actual": str(entorno_todo["nueva"])}


def test_actualizar_modo_perfil_no_mira_el_modo_todo(monkeypatch, datos, servidor):
    raiz = inst.carpeta_programas()
    vieja, nueva = raiz / "BOT-FACEBOOK-APP-0.1.0-x", raiz / "BOT-FACEBOOK-APP-0.2.0-x"
    for app in (vieja, nueva):
        python = inst.python_venv(app)
        python.parent.mkdir(parents=True)
        python.write_text("")
    inst.guardar_versiones(datos, vieja, None)
    monkeypatch.setattr(inst, "registrar", lambda app, d, sistema=None: None)
    monkeypatch.setattr(inst, "parar", lambda nombre, sistema=None: None)
    assert act.cambiar_a(nueva, datos, "darwin", sin_internet) == 0
    assert inst.leer_versiones(datos) == {"actual": str(nueva), "anterior": str(vieja)}


# ---------------------------------------------------------------- D7: la firma de cloudflared


def _ejecutar(*respuestas):
    """codesign / PowerShell falsos: devuelven `respuestas` en orden y apuntan las órdenes."""
    pendientes = list(respuestas)
    ordenes = []

    def ejecutar(orden, **_k):
        ordenes.append(list(orden))
        r = pendientes.pop(0)
        if isinstance(r, Exception):
            raise r
        codigo, salida, errores = r
        return subprocess.CompletedProcess(orden, codigo, salida, errores)

    ejecutar.ordenes = ordenes
    return ejecutar


def test_firma_mac_buena(tmp_path):
    programa = tmp_path / "cloudflared"
    ejecutar = _ejecutar((0, "", ""), (0, "", f"Identifier=cloudflared\nTeamIdentifier={inst.EQUIPO_CLOUDFLARE_MAC}\n"))
    inst.verificar_firma(programa, "darwin", ejecutar)
    assert ejecutar.ordenes[0] == ["codesign", "--verify", "--strict", str(programa)]
    assert ejecutar.ordenes[1][:2] == ["codesign", "-dv"]


@pytest.mark.parametrize("respuestas", [
    [(1, "", "code object is not signed at all")],  # sin firma
    [(0, "", ""), (0, "", "Identifier=cloudflared\nTeamIdentifier=OTROEQUIPO\n")],  # firmado por otro
    [(0, "", ""), (0, "", "Identifier=cloudflared\nTeamIdentifier=not set\n")],  # firma ad hoc
    [FileNotFoundError("codesign")],  # sin codesign: no se puede comprobar
], ids=["sin-firma", "otro-equipo", "ad-hoc", "sin-codesign"])
def test_firma_mac_mala(tmp_path, respuestas):
    with pytest.raises(inst.ErrorCloudflared):
        inst.verificar_firma(tmp_path / "cloudflared", "darwin", _ejecutar(*respuestas))


def test_firma_windows_buena(tmp_path):
    programa = tmp_path / "cloudflared.exe"
    ejecutar = _ejecutar((0, 'Valid\nCN="Cloudflare, Inc.", O="Cloudflare, Inc.", L=San Francisco, C=US\n', ""))
    inst.verificar_firma(programa, "win32", ejecutar)
    [orden] = ejecutar.ordenes
    assert orden[0] == "powershell" and "Get-AuthenticodeSignature" in orden[-1]
    assert str(programa) not in orden[-1]  # la ruta va por el entorno, nunca pegada en la orden


@pytest.mark.parametrize("salida", [
    "NotSigned\n\n",
    'HashMismatch\nCN="Cloudflare, Inc.", O="Cloudflare, Inc."\n',
    'Valid\nCN=Otra Empresa, O=Otra Empresa, C=US\n',
    'Valid\nCN=Cloudflare Falso, O=Pirata, C=US\n',
])
def test_firma_windows_mala(tmp_path, salida):
    with pytest.raises(inst.ErrorCloudflared):
        inst.verificar_firma(tmp_path / "cloudflared.exe", "win32", _ejecutar((0, salida, "")))


def test_cloudflared_sin_firma_buena_no_se_instala(monkeypatch, servidor):
    monkeypatch.setattr(inst, "_ejecutar_firma", _ejecutar((1, "", "code object is not signed at all")))
    with pytest.raises(inst.ErrorCloudflared):
        inst.instalar_cloudflared(servidor, "darwin", bajar_falso(tgz_con("cloudflared", MACHO)), "arm64")
    assert not (servidor / "bin" / "cloudflared").exists() and list((servidor / "bin").iterdir()) == []


def test_instalar_todo_con_cloudflared_sin_firma_avisa_y_sigue(monkeypatch, instalacion, datos, servidor, capsys):
    monkeypatch.setattr(inst, "_ejecutar_firma", _ejecutar((0, "NotSigned\n\n", "")))
    assert inst.instalar(respuestas("", "n"), panel_local(), "win32", bajar_falso(EXE)) == 0
    assert not (servidor / "bin" / "cloudflared.exe").exists()
    salida = capsys.readouterr().out
    assert "firma" in salida and "la Página no recibirá comentarios" in salida
