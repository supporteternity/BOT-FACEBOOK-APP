from datetime import timedelta

from bot import reglas
from conftest import PAGINA, meter_comentario

POST = f"{PAGINA}_1"


def test_es_ofensivo_sin_mayusculas_ni_tildes_y_palabra_entera():
    palabras = ["imbécil", "pendejo"]
    assert reglas.es_ofensivo("Eres un IMBECIL", palabras)
    assert reglas.es_ofensivo("pendejo!!", palabras)
    assert not reglas.es_ofensivo("despendejoso no es palabra entera", palabras)
    assert not reglas.es_ofensivo("info por favor", palabras)
    assert not reglas.es_ofensivo(None, palabras)


def test_es_propio_solo_la_propia_pagina():
    assert reglas.es_propio(PAGINA, PAGINA)
    assert not reglas.es_propio("psid-ana", PAGINA)
    assert not reglas.es_propio(None, PAGINA) and not reglas.es_propio(PAGINA, None)


def test_es_equipo_por_nombre_o_id_sin_mayusculas_ni_tildes():
    equipo = ["José Pérez", "998877"]
    assert reglas.es_equipo("123", "jose perez", equipo)
    assert reglas.es_equipo("998877", "Otro Nombre", equipo)
    assert not reglas.es_equipo("555", "Ana López", equipo)
    assert not reglas.es_equipo(None, None, equipo)
    assert not reglas.es_equipo("123", "Ana", [])


def test_una_vez_por_persona_y_publicacion(conn):
    meter_comentario(conn, "c1", "ana", estado="completado")
    with conn:  # Plan 2.0 (data-model.md §3): cuenta el DM (`dm_en`), no el estado
        conn.execute("UPDATE comentarios SET dm_en = '2026-11-24T18:00:00+00:00' WHERE id = 'c1'")
    meter_comentario(conn, "c2", "ana")
    assert reglas.ya_atendido(conn, "psid-ana", POST, sin="c2")
    assert not reglas.ya_atendido(conn, "psid-ana", f"{PAGINA}_2")  # en otra publicación, otro DM
    assert not reglas.ya_atendido(conn, "psid-luis", POST)
    assert not reglas.ya_atendido(conn, None, POST)


def test_sin_dm_entregado_no_cuenta_como_atendido(conn):
    for i, estado in enumerate(("completado", "publica_enviada", "saltado", "simulado", "fallido", "pendiente")):
        meter_comentario(conn, f"c{i}", "ana", estado=estado)
    assert not reglas.ya_atendido(conn, "psid-ana", POST)  # Plan 2.0: `completado` sin DM no cuenta
    meter_comentario(conn, "c9", "ana", estado="completado")
    with conn:
        conn.execute("UPDATE comentarios SET dm_en = '2026-11-24T18:00:00+00:00' WHERE id = 'c9'")
    assert reglas.ya_atendido(conn, "psid-ana", POST)
    assert not reglas.ya_atendido(conn, "psid-ana", POST, sin="c9")  # el propio comentario no cuenta


def test_escalera_de_pausas_1_h_4_h_24_h_y_se_queda_en_24_h():
    assert [reglas.duracion_pausa(n) for n in (1, 2, 3, 4, 10)] == [
        timedelta(hours=1), timedelta(hours=4), timedelta(hours=24), timedelta(hours=24), timedelta(hours=24)]
    assert reglas.texto_duracion(reglas.duracion_pausa(2)) == "4 h"
