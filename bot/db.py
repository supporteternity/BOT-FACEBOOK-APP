"""Base de datos SQLite: conexión en modo WAL y migraciones por versión (copiado del bot de TikTok; esquema de
CONTRATOS.md §2)."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from bot import config

NOMBRE_DB = "bot.db"

# Cada entrada es una migración; su posición (1, 2, ...) es la versión que deja la base.
# El mecanismo (MIGRACIONES, migrar, preparar, junto, conectar) es el del bot de TikTok; el esquema es nuevo
# (CONTRATOS.md §2): las tablas que se reutilizan conservan su forma, con `plataforma` en las de personas.
MIGRACIONES: list[str] = [
    # v1 — esquema inicial del bot de Facebook
    """
    CREATE TABLE publicaciones (
      id              TEXT PRIMARY KEY,               -- post_id de Meta («PAGEID_POSTID»)
      tipo            TEXT,                           -- 'post' | 'reel' | NULL si no se sabe
      enlace          TEXT,
      primera_vez     TEXT NOT NULL,                  -- ISO UTC
      activa          INTEGER NOT NULL DEFAULT 1      -- 0 = el bot ignora sus comentarios nuevos
    );

    CREATE TABLE contactos (
      user_id         TEXT PRIMARY KEY,               -- PSID o from.id de Facebook
      usuario         TEXT NOT NULL,                  -- nombre visible
      nombre          TEXT,
      contactado      INTEGER NOT NULL DEFAULT 0,
      resultado       TEXT,
      contactado_en   TEXT,
      es_equipo       INTEGER NOT NULL DEFAULT 0,
      etapa           TEXT NOT NULL DEFAULT 'A',      -- A nuevo · B tiene la info · C dio número · D el equipo habló
      telefono        TEXT,
      humano          INTEGER NOT NULL DEFAULT 0,     -- la atiende una persona: el bot no contesta en el chat
      humano_motivo   TEXT,
      respuestas_auto INTEGER NOT NULL DEFAULT 0,
      ultimo_recordatorio_en TEXT,
      origen          TEXT,                           -- comentario | mensaje
      post_origen     TEXT,
      plataforma      TEXT NOT NULL DEFAULT 'facebook'
    );
    CREATE INDEX idx_contactos_usuario ON contactos(usuario);

    CREATE TABLE comentarios (
      id              TEXT PRIMARY KEY,               -- comment_id de Meta (idempotencia: INSERT OR IGNORE)
      post_id         TEXT NOT NULL REFERENCES publicaciones(id),
      user_id         TEXT,                           -- from.id (puede faltar)
      nombre          TEXT,                           -- from.name
      texto           TEXT NOT NULL DEFAULT '',
      plataforma      TEXT NOT NULL DEFAULT 'facebook',
      comentado_en    TEXT,                           -- created_time del aviso, ISO UTC
      recibido_en     TEXT NOT NULL,                  -- cuando llegó el webhook
      estado          TEXT NOT NULL DEFAULT 'pendiente',
      motivo          TEXT,                           -- por qué se saltó / detalle corto
      intentos        INTEGER NOT NULL DEFAULT 0,
      listo_desde     TEXT,                           -- no procesar antes de esta hora (reintentos)
      codigo_error    TEXT,                           -- «code/subcode» de Meta del último error
      ultimo_error    TEXT,
      dm_texto_id     INTEGER,
      publica_texto_id INTEGER,
      dm_en           TEXT,
      publica_en      TEXT,
      actualizado_en  TEXT NOT NULL,
      es_respuesta    INTEGER NOT NULL DEFAULT 0      -- 1 = respuesta a otro comentario (parent_id != post_id)
    );
    CREATE INDEX comentarios_cola ON comentarios(estado, listo_desde, recibido_en);
    CREATE UNIQUE INDEX un_dm_por_persona_y_post ON comentarios(user_id, post_id)
      WHERE estado IN ('dm_enviado', 'completado');  -- v4 (Plan 2.0): WHERE dm_en IS NOT NULL

    CREATE TABLE avisos_meta (                        -- últimos webhooks recibidos (Conexión / diagnóstico; 7 días)
      id              INTEGER PRIMARY KEY,
      recibido_en     TEXT NOT NULL,
      campo           TEXT,
      resumen         TEXT,
      firma_ok        INTEGER NOT NULL
    );

    CREATE TABLE acciones (
      id              INTEGER PRIMARY KEY AUTOINCREMENT,
      tipo            TEXT NOT NULL,
      comentario_id   TEXT,
      post_id         TEXT,
      texto_id        INTEGER,
      resultado       TEXT NOT NULL,                  -- ok | simulado | temporal | limite | permisos | …
      hecho_en        TEXT NOT NULL,
      duracion_ms     INTEGER
    );
    CREATE INDEX idx_acciones_tiempo ON acciones(hecho_en);

    CREATE TABLE eventos (
      id              INTEGER PRIMARY KEY AUTOINCREMENT,
      tipo            TEXT NOT NULL,
      detalle         TEXT,
      captura         TEXT,
      creado_en       TEXT NOT NULL
    );

    CREATE TABLE textos (
      id              INTEGER PRIMARY KEY AUTOINCREMENT,
      tipo            TEXT NOT NULL,
      contenido       TEXT NOT NULL,
      activo          INTEGER NOT NULL DEFAULT 1,
      veces_usado     INTEGER NOT NULL DEFAULT 0
    );

    CREATE TABLE config (
      clave           TEXT PRIMARY KEY,
      valor           TEXT NOT NULL,
      actualizado_en  TEXT NOT NULL
    );

    CREATE TABLE estado_bot (
      id              INTEGER PRIMARY KEY CHECK (id = 1),
      modo            TEXT NOT NULL,
      nivel_ritmo     INTEGER NOT NULL DEFAULT 1,
      frenado_hasta   TEXT,
      frenos_7d       INTEGER NOT NULL DEFAULT 0,
      ultimo_latido   TEXT NOT NULL,
      mensaje         TEXT
    );

    CREATE TABLE mensajes (
      id              INTEGER PRIMARY KEY AUTOINCREMENT,
      user_id         TEXT NOT NULL,
      de              TEXT NOT NULL,                  -- persona | bot
      texto           TEXT NOT NULL,
      clase           TEXT,                           -- telefono | humano | duda | interes | otro
      creado_en       TEXT NOT NULL,
      plataforma      TEXT NOT NULL DEFAULT 'facebook',
      procesado       INTEGER NOT NULL DEFAULT 0,     -- 0 = falta revisarlo (procesar_mensajes)
      mid             TEXT                            -- id del mensaje en Meta (idempotencia: INSERT OR IGNORE)
    );
    CREATE INDEX idx_mensajes_persona ON mensajes(user_id, id);
    CREATE UNIQUE INDEX un_mensaje_por_mid ON mensajes(mid) WHERE mid IS NOT NULL;

    CREATE TABLE leads (
      id              INTEGER PRIMARY KEY AUTOINCREMENT,
      user_id         TEXT NOT NULL,
      usuario         TEXT NOT NULL,
      nombre          TEXT,
      telefono        TEXT NOT NULL,
      post_id         TEXT,
      palabra_clave   TEXT,
      creado_en       TEXT NOT NULL,
      correo_en       TEXT,
      webhook_en      TEXT,
      webhook_error   TEXT,
      hablado_en      TEXT,
      vendedor        TEXT,
      plataforma      TEXT NOT NULL DEFAULT 'facebook',
      mensaje_en      TEXT,                           -- cuándo escribió la persona (ventana de 24 h de Messenger)
      confirmacion    TEXT,                           -- confirmar_numero: pendiente | enviando | enviada | simulada |
                                                      --   fuera_de_plazo | incierta | error (NULL = no aplica)
      confirmacion_en TEXT
    );
    CREATE INDEX idx_leads_persona ON leads(user_id);

    CREATE TABLE usuarios (
      id              INTEGER PRIMARY KEY AUTOINCREMENT,
      nombre          TEXT NOT NULL UNIQUE COLLATE NOCASE,
      rol             TEXT NOT NULL,              -- dueno | equipo | soporte
      clave           TEXT NOT NULL,              -- resumen pbkdf2 (config.resumen_clave)
      activo          INTEGER NOT NULL DEFAULT 1,
      creado_en       TEXT NOT NULL,
      ultimo_acceso   TEXT
    );
    CREATE TABLE auditoria (
      id              INTEGER PRIMARY KEY AUTOINCREMENT,
      usuario_id      INTEGER,
      usuario         TEXT NOT NULL,              -- copia del nombre (por si después se borra el usuario)
      rol             TEXT,
      accion          TEXT NOT NULL,
      ruta            TEXT,
      objeto          TEXT,
      datos           TEXT,                       -- JSON: lo que se envió (claves enmascaradas)
      cambios         TEXT,                       -- JSON: {clave: [antes, después]} de ajustes y textos
      ip              TEXT,
      creado_en       TEXT NOT NULL
    );
    CREATE INDEX idx_auditoria_fecha ON auditoria(creado_en);

    CREATE TABLE telemetria (
      clave           TEXT PRIMARY KEY,
      valor           TEXT NOT NULL
    );
    """,
    # v2 — canal «perfil» (perfil personal de Facebook por navegador, ejecutado por el agente; DISENO-PERFIL.md §2.5)
    """
    ALTER TABLE publicaciones ADD COLUMN plataforma TEXT NOT NULL DEFAULT 'facebook';
    ALTER TABLE acciones      ADD COLUMN plataforma TEXT NOT NULL DEFAULT 'facebook';
    ALTER TABLE eventos       ADD COLUMN plataforma TEXT NOT NULL DEFAULT 'facebook';
    ALTER TABLE contactos     ADD COLUMN ultimo_visto TEXT;  -- perfil: firma del último mensaje de la persona ya leído

    -- estado_bot admite dos filas: 1 = Página, 2 = perfil. SQLite no cambia un CHECK: se rehace la tabla.
    CREATE TABLE estado_bot_v2 (
      id              INTEGER PRIMARY KEY CHECK (id IN (1, 2)),
      modo            TEXT NOT NULL,
      nivel_ritmo     INTEGER NOT NULL DEFAULT 1,
      frenado_hasta   TEXT,
      frenos_7d       INTEGER NOT NULL DEFAULT 0,
      ultimo_latido   TEXT NOT NULL,
      mensaje         TEXT
    );
    INSERT INTO estado_bot_v2 (id, modo, nivel_ritmo, frenado_hasta, frenos_7d, ultimo_latido, mensaje)
      SELECT id, modo, nivel_ritmo, frenado_hasta, frenos_7d, ultimo_latido, mensaje FROM estado_bot;
    DROP TABLE estado_bot;
    ALTER TABLE estado_bot_v2 RENAME TO estado_bot;

    -- Trabajos que el VPS encarga a la computadora del perfil (DISENO-PERFIL.md §2.7).
    CREATE TABLE trabajos_perfil (
      id              INTEGER PRIMARY KEY AUTOINCREMENT,
      tipo            TEXT NOT NULL,          -- enviar_dm | responder | enviar_mensaje |
                                              -- leer_publicaciones | leer_comentarios | leer_notificaciones |
                                              -- leer_bandeja | comprobar_sesion | abrir_sesion | cerrar_sesion |
                                              -- autoprueba | actualizar
      datos           TEXT NOT NULL,          -- JSON con lo necesario (ids, texto, ids ya conocidos…)
      comentario_id   TEXT,                   -- si va de un comentario (para el Registro y soporte)
      estado          TEXT NOT NULL DEFAULT 'pendiente',
                                              -- pendiente | entregado | hecho | cancelado | caducado
      creado_en       TEXT NOT NULL,
      entregado_en    TEXT,
      vence_en        TEXT,                   -- hasta cuándo espera el VPS el resultado
      terminado_en    TEXT,
      resultado       TEXT,                   -- JSON del agente
      tarde           INTEGER NOT NULL DEFAULT 0  -- 1 = el resultado llegó cuando el VPS ya no esperaba
    );
    CREATE INDEX trabajos_perfil_cola ON trabajos_perfil(estado, id);
    """,
    # v3 — perfil: última vez que la publicación salió en la biografía o en un aviso de Facebook (CONTRATOS §42). La
    # ventana de `perfil_dias_publicaciones` cuenta desde la última actividad, no desde que el bot la descubrió.
    """
    ALTER TABLE publicaciones ADD COLUMN vista_en TEXT;
    """,
    # v4 — Plan 2.0 (data-model.md §3): pública → 5 s → DM. Un comentario `completado` puede no tener DM (ya
    # atendido, no acepta mensajes): el índice «un DM por persona y publicación» mira `dm_en`, no el estado.
    # El código viejo guardaba el segundo comentario de la misma persona como `saltado/ya_atendido` CON `dm_en`: con
    # dos filas así el índice no se crea y el bot no arranca. El DM queda apuntado en una sola (la completada).
    """
    UPDATE comentarios SET dm_en = NULL WHERE rowid IN (
      SELECT rowid FROM (
        SELECT rowid, ROW_NUMBER() OVER (
          PARTITION BY user_id, post_id
          ORDER BY estado IN ('completado', 'dm_enviado') DESC, dm_en, rowid) AS n
        FROM comentarios WHERE dm_en IS NOT NULL)
      WHERE n > 1);
    DROP INDEX un_dm_por_persona_y_post;
    CREATE UNIQUE INDEX un_dm_por_persona_y_post ON comentarios(user_id, post_id) WHERE dm_en IS NOT NULL;
    """,
    # v5 — Plan 2.0 (data-model.md §2 y §4): estados y textos nuevos, sin cambiar columnas. Nada se publica tarde ni
    # sale un DM de más: un DM hecho sin su pública queda completado; lo que esperaba una respuesta alternativa, de
    # desborde o de error se cierra; un DM que quedó en el aire (`dm_incierto` sin cambiar el estado, como lo dejaba el
    # código viejo al cortarse) queda completado y nunca se repite. El lote apartado como sospechoso (§44.5 a) vuelve a la cola solo si es de los
    # últimos 7 días. Los textos que desaparecen no se borran: quedan apagados (activo = 0).
    """
    UPDATE comentarios SET estado = 'completado', motivo = 'sin_publica_v2' WHERE estado = 'dm_enviado';
    UPDATE comentarios SET estado = 'completado', listo_desde = NULL
      WHERE estado IN ('pendiente', 'reintentar') AND motivo = 'dm_incierto';
    UPDATE comentarios SET motivo = estado, estado = 'completado'
      WHERE estado IN ('completado_alt', 'completado_desborde', 'completado_error');
    UPDATE comentarios SET estado = 'pendiente', motivo = NULL, intentos = 0, listo_desde = NULL
      WHERE estado = 'saltado' AND motivo = 'lote_sospechoso'
        AND comentado_en >= strftime('%Y-%m-%dT%H:%M:%S', 'now', '-7 days');
    UPDATE comentarios SET estado = 'fallido', motivo = 'migrado_v2'
      WHERE estado IN ('pendiente', 'reintentar') AND motivo IN ('pendiente_alt', 'alt_incierta',
        'pendiente_desborde', 'desborde_incierta', 'pendiente_error', 'error_incierta');
    UPDATE textos SET activo = 0
      WHERE tipo IN ('respuesta', 'respuesta_alt', 'respuesta_desborde', 'respuesta_error');
    INSERT INTO textos (tipo, contenido)
      SELECT 'respuesta', v.c FROM (
        SELECT 1 AS n, '¡Te mando la info por privado, salvaje! Si no te llega, escríbeme {palabra} 👊' AS c
        UNION ALL SELECT 2, '¡Qué onda, salvaje! Ahí te escribo por mensaje. Si no lo ves, mándame {palabra} por privado 🔥'
        UNION ALL SELECT 3, '¡Vamos, salvaje! Te paso todo por DM. Si no te aparece, escríbeme {palabra} 👉🏼') AS v
      WHERE EXISTS (SELECT 1 FROM textos WHERE tipo = 'respuesta') ORDER BY v.n;
    """,
]
VERSION_ESQUEMA = len(MIGRACIONES)

# Índices solo para ir más rápido. No cambian datos ni la versión del esquema. Se crean después de las migraciones
# (los de la v2 usan columnas de la v2).
INDICES_V1 = """
CREATE INDEX IF NOT EXISTS idx_comentarios_fecha ON comentarios(recibido_en);
CREATE INDEX IF NOT EXISTS idx_comentarios_post ON comentarios(post_id);
CREATE INDEX IF NOT EXISTS idx_comentarios_persona ON comentarios(user_id, post_id);
CREATE INDEX IF NOT EXISTS idx_eventos_tipo ON eventos(tipo, creado_en);
CREATE INDEX IF NOT EXISTS idx_mensajes_procesado ON mensajes(procesado, id);
CREATE INDEX IF NOT EXISTS idx_avisos_meta_fecha ON avisos_meta(recibido_en);
CREATE INDEX IF NOT EXISTS idx_leads_confirmacion ON leads(confirmacion);
"""
INDICES = INDICES_V1 + """
CREATE INDEX IF NOT EXISTS idx_comentarios_canal_cola ON comentarios(plataforma, estado, listo_desde, recibido_en);
CREATE INDEX IF NOT EXISTS idx_acciones_canal ON acciones(plataforma, tipo, hecho_en);
CREATE INDEX IF NOT EXISTS idx_mensajes_canal ON mensajes(plataforma, procesado, id);
"""


def ruta_db() -> Path:
    return config.carpeta_datos() / NOMBRE_DB


def conectar(ruta: Path | None = None, hilos: bool = False) -> sqlite3.Connection:
    """`hilos=True` para el panel (FastAPI puede usar la conexión desde otro hilo dentro de la misma petición)."""
    conn = sqlite3.connect(ruta or ruta_db(), timeout=10, check_same_thread=not hilos)
    conn.row_factory = sqlite3.Row
    _modo_wal(conn)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


def _modo_wal(conn: sqlite3.Connection, intentos: int = 100) -> None:
    """Pasa la base a WAL. En una base recién creada, con «web» y «trabajar» arrancando a la vez, el cambio de modo
    puede chocar («database is locked») sin esperar al busy_timeout: se reintenta unos segundos."""
    import time

    for intento in range(intentos):
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            return
        except sqlite3.OperationalError as e:
            if "locked" not in str(e) or intento == intentos - 1:
                raise
            time.sleep(0.1)


@contextmanager
def junto(conn: sqlite3.Connection, inmediata: bool = False):
    """Varios cambios que van juntos: se guardan todos o ninguno (auditoría 26 nov, hallazgo 20). Si ya hay un
    grupo abierto, estos cambios entran en él y se guardan al cerrarse el de fuera (un `with conn:` dentro de otro
    guardaba a mitad)."""
    if conn.in_transaction:
        yield
        return
    # `inmediata`: toma ya el permiso de escritura, así otro proceso no puede leer lo mismo y escribir a la vez (#22).
    conn.execute("BEGIN IMMEDIATE" if inmediata else "BEGIN")
    try:
        yield
    except BaseException:
        conn.rollback()
        raise
    conn.commit()


def _sentencias(script: str) -> list[str]:
    """Las sentencias de un script SQL, una a una (para ejecutarlas dentro de una transacción ya abierta:
    executescript la cerraría)."""
    sentencias, actual = [], ""
    for linea in script.splitlines(keepends=True):
        actual += linea
        if sqlite3.complete_statement(actual):
            if actual.strip():
                sentencias.append(actual.strip())
            actual = ""
    if actual.strip() and actual.strip().strip(";").strip() and not actual.strip().startswith("--"):
        sentencias.append(actual.strip())
    return sentencias


def migrar(conn: sqlite3.Connection) -> int:
    """Lleva la base a VERSION_ESQUEMA. Auditoría 29 nov #22: con el bot y el panel arrancando a la vez, los dos leían
    la versión antes de migrar y el segundo repetía la migración («table usuarios already exists»). Ahora todo va en
    una sola transacción BEGIN IMMEDIATE (el otro espera) y la versión se lee ya dentro: el segundo no hace nada.
    Si algo falla, no queda nada a medias (auditoría 29 nov #2)."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > VERSION_ESQUEMA:
            raise RuntimeError(f"La base es de una versión más nueva ({version}) que este programa ({VERSION_ESQUEMA}).")
        for numero in range(version + 1, VERSION_ESQUEMA + 1):
            for sentencia in _sentencias(MIGRACIONES[numero - 1]):
                conn.execute(sentencia)
            conn.execute(f"PRAGMA user_version = {numero}")
        for sentencia in _sentencias(INDICES):
            conn.execute(sentencia)
        conn.commit()
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise
    return VERSION_ESQUEMA


def preparar(sembrar: bool = True) -> sqlite3.Connection:
    """Crea la carpeta de datos y bot.db si faltan, migra y rellena la config por defecto."""
    carpeta = config.carpeta_datos(crear=True)
    conn = conectar(carpeta / NOMBRE_DB)
    try:
        migrar(conn)
        config.inicializar(conn, carpeta)
        if sembrar:
            from bot import textos

            textos.sembrar(conn)  # textos de fábrica en los tipos vacíos
        ahora = datetime.now(UTC).isoformat(timespec="seconds")
        with conn:
            conn.execute(
                "INSERT OR IGNORE INTO estado_bot (id, modo, ultimo_latido, mensaje) VALUES (1, 'activo', ?, ?)",
                (ahora, "Arrancando"),
            )
            # Fila 2 = canal «perfil» (DISENO-PERFIL.md §2.5): sin computadora vinculada hasta que el agente dé señal.
            conn.execute(
                "INSERT OR IGNORE INTO estado_bot (id, modo, ultimo_latido, mensaje) VALUES (2, 'sin_computadora', ?, ?)",
                (ahora, "Falta vincular la computadora del perfil"),
            )
    except BaseException:
        if conn.in_transaction:  # auditoría 29 nov #2: nunca dejar la base bloqueada ni la conexión abierta
            conn.rollback()
        conn.close()
        raise
    return conn
