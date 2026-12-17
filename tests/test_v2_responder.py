"""Plan 2.0, tarea 3 (D7, C2, C5): responder dentro del comentario; si la caja no aparece, 1 reintento y después un
comentario en la publicación con @mención. Comentario borrado → `existe = False`. La ventana del PIN de Messenger se
cierra sin escribir nada. Chrome real sin ventana contra el Facebook falso (sin internet)."""

from __future__ import annotations

import os
import random
from dataclasses import fields
from unittest.mock import ANY

import pytest

pytest.importorskip("patchright.sync_api", reason="Patchright no está instalado (uv sync --group perfil)")

from falso_facebook import Comentario, FalsoFacebook, Persona, Publicacion
from test_pantallas_facebook import SIN_RED

from bot.agente import navegador
from bot.agente.pantallas import AvisoFacebook
from bot.agente.pantallas.comentarios import responder
from bot.agente.pantallas.comun import Contexto
from bot.agente.pantallas.facebook import PantallasFacebook, cerrar_ventanas

B = "https://www.facebook.com"
URL = f"{B}/5"


@pytest.fixture(scope="module")
def nav(tmp_path_factory):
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


class CtxFalso(Contexto):
    """El contexto de las pantallas + lo que el Facebook falso vio (para las comprobaciones del plan)."""

    falso: FalsoFacebook

    @property
    def ultimo_comentario(self) -> str:
        return self.falso.publicados[-1]["texto"]

    @property
    def intentos_caja(self) -> int:
        return self.falso.clics_responder

    @property
    def teclas(self) -> list:
        return self.pagina.evaluate("window.__teclas || []", isolated_context=False)  # patchright: el mundo de la página


def _ctx(nav, falso) -> CtxFalso:
    nav.contexto.unroute("**/*")
    falso.instalar(nav.contexto)
    p = PantallasFacebook(nav, random.Random(1), tecleo_ms=(1, 3), carga_ms=5_000, elemento_ms=1_500,
                          verificar_ms=2_000, asentar_ms=100)
    p.cuenta_id = "100"
    base = p.contexto()
    ctx = CtxFalso(**{f.name: getattr(base, f.name) for f in fields(Contexto)})
    ctx.falso = falso
    return ctx


def _falso(**pub) -> FalsoFacebook:
    return FalsoFacebook(personas={"888": Persona("888", "Pin", modo="pin")}, publicaciones={"5": Publicacion(
        "5", [Comentario("345", "1345", "Juan", "info"), Comentario("344", "1344", "Ana", "info")], **pub)})


@pytest.fixture
def fb_falso_con_caja(nav):
    yield _ctx(nav, _falso())
    nav.pagina.goto("about:blank")


@pytest.fixture
def fb_falso_sin_caja(nav):
    yield _ctx(nav, _falso(rara="sin_caja"))
    nav.pagina.goto("about:blank")


@pytest.fixture
def fb_falso_borrado(nav):
    falso = _falso()
    falso.publicaciones["5"].comentarios.pop(0)  # Juan borró su comentario antes de que el bot respondiera
    yield _ctx(nav, falso)
    nav.pagina.goto("about:blank")


@pytest.fixture
def fb_falso_con_pin(nav):
    ctx = _ctx(nav, _falso())
    ctx.pagina.goto(f"{B}/messages/t/888/", wait_until="domcontentloaded")  # sin vigía: la ventana sigue abierta
    yield ctx
    nav.pagina.goto("about:blank")


# ---------------------------------------------------------------- pasos del plan (tasks.md, tarea 3)


def test_responde_en_la_caja_del_comentario(fb_falso_con_caja):
    r = responder(fb_falso_con_caja, URL, "345", "¡Vamos, salvaje!", "Juan")
    assert r == {"respuesta_id": ANY, "via": "respuesta", "existe": True}


def test_sin_caja_tras_un_reintento_comenta_con_mencion(fb_falso_sin_caja):
    r = responder(fb_falso_sin_caja, URL, "345", "¡Vamos, salvaje!", "Juan")
    assert r["via"] == "mencion" and fb_falso_sin_caja.ultimo_comentario.startswith("@Juan ¡Vamos")
    assert fb_falso_sin_caja.intentos_caja == 2


def test_comentario_borrado_devuelve_existe_false(fb_falso_borrado):
    assert responder(fb_falso_borrado, URL, "345", "x", "Juan")["existe"] is False


def test_ventana_pin_se_cierra_sin_escribir(fb_falso_con_pin):
    assert cerrar_ventanas(fb_falso_con_pin) == 1 and fb_falso_con_pin.teclas == []


# ---------------------------------------------------------------- más detalle


def test_la_respuesta_cuelga_de_su_comentario_y_se_publica_una_vez(fb_falso_con_caja):
    r = responder(fb_falso_con_caja, URL, "345", "¡Vamos, salvaje!", "Juan")
    (pub,) = fb_falso_con_caja.falso.publicados
    assert pub["padre"] == "345" and pub["texto"].endswith("¡Vamos, salvaje!") and r["respuesta_id"]
    assert fb_falso_con_caja.intentos_caja == 1


def test_la_mencion_es_un_comentario_de_primer_nivel_y_se_publica_una_vez(fb_falso_sin_caja):
    r = responder(fb_falso_sin_caja, URL, "345", "¡Vamos, salvaje!", "Juan")
    (pub,) = fb_falso_sin_caja.falso.publicados
    assert pub["padre"] is None and r["existe"] is True and r["respuesta_id"]


def test_sin_caja_ni_caja_de_la_publicacion_da_error_sin_caja_y_no_publica(fb_falso_sin_caja, monkeypatch):
    from bot.agente.pantallas import comentarios

    monkeypatch.setattr(comentarios, "RE_CAJA_PUBLICACION", r"^nunca$")
    with pytest.raises(comentarios.SinCaja):
        responder(fb_falso_sin_caja, URL, "345", "¡Vamos, salvaje!", "Juan")
    assert fb_falso_sin_caja.falso.publicados == []


def test_texto_vacio_no_publica(fb_falso_con_caja):
    from bot.agente.pantallas import ErrorPantalla

    with pytest.raises(ErrorPantalla):
        responder(fb_falso_con_caja, URL, "345", "   ", "Juan")
    assert fb_falso_con_caja.falso.publicados == []


def test_ventana_pin_no_para_el_bot_si_se_cierra_antes_de_mirar(fb_falso_con_pin):
    """C2: antes, el vigía paraba 15 min por la ventana desconocida. Ahora se cierra primero y después se mira."""
    with pytest.raises(AvisoFacebook):
        fb_falso_con_pin.revisar()  # con la ventana abierta, el vigía para
    cerrar_ventanas(fb_falso_con_pin)
    fb_falso_con_pin.revisar()  # cerrada: sigue


def test_sin_ventanas_no_pulsa_nada(fb_falso_con_caja):
    fb_falso_con_caja.pagina.goto(URL, wait_until="domcontentloaded")
    assert cerrar_ventanas(fb_falso_con_caja) == 0


# ---------------------------------------------------------------- CONTRATOS §45: la @mención, solo en su publicación


def _cajas_vacias(ctx) -> bool:
    return ctx.pagina.evaluate("Array.from(document.querySelectorAll('[contenteditable]'))"
                               ".every(e => !(e.innerText || '').trim())")


@pytest.fixture
def fb_falso_reel_que_salta(nav):
    """Reel 5 sin caja del comentario; el visor pasa solo al reel 6 (de otra persona) a los 300 ms."""
    falso = FalsoFacebook(publicaciones={
        "5": Publicacion("5", [Comentario("345", "1345", "Juan", "info")], reel=True, rara="sin_caja", pasa_a="6",
                         video_ignora_pausa=True),
        "6": Publicacion("6", [Comentario("600", "1600", "Otro", "hola")], reel=True, dueno="61500000000000")})
    yield _ctx(nav, falso)
    nav.pagina.goto("about:blank")


def test_visor_que_salto_a_otro_reel_no_escribe_nada_ni_deja_dm(fb_falso_reel_que_salta):
    from bot.agente.pantallas.comentarios import OtraPublicacion

    ctx = fb_falso_reel_que_salta
    with pytest.raises(OtraPublicacion):  # → `otra_publicacion` en el ejecutor: el VPS no manda el DM
        responder(ctx, f"{B}/reel/5", "345", "¡Vamos, salvaje!", "Juan")
    assert "/reel/6" in ctx.pagina.url  # de verdad saltó
    assert ctx.falso.publicados == [] and _cajas_vacias(ctx)


def test_pagina_correcta_sin_caja_del_comentario_sigue_con_la_mencion(fb_falso_sin_caja):
    r = responder(fb_falso_sin_caja, URL, "345", "¡Vamos, salvaje!", "Juan")
    assert r["via"] == "mencion" and r["existe"] is True
    assert fb_falso_sin_caja.ultimo_comentario.startswith("@Juan ¡Vamos")


def _redirige_a_pfbid(monkeypatch, cuenta="salvaje"):
    """Como Facebook: /<número> pasa a /<alias>/posts/pfbid… (la misma publicación, otra dirección)."""
    from bot.agente.pantallas import comentarios

    original = comentarios.ir_y_cerrar

    def ir(ctx, url):
        original(ctx, url)
        ctx.pagina.evaluate("q => history.replaceState({}, '', '/%s/posts/pfbid0AbC123' + q)" % cuenta,
                            "?" + url.split("?", 1)[1] if "?" in url else "")

    monkeypatch.setattr(comentarios, "ir_y_cerrar", ir)


def test_publicacion_con_direccion_pfbid_y_el_comentario_en_la_pagina_se_acepta(fb_falso_sin_caja, monkeypatch):
    _redirige_a_pfbid(monkeypatch)
    r = responder(fb_falso_sin_caja, URL, "345", "¡Vamos, salvaje!", "Juan")
    assert "pfbid" in fb_falso_sin_caja.pagina.url
    assert r["via"] == "mencion" and fb_falso_sin_caja.ultimo_comentario.startswith("@Juan ¡Vamos")


class _Pagina:
    def __init__(self, url):
        self.url = url


class _Conteo:
    def __init__(self, n):
        self.n = n

    def count(self):
        return self.n


@pytest.mark.parametrize(("abierta", "en_pagina", "vale"), [
    (f"{B}/salvaje/posts/pfbid0AbC?comment_id=345", 1, True),  # redirigida y el comentario está: se acepta
    (f"{B}/salvaje/posts/pfbid0AbC?comment_id=345", 0, False),  # redirigida y sin el comentario: no se escribe
    (f"{B}/reel/6", 1, False),  # otro reel, aunque el comentario siga pintado
    (f"{B}/6?comment_id=345", 1, False),  # otro número, aunque el comentario siga pintado
])
def test_en_la_publicacion_sin_poder_comparar_decide_el_comentario(abierta, en_pagina, vale, monkeypatch):
    from types import SimpleNamespace

    from bot.agente.pantallas import comentarios

    monkeypatch.setattr(comentarios, "_articulo_por_id", lambda ctx, cid: _Conteo(en_pagina if cid == "345" else 0))
    assert comentarios._en_la_publicacion(SimpleNamespace(pagina=_Pagina(abierta)), URL, "345") is vale


@pytest.mark.parametrize(("pedida", "abierta", "igual"), [
    (f"{B}/reel/5", f"{B}/reel/5/?comment_id=1", True),
    (f"{B}/reel/5", f"{B}/reel/6", False),
    (f"{B}/watch/?v=5", f"{B}/reel/5", True),
    (f"{B}/reel/5", f"{B}/5", False),  # un reel solo vale con el mismo reel
    (f"{B}/5", f"{B}/5?comment_id=1", True),
    (f"{B}/5", f"{B}/cuenta/posts/6", False),
    (f"{B}/cuenta/posts/pfbid0AbC", f"{B}/cuenta/posts/pfbid0AbC?comment_id=1", True),
    (f"{B}/cuenta/posts/pfbid0AbC", f"{B}/cuenta/posts/pfbid0XyZ", False),
    (f"{B}/5", f"{B}/cuenta/posts/pfbid0AbC", None),  # no se pueden comparar: decide el comentario
])
def test_id_de_publicacion_por_direccion(pedida, abierta, igual):
    from bot.agente.pantallas.comentarios import _id_publicacion

    a, b = _id_publicacion(pedida), _id_publicacion(abierta)
    if igual is None:
        assert a and b and a[0] != b[0]
    else:
        assert (a == b) is igual
