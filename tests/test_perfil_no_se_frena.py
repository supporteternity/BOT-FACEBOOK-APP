"""«Que el bot no se frene» en el perfil: las mismas reglas que la Página (decisión del usuario, 1 dic; CONTRATOS
§12.5). Con el `CanalFalso`: ni navegador ni internet. Sin cambiar: nunca un DM doble (en el perfil un DM en el aire
nunca se reenvía) y nunca «revisa tus mensajes» sin DM confirmado."""

import random
from datetime import timedelta

import pytest
from canal_falso import CanalFalso, meter_perfil, perfil_activo
from conftest import AHORA

from bot import alertas, config, procesar, textos
from bot.canal import PERFIL, ParadaCanal
from bot.graph import ErrorRed
from bot.perfil import freno
from bot.ritmo import iso

MINUTO = timedelta(minutes=1)


@pytest.fixture
def correos(monkeypatch):
    enviados = []

    def enviar(asunto, cuerpo, dest, adjunto=None):
        enviados.append((asunto, cuerpo))
        return True

    monkeypatch.setattr(alertas, "_enviar", enviar)
    return enviados


@pytest.fixture
def base(conn, correos):
    textos.sembrar(conn)
    config.guardar(conn, "landing", "https://salvaje.com/clase")
    config.guardar(conn, "perfil_modo_prueba", False)
    perfil_activo(conn)
    return conn


def rng():
    return random.Random(1)


def uno(conn, canal, cid, ahora=AHORA):
    return procesar.procesar_comentario(conn, canal, cid, ahora, rng(), canal=PERFIL)


def fila(conn, cid):
    return conn.execute("SELECT * FROM comentarios WHERE id = ?", (cid,)).fetchone()


def modo(conn):
    return conn.execute("SELECT modo, frenado_hasta FROM estado_bot WHERE id = 2").fetchone()


def eventos(conn, tipo):
    return conn.execute("SELECT COUNT(*) FROM eventos WHERE tipo = ? AND plataforma = 'facebook_perfil'",
                        (tipo,)).fetchone()[0]


def test_el_perfil_sigue_solo():
    assert PERFIL.sigue_solo is True


# ---------------------------------------------------------------- paradas: reintento solo cada 15 min


@pytest.mark.parametrize("clase, esperado", [("sesion_cerrada", "sesion_cerrada"), ("captcha", "parado_revision"),
                                             ("verificacion", "parado_revision")])
def test_las_paradas_se_reintentan_solas_a_los_15_min(base, clase, esperado):
    assert freno.aplicar(base, ParadaCanal(clase, True, "x"), AHORA) == esperado
    assert modo(base)["frenado_hasta"] == iso(AHORA + timedelta(minutes=15))
    assert freno.revisar(base, AHORA + timedelta(minutes=14)) == esperado
    assert freno.revisar(base, AHORA + timedelta(minutes=15)) == "activo"
    assert eventos(base, "reintento_meta") == 1


def test_correo_de_la_parada_como_mucho_uno_al_dia_y_aviso_al_volver(base, correos):
    momento = AHORA
    freno.aplicar(base, ParadaCanal("captcha", True), momento)
    assert len(correos) == 1
    for _ in range(4):  # sigue el captcha en cada reintento
        momento += timedelta(minutes=15)
        freno.revisar(base, momento)
        freno.aplicar(base, ParadaCanal("captcha", True), momento)
    assert len(correos) == 1
    momento += timedelta(minutes=15)
    assert freno.revisar(base, momento) == "activo"
    cid = meter_perfil(base, 1)
    assert uno(base, CanalFalso(), cid, momento) == "completado"
    assert procesar.revisar_recuperacion(base, momento, PERFIL) is True
    assert "volvió" in correos[-1][0]


def test_el_tercer_freno_de_facebook_espera_48_h_y_sigue_solo(base):
    for dias in (0, 2, 4):
        perfil_activo(base)
        resultado = freno.aplicar(base, ParadaCanal("demasiado_rapido", True), AHORA + timedelta(days=dias))
    assert resultado == "frenado"
    assert modo(base)["frenado_hasta"] == iso(AHORA + timedelta(days=4, hours=48))


# ---------------------------------------------------------------- sin respuesta: 3 intentos, sin pausa


def test_sin_pausa_de_30_min_en_el_perfil(base):
    with base:
        base.execute("INSERT INTO eventos (tipo, detalle, creado_en, plataforma) VALUES ('perfil_caida', 'x', ?, "
                     "'facebook_perfil')", (iso(AHORA - MINUTO),))
    assert procesar.circuito_abierto(base, AHORA, PERFIL) is None


def test_la_computadora_sin_responder_3_intentos_y_respuesta_de_error(base):
    cid = meter_perfil(base, 1)
    canal = CanalFalso().poner("enviar_dm_comentario", ErrorRed("sin computadora", quiza_enviado=False))
    for i in range(3):
        uno(base, canal, cid, AHORA + i * MINUTO)
    assert fila(base, cid)["motivo"] == "pendiente_error"
    assert uno(base, canal, cid, AHORA + 3 * MINUTO) == "completado_error"
    assert len(canal.de("enviar_dm_comentario")) == 3
    publicado = canal.publicados[0][1]
    assert "ACADEMIA" in publicado and "revisa" not in publicado.lower()


def test_dm_en_el_aire_nunca_se_reenvia_y_pide_atencion(base):
    cid = meter_perfil(base, 1)
    canal = CanalFalso().poner("enviar_dm_comentario", ErrorRed("se cortó", quiza_enviado=True))
    canal.poner("dm_ya_enviado", None)  # no se sabe si está en el chat
    uno(base, canal, cid, AHORA)
    assert uno(base, canal, cid, AHORA + MINUTO) == "completado_error"  # §41: respuesta de error, nunca otro DM
    assert len(canal.de("enviar_dm_comentario")) == 1  # nunca un segundo envío
    assert len(canal.publicados) == 1 and fila(base, cid)["dm_texto_id"] is not None
    assert base.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'atencion' AND plataforma = 'facebook_perfil'"
                        ).fetchone()[0] == 1
    assert procesar.avisar_atencion(base, AHORA + 2 * MINUTO, PERFIL) is True


# ---------------------------------------------------------------- información por Messenger


def test_la_info_del_perfil_ya_no_depende_de_su_desborde(base):
    config.guardar(base, "perfil_desborde", False)
    with base:
        base.execute("INSERT INTO mensajes (user_id, de, texto, creado_en, mid, plataforma) VALUES "
                     "('perfil:1', 'persona', 'ACADEMIA', ?, 'perfil:m1', 'facebook_perfil')", (iso(AHORA),))
    procesar.procesar_mensajes(base, None, AHORA, canal=PERFIL)
    assert base.execute("SELECT resultado FROM contactos WHERE user_id = 'perfil:1'").fetchone()[0] == "info_pendiente"
