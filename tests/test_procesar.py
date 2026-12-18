"""Flujo de un comentario (CONTRATOS §2 y §5; portado de la lógica de hushreply src/handle.ts y
test/autoreply.test.ts) con el Graph falso: nada sale a internet."""

import random
import sqlite3
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from conftest import AHORA, PAGINA, meter_comentario
from graph_falso import OK, OK_DM, GraphFalso, error

from bot import alertas, config, db, freno, procesar, textos, webhook
from bot.ritmo import iso

POST, OTRO_POST = f"{PAGINA}_1", f"{PAGINA}_2"


@pytest.fixture
def correos(monkeypatch):
    enviados = []
    monkeypatch.setattr(alertas, "_enviar",
                        lambda asunto, cuerpo, dest, adjunto=None: enviados.append((asunto, cuerpo)) or True)
    return enviados


@pytest.fixture
def base(conn, correos):
    textos.sembrar(conn)
    config.guardar(conn, "modo_prueba", False)
    config.guardar(conn, "emails_alerta", ["dueno@salvaje.com"])
    return conn


@pytest.fixture
def falso():
    return GraphFalso()


def rng():
    return random.Random(1)


def fila(conn, cid):
    return conn.execute("SELECT * FROM comentarios WHERE id = ?", (cid,)).fetchone()


def modo(conn):
    return conn.execute("SELECT modo FROM estado_bot").fetchone()[0]


def eventos(conn, tipo):
    return conn.execute("SELECT COUNT(*) FROM eventos WHERE tipo = ?", (tipo,)).fetchone()[0]


def acciones(conn):
    return [tuple(f) for f in conn.execute("SELECT tipo, comentario_id, resultado FROM acciones ORDER BY id")]


def procesar_uno(conn, falso, cid, ahora=AHORA):
    return procesar.procesar_comentario(conn, falso.graph(), cid, ahora, rng())


# ---------------------------------------------------------------- camino feliz



def test_sin_me_gusta_no_hay_like(base, falso):
    meter_comentario(base, "c1", "Ana")
    procesar_uno(base, falso, "c1")
    assert falso.de("like") == []


# ---------------------------------------------------------------- el DM no se puede entregar


# ---------------------------------------------------------------- permisos, token y límite



# ---------------------------------------------------------------- errores temporales



# ---------------------------------------------------------------- la respuesta pública falla



# ---------------------------------------------------------------- el proceso muere



# ---------------------------------------------------------------- reintentar desde el panel



def test_reintentar_solo_vale_para_fallido(base):
    meter_comentario(base, "c1", "Ana", estado="completado")
    assert procesar.reintentar(base, "c1", AHORA) is False
    assert procesar.reintentar(base, "no-existe", AHORA) is False
    assert fila(base, "c1")["estado"] == "completado"


def test_reintentar_no_duplica_el_dm_de_la_misma_persona(base):
    meter_comentario(base, "c1", "Ana", estado="completado")
    meter_comentario(base, "c2", "Ana")
    with base:
        base.execute("UPDATE comentarios SET estado = 'fallido', dm_en = ? WHERE id = 'c2'", (iso(AHORA),))
    assert procesar.reintentar(base, "c2", AHORA) is False


# ---------------------------------------------------------------- reglas



def test_ya_atendido_cuenta_aunque_la_publica_fallara(base, falso):
    meter_comentario(base, "c1", "Ana", estado="fallido")
    with base:
        base.execute("UPDATE comentarios SET dm_en = ? WHERE id = 'c1'", (iso(AHORA),))
    meter_comentario(base, "c2", "Ana")
    assert procesar_uno(base, falso, "c2") == "saltado" and falso.llamadas == []


@pytest.mark.parametrize(("preparar", "motivo"), [
    (lambda c: meter_comentario(c, "c1", "SALVAJE", user_id=PAGINA), "propio"),
    (lambda c: (meter_comentario(c, "c1", "Ana"), c.execute("UPDATE comentarios SET es_respuesta = 1"),
                c.commit()), "respuesta_a_comentario"),
    (lambda c: (meter_comentario(c, "c1", "Ana"), c.execute("UPDATE publicaciones SET activa = 0"), c.commit()),
     "publicacion_inactiva"),
    (lambda c: meter_comentario(c, "c1", "Ana", hace_min=7 * 24 * 60 + 1), "caducado"),
])
def test_reglas_que_saltan_sin_llamar_a_meta(base, falso, preparar, motivo):
    preparar(base)
    assert procesar_uno(base, falso, "c1") == "saltado"
    assert fila(base, "c1")["motivo"] == motivo and falso.llamadas == []



# ---------------------------------------------------------------- modo de prueba



# ---------------------------------------------------------------- tope diario y caducados



def test_tope_cero_no_manda_nada(base, falso):
    config.guardar(base, "tope_diario_dm", 0)
    meter_comentario(base, "c1", "Ana")
    assert procesar.procesar_lote(base, falso.graph(), AHORA, rng()) == 0
    assert falso.llamadas == [] and fila(base, "c1")["estado"] == "pendiente"


# ---------------------------------------------------------------- textos


def test_sin_textos_el_comentario_espera(base, falso):
    with base:
        base.execute("UPDATE textos SET activo = 0 WHERE tipo = 'dm'")
    meter_comentario(base, "c1", "Ana")
    assert procesar_uno(base, falso, "c1") == "pendiente"
    assert falso.llamadas == [] and fila(base, "c1")["listo_desde"] and eventos(base, "error") == 1



# ---------------------------------------------------------------- lote y cortacircuitos



def test_un_exito_pone_el_contador_a_cero(base, falso):
    for i in range(8):
        meter_comentario(base, f"c{i}", f"Persona{i}", hace_min=30 - i)
    falso.poner("dm", *([error(None, None, 503)] * 4 + [OK_DM] + [error(None, None, 503)] * 3))
    procesar.procesar_lote(base, falso.graph(), AHORA, rng())
    assert eventos(base, "meta_caida") == 0



def test_parado_o_en_pausa_no_procesa(base, falso):
    meter_comentario(base, "c1", "Ana")
    config.guardar(base, "orden_pausa", True)
    assert procesar.procesar_lote(base, falso.graph(), AHORA, rng()) == 0
    config.guardar(base, "orden_pausa", False)
    config.guardar(base, "apagado", True)
    assert procesar.procesar_lote(base, falso.graph(), AHORA, rng()) == 0
    assert falso.llamadas == []


# ---------------------------------------------------------------- nunca un segundo DM ni una pública repetida


@pytest.mark.parametrize("estado", ["reintentar", "fallido"])
def test_dm_en_el_aire_cuenta_como_ya_atendido(base, falso, estado):
    meter_comentario(base, "c1", "Ana", estado=estado, hace_min=12)
    with base:
        base.execute("UPDATE comentarios SET motivo = ?, listo_desde = ? WHERE id = 'c1'",
                     (procesar.DM_INCIERTO, iso(AHORA + timedelta(hours=1))))
    meter_comentario(base, "c2", "Ana", hace_min=11)
    assert procesar_uno(base, falso, "c2") == "saltado" and fila(base, "c2")["motivo"] == "ya_atendido"
    assert falso.llamadas == []



# Plan 2.0 (revisión de la fase 2): un 502 en la pública ya no se comprueba ni se repite; ver
# test_v2_orden.py::test_pagina_5xx_en_la_publica_no_se_repite.



def test_publica_sin_conexion_se_repite_sin_comprobar(base, falso):
    meter_comentario(base, "c1", "Ana")
    falso.poner("respuesta", httpx.ConnectError, OK)
    procesar_uno(base, falso, "c1")
    assert (fila(base, "c1")["motivo"], fila(base, "c1")["intentos"]) == (None, 0)  # sin conexión: no gasta intento
    assert procesar_uno(base, falso, "c1", AHORA + timedelta(minutes=1)) == procesar.PUBLICA_ENVIADA
    assert procesar_uno(base, falso, "c1", AHORA + timedelta(minutes=2)) == "completado"
    assert falso.de("comprobar") == []


def test_proceso_muerto_durante_la_publica_comprueba_antes(base, falso):
    meter_comentario(base, "c1", "Ana", estado="dm_enviado")
    with base:
        base.execute("UPDATE comentarios SET dm_en = ?, motivo = ?", (iso(AHORA), procesar.PUBLICA_INCIERTA))
    falso.poner("comprobar", (200, {"data": [{"from": {"id": PAGINA}}]}))
    assert procesar_uno(base, falso, "c1") == "completado" and falso.de("respuesta") == []


# ---------------------------------------------------------------- revisión independiente (30 nov)



def test_modo_de_prueba_un_desconocido_con_el_mismo_nombre_no_es_de_prueba(base, falso):
    config.guardar(base, "modo_prueba", True)
    config.guardar(base, "usuarios_prueba", ["Luis Pérez"])
    meter_comentario(base, "c1", "luis perez", user_id="desconocido-999")
    assert procesar_uno(base, falso, "c1") == "simulado" and falso.llamadas == []



def test_alternativa_pendiente_con_modo_de_prueba_no_publica(base, falso):
    meter_comentario(base, "c1", "Ana")
    with base:
        base.execute("UPDATE comentarios SET estado = 'fallido', motivo = 'pendiente_alt'")
    config.guardar(base, "modo_prueba", True)
    assert procesar.reintentar(base, "c1", AHORA)
    assert procesar_uno(base, falso, "c1") == "simulado" and falso.llamadas == []


