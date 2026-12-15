"""CONTRATOS §39 (decisión del usuario, 15 dic): si el perfil dice «Trabajando» pero lleva más de 1 hora sin leer
comentarios ni mandar mensajes, el panel lo enseña en rojo. Sin internet."""

import json
from datetime import UTC, datetime, timedelta

from bot.ritmo import iso
from panel.app import sin_trabajar

AHORA = datetime(2026, 12, 15, 18, 0, tzinfo=UTC)
PLAT = "facebook_perfil"


def evento(conn, tipo, detalle, hace):
    with conn:
        conn.execute("INSERT INTO eventos (tipo, detalle, creado_en, plataforma) VALUES (?, ?, ?, ?)",
                     (tipo, detalle, iso(AHORA - hace), PLAT))


def lectura(conn, hace, resultado=None):
    resultado = {"ok": True, "comentarios": []} if resultado is None else resultado
    with conn:
        conn.execute("INSERT INTO trabajos_perfil (tipo, datos, estado, creado_en, terminado_en, resultado) "
                     "VALUES ('leer_comentarios', '{}', 'hecho', ?, ?, ?)",
                     (iso(AHORA - hace), iso(AHORA - hace), json.dumps(resultado)))


def dm(conn, hace, resultado="ok", plataforma=PLAT, tipo="dm"):
    with conn:
        conn.execute("INSERT INTO acciones (tipo, resultado, hecho_en, plataforma) VALUES (?, ?, ?, ?)",
                     (tipo, resultado, iso(AHORA - hace), plataforma))


def test_una_hora_sin_leer_ni_mandar_salta_la_alarma(conn):
    evento(conn, "perfil_estado", "descansando → activo", timedelta(hours=3))
    lectura(conn, timedelta(minutes=61))
    dm(conn, timedelta(minutes=90))
    assert sin_trabajar(conn, AHORA)


def test_una_lectura_buena_en_la_hora_basta(conn):
    lectura(conn, timedelta(minutes=50))
    assert not sin_trabajar(conn, AHORA)


def test_un_mensaje_enviado_en_la_hora_basta(conn):
    dm(conn, timedelta(minutes=30), tipo="chat")
    assert not sin_trabajar(conn, AHORA)


def test_lecturas_con_error_no_cuentan_como_trabajo(conn):
    lectura(conn, timedelta(minutes=5), {"ok": False, "error": "no_disponible"})
    lectura(conn, timedelta(minutes=10), {"ok": True, "error": "x"})
    with conn:
        conn.execute("INSERT INTO trabajos_perfil (tipo, datos, estado, creado_en, terminado_en) "
                     "VALUES ('leer_comentarios', '{}', 'caducado', ?, ?)", (iso(AHORA), iso(AHORA)))
    dm(conn, timedelta(minutes=5), resultado="temporal")
    assert sin_trabajar(conn, AHORA)


def test_los_mensajes_de_la_pagina_no_cuentan(conn):
    dm(conn, timedelta(minutes=5), plataforma="facebook")
    assert sin_trabajar(conn, AHORA)


def test_recien_vuelto_a_trabajando_no_salta(conn):
    """Tras el descanso, una pausa, la computadora apagada o Encender: cuenta la hora desde que volvió."""
    for tipo, detalle in (("perfil_estado", "descansando → activo"), ("perfil_estado", "computadora_desconectada → activo"),
                          ("reanudar", "fin de la espera del freno del perfil"), ("encendido", "perfil encendido"),
                          ("reintento_meta", "se prueba otra vez")):
        with conn:
            conn.execute("DELETE FROM eventos")
        evento(conn, tipo, detalle, timedelta(minutes=40))
        assert not sin_trabajar(conn, AHORA), tipo


def test_otros_cambios_de_estado_no_reinician_la_hora(conn):
    evento(conn, "perfil_estado", "activo → descansando", timedelta(minutes=10))
    assert sin_trabajar(conn, AHORA)
