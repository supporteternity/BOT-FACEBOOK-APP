"""Plan 2.0, tarea 6 (D2, P2, P3): pública → 5 s → DM → 45-75 s → siguiente. «Cada cuánto escribe» = 60 s ±15 s y
tope de fábrica de 1000 DM al día."""

import random
from datetime import UTC, datetime

from agente_falso import comentario
from test_bucle_perfil import INICIO, POST, activar_post, cerebro, correos, correr, vps  # noqa: F401 (fixtures)

from bot import config
from bot.perfil.ritmo import pausa
from bot.ritmo import _fecha

AHORA = datetime(2026, 12, 17, 18, 0, tzinfo=UTC)


def test_pausa_entre_comentarios_45_a_75(conn):
    ps = [pausa(conn, AHORA, random.Random(i)).total_seconds() for i in range(200)]
    assert min(ps) >= 45 and max(ps) <= 75


def test_tope_de_fabrica_1000():
    assert config.DEFAULTS["perfil_tope_diario_dm"] == 1000


def test_cada_cuanto_escribe_de_fabrica_60_y_sin_rojo():
    opciones, _, rojas = config.CADAS["perfil_cada_dm"]
    assert config.DEFAULTS["perfil_cada_dm"] == 60 and 60 in opciones and 60 not in rojas


def test_pausa_sigue_el_ajuste_con_15_s_de_azar(conn):
    config.guardar(conn, "perfil_cada_dm", 150)
    ps = [pausa(conn, AHORA, random.Random(i)).total_seconds() for i in range(200)]
    assert min(ps) >= 135 and max(ps) <= 165


def test_perfil_publica_5_s_dm_y_45_75_s_al_siguiente(conn, vps):
    """En el perfil, tras la pública el DM va a los ~5 s (no tras la pausa entera); tras el DM, 45-75 s."""
    _, agente, reloj = vps
    activar_post(conn)
    agente.posts[POST] = [comentario(str(i), str(700 + i), INICIO) for i in (1, 2)]
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 6 * 60)
    filas = conn.execute("SELECT id, publica_en, dm_en FROM comentarios ORDER BY id").fetchall()
    assert len(filas) == 2 and all(f["publica_en"] and f["dm_en"] for f in filas)
    (p1, d1), (p2, _) = [(_fecha(f["publica_en"]), _fecha(f["dm_en"])) for f in filas]
    assert 5 <= (d1 - p1).total_seconds() <= 15  # 5 s + lo que tarda el trabajo del DM en el agente falso
    assert 45 <= (p2 - d1).total_seconds() <= 75 + 15


def test_varias_publicas_esperando_su_dm_salen_espaciados(conn, vps):
    """Revisión de la fase 2: con varias respuestas públicas ya hechas esperando su DM (p. ej. «Reintentar» del panel
    sobre varios fallidos), tras cada DM se espera la pausa entera (45-75 s), no los 5 s de después de una pública."""
    from canal_falso import meter_perfil
    _, agente, reloj = vps
    activar_post(conn)
    cids = [meter_perfil(conn, n, persona=str(800 + n), post=f"perfil:{POST}", estado="publica_enviada") for n in (1, 2, 3)]
    with conn:
        conn.execute(f"UPDATE comentarios SET publica_en = ? WHERE id IN ({','.join('?' * len(cids))})",
                     (INICIO, *cids))
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 5 * 60)
    dms = sorted(_fecha(f[0]) for f in conn.execute("SELECT dm_en FROM comentarios WHERE dm_en IS NOT NULL"))
    assert len(dms) == 3
    assert all((b - a).total_seconds() >= 45 for a, b in zip(dms, dms[1:]))


def _accion(conn, tipo, cid):
    with conn:
        conn.execute("INSERT INTO acciones (tipo, comentario_id, post_id, resultado, hecho_en, plataforma) "
                     "VALUES (?, ?, ?, 'ok', ?, 'facebook_perfil')", (tipo, cid, f"perfil:{POST}", INICIO))


def test_dm_pendiente_mira_solo_el_comentario_de_la_ultima_publica(conn, vps):
    """Revisión de la tarea 14: `_dm_pendiente` miraba si había ALGUNA fila en `publica_enviada`. Ahora solo cuenta
    el comentario de la última acción, si fue su respuesta pública y su DM toca ya (en los 5 s)."""
    from datetime import timedelta

    from canal_falso import meter_perfil

    from bot.ritmo import iso
    _, agente, reloj = vps
    c = cerebro(conn, agente, reloj)
    viejo = meter_perfil(conn, 1, persona="801", post=f"perfil:{POST}", estado="publica_enviada")  # «Reintentar»
    nuevo = meter_perfil(conn, 2, persona="802", post=f"perfil:{POST}")
    assert c._dm_pendiente() is False  # sin acciones: aunque haya una pública esperando su DM

    _accion(conn, "dm", viejo)
    assert c._dm_pendiente() is False  # lo último fue un DM

    _accion(conn, "respuesta", nuevo)  # su pública falló y volvió a `pendiente` (p. ej. otra_publicacion)
    assert c._dm_pendiente() is False  # antes: True por la fila vieja → la siguiente pública a los 5 s

    with conn:
        conn.execute("UPDATE comentarios SET estado = 'publica_enviada', listo_desde = ? WHERE id = ?",
                     (iso(reloj() + timedelta(seconds=5)), nuevo))
    assert c._dm_pendiente() is True  # salió su pública y su DM va a los 5 s

    with conn:
        conn.execute("UPDATE comentarios SET listo_desde = ? WHERE id = ?", (iso(reloj() + timedelta(hours=1)), nuevo))
    assert c._dm_pendiente() is False  # su DM no toca hasta dentro de 1 h: no se esperan 5 s


def test_publica_que_no_queda_esperando_dm_no_adelanta_la_siguiente(conn, vps):
    """Con otra pública vieja esperando su DM más tarde, una pública que sale y no deja su DM a los 5 s lleva la
    pausa entera (45-75 s), no los 5 s."""
    from datetime import timedelta

    from canal_falso import meter_perfil

    from bot.ritmo import iso
    _, agente, reloj = vps
    c = cerebro(conn, agente, reloj)
    viejo = meter_perfil(conn, 1, persona="801", post=f"perfil:{POST}", estado="publica_enviada")
    nuevo = meter_perfil(conn, 2, persona="802", post=f"perfil:{POST}")
    with conn:
        conn.execute("UPDATE comentarios SET listo_desde = ? WHERE id = ?", (iso(reloj() + timedelta(hours=1)), viejo))
    antes = c.remoto().salidas
    c.remoto().salidas += 1  # algo pudo salir en Facebook
    _accion(conn, "respuesta", nuevo)  # y el comentario sigue `pendiente`
    c._tras_acciones(antes)
    assert (c.proximo_paso - reloj()).total_seconds() >= 45
