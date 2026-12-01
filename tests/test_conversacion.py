"""Conversación por Messenger: número, clasificación y decisión (solo un teléfono hace algo)."""

import pytest

from bot.conversacion import Decision, clasificar, contiene, decidir, extraer_telefono

PALABRAS_HUMANO = ["precio", "cuanto cuesta", "cuánto cuesta", "estafa"]
PALABRAS_INTERES = ["me interesa", "vamos"]


@pytest.mark.parametrize("texto, esperado", [
    ("801 555 1234", "8015551234"),
    ("mi cel es (801) 555-1234 bro", "8015551234"),
    ("+52 1 55 1234 5678", "+5215512345678"),
    ("1-801-555-1234", "+18015551234"),
    ("5512345678", "5512345678"),
    ("+57 300 123 4567", "+573001234567"),
])
def test_telefonos(texto, esperado):
    assert extraer_telefono(texto) == esperado


@pytest.mark.parametrize("texto", [
    "hola", "tengo 25 años", "lo vi a las 10:30", "cuesta 1000 dólares", "0000000000",
    "https://www.facebook.com/111222333_7100000000000000002", "https://x.com/?utm_content=7300000000000000000",
    "123 456",
])
def test_no_son_telefonos(texto):
    assert extraer_telefono(texto) is None


@pytest.mark.parametrize("texto, clase", [
    ("8015551234", "telefono"),
    ("¿Cuánto cuesta?", "humano"),
    ("cual es el precio", "humano"),
    ("esto es una estafa", "humano"),
    ("¿y de qué se trata?", "duda"),
    ("no entiendo bien", "duda"),
    ("Me interesa bro", "interes"),
    ("VAMOS 🔥", "interes"),
    ("gracias", "otro"),
])
def test_clasificar(texto, clase):
    assert clasificar(texto, PALABRAS_HUMANO, PALABRAS_INTERES) == clase


def d(etapa="B", mensajes=("hola",), humano=False, tel=None):
    return decidir(etapa, humano, tel, list(mensajes))


def test_numero_confirma_y_pasa_a_persona():
    r = d(mensajes=["ok", "mi número es 801 555 1234"])
    assert (r.respuesta, r.telefono, r.etapa) == ("confirmar_numero", "8015551234", "C")
    assert r.humano


def test_mismo_numero_otra_vez_no_hace_nada():
    assert d(etapa="C", mensajes=["8015551234"], tel="8015551234") == Decision()


def test_numero_nuevo_en_etapa_c_o_d_se_apunta_sin_contestar():
    r = d(etapa="C", humano=True, mensajes=["mejor este 801 555 9999"], tel="8015551234")
    assert r.telefono == "8015559999" and r.respuesta is None
    assert d(etapa="D", mensajes=["8015559999"], tel="8015551234").etapa is None  # D no vuelve a C


@pytest.mark.parametrize("mensajes", [["¿Cuánto cuesta el curso?"], ["me interesa"], ["¿y cómo funciona?"], ["hola"], []])
def test_sin_telefono_no_se_responde_nada(mensajes):
    assert d(etapa="A", mensajes=mensajes) == Decision()
    assert d(etapa="B", mensajes=mensajes) == Decision()


def test_contiene_palabras_enteras_sin_tildes():
    assert contiene("¡VAMOS 🔥!", "vamos")
    assert not contiene("vamosss", "vamos")
