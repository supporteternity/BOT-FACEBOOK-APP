"""CONTRATOS §15.2 y §15.11 (decisiones del usuario, 7 dic): lo que no tocó Facebook no gasta intento, y el VPS no
entrega un mensaje o una respuesta con menos plazo del que la computadora necesita para empezarlo."""

from datetime import timedelta

import pytest
from conftest import AHORA

from bot import procesar
from bot.agente import trabajos as agente_trabajos
from bot.graph import ErrorRed
from bot.perfil import remoto, trabajos


def _error(tipo, resultado):
    with pytest.raises(ErrorRed) as e:
        remoto.interpretar(tipo, resultado)
    return e.value


def test_no_empezado_lleva_marca_explicita():
    e = _error("enviar_dm", {"error": "no_empezado", "detalle": "sin internet en la computadora"})
    assert e.no_empezado is True and procesar.no_empezado(e)


def test_antes_de_enviar_si_gasta_intento():
    e = _error("enviar_dm", {"error": "antes_de_enviar", "detalle": "no apareció el campo"})
    assert getattr(e, "no_empezado", False) is False and not procesar.no_empezado(e)


def test_la_marca_manda_sobre_el_texto():
    e = ErrorRed("enviar_dm: no_empezado pero sí se tocó", quiza_enviado=False)
    e.no_empezado = False
    assert not procesar.no_empezado(e)
    assert not procesar.no_empezado(ErrorRed("enviar_dm: no_empezado", quiza_enviado=True))


class _Reloj:
    def __init__(self):
        self.t = AHORA

    def __call__(self):
        return self.t

    def avanzar(self, s):
        self.t += timedelta(seconds=s)


def _remoto(conn):
    reloj = _Reloj()
    return remoto.PerfilRemoto(conn, "100200300", reloj=reloj, dormir=reloj.avanzar, sondeo_s=5), reloj


def test_trabajo_sin_entregar_no_gasta_intento(conn):
    r, _ = _remoto(conn)
    with pytest.raises(ErrorRed) as e:
        r.encargar("leer_bandeja", {}, timedelta(seconds=30))
    assert conn.execute("SELECT estado FROM trabajos_perfil").fetchone()[0] == "cancelado"
    assert e.value.no_empezado is True and procesar.no_empezado(e.value)


def test_trabajo_entregado_sin_resultado_si_gasta_intento(conn):
    r, reloj = _remoto(conn)
    original = r.dormir

    def dormir(s):
        trabajos.entregar_siguiente(conn, reloj())  # la computadora lo recoge y no contesta
        original(s)
    r.dormir = dormir
    with pytest.raises(ErrorRed) as e:
        r.encargar("enviar_dm", {"texto": "x"}, timedelta(seconds=180))
    assert e.value.quiza_enviado and not procesar.no_empezado(e.value)


@pytest.mark.parametrize("tipo", ["enviar_dm", "enviar_mensaje", "responder"])
def test_no_se_entrega_con_menos_plazo_del_que_la_computadora_necesita(conn, tipo):
    necesita = agente_trabajos.margen_para_empezar(tipo)
    assert trabajos.margen_entrega(tipo).total_seconds() > necesita
    trabajos.crear(conn, tipo, {}, AHORA, trabajos.margen_entrega(tipo) + timedelta(seconds=3))
    assert trabajos.entregar_siguiente(conn, AHORA + timedelta(seconds=5)) is None  # quedaría menos del margen
    t = trabajos.entregar_siguiente(conn, AHORA)
    assert t is not None and t["quedan_s"] >= necesita


def test_las_lecturas_siguen_con_el_margen_de_siempre(conn):
    trabajos.crear(conn, "leer_bandeja", {}, AHORA, timedelta(seconds=40))
    assert trabajos.entregar_siguiente(conn, AHORA + timedelta(seconds=10)) is not None


def test_los_plazos_dejan_hueco_para_entregar():
    for tipo, plazo in (("enviar_dm", trabajos.PLAZO_DM), ("responder", trabajos.PLAZO_RESPUESTA)):
        assert plazo > trabajos.margen_entrega(tipo) + timedelta(seconds=30), tipo
