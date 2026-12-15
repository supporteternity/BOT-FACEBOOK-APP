from datetime import UTC, datetime, timedelta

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
    # Sin descanso de noche en la Página (CONTRATOS §12): algunos tests usan la hora real y no pueden depender de
    # cuándo se corren. Los del descanso lo ponen a mano (test_no_se_frena.py).
    config.guardar(c, "descanso", "")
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
