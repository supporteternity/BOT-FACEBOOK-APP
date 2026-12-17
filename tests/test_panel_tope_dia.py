"""Máximo de mensajes al día en Inicio, como en el bot de TikTok (CONTRATOS §14, decisión del usuario 7 dic).
Tarjeta en Inicio de cada canal con el resumen y los botones; Guardar de verdad (POST /tope), con «Entiendo el
riesgo» para las opciones en rojo, solo Dueño y Soporte, y en el canal del botón (nunca el otro)."""

import pytest
from test_panel_perfil import dueno, equipo, perfil  # noqa: F401 — fixtures

from bot import config

PERFIL_OPCIONES = (100, 200, 300, 500, 750, 1000)
PAGINA_OPCIONES = (250, 500, 1000, 1300, 1500)


def test_opciones_del_contrato():
    assert config.TOPES_DIA["perfil_tope_diario_dm"] == (PERFIL_OPCIONES, 500)
    assert config.TOPES_DIA["tope_diario_dm"] == (PAGINA_OPCIONES, 1000)
    assert config.OPCIONES["perfil_tope_diario_dm"] == PERFIL_OPCIONES


def test_inicio_del_perfil_enseña_la_tarjeta_con_todos_los_botones(dueno):  # noqa: F811
    html = perfil(dueno).get("/").text
    assert 'id="tope-dia"' in html and "Velocidad de respuesta" in html
    for v in PERFIL_OPCIONES:
        assert f'name="tope" value="{v}"' in html
    assert 'name="tope" value="1000" checked' in html  # Plan 2.0 (P2): tope de fábrica 1000
    assert html.count("velocidad-riesgo") == 4 and 'name="entiendo_riesgo"' in html  # 750, 1000, 40 s y extra 500 (60 s ya no)
    assert 'name="vista" value="perfil"' in html and "Escribe de media" in html


def test_inicio_de_la_pagina_enseña_sus_botones(dueno):  # noqa: F811
    html = dueno.get("/").text
    for v in PAGINA_OPCIONES:
        assert f'name="tope" value="{v}"' in html
    assert 'name="tope" value="1000" checked' in html and 'name="vista" value="pagina"' in html


def test_el_equipo_ve_el_resumen_pero_no_los_botones(equipo):  # noqa: F811
    html = equipo.get("/").text
    assert 'id="tope-dia"' in html and 'name="tope"' not in html
    assert equipo.post("/tope", data={"vista": "pagina", "tope": "500"}, follow_redirects=False).status_code in (303, 403)


@pytest.mark.parametrize("valor", [100, 200, 300])
def test_perfil_baja_el_tope_sin_casilla_y_no_toca_la_pagina(dueno, conn, valor):  # noqa: F811
    r = dueno.post("/tope", data={"vista": "perfil", "tope": str(valor)}, follow_redirects=False)
    assert r.status_code == 303 and "tope=ok" in r.headers["location"]
    assert config.leer(conn, "perfil_tope_diario_dm") == valor
    assert config.leer(conn, "tope_diario_dm") == 1000
    html = perfil(dueno).get(r.headers["location"]).text
    assert "Guardado" in html and f'name="tope" value="{valor}" checked' in html


@pytest.mark.parametrize("vista, clave, valor, antes", [("perfil", "perfil_tope_diario_dm", 750, 500),
                                                       ("perfil", "perfil_tope_diario_dm", 1000, 500),
                                                       ("pagina", "tope_diario_dm", 1300, 1000),
                                                       ("pagina", "tope_diario_dm", 1500, 1000)])
def test_rojo_sin_entiendo_el_riesgo_no_se_guarda(dueno, conn, vista, clave, valor, antes):  # noqa: F811
    config.guardar(conn, clave, antes)
    r = dueno.post("/tope", data={"vista": vista, "tope": str(valor)}, follow_redirects=False)
    assert "tope=riesgo" in r.headers["location"] and config.leer(conn, clave) == antes
    html = dueno.get(r.headers["location"]).text
    assert "Entiendo el riesgo" in html and "No se guardó" in html
    r = dueno.post("/tope", data={"vista": vista, "tope": str(valor), "entiendo_riesgo": "1"}, follow_redirects=False)
    assert "tope=ok" in r.headers["location"] and config.leer(conn, clave) == valor
    # Ya elegida: volver a guardarla no pide otra vez la casilla.
    r = dueno.post("/tope", data={"vista": vista, "tope": str(valor)}, follow_redirects=False)
    assert "tope=ok" in r.headers["location"]


@pytest.mark.parametrize("vista, valor", [("perfil", "600"), ("perfil", "1300"), ("pagina", "100"), ("pagina", "x"),
                                          ("perfil", "")])
def test_valores_que_no_son_botones_no_valen(dueno, conn, vista, valor):  # noqa: F811
    r = dueno.post("/tope", data={"vista": vista, "tope": valor, "entiendo_riesgo": "1"}, follow_redirects=False)
    assert "tope=no_vale" in r.headers["location"]
    assert config.leer(conn, "perfil_tope_diario_dm") == 1000 and config.leer(conn, "tope_diario_dm") == 1000


def test_el_cambio_queda_en_administracion(dueno, conn):  # noqa: F811
    dueno.post("/tope", data={"vista": "perfil", "tope": "300"})
    fila = conn.execute("SELECT accion AS que, cambios FROM auditoria ORDER BY id DESC LIMIT 1").fetchone()
    assert "máximo de mensajes al día" in fila["que"].lower()
    assert "1000" in (fila["cambios"] or "") and "300" in (fila["cambios"] or "")


def test_ajustes_del_perfil_acepta_las_opciones_nuevas(dueno, conn):  # noqa: F811
    html = perfil(dueno).get("/ajustes").text
    for v in PERFIL_OPCIONES:
        assert f'name="perfil_tope_diario_dm" value="{v}"' in html
    r = dueno.post("/ajustes/perfil", data={"perfil_tope_diario_dm": "200"})
    assert r.status_code == 200 and config.leer(conn, "perfil_tope_diario_dm") == 200


def test_ajustes_de_la_pagina_enseña_las_opciones_nuevas(dueno):  # noqa: F811
    html = dueno.get("/ajustes").text
    for v in PAGINA_OPCIONES:
        assert f'name="tope_diario_dm" value="{v}"' in html
