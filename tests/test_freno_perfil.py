"""Freno del perfil (DISENO-PERFIL.md §4; CONTRATOS §9.5): cada parada a su modo, escalera 24 h → 48 h → revisión,
vuelta sola de `frenado`, correo y la Página intacta."""

from datetime import UTC, datetime, timedelta

import pytest

from bot import alertas, procesar
from bot.canal import PERFIL, ParadaCanal
from bot.perfil import freno
from bot.ritmo import iso

AHORA = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)


@pytest.fixture
def correos(monkeypatch):
    enviados = []
    monkeypatch.setattr(alertas, "enviar_alerta", lambda conn, alerta, ahora, **k: enviados.append(alerta) or True)
    return enviados


def modo(conn, fila=2):
    return conn.execute("SELECT modo, frenado_hasta FROM estado_bot WHERE id = ?", (fila,)).fetchone()


def activo(conn):
    with conn:
        conn.execute("UPDATE estado_bot SET modo = 'activo' WHERE id = 2")


@pytest.mark.parametrize("clase,esperado", [("sesion_cerrada", "sesion_cerrada"), ("verificacion", "parado_revision"),
                                            ("captcha", "parado_revision"), ("suspendida", "parado_revision"),
                                            ("contenido", "parado_revision"), ("desconocido", "parado_revision")])
def test_paradas_que_necesitan_a_una_persona(conn, correos, clase, esperado):
    activo(conn)
    pagina_antes = dict(modo(conn, 1))
    assert freno.aplicar(conn, ParadaCanal(clase, True, "x"), AHORA) == esperado
    assert modo(conn)["modo"] == esperado
    assert dict(modo(conn, 1)) == pagina_antes  # la Página no se toca
    assert len(correos) == 1 and correos[0].tipo == "necesita_persona"
    # CONTRATOS §12.5: se prueba otra vez solo a los 15 min (antes esperaba a una persona). §15, punto 9: enlace
    # bloqueado y cuenta suspendida, no: esperan a una persona.
    assert freno.revisar(conn, AHORA + timedelta(minutes=14)) == esperado
    solo = clase not in ("suspendida", "contenido")
    assert freno.revisar(conn, AHORA + timedelta(minutes=15)) == ("activo" if solo else esperado)


def test_suspendida_avisa_como_critica(conn, correos):
    freno.aplicar(conn, ParadaCanal("suspendida", True), AHORA)
    assert "suspendida" in correos[0].asunto


def test_demasiado_rapido_24h_despues_48h_despues_revision(conn, correos):
    activo(conn)
    assert freno.aplicar(conn, ParadaCanal("demasiado_rapido", True), AHORA) == "frenado"
    assert modo(conn)["frenado_hasta"] == iso(AHORA + timedelta(hours=24))
    assert freno.revisar(conn, AHORA + timedelta(hours=23)) == "frenado"
    assert freno.revisar(conn, AHORA + timedelta(hours=24)) == "activo"
    segundo = AHORA + timedelta(days=2)
    assert freno.aplicar(conn, ParadaCanal("restringido", False), segundo) == "frenado"
    assert modo(conn)["frenado_hasta"] == iso(segundo + timedelta(hours=48))
    tercero = AHORA + timedelta(days=5)
    # §12.5: el 3.º ya no para esperando a una persona: espera 48 h y sigue solo.
    assert freno.aplicar(conn, ParadaCanal("demasiado_rapido", True), tercero) == "frenado"
    assert modo(conn)["frenado_hasta"] == iso(tercero + timedelta(hours=48))
    assert [a.tipo for a in correos] == ["frenado", "frenado", "frenado"]


def test_el_freno_viejo_de_mas_de_7_dias_no_cuenta(conn, correos):
    freno.aplicar(conn, ParadaCanal("demasiado_rapido", True), AHORA)
    freno.aplicar(conn, ParadaCanal("demasiado_rapido", True), AHORA + timedelta(days=8))
    assert modo(conn)["frenado_hasta"] == iso(AHORA + timedelta(days=8, hours=24))


def test_con_el_perfil_frenado_el_desborde_sigue(conn, correos):
    activo(conn)
    freno.aplicar(conn, ParadaCanal("demasiado_rapido", True), AHORA)
    assert procesar.desborde_por_modo(conn, AHORA, PERFIL) == "limite"


def test_si_frena_el_desborde_se_para_todo_hasta_que_pase_la_espera(conn, correos):
    activo(conn)
    freno.aplicar(conn, ParadaCanal("demasiado_rapido", False), AHORA, "trabajo responder", desborde=True)
    assert modo(conn)["modo"] == "frenado"
    assert procesar.desborde_por_modo(conn, AHORA, PERFIL) is None


def test_reanudar_lo_quita_una_persona(conn, correos):
    freno.aplicar(conn, ParadaCanal("verificacion", True), AHORA)
    freno.reanudar(conn, AHORA + timedelta(minutes=5))
    assert modo(conn)["modo"] == "activo"
    assert conn.execute("SELECT plataforma FROM eventos WHERE tipo = 'reanudar' ORDER BY id DESC").fetchone()[0] == \
        PERFIL.plataforma


def test_la_alerta_lleva_la_captura_borrosa_si_la_subio_el_agente(conn, correos):
    with conn:
        conn.execute("INSERT INTO eventos (tipo, detalle, captura, creado_en, plataforma) VALUES ('perfil_captura', "
                     "'captura borrosa del trabajo 7 (enviar_dm)', '/datos/capturas/perfil/trabajo-7.png', ?, ?)",
                     (iso(AHORA), PERFIL.plataforma))
    freno.aplicar(conn, ParadaCanal("captcha", True), AHORA, trabajo_id=7)
    assert correos[0].captura == "/datos/capturas/perfil/trabajo-7.png"


def test_un_correo_que_falla_no_tumba_al_freno(conn, monkeypatch):
    def falla(*a, **k):
        raise OSError("sin red")
    monkeypatch.setattr(alertas, "enviar_alerta", falla)
    assert freno.aplicar(conn, ParadaCanal("captcha", True), AHORA) == "parado_revision"
