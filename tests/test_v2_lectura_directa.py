"""Plan 2.0, tarea 1 (C9): leer los comentarios con una petición directa desde el Chrome del agente, sin abrir el
visor. Si falla (doc_id caducado, 4xx, JSON raro, 0 comentarios) → plan B: se lee con Chrome como antes.

Las respuestas de Facebook de `tests/facebook_falso/gql_*.json` son SINTÉTICAS (sin cuenta de prueba no hay captura
real): imitan la forma que ya lee `comentarios.py`. Sin comprobar contra el Facebook real."""

from __future__ import annotations

import json
import logging
import os
import random
from pathlib import Path

import pytest

from bot.agente.pantallas import comentarios, lectura_directa
from bot.agente.pantallas.lectura_directa import CONSULTA_POST, CONSULTA_REEL, comentarios_de_gql, leer_directo

B = "https://www.facebook.com"
URL_POST = f"{B}/5"
FIXTURES = Path(__file__).parent / "facebook_falso"
CAMPOS = {"id", "autor_id", "autor_nombre", "autor_alias", "texto", "fecha", "respuesta_a"}


def _fixture(nombre: str) -> dict:
    return json.loads((FIXTURES / nombre).read_text())


class Respuesta:
    def __init__(self, status: int, texto: str = ""):
        self.status, self._texto = status, texto
        self.ok = 200 <= status < 300

    def text(self) -> str:
        return self._texto


class HttpFalso:
    """Hace de `contexto.request` de Playwright: contesta GET (la página) y POST (/api/graphql/) y lo apunta todo."""

    def __init__(self, html: str = "", gql: list | None = None, status_get: int = 200):
        self.html, self.gql, self.status_get = html, list(gql or []), status_get
        self.gets: list[str] = []
        self.posts: list[dict] = []

    def get(self, url, **_k):
        self.gets.append(url)
        return Respuesta(self.status_get, self.html)

    def post(self, url, form=None, **_k):
        assert url == f"{B}/api/graphql/"
        self.posts.append(dict(form or {}))
        if not self.gql:
            return Respuesta(404)
        cuerpo = self.gql.pop(0)
        return Respuesta(200, cuerpo if isinstance(cuerpo, str) else "for (;;);" + json.dumps(cuerpo))


class Ctx:
    cuenta_id = "100"
    carga_ms = 5_000


def _html(*, doc_reel: str | None = "1111", doc_post: str | None = "2222", ssr: dict | None = None,
          tokens: bool = True) -> str:
    partes = ["<!doctype html><html><head>"]
    if tokens:
        partes.append('<script>require("x",["DTSGInitialData",[],{"token":"dtsg-falso"},258],'
                      '["LSD",[],{"token":"lsd-falso"},323])</script>')
    for consulta, doc in ((CONSULTA_REEL, doc_reel), (CONSULTA_POST, doc_post)):
        if doc:
            partes.append(f'<script>__d("{consulta}_facebookRelayOperation",[],(function(a,b,c,d,e,f){{'
                          f'e.exports="{doc}"}}),null);</script>')
    if ssr is not None:
        partes.append(f'<script type="application/json">{json.dumps(ssr)}</script>')
    return "".join(partes) + "</head><body></body></html>"


@pytest.fixture
def http(monkeypatch):
    lectura_directa._DOC_IDS.clear()  # cada test descubre sus doc_id

    def poner(h: HttpFalso) -> HttpFalso:
        monkeypatch.setattr(lectura_directa, "_http", lambda _ctx: h)
        return h
    return poner


# ---------------------------------------------------------------- pasos del plan (tasks.md, tarea 1)


def test_gql_reel_devuelve_comentarios_con_campos_de_hoy():
    cuerpo = _fixture("gql_reel.json")
    cs = comentarios_de_gql(cuerpo)
    assert cs and set(cs[0]) == CAMPOS


def test_leer_directo_sin_respuesta_valida_devuelve_none(ctx_falso_con_respuesta_404):
    assert leer_directo(ctx_falso_con_respuesta_404, "https://www.facebook.com/reel/1", set()) is None


def test_leer_usa_chrome_si_directo_falla(ctx_falso_con_respuesta_404):
    r = comentarios.leer(ctx_falso_con_respuesta_404, URL_POST, set())
    assert r["origen"] == "chrome"
    assert {"9001", "9002"} <= {c["id"] for c in r["comentarios"]}


# ---------------------------------------------------------------- lectura directa con el falso de HTTP


def test_gql_post_y_reel_dan_los_mismos_campos_y_las_respuestas_con_su_padre():
    reel = {c["id"]: c for c in comentarios_de_gql(_fixture("gql_reel.json"))}
    assert reel["3000000004"]["respuesta_a"] == "3000000002"
    assert reel["3000000002"]["autor_alias"] == "persona.falsa.dos" and reel["3000000001"]["fecha"] == 1765900100
    assert all(set(c) == CAMPOS for c in comentarios_de_gql(_fixture("gql_post.json")))


def test_reel_se_lee_con_su_consulta_y_el_numero_del_reel(http, caplog):
    h = http(HttpFalso(_html(), [_fixture("gql_reel.json")]))
    with caplog.at_level(logging.INFO, logger="bot.agente.pantallas.lectura_directa"):
        r = leer_directo(Ctx(), f"{B}/reel/2000000001", set())
    assert r["origen"] == "directo" and r["filtro"] == "todos" and r["fin"] is True
    assert f"Lectura directa bien: 4 comentarios de {B}/reel/2000000001" in caplog.text  # rastro para la prueba real
    assert {c["id"] for c in r["comentarios"]} == {"3000000001", "3000000002", "3000000003", "3000000004"}
    (form,) = h.posts
    assert form["doc_id"] == "1111" and form["fb_api_req_friendly_name"] == CONSULTA_REEL
    assert form["fb_dtsg"] == "dtsg-falso" and form["lsd"] == "lsd-falso" and form["av"] == "100"
    assert json.loads(form["variables"])["videoID"] == "2000000001"
    assert h.gets == [f"{B}/reel/2000000001"]  # la página se pide una vez, sin abrir el visor


def test_post_lee_los_de_la_pagina_y_las_paginas_siguientes(http):
    ssr = {"require": [_fixture("gql_post.json")]}
    ultima = {"data": {"node": {"comment_rendering_instance": {"comments": {"edges": [
        {"node": {"legacy_fbid": "3000000010", "body": {"text": "info"}, "created_time": 1765901000,
                  "author": {"id": "4000000010", "name": "Persona Falsa Diez",
                             "url": f"{B}/profile.php?id=4000000010"}}}],
        "page_info": {"has_next_page": False, "end_cursor": None}}}}}}
    h = http(HttpFalso(_html(ssr=ssr), [ultima]))
    r = leer_directo(Ctx(), URL_POST, set())
    assert r["origen"] == "directo" and r["fin"] is True
    assert {c["id"] for c in r["comentarios"]} == {"3000000010", "3000000011", "3000000012"}
    (form,) = h.posts
    v = json.loads(form["variables"])
    assert form["doc_id"] == "2222" and v["commentsAfterCursor"] == "Y3Vyc29yLWZhbHNvLTE="
    assert v["id"] == "ZmVlZGJhY2s6MjAwMDAwMDAwMg=="


def test_conocido_dice_si_salio_uno_ya_visto(http):
    http(HttpFalso(_html(), [_fixture("gql_reel.json")]))
    assert leer_directo(Ctx(), f"{B}/reel/2000000001", {"3000000002"})["conocido"] is True


@pytest.mark.parametrize("caso", ["sin_doc_id", "sin_tokens", "json_raro", "cero_comentarios", "pagina_404",
                                  "graphql_con_errores"])
def test_cualquier_respuesta_rara_devuelve_none_para_el_plan_b(http, caso):
    """Review Focus 5: 0 comentarios o JSON raro (doc_id caducado) → None, sin excepción: lee Chrome."""
    html = _html(doc_reel=None) if caso == "sin_doc_id" else _html(tokens=caso != "sin_tokens")
    gql = {"json_raro": ["<html>no es json</html>"], "cero_comentarios": [{"data": {"video": None}}],
           "graphql_con_errores": [{"errors": [{"message": "doc_id caducado"}]}]}.get(caso, [_fixture("gql_reel.json")])
    http(HttpFalso(html, gql, status_get=404 if caso == "pagina_404" else 200))
    assert leer_directo(Ctx(), f"{B}/reel/2000000001", set()) is None


def test_una_excepcion_de_red_devuelve_none(http):
    class Roto(HttpFalso):
        def get(self, url, **_k):
            raise TimeoutError("sin red")
    http(Roto())
    assert leer_directo(Ctx(), f"{B}/reel/2000000001", set()) is None


def test_el_doc_id_se_recuerda_y_no_se_vuelve_a_buscar(http):
    lectura_directa._DOC_IDS.clear()
    http(HttpFalso(_html(), [_fixture("gql_reel.json")]))
    leer_directo(Ctx(), f"{B}/reel/2000000001", set())
    h = http(HttpFalso(_html(doc_reel=None), [_fixture("gql_reel.json")]))
    assert leer_directo(Ctx(), f"{B}/reel/2000000001", set())["origen"] == "directo"
    assert h.posts[0]["doc_id"] == "1111"


def test_en_los_tests_nada_sale_a_internet():
    """conftest corta `contexto.request` (no pasa por las rutas del Facebook falso: iría al Facebook real)."""
    r = lectura_directa._http(None).get(URL_POST)
    assert r.status == 404


# ---------------------------------------------------------------- Chrome con el Facebook falso


@pytest.fixture(scope="module")
def nav(tmp_path_factory):
    pytest.importorskip("patchright.sync_api", reason="Patchright no está instalado (uv sync --group perfil)")
    from test_pantallas_facebook import SIN_RED

    from bot.agente import navegador

    viejo = os.environ.get("BOT_FB_AGENTE_DATOS")
    os.environ["BOT_FB_AGENTE_DATOS"] = str(tmp_path_factory.mktemp("agente"))
    n = navegador.Navegador(visible=False, args_extra=SIN_RED)
    try:
        n.abrir()
    except navegador.FaltaNavegador:
        pytest.skip("Falta Google Chrome (el navegador del bot)")
    try:
        yield n
    finally:
        n.cerrar()
        if viejo is None:
            os.environ.pop("BOT_FB_AGENTE_DATOS", None)
        else:
            os.environ["BOT_FB_AGENTE_DATOS"] = viejo


@pytest.fixture
def ctx_falso_con_respuesta_404(nav, http):
    """Chrome con el Facebook falso; la petición directa contesta 404 (doc_id caducado, sesión rara…)."""
    from falso_facebook import Comentario, FalsoFacebook, Publicacion

    from bot.agente.pantallas.facebook import PantallasFacebook

    falso = FalsoFacebook(publicaciones={"5": Publicacion("5", [
        Comentario("9002", "1002", "Persona Dos", "info"), Comentario("9001", "1001", "Persona Uno", "info")])},
        inicial_en_html=True)  # tarea 8: el plan B lee la primera página que trae la propia página
    http(HttpFalso(status_get=404))
    nav.contexto.unroute("**/*")
    falso.instalar(nav.contexto)
    p = PantallasFacebook(nav, random.Random(1), tecleo_ms=(1, 3), carga_ms=5_000, elemento_ms=2_000,
                          verificar_ms=2_000, asentar_ms=100)
    p.cuenta_id = "100"
    yield p.contexto()
    nav.pagina.goto("about:blank")

