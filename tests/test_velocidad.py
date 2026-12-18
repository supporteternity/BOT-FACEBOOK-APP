"""«Velocidad de respuesta» en Inicio de los dos canales (CONTRATOS §14). Cristian, 18 dic: la espera entre
comentarios ya no se elige («Cada cuánto escribe» quitado): 30-60 s al azar en el código, igual en perfil y Página.
Lo que se elige sigue siendo el máximo al día."""

from datetime import timedelta

import pytest
from conftest import AHORA, meter_comentario
from graph_falso import GraphFalso
from test_panel_perfil import dueno, equipo, perfil  # noqa: F401 — fixtures
from test_procesar import base, correos, rng  # noqa: F401 — fixtures

from bot import config, procesar
from bot.ritmo import iso


def test_sin_ajuste_cada_cuanto_escribe():
    assert not hasattr(config, "CADAS") and not hasattr(config, "EXTRAS")
    assert "perfil_cada_dm" not in config.DEFAULTS and "cada_dm" not in config.DEFAULTS


# ---------------------------------------------------------------- panel


@pytest.mark.parametrize("vista", ["perfil", "pagina"])
def test_inicio_enseña_la_espera_al_azar_y_solo_el_maximo(dueno, vista):  # noqa: F811
    html = (perfil(dueno) if vista == "perfil" else dueno).get("/").text
    assert "Velocidad de respuesta" in html and "30-60 s" in html and "Máximo de mensajes al día" in html
    assert "Cada cuánto escribe" not in html and 'name="cada"' not in html and 'name="tope"' in html


def test_el_equipo_no_ve_los_botones(equipo):  # noqa: F811
    html = equipo.get("/").text
    assert "Velocidad de respuesta" in html and 'name="tope"' not in html


def test_guarda_el_maximo_en_su_canal(dueno, conn):  # noqa: F811
    r = dueno.post("/tope", data={"vista": "perfil", "tope": "500"}, follow_redirects=False)
    assert "tope=ok" in r.headers["location"]
    assert config.leer(conn, "perfil_tope_diario_dm") == 500 and config.leer(conn, "tope_diario_dm") == 1000


def test_un_cada_viejo_en_el_formulario_se_ignora(dueno, conn):  # noqa: F811
    r = dueno.post("/tope", data={"vista": "perfil", "tope": "300", "cada": "40"}, follow_redirects=False)
    assert "tope=ok" in r.headers["location"] and config.leer(conn, "perfil_tope_diario_dm") == 300


def test_rojo_sin_entiendo_el_riesgo_no_guarda_nada(dueno, conn):  # noqa: F811
    r = dueno.post("/tope", data={"vista": "pagina", "tope": "1300"}, follow_redirects=False)
    assert "tope=riesgo" in r.headers["location"] and config.leer(conn, "tope_diario_dm") == 1000
    r = dueno.post("/tope", data={"vista": "pagina", "tope": "1300", "entiendo_riesgo": "1"}, follow_redirects=False)
    assert "tope=ok" in r.headers["location"] and config.leer(conn, "tope_diario_dm") == 1300


@pytest.mark.parametrize("tope", ["100000", "x", ""])
def test_valores_que_no_son_botones_no_guardan_nada(dueno, conn, tope):  # noqa: F811
    r = dueno.post("/tope", data={"vista": "perfil", "tope": tope, "entiendo_riesgo": "1"}, follow_redirects=False)
    assert "tope=no_vale" in r.headers["location"] and config.leer(conn, "perfil_tope_diario_dm") == 1000


# ---------------------------------------------------------------- la Página espera 30-60 s entre comentarios


def _accion_hace(conn, tipo, segundos):
    with conn:
        conn.execute("INSERT INTO acciones (tipo, resultado, hecho_en, plataforma) VALUES (?, 'ok', ?, 'facebook')",
                     (tipo, iso(AHORA - timedelta(seconds=segundos)),))


@pytest.mark.parametrize("tipo", ["dm", "respuesta"])
def test_pagina_espera_su_turno_en_la_cola(base, tipo):  # noqa: F811
    _accion_hace(base, tipo, 20)  # el comentario anterior acabó hace 20 s (con su DM o con su pública)
    meter_comentario(base, "c1", "Ana")
    falso = GraphFalso()
    assert procesar.procesar_lote(base, falso.graph(), AHORA, rng()) == 0
    assert base.execute("SELECT estado FROM comentarios WHERE id = 'c1'").fetchone()[0] == "pendiente"
    # como mucho 60 s después de la acción anterior, ya le toca
    procesar.procesar_lote(base, falso.graph(), AHORA + timedelta(seconds=41), rng())  # su DM queda esperando
    assert base.execute("SELECT estado FROM comentarios WHERE id = 'c1'").fetchone()[0] == "publica_enviada"


def test_pagina_dos_comentarios_seguidos_solo_empieza_uno(base):  # noqa: F811
    meter_comentario(base, "c1", "Ana")
    meter_comentario(base, "c2", "Beto")
    falso = GraphFalso()
    procesar.procesar_lote(base, falso.graph(), AHORA, rng())
    estados = dict(base.execute("SELECT id, estado FROM comentarios").fetchall())
    assert estados == {"c1": "publica_enviada", "c2": "pendiente"}
