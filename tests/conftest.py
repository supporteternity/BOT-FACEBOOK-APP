from datetime import UTC, datetime, timedelta

import pytest

from bot import config, db

AHORA = datetime(2026, 11, 24, 18, 0, tzinfo=UTC)
PAGINA = "111222333"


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
