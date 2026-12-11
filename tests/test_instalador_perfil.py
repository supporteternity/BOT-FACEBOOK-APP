"""Instalador del agente del perfil (bot/agente/instalador.py). Adaptado de tests/test_instalador.py de TikTok.

Nada toca el sistema de verdad: HOME, LOCALAPPDATA y la carpeta de datos van a carpetas temporales, y launchctl,
schtasks y la red se sustituyen por falsos. El módulo se carga por su ruta (importlib): `bot/agente/__init__.py`
es de otra fase y aquí no hace falta.
"""

import importlib.util
import os
import plistlib
import shutil
import signal
import stat
import subprocess
import sys
from pathlib import Path
from xml.dom import minidom

import pytest

APP = Path(__file__).resolve().parents[1]
APP_CON_ESPACIOS = Path("/Users/cliente/Applications/Bot Facebook Perfil/BOT-FACEBOOK-APP-20261201-100000")
TOKEN = "t" * 20 + "SECRETO-NO-SALE" + "x" * 20
CODIGO = "ABCD-1234"


def cargar(nombre: str):
    clave = f"bot.agente.{nombre}"
    if clave not in sys.modules:
        spec = importlib.util.spec_from_file_location(clave, APP / "bot" / "agente" / f"{nombre}.py")
        modulo = importlib.util.module_from_spec(spec)
        sys.modules[clave] = modulo
        spec.loader.exec_module(modulo)
    return sys.modules[clave]


inst = cargar("instalador")


@pytest.fixture(autouse=True)
def sistema_falso(tmp_path, monkeypatch):
    """Casa, LOCALAPPDATA y datos en temporales; launchctl y schtasks apuntan lo que se les pide y no hacen nada."""
    casa = tmp_path / "casa con espacios"
    casa.mkdir()
    monkeypatch.setenv("HOME", str(casa))
    monkeypatch.setenv("LOCALAPPDATA", str(casa / "AppData" / "Local"))
    monkeypatch.setenv(inst.VAR_CARPETA_DATOS, str(tmp_path / "datos"))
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
    return llamadas


@pytest.fixture
def datos():
    return inst.carpeta_datos(crear=True)


def respuestas(*valores):
    pendientes = list(valores)
    preguntas = []

    def preguntar(texto):
        preguntas.append(texto)
        return pendientes.pop(0)

    preguntar.preguntas = preguntas
    return preguntar


def vps_falso(estado=200, cuerpo=None):
    enviados = []

    def enviar(url, datos):
        enviados.append((url, datos))
        return estado, cuerpo if cuerpo is not None else {"token": TOKEN}

    enviar.enviados = enviados
    return enviar


# ---------------------------------------------------------------- servicios: Mac


def test_plist_del_agente_arranca_al_iniciar_sesion_y_se_reinicia(tmp_path):
    d = plistlib.loads(inst.plist_mac("agente", APP_CON_ESPACIOS, tmp_path / "logs"))
    assert d["Label"] == "com.botfacebook.perfil.agente"
    assert d["RunAtLoad"] is True and d["KeepAlive"] is True  # si el vigilante lo cierra por colgado, vuelve
    assert d["ProgramArguments"] == [str(APP_CON_ESPACIOS / ".venv/bin/python"), "-m", "bot", "agente"]
    assert d["WorkingDirectory"] == str(APP_CON_ESPACIOS)
    assert d["StandardErrorPath"] == str(tmp_path / "logs" / "agente.errores.log")


def test_plist_despierto_usa_caffeinate():
    d = plistlib.loads(inst.plist_mac("despierto", APP_CON_ESPACIOS, Path("/tmp")))
    assert d["Label"] == "com.botfacebook.perfil.despierto"
    assert d["ProgramArguments"] == ["/usr/bin/caffeinate", "-i"] and d["KeepAlive"] is True


def test_nombres_distintos_del_bot_de_tiktok():
    """El cliente puede tener los dos bots en la misma computadora: nada se pisa."""
    assert "bottiktok" not in inst.PREFIJO_MAC and "TikTok" not in inst.PREFIJO_WIN
    assert inst.ACCESO_PANEL != "Panel del bot" and inst.ACCESO_SESION != "Iniciar sesión del bot"
    assert inst.NOMBRE == "Bot Facebook Perfil"


def test_mover_la_carpeta_regenera_las_rutas():
    otra = Path("/Volumes/Otro disco/bot")
    a = inst.plist_mac("agente", APP_CON_ESPACIOS, Path("/tmp"))
    b = inst.plist_mac("agente", otra, Path("/tmp"))
    assert str(otra).encode() in b and str(APP_CON_ESPACIOS).encode() not in b and a != b


def test_registrar_mac_escribe_los_plists_y_usa_launchctl(sistema_falso, datos):
    rutas = inst.registrar_mac(APP_CON_ESPACIOS, datos / "logs")
    casa = Path(os.environ["HOME"])
    assert rutas == [casa / "Library/LaunchAgents/com.botfacebook.perfil.agente.plist",
                     casa / "Library/LaunchAgents/com.botfacebook.perfil.despierto.plist"]
    assert all(r.is_file() for r in rutas)
    assert [a[1] for a in sistema_falso] == ["bootout", "bootstrap", "bootout", "bootstrap"]
    assert sistema_falso[0][2] == "gui/501/com.botfacebook.perfil.agente"


def test_bootstrap_reintenta_si_launchd_aun_no_solto_el_servicio(monkeypatch):
    codigos = iter([5, 5, 0])
    llamadas = []

    def falso(*a):
        llamadas.append(a)
        return subprocess.CompletedProcess(a, next(codigos))

    monkeypatch.setattr(inst, "_launchctl", falso)
    inst.arrancar("agente", "darwin")
    assert len(llamadas) == 3


def test_bootstrap_que_nunca_funciona_lanza_el_error(monkeypatch):
    monkeypatch.setattr(inst, "_launchctl", lambda *a: subprocess.CompletedProcess(a, 5, "", "Input/output error"))
    with pytest.raises(subprocess.CalledProcessError):
        inst.arrancar("agente", "darwin")


def test_quitar_servicios_mac_borra_los_plists(sistema_falso, datos):
    inst.registrar_mac(APP_CON_ESPACIOS, datos / "logs")
    sistema_falso.clear()
    inst.quitar_servicios("darwin")
    assert [a[1] for a in sistema_falso] == ["bootout", "bootout"]
    assert not list((Path(os.environ["HOME"]) / "Library/LaunchAgents").iterdir())


# ---------------------------------------------------------------- servicios: Windows


def _xml_valido(xml: str) -> None:
    minidom.parseString(xml.replace('encoding="UTF-16"', 'encoding="UTF-8"').encode())


def test_xml_windows_del_agente():
    app = Path("C:/Users/Begoña/AppData/Local/Programs/Bot Facebook Perfil/BOT-FACEBOOK-APP-1")
    xml = inst.xml_windows("agente", app, usuario="EQUIPO\\Begoña")
    _xml_valido(xml)
    assert "<LogonTrigger>" in xml and "<Interval>PT1M</Interval>" in xml and "<ExecutionTimeLimit>PT0S" in xml
    assert "<MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>" in xml
    assert xml.count("<UserId>EQUIPO\\Begoña</UserId>") == 2
    assert "pythonw.exe&quot;" not in xml and 'pythonw.exe"</Command>' in xml  # ruta entre comillas
    assert "<Arguments>-m bot agente</Arguments>" in xml


def test_xml_windows_despierto_lleva_la_ruta_entre_comillas():
    app = Path("C:/Users/Ana/Mis Cosas/BOT-FACEBOOK-APP-1")
    xml = inst.xml_windows("despierto", app, usuario="Ana")
    _xml_valido(xml)
    ruta = str(app / "bot" / "agente" / "instalador.py")
    assert f"<Arguments>&quot;{ruta}&quot; despierto</Arguments>" in xml or f'<Arguments>"{ruta}" despierto' in xml


def test_registrar_windows_crea_y_arranca_las_dos_tareas(sistema_falso, datos):
    rutas = inst.registrar_windows(Path("C:/bot"), datos)
    assert [r.name for r in rutas] == ["tarea-agente.xml", "tarea-despierto.xml"]
    assert rutas[0].read_bytes()[:2] in (b"\xff\xfe", b"\xfe\xff")  # UTF-16, como pide schtasks
    hechas = [a[1:] for a in sistema_falso]
    assert ("/Create", "/F", "/TN", "BotFacebookPerfil-agente", "/XML", str(rutas[0])) in hechas
    assert ("/Run", "/TN", "BotFacebookPerfil-despierto") in hechas


def test_windows_parar_desactiva_y_arrancar_reactiva(sistema_falso):
    inst.parar("agente", "win32")
    inst.arrancar("agente", "win32")
    assert [a[1:] for a in sistema_falso] == [
        ("/Change", "/TN", "BotFacebookPerfil-agente", "/DISABLE"), ("/End", "/TN", "BotFacebookPerfil-agente"),
        ("/Change", "/TN", "BotFacebookPerfil-agente", "/ENABLE"), ("/Run", "/TN", "BotFacebookPerfil-agente")]


def test_quitar_servicios_windows_borra_las_tareas(sistema_falso):
    inst.quitar_servicios("win32")
    hechas = [a[1:] for a in sistema_falso]
    assert ("/Delete", "/TN", "BotFacebookPerfil-agente", "/F") in hechas
    assert ("/Delete", "/TN", "BotFacebookPerfil-despierto", "/F") in hechas


def test_error_de_schtasks_se_explica(monkeypatch):
    # El fixture sustituye `_schtasks`: aquí se usa la función del archivo, con un `subprocess.run` falso.
    spec = importlib.util.spec_from_file_location("instalador_suelto", APP / "bot" / "agente" / "instalador.py")
    suelto = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(suelto)
    monkeypatch.setattr(suelto.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "ERROR: Acceso denegado."))
    with pytest.raises(suelto.ErrorTareas, match="Acceso denegado"):
        suelto._schtasks("/Create", comprobar=True)


def test_registrar_en_otro_sistema_se_explica(datos):
    with pytest.raises(inst.ErrorTareas, match="Mac o Windows"):
        inst.registrar(Path("/srv/bot"), datos, "linux")


def test_con_otra_carpeta_de_datos_nunca_toca_el_servicio_de_verdad(sistema_falso):
    assert inst.servicio_instalado("agente", "darwin") is False
    assert inst.servicio_instalado("agente", "win32") is False
    assert sistema_falso == []


# ---------------------------------------------------------------- carpetas


def test_carpeta_de_datos_por_sistema(monkeypatch):
    monkeypatch.delenv(inst.VAR_CARPETA_DATOS)
    casa = Path(os.environ["HOME"])
    assert inst.carpeta_datos(sistema="darwin") == casa / "Library/Application Support/Bot Facebook Perfil"
    assert inst.carpeta_datos(sistema="win32") == casa / "AppData/Local/Bot Facebook Perfil"
    assert inst.carpeta_programas("darwin") == casa / "Applications/Bot Facebook Perfil"
    assert inst.carpeta_programas("win32") == casa / "AppData/Local/Programs/Bot Facebook Perfil"


@pytest.mark.skipif(sys.platform == "win32", reason="permisos de Unix")
def test_carpeta_de_datos_solo_para_el_usuario(tmp_path, monkeypatch):
    monkeypatch.setenv(inst.VAR_CARPETA_DATOS, str(tmp_path / "nueva"))
    ruta = inst.carpeta_datos(crear=True)
    assert stat.S_IMODE(ruta.stat().st_mode) == 0o700 and (ruta / "logs").is_dir()


def test_versiones_se_guardan_y_se_leen(datos, tmp_path):
    inst.guardar_versiones(datos, tmp_path / "nueva", tmp_path / "vieja")
    assert inst.leer_versiones(datos) == {"actual": str(tmp_path / "nueva"), "anterior": str(tmp_path / "vieja")}
    (datos / "versiones.json").write_text("{roto")
    assert inst.leer_versiones(datos) == {}
    assert inst.app_instalada(datos) == inst.APP


def test_version_de_una_carpeta(tmp_path):
    (tmp_path / "bot").mkdir()
    (tmp_path / "bot" / "__init__.py").write_text('__version__ = "0.4.2"\n')
    assert inst.version_app(tmp_path) == "0.4.2"
    assert inst.version_app(tmp_path / "no") == "desconocida"


# ---------------------------------------------------------------- vinculación


@pytest.mark.parametrize(("escrito", "esperado"), [
    ("bot.salvaje.com", "https://bot.salvaje.com"),
    ("  https://Bot.Salvaje.com/panel/inicio  ", "https://bot.salvaje.com"),
    ("https://abc.trycloudflare.com:8443/", "https://abc.trycloudflare.com:8443"),
    ("http://127.0.0.1:8766", "http://127.0.0.1:8766"),
])
def test_direccion_del_panel_se_normaliza(escrito, esperado):
    assert inst.normalizar_url(escrito) == esperado


@pytest.mark.parametrize("escrito", ["", "http://bot.salvaje.com", "ftp://x.com", "https://ana:clave@x.com",
                                     "https://x .com", "https://x.com:99999"])
def test_direccion_del_panel_mala_se_rechaza(escrito):
    with pytest.raises(inst.ErrorVinculo):
        inst.normalizar_url(escrito)


def test_vincular_guarda_el_token_solo_en_la_carpeta_de_datos(datos, capsys):
    enviar = vps_falso()
    assert inst.vincular("bot.salvaje.com", f" {CODIGO} ", datos, enviar) == "https://bot.salvaje.com"
    url, cuerpo = enviar.enviados[0]
    assert url == "https://bot.salvaje.com/api/perfil/alta"
    assert cuerpo["codigo"] == CODIGO and cuerpo["protocolo"] == 1 and "version" in cuerpo
    assert inst.leer_vinculo(datos) == ("https://bot.salvaje.com", TOKEN)
    env = datos / "agente.env"
    if sys.platform != "win32":
        assert stat.S_IMODE(env.stat().st_mode) == 0o600
    assert not (datos / "agente.env.tmp").exists()
    assert TOKEN not in capsys.readouterr().out
    # Nada del token en los servicios ni en la carpeta del programa.
    assert TOKEN.encode() not in inst.plist_mac("agente", APP, datos / "logs")
    assert TOKEN not in inst.xml_windows("agente", APP, usuario="x")
    assert not str(env).startswith(str(APP))


@pytest.mark.parametrize("estado", [400, 401, 404, 410])
def test_codigo_malo_o_caducado(datos, estado):
    with pytest.raises(inst.ErrorVinculo, match="caducó") as error:
        inst.vincular("bot.salvaje.com", CODIGO, datos, vps_falso(estado, {}))
    assert CODIGO not in str(error.value)
    assert inst.leer_vinculo(datos) is None


def test_sin_conexion_se_explica(datos):
    def sin_red(url, cuerpo):
        raise OSError("Network is unreachable")

    with pytest.raises(inst.ErrorVinculo, match="No se pudo conectar"):
        inst.vincular("bot.salvaje.com", CODIGO, datos, sin_red)


@pytest.mark.parametrize("cuerpo", [{}, {"token": "corto"}, {"token": 123}, {"token": "a b" * 20}])
def test_token_raro_no_se_guarda(datos, cuerpo):
    with pytest.raises(inst.ErrorVinculo, match="token válido"):
        inst.vincular("bot.salvaje.com", CODIGO, datos, vps_falso(200, cuerpo))
    assert not (datos / "agente.env").exists()


def test_demasiados_intentos(datos):
    with pytest.raises(inst.ErrorVinculo, match="Demasiados"):
        inst.vincular("bot.salvaje.com", CODIGO, datos, vps_falso(429, {}))


def test_codigo_con_formato_raro_no_se_envia(datos):
    enviar = vps_falso()
    with pytest.raises(inst.ErrorVinculo, match="formato"):
        inst.vincular("bot.salvaje.com", "a;rm -rf", datos, enviar)
    assert enviar.enviados == []


def test_pedir_vinculo_reintenta_tras_un_codigo_malo(datos, capsys):
    llamadas = iter([(410, {}), (200, {"token": TOKEN})])
    preguntar = respuestas("bot.salvaje.com", "VIEJO-111", "bot.salvaje.com", CODIGO)
    url = inst.pedir_vinculo(datos, preguntar, lambda u, c: next(llamadas))
    assert url == "https://bot.salvaje.com"
    assert "caducó" in capsys.readouterr().out


def test_pedir_vinculo_ya_vinculada_no_pide_codigo(datos):
    inst.guardar_vinculo(datos, "https://bot.salvaje.com", TOKEN)
    enviar = vps_falso()
    assert inst.pedir_vinculo(datos, respuestas("n"), enviar) == "https://bot.salvaje.com"
    assert enviar.enviados == []


def test_pedir_vinculo_se_rinde_tras_tres_intentos(datos):
    preguntar = respuestas(*["x.com", "MALO-1"] * 3)
    assert inst.pedir_vinculo(datos, preguntar, vps_falso(410, {})) is None


# ---------------------------------------------------------------- accesos directos


def test_accesos_directos_mac(tmp_path):
    creados = inst.accesos_directos(APP_CON_ESPACIOS, "https://bot.salvaje.com", "darwin")
    escritorio = Path(os.environ["HOME"]) / "Desktop"
    assert {c.name for c in creados} == {"Iniciar sesión de Facebook del bot.command", "Panel del bot de Facebook.webloc"}
    assert plistlib.loads((escritorio / "Panel del bot de Facebook.webloc").read_bytes())["URL"] == "https://bot.salvaje.com"
    sesion = escritorio / "Iniciar sesión de Facebook del bot.command"
    assert f"exec /bin/bash '{APP_CON_ESPACIOS}/MAC/INICIAR-SESION.command'" in sesion.read_text()
    assert os.access(sesion, os.X_OK)


def test_accesos_directos_windows():
    app = Path("C:/Users/Begoña/100% real/BOT-FACEBOOK-APP-1")
    inst.accesos_directos(app, "https://bot.salvaje.com", "win32")
    escritorio = Path(os.environ["HOME"]) / "Desktop"
    assert b"URL=https://bot.salvaje.com\r\n" in (escritorio / "Panel del bot de Facebook.url").read_bytes()
    lineas = (escritorio / "Iniciar sesión de Facebook del bot.bat").read_bytes().split(b"\r\n")
    assert lineas[0] == b"@echo off" and lineas[1] == b"chcp 65001 >nul"
    script = str(app / "WINDOWS" / "INICIAR-SESION.bat")
    assert lineas[2].decode("utf-8") == '"' + script.replace("%", "%%") + '"'


def test_sin_direccion_no_hay_acceso_al_panel():
    creados = inst.accesos_directos(APP_CON_ESPACIOS, None, "darwin")
    assert [c.name for c in creados] == ["Iniciar sesión de Facebook del bot.command"]


@pytest.mark.skipif(sys.platform == "win32", reason="acceso directo de Mac")
@pytest.mark.parametrize("nombre", ["AGENCY MAESTRIA /BOT FACEBOOK", "Begoña & Cía/Bot 'FB'", "precio $HOME/bot",
                                    "tilde `whoami`/bot", 'comillas "x"/bot'])
def test_acceso_directo_mac_con_rutas_raras_se_ejecuta_de_verdad(tmp_path, nombre):
    app = tmp_path / "apps" / nombre / "BOT-FACEBOOK-APP"
    (app / "MAC").mkdir(parents=True)
    falso = app / "MAC" / "INICIAR-SESION.command"
    falso.write_text('echo "OK desde $0"\n', encoding="utf-8")
    inst.accesos_directos(app, None, "darwin")
    acceso = Path(os.environ["HOME"]) / "Desktop" / "Iniciar sesión de Facebook del bot.command"
    r = subprocess.run(["/bin/sh", str(acceso)], check=False, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == f"OK desde {falso}"


def test_quitar_accesos_directos_solo_los_nuestros():
    inst.accesos_directos(APP_CON_ESPACIOS, "https://bot.salvaje.com", "darwin")
    escritorio = Path(os.environ["HOME"]) / "Desktop"
    (escritorio / "foto.png").write_text("del cliente")
    (escritorio / "Panel del bot.webloc").write_text("del bot de TikTok")
    assert len(inst.quitar_accesos_directos()) == 2
    assert sorted(p.name for p in escritorio.iterdir()) == ["Panel del bot.webloc", "foto.png"]
    assert inst.quitar_accesos_directos() == []


# ---------------------------------------------------------------- navegador e inicio de sesión


def test_chrome_en_windows(tmp_path, monkeypatch):
    for v in ("PROGRAMFILES", "PROGRAMFILES(X86)"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("PROGRAMFILES", str(tmp_path / "pf"))
    assert inst.ruta_chrome(sistema="win32") is None
    chrome = tmp_path / "pf/Google/Chrome/Application/chrome.exe"
    chrome.parent.mkdir(parents=True)
    chrome.write_text("")
    assert inst.ruta_chrome(sistema="win32") == chrome


# 5 dic (decisión del usuario): en Mac, Google Chrome normal (antes Chrome for Testing, que Facebook ve como
# «tipo de dispositivo desconocido» y por eso bloqueaba el inicio de sesión).


@pytest.fixture
def apps_mac(tmp_path, monkeypatch):
    """/Applications y ~/Applications falsas."""
    carpetas = [tmp_path / "Applications", tmp_path / "home" / "Applications"]
    carpetas[0].mkdir()
    monkeypatch.setattr(inst, "carpetas_apps_mac", lambda: carpetas)
    return carpetas


def _chrome_en(carpeta: Path) -> Path:
    programa = carpeta / "Google Chrome.app/Contents/MacOS/Google Chrome"
    programa.parent.mkdir(parents=True)
    programa.write_text("")
    return programa


def test_chrome_en_mac_es_google_chrome_de_aplicaciones(apps_mac):
    assert inst.ruta_chrome(sistema="darwin") is None
    propio = _chrome_en(apps_mac[1])
    assert inst.ruta_chrome(sistema="darwin") == propio  # ~/Applications también vale
    general = _chrome_en(apps_mac[0])
    assert inst.ruta_chrome(sistema="darwin") == general  # /Applications primero


def _firma(team="EQHXZ8M8AV", valida=True):
    def ejecutar(orden, **_):
        if orden[:2] == ["codesign", "--verify"]:
            return subprocess.CompletedProcess(orden, 0 if valida else 1, "", "")
        return subprocess.CompletedProcess(orden, 0, "", f"Identifier=com.google.Chrome\nTeamIdentifier={team}\n")
    return ejecutar


def test_firmado_por_google():
    app = Path("/x/Google Chrome.app")
    assert inst.firmado_por_google(app, _firma())
    assert not inst.firmado_por_google(app, _firma(team="OTRO123456"))
    assert not inst.firmado_por_google(app, _firma(valida=False))


class Mac:
    """hdiutil y ditto falsos: «montar» el dmg crea la app en el punto de montaje."""

    def __init__(self, con_app=True, ditto_ok=True):
        self.ordenes, self.con_app, self.ditto_ok = [], con_app, ditto_ok

    def __call__(self, orden, **_):
        self.ordenes.append(orden)
        if orden[:2] == ["hdiutil", "attach"]:
            if self.con_app:
                _chrome_en(Path(orden[orden.index("-mountpoint") + 1]))
        elif orden[0] == "ditto":
            if not self.ditto_ok:
                return subprocess.CompletedProcess(orden, 1, "", "sin permiso")
            shutil.copytree(orden[1], orden[2])
        return subprocess.CompletedProcess(orden, 0, "", "")


def _bajada(urls):
    return lambda url, destino: (urls.append(url), destino.write_bytes(b"dmg"))


def test_instalar_chrome_mac_baja_de_google_y_comprueba_la_firma(apps_mac, monkeypatch):
    monkeypatch.setattr(inst, "_ejecutar_firma", _firma())
    urls, mac = [], Mac()
    programa = inst.instalar_chrome_mac(_bajada(urls), mac)
    assert urls == ["https://dl.google.com/chrome/mac/universal/stable/GGRO/googlechrome.dmg"]
    assert programa == apps_mac[0] / "Google Chrome.app/Contents/MacOS/Google Chrome" and programa.is_file()
    assert [o[0] for o in mac.ordenes] == ["hdiutil", "ditto", "hdiutil"]
    assert mac.ordenes[-1][:2] == ["hdiutil", "detach"]  # siempre se desmonta
    assert sorted(p.name for p in apps_mac[0].iterdir()) == ["Google Chrome.app"]  # sin restos a medias


def test_instalar_chrome_mac_sin_la_firma_de_google_no_instala(apps_mac, monkeypatch):
    monkeypatch.setattr(inst, "_ejecutar_firma", _firma(team="OTRO123456"))
    mac = Mac()
    with pytest.raises(inst.ErrorChrome, match="firmado por Google"):
        inst.instalar_chrome_mac(_bajada([]), mac)
    assert list(apps_mac[0].iterdir()) == []
    assert mac.ordenes[-1][:2] == ["hdiutil", "detach"]


def test_firma_sin_strict_que_rechaza_el_chrome_oficial():
    """5 dic: `codesign --strict` rechaza el Google Chrome oficial del dmg. Se exige `--verify --deep`."""
    ordenes = []

    def ejecutar(orden, **k):
        ordenes.append(orden)
        return _firma()(orden, **k)

    assert inst.firmado_por_google(Path("/x/Google Chrome.app"), ejecutar)
    assert ordenes[0] == ["codesign", "--verify", "--deep", "/x/Google Chrome.app"]


def test_instalar_chrome_mac_comprueba_tambien_la_copia(apps_mac, monkeypatch):
    """Si la copia ya en el disco no tiene la firma de Google, se borra y no se instala."""
    def firma(orden, **k):
        if orden[:2] == ["codesign", "--verify"] and ".bot-fb-" in orden[-1]:
            return subprocess.CompletedProcess(orden, 1, "", "invalid")
        return _firma()(orden, **k)

    monkeypatch.setattr(inst, "_ejecutar_firma", firma)
    mac = Mac()
    with pytest.raises(inst.ErrorChrome, match="copia"):
        inst.instalar_chrome_mac(_bajada([]), mac)
    assert list(apps_mac[0].iterdir()) == []
    assert mac.ordenes[-1][:2] == ["hdiutil", "detach"]


def test_instalar_chrome_mac_nunca_pisa_el_que_ya_hay(apps_mac, monkeypatch):
    monkeypatch.setattr(inst, "_ejecutar_firma", _firma())
    existente = _chrome_en(apps_mac[0])
    existente.write_text("el suyo")
    mac = Mac()
    assert inst.instalar_chrome_mac(_bajada([]), mac) == existente
    assert existente.read_text() == "el suyo"
    assert "ditto" not in [o[0] for o in mac.ordenes]


def test_instalar_chrome_mac_si_no_copia_no_deja_restos(apps_mac, monkeypatch):
    monkeypatch.setattr(inst, "_ejecutar_firma", _firma())
    with pytest.raises(inst.ErrorChrome, match="copiar"):
        inst.instalar_chrome_mac(_bajada([]), Mac(ditto_ok=False))
    assert list(apps_mac[0].iterdir()) == []


def test_instalar_chrome_mac_sin_permiso_en_aplicaciones_va_a_la_del_usuario(apps_mac, monkeypatch):
    monkeypatch.setattr(inst, "_ejecutar_firma", _firma())
    monkeypatch.setattr(inst.os, "access", lambda ruta, modo: Path(ruta) != apps_mac[0])
    programa = inst.instalar_chrome_mac(_bajada([]), Mac())
    assert programa == apps_mac[1] / "Google Chrome.app/Contents/MacOS/Google Chrome"


def test_instalar_chrome_mac_sin_internet(apps_mac):
    def sin_red(url, destino):
        raise OSError("sin red")
    with pytest.raises(inst.ErrorChrome, match="internet"):
        inst.instalar_chrome_mac(sin_red, Mac())


def test_instalar_chrome(monkeypatch, tmp_path):
    ordenes, mac = [], []
    monkeypatch.setattr(inst.subprocess, "run", lambda a, **k: ordenes.append(a))
    monkeypatch.setattr(inst, "instalar_chrome_mac", lambda: mac.append(True))
    inst.instalar_chrome(tmp_path, "darwin")
    inst.instalar_chrome(tmp_path, "win32")
    assert mac == [True]
    assert ordenes == [[str(inst.python_venv(tmp_path, sistema="win32")), "-m", "playwright", "install", "chrome"]]


def test_cerrar_chrome_del_bot_solo_el_de_su_perfil(monkeypatch):
    ordenes = []
    monkeypatch.setattr(inst.subprocess, "run", lambda a, **k: ordenes.append(a))
    inst.cerrar_chrome_del_bot(Path("/Users/c/Library/Application Support/Bot Facebook Perfil/perfil"), "darwin")
    assert ordenes == [["pkill", "-f", "--", "--user-data-dir=/Users/c/Library/Application Support/Bot Facebook Perfil/perfil"]]


class ChromeFalso:
    def __init__(self, orden, **_k):
        self.orden, self.pid, self.vivo = orden, 4242, True
        ChromeFalso.ultimo = self

    def poll(self):
        return None if self.vivo else 0

    def terminate(self):
        self.vivo = False

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.vivo = False


def test_iniciar_sesion_para_el_agente_abre_chrome_y_lo_vuelve_a_arrancar(monkeypatch, datos, tmp_path):
    hechos = []
    monkeypatch.setattr(inst, "ruta_chrome", lambda app=None, sistema=None: tmp_path / "Google Chrome")
    monkeypatch.setattr(inst, "servicio_instalado", lambda n, s=None: True)
    monkeypatch.setattr(inst, "parar", lambda n, s=None: hechos.append(("parar", n)))
    monkeypatch.setattr(inst, "arrancar", lambda n, s=None: hechos.append(("arrancar", n)))
    monkeypatch.setattr(inst, "cerrar_chrome_del_bot", lambda p, s=None: hechos.append(("cerrar", p)))
    monkeypatch.setattr(inst.subprocess, "Popen", ChromeFalso)
    assert inst.iniciar_sesion(datos, respuestas("")) == 0
    orden = ChromeFalso.ultimo.orden
    assert orden[1] == f"--user-data-dir={datos / 'perfil'}" and orden[-1] == "https://www.facebook.com/"
    assert hechos == [("parar", "agente"), ("cerrar", datos / "perfil"), ("arrancar", "agente")]
    assert ChromeFalso.ultimo.vivo is False  # se cierra con un cierre normal (guarda las cookies)
    assert not (datos / "sesion_chrome.pid").exists()


def test_iniciar_sesion_en_mac_abre_chrome_por_macos(monkeypatch, datos, tmp_path):
    """5 dic: con Popen desde la Terminal, macOS no daba Bluetooth a Chrome y el QR de Facebook (passkey del
    celular) nunca conectaba. En Mac se abre con `open`, y Chrome pide él mismo el permiso."""
    app = tmp_path / "Google Chrome.app"
    chrome = app / "Contents/MacOS/Google Chrome"
    monkeypatch.setattr(inst, "ruta_chrome", lambda app=None, sistema=None: chrome)
    monkeypatch.setattr(inst, "servicio_instalado", lambda n, s=None: False)
    monkeypatch.setattr(inst.sys, "platform", "darwin")
    ordenes, senales, otras = [], [], []
    vivo = {"si": True}
    monkeypatch.setattr(inst.time, "sleep", lambda s: None)

    def run(orden, **_):
        if orden[0] in ("ps", "osascript"):
            otras.append(orden[0])
            return subprocess.CompletedProcess(orden, 0, "", "")
        ordenes.append(orden)
        (datos / "perfil" / "SingletonLock").symlink_to(f"equipo-{os.getpid()}")
        return subprocess.CompletedProcess(orden, 0)

    def popen(*_a, **_k):
        raise AssertionError("en Mac no se abre como hijo de la Terminal")

    monkeypatch.setattr(inst.subprocess, "run", run)
    monkeypatch.setattr(inst.subprocess, "Popen", popen)
    monkeypatch.setattr(inst, "_pid_vivo", lambda pid: vivo["si"])
    monkeypatch.setattr(inst.os, "kill", lambda pid, s: (senales.append((pid, s)), vivo.update(si=False)))

    assert inst.iniciar_sesion(datos, respuestas("")) == 0
    (orden,) = ordenes
    assert orden[:5] == ["open", "-n", "-a", str(app), "--args"]
    assert f"--user-data-dir={datos / 'perfil'}" in orden and orden[-1] == "https://www.facebook.com/"
    assert senales == [(os.getpid(), signal.SIGTERM)]  # cierre normal: guarda las cookies
    assert otras == ["ps", "osascript", "osascript", "osascript"]  # mira si hay otro Chrome y trae la ventana al frente
    assert not (datos / "sesion_chrome.pid").exists()


def test_iniciar_sesion_sin_navegador(monkeypatch, datos, capsys):
    monkeypatch.setattr(inst, "ruta_chrome", lambda app=None, sistema=None: None)
    monkeypatch.setattr(inst, "instalar_chrome", lambda app=None, sistema=None: (_ for _ in ()).throw(inst.ErrorChrome("sin red")))
    assert inst.iniciar_sesion(datos, respuestas()) == 1
    assert "INSTALAR" in capsys.readouterr().out


# ---------------------------------------------------------------- instalar


@pytest.fixture
def instalacion(monkeypatch):
    hechos = []
    monkeypatch.setattr(inst, "ruta_chrome", lambda app=None, sistema=None: Path("/chrome"))
    monkeypatch.setattr(inst, "registrar", lambda app, datos, sistema=None, nombres=None: hechos.append(("registrar", app)))
    monkeypatch.setattr(inst, "iniciar_sesion", lambda datos, preguntar=None: hechos.append(("sesion",)) or 0)
    return hechos


def test_instalar_mac_completo(instalacion, datos, capsys):
    preguntar = respuestas("2", "https://bot.salvaje.com", CODIGO, "s")
    assert inst.instalar(preguntar, vps_falso(), "darwin") == 0
    assert instalacion == [("sesion",), ("registrar", inst.APP)]
    assert inst.leer_vinculo(datos) == ("https://bot.salvaje.com", TOKEN)
    assert inst.leer_versiones(datos)["actual"] == str(inst.APP)
    assert (Path(os.environ["HOME"]) / "Desktop" / "Panel del bot de Facebook.webloc").is_file()
    salida = capsys.readouterr().out
    assert TOKEN not in salida and CODIGO not in salida
    assert "Iniciar sesión automáticamente" in salida


def test_instalar_sin_abrir_la_ventana_de_facebook(instalacion, datos):
    assert inst.instalar(respuestas("2", "bot.salvaje.com", CODIGO, "n"), vps_falso(), "win32") == 0
    assert instalacion == [("registrar", inst.APP)]


def test_instalar_sin_vincular_no_registra_nada(instalacion, datos, capsys):
    preguntar = respuestas("2", *["bot.salvaje.com", "MALO-1"] * 3)
    assert inst.instalar(preguntar, vps_falso(410, {}), "darwin") == 1
    assert instalacion == []
    assert "código nuevo" in capsys.readouterr().out


def test_instalar_sin_poder_descargar_chrome(monkeypatch, instalacion, datos, capsys):
    monkeypatch.setattr(inst, "ruta_chrome", lambda app=None, sistema=None: None)

    def sin_red(app=None, sistema=None):
        raise subprocess.CalledProcessError(1, ["playwright"])

    monkeypatch.setattr(inst, "instalar_chrome", sin_red)
    preguntar = respuestas("2")
    assert inst.instalar(preguntar, vps_falso(), "win32") == 1
    assert instalacion == [] and len(preguntar.preguntas) == 1  # solo el modo
    assert "google.com/chrome" in capsys.readouterr().out


def test_instalar_si_falla_el_arranque_automatico(monkeypatch, instalacion, datos, capsys):
    def falla(app, datos, sistema=None, nombres=None):
        raise inst.ErrorTareas("El Programador de tareas de Windows no dejó registrar el bot: Acceso denegado")

    monkeypatch.setattr(inst, "registrar", falla)
    assert inst.instalar(respuestas("2", "bot.salvaje.com", CODIGO, "n"), vps_falso(), "win32") == 1
    assert "Acceso denegado" in capsys.readouterr().out
    assert inst.leer_versiones(datos) == {}


def test_instalar_en_linux_no(capsys):
    assert inst.instalar(respuestas(), vps_falso(), "linux") == 1


def test_mostrar_no_toca_nada(sistema_falso, capsys):
    assert inst.mostrar("darwin") == 0
    assert inst.mostrar("win32") == 0
    salida = capsys.readouterr().out
    assert "com.botfacebook.perfil.agente" in salida and "BotFacebookPerfil-agente" in salida
    assert sistema_falso == []


# ---------------------------------------------------------------- desinstalar


def _instalado(datos):
    raiz = inst.carpeta_programas("darwin")
    for nombre in ("BOT-FACEBOOK-APP-0.1.0-a", "BOT-FACEBOOK-APP-0.2.0-b"):
        (raiz / nombre / "bot").mkdir(parents=True)
    (datos / "perfil").mkdir()
    (datos / "perfil" / "Cookies").write_text("sesión")
    inst.guardar_vinculo(datos, "https://bot.salvaje.com", TOKEN)
    inst.accesos_directos(raiz / "BOT-FACEBOOK-APP-0.2.0-b", "https://bot.salvaje.com", "darwin")
    return raiz


def test_desinstalar_sin_borrar_la_sesion(monkeypatch, sistema_falso, datos, capsys):
    monkeypatch.setattr(inst, "cerrar_chrome_del_bot", lambda p, s=None: None)
    raiz = _instalado(datos)
    preguntar = respuestas("n")
    assert inst.desinstalar(preguntar, "darwin") == 0
    assert "sesión de Facebook" in preguntar.preguntas[0]
    assert [a[1] for a in sistema_falso] == ["bootout", "bootout"]
    assert not raiz.exists()  # el programa, fuera
    assert (datos / "perfil" / "Cookies").is_file()  # la sesión se queda
    assert not (datos / "agente.env").exists()  # el token, siempre fuera
    assert not list((Path(os.environ["HOME"]) / "Desktop").iterdir())
    assert TOKEN not in capsys.readouterr().out


def test_desinstalar_borrando_la_sesion(monkeypatch, datos):
    monkeypatch.setattr(inst, "cerrar_chrome_del_bot", lambda p, s=None: None)
    _instalado(datos)
    assert inst.desinstalar(respuestas("sí"), "darwin") == 0
    assert not datos.exists()


def test_borrar_programa_solo_la_carpeta_segura(tmp_path):
    assert inst.borrar_programa("darwin") is None  # no hay nada que borrar
    otra = tmp_path / "Descargas" / "BOT-FACEBOOK-APP"
    otra.mkdir(parents=True)
    raiz = inst.carpeta_programas("darwin")
    raiz.mkdir(parents=True)
    assert inst.borrar_programa("darwin") == raiz and not raiz.exists() and otra.is_dir()


def test_main_rechaza_ordenes_desconocidas():
    with pytest.raises(SystemExit):
        inst.main(["borrar-todo"])


def test_iniciar_sesion_avisa_si_hay_otro_chrome_abierto(monkeypatch, tmp_path):
    perfil = tmp_path / "perfil"
    salida = f"1 /Applications/Google Chrome.app/Contents/MacOS/Google Chrome --user-data-dir={perfil}\n"
    monkeypatch.setattr(inst.subprocess, "run", lambda o, **k: subprocess.CompletedProcess(o, 0, salida, ""))
    assert inst._otro_chrome_abierto(perfil) is False
    salida += "2 /Applications/Google Chrome.app/Contents/MacOS/Google Chrome\n"
    assert inst._otro_chrome_abierto(perfil) is True


def test_iniciar_sesion_en_mac_instala_google_chrome_si_falta(monkeypatch, datos):
    """Auditoría (5 dic): tras actualizar desde el panel puede faltar Google Chrome; el botón lo instala."""
    hay = {"chrome": False}
    monkeypatch.setattr(inst, "_sistema", lambda s=None: "darwin")
    monkeypatch.setattr(inst, "ruta_chrome", lambda app=None, sistema=None: Path("/chrome") if hay["chrome"] else None)
    monkeypatch.setattr(inst, "instalar_chrome", lambda app=None, sistema=None: hay.update(chrome=True))
    monkeypatch.setattr(inst, "servicio_instalado", lambda n, s=None: False)
    abiertos = []
    monkeypatch.setattr(inst, "_abrir_chrome", lambda chrome, perfil: abiertos.append(chrome) or (_ for _ in ()).throw(RuntimeError("fin")))
    assert inst.iniciar_sesion(datos, respuestas("")) == 1  # se para en el Chrome falso: lo que importa es que llegó
    assert abiertos == [Path("/chrome")]


def test_iniciar_sesion_en_windows_no_desactiva_la_tarea_del_agente(monkeypatch, datos, tmp_path, sistema_falso):
    """CONTRATOS §16: si la persona cierra la ventana negra mientras entra en Facebook, Windows mata Python sin pasar
    por el `finally`. Con la tarea del agente desactivada, nadie la volvía a lanzar. Mientras la ventana de inicio de
    sesión está abierta, la tarea solo se termina (/End), no se desactiva."""
    monkeypatch.setattr(inst, "_sistema", lambda s=None: s or "win32")
    monkeypatch.setattr(inst, "ruta_chrome", lambda app=None, sistema=None: tmp_path / "Google Chrome")
    monkeypatch.setattr(inst, "servicio_instalado", lambda n, s=None: True)
    monkeypatch.setattr(inst, "cerrar_chrome_del_bot", lambda p, s=None: None)
    monkeypatch.setattr(inst.subprocess, "Popen", ChromeFalso)
    durante = []

    def preguntar(_texto):  # aquí la persona podría cerrar la ventana negra: lo que haya quedado hecho, se queda
        durante.extend(sistema_falso)
        return ""

    assert inst.iniciar_sesion(datos, preguntar) == 0
    tarea = f"{inst.PREFIJO_WIN}-agente"
    assert ("schtasks", "/End", "/TN", tarea) in durante  # el agente se para mientras tanto
    assert ("schtasks", "/Change", "/TN", tarea, "/DISABLE") not in durante
    assert ("schtasks", "/Run", "/TN", tarea) in sistema_falso  # y al acabar bien, se lanza enseguida
