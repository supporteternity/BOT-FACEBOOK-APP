"""Diez escenarios de punta a punta del perfil (petición del usuario, 15 dic): el bot lee los comentarios de los reels
mirando cada reel en el perfil, manda el mensaje privado configurado y responde en público, sin pararse. Con el
cerebro de verdad y el agente falso; sin internet."""

import random
from datetime import UTC, datetime, timedelta

import pytest
from agente_falso import comentario, montar

from bot import alertas, config, textos
from bot.perfil import bucle
from panel.app import sin_trabajar

INICIO = datetime(2026, 12, 15, 17, 0, tzinfo=UTC)  # 10:00 en Utah, lejos del descanso
LANDING = "https://salvaje.example/info"


@pytest.fixture
def bot(conn, monkeypatch):
    monkeypatch.setattr(alertas, "_enviar", lambda *a, **k: True)
    textos.sembrar(conn)
    config.guardar(conn, "landing", LANDING)
    config.guardar(conn, "perfil_modo_prueba", False)
    _, agente, reloj = montar(conn, monkeypatch, INICIO)
    agente.publicaciones = []
    return agente, reloj


def reel(agente, rid):
    """Un reel en la pestaña de reels del perfil (lo que el bot ve al mirar el perfil)."""
    agente.publicaciones.append({"id": rid, "url": f"https://www.facebook.com/reel/{rid}", "tipo": "reel"})
    agente.posts.setdefault(rid, [])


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


def estado(conn, rid, cid):
    fila = conn.execute("SELECT estado FROM comentarios WHERE id = ?", (f"perfil:{rid}_{cid}",)).fetchone()
    return fila[0] if fila else None


def dms_a(agente, persona):
    return agente.mensajes_con(persona, "")


def modo(conn):
    return conn.execute("SELECT modo FROM estado_bot WHERE id = 2").fetchone()[0]


# ---------------------------------------------------------------- 1–3: leer el reel y mandar el DM


def test_1_un_reel_del_perfil_se_lee_y_quien_comenta_recibe_dm_y_respuesta_publica(conn, bot):
    """Sin ninguna notificación: el bot mira el reel en el perfil, lee el comentario y lo atiende entero."""
    agente, reloj = bot
    reel(agente, "900")
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 60)
    agente.posts["900"] = [comentario("1", "701", reloj(), "Info por favor")]
    correr(c, agente, reloj, 6 * 60)
    assert estado(conn, "900", "1") == "completado"
    assert dms_a(agente, "701") == 1
    assert len(agente.respuestas) == 1  # «ya te lo mandé, revisa tus mensajes»


def test_2_el_dm_es_el_mensaje_privado_configurado_con_su_enlace(conn, bot):
    agente, reloj = bot
    reel(agente, "900")
    agente.posts["900"] = [comentario("1", "701", INICIO + timedelta(seconds=30))]
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 6 * 60)
    enviados = [m["texto"] for m in agente.chats["701"] if m["propio"]]
    assert len(enviados) == 1
    assert "salvaje.example/info" in enviados[0]  # {landing} del mensaje privado configurado
    assert "{landing}" not in enviados[0] and "{nombre}" not in enviados[0]


def test_3_varias_personas_en_el_mismo_reel_cada_una_recibe_su_dm_en_orden(conn, bot):
    agente, reloj = bot
    reel(agente, "900")
    agente.posts["900"] = [comentario(str(i), str(700 + i), INICIO + timedelta(seconds=10 * i)) for i in range(1, 6)]
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 30 * 60)
    for i in range(1, 6):
        assert estado(conn, "900", str(i)) == "completado", i
        assert dms_a(agente, str(700 + i)) == 1, i
    orden = [f[0] for f in conn.execute("SELECT comentario_id FROM trabajos_perfil WHERE tipo = 'enviar_dm' "
                                        "ORDER BY id")]
    assert orden == [f"perfil:900_{i}" for i in range(1, 6)]  # por orden de llegada


# ---------------------------------------------------------------- 4–6: sin duplicados ni a quien no toca


def test_4_la_misma_persona_comenta_dos_veces_y_recibe_un_solo_dm(conn, bot):
    agente, reloj = bot
    reel(agente, "900")
    agente.posts["900"] = [comentario("1", "701", INICIO + timedelta(seconds=10)),
                           comentario("2", "701", INICIO + timedelta(seconds=20), "precio?")]
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 15 * 60)
    assert dms_a(agente, "701") == 1
    assert {estado(conn, "900", "1"), estado(conn, "900", "2")} == {"completado", "saltado"}


def test_5_las_respuestas_a_un_comentario_no_reciben_dm(conn, bot):
    """Solo los comentarios de primer nivel (decisión del plan)."""
    agente, reloj = bot
    reel(agente, "900")
    agente.posts["900"] = [comentario("1", "701", INICIO + timedelta(seconds=10)),
                           comentario("2", "702", INICIO + timedelta(seconds=20), "jaja", respuesta_a="1")]
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 10 * 60)
    assert dms_a(agente, "701") == 1 and dms_a(agente, "702") == 0


def test_6_tras_horas_trabajando_nadie_recibe_un_segundo_dm(conn, bot):
    """El bot relee el reel cada minuto durante 3 h: el comentario ya atendido no se vuelve a atender."""
    agente, reloj = bot
    reel(agente, "900")
    agente.posts["900"] = [comentario("1", "701", INICIO + timedelta(seconds=10))]
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 3 * 3600)
    assert dms_a(agente, "701") == 1
    assert sum(len(r) for r in agente.respuestas.values()) == 1  # una sola respuesta pública
    lecturas = conn.execute("SELECT COUNT(*) FROM trabajos_perfil WHERE tipo = 'leer_comentarios'").fetchone()[0]
    assert lecturas >= 60  # siguió leyendo el reel todo el rato


# ---------------------------------------------------------------- 7–10: vigilando siempre, sin pararse


def test_7_un_reel_subido_despues_entra_solo_y_sus_comentarios_reciben_dm(conn, bot):
    """El cliente sube un reel nuevo con el bot ya trabajando: entra al mirar el perfil (cada 5 min)."""
    agente, reloj = bot
    reel(agente, "900")
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 20 * 60)
    reel(agente, "901")
    agente.posts["901"] = [comentario("1", "705", reloj())]
    correr(c, agente, reloj, 12 * 60)
    assert estado(conn, "901", "1") == "completado" and dms_a(agente, "705") == 1


def test_8_comentarios_durante_6_horas_todos_reciben_dm_y_el_bot_no_se_para(conn, bot):
    agente, reloj = bot
    for rid in ("900", "901", "902"):
        reel(agente, rid)
    c = cerebro(conn, agente, reloj)
    personas = []
    for n in range(18):  # uno cada 20 min, repartidos entre los tres reels
        rid = ("900", "901", "902")[n % 3]
        persona = str(800 + n)
        agente.posts[rid].append(comentario(str(n), persona, reloj()))
        personas.append((rid, str(n), persona))
        correr(c, agente, reloj, 20 * 60)
        assert modo(conn) == "activo"
    correr(c, agente, reloj, 10 * 60)
    for rid, cid, persona in personas:
        assert estado(conn, rid, cid) == "completado", (rid, cid)
        assert dms_a(agente, persona) == 1, persona
    assert not sin_trabajar(conn, reloj())  # la alarma del panel no salta


def test_9_si_no_se_le_puede_escribir_contesta_en_publico_y_sigue_con_los_demas(conn, bot):
    agente, reloj = bot
    reel(agente, "900")
    agente.cerrados.add("701")  # Messenger no le deja escribir a esta persona
    agente.posts["900"] = [comentario("1", "701", INICIO + timedelta(seconds=10)),
                           comentario("2", "702", INICIO + timedelta(seconds=20))]
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 15 * 60)
    assert estado(conn, "900", "1") == "completado_alt"  # respuesta pública alternativa
    assert estado(conn, "900", "2") == "completado" and dms_a(agente, "702") == 1


def test_10_si_la_computadora_se_apaga_un_rato_los_comentarios_esperan_y_salen_al_volver(conn, bot):
    agente, reloj = bot
    reel(agente, "900")
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 5 * 60)
    agente.conectado = False
    agente.posts["900"] = [comentario("1", "701", reloj())]
    correr(c, agente, reloj, 20 * 60)
    assert modo(conn) == "computadora_desconectada" and dms_a(agente, "701") == 0
    agente.conectado = True
    correr(c, agente, reloj, 10 * 60)
    assert modo(conn) == "activo"
    assert estado(conn, "900", "1") == "completado" and dms_a(agente, "701") == 1
