"""Esquema del bot de Facebook (CONTRATOS.md §2): tablas, índice «un DM por persona y publicación» e idempotencia por
comment_id."""

import sqlite3

import pytest
from conftest import AHORA, PAGINA, iso

from bot import db

POST, OTRO_POST = f"{PAGINA}_1", f"{PAGINA}_2"


def _columnas(conn, tabla: str) -> set[str]:
    return {f[1] for f in conn.execute(f"PRAGMA table_info({tabla})")}


def _comentario(conn, cid, user_id="psid-ana", post=POST, estado="pendiente", ignorar=False, dm_en=None):
    with conn:
        conn.execute("INSERT OR IGNORE INTO publicaciones (id, primera_vez) VALUES (?, ?)", (post, iso(AHORA)))
        conn.execute(
            f"INSERT {'OR IGNORE ' if ignorar else ''}INTO comentarios (id, post_id, user_id, nombre, texto, "
            "recibido_en, estado, actualizado_en, dm_en) VALUES (?, ?, ?, 'Ana López', 'info', ?, ?, ?, ?)",
            (cid, post, user_id, iso(AHORA), estado, iso(AHORA), dm_en))


def test_la_migracion_crea_las_tablas_del_contrato(conn):
    tablas = {f[0] for f in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"publicaciones", "comentarios", "avisos_meta", "contactos", "acciones", "eventos", "textos", "config",
            "estado_bot", "mensajes", "leads", "usuarios", "auditoria", "telemetria"} <= tablas
    assert not {"reels", "seguidores", "conversaciones", "envios"} & tablas
    # v2 (canal «perfil», fase P1): ver tests/test_db_v2.py. v3: `publicaciones.vista_en` (CONTRATOS §42).
    # v4 (Plan 2.0, data-model.md §3): el índice «un DM por persona y publicación» mira `dm_en`. v5: datos y textos.
    assert db.VERSION_ESQUEMA == 5 and conn.execute("PRAGMA user_version").fetchone()[0] == 5

    assert _columnas(conn, "publicaciones") == {"id", "tipo", "enlace", "primera_vez", "activa", "plataforma",
                                                "vista_en"}
    assert _columnas(conn, "comentarios") == {
        "id", "post_id", "user_id", "nombre", "texto", "plataforma", "comentado_en", "recibido_en", "estado", "motivo",
        "intentos", "listo_desde", "codigo_error", "ultimo_error", "dm_texto_id", "publica_texto_id", "dm_en",
        "publica_en", "actualizado_en", "es_respuesta"}
    assert _columnas(conn, "avisos_meta") == {"id", "recibido_en", "campo", "resumen", "firma_ok"}
    for tabla in ("contactos", "comentarios", "mensajes", "leads"):
        assert "plataforma" in _columnas(conn, tabla), tabla
    assert {"procesado", "mid"} <= _columnas(conn, "mensajes")
    # Decisiones tras la fase 1: acciones.post_id; fuera lo de seguidores de TikTok.
    assert "post_id" in _columnas(conn, "acciones") and not {"reel_id", "seguidor"} & _columnas(conn, "acciones")
    assert not {"te_sigue", "sigue_mirado_en"} & _columnas(conn, "contactos")
    assert "post_id" in _columnas(conn, "leads") and "reel_id" not in _columnas(conn, "leads")
    assert "post_origen" in _columnas(conn, "contactos") and "reel_origen" not in _columnas(conn, "contactos")
    indices = {f[0] for f in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
    assert {"comentarios_cola", "un_dm_por_persona_y_post"} <= indices


def test_valores_por_defecto_de_un_comentario(conn):
    _comentario(conn, "c1")
    c = conn.execute("SELECT * FROM comentarios WHERE id = 'c1'").fetchone()
    assert c["estado"] == "pendiente" and c["intentos"] == 0 and c["plataforma"] == "facebook"
    assert conn.execute("SELECT activa FROM publicaciones WHERE id = ?", (POST,)).fetchone()[0] == 1


def test_un_solo_dm_por_persona_y_publicacion(conn):
    # Plan 2.0 (data-model.md §3): cuenta `dm_en`, no el estado.
    _comentario(conn, "c1", estado="completado", dm_en=iso(AHORA))
    with pytest.raises(sqlite3.IntegrityError):
        _comentario(conn, "c2", estado="completado", dm_en=iso(AHORA))  # la misma persona, la misma publicación
    _comentario(conn, "c3", post=OTRO_POST, estado="completado", dm_en=iso(AHORA))  # otra publicación: sí
    _comentario(conn, "c4", user_id="psid-luis", estado="completado", dm_en=iso(AHORA))  # otra persona: sí
    assert conn.execute("SELECT COUNT(*) FROM comentarios WHERE dm_en IS NOT NULL").fetchone()[0] == 3


def test_sin_dm_los_demas_comentarios_de_la_persona_no_chocan(conn):
    _comentario(conn, "c1", estado="completado", dm_en=iso(AHORA))
    # Plan 2.0: con la pública antes del DM, otros comentarios suyos pueden quedar `completado` sin DM.
    for i, estado in enumerate(("pendiente", "publica_enviada", "saltado", "simulado", "fallido", "completado",
                                "reintentar")):
        _comentario(conn, f"x{i}", estado=estado)
    # Y darle `dm_en` a uno de ellos choca con el que ya tiene el DM.
    with pytest.raises(sqlite3.IntegrityError), conn:
        conn.execute("UPDATE comentarios SET dm_en = ? WHERE id = 'x0'", (iso(AHORA),))


def test_comentarios_sin_user_id_no_chocan(conn):
    _comentario(conn, "c1", user_id=None, estado="completado")
    _comentario(conn, "c2", user_id=None, estado="completado")  # NULL ≠ NULL en un índice único


def test_insert_or_ignore_del_mismo_comment_id_no_duplica(conn):
    _comentario(conn, "c1", ignorar=True)
    _comentario(conn, "c1", ignorar=True)  # Meta reenvía el mismo aviso
    assert conn.execute("SELECT COUNT(*) FROM comentarios WHERE id = 'c1'").fetchone()[0] == 1
    with pytest.raises(sqlite3.IntegrityError):
        _comentario(conn, "c1")  # sin OR IGNORE, la clave primaria lo impide


def test_un_comentario_necesita_su_publicacion(conn):
    with pytest.raises(sqlite3.IntegrityError), conn:
        conn.execute("INSERT INTO comentarios (id, post_id, recibido_en, actualizado_en) VALUES ('c1', 'no-existe', ?, ?)",
                     (iso(AHORA), iso(AHORA)))
