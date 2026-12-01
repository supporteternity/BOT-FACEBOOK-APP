"""I2 en el perfil (revisión de P2, 1 dic): la marca de una publicación no puede casar con la de otra cuyo id empieza
igual (`perfil-500` dentro de `perfil-5001`). Si casara, el agente daría por enviado un DM que no salió."""

import pytest

from bot.agente.pantallas.chat import Mensaje, _con_marca

MARCA = "utm_content=perfil-500"


def _m(texto, propio=True):
    return Mensaje(propio=propio, texto=texto)


@pytest.mark.parametrize("texto", [
    "Mira: https://x.com/a?utm_content=perfil-5001",
    "https://x.com/a?utm_content=perfil-500123&utm_medium=dm",
    "https://x.com/a?utm_content=perfil-500_2",
    "https://x.com/a?utm_content=perfil-500a",
])
def test_otra_publicacion_con_el_mismo_principio_no_cuenta(texto):
    assert _con_marca([_m(texto)], MARCA) == []


@pytest.mark.parametrize("texto", [
    "Mira: https://x.com/a?utm_content=perfil-500",
    "https://x.com/a?utm_content=perfil-500&utm_medium=dm",
    "https://x.com/a?utm_content=perfil-500 ¡gracias!",
    "https://x.com/a?utm_content=perfil-500.",
])
def test_la_misma_publicacion_si_cuenta(texto):
    assert _con_marca([_m(texto)], MARCA) == [0]


def test_mensajes_de_la_persona_no_cuentan():
    assert _con_marca([_m("utm_content=perfil-500", propio=False)], MARCA) == []


def test_sin_marca_nunca_cuenta():
    assert _con_marca([_m("lo que sea")], "") == []
