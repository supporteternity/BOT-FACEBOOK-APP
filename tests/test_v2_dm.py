"""Plan 2.0, tarea 5 (C1, C4): el DM por un solo camino. Chat conocido → directo; si no, su perfil → «Message»
(página de Messenger o ventanita de abajo). Se cierran las ventanas (PIN), se escribe por trozos, Intro, 2,5 s, vigía
y se da por enviado: sin recargar el chat. Chrome real sin ventana contra el Facebook falso (sin internet)."""

from __future__ import annotations

import os
import random
from dataclasses import fields

import pytest

pytest.importorskip("patchright.sync_api", reason="Patchright no está instalado (uv sync --group perfil)")

from falso_facebook import FalsoFacebook, Persona
from test_pantallas_facebook import SIN_RED

from bot.agente import navegador
from bot.agente.pantallas import ErrorPantalla, chat
from bot.agente.pantallas.chat import enviar, trozos_de
from bot.agente.pantallas.comun import Contexto
from bot.agente.pantallas.facebook import PantallasFacebook

B = "https://www.facebook.com"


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
    falso: FalsoFacebook

    @property
    def visitadas(self) -> list[str]:
        return [u for u in self.falso.visitas if "/api/graphql" not in u]

    @property
    def pulsados(self) -> list[str]:
        return self.pagina.evaluate("JSON.parse(sessionStorage.getItem('__pulsados') || '[]')")

    @property
    def enviados(self) -> list[dict]:
        return self.falso.enviados

    @property
    def teclas(self) -> list:
        return self.pagina.evaluate("window.__teclas || []", isolated_context=False)  # patchright: el mundo de la página


@pytest.fixture
def hacer(nav, monkeypatch):
    monkeypatch.setattr(chat, "_CIFRADOS", {})  # sin chats recordados de otros tests
    monkeypatch.setattr(chat, "_LEIDO", True)
    monkeypatch.setattr(chat, "_guardar_recuerdos", lambda: None)

    def _hacer(**personas) -> CtxFalso:
        falso = FalsoFacebook(personas=personas or {"123": Persona("123", "Ana López"),
                                                    "999": Persona("999", "Ana López")})
        nav.contexto.unroute("**/*")
        falso.instalar(nav.contexto)
        p = PantallasFacebook(nav, random.Random(1), tecleo_ms=(1, 3), carga_ms=5_000, elemento_ms=1_500,
                              verificar_ms=2_000, asentar_ms=100)
        p.cuenta_id = "100"
        base = p.contexto()
        nav.pagina.goto(f"{B}/")
        nav.pagina.evaluate("sessionStorage.clear()")
        falso.visitas.clear()
        ctx = CtxFalso(**{f.name: getattr(base, f.name) for f in fields(Contexto)})
        ctx.falso = falso
        ctx.pantallas = p
        return ctx

    yield _hacer
    nav.pagina.goto("about:blank")


@pytest.fixture
def fb_falso(hacer):
    return hacer()


def test_con_chat_conocido_va_directo(fb_falso):
    enviar(fb_falso, "999", "hola", marca="m", chat_url="/messages/t/999")
    assert fb_falso.visitadas == ["https://www.facebook.com/messages/t/999"]
    assert [e["texto"] for e in fb_falso.enviados] == ["hola"]


def test_sin_chat_va_por_perfil_y_message(fb_falso):
    r = enviar(fb_falso, "123", "hola", marca="m")
    assert fb_falso.pulsados[-2:] == ["Message", "Enter"]
    assert r.estado == "enviado" and r.chat_url == "/messages/t/123/" and len(r.firma) == 32
    assert [e["texto"] for e in fb_falso.enviados] == ["hola"]


def test_no_recarga_el_chat_tras_enviar(fb_falso):
    enviar(fb_falso, "999", "hola", marca="m", chat_url="/messages/t/999")
    assert len(fb_falso.visitadas) == 1


def test_el_chat_recordado_se_usa_la_vez_siguiente(fb_falso):
    enviar(fb_falso, "123", "hola", marca="m")
    fb_falso.falso.visitas.clear()
    enviar(fb_falso, "123", "otra vez", marca="m")
    assert fb_falso.visitadas == ["https://www.facebook.com/messages/t/123/"]


def test_message_abre_la_ventanita_y_se_escribe_en_ella(hacer):
    ctx = hacer(**{"123": Persona("123", "Ana López", perfil_ventanita=True)})
    r = enviar(ctx, "123", "hola desde la ventanita", marca="m")
    assert r.estado == "enviado" and [e["texto"] for e in ctx.enviados] == ["hola desde la ventanita"]
    assert ctx.pulsados[-2:] == ["Message", "Enter"]


def test_la_ventana_del_pin_se_cierra_sin_escribir_en_ella(hacer):
    ctx = hacer(**{"123": Persona("123", "Ana López", modo="pin")})
    r = enviar(ctx, "123", "hola", marca="m", chat_url="/messages/t/123")
    assert r.estado == "enviado" and [e["texto"] for e in ctx.enviados] == ["hola"]
    assert ctx.teclas.count("Enter") == 1  # el único Intro: el del mensaje (el PIN no se escribe)


def test_texto_largo_se_escribe_entero(fb_falso):
    texto = "¡Qué onda, salvaje! Vi tu comentario y aquí te mando el link 👉🏼 https://salvaje.com/info " * 3
    enviar(fb_falso, "999", texto.strip(), marca="m", chat_url="/messages/t/999")
    assert [e["texto"] for e in fb_falso.enviados] == [texto.strip()]


def test_chat_cerrado_no_escribe(hacer):
    ctx = hacer(**{"123": Persona("123", "Ana López", modo="cerrados")})
    assert enviar(ctx, "123", "hola", marca="m", chat_url="/messages/t/123").estado == "cerrado"
    assert ctx.enviados == [] and "Enter" not in ctx.pulsados


def test_texto_vacio_no_hace_nada(fb_falso):
    with pytest.raises(ErrorPantalla):
        enviar(fb_falso, "123", "  ", marca="m")
    assert fb_falso.visitadas == []


def test_chat_de_otro_sitio_no_se_abre(fb_falso):
    with pytest.raises(ErrorPantalla):
        enviar(fb_falso, "123", "hola", marca="m", chat_url="https://otro.example/messages/t/1")
    assert fb_falso.visitadas == [] and fb_falso.enviados == []


def test_texto_largo_por_trozos():
    trozos = trozos_de("x" * 300, random.Random(1))
    assert 6 <= len(trozos[0].texto) <= 14 and trozos[0].tecleado
    assert all(36 <= len(t.texto) <= 88 for t in trozos[1:-1])
    assert "".join(t.texto for t in trozos) == "x" * 300
    assert not any(t.tecleado for t in trozos[1:])


def test_texto_corto_va_tecleado_entero():
    trozos = trozos_de("hola", random.Random(1))
    assert [(t.texto, t.tecleado) for t in trozos] == [("hola", True)]


def test_saltos_de_linea_se_teclean():
    """Un salto de línea pegado podría enviar el mensaje a medias: los trozos con salto se teclean (Mayús+Intro)."""
    trozos = trozos_de("x" * 40 + "\n" + "y" * 100, random.Random(1))
    assert "".join(t.texto for t in trozos) == "x" * 40 + "\n" + "y" * 100
    assert all(t.tecleado for t in trozos if "\n" in t.texto)


def test_el_chat_recordado_sobrevive_a_reiniciar(tmp_path, monkeypatch):
    """Al arrancar se cargan también los chats no cifrados (antes solo /messages/e2ee/t/…); lo de fuera, no."""
    import json

    (tmp_path / "chats.json").write_text(json.dumps({"cifrados": {
        "123": f"{B}/messages/t/123/", "124": f"{B}/messages/e2ee/t/77/", "125": "https://otro.example/messages/t/1",
        "126": f"{B}/profile.php?id=126"}}), encoding="utf-8")
    monkeypatch.setattr(chat, "_archivo_chats", lambda: tmp_path / "chats.json")
    monkeypatch.setattr(chat, "_CIFRADOS", {})
    monkeypatch.setattr(chat, "_LEIDO", False)
    chat._leer_recuerdos()
    assert chat._CIFRADOS == {"123": f"{B}/messages/t/123/", "124": f"{B}/messages/e2ee/t/77/"}


def test_aviso_no_entregado_tras_enviar_es_cerrado(hacer):
    """Sin recargar: si Facebook pone «no se entregó» debajo de nuestro mensaje, la persona no recibe (cerrado)."""
    ctx = hacer(**{"123": Persona("123", "Ana López", modo="no_entrega")})
    assert enviar(ctx, "123", "hola", marca="m", chat_url="/messages/t/123").estado == "cerrado"
    assert len(ctx.visitadas) == 1


def test_aviso_vas_demasiado_rapido_para_el_perfil(hacer):
    from bot.agente.pantallas import AvisoFacebook
    from bot.agente.selectores import AVISOS_CHAT

    rapido = AVISOS_CHAT["demasiado_rapido"][0]
    ctx = hacer(**{"123": Persona("123", "Ana López", modo="aviso", aviso_texto=rapido)})
    with pytest.raises(AvisoFacebook) as e:
        enviar(ctx, "123", "hola", marca="m", chat_url="/messages/t/123")
    assert e.value.clase == "demasiado_rapido"


def test_con_la_ventanita_nunca_escribe_en_la_caja_de_un_comentario(hacer):
    """Revisión de la fase 2: «Message» abre la ventanita sin cambiar de dirección y el perfil tiene una caja de
    comentario en la página. El DM va en la ventanita; la caja del comentario no se toca (sería un comentario público)."""
    ctx = hacer(**{"123": Persona("123", "Ana López", perfil_ventanita=True, perfil_caja_comentario=True)})
    r = enviar(ctx, "123", "hola desde la ventanita", marca="m")
    assert r.estado == "enviado" and [e["texto"] for e in ctx.enviados] == ["hola desde la ventanita"]
    caja = ctx.pagina.locator('[role="main"] [role="textbox"][aria-label="Escribe un comentario"]')
    assert caja.inner_text() == ""


# ---------------------------------------------------------------- contracts/agente-vps.md: `chat` en `enviar_dm`


def _ejecutor(ctx, tmp_path):
    from bot.agente.ejecutor import Ejecutor

    ej = Ejecutor(abrir_pantallas=lambda: ctx.pantallas, carpeta=tmp_path)
    ej.cuenta_id = "100"
    return ej


def _dm(**datos):
    from bot.agente.trabajos import Trabajo

    return Trabajo(1, "enviar_dm", {"numero": "123", "texto": "hola", "marca": "m", **datos}, 175)


def test_enviar_dm_con_chat_va_directo_y_lo_devuelve(fb_falso, tmp_path):
    r = _ejecutor(fb_falso, tmp_path).hacer(_dm(numero="999", chat="/messages/t/999"), lambda: None)
    assert fb_falso.visitadas == ["https://www.facebook.com/messages/t/999"]
    assert r["ok"] is True and r["chat"] == "/messages/t/999"
    assert [e["texto"] for e in fb_falso.enviados] == ["hola"]


def test_enviar_dm_sin_chat_va_por_el_perfil_y_devuelve_el_chat(fb_falso, tmp_path):
    r = _ejecutor(fb_falso, tmp_path).hacer(_dm(), lambda: None)
    assert fb_falso.pulsados[-2:] == ["Message", "Enter"]
    assert r["ok"] is True and r["chat"] == "/messages/t/123/"
