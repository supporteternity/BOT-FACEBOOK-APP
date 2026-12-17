"""Migración 2 (canal «perfil», DISENO-PERFIL.md §2.5): una base v1 con datos en todas las tablas pasa a v2 sin
perder nada; la fila 1 de `estado_bot` queda intacta y `preparar` crea la fila 2; migrar dos veces no hace nada; un
programa v1 no abre una base v2."""

import sqlite3

import pytest

from bot import config, db

AHORA = "2026-11-30T10:00:00+00:00"

# Una fila por tabla de la v1, con todas sus columnas rellenas.
FILAS_V1 = {
    "publicaciones": {"id": "111_1", "tipo": "reel", "enlace": "https://fb.com/1", "primera_vez": AHORA, "activa": 0},
    "contactos": {"user_id": "psid-ana", "usuario": "Ana López", "nombre": "Ana", "contactado": 1, "resultado": "dm",
                  "contactado_en": AHORA, "es_equipo": 0, "etapa": "C", "telefono": "+34600111222", "humano": 1,
                  "humano_motivo": "dio su número", "respuestas_auto": 2, "ultimo_recordatorio_en": AHORA,
                  "origen": "comentario", "post_origen": "111_1", "plataforma": "facebook"},
    "comentarios": {"id": "111_1_9", "post_id": "111_1", "user_id": "psid-ana", "nombre": "Ana López", "texto": "info",
                    "plataforma": "facebook", "comentado_en": AHORA, "recibido_en": AHORA, "estado": "completado",
                    "motivo": None, "intentos": 1, "listo_desde": None, "codigo_error": "10/2018108",
                    "ultimo_error": "x", "dm_texto_id": 1, "publica_texto_id": 2, "dm_en": AHORA, "publica_en": AHORA,
                    "actualizado_en": AHORA, "es_respuesta": 0},
    "avisos_meta": {"id": 1, "recibido_en": AHORA, "campo": "feed", "resumen": "comentario", "firma_ok": 1},
    "acciones": {"id": 1, "tipo": "dm", "comentario_id": "111_1_9", "post_id": "111_1", "texto_id": 1,
                 "resultado": "ok", "hecho_en": AHORA, "duracion_ms": 120},
    "eventos": {"id": 1, "tipo": "meta_limite", "detalle": "pausa 1 h", "captura": None, "creado_en": AHORA},
    "textos": {"id": 1, "tipo": "dm", "contenido": "Hola {nombre}", "activo": 1, "veces_usado": 3},
    "config": {"clave": "tope_diario_dm", "valor": "1300", "actualizado_en": AHORA},
    "estado_bot": {"id": 1, "modo": "limite_meta", "nivel_ritmo": 2, "frenado_hasta": "2026-11-30T14:00:00+00:00",
                   "frenos_7d": 1, "ultimo_latido": AHORA, "mensaje": "Meta pidió esperar"},
    "mensajes": {"id": 1, "user_id": "psid-ana", "de": "persona", "texto": "mi número 600111222", "clase": "telefono",
                 "creado_en": AHORA, "plataforma": "facebook", "procesado": 1, "mid": "m_1"},
    "leads": {"id": 1, "user_id": "psid-ana", "usuario": "Ana López", "nombre": "Ana", "telefono": "+34600111222",
              "post_id": "111_1", "palabra_clave": None, "creado_en": AHORA, "correo_en": AHORA, "webhook_en": None,
              "webhook_error": None, "hablado_en": None, "vendedor": None, "plataforma": "facebook",
              "mensaje_en": AHORA, "confirmacion": "enviada", "confirmacion_en": AHORA},
    "usuarios": {"id": 1, "nombre": "dueno", "rol": "dueno", "clave": "pbkdf2$a$b", "activo": 1, "creado_en": AHORA,
                 "ultimo_acceso": AHORA},
    "auditoria": {"id": 1, "usuario_id": 1, "usuario": "dueno", "rol": "dueno", "accion": "guardar", "ruta": "/ajustes",
                  "objeto": "config", "datos": "{}", "cambios": "{}", "ip": "127.0.0.1", "creado_en": AHORA},
    "telemetria": {"clave": "instalacion", "valor": "abc"},
}


@pytest.fixture
def solo_v1(monkeypatch):
    """El programa como era en la v1 (solo la primera migración)."""
    monkeypatch.setattr(db, "MIGRACIONES", db.MIGRACIONES[:1])
    monkeypatch.setattr(db, "VERSION_ESQUEMA", 1)


def _base_v1(ruta, monkeypatch) -> None:
    """Crea una base v1 (con el mecanismo de migración de la v1) y mete una fila en cada tabla."""
    with monkeypatch.context() as m:
        m.setattr(db, "MIGRACIONES", db.MIGRACIONES[:1])
        m.setattr(db, "VERSION_ESQUEMA", 1)
        m.setattr(db, "INDICES", db.INDICES_V1)
        conn = db.conectar(ruta)
        assert db.migrar(conn) == 1
        with conn:
            for tabla, fila in FILAS_V1.items():
                columnas = ", ".join(fila)
                conn.execute(f"INSERT INTO {tabla} ({columnas}) VALUES ({', '.join('?' * len(fila))})",
                             tuple(fila.values()))
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
        conn.close()


def _columnas(conn, tabla: str) -> set[str]:
    return {f[1] for f in conn.execute(f"PRAGMA table_info({tabla})")}


def test_v1_con_datos_pasa_a_v2_sin_perder_nada(tmp_path, monkeypatch):
    ruta = tmp_path / "datos con espacios" / "bot.db"
    ruta.parent.mkdir()
    _base_v1(ruta, monkeypatch)
    conn = db.conectar(ruta)
    assert db.migrar(conn) == 5 == db.VERSION_ESQUEMA  # v1 → … → v4 (índice por dm_en) → v5 (Plan 2.0, datos y textos)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 5
    for tabla, fila in FILAS_V1.items():
        filas = conn.execute(f"SELECT * FROM {tabla}").fetchall()
        assert len(filas) == 1, tabla
        guardada = dict(filas[0])
        assert {k: guardada[k] for k in fila} == fila, tabla
    # Las columnas nuevas: lo que había es de la Página.
    for tabla in ("publicaciones", "acciones", "eventos"):
        assert conn.execute(f"SELECT plataforma FROM {tabla}").fetchone()[0] == "facebook", tabla
    assert conn.execute("SELECT ultimo_visto FROM contactos").fetchone()[0] is None
    assert conn.execute("SELECT COUNT(*) FROM trabajos_perfil").fetchone()[0] == 0
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    conn.close()


def test_preparar_sobre_una_v1_deja_la_fila_1_intacta_y_crea_la_fila_2(tmp_path, monkeypatch):
    carpeta = tmp_path / "datos"
    carpeta.mkdir()
    monkeypatch.setenv(config.VAR_CARPETA_DATOS, str(carpeta))
    _base_v1(carpeta / db.NOMBRE_DB, monkeypatch)
    conn = db.preparar(sembrar=False)
    filas = conn.execute("SELECT * FROM estado_bot ORDER BY id").fetchall()
    assert [f["id"] for f in filas] == [1, 2]
    assert dict(filas[0]) == FILAS_V1["estado_bot"]
    assert filas[1]["modo"] == "sin_computadora"
    # El ajuste que había no se pisa; los del perfil se añaden.
    assert config.leer(conn, "tope_diario_dm") == 1300
    assert config.leer(conn, "perfil_tope_diario_dm") == 1000  # Plan 2.0 (P2): tope de fábrica 1000
    conn.close()


def test_esquema_v2(conn):
    assert db.VERSION_ESQUEMA == 5  # v5: Plan 2.0 (data-model.md §2 y §4); v3: `publicaciones.vista_en` (CONTRATOS §42); v4: índice por dm_en (Plan 2.0)
    for tabla in ("publicaciones", "acciones", "eventos", "comentarios", "contactos", "mensajes", "leads"):
        assert "plataforma" in _columnas(conn, tabla), tabla
    assert "ultimo_visto" in _columnas(conn, "contactos")
    assert _columnas(conn, "trabajos_perfil") == {
        "id", "tipo", "datos", "comentario_id", "estado", "creado_en", "entregado_en", "vence_en", "terminado_en",
        "resultado", "tarde"}
    indices = {f[0] for f in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
    assert {"trabajos_perfil_cola", "idx_comentarios_canal_cola", "idx_acciones_canal",
            "idx_mensajes_canal"} <= indices
    with conn:
        conn.execute("INSERT INTO trabajos_perfil (tipo, datos, creado_en) VALUES ('enviar_dm', '{}', 'x')")
    t = conn.execute("SELECT * FROM trabajos_perfil").fetchone()
    assert t["estado"] == "pendiente" and t["tarde"] == 0


def test_estado_bot_admite_solo_las_filas_1_y_2(conn):
    assert [tuple(f) for f in conn.execute("SELECT id, modo FROM estado_bot ORDER BY id")] == [
        (1, "activo"), (2, "sin_computadora")]
    with pytest.raises(sqlite3.IntegrityError), conn:
        conn.execute("INSERT INTO estado_bot (id, modo, ultimo_latido) VALUES (3, 'activo', 'x')")


def test_migrar_dos_veces_no_hace_nada(tmp_path, monkeypatch):
    monkeypatch.setenv(config.VAR_CARPETA_DATOS, str(tmp_path / "datos"))
    conn = db.preparar(sembrar=False)
    esquema = conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall()
    estado = [tuple(f) for f in conn.execute("SELECT * FROM estado_bot ORDER BY id")]
    assert db.migrar(conn) == 5
    assert db.migrar(conn) == 5
    conn.close()
    conn = db.preparar(sembrar=False)  # y preparar otra vez tampoco
    assert conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall() == esquema
    assert [tuple(f) for f in conn.execute("SELECT * FROM estado_bot ORDER BY id")] == estado
    conn.close()


def test_un_programa_v1_no_abre_una_base_v2(tmp_path, solo_v1):
    ruta = tmp_path / "bot.db"
    conn = db.conectar(ruta)
    conn.execute("PRAGMA user_version = 2")
    with pytest.raises(RuntimeError, match="versión más nueva"):
        db.migrar(conn)
    assert not conn.in_transaction
    conn.close()


def test_si_la_v2_falla_a_medias_la_base_sigue_en_v1(tmp_path, monkeypatch):
    ruta = tmp_path / "bot.db"
    _base_v1(ruta, monkeypatch)
    monkeypatch.setattr(db, "MIGRACIONES", [db.MIGRACIONES[0], db.MIGRACIONES[1] + "\nSELECT * FROM no_existe;"])
    conn = db.conectar(ruta)
    with pytest.raises(sqlite3.OperationalError):
        db.migrar(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
    assert "plataforma" not in _columnas(conn, "acciones")
    assert "trabajos_perfil" not in {f[0] for f in conn.execute("SELECT name FROM sqlite_master")}
    assert dict(conn.execute("SELECT * FROM estado_bot").fetchone()) == FILAS_V1["estado_bot"]
    conn.close()
