"""Ritmo del bot de Facebook: solo el tope diario de mensajes privados (sin ritmo humano: es la Graph API)."""

from datetime import timedelta

from bot import config, ritmo
from bot.ritmo import iso
from conftest import AHORA


def _dm(conn, hace: timedelta, resultado="ok", tipo="dm"):
    with conn:
        conn.execute("INSERT INTO acciones (tipo, resultado, hecho_en) VALUES (?, ?, ?)",
                     (tipo, resultado, iso(AHORA - hace)))


def test_tope_diario_por_defecto_es_300(conn):
    assert config.DEFAULTS["tope_diario_dm"] == 1000
    assert ritmo.cupo_dm(conn, AHORA).ok


def test_al_llegar_al_tope_espera_a_que_salga_el_mas_antiguo_de_las_24_h(conn):
    config.guardar(conn, "tope_diario_dm", 3)
    _dm(conn, timedelta(hours=30))  # de ayer: no cuenta
    _dm(conn, timedelta(hours=20))
    _dm(conn, timedelta(hours=5))
    assert ritmo.cupo_dm(conn, AHORA).ok
    _dm(conn, timedelta(hours=1))
    d = ritmo.cupo_dm(conn, AHORA)
    assert not d.ok and d.motivo == "tope_dia"
    assert d.hasta == AHORA - timedelta(hours=20) + timedelta(hours=24, seconds=1)


def test_solo_cuentan_los_mensajes_privados_que_salieron(conn):
    config.guardar(conn, "tope_diario_dm", 1)
    _dm(conn, timedelta(hours=1), resultado="simulado")
    _dm(conn, timedelta(hours=1), resultado="error")
    _dm(conn, timedelta(hours=1), tipo="respuesta")
    assert ritmo.cupo_dm(conn, AHORA).ok
    _dm(conn, timedelta(hours=1))
    assert not ritmo.cupo_dm(conn, AHORA).ok


def test_tope_cero_no_deja_mandar_ninguno(conn):
    config.guardar(conn, "tope_diario_dm", 0)
    d = ritmo.cupo_dm(conn, AHORA)
    assert not d.ok and d.hasta == AHORA + timedelta(hours=24, seconds=1)
