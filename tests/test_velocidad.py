"""«Velocidad de respuesta» completa, como en el bot de TikTok (CONTRATOS §14.1, decisión del usuario 11 dic): cada
cuánto escribe, máximo al día y extra (desborde), en Inicio de los dos canales."""

from datetime import timedelta

import pytest
from conftest import AHORA, meter_comentario
from graph_falso import GraphFalso
from test_panel_perfil import dueno, equipo, perfil  # noqa: F401 — fixtures
from test_procesar import base, correos, rng  # noqa: F401 — fixtures

from bot import config, procesar
from bot.ritmo import iso

PERFIL_CADAS = (450, 240, 150, 90, 60, 40)
PAGINA_CADAS = (0, 30, 60, 150, 240)


def test_opciones_del_contrato():
    assert config.CADAS["perfil_cada_dm"] == (PERFIL_CADAS, 150, (40,))  # Plan 2.0 (D2): 60 ya no va en rojo
    assert config.CADAS["cada_dm"] == (PAGINA_CADAS, 0, ())
    assert config.EXTRAS["perfil_tope_diario_desborde"] == ((0, 100, 300, 500), 300)
    assert config.EXTRAS["tope_diario_desborde"] == ((0, 250, 500, 1000, 1500), 1000)
    assert config.DEFAULTS["perfil_cada_dm"] == 60 and config.DEFAULTS["cada_dm"] == 0


# ---------------------------------------------------------------- panel


def test_inicio_del_perfil_enseña_las_tres_columnas(dueno):  # noqa: F811
    html = perfil(dueno).get("/").text
    assert "Velocidad de respuesta" in html
    assert "Cada cuánto escribe" in html and "Máximo de mensajes al día" in html and "Extra" in html
    for v in PERFIL_CADAS:
        assert f'name="cada" value="{v}"' in html
    for v in (0, 100, 300, 500):
        assert f'name="extra" value="{v}"' in html
    assert 'name="cada" value="60" checked' in html and 'name="extra" value="300" checked' in html
    assert "300 extra" in html


def test_inicio_de_la_pagina_enseña_sus_columnas(dueno):  # noqa: F811
    html = dueno.get("/").text
    for v in PAGINA_CADAS:
        assert f'name="cada" value="{v}"' in html
    assert 'name="cada" value="0" checked' in html and "En cuanto comentan" in html
    assert 'name="extra" value="1000" checked' in html


def test_el_equipo_no_ve_los_botones(equipo):  # noqa: F811
    html = equipo.get("/").text
    assert "Velocidad de respuesta" in html and 'name="cada"' not in html


def test_guarda_cada_y_extra_en_su_canal(dueno, conn):  # noqa: F811
    r = dueno.post("/tope", data={"vista": "perfil", "tope": "500", "cada": "240", "extra": "100"},
                   follow_redirects=False)
    assert "tope=ok" in r.headers["location"]
    assert config.leer(conn, "perfil_cada_dm") == 240 and config.leer(conn, "perfil_tope_diario_desborde") == 100
    assert config.leer(conn, "perfil_desborde") is True
    assert config.leer(conn, "cada_dm") == 0 and config.leer(conn, "tope_diario_desborde") == 1000
    html = perfil(dueno).get("/").text
    assert 'name="cada" value="240" checked' in html and 'name="extra" value="100" checked' in html


def test_extra_apagado_apaga_el_desborde_sin_tocar_su_tope(dueno, conn):  # noqa: F811
    dueno.post("/tope", data={"vista": "pagina", "tope": "1000", "extra": "0"})
    assert config.leer(conn, "desborde") is False and config.leer(conn, "tope_diario_desborde") == 1000
    assert 'name="extra" value="0" checked' in dueno.get("/").text
    dueno.post("/tope", data={"vista": "pagina", "tope": "1000", "extra": "500"})
    assert config.leer(conn, "desborde") is True and config.leer(conn, "tope_diario_desborde") == 500


@pytest.mark.parametrize("datos, clave", [({"cada": "40"}, "perfil_cada_dm"),
                                          ({"extra": "500"}, "perfil_tope_diario_desborde")])
def test_rojo_sin_entiendo_el_riesgo_no_guarda_nada(dueno, conn, datos, clave):  # noqa: F811
    antes = config.leer(conn, clave)
    r = dueno.post("/tope", data={"vista": "perfil", "tope": "300", **datos}, follow_redirects=False)
    assert "tope=riesgo" in r.headers["location"]
    assert config.leer(conn, clave) == antes and config.leer(conn, "perfil_tope_diario_dm") == 1000
    r = dueno.post("/tope", data={"vista": "perfil", "tope": "300", "entiendo_riesgo": "1", **datos},
                   follow_redirects=False)
    assert "tope=ok" in r.headers["location"] and config.leer(conn, clave) == int(next(iter(datos.values())))


@pytest.mark.parametrize("datos", [{"cada": "100"}, {"cada": "x"}, {"extra": "200"}, {"extra": "-1"}])
def test_valores_que_no_son_botones_no_guardan_nada(dueno, conn, datos):  # noqa: F811
    r = dueno.post("/tope", data={"vista": "perfil", "tope": "300", "entiendo_riesgo": "1", **datos},
                   follow_redirects=False)
    assert "tope=no_vale" in r.headers["location"]
    assert config.leer(conn, "perfil_tope_diario_dm") == 1000 and config.leer(conn, "perfil_cada_dm") == 60


def test_sin_cada_ni_extra_no_se_tocan(dueno, conn):  # noqa: F811
    config.guardar(conn, "perfil_cada_dm", 90)
    dueno.post("/tope", data={"vista": "perfil", "tope": "300"})
    assert config.leer(conn, "perfil_cada_dm") == 90 and config.leer(conn, "perfil_tope_diario_dm") == 300


# ---------------------------------------------------------------- la Página respeta «cada cuánto»


def _dm_hace(conn, segundos):
    with conn:
        conn.execute("INSERT INTO acciones (tipo, resultado, hecho_en, plataforma) VALUES ('dm', 'ok', ?, 'facebook')",
                     (iso(AHORA - timedelta(seconds=segundos)),))


def test_pagina_al_momento_por_defecto(base):  # noqa: F811
    _dm_hace(base, 1)
    meter_comentario(base, "c1", "Ana")
    assert procesar.procesar_comentario(base, GraphFalso().graph(), "c1", AHORA, rng()) == "completado"


def test_pagina_espera_su_turno_en_la_cola(base):  # noqa: F811
    config.guardar(base, "cada_dm", 60)
    _dm_hace(base, 20)
    meter_comentario(base, "c1", "Ana")
    falso = GraphFalso()
    assert procesar.procesar_lote(base, falso.graph(), AHORA, rng()) == 0
    assert not falso.de("dm")
    assert base.execute("SELECT estado FROM comentarios WHERE id = 'c1'").fetchone()[0] == "pendiente"
    assert procesar.procesar_lote(base, falso.graph(), AHORA + timedelta(seconds=41), rng()) == 1
    assert len(falso.de("dm")) == 1


def test_pagina_dos_comentarios_seguidos_solo_sale_uno(base):  # noqa: F811
    config.guardar(base, "cada_dm", 30)
    meter_comentario(base, "c1", "Ana")
    meter_comentario(base, "c2", "Beto")
    falso = GraphFalso()
    procesar.procesar_lote(base, falso.graph(), AHORA, rng())
    assert len(falso.de("dm")) == 1
    estados = dict(base.execute("SELECT id, estado FROM comentarios").fetchall())
    assert estados["c2"] == "pendiente"


def test_cada_60_ya_no_pide_entiendo_el_riesgo(dueno, conn):  # noqa: F811
    """Plan 2.0 (D2): 60 s es el ritmo de fábrica; solo 40 sigue en rojo."""
    config.guardar(conn, "perfil_cada_dm", 150)
    r = dueno.post("/tope", data={"vista": "perfil", "tope": "300", "cada": "60"}, follow_redirects=False)
    assert "tope=ok" in r.headers["location"] and config.leer(conn, "perfil_cada_dm") == 60
