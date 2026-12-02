"""Revisión adversaria del modo desborde (1 dic). Cada test reproduce un defecto real que encontró la revisión
independiente; ya están corregidos y estos tests evitan que vuelvan. Con el Graph falso: nada sale a internet."""

import random
from datetime import timedelta
from itertools import pairwise

import pytest
from conftest import AHORA, meter_comentario
from graph_falso import GraphFalso, error

from bot import alertas, config, freno, procesar, textos
from bot.ritmo import iso


@pytest.fixture
def base(conn, monkeypatch):
    monkeypatch.setattr(alertas, "_enviar", lambda asunto, cuerpo, dest, adjunto=None: True)
    textos.sembrar(conn)
    config.guardar(conn, "modo_prueba", False)
    return conn


@pytest.fixture
def falso():
    return GraphFalso()


def rng():
    return random.Random(1)


def fila(conn, cid):
    return conn.execute("SELECT * FROM comentarios WHERE id = ?", (cid,)).fetchone()


def tope_lleno(conn, n=1):
    config.guardar(conn, "tope_diario_dm", n)
    with conn:
        for i in range(n):
            conn.execute("INSERT INTO acciones (tipo, resultado, hecho_en) VALUES ('dm', 'ok', ?)",
                         (iso(AHORA - timedelta(hours=1, minutes=i)),))


def en_limite(conn, detalle="comentario x: pausa 1 h"):
    freno.Freno(conn).poner("limite_meta", AHORA - timedelta(minutes=5), "Meta pidió esperar", "meta_limite", detalle,
                            AHORA + timedelta(hours=1))


def mensaje(conn, psid, texto, hace):
    with conn:
        conn.execute("INSERT INTO mensajes (user_id, de, texto, creado_en, mid) VALUES (?, 'persona', ?, ?, ?)",
                     (psid, texto, iso(AHORA - hace), f"m-{psid}-{texto}-{hace}"))


def desborde_ya_hecho(conn, cid, nombre, user_id, hace_min):
    """Un comentario de esa persona que ya recibió el desborde en la publicación."""
    meter_comentario(conn, cid, nombre, user_id=user_id, hace_min=hace_min, estado="completado_desborde")


# ---------------------------------------------------------------- 1. bloqueo en cabeza con el tope lleno


# Defecto de la revisión independiente (corregido): …corta el lote; los de detrás nunca reciben su desborde
def test_tope_lleno_un_comentario_no_apto_en_cabeza_bloquea_el_desborde_de_los_demas(base, falso):
    tope_lleno(base)
    desborde_ya_hecho(base, "ana-1", "Ana", "fb-ana", hace_min=60)
    meter_comentario(base, "ana-2", "Ana", user_id="fb-ana", hace_min=30)  # 2.º comentario: espera al DM (contrato)
    meter_comentario(base, "luis-1", "Luis", user_id="fb-luis", hace_min=20)  # nuevo: debería ir por desborde
    for _ in range(3):  # varias vueltas: nunca le llega
        procesar.procesar_lote(base, falso.graph(), AHORA, rng())
    assert fila(base, "ana-2")["estado"] == "pendiente"
    assert fila(base, "luis-1")["estado"] == "completado_desborde"


# ---------------------------------------------------------------- 2. inanición del lote solo_desborde


# Defecto de la revisión independiente (corregido): …primeras no son aptas (devuelven 'espera'), las nuevas nunca se ven
def test_solo_desborde_diez_no_aptos_en_cabeza_dejan_sin_desborde_al_resto(base, falso):
    en_limite(base)
    desborde_ya_hecho(base, "ana-0", "Ana", "fb-ana", hace_min=120)
    for i in range(10):  # Ana insiste: «info», «info?», «???»… (habitual en un post viral)
        meter_comentario(base, f"ana-{i + 1}", "Ana", user_id="fb-ana", hace_min=100 - i)
    meter_comentario(base, "luis-1", "Luis", user_id="fb-luis", hace_min=5)
    for _ in range(3):
        procesar.procesar_lote(base, falso.graph(), AHORA, rng(), solo_desborde=True)
    assert fila(base, "luis-1")["estado"] == "completado_desborde"


# ---------------------------------------------------------------- 3. un desborde sin hueco bloquea los DM normales


# Defecto de la revisión independiente (corregido): …desborde gastado) devuelve sin_cupo y corta el lote: nadie recibe su DM
def test_desborde_sin_hueco_en_cabeza_bloquea_los_dm_de_todos(base, falso):
    config.guardar(base, "tope_diario_desborde", 1)
    with base:  # el tope del desborde ya se gastó hoy
        base.execute("INSERT INTO acciones (tipo, resultado, hecho_en) VALUES ('respuesta_desborde', 'ok', ?)",
                     (iso(AHORA - timedelta(hours=2)),))
    # Quedó en el desborde tras un 613 (vuelve a 'reintentar' con pendiente_desborde) y ya pasó su espera.
    meter_comentario(base, "x", "Xavi", user_id="fb-x", hace_min=90, estado="reintentar")
    with base:
        base.execute("UPDATE comentarios SET motivo = 'pendiente_desborde' WHERE id = 'x'")
    meter_comentario(base, "c1", "Ana", user_id="fb-ana", hace_min=10)  # bot activo, cupo de DM de sobra
    procesar.procesar_lote(base, falso.graph(), AHORA, rng())
    assert fila(base, "x")["estado"] == "reintentar"  # su desborde espera: bien
    assert fila(base, "c1")["estado"] == "completado" and len(falso.de("dm")) == 1  # pero Ana debería tener su DM


# ---------------------------------------------------------------- 4. límite de Meta + Meta caída


# Defecto de la revisión independiente (corregido): …cortacircuitos: con Meta caída sigue publicando desbordes cada 20 s
def test_en_limite_con_meta_caida_el_desborde_no_para(base, falso):
    en_limite(base)  # límite provocado por un DM, pausa de 1 h
    for i in range(12):
        meter_comentario(base, f"c{i}", f"Persona{i}", user_id=f"fb-{i}", hace_min=60 - i)
    falso.poner("respuesta", error(None, None, 500))  # Meta caída: todas las respuestas dan 5xx
    t = AHORA
    for _ in range(12):  # 4 min, una vuelta cada 21 s
        procesar.procesar_lote(base, falso.graph(), t, rng(), solo_desborde=True)
        t += timedelta(seconds=21)
    # CONTRATOS §12: la Página ya no pausa 30 min, pero tras un fallo del desborde espera 1 min (no cada 20 s).
    momentos = [r[0] for r in base.execute("SELECT hecho_en FROM acciones WHERE tipo = 'respuesta_desborde' "
                                           "ORDER BY id")]
    assert 2 <= len(momentos) <= 4
    assert all(procesar._fecha(b) - procesar._fecha(a) >= timedelta(minutes=1) for a, b in pairwise(momentos))


# ---------------------------------------------------------------- 5. información a quien ya atiende una persona


# Defecto de la revisión independiente (corregido): …número (o el equipo la toma) mientras la info espera, se le manda igual
def test_info_pendiente_y_luego_da_su_numero_no_recibe_la_informacion(base, falso):
    en_limite(base)  # la información espera a que vuelva el bot
    mensaje(base, "psid-1", "ACADEMIA", hace=timedelta(minutes=10))
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert base.execute("SELECT resultado FROM contactos WHERE user_id = 'psid-1'").fetchone()[0] == "info_pendiente"
    mensaje(base, "psid-1", "mi número es 801 555 1234", hace=timedelta(minutes=5))
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    k = base.execute("SELECT humano, resultado FROM contactos WHERE user_id = 'psid-1'").fetchone()
    assert k["humano"] == 1  # ya es del equipo
    freno.Freno(base).reanudar_manual(AHORA)
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    con_enlace = [ll for ll in falso.de("mensaje") if "utm_" in ll["cuerpo"]["message"]["text"]]
    assert con_enlace == []  # contrato: «No se manda … a quien atiende una persona (humano)»
