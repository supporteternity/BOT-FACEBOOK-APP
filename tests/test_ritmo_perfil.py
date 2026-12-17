"""Ritmo del perfil (DISENO-PERFIL.md §5; CONTRATOS §9.5): 500/750/1000 con calentamiento, descanso en la zona del
dueño, pausas, descansos largos y tope de lecturas."""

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


def test_horas_activas_restan_el_descanso(conn):
    assert ritmo.horas_activas(conn) == 20
    config.guardar(conn, "perfil_descanso", "23:00-05:00")
    assert ritmo.horas_activas(conn) == 18


@pytest.mark.parametrize("tope", [500, 750, 1000])
@pytest.mark.parametrize("cada", [450, 150, 40])
def test_pausa_media_es_la_elegida_tras_el_calentamiento(conn, tope, cada):
    """CONTRATOS §14.1: la pausa ya no sale del tope, sale de «Cada cuánto escribe»."""
    config.guardar(conn, "perfil_tope_diario_dm", tope)
    config.guardar(conn, "perfil_cada_dm", cada)
    dm_ok(conn, AHORA - timedelta(days=20))  # el primer DM, hace 20 días: ya no hay calentamiento
    assert ritmo_base.tope_dm(conn, AHORA, PERFIL) == tope
    assert ritmo.pausa_media(conn, AHORA).total_seconds() == pytest.approx(cada)


def test_por_defecto_cada_minuto(conn):
    dm_ok(conn, AHORA - timedelta(days=20))
    assert ritmo.pausa_media(conn, AHORA).total_seconds() == pytest.approx(60)  # Plan 2.0 (D2): antes 150


@pytest.mark.parametrize("dias", [0, 6, 9, 13])
@pytest.mark.parametrize("cada", [450, 150, 40])
def test_desde_el_primer_dia_tope_y_pausa_elegidos(conn, dias, cada):
    """§37 (decisión del usuario, 15 dic): sin calentamiento. Desde el primer día valen el tope y la pausa elegidos."""
    config.guardar(conn, "perfil_cada_dm", cada)
    dm_ok(conn, AHORA - timedelta(days=dias))
    assert ritmo_base.tope_dm(conn, AHORA, PERFIL) == config.leer(conn, "perfil_tope_diario_dm")
    assert ritmo.pausa_media(conn, AHORA).total_seconds() == pytest.approx(cada)


@pytest.mark.parametrize("dias,tope", [(0, 1000), (6, 1000), (8, 1000), (13, 1000), (15, 1000)])
def test_sin_calentamiento_siempre_el_elegido(conn, dias, tope):
    config.guardar(conn, "perfil_tope_diario_dm", 1000)
    dm_ok(conn, AHORA - timedelta(days=dias))
    assert ritmo_base.tope_dm(conn, AHORA, PERFIL) == tope


def test_sin_ningun_dm_ya_vale_el_elegido(conn):
    assert ritmo_base.tope_dm(conn, AHORA, PERFIL) == config.leer(conn, "perfil_tope_diario_dm")
    assert ritmo.pausa_media(conn, AHORA).total_seconds() == pytest.approx(60)  # §21: la elegida


def test_pausa_al_azar_media_mas_menos_50_y_nunca_menos_de_30_s(conn):
    config.guardar(conn, "perfil_tope_diario_dm", 1000)
    config.guardar(conn, "perfil_cada_dm", 60)  # 1 min de media: entre 30 y 90 s
    dm_ok(conn, AHORA - timedelta(days=20))
    rng = random.Random(3)
    pausas = [ritmo.pausa(conn, AHORA, rng).total_seconds() for _ in range(500)]
    assert min(pausas) >= 30 - 0.01 and max(pausas) <= 90 + 0.01
    assert all(p >= 30 for p in pausas)


def test_pausa_minima_de_30_s(conn, monkeypatch):
    monkeypatch.setattr(ritmo, "pausa_media", lambda conn, ahora: timedelta(seconds=10))
    assert ritmo.pausa(conn, AHORA, random.Random(1)) == timedelta(seconds=30)


@pytest.mark.parametrize("utc,descansa", [("08:59", False), ("09:00", True), ("12:59", True), ("13:00", False)])
def test_descanso_de_2_a_6_en_la_hora_del_duenio(conn, utc, descansa):
    h, m = map(int, utc.split(":"))
    momento = datetime(2026, 12, 2, h, m, tzinfo=UTC)  # 02:00–06:00 en Utah = 09:00–13:00 UTC en invierno
    fin = ritmo.fin_descanso(conn, momento)
    assert (fin is not None) is descansa
    if fin:
        assert fin.astimezone(UTC) == datetime(2026, 12, 2, 13, 0, tzinfo=UTC)


def test_descanso_en_verano_sigue_la_hora_del_duenio(conn):
    assert ritmo.fin_descanso(conn, datetime(2026, 7, 1, 8, 30, tzinfo=UTC))  # 02:30 MDT (UTC−6)
    assert ritmo.fin_descanso(conn, datetime(2026, 7, 1, 12, 30, tzinfo=UTC)) is None  # 06:30 MDT


def test_descanso_que_cruza_la_medianoche_y_otra_zona(conn):
    config.guardar(conn, "perfil_descanso", "23:00-05:00")
    config.guardar(conn, "perfil_zona", "Europe/Madrid")
    fin = ritmo.fin_descanso(conn, datetime(2026, 12, 1, 22, 30, tzinfo=UTC))  # 23:30 en Madrid
    assert fin.astimezone(UTC) == datetime(2026, 12, 2, 4, 0, tzinfo=UTC)
    assert ritmo.fin_descanso(conn, datetime(2026, 12, 2, 3, 0, tzinfo=UTC))  # 04:00 en Madrid
    assert ritmo.fin_descanso(conn, datetime(2026, 12, 2, 4, 0, tzinfo=UTC)) is None


def test_descanso_largo_cada_12_a_20_acciones():
    c = ritmo.Contador(random.Random(5))
    largos = [i for i in range(1, 200) if c.accion() is not None]
    huecos = [b - a for a, b in zip([0, *largos], largos, strict=False)]
    assert all(12 <= h <= 20 for h in huecos)
    c2 = ritmo.Contador(random.Random(5))
    duraciones = [d for d in (c2.accion() for _ in range(200)) if d]
    assert all(timedelta(minutes=5) <= d <= timedelta(minutes=15) for d in duraciones)


def test_desborde_frenado_de_20_a_40_s():
    rng = random.Random(2)
    assert all(20 <= ritmo.pausa_desborde(rng).total_seconds() <= 40 for _ in range(100))


def test_como_mucho_120_lecturas_por_hora(conn):
    """§36: 120 por hora (antes 20)."""
    for i in range(ritmo.LECTURAS_HORA):
        trabajos.crear(conn, "leer_comentarios", {}, AHORA - timedelta(minutes=50, seconds=-i),
                       trabajos.PLAZO_LECTURA)
    assert not ritmo.cupo_lecturas(conn, AHORA)
    assert ritmo.cupo_bandeja(conn, AHORA)  # la bandeja va aparte
    assert ritmo.cupo_lecturas(conn, AHORA + timedelta(minutes=11))


def test_cada_publicacion_cada_60_s():
    """§36 (decisión del usuario, 15 dic): cada publicación ~cada 60 s, con o sin movimiento."""
    rng = random.Random(1)
    assert all(50 <= ritmo.cada_comentarios(m, rng).total_seconds() <= 70 for m in (True, False) for _ in range(50))


def test_notificaciones_aparte_y_lecturas_por_aviso_aparte(conn):
    """CONTRATOS §30 y §31: las notificaciones (cada 30–60 s, 90 por hora) no gastan las 20 lecturas de la vuelta
    lenta, y una lectura que pide un aviso nuevo puede llegar a 40."""
    for i in range(89):
        trabajos.crear(conn, "leer_notificaciones", {}, AHORA - timedelta(minutes=50, seconds=-i),
                       trabajos.PLAZO_LECTURA)
    assert ritmo.cupo_notificaciones(conn, AHORA)
    assert ritmo.cupo_lecturas(conn, AHORA)
    trabajos.crear(conn, "leer_notificaciones", {}, AHORA - timedelta(minutes=1), trabajos.PLAZO_LECTURA)
    assert not ritmo.cupo_notificaciones(conn, AHORA)
    for i in range(ritmo.LECTURAS_HORA):
        trabajos.crear(conn, "leer_comentarios", {}, AHORA - timedelta(minutes=40, seconds=-i), trabajos.PLAZO_LECTURA)
    assert not ritmo.cupo_lecturas(conn, AHORA)
    assert ritmo.cupo_lecturas(conn, AHORA, por_aviso=True)
    for i in range(ritmo.LECTURAS_HORA_AVISO - ritmo.LECTURAS_HORA):
        trabajos.crear(conn, "leer_comentarios", {}, AHORA - timedelta(minutes=20, seconds=-i), trabajos.PLAZO_LECTURA)
    assert not ritmo.cupo_lecturas(conn, AHORA, por_aviso=True)
    rng = random.Random(3)
    assert all(30 <= ritmo.cada_notificaciones(rng).total_seconds() <= 60 for _ in range(50))  # §31
