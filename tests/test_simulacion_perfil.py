"""Simulación de la fase P2 (DISENO-PERFIL.md §8, «Hecho cuando»): con `AgenteFalso`, el cerebro del perfil atiende 20
comentarios con DM y respuesta pública, una persona con los mensajes cerrados, un corte de red a mitad de un DM y de
una respuesta, un checkpoint y un lead (con una lectura de la bandeja perdida). Nada se duplica (I1/I2), lo incierto
nunca se repite a ciegas y el lead no se pierde."""

import json
import random
from datetime import UTC, datetime, timedelta

import pytest
from agente_falso import CUENTA, comentario, montar

from bot import alertas, config, textos
from bot.canal import PERFIL
from bot.perfil import bucle
from bot.perfil import freno as freno_perfil
from bot.perfil.remoto import marca

INICIO = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)  # 11:00 en Utah: lejos del descanso de 02:00
POST = "900"
PERSONAS = [str(1000 + i) for i in range(1, 21)]
CERRADA = "1005"
LEAD = "1003"
TELEFONO = "Mi número es 801 555 1234"


@pytest.fixture
def correos(monkeypatch):
    enviados = []
    monkeypatch.setattr(alertas, "_enviar", lambda asunto, *a, **k: enviados.append(asunto) or True)
    return enviados


def test_simulacion_20_comentarios_sin_duplicar_nada(conn, monkeypatch, correos):
    textos.sembrar(conn)
    config.guardar(conn, "landing", "https://salvaje.example/info")
    config.guardar(conn, "perfil_modo_prueba", False)
    config.guardar(conn, "emails_alerta", ["duena@salvaje.example"])
    _, agente, reloj = montar(conn, monkeypatch, INICIO)
    agente.publicaciones = [{"id": POST, "url": f"https://www.facebook.com/{CUENTA}/posts/{POST}", "tipo": "post"}]
    agente.posts[POST] = [comentario(str(i + 1), p, INICIO + timedelta(minutes=i)) for i, p in enumerate(PERSONAS)]
    # Dos comentarios de antes de vincular: nunca se les escribe.
    agente.posts[POST] += [comentario("90", "2001", INICIO - timedelta(days=1)),
                           comentario("91", "2002", INICIO - timedelta(hours=2))]
    agente.cerrados = {CERRADA}
    agente.cortar("enviar_dm", 8)  # el 8.º DM sale, pero el resultado se pierde por el camino
    agente.cortar("responder", 3)  # la 3.ª respuesta pública se publica, pero el resultado se pierde
    agente.parar_en("enviar_dm", 12, "verificacion", sin_enviar=True)  # checkpoint antes de escribir

    def dormir(s):
        reloj.avanzar(s)
        agente.paso()

    cerebro = bucle.Cerebro(conn, reloj=reloj, dormir=dormir, rng=random.Random(11), sondeo_s=2)
    bucle.arrancar(conn, reloj())
    activada = escrito = resuelto = False
    fin = INICIO + timedelta(hours=14)
    while reloj() < fin:
        agente.latir_si_toca()
        espera = cerebro.vuelta()
        reloj.avanzar(espera)
        agente.paso()
        if not activada and conn.execute("SELECT 1 FROM publicaciones WHERE id = ?", (f"perfil:{POST}",)).fetchone():
            with conn:  # la dueña activa la publicación en el panel (llegan desactivadas)
                conn.execute("UPDATE publicaciones SET activa = 1 WHERE id = ?", (f"perfil:{POST}",))
            activada = True
        if not escrito and agente.mensajes_con(LEAD, marca(POST)):
            agente.escribe_la_persona(LEAD, TELEFONO)  # contesta al DM con su teléfono
            agente.cortar("leer_bandeja", agente._vistos_por_tipo.get("leer_bandeja", 0) + 1)  # esa lectura se pierde
            escrito = True
        modo = conn.execute("SELECT modo FROM estado_bot WHERE id = 2").fetchone()[0]
        if modo == "parado_revision" and not resuelto:
            reloj.avanzar(10 * 60)  # la dueña resuelve la verificación en la computadora y pulsa «Reanudar»
            freno_perfil.reanudar(conn, reloj())
            resuelto = True
        estados = [f[0] for f in conn.execute("SELECT estado FROM comentarios WHERE user_id IN ({}) ".format(
            ",".join("?" * len(PERSONAS))), [f"perfil:{p}" for p in PERSONAS])]
        lead = conn.execute("SELECT confirmacion FROM leads").fetchone()
        if len(estados) == 20 and all(e in ("completado", "completado_alt") for e in estados) and lead \
                and lead[0] == "enviada":
            break
    else:
        pytest.fail("La simulación no terminó en 14 h simuladas")

    # Todos atendidos: 19 con DM y respuesta; la cerrada, con la respuesta alternativa.
    estados = dict(conn.execute("SELECT user_id, estado FROM comentarios").fetchall())
    for p in PERSONAS:
        assert estados[f"perfil:{p}"] == ("completado_alt" if p == CERRADA else "completado"), p
    assert estados["perfil:2001"] == "saltado" and estados["perfil:2002"] == "saltado"

    # I1: un DM por persona y publicación, contado en el chat de Facebook (falso).
    for p in PERSONAS:
        assert agente.mensajes_con(p, marca(POST)) == (0 if p == CERRADA else 1), p
    assert "2001" not in agente.chats and "2002" not in agente.chats
    # Una sola respuesta pública por comentario (también la que se cortó).
    assert sorted(agente.respuestas) == sorted(str(i + 1) for i in range(20))
    assert all(len(r) == 1 for r in agente.respuestas.values())

    # I2: «revisa tus mensajes» solo con el DM confirmado.
    con_dm = {f[0] for f in conn.execute("SELECT comentario_id FROM acciones WHERE tipo = 'dm' AND resultado = 'ok'")}
    con_respuesta = {f[0] for f in conn.execute("SELECT comentario_id FROM acciones WHERE tipo = 'respuesta' "
                                                "AND resultado = 'ok'")}
    assert con_respuesta <= con_dm and len(con_respuesta) == 19
    assert conn.execute("SELECT COUNT(*) FROM acciones WHERE tipo = 'respuesta_alt' AND resultado = 'ok'"
                        ).fetchone()[0] == 1

    # Lo incierto no se repitió a ciegas: el DM cortado se comprobó en el chat, nunca se reenvió.
    tid_cortado = next(t for t, tipo in agente.perdidos if tipo == "enviar_dm")
    cid_cortado = conn.execute("SELECT comentario_id FROM trabajos_perfil WHERE id = ?", (tid_cortado,)).fetchone()[0]
    por_tipo = dict(conn.execute("SELECT tipo, COUNT(*) FROM trabajos_perfil WHERE comentario_id = ? GROUP BY tipo",
                                 (cid_cortado,)).fetchall())
    assert por_tipo["enviar_dm"] == 1 and por_tipo["dm_ya_enviado"] == 1
    assert conn.execute("SELECT estado FROM trabajos_perfil WHERE id = ?", (tid_cortado,)).fetchone()[0] == "caducado"
    # La respuesta cortada se comprobó con `ya_respondido` y no se publicó otra.
    tid_resp = next(t for t, tipo in agente.perdidos if tipo == "responder")
    cid_resp = conn.execute("SELECT comentario_id FROM trabajos_perfil WHERE id = ?", (tid_resp,)).fetchone()[0]
    assert conn.execute("SELECT COUNT(*) FROM trabajos_perfil WHERE comentario_id = ? AND tipo = 'ya_respondido'",
                        (cid_resp,)).fetchone()[0] >= 1

    # El checkpoint paró el perfil; tras «Reanudar», ese comentario se atendió una sola vez.
    assert resuelto
    assert conn.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'perfil_revision'").fetchone()[0] == 1
    assert any("necesita a una persona" in a for a in correos)

    # El lead: no se perdió con la lectura cortada, no se duplicó y se confirmó una vez.
    leads = conn.execute("SELECT * FROM leads").fetchall()
    assert len(leads) == 1 and leads[0]["user_id"] == f"perfil:{LEAD}" and leads[0]["plataforma"] == PERFIL.plataforma
    assert leads[0]["telefono"] and leads[0]["confirmacion"] == "enviada"
    assert conn.execute("SELECT COUNT(*) FROM mensajes WHERE user_id = ? AND de = 'persona'",
                        (f"perfil:{LEAD}",)).fetchone()[0] == 1
    assert sum(1 for m in agente.chats[LEAD] if m["propio"]) == 2  # el DM y la confirmación del número
    assert any(tipo == "leer_bandeja" for _, tipo in agente.perdidos)

    # Ningún trabajo se entregó dos veces ni quedó a medias; ninguna respuesta tardía cambió nada.
    assert conn.execute("SELECT COUNT(*) FROM trabajos_perfil WHERE estado IN ('pendiente', 'entregado')"
                        ).fetchone()[0] == 0
    assert len({tid for tid, _, _ in agente.hechos}) == len(agente.hechos)
    for t in conn.execute("SELECT * FROM trabajos_perfil WHERE estado = 'hecho'"):
        assert t["entregado_en"] and json.loads(t["resultado"])
