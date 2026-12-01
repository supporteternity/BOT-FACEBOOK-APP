"""Cliente de la Graph API (CONTRATOS §3): clasificación de errores por código y subcódigo (portado de
hushreply test/graph.test.ts), token solo en la cabecera, timeouts y respuestas raras."""

import httpx
import pytest
from conftest import PAGINA
from graph_falso import TOKEN, GraphFalso, error

from bot import config, graph
from bot.graph import ErrorRed, Graph, GraphError

CLASES = ("no_respondible", "destinatario_restringido", "token_invalido", "limite", "permisos", "temporal")


def err(code=None, subcode=None, status=400, mensaje="Meta dice que no"):
    return GraphError(mensaje, status, code, subcode)


def clases(e: GraphError) -> list[str]:
    return [c for c in CLASES if getattr(e, c)]


@pytest.mark.parametrize(("code", "subcode", "status", "clase"), [
    (10900, None, 400, "no_respondible"),
    (100, 2534025, 400, "no_respondible"),
    (100, 2534014, 400, "no_respondible"),
    (10903, None, 400, "destinatario_restringido"),
    (551, None, 400, "destinatario_restringido"),
    (None, 1893049, 400, "destinatario_restringido"),
    (10, 2018108, 400, "destinatario_restringido"),  # un 10 con este subcódigo NO es de permisos
    (200, None, 403, "permisos"),
    (200, 2534066, 403, "permisos"),
    (10904, 1893050, 400, "permisos"),
    (3, None, 400, "permisos"),
    (10, None, 400, "permisos"),
    (100, 33, 400, "permisos"),
    (613, None, 400, "limite"),
    (4, None, 400, "limite"),
    (32, None, 400, "limite"),
    (190, None, 400, "token_invalido"),
    (102, None, 400, "token_invalido"),
    (None, None, 401, "token_invalido"),
    (1, None, 400, "temporal"),
    (2, None, 400, "temporal"),
    (None, None, 500, "temporal"),
    (None, None, 503, "temporal"),
])
def test_cada_codigo_tiene_una_sola_clase(code, subcode, status, clase):
    e = err(code, subcode, status)
    assert clases(e) == [clase] and e.clase == clase


def test_codigos_que_no_encajan_no_tienen_clase():
    for e in (err(100), err(100, 999), err(100, 34), err(None, None, 400), err(12345)):
        assert clases(e) == [] and e.clase == "otro"


def test_el_orden_importa_cuando_un_error_encaja_en_dos():
    # 401 con 613: token antes que límite; 500 con 190: token antes que temporal; 503 con 10900: no_respondible.
    assert clases(err(613, None, 401)) == ["token_invalido"]
    assert clases(err(190, None, 500)) == ["token_invalido"]
    assert clases(err(10900, None, 503)) == ["no_respondible"]
    assert clases(err(10, 2018108, 500)) == ["destinatario_restringido"]
    assert clases(err(200, 1893049)) == ["destinatario_restringido"]


def test_la_clasificacion_no_depende_del_texto():
    assert err(100, 2534014, mensaje="リクエストされたユーザーが見つかりません。").no_respondible
    assert err(613, mensaje="レート制限に達しました").limite
    assert not err(100, mensaje="already replied").no_respondible


def test_detalle_y_codigo():
    assert err(100, 2534014, 400, "nope").detalle == "status=400 code=100 subcode=2534014: nope"
    assert err(None, None, 500, "nope").detalle == "status=500 code=? subcode=-: nope"
    assert err(100, 33).codigo == "100/33"
    assert err(613).codigo == "613"
    assert err(None, None, 502).codigo == "http502"
    e = err(613)
    assert isinstance(e, Exception) and e.mensaje == "Meta dice que no" and str(e) == "Meta dice que no"


# ---------------------------------------------------------------- llamadas


def test_dm_a_un_comentario_con_el_token_en_la_cabecera():
    falso = GraphFalso()
    respuesta = falso.graph().enviar_dm_comentario(f"{PAGINA}_1_9", "hola")
    ll = falso.llamadas[0]
    assert respuesta["recipient_id"] == "psid-1"
    assert ll["metodo"] == "POST" and ll["url"] == f"https://graph.facebook.com/v27.0/{PAGINA}/messages"
    assert ll["cuerpo"] == {"recipient": {"comment_id": f"{PAGINA}_1_9"}, "message": {"text": "hola"}}
    assert ll["cabeceras"]["authorization"] == f"Bearer {TOKEN}"
    assert TOKEN not in ll["url"]


def test_las_demas_llamadas():
    falso = GraphFalso()
    g = falso.graph()
    g.enviar_mensaje("psid-7", "ok")
    g.responder_comentario("123_456", "listo")
    g.me_gusta("123_456")
    falso.poner("me", (200, {"id": PAGINA, "name": "SALVAJE"}))
    assert g.comprobar_token() == {"id": PAGINA, "name": "SALVAJE"}
    g.suscribir_pagina()
    mensaje, respuesta, like, me, suscribir = falso.llamadas
    assert mensaje["cuerpo"] == {"recipient": {"id": "psid-7"}, "messaging_type": "RESPONSE", "message": {"text": "ok"}}
    assert respuesta["url"].endswith("/v27.0/123_456/comments") and respuesta["cuerpo"] == {"message": "listo"}
    assert like["url"].endswith("/123_456/likes")
    assert me["metodo"] == "GET" and me["url"].endswith("/me?fields=id%2Cname")
    assert suscribir["url"].endswith(f"/{PAGINA}/subscribed_apps")
    assert suscribir["cuerpo"] == {"subscribed_fields": "feed,messages"}
    assert all(TOKEN not in ll["url"] for ll in falso.llamadas)


def test_un_error_de_meta_se_convierte_en_graph_error_sin_el_token():
    falso = GraphFalso().poner("dm", error(190, 460, 400, f"El token {TOKEN} caducó"))
    with pytest.raises(GraphError) as info:
        falso.graph().enviar_dm_comentario("1_2", "hola")
    e = info.value
    assert e.token_invalido and e.code == 190 and e.subcode == 460 and e.status == 400
    assert TOKEN not in e.detalle and TOKEN not in str(e)


def test_respuesta_no_json_y_error_sin_cuerpo():
    falso = GraphFalso().poner("respuesta", (502, "<html>Bad gateway</html>"))
    with pytest.raises(GraphError) as info:
        falso.graph().responder_comentario("1_2", "x")
    assert info.value.temporal and "Bad gateway" in info.value.mensaje
    falso.poner("respuesta", (200, "esto no es json"))
    assert falso.graph().responder_comentario("1_2", "x") == {"raw": "esto no es json"}
    falso.poner("respuesta", (400, {"error": "texto"}))
    with pytest.raises(GraphError) as info:
        falso.graph().responder_comentario("1_2", "x")
    assert info.value.clase == "otro"
    falso.poner("respuesta", (200, {"error": {"code": "613", "message": "x"}}))  # código como texto, status 200
    with pytest.raises(GraphError) as info:
        falso.graph().responder_comentario("1_2", "x")
    assert info.value.limite


def test_timeouts_y_conexion_son_error_de_red():
    falso = GraphFalso().poner("dm", httpx.ConnectError)
    with pytest.raises(ErrorRed) as info:
        falso.graph().enviar_dm_comentario("1_2", "x")
    assert not info.value.quiza_enviado and info.value.codigo == "red"
    falso.poner("dm", httpx.ReadTimeout)
    with pytest.raises(ErrorRed) as info:
        falso.graph().enviar_dm_comentario("1_2", "x")
    assert info.value.quiza_enviado and TOKEN not in info.value.detalle


def test_ids_raros_no_llegan_a_la_url():
    falso = GraphFalso()
    for malo in ("../me", "1_2/likes", "1 2", "", "1?access_token=x"):
        with pytest.raises(ValueError):
            falso.graph().responder_comentario(malo, "x")
    assert falso.llamadas == []


def test_el_token_no_sale_en_repr():
    assert TOKEN not in repr(GraphFalso().graph())


def test_desde_entorno(tmp_path, monkeypatch):
    monkeypatch.setenv(config.VAR_CARPETA_DATOS, str(tmp_path))
    with pytest.raises(graph.SinSecretos):
        graph.desde_entorno()
    config.guardar_secretos({"META_PAGE_ID": PAGINA, "META_PAGE_TOKEN": TOKEN})
    falso = GraphFalso()
    g = graph.desde_entorno(transport=httpx.MockTransport(falso.manejar))
    assert g.page_id == PAGINA and g.version == "v27.0"
    config.guardar_secretos({"GRAPH_VERSION": "v28.0"})
    g = graph.desde_entorno(transport=httpx.MockTransport(falso.manejar))
    g.me_gusta("1_2")
    assert "/v28.0/1_2/likes" in falso.llamadas[0]["url"]
    config.guardar_secretos({"GRAPH_VERSION": "../x"})
    with pytest.raises(graph.SinSecretos):
        graph.desde_entorno()


def test_graph_valida_lo_que_recibe():
    with pytest.raises(graph.SinSecretos):
        Graph("", TOKEN)
    with pytest.raises(graph.SinSecretos):
        Graph(PAGINA, "con espacio")


def test_pagina_ya_respondio():
    falso = GraphFalso().poner("comprobar", (200, {"data": [{"from": {"id": "u1"}}, {"from": {"id": PAGINA}}]}))
    g = falso.graph()
    assert g.pagina_ya_respondio("1_2") is True
    assert falso.llamadas[0]["metodo"] == "GET"
    assert falso.llamadas[0]["url"].endswith("/1_2/comments?fields=from%7Bid%7D&limit=50")
    for datos in ({"data": [{"from": {"id": "u1"}}]}, {"data": []}, {}, {"data": "x"}, {"data": [None, {"from": 1}]}):
        falso.poner("comprobar", (200, datos))
        assert g.pagina_ya_respondio("1_2") is False
    falso.poner("comprobar", error(100, 33))
    with pytest.raises(GraphError):
        g.pagina_ya_respondio("1_2")


def test_nombre_de():
    falso = GraphFalso().poner("perfil", (200, {"first_name": "Rosa", "name": "Rosa Díaz", "id": "p"}))
    g = falso.graph()
    assert g.nombre_de("psid-1") == "Rosa Díaz"
    assert falso.llamadas[0]["url"].endswith("/v27.0/psid-1?fields=first_name%2Cname")
    falso.poner("perfil", (200, {"first_name": "Rosa"}))
    assert g.nombre_de("psid-1") == "Rosa"
    falso.poner("perfil", (200, {"name": ""}))
    assert g.nombre_de("psid-1") is None
    with pytest.raises(ValueError):
        g.nombre_de("../me")


@pytest.mark.parametrize(("code", "subcode", "clase"), [
    (368, None, "limite"), (17, None, "limite"), (80001, None, "limite"), (80006, None, "limite"),
    (80014, None, "limite"), (230, None, "permisos"), (299, None, "permisos"), (250, 1, "permisos"),
    (10, 2018278, "destinatario_restringido"), (10, 2018108, "destinatario_restringido"), (10, 1, "permisos"),
    (80015, None, "otro"), (300, None, "otro"),
])
def test_codigos_de_la_revision(code, subcode, clase):
    assert err(code, subcode).clase == clase


def test_dm_y_mensaje_sin_message_id_no_cuentan_como_enviados():
    for respuesta in ((200, {}), (200, "<html>proxy</html>"), (200, {"recipient_id": "p"}), (301, {})):
        falso = GraphFalso().poner("dm", respuesta).poner("mensaje", respuesta)
        with pytest.raises(ErrorRed) as info:
            falso.graph().enviar_dm_comentario("1_2", "x")
        assert info.value.quiza_enviado
        with pytest.raises(ErrorRed):
            falso.graph().enviar_mensaje("p", "x")


def test_comentario_existe():
    falso = GraphFalso()
    g = falso.graph()
    assert g.comentario_existe("1_2") is True
    assert falso.llamadas[0]["url"].endswith("/1_2?fields=id")
    for respuesta in (error(100, 33), error(100), error(None, None, 404)):
        falso.poner("existe", respuesta)
        assert g.comentario_existe("1_2") is False
    falso.poner("existe", error(190))
    with pytest.raises(GraphError):
        g.comentario_existe("1_2")
