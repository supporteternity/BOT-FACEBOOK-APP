"""Ventana de inicio de sesión: en Mac se abre a través de macOS (`open`), no como hijo del bot.

El QR de Facebook es un passkey del celular: tras escanearlo, el celular y la computadora se hablan por Bluetooth.
macOS decide el permiso de Bluetooth por el proceso «responsable». Abierto con Popen desde el bot (Python en
segundo plano), el responsable era Python, sin permiso de Bluetooth: el QR salía pero el celular no conectaba
(5 dic). Con `open`, el responsable es el propio Chrome y macOS le pide el permiso.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from bot.agente import navegador, sesion
from bot.agente.selectores import URL_INICIO_SESION

APP = Path("/x/Google Chrome.app")
CHROME = APP / "Contents/MacOS/Google Chrome"


@pytest.fixture
def entorno(tmp_path, monkeypatch):
    perfil = tmp_path / "perfil"
    monkeypatch.setenv("BOT_FB_AGENTE_DATOS", str(tmp_path / "datos"))
    monkeypatch.setattr(navegador, "ruta_chrome", lambda: CHROME)
    monkeypatch.setattr(navegador, "carpeta_perfil", lambda: perfil)
    monkeypatch.setattr(sesion, "_traer_al_frente", lambda: None)
    return perfil


def _candado(perfil: Path, pid: int) -> None:
    (perfil / "SingletonLock").symlink_to(f"equipo-{pid}")


def test_en_mac_abre_por_macos_y_toma_el_pid_del_candado(entorno):
    ordenes = []

    def run(orden, **_):
        if orden[0] != "open":  # ps (otro Chrome abierto)
            return subprocess.CompletedProcess(orden, 0, "", "")
        ordenes.append(orden)
        _candado(entorno, os.getpid())  # Chrome arranca y deja su candado
        return subprocess.CompletedProcess(orden, 0)

    def popen(*_a, **_k):
        raise AssertionError("en Mac no se abre como hijo del bot")

    pid = sesion.abrir_ventana(popen=popen, run=run, mac=True)

    assert pid == os.getpid()
    assert sesion.archivo_pid().read_text(encoding="utf-8") == str(os.getpid())
    (orden,) = ordenes
    assert orden[:5] == ["open", "-n", "-a", str(APP), "--args"]
    assert f"--user-data-dir={entorno}" in orden
    assert "--use-mock-keychain" in orden and orden[-1] == URL_INICIO_SESION


def test_en_mac_sin_candado_avisa_en_vez_de_quedarse_colgado(entorno):
    with pytest.raises(sesion.VentanaNoAbrio):
        sesion.abrir_ventana(run=lambda o, **_: subprocess.CompletedProcess(o, 0), mac=True, espera_pid_s=0.2)


def test_en_mac_si_open_falla_avisa(entorno):
    with pytest.raises(sesion.VentanaNoAbrio):
        sesion.abrir_ventana(run=lambda o, **_: subprocess.CompletedProcess(o, 1, stderr="no app"), mac=True)


def test_fuera_de_mac_sigue_con_popen(entorno):
    llamadas = []

    class Proc:
        pid = 777

    def popen(orden, **_):
        llamadas.append(orden)
        return Proc()

    def run(*_a, **_k):
        raise AssertionError("fuera de Mac no se usa open")

    assert sesion.abrir_ventana(popen=popen, run=run, mac=False) == 777
    assert llamadas[0][0] == str(CHROME)


def test_bundle_de_la_app():
    assert sesion._bundle_app(CHROME) == APP
    assert sesion._bundle_app(Path("/usr/bin/google-chrome")) is None


# ---------------------------------------------------------------- qué Chrome abre el bot (5 dic)


def test_en_mac_el_bot_abre_google_chrome(monkeypatch):
    """5 dic (decisión del usuario): Google Chrome normal también en Mac. Chrome for Testing lo veía Facebook como
    «tipo de dispositivo desconocido» y bloqueaba el inicio de sesión."""
    monkeypatch.setattr(navegador.sys, "platform", "darwin")
    monkeypatch.setattr(navegador, "ruta_chrome", lambda: Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
    assert navegador.opciones_chrome() == {"executable_path": "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"}


def test_en_mac_sin_google_chrome_avisa_de_volver_a_instalar(monkeypatch):
    monkeypatch.setattr(navegador.sys, "platform", "darwin")
    monkeypatch.setattr(navegador, "ruta_chrome", lambda: None)
    with pytest.raises(navegador.FaltaNavegador, match="Google Chrome"):
        navegador.opciones_chrome()


def test_fuera_de_mac_el_canal_de_google_chrome(monkeypatch):
    monkeypatch.setattr(navegador.sys, "platform", "win32")
    assert navegador.opciones_chrome() == {"channel": "chrome"}


def test_en_mac_ruta_chrome_es_la_del_instalador(monkeypatch, tmp_path):
    from bot.agente import instalador

    programa = tmp_path / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    programa.parent.mkdir(parents=True)
    programa.write_text("")
    monkeypatch.setattr(navegador.sys, "platform", "darwin")
    monkeypatch.setattr(instalador, "carpetas_apps_mac", lambda: [tmp_path / "Applications"])
    assert navegador.ruta_chrome() == programa


def test_la_ventana_de_inicio_de_sesion_se_trae_al_frente_como_google_chrome(monkeypatch):
    ordenes = []
    monkeypatch.setattr(sesion.sys, "platform", "darwin")
    monkeypatch.setattr(sesion.time, "sleep", lambda s: None)
    monkeypatch.setattr(sesion.subprocess, "run", lambda orden, **k: ordenes.append(orden))
    sesion._traer_al_frente()
    assert ordenes == [["osascript", "-e", 'tell application id "com.google.Chrome" to activate']] * 3  # reintentos


PS = """  101 /Applications/Google Chrome.app/Contents/MacOS/Google Chrome --user-data-dir=/datos/perfil --no-first-run
  102 /Applications/Google Chrome.app/Contents/Frameworks/Google Chrome Framework.framework/Helpers/Google Chrome Helper
  103 /x/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing --user-data-dir=/otro
"""


def _ps(salida):
    return lambda orden, **_: subprocess.CompletedProcess(orden, 0, salida, "")


def test_otro_chrome_abierto_solo_cuenta_el_chrome_de_la_persona():
    """5 dic: con otro Google Chrome abierto, macOS activa ese y la ventana de Facebook queda detrás."""
    perfil = Path("/datos/perfil")
    assert sesion.otro_chrome_abierto(perfil, _ps(PS)) is False  # el del bot, un Helper y Chrome for Testing
    suyo = PS + "  104 /Applications/Google Chrome.app/Contents/MacOS/Google Chrome\n"
    assert sesion.otro_chrome_abierto(perfil, _ps(suyo)) is True


def test_abrir_ventana_avisa_si_hay_otro_chrome(entorno, caplog):
    def run(orden, **_):
        if orden[0] == "ps":
            return subprocess.CompletedProcess(orden, 0, "1 /Applications/Google Chrome.app/Contents/MacOS/Google Chrome\n", "")
        _candado(entorno, os.getpid())
        return subprocess.CompletedProcess(orden, 0)

    with caplog.at_level("WARNING", logger="bot.agente.sesion"):
        sesion.abrir_ventana(popen=None, run=run, mac=True)
    assert "otro Google Chrome" in caplog.text


def test_el_agente_instala_google_chrome_si_falta_una_vez_por_hora(monkeypatch):
    """Auditoría (5 dic): la actualización desde el panel corre el actualizar.py VIEJO, que no instala Chrome. El
    agente lo instala al abrir el navegador; si no puede, no lo reintenta en cada trabajo."""
    monkeypatch.setattr(navegador.sys, "platform", "darwin")
    monkeypatch.setattr(navegador, "_ultimo_intento_chrome", None)
    hay = {"chrome": False}
    monkeypatch.setattr(navegador, "ruta_chrome", lambda: Path("/c") if hay["chrome"] else None)
    intentos = []

    def falla():
        intentos.append(1)
        raise OSError("sin internet")

    assert navegador.asegurar_chrome(falla) is False
    assert navegador.asegurar_chrome(falla) is False
    assert len(intentos) == 1  # no se reintenta enseguida
    monkeypatch.setattr(navegador, "_ultimo_intento_chrome", -10.0**9)  # pasó la hora
    assert navegador.asegurar_chrome(lambda: hay.update(chrome=True)) is True


def test_el_agente_no_instala_nada_si_chrome_ya_esta(monkeypatch):
    monkeypatch.setattr(navegador.sys, "platform", "darwin")
    monkeypatch.setattr(navegador, "ruta_chrome", lambda: Path("/c"))
    assert navegador.asegurar_chrome(lambda: pytest.fail("no instala")) is True


def test_si_la_ventana_ya_esta_abierta_la_trae_al_frente_y_no_abre_otra(entorno, monkeypatch):
    """Auditoría (5 dic): pulsar otra vez «Abrir ventana» con la ventana escondida daba «perfil ocupado»."""
    sesion.archivo_pid().write_text(str(os.getpid()), encoding="utf-8")
    al_frente = []
    monkeypatch.setattr(sesion, "_traer_al_frente", lambda *a, **k: al_frente.append(True))

    def nada(*_a, **_k):
        raise AssertionError("no abre otra ventana")

    assert sesion.abrir_ventana(popen=nada, run=nada, mac=True) == os.getpid()
    assert al_frente == [True]


def test_abrir_ventana_instala_google_chrome_si_falta(entorno, monkeypatch):
    pedidos = []
    monkeypatch.setattr(navegador, "asegurar_chrome", lambda forzar=False: pedidos.append(forzar) or True)

    def run(orden, **_):
        if orden[0] == "open":
            _candado(entorno, os.getpid())
        return subprocess.CompletedProcess(orden, 0, "", "")

    sesion.abrir_ventana(run=run, mac=True)
    assert pedidos == [True]  # lo pide una persona: sin la espera de una hora
