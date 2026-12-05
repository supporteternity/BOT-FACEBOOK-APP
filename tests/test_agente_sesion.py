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

APP = Path("/x/Google Chrome for Testing.app")
CHROME = APP / "Contents/MacOS/Google Chrome for Testing"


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
