"""Plan 2.0, tarea 2: los avisos «X comentó» traen el `comment_id` y ese comentario entra directo en la cola
(contracts/agente-vps.md: `leer_notificaciones` → `avisos: [{post_id, url, comentario_id | null, agrupado}]`)."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

import pytest
from agente_falso import comentario, montar

from bot import config, textos
from bot.agente.pantallas.perfil import aviso_de_enlace
from bot.canal import PERFIL
from bot.perfil import bucle
from bot.ritmo import iso

INICIO = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)


def test_enlace_con_comment_id_lo_conserva():
    a = aviso_de_enlace("https://www.facebook.com/permalink.php?story_fbid=1&id=2&comment_id=345")
    assert a["comentario_id"] == "345" and a["agrupado"] is False


def test_enlace_sin_comment_id_y_enlaces_que_no_son_de_publicacion():
    a = aviso_de_enlace("https://www.facebook.com/reel/12/?notif_id=1&notif_t=feedback_comment")
    assert a["post_id"] == "12" and a["comentario_id"] is None and a["url"] == "https://www.facebook.com/reel/12/"
    assert aviso_de_enlace("https://www.facebook.com/groups/x/") is None


def test_la_url_del_aviso_no_lleva_el_comment_id():
    """La url sigue siendo la de la publicación (se lee entera); el comentario va aparte."""
    a = aviso_de_enlace("https://www.facebook.com/100/posts/5?comment_id=9008&notif_id=1&notif_t=feedback_comment")
    assert a["post_id"] == "5" and a["comentario_id"] == "9008" and "comment_id" not in a["url"]


class BucleFalso:
    """El cerebro del perfil con el agente falso: `avisos(lista)` hace lo que hace al leer las notificaciones."""

    def __init__(self, conn, agente, reloj):
        self.agente, self.reloj = agente, reloj
        self.c = bucle.Cerebro(conn, reloj=reloj, dormir=lambda s: (reloj.avanzar(s), agente.paso()),
                               rng=random.Random(7), sondeo_s=2)

    def avisos(self, lista):
        self.c._avisos(lista, self.reloj())


@pytest.fixture
def bucle_falso(conn, monkeypatch):
    textos.sembrar(conn)
    config.guardar(conn, "perfil_modo_prueba", False)
    _, agente, reloj = montar(conn, monkeypatch, INICIO)
    with conn:
        conn.execute("INSERT INTO publicaciones (id, primera_vez, activa, plataforma, enlace) VALUES (?, ?, 1, ?, ?)",
                     ("perfil:1", iso(INICIO), PERFIL.plataforma, "https://www.facebook.com/100/posts/1"))
    reloj.avanzar(60)
    agente.latir_si_toca()  # la computadora da señales (si no, el VPS no encarga nada)
    agente.posts["1"] = [comentario("345", "777", INICIO + timedelta(seconds=30))]
    return BucleFalso(conn, agente, reloj)


def test_aviso_con_comentario_entra_directo_en_la_cola(conn, bucle_falso):
    bucle_falso.avisos([{"post_id": "1", "url": "u", "comentario_id": "345", "agrupado": False}])
    assert conn.execute("SELECT estado FROM comentarios WHERE id LIKE '%345'").fetchone()[0] == "pendiente"


def test_aviso_de_un_comentario_ya_guardado_no_vuelve_a_leer(conn, bucle_falso):
    bucle_falso.avisos([{"post_id": "1", "url": "u", "comentario_id": "345", "agrupado": False}])
    lecturas = conn.execute("SELECT COUNT(*) FROM trabajos_perfil WHERE tipo = 'leer_comentarios'").fetchone()[0]
    bucle_falso.avisos([{"post_id": "1", "url": "u", "comentario_id": "345", "agrupado": False}])
    assert conn.execute("SELECT COUNT(*) FROM trabajos_perfil WHERE tipo = 'leer_comentarios'").fetchone()[0] == lecturas


def test_varios_avisos_de_la_misma_publicacion_una_sola_lectura(conn, bucle_falso):
    bucle_falso.agente.posts["1"].append(comentario("346", "778", INICIO + timedelta(seconds=40)))
    bucle_falso.avisos([{"post_id": "1", "url": "u", "comentario_id": c, "agrupado": False} for c in ("345", "346")])
    assert conn.execute("SELECT COUNT(*) FROM trabajos_perfil WHERE tipo = 'leer_comentarios'").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM comentarios WHERE estado = 'pendiente'").fetchone()[0] == 2


def test_aviso_agrupado_lee_la_publicacion_como_antes(conn, bucle_falso):
    """«X y 20 más comentaron»: sin comentario concreto, va por la firma (la publicación se lee ya)."""
    c = bucle_falso.c
    c._avisos([{"post_id": "1", "id": "1", "url": "u", "comentario_id": None, "agrupado": True, "firma": "1",
                "tuya": True}], bucle_falso.reloj())
    c._avisos([{"post_id": "1", "id": "1", "url": "u", "comentario_id": None, "agrupado": True, "firma": "2",
                "tuya": True}], bucle_falso.reloj())
    assert c.urgentes == ["perfil:1"]


def test_aviso_de_publicacion_desactivada_no_lee(conn, bucle_falso):
    with conn:
        conn.execute("UPDATE publicaciones SET activa = 0 WHERE id = 'perfil:1'")
    bucle_falso.avisos([{"post_id": "1", "url": "u", "comentario_id": "345", "agrupado": False}])
    assert conn.execute("SELECT COUNT(*) FROM comentarios").fetchone()[0] == 0
