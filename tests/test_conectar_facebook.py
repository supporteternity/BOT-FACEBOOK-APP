"""«Conectar con Facebook» (CONTRATOS §7.1): el cliente con una Página de creador entra con su usuario, elige la
Página y el bot guarda el token, lo comprueba y se suscribe. Sin internet: Graph falso (httpx.MockTransport)."""

import re
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from graph_falso import GraphFalso as Meta
from graph_falso import error
from test_panel_paginas import clientes  # noqa: F401

from bot import config, graph

APP_ID, SECRETO = "1234567890", "secretoDeLaAppMuyLargo0123456789"
CORTO, LARGO = "EAAcortoDeUsuario000000000000000001", "EAAlargoDeUsuario000000000000000002"
PAGINA_ID, PAGINA_TOKEN = "998877665544", "EAAtokenDeLaPaginaCreador000000000003"
CUENTAS = {"data": [
    {"id": PAGINA_ID, "name": "Salvaje Creador", "category": "Creador digital", "access_token": PAGINA_TOKEN,
     "tasks": ["ADVERTISE", "ANALYZE", "CREATE_CONTENT", "MESSAGING", "MODERATE", "MANAGE"]},
    {"id": "111", "name": "Otra Página", "category": "Negocio local", "access_token": "EAAotra00000000000000000004",
     "tasks": ["ANALYZE"]},
]}


# ---------------------------------------------------------------- bot/graph.py


def test_url_dialogo_pide_los_permisos_y_vuelve_con_state():
    url = graph.url_dialogo(APP_ID, "http://127.0.0.1:8766/conexion/facebook/vuelta", "abc", "v27.0")
    partes = urlsplit(url)
    q = parse_qs(partes.query)
    assert partes.netloc == "www.facebook.com" and partes.path == "/v27.0/dialog/oauth"
    assert q["client_id"] == [APP_ID] and q["state"] == ["abc"] and q["response_type"] == ["code"]
    assert q["redirect_uri"] == ["http://127.0.0.1:8766/conexion/facebook/vuelta"]
    assert set(q["scope"][0].split(",")) == set(graph.PERMISOS)


def test_token_largo_y_paginas_con_el_graph_de_verdad():
    meta = Meta()
    t = httpx.MockTransport(meta.manejar)
    meta.poner("oauth", (200, {"access_token": LARGO, "token_type": "bearer"}))
    meta.poner("cuentas", (200, CUENTAS))
    assert graph.token_largo(APP_ID, SECRETO, CORTO, transport=t) == LARGO
    q = parse_qs(urlsplit(meta.de("oauth")[0]["url"]).query)
    assert q["grant_type"] == ["fb_exchange_token"] and q["fb_exchange_token"] == [CORTO]
    paginas = graph.paginas_del_usuario(LARGO, transport=t)
    assert [p["id"] for p in paginas] == [PAGINA_ID, "111"]
    assert paginas[0]["categoria"] == "Creador digital" and paginas[0]["faltan"] == []
    assert paginas[1]["faltan"] == ["MESSAGING", "MODERATE"]
    llamada = meta.de("cuentas")[0]
    assert llamada["cabeceras"]["authorization"] == f"Bearer {LARGO}" and LARGO not in llamada["url"]


def test_un_error_de_oauth_no_ensena_el_secreto_ni_el_token():
    meta = Meta()
    meta.poner("oauth", error(190, status=400, mensaje=f"Bad secret {SECRETO} for {CORTO}"))
    with pytest.raises(graph.GraphError) as e:
        graph.token_largo(APP_ID, SECRETO, CORTO, transport=httpx.MockTransport(meta.manejar))
    assert SECRETO not in str(e.value) and CORTO not in str(e.value)


# ---------------------------------------------------------------- panel


@pytest.fixture
def app_meta(conn, monkeypatch):
    """App de Meta configurada y el Graph falso detrás de las funciones de bot/graph.py."""
    config.guardar_secretos({"META_APP_ID": APP_ID, "META_APP_SECRET": SECRETO})
    meta = Meta()
    meta.poner("oauth", (200, {"access_token": CORTO}), (200, {"access_token": LARGO}))
    meta.poner("cuentas", (200, CUENTAS))
    meta.poner("me", (200, {"id": PAGINA_ID, "name": "Salvaje Creador"}))
    t = httpx.MockTransport(meta.manejar)
    for nombre in ("token_por_codigo", "token_largo", "paginas_del_usuario"):
        real = getattr(graph, nombre)
        monkeypatch.setattr(graph, nombre, lambda *a, _r=real, **k: _r(*a, transport=t, **k))
    real_entorno = graph.desde_entorno
    monkeypatch.setattr(graph, "desde_entorno", lambda transport=None: real_entorno(transport=t))
    return meta


def _empezar(c):
    r = c.get("/conexion/facebook", follow_redirects=False)
    assert r.status_code == 303
    q = parse_qs(urlsplit(r.headers["location"]).query)
    assert q["redirect_uri"] == ["http://127.0.0.1/conexion/facebook/vuelta"]
    return q["state"][0]


def _volver(c, state, **extra):
    """La vuelta llega desde facebook.com: SIN la cookie de sesión (SameSite=strict). Misma app, sin cookies."""
    from fastapi.testclient import TestClient

    r = TestClient(c.app, base_url="http://127.0.0.1").get("/conexion/facebook/vuelta", params={"state": state, **extra}, follow_redirects=False)
    destino = re.search(r'url=(/conexion/facebook/elegir\?s=[^"]+)"', r.text)
    return r, destino.group(1) if destino else None


def test_conectar_de_punta_a_punta(clientes, conn, app_meta):
    dueno = clientes["dueno"]
    html = dueno.get("/conexion").text
    assert "Conectar con Facebook" in html and "Página de creador" in html
    assert "http://127.0.0.1/conexion/facebook/vuelta" in html  # para copiarla en la app de Meta
    state = _empezar(dueno)
    r, destino = _volver(dueno, state, code="codigo-de-facebook")
    assert r.status_code == 200 and destino and CORTO not in r.text and LARGO not in r.text
    html = dueno.get(destino).text
    assert "Salvaje Creador" in html and "Creador digital" in html and "Otra Página" in html
    assert PAGINA_TOKEN not in html and LARGO not in html  # los tokens nunca en el HTML
    assert "le faltan permisos" in html  # «Otra Página»: sin MESSAGING/MODERATE
    r = dueno.post("/conexion/facebook/usar", data={"s": destino.split("s=")[1], "page_id": PAGINA_ID})
    assert r.status_code == 200, r.text
    assert "Conectada: «Salvaje Creador»" in r.text and "Ya recibe los comentarios" in r.text
    secretos = config.cargar_secretos()
    assert secretos.get("META_PAGE_ID") == PAGINA_ID and secretos.get("META_PAGE_TOKEN") == PAGINA_TOKEN
    assert secretos.get("META_VERIFY_TOKEN")
    assert app_meta.de("suscribir")[0]["metodo"] == "POST"
    # El intento ya se gastó: no se puede volver a usar.
    r = dueno.post("/conexion/facebook/usar", data={"s": destino.split("s=")[1], "page_id": PAGINA_ID})
    assert r.status_code == 400


def test_la_vuelta_sin_state_valido_no_hace_nada(clientes, app_meta):
    r, destino = _volver(clientes['dueno'], "inventado", code="x")
    assert r.status_code == 400 and destino is None
    assert app_meta.de("oauth") == []


def test_el_state_vale_una_sola_vez(clientes, app_meta):
    state = _empezar(clientes["dueno"])
    assert _volver(clientes['dueno'], state, code="c")[1]
    r, destino = _volver(clientes['dueno'], state, code="c")
    assert r.status_code == 400 and destino is None


def test_otro_usuario_no_puede_usar_el_intento(clientes, app_meta):
    state = _empezar(clientes["dueno"])
    _, destino = _volver(clientes['dueno'], state, code="c")
    r = clientes["soporte"].get(destino)
    assert r.status_code == 400 and "Salvaje Creador" not in r.text


def test_cancelar_en_facebook_lo_explica(clientes, app_meta):
    state = _empezar(clientes["dueno"])
    _, destino = _volver(clientes['dueno'], state, error="access_denied")
    r = clientes["dueno"].get(destino)
    assert r.status_code == 400 and "Has cancelado el inicio de sesión" in r.text


def test_sin_paginas_explica_lo_de_creador(clientes, app_meta):
    app_meta.poner("cuentas", (200, {"data": []}))
    state = _empezar(clientes["dueno"])
    _, destino = _volver(clientes['dueno'], state, code="c")
    r = clientes["dueno"].get(destino)
    assert r.status_code == 400 and "control total" in r.text and "no cambies a la Página" in r.text


def test_sin_app_de_meta_no_hay_boton_y_lo_dice(clientes, conn):
    html = clientes["dueno"].get("/conexion").text
    assert 'href="/conexion/facebook"' not in html and "soporte tiene que poner una vez los datos de la app" in html
    r = clientes["dueno"].get("/conexion/facebook", follow_redirects=False)
    assert r.status_code == 400 and "Falta configurar la app de Meta" in r.text


def test_plan_b_token_de_usuario(clientes, conn, app_meta):
    app_meta.poner("oauth", (200, {"access_token": LARGO}))
    r = clientes["dueno"].post("/conexion/token-usuario", data={"token": CORTO}, follow_redirects=False)
    assert r.status_code == 303
    html = clientes["dueno"].get(r.headers["location"]).text
    assert "Salvaje Creador" in html and CORTO not in html
    fila = conn.execute("SELECT datos FROM auditoria WHERE ruta = '/conexion/token-usuario'").fetchone()
    assert fila and CORTO not in (fila[0] or "")


def test_reconectar_saca_al_bot_de_token_invalido(clientes, conn, app_meta):
    with conn:
        conn.execute("UPDATE estado_bot SET modo = 'token_invalido' WHERE id = 1")
    state = _empezar(clientes["dueno"])
    _, destino = _volver(clientes['dueno'], state, code="c")
    r = clientes["dueno"].post("/conexion/facebook/usar", data={"s": destino.split("s=")[1], "page_id": PAGINA_ID})
    assert "ya sigue trabajando" in r.text
    assert conn.execute("SELECT modo FROM estado_bot WHERE id = 1").fetchone()[0] != "token_invalido"


@pytest.mark.parametrize("ruta", ["/conexion/facebook", "/conexion/facebook/elegir?s=x"])
def test_el_equipo_no_puede_conectar(clientes, app_meta, ruta):
    assert clientes["equipo"].get(ruta, follow_redirects=False).status_code == 403


def test_inicio_lleva_a_conectar_con_facebook(clientes, conn):
    html = clientes["dueno"].get("/").text
    assert "Conecta la Página de Facebook" in html and "Conectar con Facebook" in html
