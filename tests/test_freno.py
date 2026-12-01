"""Freno del bot de Facebook (CONTRATOS §5): qué modos paran al bot y cómo se sale de cada uno."""

from datetime import timedelta

from bot import freno
from bot.ritmo import iso
from conftest import AHORA


def modo(conn):
    return conn.execute("SELECT modo FROM estado_bot").fetchone()[0]


def test_modos_que_paran_al_bot():
    assert set(freno.MODOS_PARADO) == {"parado_revision", "token_invalido", "limite_meta"}
    assert set(freno.MODOS_PERSONA) == {"parado_revision", "token_invalido"}
    assert "frenado" not in freno.MODOS_PARADO and "sesion_cerrada" not in freno.MODOS_PARADO


def test_la_espera_por_el_limite_de_meta_acaba_sola(conn):
    with conn:
        conn.execute("UPDATE estado_bot SET modo = 'limite_meta', frenado_hasta = ?", (iso(AHORA + timedelta(hours=1)),))
    f = freno.Freno(conn)
    r = f.estado(AHORA + timedelta(minutes=59))
    assert r.modo == "limite_meta" and r.hasta == AHORA + timedelta(hours=1)
    assert f.estado(AHORA + timedelta(hours=1)).modo == "activo"
    assert modo(conn) == "activo"
    assert conn.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'reanudar'").fetchone()[0] == 1


def test_las_paradas_para_una_persona_no_acaban_solas(conn):
    for m in freno.MODOS_PERSONA:
        with conn:
            conn.execute("UPDATE estado_bot SET modo = ?, frenado_hasta = NULL", (m,))
        assert freno.Freno(conn).estado(AHORA + timedelta(days=30)).modo == m


def test_reanudar_a_mano_desde_el_panel(conn):
    with conn:
        conn.execute("UPDATE estado_bot SET modo = 'token_invalido'")
    freno.Freno(conn).reanudar_manual(AHORA)
    assert modo(conn) == "activo"
    assert conn.execute("SELECT detalle FROM eventos WHERE tipo = 'reanudar'").fetchone()[0] == "reanudado a mano desde el panel"
