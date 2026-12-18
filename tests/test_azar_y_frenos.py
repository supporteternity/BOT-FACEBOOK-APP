"""Cristian, 18 dic: esperas y orden al azar, freno de los DM por el límite de Facebook y parada tras 3 fallos.

- Entre un comentario y el siguiente, 30-60 s al azar; entre los dos pasos de un comentario, 5-20 s al azar.
- El orden se sortea: pública → DM, o DM → pública. Si el DM falla del todo, la pública sale igual.
- «Límite de solicitudes de mensaje»: los DM se frenan 24 h (esperan en la cola); la respuesta pública sigue.
- 3 DM fallidos seguidos: los DM se paran hasta «Reanudar». Las dos cosas dejan evento (popup) y correo.
"""

from __future__ import annotations

import random
from datetime import timedelta

import pytest
from canal_falso import meter_perfil
from test_v2_orden import Falso, base, canal, falso, fila, meter, uno  # noqa: F401 (fixtures)

from bot import alertas, config, procesar
from bot.canal import PAGINA, PERFIL, ParadaCanal
from bot.graph import ErrorRed
from bot.perfil import ritmo as ritmo_perfil
from bot.ritmo import _fecha
from conftest import AHORA


@pytest.fixture
def cliente_admin(conn):
    from fastapi.testclient import TestClient

    from panel.app import crear_app

    (config.carpeta_datos() / ".env").write_text("PANEL_CONTRASENA=clave-de-prueba\n", encoding="utf-8")
    c = TestClient(crear_app(), base_url="http://127.0.0.1")
    assert c.post("/entrar", data={"contrasena": "clave-de-prueba"}, follow_redirects=False).status_code == 303
    return c


@pytest.fixture
def dm_primero(monkeypatch):
    monkeypatch.setattr(procesar, "PROB_DM_PRIMERO", 1.0)


@pytest.fixture
def correos(monkeypatch):
    enviados = []
    monkeypatch.setattr(alertas, "_enviar", lambda asunto, cuerpo, dest, adjunto=None: enviados.append(asunto) or True)
    return enviados


# ---------------------------------------------------------------- esperas


def test_pausa_del_perfil_entre_30_y_60_y_variada(conn):
    ps = [ritmo_perfil.pausa(conn, AHORA, random.Random(i)).total_seconds() for i in range(300)]
    assert min(ps) >= 30 and max(ps) <= 60
    assert max(ps) - min(ps) > 20  # de verdad varía, no es siempre la misma


def test_espera_entre_pasos_5_a_20_al_azar(monkeypatch):
    monkeypatch.setattr(procesar, "ENTRE_PASOS", (5.0, 20.0))
    ws = [(_fecha(procesar._luego(AHORA)) - AHORA).total_seconds() for _ in range(300)]
    assert min(ws) >= 5 and max(ws) <= 20 and max(ws) - min(ws) > 8


def test_pagina_espera_30_a_60_desde_la_ultima_accion(base, falso):
    c1 = meter(base, PAGINA, 1, persona="1")
    uno(base, falso, c1, PAGINA)  # pública
    uno(base, falso, c1, PAGINA, AHORA + timedelta(seconds=5))  # DM
    c2 = meter(base, PAGINA, 2, persona="2")
    assert procesar._antes_de_su_turno(base, AHORA + timedelta(seconds=5 + 29), PAGINA)
    assert not procesar._antes_de_su_turno(base, AHORA + timedelta(seconds=5 + 61), PAGINA)
    # la misma espera en cada consulta (semilla = hora de la última acción): no se «sortea» hasta que toque
    vistos = {procesar._antes_de_su_turno(base, AHORA + timedelta(seconds=5 + 45), PAGINA) for _ in range(20)}
    assert len(vistos) == 1
    assert c2


def test_el_panel_ya_no_tiene_cada_cuanto_escribe():
    assert "perfil_cada_dm" not in config.DEFAULTS and "cada_dm" not in config.DEFAULTS
    assert not hasattr(config, "CADAS")


# ---------------------------------------------------------------- orden al azar


def test_el_orden_se_sortea_mitad_y_mitad(monkeypatch):
    monkeypatch.setattr(procesar, "PROB_DM_PRIMERO", 0.5)
    monkeypatch.setattr(procesar, "_AZAR", random.Random(7))
    n = sum(procesar._dm_primero() for _ in range(1000))
    assert 400 < n < 600


def test_dm_primero_luego_publica(base, falso, canal, dm_primero):
    cid = meter(base, canal, 1)
    assert uno(base, falso, cid, canal) == "dm_enviado" and falso.pasos == ["dm"]
    assert fila(base, cid)["dm_en"] is not None
    # antes de sus 5 s no sale la pública
    assert uno(base, falso, cid, canal, AHORA + timedelta(seconds=4)) == "dm_enviado" and falso.pasos == ["dm"]
    assert uno(base, falso, cid, canal, AHORA + timedelta(seconds=5)) == "completado"
    assert falso.pasos == ["dm", "responder"]
    assert fila(base, cid)["publica_en"] is not None


def test_dm_primero_que_falla_del_todo_la_publica_sale_igual(base, falso, canal, dm_primero):
    cid = meter(base, canal, 1)
    falso.poner("enviar_dm_comentario", ErrorRed("no salió", quiza_enviado=False),
                ErrorRed("no salió", quiza_enviado=False))
    assert uno(base, falso, cid, canal) == "pendiente"  # 1.er fallo: reintento a los 5 min, sigue con el DM primero
    assert fila(base, cid)["motivo"] == procesar.DM_PRIMERO
    assert uno(base, falso, cid, canal, AHORA + timedelta(minutes=5)) == "dm_enviado"  # 2.º fallo
    assert uno(base, falso, cid, canal, AHORA + timedelta(minutes=5, seconds=5)) == "fallido"
    assert falso.pasos == ["dm", "dm", "responder"]
    f = fila(base, cid)
    assert f["motivo"] == procesar.DM_FALLIDO and f["publica_en"] is not None


def test_dm_primero_comentario_borrado_el_dm_ya_salio(base, falso, canal, dm_primero):
    cid = meter(base, canal, 1)
    falso.poner("responder_comentario", {"existe": False})
    uno(base, falso, cid, canal)
    assert uno(base, falso, cid, canal, AHORA + timedelta(seconds=5)) == "completado"
    assert falso.pasos == ["dm", "responder"]


def test_dm_primero_en_el_aire_nunca_se_repite(base, falso, canal, dm_primero):
    cid = meter(base, canal, 1)
    base.execute("UPDATE comentarios SET motivo = 'dm_incierto', intentos = 1 WHERE id = ?", (cid,))
    base.commit()
    assert uno(base, falso, cid, canal) == "dm_enviado" and falso.pasos == []  # cuenta como enviado
    assert uno(base, falso, cid, canal, AHORA + timedelta(seconds=5)) == "completado"
    assert falso.pasos == ["responder"]


def test_misma_persona_un_solo_dm_con_orden_al_azar(base, falso, canal, monkeypatch):
    """Con el DM ya dado en esa publicación, sus otros comentarios se saltan (como antes del azar)."""
    monkeypatch.setattr(procesar, "PROB_DM_PRIMERO", 0.5)
    monkeypatch.setattr(procesar, "_AZAR", random.Random(3))
    cids = [meter(base, canal, n, persona="777") for n in (1, 2, 3)]
    t = AHORA
    for cid in cids:
        for _ in range(4):
            uno(base, falso, cid, canal, t)
            t += timedelta(seconds=61)
    assert falso.pasos.count("dm") == 1 and falso.pasos.count("responder") == 1
    assert [fila(base, c)["estado"] for c in cids] == ["completado", "saltado", "saltado"]


# ---------------------------------------------------------------- límite de solicitudes


def test_limite_de_solicitudes_frena_solo_los_dm_24_h(base, falso, canal, correos):
    c1 = meter(base, canal, 1, persona="1")
    falso.poner("enviar_dm_comentario", ParadaCanal("limite_solicitudes", True, "límite"))
    uno(base, falso, c1, canal)  # pública
    assert uno(base, falso, c1, canal, AHORA + timedelta(seconds=5)) == "publica_enviada"  # el DM vuelve a la cola
    f = fila(base, c1)
    assert _fecha(f["listo_desde"]) == AHORA + timedelta(seconds=5) + procesar.FRENO_LIMITE
    assert procesar.dms_frenados(base, AHORA + timedelta(hours=1), canal) is not None
    assert base.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'dm_frenado'").fetchone()[0] == 1
    assert any("frenó los mensajes privados" in a for a in correos)
    # el siguiente comentario recibe su pública, pero no su DM
    c2 = meter(base, canal, 2, persona="2")
    t = AHORA + timedelta(minutes=2)
    assert uno(base, falso, c2, canal, t) == "publica_enviada"
    assert uno(base, falso, c2, canal, t + timedelta(seconds=5)) == "publica_enviada"
    assert falso.pasos.count("dm") == 1 and falso.pasos.count("responder") == 2
    # el bucle no se queda atascado: con DM frenados la pública siempre va primero
    assert not procesar.circuito_abierto(base, t, canal)


def test_acabado_el_freno_sale_el_dm_que_esperaba(base, falso, canal, correos):
    c1 = meter(base, canal, 1)
    falso.poner("enviar_dm_comentario", ParadaCanal("limite_solicitudes", True, "límite"), {})
    uno(base, falso, c1, canal)
    uno(base, falso, c1, canal, AHORA + timedelta(seconds=5))
    despues = AHORA + timedelta(seconds=6) + procesar.FRENO_LIMITE
    assert uno(base, falso, c1, canal, despues) == "completado"
    assert falso.pasos == ["responder", "dm", "dm"]


def test_el_agente_reconoce_el_aviso_de_limite():
    from bot.agente.selectores import LIMITE_SOLICITUDES

    texto = ("You've reached the message request limit. There's a limit to how many requests you can send in "
             "24 hours.").casefold().replace("’", "'")
    assert any(f in texto for f in LIMITE_SOLICITUDES)


# ---------------------------------------------------------------- 3 fallos seguidos


def test_tres_dm_fallidos_seguidos_paran_los_dm_hasta_reanudar(base, falso, canal, correos):
    t = AHORA
    for n in (1, 2, 3):
        cid = meter(base, canal, n, persona=str(n))
        falso.poner("enviar_dm_comentario", ErrorRed("no salió", quiza_enviado=False))
        uno(base, falso, cid, canal, t)
        uno(base, falso, cid, canal, t + timedelta(seconds=5))
        t += timedelta(seconds=61)
    assert config.leer(base, procesar.clave_canal(canal, "dm_parado")) is True
    assert base.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'dm_parado'").fetchone()[0] == 1
    assert any("3 fallos seguidos" in a for a in correos)
    assert procesar.dms_frenados(base, t + timedelta(days=3), canal) is not None  # no acaba solo


def test_persona_que_no_acepta_mensajes_no_cuenta_como_fallo(base, falso, canal):
    for n in (1, 2, 3):
        base.execute("INSERT INTO acciones (tipo, comentario_id, resultado, hecho_en, plataforma, duracion_ms) "
                     "VALUES ('dm', ?, ?, ?, ?, 0)", (f"x{n}", "cerrado" if n == 2 else "error",
                                                       (AHORA + timedelta(seconds=n)).isoformat(), canal.plataforma))
    base.commit()
    procesar._revisar_fallos_dm(base, AHORA + timedelta(minutes=1), canal)
    assert config.leer(base, procesar.clave_canal(canal, "dm_parado")) is False


# ---------------------------------------------------------------- panel


def test_popup_sale_y_entendido_lo_quita(cliente_admin, conn):
    conn.execute("INSERT INTO eventos (tipo, detalle, creado_en, plataforma) VALUES ('dm_frenado', 'freno de prueba', "
                 "?, 'facebook_perfil')", (AHORA.isoformat(),))
    conn.commit()
    r = cliente_admin.get("/")
    assert 'id="aviso-dm"' in r.text and "freno de prueba" in r.text
    eid = conn.execute("SELECT MAX(id) FROM eventos").fetchone()[0]
    cliente_admin.post("/aviso-visto", data={"id": str(eid), "volver": "/"})
    assert 'id="aviso-dm"' not in cliente_admin.get("/").text


def test_reanudar_quita_la_parada_de_los_dm(cliente_admin, conn):
    config.guardar(conn, "perfil_dm_parado", True)
    cliente_admin.post("/reanudar", data={"vista": "perfil"})
    assert config.leer(conn, "perfil_dm_parado") is False
    assert conn.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'dm_reanudado'").fetchone()[0] == 1


assert meter_perfil and PERFIL  # usados por los fixtures importados


def test_el_freno_por_limite_no_gasta_el_intento_del_dm(base, falso, canal, correos):
    c1 = meter(base, canal, 1)
    falso.poner("enviar_dm_comentario", ParadaCanal("limite_solicitudes", True, "límite"))
    uno(base, falso, c1, canal)
    uno(base, falso, c1, canal, AHORA + timedelta(seconds=5))
    assert fila(base, c1)["intentos"] == 0 and fila(base, c1)["motivo"] is None
