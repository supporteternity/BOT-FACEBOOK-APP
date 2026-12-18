"""Auditoría del 17 dic (Página): 10900 cuenta como DM hecho, borrado con la pública en el aire y DM caducado."""
import random
from datetime import timedelta

from conftest import AHORA, meter_comentario
from graph_falso import GraphFalso, error
from test_auditoria_17dic import _fila, pagina  # noqa: F401

from bot import procesar, reglas, webhook


def _uno(conn, g, cid, ahora=AHORA):
    return procesar.procesar_comentario(conn, g, cid, ahora, random.Random(1))


def test_10900_cuenta_como_dm_y_no_sale_otro_a_la_misma_persona(pagina):
    f = GraphFalso().poner("dm", error(10900))
    g = f.graph()
    meter_comentario(pagina, "c1", "Ana", user_id="u1")
    _uno(pagina, g, "c1")
    assert _uno(pagina, g, "c1", AHORA + timedelta(seconds=5)) == "completado"
    assert _fila(pagina, "c1")["motivo"] == "no_acepta_dm"
    # Meta dice «ya se le respondió en privado»: esa persona ya tiene un DM en esta publicación
    assert reglas.ya_atendido(pagina, "u1", _fila(pagina, "c1")["post_id"])


def test_borrado_con_la_publica_en_el_aire_no_manda_dm(pagina):
    f = GraphFalso()
    g = f.graph()
    meter_comentario(pagina, "c1", "Ana", user_id="u1")
    original = g.responder_comentario

    def responder_y_borrar(cid, texto, **kw):
        webhook.guardar(pagina, [], [], AHORA, borrados=["c1"])  # llega el «borrado» mientras se publica
        return original(cid, texto, **kw)

    g.responder_comentario = responder_y_borrar
    _uno(pagina, g, "c1")
    assert _fila(pagina, "c1")["estado"] == "saltado"
    _uno(pagina, g, "c1", AHORA + timedelta(seconds=5))
    assert not f.de("dm")


def test_dm_de_un_comentario_caducado_no_se_intenta(pagina):
    f = GraphFalso()
    g = f.graph()
    meter_comentario(pagina, "c1", "Ana", user_id="u1", hace_min=10)
    _uno(pagina, g, "c1")
    assert _fila(pagina, "c1")["estado"] == procesar.PUBLICA_ENVIADA
    # el bot estuvo parado una semana: el comentario ya tiene más de 7 días
    assert _uno(pagina, g, "c1", AHORA + timedelta(days=7)) == "saltado"
    assert _fila(pagina, "c1")["motivo"] == "caducado"
    assert not f.de("dm")
