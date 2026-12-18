"""Cola de trabajos que el VPS encarga a la computadora del perfil (tabla `trabajos_perfil`; DISENO-PERFIL.md §2.7,
CONTRATOS.md §9.3).

Reglas de entrega (las que protegen I1 e I2):
- Un trabajo se entrega con un UPDATE condicional `pendiente → entregado` (`rowcount == 1`): nunca dos veces. Solo si
  le quedan al menos `MARGEN_ENTREGA` segundos (el agente no empieza con menos de 20).
- Quien espera el resultado (`PerfilRemoto`) lo da por vencido con otro UPDATE condicional: `pendiente → cancelado`
  (el agente nunca lo tuvo: seguro que no se hizo) o `entregado → caducado` (incierto). Las dos carreras se resuelven
  en SQLite: o se entregó, o se canceló; nunca las dos.
- Un resultado solo cambia el trabajo si está `entregado`. Tarde (cancelado o caducado) se guarda con `tarde = 1` y no
  cambia nada. Repetido, no hace nada.
- Al arrancar el proceso `perfil`, lo que quedó a medias se cierra: `pendiente → cancelado`, `entregado → caducado`.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta

from bot import db
from bot.ritmo import _fecha, iso

ESCRITURA = frozenset({"enviar_dm", "enviar_mensaje", "responder"})
LECTURA = frozenset({"leer_publicaciones", "leer_comentarios",
                     "leer_notificaciones", "leer_bandeja", "comprobar_sesion", "autoprueba"})
CONTROL = frozenset({"abrir_sesion", "cerrar_sesion", "actualizar"})
TIPOS = ESCRITURA | LECTURA | CONTROL
# Lecturas que cuentan para el tope de lecturas por hora. La bandeja y las notificaciones van aparte (CONTRATOS §30).
LECTURAS_CONTENIDO = ("leer_publicaciones", "leer_comentarios")

MARGEN_ENTREGA = timedelta(seconds=25)
# §15.11: el agente no empieza un mensaje con menos de 80 s (60 antes de Intro + 20) ni una respuesta con menos de 65.
# Se entregan con algo más, para que no vuelvan siempre como `no_empezado` (bot.agente.trabajos.margen_para_empezar).
MARGENES_ENTREGA = {"enviar_dm": timedelta(seconds=85), "enviar_mensaje": timedelta(seconds=85),
                    "responder": timedelta(seconds=70)}


def margen_entrega(tipo: str) -> timedelta:
    return MARGENES_ENTREGA.get(tipo, MARGEN_ENTREGA)
PLAZO_DM = timedelta(seconds=180)
PLAZO_RESPUESTA = timedelta(seconds=120)
PLAZO_LECTURA = timedelta(seconds=300)
TERMINADOS = ("hecho", "cancelado", "caducado")


def ahora() -> datetime:
    """El reloj del VPS (los tests lo cambian)."""
    return datetime.now(UTC)


def _json(valor) -> str:
    return json.dumps(valor, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def crear(conn: sqlite3.Connection, tipo: str, datos: dict, momento: datetime, plazo: timedelta,
          comentario_id: str | None = None) -> int:
    """Encarga un trabajo (commit). Devuelve su id."""
    if tipo not in TIPOS:
        raise ValueError(f"Tipo de trabajo desconocido: {tipo!r}")
    with db.junto(conn, inmediata=True):
        cur = conn.execute(
            "INSERT INTO trabajos_perfil (tipo, datos, comentario_id, estado, creado_en, vence_en) "
            "VALUES (?, ?, ?, 'pendiente', ?, ?)", (tipo, _json(datos), comentario_id, iso(momento),
                                                   iso(momento + plazo)))
    return cur.lastrowid


def leer(conn: sqlite3.Connection, tid: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM trabajos_perfil WHERE id = ?", (tid,)).fetchone()


def entregar_siguiente(conn: sqlite3.Connection, momento: datetime, solo_tipos: tuple[str, ...] | None = None
                       ) -> dict | None:
    """El siguiente trabajo pendiente con margen suficiente, ya marcado `entregado`. None si no hay."""
    limite = iso(momento + MARGEN_ENTREGA)
    sql = "SELECT id FROM trabajos_perfil WHERE estado = 'pendiente' AND vence_en >= ?"
    args: tuple = (limite,)
    if solo_tipos is not None:
        sql += f" AND tipo IN ({','.join('?' * len(solo_tipos))})"
        args += tuple(solo_tipos)
    for (tid, tipo) in conn.execute(sql.replace("SELECT id", "SELECT id, tipo", 1) + " ORDER BY id LIMIT 20",
                                    args).fetchall():
        propio = iso(momento + margen_entrega(tipo))
        with db.junto(conn, inmediata=True):
            n = conn.execute("UPDATE trabajos_perfil SET estado = 'entregado', entregado_en = ? "
                             "WHERE id = ? AND estado = 'pendiente' AND vence_en >= ?",
                             (iso(momento), tid, propio)).rowcount
        if n == 1:
            t = leer(conn, tid)
            quedan = max(0.0, (_fecha(t["vence_en"]) - momento).total_seconds())
            return {"id": t["id"], "tipo": t["tipo"], "datos": json.loads(t["datos"]), "quedan_s": quedan}
    return None


def guardar_resultado(conn: sqlite3.Connection, tid: int, resultado: dict, momento: datetime) -> str:
    """Apunta el resultado del agente. Devuelve 'hecho' (aceptado), 'tarde' (guardado sin cambiar nada), 'repetido'
    (el mismo otra vez), 'conflicto' (otro distinto para uno ya terminado), 'no_existe' o 'no_entregado'."""
    texto = _json(resultado)
    with db.junto(conn, inmediata=True):
        t = leer(conn, tid)
        if t is None:
            return "no_existe"
        if t["estado"] == "entregado":
            conn.execute("UPDATE trabajos_perfil SET estado = 'hecho', resultado = ?, terminado_en = ? "
                         "WHERE id = ? AND estado = 'entregado'", (texto, iso(momento), tid))
            return "hecho"
        if t["resultado"] is not None:
            return "repetido" if t["resultado"] == texto else "conflicto"
        if t["estado"] == "caducado" or (t["estado"] == "cancelado" and t["entregado_en"]):
            # Llegó cuando el VPS ya no esperaba: se guarda para soporte y no cambia nada (Plan 2.0: nunca se
            # repite; el comentario ya cuenta como atendido).
            conn.execute("UPDATE trabajos_perfil SET resultado = ?, tarde = 1 WHERE id = ? AND resultado IS NULL",
                         (texto, tid))
            return "tarde"
        return "no_entregado"


def vencer(conn: sqlite3.Connection, tid: int, momento: datetime) -> str:
    """El VPS deja de esperar: 'cancelado' (nunca se entregó), 'caducado' (se entregó: incierto) o 'hecho' (el
    resultado llegó justo a tiempo: vale)."""
    with db.junto(conn, inmediata=True):
        if conn.execute("UPDATE trabajos_perfil SET estado = 'cancelado', terminado_en = ? "
                        "WHERE id = ? AND estado = 'pendiente'", (iso(momento), tid)).rowcount:
            return "cancelado"
        if conn.execute("UPDATE trabajos_perfil SET estado = 'caducado', terminado_en = ? "
                        "WHERE id = ? AND estado = 'entregado'", (iso(momento), tid)).rowcount:
            return "caducado"
        t = leer(conn, tid)
    return t["estado"] if t else "cancelado"


def recuperar_al_arrancar(conn: sqlite3.Connection, momento: datetime) -> tuple[int, int]:
    """Regla 7: lo que quedó a medias de un proceso anterior. (cancelados, caducados). Las marcas de los
    comentarios no se tocan: un corte puede costar un DM, nunca duplicarlo."""
    with db.junto(conn, inmediata=True):
        cancelados = conn.execute("UPDATE trabajos_perfil SET estado = 'cancelado', terminado_en = ? "
                                  "WHERE estado = 'pendiente'", (iso(momento),)).rowcount
        caducados = conn.execute("UPDATE trabajos_perfil SET estado = 'caducado', terminado_en = ? "
                                 "WHERE estado = 'entregado'", (iso(momento),)).rowcount
    return cancelados, caducados


def hay_en_curso(conn: sqlite3.Connection, tipo: str) -> bool:
    return conn.execute("SELECT 1 FROM trabajos_perfil WHERE tipo = ? AND estado IN ('pendiente', 'entregado') "
                        "LIMIT 1", (tipo,)).fetchone() is not None


def contar_desde(conn: sqlite3.Connection, tipos: tuple[str, ...], desde: datetime) -> int:
    return conn.execute(f"SELECT COUNT(*) FROM trabajos_perfil WHERE tipo IN ({','.join('?' * len(tipos))}) "
                        "AND creado_en > ?", (*tipos, iso(desde))).fetchone()[0]


ERRORES = frozenset({"antes_de_enviar", "tras_enviar", "cerrado", "chat_sin_confirmar", "no_disponible",
                     "no_empezado", "ya_empezado", "parada", "sin_caja", "otra_publicacion"})
# sin_caja: Plan 2.0 (D7), contracts/agente-vps.md; otra_publicacion: CONTRATOS §45
# `detalle` de un «cerrado» que salió DESPUÉS de pulsar Intro (CONTRATOS §29): a esa persona ya se le escribió.
CERRADO_TRAS_PULSAR = "tras_pulsar"
CLASES_PARADA = frozenset({"sesion_cerrada", "verificacion", "captcha", "demasiado_rapido", "restringido",
                           "suspendida", "contenido", "desconocido",
                           "limite_solicitudes"})  # 18 dic: solo frena los DM 24 h (procesar)
MAX_DETALLE = 500


def validar_resultado(resultado) -> dict | None:
    """El resultado del agente, limpio, o None si no tiene la forma de §2.7 regla 8 (dato no fiable)."""
    if not isinstance(resultado, dict):
        return None
    if resultado.get("ok") is True and "error" not in resultado:
        return resultado
    error = resultado.get("error")
    if error not in ERRORES:
        return None
    limpio: dict = {"error": error}
    detalle = resultado.get("detalle")
    if isinstance(detalle, str) and detalle:
        limpio["detalle"] = detalle[:MAX_DETALLE]
    if error == "parada":
        clase = resultado.get("clase")
        limpio["clase"] = clase if clase in CLASES_PARADA else "desconocido"
        # Sin un `sin_enviar` claro, se supone que quizá se envió (lo más prudente).
        limpio["sin_enviar"] = resultado.get("sin_enviar") is True
    return limpio


# ---------------------------------------------------------------- encargos del panel (fase P5)

# Lo que Dueño o Soporte piden desde «Computadora del perfil». Nadie espera su resultado (no pasan por
# `PerfilRemoto`): los vencidos se cierran aquí, al encargar otro o al mirar la página.
PANEL = ("abrir_sesion", "cerrar_sesion", "actualizar")


def cerrar_vencidos(conn: sqlite3.Connection, tipos: tuple[str, ...], momento: datetime) -> None:
    """Encargos del panel que pasaron su plazo: `pendiente → cancelado` (no llegó) y `entregado → caducado`."""
    marcas = ",".join("?" * len(tipos))
    with db.junto(conn, inmediata=True):
        conn.execute(f"UPDATE trabajos_perfil SET estado = 'cancelado', terminado_en = ? WHERE tipo IN ({marcas}) "
                     "AND estado = 'pendiente' AND vence_en < ?", (iso(momento), *tipos, iso(momento)))
        conn.execute(f"UPDATE trabajos_perfil SET estado = 'caducado', terminado_en = ? WHERE tipo IN ({marcas}) "
                     "AND estado = 'entregado' AND vence_en < ?", (iso(momento), *tipos, iso(momento)))


def encargar_del_panel(conn: sqlite3.Connection, tipo: str, datos: dict, momento: datetime,
                       plazo: timedelta = PLAZO_LECTURA) -> int | None:
    """Encarga un trabajo de control pedido desde el panel. None si ya hay uno de ese tipo en curso: pulsar dos veces
    el botón no encarga dos. La comprobación y el alta van en la misma transacción."""
    if tipo not in PANEL:
        raise ValueError(f"Este trabajo no se encarga desde el panel: {tipo!r}")
    cerrar_vencidos(conn, (tipo,), momento)
    with db.junto(conn, inmediata=True):
        if conn.execute("SELECT 1 FROM trabajos_perfil WHERE tipo = ? AND estado IN ('pendiente', 'entregado') "
                        "LIMIT 1", (tipo,)).fetchone():
            return None
        cur = conn.execute(
            "INSERT INTO trabajos_perfil (tipo, datos, comentario_id, estado, creado_en, vence_en) "
            "VALUES (?, ?, NULL, 'pendiente', ?, ?)", (tipo, _json(datos), iso(momento), iso(momento + plazo)))
    return cur.lastrowid


def ultimos_del_panel(conn: sqlite3.Connection) -> dict[str, dict]:
    """El último encargo de cada tipo del panel: {tipo: {id, estado, creado_en, terminado_en, resultado}}."""
    salida: dict[str, dict] = {}
    for tipo in PANEL:
        t = conn.execute("SELECT * FROM trabajos_perfil WHERE tipo = ? ORDER BY id DESC LIMIT 1", (tipo,)).fetchone()
        if t is None:
            continue
        try:
            resultado = json.loads(t["resultado"]) if t["resultado"] else None
        except ValueError:
            resultado = None
        salida[tipo] = {"id": t["id"], "estado": t["estado"], "creado_en": t["creado_en"],
                        "terminado_en": t["terminado_en"], "resultado": resultado if isinstance(resultado, dict) else None}
    return salida
