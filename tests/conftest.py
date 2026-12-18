from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from bot import config, db

AHORA = datetime(2026, 11, 24, 18, 0, tzinfo=UTC)
PAGINA = "111222333"


@pytest.fixture(autouse=True)
def sin_descargar_chrome(monkeypatch):
    """Ningún test baja Google Chrome de internet (5 dic): si alguno lo intenta sin su bajada falsa, falla."""
    import sys

    def prohibido(url, *_a, **_k):
        raise AssertionError(f"descarga real en un test: {url}")

    for nombre in ("bot.agente.instalador",):
        modulo = sys.modules.get(nombre)
        if modulo is None:
            import importlib

            modulo = importlib.import_module(nombre)
        monkeypatch.setattr(modulo, "_bajar", prohibido)


@pytest.fixture(autouse=True)
def correo_listo(request, monkeypatch):
    """CONTRATOS §13: sin correo de alertas los bucles no trabajan. Los tests de siempre lo dan por configurado; los
    que prueban el caso sin correo usan la marca `sin_correo`."""
    if request.node.get_closest_marker("sin_correo"):
        return
    import bot.perfil.bucle
    import bot.trabajador

    monkeypatch.setattr(bot.trabajador, "_correo_listo", lambda: True)
    monkeypatch.setattr(bot.perfil.bucle, "_correo_listo", lambda: True)


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv(config.VAR_CARPETA_DATOS, str(tmp_path / "datos"))
    c = db.preparar(sembrar=False)
    config.guardar(c, "inicio_desde", (AHORA - timedelta(days=30)).isoformat())
    yield c
    c.close()


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat(timespec="seconds")


def meter_comentario(conn, cid, nombre, post=f"{PAGINA}_1", texto="info", hace_min=10, estado="pendiente",
                     user_id=None):
    """Inserta publicación + contacto (si faltan) + comentario. Devuelve el id del comentario."""
    user_id = user_id or f"psid-{nombre}"
    momento = iso(AHORA - timedelta(minutes=hace_min))
    with conn:
        conn.execute("INSERT OR IGNORE INTO publicaciones (id, primera_vez) VALUES (?, ?)", (post, momento))
        conn.execute("INSERT OR IGNORE INTO contactos (user_id, usuario) VALUES (?, ?)", (user_id, nombre))
        conn.execute(
            "INSERT INTO comentarios (id, post_id, user_id, nombre, texto, comentado_en, recibido_en, estado, "
            "actualizado_en) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (cid, post, user_id, nombre, texto, momento, momento, estado, iso(AHORA)),
        )
    return cid


@pytest.fixture(autouse=True)
def _sin_chats_recordados():
    """CONTRATOS §34: el agente recuerda el chat cifrado de cada persona; cada test empieza sin recuerdos."""
    try:
        from bot.agente.pantallas import chat
    except ImportError:  # sin Playwright no hay agente
        yield
        return
    chat._CIFRADOS.clear()
    yield
    chat._CIFRADOS.clear()


@pytest.fixture(autouse=True)
def _sin_lectura_directa_real(monkeypatch):
    """Plan 2.0 (C9): `contexto.request` de Playwright NO pasa por las rutas del Facebook falso (comprobado el 16 dic):
    iría al Facebook real. En los tests contesta siempre 404 (→ plan B con Chrome), salvo que el test ponga su falso."""
    try:
        from bot.agente.pantallas import lectura_directa
    except ImportError:  # sin Playwright no hay agente; y antes de la tarea 1 el módulo no existe
        return

    class _Cortado:
        status, ok = 404, False

        def text(self) -> str:
            return ""

    class _SinRed:
        def get(self, *_a, **_k):
            return _Cortado()

        def post(self, *_a, **_k):
            return _Cortado()

    monkeypatch.setattr(lectura_directa, "_http", lambda _ctx: _SinRed())


# Plan 2.0, tarea 4 (tasks.md): los tests del orden viejo DM → pública caen con el orden nuevo y se adaptan o borran
# en las tareas 7-8. Hasta entonces se marcan como fallo esperado (no estricto), desde una lista revisada a mano.
_PENDIENTES_V2 = Path(__file__).with_name("v2_pendientes_tarea7.txt")


def pytest_collection_modifyitems(config, items):
    if not _PENDIENTES_V2.exists():
        return
    pendientes = {linea.strip() for linea in _PENDIENTES_V2.read_text(encoding="utf-8").splitlines()
                  if linea.strip() and not linea.startswith("#")}
    for item in items:
        if item.nodeid in pendientes:
            item.add_marker(pytest.mark.xfail(reason="Plan 2.0: comportamiento viejo (ver v2_pendientes_tarea7.txt); se adapta en la tarea 7-8",
                                              strict=False))


@pytest.fixture(autouse=True)
def _orden_fijo(monkeypatch):
    """Cristian, 18 dic: el orden pública/DM se sortea y la espera entre los dos pasos es de 5-20 s al azar. Los tests
    de antes prueban el flujo con «pública primero» y 5 s; aquí se fijan así. El azar de verdad lo prueba
    `test_azar_y_frenos.py` (que pone sus propios valores)."""
    from bot import procesar

    monkeypatch.setattr(procesar, "PROB_DM_PRIMERO", 0.0)
    monkeypatch.setattr(procesar, "ENTRE_PASOS", (5.0, 5.0))
