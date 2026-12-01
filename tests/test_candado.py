"""Candados entre procesos (bot/candado.py) en Windows: sin fcntl, con msvcrt.locking. Aquí msvcrt es falso (guarda
qué bytes de qué archivo están tomados), así se prueba en Mac lo que hace Windows."""

import os
import sys
import threading
import time
import types

import pytest

from bot import candado, config, trabajador
from bot.agente import bucle as bucle_agente
from bot.perfil import bucle as bucle_perfil


class MsvcrtFalso(types.ModuleType):
    LK_UNLCK, LK_LOCK, LK_NBLCK = 0, 1, 2

    def __init__(self):
        super().__init__("msvcrt")
        self.tomados: set[tuple[int, int]] = set()
        self.cerrojo = threading.Lock()

    def locking(self, fd, modo, n):
        clave = (os.fstat(fd).st_ino, os.lseek(fd, 0, os.SEEK_CUR))  # el byte de la posición actual, como Windows
        with self.cerrojo:
            if modo == self.LK_UNLCK:
                self.tomados.discard(clave)
                return
            if clave in self.tomados:
                raise OSError(36, "Resource deadlock avoided")
            self.tomados.add(clave)

    def soltar_todo(self):
        self.tomados.clear()


@pytest.fixture
def windows(monkeypatch):
    falso = MsvcrtFalso()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "fcntl", None)  # en Windows no existe: `import fcntl` falla
    monkeypatch.setitem(sys.modules, "msvcrt", falso)
    return falso


@pytest.mark.parametrize("tomar", [trabajador.candado, bucle_perfil.candado, bucle_agente.candado],
                         ids=["trabajar", "perfil", "agente"])
def test_en_windows_el_candado_se_toma_y_el_segundo_falla(windows, tmp_path, tomar):
    primero = tomar(tmp_path)
    assert primero is not None and windows.tomados
    try:
        assert tomar(tmp_path) is None  # nunca dos a la vez
    finally:
        primero.close()
    windows.soltar_todo()  # en Windows, cerrar el archivo suelta el candado
    otro = tomar(tmp_path)
    assert otro is not None
    otro.close()


def test_en_windows_el_segundo_falla_aunque_el_archivo_haya_crecido(windows, tmp_path):
    """Siempre el byte 0: si cada uno bloqueara «donde acaba el archivo», el segundo tomaría otro byte y entraría."""
    primero = candado.tomar(tmp_path / "x.lock")
    try:
        (tmp_path / "x.lock").write_text("12345678\nmás cosas\n", encoding="utf-8")
        assert candado.tomar(tmp_path / "x.lock") is None
    finally:
        primero.close()


def test_en_mac_sigue_igual(tmp_path):
    primero = candado.tomar(tmp_path / "x.lock")
    try:
        assert primero is not None and candado.tomar(tmp_path / "x.lock") is None
        assert (tmp_path / "x.lock").read_text(encoding="utf-8").strip() == str(os.getpid())
    finally:
        primero.close()
    segundo = candado.tomar(tmp_path / "x.lock")
    assert segundo is not None
    segundo.close()


def test_en_windows_el_env_se_escribe_de_uno_en_uno(windows, conn):
    """config._candado_env: antes en Windows no bloqueaba y dos guardados a la vez se pisaban."""
    ruta = config.carpeta_datos(crear=True) / ".env"
    orden = []

    def otro():
        with config._candado_env(ruta):
            orden.append("otro")

    with config._candado_env(ruta):
        assert windows.tomados
        hilo = threading.Thread(target=otro)
        hilo.start()
        time.sleep(0.3)
        orden.append("primero")  # el otro sigue esperando su turno
    hilo.join(5)
    assert orden == ["primero", "otro"] and not windows.tomados


def test_en_windows_guardar_secretos_funciona(windows, conn):
    config.guardar_secretos({"META_PAGE_ID": "123"})
    config.guardar_secretos({"META_APP_ID": "456"})
    secretos = config.cargar_secretos()
    assert secretos.get("META_PAGE_ID") == "123" and secretos.get("META_APP_ID") == "456"


def test_ningun_fcntl_sin_condicion():
    """Lo que corre en modo «todo» (también en Windows) no importa fcntl fuera de bot/candado.py."""
    from pathlib import Path

    raiz = Path(__file__).resolve().parents[1]
    culpables = [str(p.relative_to(raiz)) for carpeta in ("bot", "panel") for p in (raiz / carpeta).rglob("*.py")
                 if "fcntl" in p.read_text(encoding="utf-8") and p.name != "candado.py"]
    assert culpables == []
