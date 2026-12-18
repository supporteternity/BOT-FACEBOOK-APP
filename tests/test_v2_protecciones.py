"""Las protecciones que solo cubrían los 160 tests del flujo viejo (DM → pública), escritas para el flujo nuevo
(Cristian, 18 dic, A1: «Borrar y cubrir lo que vale»). Lo que se prueba es lo que importa de cada una: no se repite
nada, no se pierde el comentario y el bot se para cuando debe. Con el `CanalFalso`: nada sale a internet."""

from __future__ import annotations

import random
from datetime import timedelta

import pytest
from conftest import AHORA
from test_v2_orden import Falso, base, canal, falso, fila, meter, uno  # noqa: F401 (fixtures)

from bot import config, procesar
from bot.canal import PAGINA, PERFIL, ParadaCanal
from bot.graph import ErrorRed, GraphError


def modo(conn, canal):
    return conn.execute("SELECT modo FROM estado_bot WHERE id = ?", (canal.fila_estado,)).fetchone()[0]


def acciones(conn, tipo):
    return conn.execute("SELECT COUNT(*) FROM acciones WHERE tipo = ? AND resultado = 'ok'", (tipo,)).fetchone()[0]


# ---------------------------------------------------------------- 100/33 (Página)


@pytest.fixture
def pagina(base, falso):
    return base, falso


def test_100_33_en_la_publica_con_el_comentario_borrado_solo_salta_ese(base):
    falso = Falso(procesar_pagina_id := "page-1")  # noqa: F841
    cid = meter(base, PAGINA, 1)
    falso.poner("responder_comentario", GraphError("no existe", 400, 100, 33))
    falso.poner("comentario_existe", False)
    assert uno(base, falso, cid, PAGINA) == "saltado"
    assert fila(base, cid)["motivo"] == procesar.NO_EXISTE and "dm" not in falso.pasos
    assert modo(base, PAGINA) == "activo"


def test_100_33_con_el_comentario_ahi_es_permisos_y_no_se_pierde(base):
    falso = Falso("page-1")
    cid = meter(base, PAGINA, 1)
    falso.poner("responder_comentario", GraphError("permisos", 400, 100, 33))
    falso.poner("comentario_existe", True)
    uno(base, falso, cid, PAGINA)
    assert modo(base, PAGINA) != "activo"  # el bot se para
    assert fila(base, cid)["estado"] in procesar.EN_COLA  # y el comentario sigue en la cola


def test_muchos_100_33_seguidos_es_permisos(base):
    falso = Falso("page-1")
    t = AHORA
    for n in range(1, procesar.BORRADOS_ANTES_DE_PARAR + 1):
        cid = meter(base, PAGINA, n, persona=str(n))
        falso.poner("responder_comentario", GraphError("no existe", 400, 100, 33))
        falso.poner("comentario_existe", False)
        uno(base, falso, cid, PAGINA, t)
        t += timedelta(seconds=61)
    assert modo(base, PAGINA) != "activo"


# ---------------------------------------------------------------- permisos y token


@pytest.mark.parametrize("error", [GraphError("token", 401, 190), GraphError("permisos", 403, 200)])
def test_dm_sin_permisos_o_token_para_el_bot_y_el_comentario_espera(base, error):
    falso = Falso("page-1")
    cid = meter(base, PAGINA, 1)
    falso.poner("enviar_dm_comentario", error)
    uno(base, falso, cid, PAGINA)
    uno(base, falso, cid, PAGINA, AHORA + timedelta(seconds=5))
    assert modo(base, PAGINA) != "activo"
    f = fila(base, cid)
    assert f["estado"] in procesar.EN_COLA and f["dm_en"] is None  # nadie recibió nada y no se pierde
    assert falso.pasos.count("responder") == 1  # la pública no se repite


def test_publica_sin_permisos_para_el_bot_y_no_se_publica_dos_veces(base):
    falso = Falso("page-1")
    cid = meter(base, PAGINA, 1)
    falso.poner("responder_comentario", GraphError("permisos", 403, 200))
    uno(base, falso, cid, PAGINA)
    assert modo(base, PAGINA) != "activo"
    assert fila(base, cid)["estado"] == "pendiente" and fila(base, cid)["publica_en"] is None


# ---------------------------------------------------------------- límite de Meta (Página)


def test_limite_de_meta_espera_y_no_repite(base):
    falso = Falso("page-1")
    cid = meter(base, PAGINA, 1)
    falso.poner("enviar_dm_comentario", GraphError("límite", 400, 613))
    uno(base, falso, cid, PAGINA)
    uno(base, falso, cid, PAGINA, AHORA + timedelta(seconds=5))
    f = fila(base, cid)
    assert f["estado"] in procesar.EN_COLA and f["dm_en"] is None
    assert procesar._fecha(f["listo_desde"]) >= AHORA + timedelta(minutes=30)  # espera, no martillea
    assert falso.pasos == ["responder", "dm"]


# ---------------------------------------------------------------- cortacircuitos


def test_cortacircuitos_del_perfil_tras_5_temporales_seguidos(base):
    falso = Falso("perfil:100200300")
    t = AHORA
    for n in range(1, procesar.CORTE_ERRORES + 1):
        cid = meter(base, PERFIL, n, persona=str(n))
        falso.poner("responder_comentario", ErrorRed("5xx", quiza_enviado=False),
                    ErrorRed("5xx", quiza_enviado=False))
        uno(base, falso, cid, PERFIL, t)
        procesar.revisar_cortacircuitos(base, t, PERFIL)
        t += timedelta(seconds=61)
    # el perfil sigue solo (§12): no se para, pero avisa una vez
    assert base.execute("SELECT COUNT(*) FROM eventos WHERE tipo = ?", (PERFIL.ev_caida,)).fetchone()[0] == 1


# ---------------------------------------------------------------- tope diario


def test_tope_diario_lleno_el_comentario_espera_sin_perderse(base, canal):
    falso = Falso("page-1" if canal is PAGINA else "perfil:100200300")
    config.guardar(base, procesar.clave_canal(canal, "tope_diario_dm"), 100 if canal is PERFIL else 250)
    tope = config.leer(base, procesar.clave_canal(canal, "tope_diario_dm"))
    with base:
        base.executemany("INSERT INTO acciones (tipo, resultado, hecho_en, plataforma) VALUES ('dm', 'ok', ?, ?)",
                         [((AHORA - timedelta(hours=1)).isoformat(), canal.plataforma)] * tope)
    cid = meter(base, canal, 1)
    assert uno(base, falso, cid, canal) == "pendiente" and falso.pasos == []


# ---------------------------------------------------------------- nada se repite


def test_dos_procesos_con_la_misma_fila_no_repiten_la_publica(base, canal):
    falso = Falso("page-1" if canal is PAGINA else "perfil:100200300")
    cid = meter(base, canal, 1)
    vieja = fila(base, cid)
    uno(base, falso, cid, canal)  # el proceso A hace la pública
    # el proceso B tenía la fila de antes: su reclamo no casa y no llama a Facebook
    assert procesar._reclamar(base, vieja, AHORA, motivo=procesar.PUBLICA_INCIERTA) is False
    assert falso.pasos == ["responder"]


def test_parada_del_perfil_antes_de_enviar_no_gasta_y_corta(base):
    falso = Falso("perfil:100200300")
    cid = meter(base, PERFIL, 1)
    uno(base, falso, cid, PERFIL)
    falso.poner("enviar_dm_comentario", ParadaCanal("verificacion", True, "checkpoint"))
    with pytest.raises(ParadaCanal):
        uno(base, falso, cid, PERFIL, AHORA + timedelta(seconds=5))
    f = fila(base, cid)
    assert f["estado"] == procesar.PUBLICA_ENVIADA and f["dm_en"] is None and f["motivo"] is None


def test_parada_del_perfil_tras_pulsar_cuenta_como_enviado_y_nunca_se_repite(base):
    falso = Falso("perfil:100200300")
    cid = meter(base, PERFIL, 1)
    uno(base, falso, cid, PERFIL)
    falso.poner("enviar_dm_comentario", ParadaCanal("desconocido", False, "aviso tras Intro"))
    with pytest.raises(ParadaCanal):
        uno(base, falso, cid, PERFIL, AHORA + timedelta(seconds=5))
    f = fila(base, cid)
    assert f["estado"] == "completado" and f["motivo"] == procesar.DM_INCIERTO
    assert not procesar.reintentar(base, cid, AHORA + timedelta(hours=1))


# ---------------------------------------------------------------- canales separados


def test_el_lote_de_un_canal_no_toca_los_comentarios_del_otro(base):
    c_pag = meter(base, PAGINA, 1, persona="1")
    c_per = meter(base, PERFIL, 2, persona="2")
    f_pag, f_per = Falso("page-1"), Falso("perfil:100200300")
    procesar.procesar_lote(base, f_pag, AHORA, random.Random(1), canal=PAGINA)
    assert fila(base, c_per)["estado"] == "pendiente" and fila(base, c_pag)["estado"] != "pendiente"
    procesar.procesar_lote(base, f_per, AHORA, random.Random(1), canal=PERFIL)
    assert fila(base, c_per)["estado"] != "pendiente"
    assert all(c == c_pag for _, (c, *_r) in f_pag.llamadas if _ in ("responder_comentario", "enviar_dm_comentario"))


def test_permisos_de_la_pagina_no_paran_el_perfil(base):
    falso = Falso("page-1")
    cid = meter(base, PAGINA, 1)
    falso.poner("responder_comentario", GraphError("permisos", 403, 200))
    uno(base, falso, cid, PAGINA)
    assert modo(base, PAGINA) != "activo" and modo(base, PERFIL) == "activo"


# ---------------------------------------------------------------- simulación con el orden al azar


@pytest.mark.parametrize("semilla", [1, 2, 3])
def test_simulacion_20_comentarios_con_orden_al_azar_sin_duplicar_nada(base, canal, monkeypatch, semilla):
    """20 comentarios de 12 personas (algunas comentan dos veces), orden al azar, algunos fallos. Al final: nunca dos
    DM a la misma persona en la publicación, nunca dos públicas al mismo comentario, y nadie queda a medias."""
    monkeypatch.setattr(procesar, "PROB_DM_PRIMERO", 0.5)
    monkeypatch.setattr(procesar, "_AZAR", random.Random(semilla))
    monkeypatch.setattr(procesar, "ENTRE_PASOS", (5.0, 20.0))
    falso = Falso("page-1" if canal is PAGINA else "perfil:100200300")
    azar = random.Random(semilla)
    cids = [meter(base, canal, n, persona=str(n % 12)) for n in range(1, 21)]
    for _ in range(6):  # unos cuantos fallos sueltos del DM
        falso.poner("enviar_dm_comentario", {})
    t = AHORA
    for _ in range(400):
        procesar.procesar_lote(base, falso, t, azar, maximo=1, canal=canal)
        t += timedelta(seconds=21)
    pubs = [c for m, (c, *_r) in falso.llamadas if m == "responder_comentario"]
    dms = [c for m, (c, *_r) in falso.llamadas if m == "enviar_dm_comentario"]
    print(f"semilla {semilla} {canal.nombre}: {len(pubs)} públicas, {len(dms)} DM")
    assert len(pubs) >= 10 and len(dms) >= 8  # de verdad se trabajó (si no, el test no prueba nada)
    assert len(pubs) == len(set(pubs))
    personas = [fila(base, c)["user_id"] for c in dms]
    assert len(personas) == len(set(personas))
    estados = {fila(base, c)["estado"] for c in cids}
    assert estados <= {"completado", "saltado", "fallido"}, estados
