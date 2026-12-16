"""CONTRATOS §43 (CSV del cliente, 16 dic): los DMs a lo antiguo que acababan en «no se sabe si llegó» o en
««Continue» no lleva al chat cifrado … y su perfil tampoco».

Chrome real SIN ventana contra el «Facebook falso»; nada sale a internet. Cada test falla sin el arreglo de §43."""

from __future__ import annotations

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright no está instalado (uv sync --group perfil)")

from falso_facebook import FalsoFacebook, Msg, Persona
from test_s41_chat_perfil import B, MARCA, TEXTO, _sin_recuerdos, fb, nav, pulsar  # noqa: F401

from bot.agente.pantallas import chat


@pytest.fixture
def falso():
    lista = [
        # Nunca habló con la cuenta: su chat viejo lleva a «New message» y, tras enviar, Facebook no pasa a ningún
        # chat cifrado (se queda en «New message»). Volver a abrir lleva otra vez a un «New message» vacío.
        Persona("4301", "Nunca Hablo", antes_del_cifrado=True, nuevo_mensaje=True),
        # Ya escribió a la cuenta (chat cifrado en la bandeja); su «Continue» no lleva a ninguna parte y su perfil
        # abre la ventanita (como el Facebook real).
        Persona("4302", "Ya Escribio", hilo="5554302", antes_del_cifrado=True, continue_muerto=True,
                perfil_ventanita=True, historial=[Msg(False, "Info por favor")]),
    ]
    return FalsoFacebook(personas={p.numero: p for p in lista})


def test_reabrir_que_lleva_a_un_new_message_vacio_no_es_que_no_este(fb, falso):
    """8 de 34 antiguos (16 dic): «el mensaje no estaba al volver a abrir el chat». Un «New message» vacío no es su
    chat: no puede tener el mensaje. Se vio tras Intro → enviado (§41), y nunca un segundo mensaje."""
    envio = fb.enviar("4301", TEXTO, MARCA, pulsar)
    assert envio.estado == "enviado" and envio.firma
    assert [e["numero"] for e in falso.enviados] == ["4301"]


def test_chat_cifrado_leido_en_la_bandeja_sirve_para_el_dm(fb, falso):
    """7 de 34 antiguos: «Continue» muerto y el perfil abre la ventanita. Su chat cifrado ya se leyó en la bandeja
    (y se confirmó que es suyo): el DM va directo ahí."""
    datos = fb.leer_bandeja({}, {}, 20)
    assert [c["numero"] for c in datos["chats"]] == ["4302"]
    assert chat._CIFRADOS["4302"].startswith(f"{B}/messages/e2ee/t/5554302")
    desde = len(falso.visitas)
    assert fb.enviar("4302", TEXTO, MARCA, pulsar).estado == "enviado"
    assert [e["numero"] for e in falso.enviados] == ["4302"]
    assert not any("profile.php" in v for v in falso.visitas[desde:])
