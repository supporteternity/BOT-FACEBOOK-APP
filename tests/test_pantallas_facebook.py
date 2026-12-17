"""Pantallas del agente con Chrome real SIN ventana contra el «Facebook falso» (tests/falso_facebook.py).
Nada sale a internet: todo lo que no es www.facebook.com se corta, y www.facebook.com lo contesta el falso.
Se saltan si no está Playwright (grupo `perfil`) o su Chrome. DISENO-PERFIL.md §3, §4 y §7."""

from __future__ import annotations

import os
import random
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright no está instalado (uv sync --group perfil)")

from falso_facebook import Comentario, FalsoFacebook, Msg, Persona, Publicacion
from vps_falso import VpsFalso

from bot.agente import navegador
from bot.agente.bucle import Agente
from bot.agente.diario import Diario
from bot.agente.ejecutor import Ejecutor
from bot.agente.pantallas import (
    AntesDeEnviar,
    AvisoFacebook,
    ChatSinConfirmar,
    ErrorPantalla,
    NoDisponible,
)
from bot.agente.pantallas.facebook import PantallasFacebook

# Sin tráfico de fondo de Chrome (actualizaciones, sincronización…): solo las páginas, y esas las corta el falso.
SIN_RED = ("--host-resolver-rules=MAP * ~NOTFOUND",  # ningún nombre se resuelve: lo que no conteste el falso, falla
           "--disable-background-networking", "--disable-component-update", "--disable-sync", "--no-pings",
           "--disable-domain-reliability", "--disable-client-side-phishing-detection")
B = "https://www.facebook.com"
MARCA = "utm_content=perfil-5"
TEXTO = "Hola Ana 👋 aquí tienes la info: https://salvaje.test/taller?utm_content=perfil-5"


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


def personas() -> dict[str, Persona]:
    lista = [
        Persona("111", "Ana López", alias="ana.lopez"),
        Persona("222", "Cerrada", modo="cerrados", historial=[Msg(False, "hola")]),
        Persona("333", "No Entrega", modo="no_entrega"),
        Persona("444", "Se Pierde", modo="se_pierde"),
        Persona("445", "Sin Eco", sin_eco=True),
        Persona("555", "Lenta", modo="lento", lento_ms=1_000, historial=[Msg(True, "Hola de antes " + MARCA)]),
        Persona("666", "Otra", modo="chat_de_otra"),
        Persona("777", "Bloqueada", modo="enlace_bloqueado"),
        Persona("778", "Rápida", modo="aviso", aviso_texto="Vas demasiado rápido. Inténtalo más tarde."),
        Persona("779", "Rara", modo="aviso", aviso_texto="No se envió. Algo salió mal."),
        Persona("888", "Pin", modo="pin"),
        Persona("900", "Escribió Primero", solicitud=True, historial=[Msg(False, "info por favor")]),
        Persona("901", "Ya Tiene", historial=[Msg(True, "Te mandé esto " + MARCA)]),
        Persona("902", "Con Aviso", historial=[Msg(True, "Te mandé esto " + MARCA, "No se pudo enviar")]),
        Persona("903", "Vanidosa", alias="vani.dosa", cabecera_alias=True),
        Persona("950", "Grupo Familia", grupo=True, historial=[Msg(False, "¿comemos el domingo?")]),
        Persona("960", "Amiga", historial=[Msg(False, "mi número es 801 555 0101")]),
        # Chats cifrados (calibración 11 dic): la dirección lleva el número del CHAT, no el de la persona.
        Persona("970", "Cifrada", hilo="5550970", historial=[Msg(False, "mi número es 801 555 0199")]),
        Persona("971", "Cifrada Alias", alias="cifrada.alias", cabecera_alias=True, hilo="5550971",
                historial=[Msg(False, "hola, info")]),
        Persona("972", "Nueva Cifrada", hilo="5550972"),
        Persona("973", "Antes Del Cifrado", hilo="5550973", antes_del_cifrado=True),
        Persona("974", "Continue Tardio", hilo="5550974", antes_del_cifrado=True, continue_tarde_ms=1_500),
        Persona("978", "Viejo Terco", hilo="5550978", antes_del_cifrado=True, continue_una_vez=True),
        Persona("975", "Chuyito Gaytansito", hilo="5550975", antes_del_cifrado=True, nuevo_mensaje=True),
        Persona("976", "Gesid Ortiz", hilo="5550976", antes_del_cifrado=True, nuevo_mensaje=True, modo="cerrados"),
        Persona("977", "Jose Carrillo", hilo="5550977", antes_del_cifrado=True, nuevo_mensaje=True,
                nombre_en_nuevo="Otra Persona"),
    ]
    return {p.numero: p for p in lista}


def publicaciones() -> dict[str, Publicacion]:
    comentarios = [Comentario(str(9000 + i), str(1000 + i), f"Persona {i}", f"info {i}", relevante=i in (8, 2))
                   for i in range(8, 0, -1)]  # del más nuevo (9008) al más viejo (9001)
    comentarios.insert(3, Comentario(None, "1999", "Sin Id", "no tengo id"))
    comentarios.insert(4, Comentario("9100", None, "Solo Alias", "info", alias="solo.alias"))
    con_respuesta = Comentario("9200", "1200", "Ya Atendida", "info",
                               respuestas=[Comentario("9201", "100", "Salvaje", "Ya te lo mandé, revisa tus mensajes")])
    return {
        "5": Publicacion("5", comentarios + [con_respuesta]),
        "6": Publicacion("6", [Comentario("9300", "1300", "Corta", "info")], respuestas="corta"),
        "7": Publicacion("7", [Comentario("9400", "1400", "No Guarda", "info")], respuestas="no_guarda"),
        "8": Publicacion("8", [Comentario("9500", "1500", "Spam", "info")], respuestas="rechaza"),
        "9": Publicacion("9", [Comentario("9600", "1600", "Cerrada", "info")], cerrada=True),
        "10": Publicacion("10", [], borrada=True),
        "11": Publicacion("11", [], reel=True),
        "12": Publicacion("12", [Comentario("9700", "1700", "Del Reel", "info reel")], reel=True,
                          panel_cerrado=True),
        "13": Publicacion("13", [Comentario("9800", "1800", "En Reel Ajeno", "info")], reel=True,
                          panel_cerrado=True, dueno="555000"),
        "14": Publicacion("14", [Comentario("9900", "1900", "Del Reel Lento", "info")], reel=True,
                          panel_cerrado=True, carga_foco_ms=1_200),
        "15": Publicacion("15", [Comentario("9950", "1950", "Del Reel Terco", "info")], reel=True,
                          panel_cerrado=True, ignora_primer_clic=True),
    }


@pytest.fixture
def falso():
    return FalsoFacebook(personas=personas(), publicaciones=publicaciones())


@pytest.fixture
def fb(nav, falso):
    nav.contexto.unroute("**/*")
    falso.instalar(nav.contexto)
    p = PantallasFacebook(nav, random.Random(1), tecleo_ms=(1, 3), carga_ms=5_000, elemento_ms=2_000,
                          verificar_ms=2_000, asentar_ms=100)
    p.cuenta_id = "100"
    yield p
    nav.pagina.goto("about:blank")
    assert all("facebook.com" not in u.split("/")[2] for u in falso.bloqueados)


class Pulsar:
    """Hace de `antes_de_pulsar` (plazo + diario): cuenta las veces y puede negarse."""

    def __init__(self, negar: bool = False):
        self.veces, self.negar = 0, negar

    def __call__(self):
        if self.negar:
            raise AntesDeEnviar("plazo vencido")
        self.veces += 1


# ---------------------------------------------------------------- DM (§3.3)


def test_envia_dm_y_lo_confirma_tras_recargar(fb, falso):
    pulsar = Pulsar()
    envio = fb.enviar("111", TEXTO, MARCA, pulsar)
    assert envio.estado == "enviado" and len(envio.firma) == 32
    assert pulsar.veces == 1
    assert [e["texto"] for e in falso.enviados] == [TEXTO]
    assert sum(f"{B}/messages/t/111" in v for v in falso.visitas) >= 2  # se volvió a abrir el chat


def test_saltos_de_linea_no_envian_a_medias(fb, falso):
    texto = "Hola Ana\nMira esto: https://salvaje.test/?" + MARCA
    assert fb.enviar("111", texto, MARCA, Pulsar()).estado == "enviado"
    assert len(falso.enviados) == 1 and "Mira esto" in falso.enviados[0]["texto"]


def test_chat_cerrado_no_escribe(fb, falso):
    pulsar = Pulsar()
    assert fb.enviar("222", TEXTO, MARCA, pulsar).estado == "cerrado"
    assert falso.enviados == [] and pulsar.veces == 0


def test_ya_tiene_el_mensaje_de_esta_publicacion(fb, falso):
    pulsar = Pulsar()
    envio = fb.enviar("901", TEXTO, MARCA, pulsar)
    assert envio.estado == "ya_estaba" and envio.firma
    assert falso.enviados == [] and pulsar.veces == 0


def test_mensaje_previo_con_aviso_no_cuenta_como_enviado(fb, falso):
    assert fb.enviar("902", TEXTO, MARCA, Pulsar()).estado == "enviado"
    assert len(falso.enviados) == 1


def test_ya_estaba_con_chat_lento(fb, falso):
    assert fb.enviar("555", TEXTO, MARCA, Pulsar()).estado == "ya_estaba"
    assert falso.enviados == []


def test_no_entregado_es_cerrado_tras_pulsar(fb, falso):
    pulsar = Pulsar()
    assert fb.enviar("333", TEXTO, MARCA, pulsar).estado == "cerrado"
    assert pulsar.veces == 1 and len(falso.enviados) == 1


@pytest.mark.parametrize("numero", ["444", "445"])
def test_sale_pero_no_se_confirma_es_incierto(fb, falso, numero):
    """«se_pierde»: sale en pantalla y al recargar no está. «sin_eco»: no sale. Nunca se reenvía."""
    envio = fb.enviar(numero, TEXTO, MARCA, Pulsar())
    assert envio.estado == "no_confirmado"
    assert len(falso.enviados) == 1


@pytest.mark.parametrize("numero, clase", [("777", "contenido"), ("778", "demasiado_rapido"), ("779", "desconocido")])
def test_aviso_bajo_nuestro_mensaje_para(fb, falso, numero, clase):
    with pytest.raises(AvisoFacebook) as e:
        fb.enviar(numero, TEXTO, MARCA, Pulsar())
    assert e.value.clase == clase
    assert e.value.captura and Path(e.value.captura).is_file()
    assert navegador.copia_para_correo(Path(e.value.captura)).is_file()  # la borrosa, la única que sale
    assert len(falso.enviados) == 1


@pytest.mark.parametrize("numero", ["666", "950"])
def test_chat_que_no_es_de_esa_persona_no_se_escribe(fb, falso, numero):
    pulsar = Pulsar()
    with pytest.raises(ChatSinConfirmar):
        fb.enviar(numero, TEXTO, MARCA, pulsar)
    assert falso.enviados == [] and pulsar.veces == 0


def test_pin_de_chats_cifrados_para_antes_de_escribir(fb, falso):
    with pytest.raises(AvisoFacebook) as e:
        fb.enviar("888", TEXTO, MARCA, Pulsar())
    assert e.value.clase == "desconocido"
    assert falso.enviados == []


def test_solicitud_se_acepta_solo_con_aceptar(fb, falso):
    assert fb.enviar("900", TEXTO, MARCA, Pulsar()).estado == "enviado"
    assert falso.aceptadas == ["900"] and falso.pulsados_mal == []


def test_si_antes_de_pulsar_se_niega_no_sale_nada(fb, falso):
    with pytest.raises(AntesDeEnviar):
        fb.enviar("111", TEXTO, MARCA, Pulsar(negar=True))
    assert falso.enviados == []


def test_alias_a_numero(fb):
    assert fb.numero_de("ana.lopez") == "111"
    with pytest.raises(NoDisponible):
        fb.numero_de("nadie.aqui")


def test_cabecera_con_alias(fb, falso):
    with pytest.raises(ChatSinConfirmar):
        fb.enviar("903", TEXTO, MARCA, Pulsar())
    assert fb.enviar("903", TEXTO, MARCA, Pulsar(), alias="vani.dosa").estado == "enviado"
    assert len(falso.enviados) == 1


def test_dm_ya_enviado(fb):
    assert fb.dm_ya_enviado("901", MARCA) is True
    assert fb.dm_ya_enviado("902", MARCA) is False  # el nuestro tiene aviso: no llegó
    assert fb.dm_ya_enviado("111", MARCA) is False
    assert fb.dm_ya_enviado("666", MARCA) is None  # no se puede confirmar el chat
    assert fb.dm_ya_enviado("111", "") is None  # sin marca no se puede saber


# ---------------------------------------------------------------- respuesta pública (§3.4)


def test_responde_borrando_la_mencion(fb, falso):
    pulsar = Pulsar()
    r = fb.responder(f"{B}/5", "9008", "Ya te lo mandé, revisa tus mensajes", pulsar)
    assert r["via"] == "respuesta" and r["respuesta_id"]
    assert [p["texto"] for p in falso.publicados] == ["Ya te lo mandé, revisa tus mensajes"]
    assert pulsar.veces == 1


def test_respuesta_cortada_no_se_repite(fb, falso):
    """Plan 2.0 (C5): sin respuesta del servidor ya no se recarga la página: queda publicada, sin id, una vez."""
    r = fb.responder(f"{B}/6", "9300", "Ya te lo mandé", Pulsar())
    assert r == {"respuesta_id": None, "via": "respuesta", "existe": True} and len(falso.publicados) == 1


def test_respuesta_que_no_se_ve_queda_sin_id(fb, falso):
    r = fb.responder(f"{B}/7", "9400", "Ya te lo mandé", Pulsar())
    assert r["respuesta_id"] is None and r["via"] == "respuesta" and len(falso.publicados) == 1


def test_respuesta_rechazada_como_spam_para(fb):
    with pytest.raises(AvisoFacebook) as e:
        fb.responder(f"{B}/8", "9500", "Ya te lo mandé", Pulsar())
    assert e.value.clase == "restringido"


@pytest.mark.parametrize("url, cid", [(f"{B}/10", "1"), (f"{B}/5", "123456"), (f"{B}/9", "9600")])
def test_comentario_no_disponible(fb, falso, url, cid):
    """Plan 2.0 (§4.3.0): ya no está → `existe = False` (el VPS no manda el DM) y nada publicado."""
    pulsar = Pulsar()
    r = fb.responder(url, cid, "Ya te lo mandé", pulsar)
    assert r["existe"] is False and falso.publicados == [] and pulsar.veces == 0


def test_ya_respondido(fb):
    assert fb.ya_respondido(f"{B}/5", "9200") is True
    assert fb.ya_respondido(f"{B}/5", "9007") is False
    assert fb.ya_respondido(f"{B}/10", "1") is None
    fb.responder(f"{B}/5", "9007", "Ya te lo mandé", Pulsar())
    assert fb.ya_respondido(f"{B}/5", "9007") is True


def test_estado_comentario_dice_si_el_comentario_esta_en_su_publicacion(fb):
    """CONTRATOS §44.5 b: el VPS lo mira antes del DM. Uno de otra publicación (16 dic: de otro reel) → False."""
    assert fb.estado_comentario(f"{B}/5", "9200") == (True, True)
    assert fb.estado_comentario(f"{B}/5", "9007")[1] is True
    assert fb.estado_comentario(f"{B}/5", "9700") == (None, False)  # es del reel 12: aquí no está
    assert fb.estado_comentario(f"{B}/reel/12", "9200") == (None, False)  # y al revés, en un reel
    assert fb.estado_comentario(f"{B}/10", "1") == (None, False)  # «Este contenido no está disponible»
    assert fb.estado_comentario(f"{B}/reel/12", "9700")[1] is True


# ---------------------------------------------------------------- leer comentarios (§3.1)


def test_lee_todos_los_comentarios_hasta_uno_conocido(fb):
    r = fb.leer_comentarios(f"{B}/5", {"9005"}, completo=False)
    ids = [c["id"] for c in r["comentarios"]]
    assert r["filtro"] is True and r["conocido"] is True and r["origen"] == "chrome"
    assert {"9008", "9007", "9006", "9005"} <= set(ids)  # con «Más relevantes» solo saldrían 9008 y 9002
    assert "9001" not in ids  # paró al llegar a uno conocido


def test_lee_aunque_facebook_cambie_el_nombre_de_la_consulta(fb, falso):
    # Auditoría 2 dic: con un nombre interno que no está en la lista, antes no leía nada por JSON.
    falso.op_lista = "CometUFICommentsProviderPaginationQuery"
    r = fb.leer_comentarios(f"{B}/5", {"9005"}, completo=False)
    assert r["origen"] == "chrome" and {"9008", "9007", "9006", "9005"} <= {c["id"] for c in r["comentarios"]}
    assert all(c["fecha"] for c in r["comentarios"])  # con fecha: no se saltan como «anteriores»


def test_lee_los_comentarios_que_ya_vienen_en_la_pagina(fb, falso):
    # Auditoría 2 dic: los primeros comentarios vienen dentro del HTML, no por /api/graphql/.
    falso.inicial_en_html = True
    r = fb.leer_comentarios(f"{B}/5", set(), completo=False)
    assert r["origen"] == "chrome"
    primeros = {c["id"] for c in r["comentarios"]}
    assert len(primeros) >= 3 and all(c["fecha"] for c in r["comentarios"])


def test_repaso_completo_y_formato(fb):
    r = fb.leer_comentarios(f"{B}/5", {"9005"}, completo=True)
    por_id = {c["id"]: c for c in r["comentarios"]}
    assert set(por_id) >= {f"{9000 + i}" for i in range(1, 9)} | {"9100", "9200"}
    assert r["fin"] is True
    assert None not in por_id  # el comentario sin id no se devuelve (nunca se inventa uno)
    assert por_id["9003"] == {"id": "9003", "autor_id": "1003", "autor_nombre": "Persona 3", "autor_alias": None,
                              "texto": "info 3", "fecha": 1_764_000_000, "respuesta_a": None}
    assert por_id["9100"]["autor_id"] is None and por_id["9100"]["autor_alias"] == "solo.alias"


def test_pide_mas_recientes_y_no_todos_los_comentarios(fb, falso):
    # CONTRATOS §15.6: «Todos los comentarios» pone primero los relevantes; solo «Más recientes» va por fecha.
    r = fb.leer_comentarios(f"{B}/5", {"9005"}, completo=False)
    assert r["filtro"] is True
    assert fb.nav.pagina.locator("#filtro").inner_text() == "Más recientes"
    assert "recientes" in falso.ordenes and "todos" not in falso.ordenes


def test_los_relevantes_del_html_no_sirven_para_dejar_de_leer(fb, falso):
    # Auditoría 7 dic: el HTML trae los «más relevantes» (9008 y 9002). Antes, con 9002 conocido, se paraba ahí
    # mismo y se perdían 9007…9003. Ahora se espera a la lista de «Más recientes».
    falso.inicial_en_html = falso.inicial_relevantes = True
    r = fb.leer_comentarios(f"{B}/5", {"9002"}, completo=False)
    ids = {c["id"] for c in r["comentarios"]}
    assert r["filtro"] is True and r["conocido"] is True
    assert {"9007", "9006", "9005", "9004", "9003"} <= ids


def test_sin_filtro_puesto_se_lee_todo(fb, falso):
    # Si «Más recientes» no queda puesto, parar en uno conocido podría dejar fuera comentarios: se lee como completo.
    falso.inicial_en_html = True  # sin botón de filtro, y el HTML ya trae la primera página
    r = fb.leer_comentarios(f"{B}/5", {"9008"}, completo=False)
    ids = {c["id"] for c in r["comentarios"]}
    assert r["filtro"] is False and r["fin"] is True
    assert {f"{9000 + i}" for i in range(1, 9)} <= ids


def test_sin_mas_recientes_en_el_menu_se_lee_todo(fb, falso):
    falso.sin_recientes = True
    r = fb.leer_comentarios(f"{B}/5", {"9008"}, completo=False)
    assert r["filtro"] is False
    # CONTRATOS §40 (cambia la regla de antes): «Todos los comentarios» es el plan B; no va por fecha: se lee todo.
    assert r["orden"] == "todos" and r["fin"] is True


# ---------------------------------------------------------------- respuestas propias con alias (§15.1)


@pytest.fixture
def fb_alias(nav, falso, tmp_path):
    """La cuenta tiene alias: sus respuestas salen como facebook.com/salvaje.oficial. Carpeta del agente nueva (sin
    alias guardado)."""
    falso.alias_cuenta = "salvaje.oficial"
    falso.publicaciones["5"].comentarios.append(Comentario(
        "9700", "1700", "Con Alias", "info",
        respuestas=[Comentario("9701", None, "Salvaje", "Ya te lo mandé, revisa tus mensajes", alias="salvaje.oficial")]))
    falso.publicaciones["5"].comentarios.append(Comentario(
        "9800", "1800", "Otra", "info",
        respuestas=[Comentario("9801", None, "Ana López", "yo también quiero", alias="ana.lopez")]))
    nav.contexto.unroute("**/*")
    falso.instalar(nav.contexto)
    p = PantallasFacebook(nav, random.Random(1), tecleo_ms=(1, 3), carpeta=tmp_path, carga_ms=5_000,
                          elemento_ms=2_000, verificar_ms=2_000, asentar_ms=100)
    p.cuenta_id = "100"
    yield p
    nav.pagina.goto("about:blank")


def test_ya_respondido_reconoce_las_respuestas_propias_por_alias(fb_alias, falso, tmp_path):
    assert fb_alias.ya_respondido(f"{B}/5", "9700") is True
    assert fb_alias.ya_respondido(f"{B}/5", "9800") is False  # la respuesta es de otra persona con alias
    assert fb_alias.alias_propio() == "salvaje.oficial"
    assert "salvaje.oficial" in (tmp_path / "cuenta_alias.json").read_text(encoding="utf-8")
    visitas_perfil = [u for u in falso.visitas if "profile.php?id=100" in u]
    assert len(visitas_perfil) == 1  # se averiguó una sola vez


def test_sin_saber_el_alias_ya_respondido_no_dice_que_no(fb_alias, monkeypatch):
    from bot.agente.pantallas import perfil

    monkeypatch.setattr(perfil, "alias_de_cuenta", lambda ctx, numero: None)  # no se pudo averiguar
    assert fb_alias.ya_respondido(f"{B}/5", "9700") is None
    assert fb_alias.ya_respondido(f"{B}/5", "9800") is None  # una respuesta con alias podría ser nuestra
    assert fb_alias.ya_respondido(f"{B}/5", "9007") is False  # sin respuestas: se sabe


def test_respuesta_con_alias_se_publica_una_vez(fb_alias, falso):
    falso.publicaciones["6"].comentarios[0].respuestas = []
    r = fb_alias.responder(f"{B}/6", "9300", "Ya te lo mandé", Pulsar())
    assert r["via"] == "respuesta" and len(falso.publicados) == 1
    assert falso.publicaciones["6"].comentarios[0].respuestas[0].alias == "salvaje.oficial"


def test_un_reel_nuevo_entra_aunque_la_biografia_tenga_muchas_publicaciones(fb, falso):
    """Registro del cliente (14 dic): ningún reel nuevo entraba desde el 13 dic. Se juntaban la biografía y la
    pestaña de reels y se cortaba en 30: con 30 enlaces en la biografía, los reels (al final) no entraban nunca.
    Ahora los reels van primero y cada página tiene su propio tope (CONTRATOS §32)."""
    for i in range(40):
        falso.publicaciones[str(500 + i)] = Publicacion(str(500 + i))
    falso.publicaciones["900"] = Publicacion("900", reel=True)
    pubs = fb.leer_publicaciones("100", reels=True)
    ids = [p["id"] for p in pubs]
    assert "900" in ids and next(p for p in pubs if p["id"] == "900")["tipo"] == "reel"
    assert len(ids) == len(set(ids))


def test_publicacion_borrada_no_disponible(fb):
    with pytest.raises(NoDisponible):
        fb.leer_comentarios(f"{B}/10", set(), completo=False)


def test_publicaciones_y_notificaciones(fb):
    pubs = fb.leer_publicaciones("100", reels=True)
    assert {p["id"] for p in pubs} == {"5", "6", "7", "8", "9", "10", "11", "12", "13", "14", "15"}
    assert next(p for p in pubs if p["id"] == "11")["tipo"] == "reel"
    notis = fb.leer_notificaciones()
    assert "5" in {n["id"] for n in notis} and "1" not in {n["id"] for n in notis}  # «le gusta» no cuenta
    assert "12" in {n["id"] for n in notis}  # un reel comentado (enlace /reel/<id>/?notif_id=…)
    # CONTRATOS §30: la firma es el notif_id del aviso; «tu publicación» → propia. La leyenda citada («Comenta
    # VENTAS») de un «le gusta» no lo convierte en comentario (lo de arriba: "1" no sale).
    assert all(n["firma"] == "1" and n["tuya"] is True for n in notis)


# ---------------------------------------------------------------- bandeja (§3.5)


def _chats(r):
    return {c["numero"]: c for c in r["chats"]}


def test_bandeja_lee_chats_y_solicitudes_sin_aceptar(fb, falso):
    recuerdo: dict = {}
    r = fb.leer_bandeja({}, recuerdo, 15)
    chats = _chats(r)
    assert chats["900"]["solicitud"] is True and chats["900"]["mensajes"][0]["texto"] == "info por favor"
    assert chats["960"]["mensajes"][0]["texto"] == "mi número es 801 555 0101"
    assert {"numero": "950", "motivo": "sin_confirmar"} in r["saltados"]  # grupo: no se lee
    assert falso.aceptadas == [] and falso.pulsados_mal == []
    assert recuerdo["960"]["firma"] == chats["960"]["firma_ultima"]


def test_bandeja_con_firmas_al_dia_no_abre_chats(fb, falso):
    recuerdo: dict = {}
    r = fb.leer_bandeja({}, recuerdo, 15)
    firmas = {n: c["firma_ultima"] for n, c in _chats(r).items()}
    falso.visitas.clear()
    r2 = fb.leer_bandeja(firmas, recuerdo, 15)
    assert r2["chats"] == [] and r2["saltados"] == []
    assert [v for v in falso.visitas if v.rstrip("/")[-1].isdigit()] == []  # no se abrió ningún chat


def test_bandeja_resultado_perdido_trae_lo_mismo_otra_vez(fb):
    """El VPS no guardó la lectura (resultado perdido): sus firmas siguen viejas → se vuelve a leer igual."""
    recuerdo: dict = {}
    r1 = fb.leer_bandeja({}, recuerdo, 15)
    r2 = fb.leer_bandeja({}, recuerdo, 15)
    assert _chats(r1)["960"]["mensajes"] == _chats(r2)["960"]["mensajes"]


def test_bandeja_devuelve_solo_lo_posterior(fb, falso):
    recuerdo: dict = {}
    firmas = {n: c["firma_ultima"] for n, c in _chats(fb.leer_bandeja({}, recuerdo, 15)).items()}
    falso.personas["960"].historial.append(Msg(False, "y mi correo es ana@ejemplo.test"))
    chats = _chats(fb.leer_bandeja(firmas, recuerdo, 15))
    assert [m["texto"] for m in chats["960"]["mensajes"]] == ["y mi correo es ana@ejemplo.test"]
    assert chats["960"]["firma_encontrada"] is True


# ---------------------------------------------------------------- vigía en el navegador (§4)


def test_checkpoint_para(fb, falso):
    falso.aviso = "checkpoint"
    with pytest.raises(AvisoFacebook) as e:
        fb.enviar("111", TEXTO, MARCA, Pulsar())
    assert e.value.clase == "verificacion" and falso.enviados == []
    assert "/checkpoint/" in fb.nav.pagina.url  # la página se deja tal cual para la persona


def test_captcha_para(fb, falso):
    falso.aviso = "captcha"
    with pytest.raises(AvisoFacebook) as e:
        fb.leer_notificaciones()
    assert e.value.clase == "captcha"


def test_sin_sesion_y_otra_cuenta(fb, falso, nav):
    falso.sesion = "555"
    falso.poner_sesion(nav.contexto)
    with pytest.raises(AvisoFacebook) as e:
        fb.dm_ya_enviado("111", MARCA)
    assert e.value.clase == "sesion_cerrada"
    falso.sesion = None
    falso.poner_sesion(nav.contexto)
    with pytest.raises(AvisoFacebook) as e:
        fb.leer_notificaciones()
    assert e.value.clase == "sesion_cerrada"
    assert fb.cuenta_en_sesion() is None


def test_con_la_pagina_activa_el_bot_es_la_pagina(fb, falso, nav):
    # 2 dic: el cliente entra y cambia a su Página de creador → el bot trabaja como la Página (cookie i_user).
    falso.pagina_activa = "6100"
    falso.poner_sesion(nav.contexto)
    try:
        assert fb.cuenta_en_sesion() == "6100"
    finally:
        falso.pagina_activa = None
        falso.poner_sesion(nav.contexto)
    assert fb.cuenta_en_sesion() == "100"


def test_cuenta_en_sesion_y_autoprueba(fb):
    assert fb.cuenta_en_sesion() == "100"
    bien, fallos = fb.autoprueba()
    assert bien, fallos
    assert fb.nav.pagina.url == "about:blank"


# ---------------------------------------------------------------- de punta a punta: VPS falso + agente + falso FB


def test_agente_de_punta_a_punta(fb, falso, tmp_path):
    vps = VpsFalso()
    ejecutor = Ejecutor(abrir_pantallas=lambda: fb, carpeta=tmp_path)
    agente = Agente(vps.cliente(), ejecutor, Diario(tmp_path), hay_internet=lambda: True)
    vps.encargar(1, "enviar_dm", {"numero": "perfil:111", "texto": TEXTO, "marca": MARCA, "cuenta_id": "100"})
    vps.encargar(2, "dm_ya_enviado", {"numero": "111", "marca": MARCA})
    vps.encargar(3, "responder", {"post_id": "5", "comentario_id": "9006", "texto": "Ya te lo mandé"})
    vps.encargar(4, "enviar_dm", {"numero": "222", "texto": TEXTO, "marca": MARCA})
    vps.encargar(5, "enviar_dm", {"numero": "444", "texto": TEXTO, "marca": MARCA})
    vps.encargar(6, "responder", {"post_id": "5", "comentario_id": "9005", "texto": "x", "url": "https://evil.test/5"})
    vps.encargar(7, "leer_comentarios", {"post_id": "5", "conocidos": ["perfil:5_9006"]})
    vps.encargar(1, "enviar_dm", {"numero": "111", "texto": TEXTO, "marca": MARCA})  # repetido
    for _ in range(8):
        agente.vuelta()
    r = vps.resultados
    assert r[1] == {"ok": True, "recipient_id": "perfil:111", "message_id": r[1]["message_id"], "ya_estaba": False}
    assert r[2] == {"ok": True, "enviado": True}
    assert r[3]["ok"] is True and r[3]["respuesta_id"]
    assert r[4] == {"error": "cerrado"}
    assert r[5]["error"] == "tras_enviar"
    assert r[6]["error"] == "antes_de_enviar"  # URL que no es de Facebook: no se abre
    assert r[7]["ok"] and r[7]["post_id"] == "5" and r[7]["conocido"] is True
    assert vps.repetidos == [(1, {"error": "ya_empezado"})]
    assert [e["numero"] for e in falso.enviados] == ["111", "444"]  # un solo DM a cada uno
    assert not any("evil.test" in v for v in falso.visitas + falso.bloqueados)


def test_nada_sale_a_internet(nav, falso):
    """Red de seguridad: sin la ruta del falso, ningún nombre se resuelve (ni siquiera www.facebook.com)."""
    from playwright.sync_api import Error as ErrorPlaywright

    nav.contexto.unroute("**/*")
    with pytest.raises(ErrorPlaywright):
        nav.pagina.goto("https://www.facebook.com/", timeout=10_000)
    falso.instalar(nav.contexto)
    with pytest.raises(ErrorPlaywright):
        nav.pagina.goto("https://example.org/", timeout=10_000)
    assert falso.bloqueados == ["https://example.org/"]


# ---------------------------------------------------------------- Chrome sin marca de automatización (2 dic)


def test_chrome_del_bot_no_se_anuncia_como_automatizado(nav):
    # Como un Chrome normal: sin la barra «Chrome está controlado por software automatizado» ni navigator.webdriver.
    pagina = nav.contexto.new_page()
    try:
        assert pagina.evaluate("() => navigator.webdriver") is not True
    finally:
        pagina.close()


# ---------------------------------------------------------------- todo junto (11 dic)


def test_simulacion_completa_cerebro_api_agente_y_chrome(nav, tmp_path, monkeypatch):
    """La simulación más completa posible sin cuenta de Facebook (11 dic): el cerebro y la API de verdad encargan; el
    agente de verdad (bucle, cliente HTTP, diario, latido, ejecutor) los hace con las pantallas de verdad, en un Chrome
    real, contra el Facebook falso (sin internet). Comentarios → DM → «revisa tus mensajes»; quien no acepta
    mensajes → solo `respuesta_alt`; la persona contesta con su teléfono → lead, correo y `confirmar_numero`."""
    from datetime import UTC, datetime, timedelta

    from agente_falso import Reloj, app_api
    from fastapi.testclient import TestClient

    from bot import alertas, config, db, textos
    from bot.agente import bucle as agente_bucle
    from bot.agente import red
    from bot.agente.cliente import Cliente
    from bot.perfil import api, bucle, trabajos, vinculo
    from bot.perfil.remoto import marca

    monkeypatch.setenv(config.VAR_CARPETA_DATOS, str(tmp_path / "datos"))
    conn = db.preparar(sembrar=False)
    inicio = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)  # 11:00 en Utah, lejos del descanso
    correos = []
    monkeypatch.setattr(alertas, "_enviar", lambda asunto, *a, **k: correos.append(asunto) or True)
    textos.sembrar(conn)
    config.guardar(conn, "inicio_desde", (inicio - timedelta(days=30)).isoformat())
    config.guardar(conn, "landing", "https://salvaje.test/info")
    config.guardar(conn, "perfil_modo_prueba", False)
    config.guardar(conn, "emails_alerta", ["duena@salvaje.test"])

    def hace(minutos):
        return int((inicio + timedelta(minutes=minutos)).timestamp())

    falso = FalsoFacebook(
        personas={"111": Persona("111", "Ana López"), "222": Persona("222", "Luis Cerrado", modo="cerrados"),
                  "333": Persona("333", "Eva Ruiz")},
        publicaciones={"5": Publicacion("5", [Comentario("9003", "333", "Eva Ruiz", "info", creado=hace(3)),
                                              Comentario("9002", "222", "Luis Cerrado", "info", creado=hace(2)),
                                              Comentario("9001", "111", "Ana López", "info", creado=hace(1))])})
    nav.contexto.unroute("**/*")
    falso.instalar(nav.contexto)
    fb = PantallasFacebook(nav, random.Random(1), tecleo_ms=(1, 3), carga_ms=5_000, elemento_ms=2_000,
                           verificar_ms=2_000, asentar_ms=100)

    reloj = Reloj(inicio)
    monkeypatch.setattr(trabajos, "ahora", reloj)
    api.limite_api.vaciar()
    api.limite_alta.vaciar()
    monkeypatch.setattr(api.limite_api, "maximo", 10**9)
    monkeypatch.setattr(red, "hay_internet", lambda *a, **k: True)
    panel = "http://127.0.0.1:8766"
    cliente = Cliente(panel, "", espera_sondeo_s=0)
    cliente._http.close()
    cliente._http = TestClient(app_api(), base_url=panel, headers=dict(cliente._http.headers))
    cliente.alta(vinculo.nuevo_codigo(conn, reloj()), {"sistema": "darwin"})
    carpeta = tmp_path / "agente"
    carpeta.mkdir()
    agente = Agente(cliente, Ejecutor(abrir_pantallas=lambda: fb, carpeta=carpeta), Diario(carpeta),
                    hay_internet=lambda: True)
    ultimo = [None]

    def latir_si_toca():
        if ultimo[0] is None or reloj() - ultimo[0] >= timedelta(seconds=60):
            assert agente_bucle.latir(cliente, agente, carpeta) is not None
            ultimo[0] = reloj()

    def dormir(s):
        reloj.avanzar(s)
        latir_si_toca()
        agente.vuelta()

    cerebro = bucle.Cerebro(conn, reloj=reloj, dormir=dormir, rng=random.Random(11), sondeo_s=2)
    bucle.arrancar(conn, reloj())
    escrito = False
    try:
        while reloj() < inicio + timedelta(hours=6):
            latir_si_toca()
            reloj.avanzar(cerebro.vuelta())
            agente.vuelta()
            with conn:  # la dueña activa la publicación en el panel
                conn.execute("UPDATE publicaciones SET activa = 1 WHERE id = 'perfil:5'")
            if not escrito and any(e["numero"] == "111" for e in falso.enviados):
                falso.personas["111"].historial.append(Msg(False, "Mi número es 801 555 1234"))
                escrito = True
            estados = dict(conn.execute("SELECT user_id, estado FROM comentarios").fetchall())
            lead = conn.execute("SELECT confirmacion FROM leads").fetchone()
            if len(estados) == 3 and all(e in ("completado", "completado_alt") for e in estados.values()) \
                    and lead and lead[0] == "enviada":
                break
        else:
            pytest.fail("No terminó en 6 h simuladas: "
                        f"{dict(conn.execute('SELECT id, estado FROM comentarios').fetchall())}, "
                        f"eventos {[tuple(e) for e in conn.execute('SELECT tipo, detalle FROM eventos')]}")

        assert estados == {"perfil:111": "completado", "perfil:222": "completado_alt", "perfil:333": "completado"}
        # Un DM por persona (Luis no acepta mensajes), con el enlace y la marca de la publicación.
        dms = [e for e in falso.enviados if marca("5") in e["texto"]]
        assert sorted(e["numero"] for e in dms) == ["111", "333"]
        assert all("salvaje.test/info" in e["texto"] for e in dms)
        # Una respuesta pública por comentario; la de Luis es la alternativa (nunca «revisa tus mensajes»).
        assert sorted(str(p["padre"]) for p in falso.publicados) == ["9001", "9002", "9003"]
        hechas = {(f[0].rsplit("_", 1)[-1], f[1]) for f in conn.execute(
            "SELECT comentario_id, tipo FROM acciones WHERE resultado = 'ok' AND tipo IN ('dm', 'respuesta', "
            "'respuesta_alt')")}
        assert hechas == {("9001", "dm"), ("9001", "respuesta"), ("9003", "dm"), ("9003", "respuesta"),
                          ("9002", "respuesta_alt")}
        # El teléfono de Ana: lead, correo y confirmación por el chat.
        [lead] = conn.execute("SELECT * FROM leads").fetchall()
        assert lead["user_id"] == "perfil:111" and lead["telefono"] and lead["correo_en"]
        confirmaciones = [e for e in falso.enviados if e["numero"] == "111" and marca("5") not in e["texto"]]
        assert len(confirmaciones) == 1
        assert confirmaciones[0]["texto"] in textos.TEXTOS_DE_FABRICA["confirmar_numero"]
        assert conn.execute("SELECT COUNT(*) FROM trabajos_perfil WHERE estado IN ('pendiente', 'entregado')"
                            ).fetchone()[0] == 0
        assert all("facebook.com" not in u.split("/")[2] for u in falso.bloqueados)  # nada salió a internet
    finally:
        nav.pagina.goto("about:blank")
        conn.close()


# ---------------------------------------------------------------- reels con el panel de comentarios cerrado (11 dic)


def test_lee_los_comentarios_de_un_reel_abriendo_su_panel(fb, falso):
    r = fb.leer_comentarios(f"{B}/reel/12", set(), completo=True)
    assert [c["id"] for c in r["comentarios"]] == ["9700"]


def test_responde_en_un_reel_abriendo_su_panel(fb, falso):
    r = fb.responder(f"{B}/reel/12", "9700", "Ya te lo mandé, revisa tus mensajes", Pulsar())
    assert r["via"] == "respuesta" and r["respuesta_id"]
    assert [p["padre"] for p in falso.publicados] == ["9700"]


def test_responde_en_un_reel_cuyo_panel_se_abre_solo(fb, falso):
    """Capturas del cliente, 13 dic: con ?comment_id= Facebook abre el panel solo y los comentarios tardan en salir.
    El bot pulsaba «Comment» sin esperar y lo CERRABA: «No aparece Responder» / «No se encontró el comentario»."""
    r = fb.responder(f"{B}/reel/14", "9900", "Ya te lo mandé, revisa tus mensajes", Pulsar())
    assert r["via"] == "respuesta" and r["respuesta_id"]
    assert [p["padre"] for p in falso.publicados] == ["9900"]


def test_responde_en_un_reel_que_ignora_el_primer_clic(fb, falso):
    """Capturas del cliente, 13 dic: el panel seguía cerrado (aria-expanded="false") tras pulsar «Comment» una vez."""
    r = fb.responder(f"{B}/reel/15", "9950", "Ya te lo mandé, revisa tus mensajes", Pulsar())
    assert r["via"] == "respuesta" and r["respuesta_id"]
    assert [p["padre"] for p in falso.publicados] == ["9950"]


# ---------------------------------------------------------------- respuesta en el comentario equivocado (§27)


def test_responde_a_su_comentario_aunque_llegue_otro_arriba(fb, falso):
    """El comentario se buscaba por su id y después se usaba su POSICIÓN en la lista. Si llega otro arriba mientras
    sale «Responder», la posición ya es la de otra persona y la respuesta pública caía en su comentario."""
    falso.publicaciones["16"] = Publicacion("16", [Comentario("9960", "1960", "Del Enlace", "info"),
                                                   Comentario("9961", "1961", "Llega Despues", "hola")],
                                            nuevo_arriba_ms=400, responder_tarde_ms=1_000)
    r = fb.responder(f"{B}/16", "9960", "Ya te lo mandé, revisa tus mensajes", Pulsar())
    assert r["via"] == "respuesta" and r["respuesta_id"]
    assert [p["padre"] for p in falso.publicados] == ["9960"]


def test_respuesta_colgada_de_otro_comentario_para_el_perfil(fb, falso):
    """Si aun así Facebook dice que la respuesta quedó en otro comentario, se para (con captura): seguir publicaría
    otra en el suyo y la equivocada se quedaría a la vista."""
    falso.publicaciones["17"] = Publicacion("17", [Comentario("9970", "1970", "Del Enlace", "info")],
                                            padre_falso="9971")
    with pytest.raises(AvisoFacebook) as e:
        fb.responder(f"{B}/17", "9970", "Ya te lo mandé, revisa tus mensajes", Pulsar())
    assert e.value.clase == "desconocido" and "9971" in e.value.detalle and e.value.captura
    assert len(falso.publicados) == 1


def test_respuesta_colgada_de_otro_comentario_se_ve_tambien_en_la_pagina(fb, falso):
    """La respuesta del servidor no dice de qué comentario cuelga: se mira el enlace de la respuesta en la página."""
    falso.publicaciones["18"] = Publicacion("18", [Comentario("9980", "1980", "Del Enlace", "info")],
                                            padre_falso="9981", sin_padre_en_respuesta=True)
    with pytest.raises(AvisoFacebook) as e:
        fb.responder(f"{B}/18", "9980", "Ya te lo mandé, revisa tus mensajes", Pulsar())
    assert e.value.clase == "desconocido" and "9981" in e.value.detalle


def test_respuesta_sin_padre_en_el_servidor_pero_bien_colgada_vale(fb, falso):
    falso.publicaciones["19"] = Publicacion("19", [Comentario("9990", "1990", "Del Enlace", "info")],
                                            sin_padre_en_respuesta=True)
    r = fb.responder(f"{B}/19", "9990", "Ya te lo mandé, revisa tus mensajes", Pulsar())
    assert r["via"] == "respuesta" and r["respuesta_id"]
    assert [p["padre"] for p in falso.publicados] == ["9990"]


# ---------------------------------------------------------------- auditoría del 14 dic (CONTRATOS §28 y §29)


def test_sin_su_caja_de_respuesta_comenta_con_mencion(fb, falso):
    """H1: «Responder» no abre su caja y el foco está en «Escribe un comentario…» de la publicación. Nunca se escribe
    ahí como si fuera la respuesta. Plan 2.0 (D7): tras 1 reintento, comentario de primer nivel con @mención."""
    falso.publicaciones["20"] = Publicacion("20", [Comentario("9910", "1910", "Sin Caja", "info")], rara="sin_caja")
    pulsar = Pulsar()
    r = fb.responder(f"{B}/20", "9910", "Ya te lo mandé, revisa tus mensajes", pulsar)
    assert r["via"] == "mencion" and pulsar.veces == 1 and falso.clics_responder == 2
    assert [(p["padre"], p["texto"]) for p in falso.publicados] == [
        (None, "@Sin Caja Ya te lo mandé, revisa tus mensajes")]


def test_caja_de_respuesta_fuera_del_articulo_se_usa(fb, falso):
    """Registro del cliente (14 dic, Nan Martinez): en el Facebook real la caja de «Responder» sale DEBAJO del
    artículo del comentario, fuera de él. Antes: «No apareció el cuadro para responder dentro del comentario» y la
    respuesta pública no salía nunca. Ahora se usa la caja nueva de SU comentario (y nunca la de la publicación)."""
    falso.publicaciones["24"] = Publicacion("24", [Comentario("9950", "1950", "Caja Fuera", "Ventas")],
                                            rara="caja_fuera")
    r = fb.responder(f"{B}/24", "9950", "Ya te lo mandé, revisa tus mensajes", Pulsar())
    assert r["via"] == "respuesta" and r["respuesta_id"]
    assert [p["padre"] for p in falso.publicados] == ["9950"]


def test_caja_fuera_con_varios_comentarios_responde_al_suyo(fb, falso):
    falso.publicaciones["25"] = Publicacion("25", [Comentario("9961", "1961", "Otra Persona", "Ventas"),
                                                   Comentario("9960", "1960", "La Buena", "Ventas")],
                                            rara="caja_fuera")
    r = fb.responder(f"{B}/25", "9960", "Ya te lo mandé, revisa tus mensajes", Pulsar())
    assert r["via"] == "respuesta"
    assert [p["padre"] for p in falso.publicados] == ["9960"]


def test_respuesta_publicada_como_comentario_suelto_para_el_perfil(fb, falso):
    """H1: Facebook la publica en primer nivel y no dice de cuál cuelga. Antes se daba por buena; ahora se ve en la
    página que es un comentario suelto y se para (con captura) para borrarla a mano."""
    falso.publicaciones["21"] = Publicacion("21", [Comentario("9920", "1920", "Suelta", "info")],
                                            rara="respuesta_suelta")
    with pytest.raises(AvisoFacebook) as e:
        fb.responder(f"{B}/21", "9920", "Ya te lo mandé, revisa tus mensajes", Pulsar())
    assert e.value.clase == "desconocido" and "comentario suelto" in e.value.detalle and e.value.captura
    assert [p["padre"] for p in falso.publicados] == [None]


def test_sin_saber_de_que_cuelga_no_se_da_por_buena(fb, falso, monkeypatch):
    """H1: si ni el servidor ni la página dicen de qué comentario cuelga la respuesta, no vale: se busca bajo SU
    comentario (plan B) y, si no está, queda sin confirmar (nunca «ok» a ciegas)."""
    from bot.agente.pantallas import comentarios as com
    monkeypatch.setattr(com, "_padre_en_pagina", lambda ctx, nuevo: None)
    falso.publicaciones["22"] = Publicacion("22", [Comentario("9930", "1930", "Sin Padre", "info")],
                                            sin_padre_en_respuesta=True, rara="respuesta_suelta")
    r = fb.responder(f"{B}/22", "9930", "Ya te lo mandé, revisa tus mensajes", Pulsar())
    assert r == {"respuesta_id": None, "via": "respuesta", "existe": True}  # publicada, pero sin dar por buena


def test_ya_respondido_no_dice_que_no_si_las_respuestas_estan_fuera_del_articulo(fb, falso):
    """H2: «Ver 1 respuesta» y las respuestas van fuera del artículo: no se pueden desplegar desde él. Antes decía
    «no» (y el VPS publicaba otra); ahora «no se sabe»."""
    falso.publicaciones["23"] = Publicacion("23", [Comentario(
        "9940", "1940", "Ya Atendida", "info",
        respuestas=[Comentario("9941", "100", "Salvaje", "Ya te lo mandé, revisa tus mensajes")])],
        rara="respuestas_fuera")
    assert fb.ya_respondido(f"{B}/23", "9940") is None


@pytest.mark.parametrize("texto, vale", [
    ("Ver 1 respuesta", True), ("Ver 3 respuestas", True), ("View all 3 replies", True), ("1 reply", True),
    ("See 1 reply", True), ("View replies", True), ("Hide 1 reply", False), ("Ocultar 2 respuestas", False),
    ("Reply", False), ("Responder", False)])
def test_ver_respuestas_reconoce_los_botones_y_nunca_ocultar(texto, vale):
    """H2: «1 reply» / «See 1 reply» no se reconocían, y «Hide N replies» sí (plegaba las que había)."""
    import re

    from bot.agente.selectores import RE_VER_RESPUESTAS
    assert bool(re.search(RE_VER_RESPUESTAS, texto, re.IGNORECASE)) is vale


def test_alias_de_la_cuenta_por_la_direccion_canonica(nav, falso, tmp_path):
    """H3: profile.php no lleva al alias, pero la página dice su dirección canónica. Antes se guardaba «no tiene
    alias» y las respuestas propias con alias no se reconocían."""
    falso.alias_cuenta, falso.alias_sin_redirigir = "salvaje.oficial", True
    nav.contexto.unroute("**/*")
    falso.instalar(nav.contexto)
    p = PantallasFacebook(nav, random.Random(1), tecleo_ms=(1, 3), carpeta=tmp_path, carga_ms=5_000,
                          elemento_ms=2_000, verificar_ms=2_000, asentar_ms=100)
    p.cuenta_id = "100"
    assert p.alias_propio() == "salvaje.oficial"


def test_comentario_sin_articulo_propio_no_responde_en_el_de_otra(fb, falso):
    """H6: los comentarios no llevan role="article" y la lista entera sí. Su primer «Responder» era el de OTRA
    persona; ahora se ve que ese artículo lleva otros comentarios y no se pulsa nada."""
    falso.publicaciones["24"] = Publicacion("24", [Comentario("9950", "1950", "Ana", "info"),
                                                   Comentario("9951", "1951", "Otra", "hola")],
                                            nuevo_arriba_ms=0, rara="sin_articulo")
    pulsar = Pulsar()
    with pytest.raises(ErrorPantalla):
        fb.responder(f"{B}/24", "9950", "Ya te lo mandé, revisa tus mensajes", pulsar)
    assert pulsar.veces == 0 and falso.publicados == []


def test_nota_bajo_el_mensaje_no_es_cerrado(fb, falso):
    """H4: «Link preview isn't available» se leía como «no puede recibir» (cerrado → DM no entregado). Ahora es un
    aviso que no se conoce: se para el perfil (D67), nunca se da por no entregado."""
    falso.personas["982"] = Persona("982", "Con Nota", modo="aviso", aviso_texto="Link preview isn't available")
    with pytest.raises(AvisoFacebook) as e:
        fb.enviar("982", TEXTO, MARCA, Pulsar())
    assert e.value.clase == "desconocido"
    assert len(falso.enviados) == 1


def test_no_escribe_otra_vez_donde_ya_salio_cerrado(fb, falso):
    """H4: ya hay un mensaje nuestro con la marca de esta publicación y el aviso de «no puede recibir». Antes se
    escribía otro; ahora vuelve «cerrado» sin teclear ni pulsar Intro."""
    assert fb.enviar("333", TEXTO, MARCA, Pulsar()).estado == "cerrado"
    pulsar = Pulsar()
    assert fb.enviar("333", TEXTO, MARCA, pulsar).estado == "cerrado"
    assert pulsar.veces == 0 and len(falso.enviados) == 1


def test_no_lee_comentarios_de_un_reel_de_otra_cuenta(fb, falso):
    """Calibración 11 dic: un reel de otra cuenta se colaba desde el panel de Notificaciones. Nunca se escribe a quien
    comenta en un reel ajeno: no se devuelven sus comentarios."""
    r = fb.leer_comentarios(f"{B}/reel/13", set(), completo=True)
    assert r["comentarios"] == []


# ---------------------------------------------------------------- chats cifrados (calibración 11 dic)


def test_dm_a_un_chat_cifrado_se_envia_y_confirma(fb, falso):
    """/messages/t/972 lleva a /messages/e2ee/t/5550972: la dirección no es la suya, pero la cabecera sí."""
    envio = fb.enviar("972", TEXTO, MARCA, Pulsar())
    assert envio.estado == "enviado"
    assert [e["numero"] for e in falso.enviados] == ["972"]
    assert fb.dm_ya_enviado("972", MARCA) is True


def test_dm_a_un_chat_de_antes_del_cifrado_pulsa_continue_y_se_envia(fb, falso):
    """Captura del 12 dic: /messages/t/<número> abría el chat viejo, sin cuadro de escribir, con «Continue»."""
    envio = fb.enviar("973", TEXTO, MARCA, Pulsar())
    assert envio.estado == "enviado"
    assert [e["numero"] for e in falso.enviados] == ["973"]
    assert any("/messages/e2ee/t/5550973" in v for v in falso.visitas)


def test_dm_a_un_chat_viejo_cuyo_continue_sale_tarde(fb, falso):
    """Captura del 13 dic: el chat viejo aún no enseñaba «Continue» cuando el bot lo buscó (una sola vez) y acababa
    en «El chat con N no muestra ni el cuadro de texto ni el aviso de cerrado»."""
    envio = fb.enviar("974", TEXTO, MARCA, Pulsar())
    assert envio.estado == "enviado"
    assert [e["numero"] for e in falso.enviados] == ["974"]


def test_dm_tras_continue_se_confirma_en_el_chat_donde_se_escribio(fb, falso):
    """Jose Carrillo, 14 dic: el DM salió en el chat cifrado, pero al volver a abrir /messages/t/<n> salía otra vez el
    chat viejo y «Continue» ya no llevaba al cifrado: «no muestra ni el cuadro de texto…» → DM dudoso, sin respuesta
    pública. La confirmación vuelve a abrir el chat cifrado donde se escribió."""
    envio = fb.enviar("978", TEXTO, MARCA, Pulsar())
    assert envio.estado == "enviado"
    assert [e["numero"] for e in falso.enviados] == ["978"]


def test_dm_por_new_message_tras_continue_se_envia(fb, falso):
    """Capturas del 13 dic (decisión del usuario, 14 dic): «Continue» llevaba a «New message to <nombre>», sin enlace
    a su perfil, y el bot no escribía (27 DMs). Se escribe si se llegó desde su chat ya confirmado y en «To:» solo
    está su nombre. La confirmación de después, por su número, no cambia."""
    envio = fb.enviar("975", TEXTO, MARCA, Pulsar())
    assert envio.estado == "enviado"
    assert [e["numero"] for e in falso.enviados] == ["975"]
    assert any("/messages/new/" in v for v in falso.visitas)


def test_tras_new_message_se_confirma_y_se_comprueba_en_el_chat_cifrado(fb, falso):
    """Log del cliente (Jose Carrillo, Marco Felix, Alejandro Pacheco, Riky Garcia; 14 dic): el DM salía por «New
    message», pero luego el bot volvía a /messages/t/<n> (chat viejo, «Continue» muerto) y el DM quedaba «en el
    aire» aunque había llegado. Ahora se espera al chat cifrado y se recuerda para comprobar y escribir después."""
    envio = fb.enviar("975", TEXTO, MARCA, Pulsar())
    assert envio.estado == "enviado"
    assert fb.dm_ya_enviado("975", MARCA) is True
    # Un segundo DM a la misma persona (otra publicación) también sale, sin pasar por el chat viejo.
    otro = fb.enviar("975", "Otro texto: https://salvaje.test/taller?utm_content=perfil-9", "utm_content=perfil-9", Pulsar())
    assert otro.estado == "enviado"
    assert [e["numero"] for e in falso.enviados] == ["975", "975"]


def test_dm_por_new_message_a_quien_no_acepta_mensajes_es_cerrado(fb, falso):
    """Captura del 13 dic (Gesid Ortiz): «New message» con «You can't message this account»."""
    assert fb.enviar("976", TEXTO, MARCA, Pulsar()).estado == "cerrado"
    assert falso.enviados == []


def test_dm_por_new_message_con_otro_nombre_no_se_escribe(fb, falso):
    with pytest.raises(ChatSinConfirmar):
        fb.enviar("977", TEXTO, MARCA, Pulsar())
    assert falso.enviados == []


def test_bandeja_con_chats_cifrados_devuelve_el_numero_de_la_persona(fb, falso):
    recuerdo: dict = {}
    r = fb.leer_bandeja({}, recuerdo, 30)
    chats = _chats(r)
    assert chats["970"]["mensajes"][0]["texto"] == "mi número es 801 555 0199"
    assert chats["971"]["mensajes"][0]["texto"] == "hola, info"  # cabecera con alias: el número sale del mensaje
    assert "5550970" not in chats and "5550971" not in chats
    assert recuerdo["5550970"]["numero"] == "970"
    # Con las firmas al día no se vuelve a abrir: el recuerdo sabe de quién es cada chat cifrado.
    firmas = {n: c["firma_ultima"] for n, c in chats.items()}
    falso.visitas.clear()
    r2 = fb.leer_bandeja(firmas, recuerdo, 30)
    assert r2["chats"] == [] and [v for v in falso.visitas if "5550970" in v] == []


def test_bandeja_espera_a_que_cargue_un_chat_cifrado(fb, falso):
    """Capturas del 13 dic (23:01): el chat cifrado aún enseñaba «Loading...» y la cabecera sin enlace a su perfil.
    El bot miraba 1,5 s y lo saltaba: «El chat N no es de una sola persona» (y su mensaje no se leía nunca)."""
    falso.personas["979"] = Persona("979", "Carga Lenta", hilo="5550979", cargando_ms=2_500,
                                    historial=[Msg(False, "mi número es 801 555 0179")])
    r = fb.leer_bandeja({}, {}, 30)
    assert _chats(r)["979"]["mensajes"][0]["texto"] == "mi número es 801 555 0179"
    assert all(s["numero"] != "5550979" for s in r["saltados"])


def test_dm_a_un_chat_que_tarda_en_cargar_se_envia_y_se_confirma(fb, falso):
    """Misma causa al escribir: con la cabecera aún sin enlace, «No se pudo confirmar que el chat abierto es el de N»
    antes de escribir, o DM dudoso al confirmarlo después de enviar."""
    falso.personas["980"] = Persona("980", "Carga Lenta Dos", cargando_ms=2_500)
    envio = fb.enviar("980", TEXTO, MARCA, Pulsar())
    assert envio.estado == "enviado"
    assert [e["numero"] for e in falso.enviados] == ["980"]


def test_dm_ya_enviado_espera_a_que_cargue_el_chat(fb, falso):
    falso.personas["981"] = Persona("981", "Carga Lenta Tres", cargando_ms=2_500,
                                    historial=[Msg(True, "Hola de antes " + MARCA)])
    assert fb.dm_ya_enviado("981", MARCA) is True


def test_mensajes_propios_por_la_etiqueta_real():
    from bot.agente.pantallas.chat import es_propio, numero_de_mensaje

    assert es_propio("At November 26, 2026, 7:34 PM, You: Listo")
    assert not es_propio("At 9:07 AM, Mario: Buenos días")
    assert not es_propio("At Wednesday 7:41am, Mario: a las 10:30, You: ojo")  # «You:» dentro del texto no cuenta
    assert es_propio("", ["you sent"])  # plan B
    assert numero_de_mensaje("100000000000123@msgr.7000000000000000001") == "100000000000123"
