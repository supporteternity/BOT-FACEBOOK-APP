"""Auditoría del 17 dic, lado del agente (A1-A10). Sin navegador ni internet: pantallas con dobles mínimos."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from test_agente import DM, carpeta, dm_ok, hacer_agente, vps  # noqa: F401 — fixtures

from bot.agente.pantallas import chat, comentarios, lectura_directa
from bot.agente.pantallas.comentarios import OtraPublicacion
from bot.agente.pantallas.comun import Contexto

B = "https://www.facebook.com"


class TimeoutPlaywright(Exception):
    """Como `patchright.sync_api.TimeoutError` (es un Error normal, no NavegadorCerrado)."""


class _Pagina:
    def __init__(self, url="about:blank"):
        self.url = url

    def wait_for_timeout(self, _ms):
        pass


def _ctx(url="about:blank") -> Contexto:
    nav = SimpleNamespace(pagina=_Pagina(url), captura=lambda *_: (_ for _ in ()).throw(OSError("sin captura")))
    return Contexto(nav=nav, cuenta_id="100", revisar=lambda: None)


# ---------------------------------------------------------------- A1: timeout de Playwright al abrir el comentario


def test_a1_timeout_al_abrir_el_comentario_llega_a_la_comprobacion_45(monkeypatch):
    def abrir(ctx, url, cid):
        ctx.pagina.url = f"{B}/reel/6"  # el visor acabó en otro reel
        raise TimeoutPlaywright("Page.goto: Timeout 20000ms exceeded")

    monkeypatch.setattr(comentarios, "_abrir_comentario", abrir)
    with pytest.raises(OtraPublicacion):  # → otra_publicacion: el VPS no manda el DM
        comentarios.responder(_ctx(), f"{B}/reel/5", "345", "hola", "Juan")


def test_a1_navegador_caido_sigue_subiendo(monkeypatch):
    def abrir(*_):
        raise TimeoutPlaywright("Target page, context or browser has been closed")

    monkeypatch.setattr(comentarios, "_abrir_comentario", abrir)
    with pytest.raises(TimeoutPlaywright):
        comentarios.responder(_ctx(), f"{B}/reel/5", "345", "hola", "Juan")


# ---------------------------------------------------------------- A2: plan B de la lectura y el visor que salta


class _Escucha:
    def __init__(self, *_):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def nuevos(self):
        return []


def test_a2_lectura_con_chrome_descarta_si_el_visor_paso_a_otro_reel(monkeypatch):
    """La guarda §44.1 sigue en el plan B; desde P11 (18 dic) un reel ni siquiera llega a abrirse (ver el test de abajo).
    Aquí la URL pedida no parece un reel (`/videos/5`), pero Facebook la abre como reel y luego salta a otro."""
    monkeypatch.setattr(lectura_directa, "leer_directo", lambda *_: None)
    monkeypatch.setattr(comentarios, "Escucha", _Escucha)
    monkeypatch.setattr(comentarios, "_no_disponible", lambda ctx: False)
    monkeypatch.setattr(comentarios, "_abrir_panel_reel", lambda ctx, url: setattr(ctx.pagina, "url", f"{B}/reel/6"))
    monkeypatch.setattr(comentarios, "json_inicial", lambda ctx: [])
    monkeypatch.setattr(comentarios, "articulos", lambda ctx: [
        {"enlaces": [f"{B}/reel/6?comment_id=600", f"{B}/profile.php?id=1600"], "texto": "hola"}])
    monkeypatch.setattr(comentarios, "_id_de_articulo", lambda art: ("600", None))
    monkeypatch.setattr(comentarios, "ESPERA_CARGA_MS", 0)
    ctx = _ctx()
    ctx.ir = lambda url: setattr(ctx.pagina, "url", url)
    monkeypatch.setattr(comentarios, "id_reel", lambda url: "5" if url.endswith("/videos/5") else
                        ("6" if "/reel/6" in url else None))
    with pytest.raises(comentarios.ErrorPantalla, match="otra publicación"):
        comentarios.leer(ctx, f"{B}/videos/5", set())


def test_p11_reel_sin_lectura_directa_no_abre_el_visor(monkeypatch):
    """Cristian, 18 dic (P11): si la lectura directa falla en un reel, no se abre el visor: se salta y se avisa."""
    monkeypatch.setattr(lectura_directa, "leer_directo", lambda *_: None)
    ctx = _ctx()
    visitadas = []
    ctx.ir = visitadas.append
    r = comentarios.leer(ctx, f"{B}/reel/5", set())
    assert r["origen"] == "reel_saltado" and r["comentarios"] == [] and visitadas == []


# ---------------------------------------------------------------- A3: Chrome muere a mitad de un trabajo


def test_a3_target_closed_cierra_el_navegador(vps, carpeta):  # noqa: F811
    def muere(t, pulsar):
        raise RuntimeError("Locator.click: Target page, context or browser has been closed")

    ag, ej = hacer_agente(vps, carpeta, {"enviar_dm": muere})
    vps.encargar(1, "enviar_dm", DM)
    ag.vuelta()
    assert ej.cerrado == 1  # el siguiente trabajo abre Chrome de nuevo


def test_a3_un_fallo_normal_no_cierra_el_navegador(vps, carpeta):  # noqa: F811
    def falla(t, pulsar):
        raise RuntimeError("Locator.click: Timeout 10000ms exceeded")

    ag, ej = hacer_agente(vps, carpeta, {"enviar_dm": falla})
    vps.encargar(1, "enviar_dm", DM)
    ag.vuelta()
    assert ej.cerrado == 0


# ---------------------------------------------------------------- A4: el diario no deja apuntar el resultado


def test_a4_resultado_se_entrega_aunque_el_diario_falle(vps, carpeta, monkeypatch):  # noqa: F811
    from bot.agente.diario import ErrorDiario

    ag, _ej = hacer_agente(vps, carpeta, {"enviar_dm": dm_ok})

    def roto(*_):
        raise ErrorDiario("disco lleno")

    monkeypatch.setattr(ag.diario, "resultado", roto)
    vps.encargar(1, "enviar_dm", DM)
    ag.vuelta()
    assert vps.resultados[1]["ok"] is True  # el ok de verdad, no un tras_enviar inventado después


# ---------------------------------------------------------------- A5: Facebook redirige el vídeo a /reel/ o /watch


@pytest.mark.parametrize(("pedida", "abierta", "vale"), [
    (f"{B}/5", f"{B}/reel/5/?comment_id=345", True),
    (f"{B}/salvaje/videos/5", f"{B}/watch/?v=5", True),
    (f"{B}/salvaje/videos/5", f"{B}/reel/5", True),
    (f"{B}/5", f"{B}/reel/6", False),  # otro reel: nunca
    (f"{B}/salvaje/videos/5", f"{B}/reel/6", False),
    (f"{B}/reel/5", f"{B}/reel/6", False),
])
def test_a5_mismo_numero_tras_redirigir_a_reel_es_la_misma_publicacion(pedida, abierta, vale, monkeypatch):
    monkeypatch.setattr(comentarios, "_articulo_por_id", lambda ctx, cid: SimpleNamespace(count=lambda: 1))
    assert comentarios._en_la_publicacion(SimpleNamespace(pagina=_Pagina(abierta)), pedida, "345") is vale


# ---------------------------------------------------------------- A6: un DM viejo con el mismo texto


def test_a6_aviso_de_un_dm_viejo_no_cuenta_para_el_nuevo(monkeypatch):
    texto = "Hola Ana, aquí tienes la información"
    viejo = [chat.Mensaje(True, texto, aviso="Este mensaje no se entregó. No puede recibir mensajes")]
    monkeypatch.setattr(chat, "_leer_recuerdos", lambda: None)
    monkeypatch.setattr(chat, "_guardar_recuerdos", lambda: None)
    monkeypatch.setattr(chat, "ir_y_cerrar", lambda ctx, url: setattr(ctx.pagina, "url", url))
    editor = SimpleNamespace(inner_text=lambda: "")
    monkeypatch.setattr(chat, "_editor_dm", lambda ctx, n: editor)
    monkeypatch.setattr(chat, "teclear_por_trozos", lambda *a, **k: None)
    monkeypatch.setattr(chat, "escrito_bien", lambda *_: True)
    monkeypatch.setattr(chat, "pulsar_intro", lambda ctx: None)
    monkeypatch.setattr(chat, "leer_mensajes", lambda ctx: list(viejo))  # el nuevo aún no se pinta
    r = chat.enviar(_ctx(), "111", texto, chat_url="/messages/e2ee/t/999")
    assert r.estado == "enviado" and r.firma is None


# ---------------------------------------------------------------- A8: la lectura directa da latidos al vigilante


def test_a8_lectura_directa_da_un_latido_por_peticion(monkeypatch):
    from bot.agente import vigilante

    latidos = []
    monkeypatch.setattr(vigilante, "latido", lambda: latidos.append(1))
    html = ('"DTSGInitialData",[],{"token":"t"}'
            'FBUnifiedVideoFeedbackRightRailWithCommentPreloadingQuery_facebookRelayOperation",[],'
            '(function(a,b){e.exports="77"')

    class R:
        ok, status = True, 200

        def __init__(self, texto):
            self._t = texto

        def text(self):
            return self._t

    http = SimpleNamespace(get=lambda *a, **k: R(html), post=lambda *a, **k: R("{}"))
    monkeypatch.setattr(lectura_directa, "_http", lambda ctx: http)
    lectura_directa._DOC_IDS.clear()
    lectura_directa.leer_directo(SimpleNamespace(cuenta_id="1", carga_ms=1000), f"{B}/reel/5", set())
    assert len(latidos) >= 2  # la página y la consulta


# ---------------------------------------------------------------- A10: el docstring del bucle


def test_a10_docstring_del_bucle_ya_no_habla_de_recargar():
    from bot.agente import bucle

    assert "tras recargar el chat" not in bucle.__doc__


# ---------------------------------------------------------------- A7: «Message» abre el chat de OTRA persona


def _enviar_por_message(monkeypatch, persona, recordados):
    escritos, intros = [], []
    monkeypatch.setattr(chat, "_leer_recuerdos", lambda: None)
    monkeypatch.setattr(chat, "_guardar_recuerdos", lambda: None)
    monkeypatch.setattr(chat, "_CIFRADOS", recordados)
    monkeypatch.setattr(chat, "_por_message", lambda ctx, n, a: setattr(ctx.pagina, "url", f"{B}/messages/t/555/"))
    monkeypatch.setattr(chat, "ir_y_cerrar", lambda ctx, url: setattr(ctx.pagina, "url", url))
    monkeypatch.setattr(chat, "_editor_dm", lambda ctx, n: SimpleNamespace(inner_text=lambda: ""))
    monkeypatch.setattr(chat, "persona_del_chat", lambda ctx: persona)
    monkeypatch.setattr(chat, "teclear_por_trozos", lambda *a, **k: escritos.append(a[2]))
    monkeypatch.setattr(chat, "escrito_bien", lambda *_: True)
    monkeypatch.setattr(chat, "pulsar_intro", lambda ctx: intros.append(1))
    monkeypatch.setattr(chat, "leer_mensajes", lambda ctx: [])
    return escritos, intros


def test_a7_chat_de_otra_persona_no_se_escribe_ni_se_recuerda(monkeypatch):
    recordados = {"111": f"{B}/messages/t/555/"}  # recordado por error de otra vez
    escritos, intros = _enviar_por_message(monkeypatch, "999", recordados)
    with pytest.raises(chat.ChatSinConfirmar):
        chat.enviar(_ctx(), "111", "Hola Ana")
    assert escritos == [] and intros == [] and "111" not in recordados


def test_a7_chat_de_la_persona_se_envia_y_se_recuerda(monkeypatch):
    recordados = {}
    escritos, intros = _enviar_por_message(monkeypatch, "111", recordados)
    assert chat.enviar(_ctx(), "111", "Hola Ana").estado == "enviado"
    assert intros == [1] and recordados == {"111": f"{B}/messages/t/555/"}


def test_a7_sin_saber_de_quien_es_se_envia_como_antes(monkeypatch):
    recordados = {}  # p. ej. chat cifrado cuya cabecera no enlaza: C1, se escribe y se recuerda
    escritos, intros = _enviar_por_message(monkeypatch, None, recordados)
    assert chat.enviar(_ctx(), "111", "Hola Ana").estado == "enviado"
    assert intros == [1] and recordados == {"111": f"{B}/messages/t/555/"}
