"""Vigía de Facebook (DISENO-PERFIL.md §4): para ante sesión cerrada, otra cuenta, verificación, captcha, avisos y
ventanas desconocidas; NO para por lo que escribe la gente (comentarios, mensajes). Sin navegador: HTML del Facebook
falso y fixtures de tests/facebook_falso/ (sintéticas hasta tener las reales de la fase 0)."""

from __future__ import annotations

from pathlib import Path

import pytest
from falso_facebook import Comentario, FalsoFacebook, Msg, Persona, Publicacion

from bot.agente.pantallas import vigia

FIX = Path(__file__).parent / "facebook_falso"
B = "https://www.facebook.com"


def fixture(nombre: str) -> str:
    return (FIX / nombre).read_text(encoding="utf-8")


@pytest.fixture
def falso():
    return FalsoFacebook(
        personas={"111": Persona("111", "Ana López", historial=[Msg(False, "vas demasiado rápido, confirma tu identidad"),
                                                                  Msg(True, "Hola Ana")])},
        publicaciones={"5": Publicacion("5", [Comentario("9001", "111", "Ana López",
                                                         "Estás yendo demasiado rápido. Hemos suspendido tu cuenta")])},
    )


# ---------------------------------------------------------------- pantallas normales


@pytest.mark.parametrize("url", [f"{B}/", f"{B}/messages/t/111", f"{B}/messages/t/", f"{B}/messages/requests/",
                                 f"{B}/notifications", f"{B}/5", f"{B}/5?comment_id=9001", f"{B}/profile.php?id=100"])
def test_pantallas_normales_no_paran(falso, url):
    assert vigia.analizar(falso.html_de(url), url, "100", "100") is None


@pytest.mark.parametrize("nombre", ["publicacion_en_ventana.html", "chat_con_mensajes_raros.html"])
def test_lo_que_escribe_la_gente_no_para(nombre):
    """Un comentario o un mensaje que dice «vas demasiado rápido» (o «captcha») no es un aviso de Facebook."""
    assert vigia.analizar(fixture(nombre), f"{B}/messages/t/111", "100", "100") is None


def test_sin_cuenta_esperada_no_compara(falso):
    assert vigia.analizar(falso.html_de(f"{B}/"), f"{B}/", "", "555") is None


# ---------------------------------------------------------------- sesión


def test_sin_cookie_es_sesion_cerrada(falso):
    assert vigia.analizar(falso.html_de(f"{B}/"), f"{B}/", "100", None)[0] == "sesion_cerrada"


def test_otra_cuenta_dentro_es_sesion_cerrada(falso):
    r = vigia.analizar(falso.html_de(f"{B}/"), f"{B}/", "100", "555")
    assert r[0] == "sesion_cerrada" and "555" in r[1]


@pytest.mark.parametrize("url", [f"{B}/login/?next=/messages", f"{B}/login.php", f"{B}/login"])
def test_pagina_de_login_es_sesion_cerrada(url):
    assert vigia.analizar("<html><body>Iniciar sesión</body></html>", url, "100", "100")[0] == "sesion_cerrada"


def test_sin_dato_de_cookie_no_decide_por_ella(falso):
    assert vigia.analizar(falso.html_de(f"{B}/"), f"{B}/") is None


# ---------------------------------------------------------------- verificación, captcha, avisos


@pytest.mark.parametrize("url", [f"{B}/checkpoint/828281030927956/", f"{B}/two_step_verification/authentication/",
                                 f"{B}/recover/initiate/"])
def test_verificacion_por_url(url):
    assert vigia.analizar(fixture("checkpoint.html"), url, "100", "100")[0] == "verificacion"


def test_verificacion_por_texto_en_ventana():
    html = '<html><body><div role="dialog" aria-modal="true" aria-label="Seguridad">Confirma tu identidad</div></body></html>'
    assert vigia.analizar(html, f"{B}/", "100", "100")[0] == "verificacion"


@pytest.mark.parametrize("fragmento", [
    '<iframe src="https://www.fbsbx.com/captcha/recaptcha/iframe/"></iframe>',
    '<div id="captcha_dialog">Escribe el texto</div>',
    '<iframe src="https://client-api.arkoselabs.com/fc/gc/"></iframe>',
    '<div class="h-captcha" data-sitekey="x"></div>',
])
def test_captcha(fragmento):
    assert vigia.analizar(f"<html><body>{fragmento}</body></html>", f"{B}/", "100", "100")[0] == "captcha"


@pytest.mark.parametrize("aviso, clase", [
    ("captcha", "captcha"), ("demasiado_rapido", "demasiado_rapido"), ("suspendida", "suspendida"),
    ("ventana", "desconocido"),
])
def test_avisos_del_falso(falso, aviso, clase):
    falso.aviso = aviso
    assert vigia.analizar(falso.html_de(f"{B}/messages/t/111"), f"{B}/messages/t/111", "100", "100")[0] == clase


def test_bloqueo_temporal_en_ventana():
    r = vigia.analizar(fixture("aviso_temporal.html"), f"{B}/", "100", "100")
    assert r[0] == "restringido"


@pytest.mark.parametrize("texto, clase", [
    ("You're going too fast. Slow down.", "demasiado_rapido"),
    ("You’re Temporarily Blocked", "restringido"),
    ("No puedes enviar mensajes durante 3 días", "restringido"),
    ("Estás comentando demasiado rápido", "demasiado_rapido"),
    ("Parece que es spam. No se pudo publicar tu comentario.", "restringido"),
    ("We suspended your account", "suspendida"),
    ("Enter the code we sent", "verificacion"),
])
def test_textos_de_aviso_en_zona_de_aviso(texto, clase):
    html = f'<html><body><div role="main">Inicio</div><div role="alert">{texto}</div></body></html>'
    assert vigia.analizar(html, f"{B}/", "100", "100")[0] == clase


def test_el_mismo_texto_fuera_de_una_zona_de_aviso_no_para():
    html = '<html><body><div role="main"><p>You are going too fast</p><p>No puedes enviar mensajes durante 3 días</p></div></body></html>'
    assert vigia.analizar(html, f"{B}/", "100", "100") is None


def test_ventana_desconocida_para_y_la_conocida_no():
    desconocida = '<html><body><div role="dialog" aria-modal="true" aria-label="Introduce tu PIN">x</div></body></html>'
    conocida = '<html><body><div role="dialog" aria-modal="true" aria-label="Publicación de Salvaje">x</div></body></html>'
    sin_nombre = '<html><body><div role="dialog" aria-modal="true">x</div></body></html>'
    assert vigia.analizar(desconocida, f"{B}/", "100", "100")[0] == "desconocido"
    assert vigia.analizar(sin_nombre, f"{B}/", "100", "100")[0] == "desconocido"
    assert vigia.analizar(conocida, f"{B}/", "100", "100") is None


def test_el_panel_de_messenger_no_para():
    """Cliente, 11 dic: en el Facebook real, con la sesión iniciada, la portada tiene una ventana con
    aria-label «Messenger» (el panel de chats). No es un aviso: el bot se paraba en comprobar_sesion."""
    panel = '<html><body><div role="dialog" aria-label="Messenger"><div role="grid">chats</div></div></body></html>'
    modal = '<html><body><div role="dialog" aria-modal="true" aria-label="Messenger">x</div></body></html>'
    assert vigia.analizar(panel, f"{B}/", "100", "100") is None
    assert vigia.analizar(modal, f"{B}/", "100", "100") is None


def test_la_tarjeta_al_pasar_por_un_nombre_no_para():
    """Cliente, 12 dic: al leer comentarios de un reel, Facebook abre la tarjeta de la persona al pasar el ratón por
    su nombre: aria-modal="true", aria-hidden="true", aria-label «Link preview». El bot se paraba en leer_comentarios.
    Un aviso dentro sigue parando."""
    tarjeta = ('<html><body><div aria-hidden="true" aria-label="Link preview" aria-modal="true">'
               '<a aria-label="Ana" href="/ana">Ana</a><span>Vive en Monterrey</span></div></body></html>')
    assert vigia.analizar(tarjeta, f"{B}/reel/1/", "100", "100") is None
    aviso = ('<html><body><div aria-label="Link preview" aria-modal="true">'
             '<p>Se ha bloqueado temporalmente tu cuenta</p></div></body></html>')
    assert vigia.analizar(aviso, f"{B}/reel/1/", "100", "100")[0] == "restringido"
    otra = '<html><body><div aria-modal="true" aria-label="Link preview: confirma">x</div></body></html>'
    assert vigia.analizar(otra, f"{B}/reel/1/", "100", "100")[0] == "desconocido"


def test_dentro_del_panel_de_messenger_se_sigue_parando():
    """Solo se conoce la ventana llamada exactamente «Messenger»: un PIN dentro, otro nombre o un aviso, paran."""
    pin = ('<html><body><div role="dialog" aria-label="Messenger">'
           '<div role="dialog" aria-modal="true" aria-label="Introduce tu PIN">x</div></div></body></html>')
    otro = '<html><body><div role="dialog" aria-modal="true" aria-label="Messenger: introduce tu PIN">x</div></body></html>'
    aviso = ('<html><body><div role="dialog" aria-modal="true" aria-label="Messenger">'
             '<p>Se ha bloqueado temporalmente tu cuenta</p></div></body></html>')
    assert vigia.analizar(pin, f"{B}/", "100", "100")[0] == "desconocido"
    assert vigia.analizar(otro, f"{B}/", "100", "100")[0] == "desconocido"
    assert vigia.analizar(aviso, f"{B}/", "100", "100")[0] == "restringido"


def test_un_panel_que_no_tapa_la_pagina_no_para():
    """Facebook real (11 dic): los desplegables (cuenta, chats abiertos, crear…) son role=dialog SIN aria-modal: no
    tapan la página. No paran por su nombre, pero un aviso dentro sí."""
    for nombre in ("Your profile", "Chat con Ana", "Crear", "Account controls and settings", ""):
        etiqueta = f' aria-label="{nombre}"' if nombre else ""
        panel = f'<html><body><div role="dialog"{etiqueta}><span>hola</span></div></body></html>'
        assert vigia.analizar(panel, f"{B}/", "100", "100") is None, nombre
    aviso = '<html><body><div role="dialog" aria-label="Chat con Ana"><p>Vas demasiado rápido</p></div></body></html>'
    assert vigia.analizar(aviso, f"{B}/", "100", "100")[0] == "demasiado_rapido"


def test_una_ventana_que_tapa_la_pagina_sigue_parando():
    for html in ('<div role="dialog" aria-modal="true" aria-label="Your profile">x</div>',
                 '<div role="alertdialog" aria-label="Aviso">x</div>',
                 '<div aria-modal="true" aria-label="Algo nuevo">x</div>'):
        assert vigia.analizar(f"<html><body>{html}</body></html>", f"{B}/", "100", "100")[0] == "desconocido"


def test_pin_de_los_chats_cifrados_para(falso):
    falso.personas["111"].modo = "pin"
    r = vigia.analizar(falso.html_de(f"{B}/messages/t/111"), f"{B}/messages/t/111", "100", "100")
    assert r[0] == "desconocido" and "PIN" in r[1]


# ---------------------------------------------------------------- revisar (con captura)


class NavFalso:
    def __init__(self, html, url):
        self.pagina = type("P", (), {"content": lambda s: html, "url": url, "wait_for_timeout": lambda s, ms: None})()
        self.capturas = []

    def captura(self, nombre):
        self.capturas.append(nombre)
        return Path(f"/tmp/{nombre}.png"), Path(f"/tmp/{nombre}.html")


def test_revisar_lanza_con_captura():
    nav = NavFalso(fixture("checkpoint.html"), f"{B}/checkpoint/1/")
    with pytest.raises(vigia.AvisoFacebook) as e:
        vigia.revisar(nav, "100", "100")
    assert e.value.clase == "verificacion" and nav.capturas == ["vigia-verificacion"]


def test_revisar_no_hace_nada_si_todo_va_bien(falso):
    nav = NavFalso(falso.html_de(f"{B}/messages/t/111"), f"{B}/messages/t/111")
    vigia.revisar(nav, "100", "100")
    assert nav.capturas == []
