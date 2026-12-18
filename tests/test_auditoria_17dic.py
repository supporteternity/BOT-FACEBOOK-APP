"""Regresiones de la auditoría del 17 dic: avisos que releían sin fin, antiguos con otra_publicacion o sin texto de
respuesta, 100/33 en la pública de la Página y cortes de internet que gastaban intentos."""
import random
from datetime import timedelta

import httpx
import pytest
from agente_falso import comentario  # noqa: F401
from conftest import AHORA, meter_comentario
from graph_falso import OK, GraphFalso, error
from test_antiguos_perfil import antiguo, fila as fila_antiguo
from test_v2_antiguos import atender, base, canal  # noqa: F401
from test_v2_notificaciones import INICIO, bucle_falso  # noqa: F401

from bot import alertas, config, procesar, textos
from bot.graph import ErrorRed


def _lecturas(conn):
    return conn.execute("SELECT COUNT(*) FROM trabajos_perfil WHERE tipo = 'leer_comentarios'").fetchone()[0]


def test_aviso_de_comentario_que_no_aparece_se_lee_una_vez(conn, bucle_falso):
    bucle_falso.agente.posts["1"] = []  # el comentario 999 no está (borrado, otro id…)
    aviso = [{"post_id": "1", "url": "u", "comentario_id": "999", "agrupado": False}]
    for _ in range(5):
        bucle_falso.avisos(aviso)
    assert _lecturas(conn) == 1


def test_antiguo_con_otra_publicacion_acaba_fallido(base, canal):
    cid = antiguo(base, 1, "VENTAS")
    e = [ErrorRed("responder: otra_publicacion", quiza_enviado=False) for _ in range(10)]
    for x in e:
        x.otra_publicacion = True
    canal.poner("responder_comentario", *e)
    for i in range(6):
        atender(base, canal, AHORA + timedelta(minutes=i))
    assert [m for m, _ in canal.llamadas].count("responder_comentario") == 2
    assert fila_antiguo(base, cid)["estado"] == "fallido"


def test_antiguo_sin_texto_de_respuesta_no_inunda_el_registro(base, canal):
    antiguo(base, 1, "VENTAS")
    with base:
        base.execute("UPDATE textos SET activo = 0 WHERE tipo = 'respuesta'")
    for i in range(20):
        atender(base, canal, AHORA + timedelta(seconds=10 * i))
    assert base.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'error'").fetchone()[0] == 0
    assert not [m for m, _ in canal.llamadas if m == "responder_comentario"]


@pytest.fixture
def pagina(conn, monkeypatch):
    monkeypatch.setattr(alertas, "_enviar", lambda asunto, cuerpo, dest, adjunto=None: True)
    textos.sembrar(conn)
    config.guardar(conn, "landing", "https://salvaje.com/info")
    config.guardar(conn, "modo_prueba", False)
    # Antes `cada_dm` = 0 (sin espera). Ya no es un ajuste (Cristian, 18 dic): sin espera entre comentarios en estos tests.
    monkeypatch.setattr(procesar, "ENTRE_COMENTARIOS", (0.0, 0.0))
    return conn


def _fila(conn, cid):
    return conn.execute("SELECT * FROM comentarios WHERE id = ?", (cid,)).fetchone()


def test_100_33_repetido_en_la_publica_para_el_bot(pagina):
    f = GraphFalso().poner("respuesta", error(100, 33)).poner("existe", error(100, 33))
    g = f.graph()
    for n in range(3):
        meter_comentario(pagina, f"c{n}", f"Persona {n}", user_id=f"u{n}")
    for n in range(3):
        procesar.procesar_comentario(pagina, g, f"c{n}", AHORA + timedelta(minutes=n), random.Random(1))
    assert pagina.execute("SELECT modo FROM estado_bot WHERE id = 1").fetchone()[0] != "activo"
    assert not f.de("dm")
    # 2 «borrados» se saltan; al 3.º en 1 h huele a permisos: el bot se para y ese vuelve a la cola
    assert _fila(pagina, "c2")["estado"] == "pendiente"


def test_sin_internet_no_gasta_la_publica_ni_el_dm(pagina):
    f = GraphFalso().poner("respuesta", httpx.ConnectError, httpx.ConnectError, OK)
    g = f.graph()
    meter_comentario(pagina, "c1", "Ana", user_id="u1")
    for m in (0, 2):
        procesar.procesar_comentario(pagina, g, "c1", AHORA + timedelta(minutes=m), random.Random(1))
    c = _fila(pagina, "c1")
    assert (c["estado"], c["intentos"], c["motivo"]) == ("pendiente", 0, None)
    procesar.procesar_comentario(pagina, g, "c1", AHORA + timedelta(minutes=4), random.Random(1))
    assert _fila(pagina, "c1")["estado"] == "publica_enviada"
