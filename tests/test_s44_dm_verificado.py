"""CONTRATOS §44.5 b (decisión del usuario, 16 dic): en el perfil, el DM de un comentario nuevo solo sale si el
comentario está en su publicación. El 16 dic una lectura guardó comentarios de OTRO reel bajo un reel del cliente y
a uno (Desmond Salmon) le salió el DM; solo al responder en público se vio «No se encontró el comentario … en su
publicación». Con el cerebro de verdad y el agente falso; sin internet."""

import random
from datetime import UTC, datetime, timedelta

import pytest
from agente_falso import comentario, montar
from canal_falso import CanalFalso, meter_perfil, perfil_activo

from bot import alertas, config, procesar, textos
from bot.canal import PERFIL, ParadaCanal
from bot.graph import ErrorRed
from bot.perfil import bucle
from panel.admin import EVENTOS

INICIO = datetime(2026, 12, 16, 17, 0, tzinfo=UTC)  # 10:00 en Utah, lejos del descanso
LANDING = "https://salvaje.example/info"


@pytest.fixture
def bot(conn, monkeypatch):
    monkeypatch.setattr(alertas, "_enviar", lambda *a, **k: True)
    textos.sembrar(conn)
    config.guardar(conn, "landing", LANDING)
    config.guardar(conn, "perfil_modo_prueba", False)
    _, agente, reloj = montar(conn, monkeypatch, INICIO)
    agente.publicaciones = [{"id": "900", "url": "https://www.facebook.com/reel/900", "tipo": "reel"}]
    agente.posts["900"] = []
    return agente, reloj


def cerebro(conn, agente, reloj):
    def dormir(s):
        reloj.avanzar(s)
        agente.paso()
    return bucle.Cerebro(conn, reloj=reloj, dormir=dormir, rng=random.Random(11), sondeo_s=2)


def correr(c, agente, reloj, segundos):
    fin = reloj() + timedelta(seconds=segundos)
    while reloj() < fin:
        agente.latir_si_toca()
        espera = c.vuelta()
        reloj.avanzar(espera)
        agente.paso()


def fila(conn, cid):
    return conn.execute("SELECT estado, motivo FROM comentarios WHERE id = ?", (f"perfil:900_{cid}",)).fetchone()


def trabajos_de(conn, cid):
    return [f[0] for f in conn.execute("SELECT tipo FROM trabajos_perfil WHERE comentario_id = ? ORDER BY id",
                                       (f"perfil:900_{cid}",))]


def test_un_comentario_que_no_esta_en_su_publicacion_no_recibe_dm(conn, bot):
    """El caso del 16 dic: la lectura trae un comentario de otro reel. Antes le salía el DM; ahora `saltado/no_esta`,
    sin DM, sin respuesta pública y con el evento `comentario_no_esta`."""
    agente, reloj = bot
    agente.posts["900"] = [comentario("1", "701", INICIO + timedelta(seconds=30), "Nice shot")]
    agente.ajenos = {"1"}
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 6 * 60)
    assert tuple(fila(conn, "1")) == ("saltado", "no_esta")
    assert agente.mensajes_con("701", "") == 0
    assert agente.respuestas == {}
    assert "enviar_dm" not in trabajos_de(conn, "1") and "responder" not in trabajos_de(conn, "1")
    assert conn.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'comentario_no_esta'").fetchone()[0] == 1
    assert EVENTOS["comentario_no_esta"][1] == "aviso"


def test_un_comentario_que_si_esta_recibe_dm_y_respuesta_tras_comprobarlo(conn, bot):
    agente, reloj = bot
    agente.posts["900"] = [comentario("1", "701", INICIO + timedelta(seconds=30), "Info por favor")]
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 6 * 60)
    assert fila(conn, "1")["estado"] == "completado"
    assert agente.mensajes_con("701", "") == 1
    assert len(agente.respuestas["1"]) == 1
    tipos = trabajos_de(conn, "1")
    assert tipos.index("ya_respondido") < tipos.index("enviar_dm")  # comprobado ANTES del DM
    assert tipos.count("enviar_dm") == 1


def test_el_ajeno_no_frena_a_los_de_detras(conn, bot):
    """§22: un comentario que no está no gasta la pausa de «Cada cuánto escribe»."""
    agente, reloj = bot
    momento = INICIO + timedelta(seconds=30)
    agente.posts["900"] = [comentario("1", "701", momento), comentario("2", "702", momento + timedelta(seconds=1))]
    agente.ajenos = {"1"}
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 6 * 60)
    assert fila(conn, "1")["motivo"] == "no_esta"
    assert fila(conn, "2")["estado"] == "completado"
    assert agente.mensajes_con("702", "") == 1 and agente.mensajes_con("701", "") == 0


def test_si_la_comprobacion_falla_no_sale_el_dm_y_se_reintenta(conn, bot, monkeypatch):
    agente, reloj = bot
    agente.posts["900"] = [comentario("1", "701", INICIO + timedelta(seconds=30))]
    original = agente._ya_respondido
    fallos = {"n": 2}

    def a_veces(d):
        if fallos["n"]:
            fallos["n"] -= 1
            return {"ok": True, "respondido": None, "existe": None}  # la página no cargó: no se sabe
        return original(d)

    monkeypatch.setattr(agente, "_ya_respondido", a_veces)
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 3 * 60)
    assert agente.mensajes_con("701", "") == 0  # sin saberlo, nunca el DM
    assert fila(conn, "1")["estado"] in ("pendiente", "reintentar")
    correr(c, agente, reloj, 10 * 60)
    assert fila(conn, "1")["estado"] == "completado"
    assert agente.mensajes_con("701", "") == 1


def test_agente_viejo_sin_existe_sigue_mandando_dms_a_lo_que_esta(conn, bot):
    """Un agente que no conoce `existe`: si pudo mirar las respuestas, el comentario se abrió (está)."""
    agente, reloj = bot
    agente.viejo = True
    agente.posts["900"] = [comentario("1", "701", INICIO + timedelta(seconds=30))]
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 6 * 60)
    assert fila(conn, "1")["estado"] == "completado"
    assert agente.mensajes_con("701", "") == 1


def test_agente_viejo_y_comentario_ajeno_nunca_manda_el_dm(conn, bot):
    agente, reloj = bot
    agente.viejo = True
    agente.posts["900"] = [comentario("1", "701", INICIO + timedelta(seconds=30))]
    agente.ajenos = {"1"}
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 30 * 60)
    assert agente.mensajes_con("701", "") == 0
    assert "enviar_dm" not in trabajos_de(conn, "1")


# ---------------------------------------------------------------- procesar con el canal falso


def test_modo_prueba_no_comprueba_nada(conn):
    textos.sembrar(conn)
    config.guardar(conn, "landing", LANDING)
    perfil_activo(conn)
    cid = meter_perfil(conn, 1, recibido_en="2026-12-16T16:59:00+00:00")
    canal = CanalFalso()
    assert procesar.procesar_comentario(conn, canal, cid, INICIO, random.Random(1), PERFIL) == "simulado"
    assert canal.de("comentario_en_publicacion") == []


def test_canal_no_esta_salta_sin_dm(conn):
    textos.sembrar(conn)
    config.guardar(conn, "landing", LANDING)
    config.guardar(conn, "perfil_modo_prueba", False)
    perfil_activo(conn)
    cid = meter_perfil(conn, 1, recibido_en="2026-12-16T16:59:00+00:00")
    canal = CanalFalso().poner("comentario_en_publicacion", False)
    assert procesar.procesar_comentario(conn, canal, cid, INICIO, random.Random(1), PERFIL) == "saltado"
    assert canal.de("enviar_dm_comentario") == [] and canal.publicados == []
    c = conn.execute("SELECT motivo, intentos, dm_texto_id FROM comentarios WHERE id = ?", (cid,)).fetchone()
    assert c["motivo"] == "no_esta" and c["dm_texto_id"] is None


def test_canal_fallo_de_red_al_comprobar_es_un_reintento_sin_dm(conn):
    textos.sembrar(conn)
    config.guardar(conn, "landing", LANDING)
    config.guardar(conn, "perfil_modo_prueba", False)
    perfil_activo(conn)
    cid = meter_perfil(conn, 1, recibido_en="2026-12-16T16:59:00+00:00")
    canal = CanalFalso().poner("comentario_en_publicacion", ErrorRed("sin red", quiza_enviado=False))
    assert procesar.procesar_comentario(conn, canal, cid, INICIO, random.Random(1), PERFIL) == "reintentar"
    assert canal.de("enviar_dm_comentario") == []
    c = conn.execute("SELECT motivo, intentos, listo_desde FROM comentarios WHERE id = ?", (cid,)).fetchone()
    assert c["motivo"] is None and c["intentos"] == 1 and c["listo_desde"]  # nunca «dm_incierto»: no salió nada


def test_canal_parada_al_comprobar_corta_sin_dm(conn):
    textos.sembrar(conn)
    config.guardar(conn, "landing", LANDING)
    config.guardar(conn, "perfil_modo_prueba", False)
    perfil_activo(conn)
    cid = meter_perfil(conn, 1, recibido_en="2026-12-16T16:59:00+00:00")
    canal = CanalFalso().poner("comentario_en_publicacion", ParadaCanal("captcha", True, "guion"))
    with pytest.raises(ParadaCanal):
        procesar.procesar_comentario(conn, canal, cid, INICIO, random.Random(1), PERFIL)
    assert canal.de("enviar_dm_comentario") == []
    assert conn.execute("SELECT motivo FROM comentarios WHERE id = ?", (cid,)).fetchone()[0] is None
