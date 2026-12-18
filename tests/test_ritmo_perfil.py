"""Ritmo del perfil (DISENO-PERFIL.md §5; CONTRATOS §9.5): 500/750/1000 con calentamiento, pausas y tope de lecturas.
Plan 2.0 (D3): sin descanso de noche ni descanso largo."""

import random
from datetime import UTC, datetime, timedelta

import pytest

from bot import config
from bot import ritmo as ritmo_base
from bot.canal import PERFIL
from bot.perfil import ritmo, trabajos
from bot.ritmo import iso

AHORA = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)  # 11:00 en Utah (MST, UTC−7)


def dm_ok(conn, momento, n=1):
    with conn:
        for _ in range(n):
            conn.execute("INSERT INTO acciones (tipo, resultado, hecho_en, plataforma) VALUES ('dm', 'ok', ?, ?)",
                         (iso(momento), PERFIL.plataforma))


@pytest.mark.parametrize("dias", [0, 6, 9, 13])
def test_desde_el_primer_dia_el_tope_elegido(conn, dias):
    """§37 (decisión del usuario, 15 dic): sin calentamiento. Desde el primer día vale el tope elegido. La pausa ya no
    se elige (Cristian, 18 dic: 30-60 s al azar)."""
    dm_ok(conn, AHORA - timedelta(days=dias))
    assert ritmo_base.tope_dm(conn, AHORA, PERFIL) == config.leer(conn, "perfil_tope_diario_dm")


@pytest.mark.parametrize("dias,tope", [(0, 1000), (6, 1000), (8, 1000), (13, 1000), (15, 1000)])
def test_sin_calentamiento_siempre_el_elegido(conn, dias, tope):
    config.guardar(conn, "perfil_tope_diario_dm", 1000)
    dm_ok(conn, AHORA - timedelta(days=dias))
    assert ritmo_base.tope_dm(conn, AHORA, PERFIL) == tope


def test_sin_ningun_dm_ya_vale_el_elegido(conn):
    assert ritmo_base.tope_dm(conn, AHORA, PERFIL) == config.leer(conn, "perfil_tope_diario_dm")


def test_pausa_al_azar_entre_30_y_60_s(conn):
    """Cristian, 18 dic: 30-60 s al azar, nunca menos de 30 ni más de 60, y variada."""
    dm_ok(conn, AHORA - timedelta(days=20))
    rng = random.Random(3)
    pausas = [ritmo.pausa(conn, AHORA, rng).total_seconds() for _ in range(500)]
    assert min(pausas) >= 30 and max(pausas) <= 60 and max(pausas) - min(pausas) > 25


def test_sin_descanso_de_noche_ni_descanso_largo():
    """Plan 2.0 (D3): ni descanso de 2 a 6 ni descanso largo cada 12-20 acciones."""
    assert not hasattr(ritmo, "fin_descanso") and not hasattr(ritmo, "Contador")


def test_cada_publicacion_cada_60_s():
    """§36 (decisión del usuario, 15 dic): cada publicación ~cada 60 s, con o sin movimiento."""
    rng = random.Random(1)
    assert all(50 <= ritmo.cada_comentarios(m, rng).total_seconds() <= 70 for m in (True, False) for _ in range(50))


def test_notificaciones_cada_20_a_30_s(conn):
    """Plan 2.0 (C9, §4.1): notificaciones cada 20-30 s; la lectura de comentarios ya no tiene tope por hora."""
    rng = random.Random(3)
    assert all(20 <= ritmo.cada_notificaciones(rng).total_seconds() <= 30 for _ in range(200))
    for i in range(3600 // 20 - 1):  # una cada 20 s durante una hora: cabe
        trabajos.crear(conn, "leer_notificaciones", {}, AHORA - timedelta(minutes=59, seconds=-i),
                       trabajos.PLAZO_LECTURA)
    assert ritmo.cupo_notificaciones(conn, AHORA)
    assert not hasattr(ritmo, "cupo_lecturas") and not hasattr(ritmo, "separacion_lectura")

