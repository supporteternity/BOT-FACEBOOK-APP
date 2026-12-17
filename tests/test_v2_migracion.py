"""Plan 2.0, tarea 7 (R6, P6; data-model.md §2, §4 y §5): un solo juego de textos, sin desborde, y las filas viejas
pasan a los estados nuevos sin publicar tarde ni mandar un DM de más."""

from datetime import UTC, datetime, timedelta

import pytest

from bot import config, db, textos

AHORA = datetime.now(UTC)


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


@pytest.fixture
def base_vieja(tmp_path):
    """Una base en la v4 (la de antes de la tarea 7) con una fila de cada caso."""
    conn = db.conectar(tmp_path / "bot.db")
    conn.execute("BEGIN IMMEDIATE")
    for numero in range(1, 5):
        for sentencia in db._sentencias(db.MIGRACIONES[numero - 1]):
            conn.execute(sentencia)
    conn.execute("PRAGMA user_version = 4")
    conn.commit()
    reciente, viejo = _iso(AHORA - timedelta(days=2)), _iso(AHORA - timedelta(days=9))
    filas = [
        ("c_dm_enviado", "dm_enviado", None, reciente, _iso(AHORA)),
        ("c_alt", "completado_alt", None, reciente, None),
        ("c_desborde", "completado_desborde", None, reciente, None),
        ("c_error", "completado_error", None, reciente, None),
        ("c_lote_viejo", "saltado", "lote_sospechoso", viejo, None),
        ("c_lote_nuevo", "saltado", "lote_sospechoso", reciente, None),
        ("c_reintentar_alt", "reintentar", "pendiente_alt", reciente, None),
        ("c_reintentar_dm", "reintentar", None, reciente, None),
        ("c_completado", "completado", None, reciente, _iso(AHORA)),
    ]
    with conn:
        conn.execute("INSERT INTO publicaciones (id, primera_vez) VALUES ('p', ?)", (_iso(AHORA),))
        for i, (cid, estado, motivo, comentado, dm_en) in enumerate(filas):
            conn.execute("INSERT INTO comentarios (id, post_id, user_id, nombre, texto, comentado_en, recibido_en, "
                         "estado, motivo, dm_en, actualizado_en) VALUES (?, 'p', ?, 'Ana', 'info', ?, ?, ?, ?, ?, ?)",
                         (cid, f"u{i}", comentado, comentado, estado, motivo, dm_en, comentado))
        conn.executemany("INSERT INTO textos (tipo, contenido) VALUES (?, ?)", [
            ("respuesta", "¡Listo {nombre}! Te lo mandé por mensaje privado"), ("respuesta_alt", "alt"),
            ("respuesta_desborde", "desborde"), ("respuesta_error", "error"), ("dm", "Hola {landing}")])
    yield conn
    conn.close()


def estado(conn, cid):
    f = conn.execute("SELECT estado, motivo FROM comentarios WHERE id = ?", (cid,)).fetchone()
    return f["estado"], f["motivo"]


def test_migracion_no_publica_tarde_ni_manda_dm(base_vieja):
    db.migrar(base_vieja)
    assert estado(base_vieja, "c_dm_enviado") == ("completado", "sin_publica_v2")
    assert estado(base_vieja, "c_alt")[0] == "completado"
    assert estado(base_vieja, "c_lote_viejo")[0] == "saltado"   # comentado hace > 7 días
    assert estado(base_vieja, "c_lote_nuevo")[0] == "pendiente"


def test_migracion_guarda_el_estado_viejo_y_cierra_los_reintentos_viejos(base_vieja):
    db.migrar(base_vieja)
    assert estado(base_vieja, "c_alt") == ("completado", "completado_alt")
    assert estado(base_vieja, "c_desborde") == ("completado", "completado_desborde")
    assert estado(base_vieja, "c_error") == ("completado", "completado_error")
    assert estado(base_vieja, "c_reintentar_alt") == ("fallido", "migrado_v2")
    assert estado(base_vieja, "c_reintentar_dm") == ("reintentar", None)  # un DM pendiente normal: sigue
    assert estado(base_vieja, "c_completado") == ("completado", None)


def test_migracion_de_textos_no_borra_nada(base_vieja):
    db.migrar(base_vieja)
    activos = {(f["tipo"], f["contenido"]) for f in base_vieja.execute("SELECT * FROM textos WHERE activo = 1")}
    assert {t for t, _ in activos} == {"respuesta", "dm"}
    assert {c for t, c in activos if t == "respuesta"} == set(textos.TEXTOS_DE_FABRICA["respuesta"])
    assert base_vieja.execute("SELECT COUNT(*) FROM textos WHERE activo = 0").fetchone()[0] == 4
    assert ("dm", "Hola {landing}") in activos


def test_solo_tres_tipos_de_texto():
    assert textos.TIPOS == ("dm", "respuesta", "confirmar_numero")


def test_palabra_de_fabrica_salvaje():
    assert config.DEFAULTS["palabras_clave"] == ["Salvaje"]


def test_respuestas_de_fabrica_las_aprobadas():
    assert textos.TEXTOS_DE_FABRICA["respuesta"] == (
        "¡Te mando la info por privado, salvaje! Si no te llega, escríbeme {palabra} 👊",
        "¡Qué onda, salvaje! Ahí te escribo por mensaje. Si no lo ves, mándame {palabra} por privado 🔥",
        "¡Vamos, salvaje! Te paso todo por DM. Si no te aparece, escríbeme {palabra} 👉🏼",
    )


def test_sin_claves_de_desborde():
    for clave in ("desborde", "tope_diario_desborde", "perfil_desborde", "perfil_tope_diario_desborde"):
        assert clave not in config.DEFAULTS


# ---------------------------------------------------------------- revisión de la fase 2: nada de un DM de más


def _base_en(tmp_path, version):
    conn = db.conectar(tmp_path / "bot.db")
    conn.execute("BEGIN IMMEDIATE")
    for numero in range(1, version + 1):
        for sentencia in db._sentencias(db.MIGRACIONES[numero - 1]):
            conn.execute(sentencia)
    conn.execute(f"PRAGMA user_version = {version}")
    conn.commit()
    with conn:
        conn.execute("INSERT INTO publicaciones (id, primera_vez) VALUES ('p', ?)", (_iso(AHORA),))
    return conn


def _meter(conn, cid, usuario, estado_, motivo, dm_en):
    with conn:
        conn.execute("INSERT INTO comentarios (id, post_id, user_id, nombre, texto, comentado_en, recibido_en, estado, "
                     "motivo, dm_en, actualizado_en) VALUES (?, 'p', ?, 'Ana', 'info', ?, ?, ?, ?, ?, ?)",
                     (cid, usuario, _iso(AHORA), _iso(AHORA), estado_, motivo, dm_en, _iso(AHORA)))


def test_base_vieja_con_dos_filas_con_dm_de_la_misma_persona_arranca(tmp_path):
    """El código viejo, ante un segundo comentario de la misma persona, lo guardaba `saltado/ya_atendido` CON `dm_en`.
    El índice nuevo (v4) no puede crearse con dos filas así: la migración no puede impedir que arranque el bot."""
    conn = _base_en(tmp_path, 3)
    _meter(conn, "a", "u1", "completado", None, _iso(AHORA))
    _meter(conn, "b", "u1", "saltado", "ya_atendido", _iso(AHORA))
    db.migrar(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == len(db.MIGRACIONES)
    filas = {f["id"]: f["dm_en"] for f in conn.execute("SELECT id, dm_en FROM comentarios")}
    assert filas["a"] is not None and filas["b"] is None  # el DM queda apuntado en la completada
    conn.close()


@pytest.mark.parametrize("estado_", ["pendiente", "reintentar"])
def test_dm_en_el_aire_del_codigo_viejo_nunca_se_repite(tmp_path, estado_):
    """El código viejo marcaba `dm_incierto` sin cambiar el estado: un corte a mitad del DM dejaba la fila en
    `pendiente`. Con el orden nuevo, eso era pública + OTRO DM. La migración la cierra como completada."""
    conn = _base_en(tmp_path, 4)
    _meter(conn, "x", "u1", estado_, "dm_incierto", None)
    db.migrar(conn)
    assert estado(conn, "x") == ("completado", "dm_incierto")
    conn.close()
