"""Plan 2.0, cierre de dos hallazgos menores del revisor.

1. Lo antiguo (`bot/perfil/antiguos.py`) ya no apunta `dm_en` dentro de un `except IntegrityError`: con el índice único
   «un DM por persona y publicación» sobre `dm_en` (migraciones v4/v5 de `bot/db.py`), el camino real de lo antiguo no
   lanza `IntegrityError` ni deja un segundo DM apuntado, haya o no otra fila de la misma persona con `dm_en`.
2. `computadora.version_minima` devuelve la mínima del código ("2.0.0") con el ajuste de fábrica vacío.
"""

import random
from datetime import timedelta

import pytest
from canal_falso import CanalFalso, perfil_activo
from conftest import AHORA
from test_antiguos_perfil import LANDING, antiguo, fila

from bot import alertas, config, procesar, textos
from bot.canal import PERFIL
from bot.perfil import VERSION_MINIMA_AGENTE, antiguos, computadora
from bot.ritmo import iso


@pytest.fixture
def base(conn, monkeypatch):
    monkeypatch.setattr(alertas, "_enviar", lambda asunto, cuerpo, dest, adjunto=None: True)
    textos.sembrar(conn)
    config.guardar(conn, "landing", LANDING)
    config.guardar(conn, "perfil_modo_prueba", False)
    config.guardar(conn, "perfil_antiguos", True)
    perfil_activo(conn)
    return conn


@pytest.fixture
def canal():
    return CanalFalso()


def atender(conn, canal, ahora=AHORA):
    return antiguos.atender(conn, canal, ahora, random.Random(1))


def lote(conn, canal, ahora):
    return procesar.procesar_lote(conn, canal, ahora, random.Random(1), maximo=1, canal=PERFIL)


def con_dm(conn, user_id, post="perfil:500"):
    """Filas con `dm_en` de esa persona en esa publicación (el índice único admite como mucho una)."""
    return conn.execute("SELECT id FROM comentarios WHERE user_id = ? AND post_id = ? AND dm_en IS NOT NULL",
                        (user_id, post)).fetchall()


def ya_con_dm(conn, numero, user_id, post="perfil:500"):
    """Un comentario nuevo de esa persona, ya atendido con su DM (`completado` con `dm_en`)."""
    cid = antiguo(conn, numero, "hola", post=post, hace_dias=1, estado="completado", motivo=None)
    with conn:
        conn.execute("UPDATE comentarios SET user_id = ?, dm_en = ?, publica_en = ? WHERE id = ?",
                     (user_id, iso(AHORA - timedelta(hours=1)), iso(AHORA - timedelta(hours=1)), cid))
    return cid


# ---------------------------------------------------------------- 1. lo antiguo y el índice de dm_en


def test_caso_normal_un_dm_apuntado_sin_integrity_error(base, canal):
    """Antiguo sin otro DM de la persona: pública → 5 s → DM, una sola fila con `dm_en`."""
    cid = antiguo(base, 1, "ventas", persona="42")
    assert atender(base, canal) is True
    lote(base, canal, AHORA + procesar.ESPERA_ANTES_DEL_DM)
    c = fila(base, cid)
    assert (c["estado"], c["motivo"]) == ("completado", None) and c["dm_en"]
    assert [r[0] for r in con_dm(base, "perfil:42")] == [cid]
    assert len(canal.de("enviar_dm_comentario")) == 1


def test_persona_con_dm_en_la_misma_publicacion_no_se_atiende(base, canal):
    """Ya hay otra fila con `dm_en` de la misma persona y publicación: lo antiguo ni la toma (un mensaje por
    persona), no escribe nada y no hay segundo `dm_en`."""
    otro = ya_con_dm(base, 2, "perfil:42")
    cid = antiguo(base, 1, "ventas", persona="42")
    assert atender(base, canal) is False
    assert canal.llamadas == []
    assert (fila(base, cid)["estado"], fila(base, cid)["motivo"]) == ("saltado", "anterior")
    assert [r[0] for r in con_dm(base, "perfil:42")] == [otro]


def test_dm_apuntado_por_otro_mientras_espera_los_5_s(base, canal):
    """La pública del antiguo salió y, antes de su DM, otro comentario de la misma persona y publicación recibió el
    suyo: el DM del antiguo no sale, queda `completado/ya_atendido` sin `dm_en` y sin IntegrityError."""
    cid = antiguo(base, 1, "ventas", persona="42")
    assert atender(base, canal) is True
    assert fila(base, cid)["estado"] == procesar.PUBLICA_ENVIADA
    otro = ya_con_dm(base, 2, "perfil:42")
    lote(base, canal, AHORA + procesar.ESPERA_ANTES_DEL_DM)
    c = fila(base, cid)
    assert (c["estado"], c["motivo"], c["dm_en"]) == ("completado", "ya_atendido", None)
    assert canal.de("enviar_dm_comentario") == []
    assert [r[0] for r in con_dm(base, "perfil:42")] == [otro]


def test_alias_que_resulta_ser_la_persona_que_ya_tenia_dm(base, canal, caplog):
    """Antiguo con alias (`perfil:u:…`, sin número): no se sabe que es la persona 42 hasta que el DM sale y el canal
    devuelve su número. Esa persona ya tenía `dm_en` en la publicación: el índice salta dentro de procesar
    (`_dm_completado`), que lo recoge; el antiguo queda `completado/ya_atendido` sin `dm_en`, sin excepción."""
    otro = ya_con_dm(base, 2, "perfil:42")
    cid = antiguo(base, 1, "ventas", persona="u:ana")
    canal.poner("enviar_dm_comentario", {"recipient_id": "perfil:42", "message_id": "m-1"})
    assert atender(base, canal) is True
    lote(base, canal, AHORA + procesar.ESPERA_ANTES_DEL_DM)
    c = fila(base, cid)
    assert (c["estado"], c["motivo"], c["dm_en"]) == ("completado", "ya_atendido", None)
    assert [r[0] for r in con_dm(base, "perfil:42")] == [otro]
    assert con_dm(base, "perfil:u:ana") == []
    assert len(canal.de("enviar_dm_comentario")) == 1
    assert "la persona ya tenía otro en esa publicación" in caplog.text  # pasó por el except de procesar


# ---------------------------------------------------------------- 2. versión mínima del agente


def test_version_minima_con_el_ajuste_de_fabrica_vacio(conn):
    assert VERSION_MINIMA_AGENTE == "2.0.0"
    assert config.leer(conn, "perfil_version_minima_agente") == ""
    assert computadora.version_minima(conn) == "2.0.0"
    config.guardar(conn, "perfil_version_minima_agente", "")
    assert computadora.version_minima(conn) == "2.0.0"


def test_version_minima_un_ajuste_mas_bajo_no_la_baja_y_uno_mas_alto_si_la_sube(conn):
    config.guardar(conn, "perfil_version_minima_agente", "0.2.0")
    assert computadora.version_minima(conn) == "2.0.0"
    config.guardar(conn, "perfil_version_minima_agente", "2.1.0")
    assert computadora.version_minima(conn) == "2.1.0"
