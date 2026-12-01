"""Ritmo del bot de Facebook: solo el tope diario de mensajes privados (sin ritmo humano: es la Graph API)."""

from datetime import timedelta

from bot import config, ritmo
from bot.ritmo import iso
from conftest import AHORA


def _dm(conn, hace: timedelta, resultado="ok", tipo="dm"):
    with conn:
        conn.execute("INSERT INTO acciones (tipo, resultado, hecho_en) VALUES (?, ?, ?)",
                     (tipo, resultado, iso(AHORA - hace)))


def test_tope_diario_por_defecto_es_1000(conn):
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


# Auditoría del cambio a 1000 (1 dic): si se BAJA el tope con más mensajes ya enviados que el tope nuevo, el hueco no
# llega cuando sale el más antiguo, sino cuando quedan menos que el tope. Con el más antiguo, `hasta` salía demasiado
# pronto: el bot no veía que un comentario iba a caducar antes de tener hueco y despertaba de más.

def test_al_bajar_el_tope_espera_a_que_queden_menos_que_el_tope_nuevo(conn):
    for horas in (23, 22, 21, 20, 19):
        _dm(conn, timedelta(hours=horas))
    config.guardar(conn, "tope_diario_dm", 2)  # 5 enviados y el tope ahora es 2: hay que esperar a que salgan 4
    d = ritmo.cupo_dm(conn, AHORA)
    assert not d.ok and d.hasta == AHORA - timedelta(hours=20) + timedelta(hours=24, seconds=1)
    assert ritmo.cupo_dm(conn, d.hasta).ok
    assert not ritmo.cupo_dm(conn, d.hasta - timedelta(seconds=2)).ok


def test_tope_cero_con_mensajes_ya_enviados_sigue_sin_cupo(conn):
    _dm(conn, timedelta(hours=3))
    config.guardar(conn, "tope_diario_dm", 0)
    d = ritmo.cupo_dm(conn, AHORA)
    assert not d.ok and d.hasta is not None and d.hasta > AHORA


def test_cuantos_dm_coincide_con_la_lista(conn):
    for horas in (30, 20, 5, 1):
        _dm(conn, timedelta(hours=horas))
    _dm(conn, timedelta(hours=2), resultado="simulado")
    assert ritmo.dm_24h(conn, AHORA) == len(ritmo.dm_ultimas_24h(conn, AHORA)) == 3
