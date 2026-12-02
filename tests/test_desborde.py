"""Modo desborde (CONTRATOS §5, decisión del usuario 1 dic): sin hueco para el mensaje privado (tope, límite de Meta o
Meta caído), el bot responde en público pidiendo escribir la palabra clave (ACADEMIA; antes «INFO», CONTRATOS §12) por
Messenger; a quien escribe se le manda la
información. Con el Graph falso: nada sale a internet."""

import random
from datetime import timedelta

import httpx
import pytest
from conftest import AHORA, PAGINA, meter_comentario
from graph_falso import GraphFalso, error

from bot import alertas, config, freno, procesar, textos, trabajador
from bot.ritmo import iso

POST, OTRO_POST = f"{PAGINA}_1", f"{PAGINA}_2"


@pytest.fixture
def base(conn, monkeypatch):
    monkeypatch.setattr(alertas, "_enviar", lambda asunto, cuerpo, dest, adjunto=None: True)
    textos.sembrar(conn)
    config.guardar(conn, "modo_prueba", False)
    return conn


@pytest.fixture
def falso():
    return GraphFalso()


def rng():
    return random.Random(1)


def fila(conn, cid):
    return conn.execute("SELECT * FROM comentarios WHERE id = ?", (cid,)).fetchone()


def contacto(conn, user_id):
    return conn.execute("SELECT * FROM contactos WHERE user_id = ?", (user_id,)).fetchone()


def tope_lleno(conn, n=1):
    """Tope de DMs a `n` y ya gastado."""
    config.guardar(conn, "tope_diario_dm", n)
    with conn:
        for i in range(n):
            conn.execute("INSERT INTO acciones (tipo, resultado, hecho_en) VALUES ('dm', 'ok', ?)",
                         (iso(AHORA - timedelta(hours=1, minutes=i)),))


def en_limite(conn, detalle="comentario x: pausa 1 h"):
    freno.Freno(conn).poner("limite_meta", AHORA - timedelta(minutes=5), "Meta pidió esperar", "meta_limite", detalle,
                            AHORA + timedelta(hours=1))


def con_meta_caida(conn):
    with conn:
        conn.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('meta_caida', 'x', ?)",
                     (iso(AHORA - timedelta(minutes=5)),))


def textos_publicados(falso):
    return [ll["cuerpo"].get("message", "") for ll in falso.de("respuesta")]


# ---------------------------------------------------------------- los tres casos


def test_tope_lleno_responde_en_publico_que_escriba_info_sin_dm(base, falso):
    tope_lleno(base)
    meter_comentario(base, "c1", "Ana Pérez", user_id="fb-ana")
    assert procesar.procesar_comentario(base, falso.graph(), "c1", AHORA, rng()) == "completado_desborde"
    assert falso.de("dm") == [] and len(falso.de("respuesta")) == 1
    publicado = textos_publicados(falso)[0]
    assert "ACADEMIA" in publicado and "Ana" in publicado
    c = fila(base, "c1")
    assert c["motivo"] == "desborde: tope diario de mensajes privados" and c["publica_en"] and c["dm_en"] is None
    assert contacto(base, "fb-ana")["resultado"] == "desborde"
    assert tuple(base.execute("SELECT tipo, resultado FROM acciones WHERE comentario_id = 'c1'").fetchone()) == \
        ("respuesta_desborde", "ok")


def test_con_desborde_apagado_espera_como_antes(base, falso):
    config.guardar(base, "desborde", False)
    tope_lleno(base)
    meter_comentario(base, "c1", "Ana")
    assert procesar.procesar_lote(base, falso.graph(), AHORA, rng()) == 0
    assert falso.llamadas == [] and fila(base, "c1")["estado"] == "pendiente"


def test_limite_de_meta_sigue_con_el_desborde_y_no_toca_las_publicas_pendientes(base, falso):
    en_limite(base)
    meter_comentario(base, "ya", "Bea", estado="dm_enviado", hace_min=30)
    meter_comentario(base, "c1", "Ana")
    assert procesar.procesar_lote(base, falso.graph(), AHORA, rng(), solo_desborde=True) == 1
    assert fila(base, "c1")["estado"] == "completado_desborde"
    assert fila(base, "c1")["motivo"] == "desborde: límite de Meta"
    assert fila(base, "ya")["estado"] == "dm_enviado"  # su «revisa tus mensajes» espera a que vuelva el bot
    assert falso.de("dm") == [] and len(falso.de("respuesta")) == 1


def test_con_meta_caida_la_pagina_no_pasa_al_desborde_sigue_con_el_dm(base, falso):
    # CONTRATOS §12: la Página ya no pausa 30 min por Meta caído; cada comentario hace sus 3 intentos de DM.
    con_meta_caida(base)
    meter_comentario(base, "c1", "Ana")
    assert procesar.desborde_por_modo(base, AHORA) is None
    assert procesar.procesar_lote(base, falso.graph(), AHORA, rng()) == 1
    assert fila(base, "c1")["estado"] == "completado"


def test_tras_un_fallo_del_desborde_se_espera_un_minuto(base, falso):
    en_limite(base)
    meter_comentario(base, "c1", "Ana", hace_min=12)
    meter_comentario(base, "c2", "Luis", hace_min=11)
    falso.poner("respuesta", error(None, None, 500))
    procesar.procesar_lote(base, falso.graph(), AHORA, rng(), solo_desborde=True)
    assert len(falso.de("respuesta")) == 1
    assert procesar.desborde_por_modo(base, AHORA + timedelta(seconds=30)) is None
    assert fila(base, "c2")["estado"] == "pendiente" and fila(base, "c2")["motivo"] is None
    assert procesar.desborde_por_modo(base, AHORA + timedelta(minutes=1, seconds=1)) == "limite"


@pytest.mark.parametrize("ajuste", ["orden_pausa", "apagado"])
def test_en_pausa_o_apagado_no_hay_desborde(base, falso, ajuste):
    en_limite(base)
    config.guardar(base, ajuste, True)
    meter_comentario(base, "c1", "Ana")
    assert procesar.desborde_por_modo(base, AHORA) is None
    assert procesar.procesar_comentario(base, falso.graph(), "c1", AHORA, rng()) == "pendiente"
    assert falso.llamadas == []


@pytest.mark.parametrize("modo", ["parado_revision", "token_invalido"])
def test_parado_por_una_persona_no_hay_desborde(base, falso, modo):
    freno.Freno(base).poner(modo, AHORA, "parado", "meta_permisos", "x")
    meter_comentario(base, "c1", "Ana")
    assert procesar.desborde_por_modo(base, AHORA) is None
    assert procesar.procesar_comentario(base, falso.graph(), "c1", AHORA, rng()) == "pendiente"


# ---------------------------------------------------------------- I1 e I2


def test_nunca_con_el_dm_en_el_aire(base, falso):
    tope_lleno(base)
    meter_comentario(base, "c1", "Ana", estado="reintentar")
    with base:
        base.execute("UPDATE comentarios SET motivo = 'dm_incierto' WHERE id = 'c1'")
    procesar.procesar_comentario(base, falso.graph(), "c1", AHORA, rng())
    assert falso.llamadas == [] and fila(base, "c1")["motivo"] == "dm_incierto"


def test_nunca_dos_desbordes_a_la_misma_persona_en_la_misma_publicacion(base, falso):
    tope_lleno(base)
    meter_comentario(base, "c1", "Ana", user_id="fb-ana", hace_min=12)
    meter_comentario(base, "c2", "Ana", user_id="fb-ana", hace_min=11)
    procesar.procesar_comentario(base, falso.graph(), "c1", AHORA, rng())
    procesar.procesar_comentario(base, falso.graph(), "c2", AHORA + timedelta(minutes=1), rng())
    assert len(falso.de("respuesta")) == 1
    assert fila(base, "c2")["estado"] == "pendiente"  # espera al DM, como antes


def test_en_otra_publicacion_si_hay_desborde(base, falso):
    tope_lleno(base)
    meter_comentario(base, "c1", "Ana", user_id="fb-ana", post=POST)
    meter_comentario(base, "c2", "Ana", user_id="fb-ana", post=OTRO_POST)
    procesar.procesar_comentario(base, falso.graph(), "c1", AHORA, rng())
    assert procesar.procesar_comentario(base, falso.graph(), "c2", AHORA + timedelta(minutes=1),
                                        rng()) == "completado_desborde"


def test_los_textos_de_desborde_nunca_dicen_revisa_tus_mensajes_ni_llevan_enlace():
    for t in textos.TEXTOS_DE_FABRICA["respuesta_desborde"]:
        bajo = t.lower()
        assert "revisa tus mensajes" not in bajo and "{landing}" not in t and "http" not in bajo
        assert "{palabra}" in t


def test_ya_en_el_desborde_nunca_vuelve_al_dm_aunque_haya_hueco(base, falso):
    meter_comentario(base, "c1", "Ana", estado="reintentar")
    with base:
        base.execute("UPDATE comentarios SET motivo = 'pendiente_desborde' WHERE id = 'c1'")
    assert procesar.procesar_comentario(base, falso.graph(), "c1", AHORA, rng()) == "completado_desborde"
    assert falso.de("dm") == []


def test_respuesta_de_desborde_en_el_aire_no_se_repite_si_ya_estaba(base, falso):
    tope_lleno(base)
    meter_comentario(base, "c1", "Ana")
    falso.poner("respuesta", httpx.ReadTimeout)
    procesar.procesar_comentario(base, falso.graph(), "c1", AHORA, rng())
    c = fila(base, "c1")
    assert c["estado"] == "reintentar" and c["motivo"] == "desborde_incierta"
    falso.poner("comprobar", (200, {"data": [{"from": {"id": PAGINA}}], "paging": {}}))
    assert procesar.procesar_comentario(base, falso.graph(), "c1", AHORA + timedelta(minutes=5),
                                        rng()) == "completado_desborde"
    assert len(falso.de("respuesta")) == 1  # solo el intento que quedó en el aire


def test_modo_de_prueba_simula_el_desborde(base, falso):
    config.guardar(base, "modo_prueba", True)
    en_limite(base)
    meter_comentario(base, "c1", "Ana")
    assert procesar.procesar_comentario(base, falso.graph(), "c1", AHORA, rng()) == "simulado"
    assert falso.llamadas == [] and "desborde" in fila(base, "c1")["motivo"]


# ---------------------------------------------------------------- ritmo propio


def test_al_menos_20_segundos_entre_desbordes(base, falso):
    tope_lleno(base)
    meter_comentario(base, "c1", "Ana", hace_min=12)
    meter_comentario(base, "c2", "Luis", hace_min=11)
    assert procesar.procesar_lote(base, falso.graph(), AHORA, rng()) == 1
    assert fila(base, "c2")["estado"] == "pendiente" and fila(base, "c2")["motivo"] is None
    assert procesar.procesar_lote(base, falso.graph(), AHORA + timedelta(seconds=10), rng()) == 0
    assert procesar.procesar_lote(base, falso.graph(), AHORA + timedelta(seconds=21), rng()) == 1
    assert fila(base, "c2")["estado"] == "completado_desborde"


def test_tope_diario_del_desborde(base, falso):
    tope_lleno(base)
    config.guardar(base, "tope_diario_desborde", 1)
    meter_comentario(base, "c1", "Ana", hace_min=12)
    meter_comentario(base, "c2", "Luis", hace_min=11)
    procesar.procesar_lote(base, falso.graph(), AHORA, rng())
    procesar.procesar_lote(base, falso.graph(), AHORA + timedelta(minutes=5), rng())
    assert len(falso.de("respuesta")) == 1 and fila(base, "c2")["estado"] == "pendiente"


def test_si_el_desborde_provoca_el_limite_no_se_insiste_en_esa_pausa(base, falso):
    tope_lleno(base)
    meter_comentario(base, "c1", "Ana")
    falso.poner("respuesta", error(613))
    procesar.procesar_comentario(base, falso.graph(), "c1", AHORA, rng())
    assert base.execute("SELECT modo FROM estado_bot").fetchone()[0] == "limite_meta"
    detalle = base.execute("SELECT detalle FROM eventos WHERE tipo = 'meta_limite'").fetchone()[0]
    assert detalle.startswith(procesar.QUE_DESBORDE)
    assert procesar.desborde_por_modo(base, AHORA + timedelta(minutes=1)) is None
    c = fila(base, "c1")
    assert c["estado"] == "reintentar" and c["motivo"] == "pendiente_desborde"  # sigue por el desborde después


def test_sin_textos_de_desborde_espera_como_antes(base, falso):
    tope_lleno(base)
    with base:
        base.execute("UPDATE textos SET activo = 0 WHERE tipo = 'respuesta_desborde'")
    meter_comentario(base, "c1", "Ana")
    procesar.procesar_comentario(base, falso.graph(), "c1", AHORA, rng())
    assert falso.llamadas == [] and fila(base, "c1")["estado"] == "pendiente"


def test_el_trabajador_sigue_con_el_desborde_en_limite_de_meta(base):
    en_limite(base)
    meter_comentario(base, "c1", "Ana")
    falso = GraphFalso()
    t = trabajador.Trabajador(base, lambda: falso.graph(), espera_corta=(0.0, 0.0), espera_larga=5.0)
    t.vuelta(AHORA)
    assert fila(base, "c1")["estado"] == "completado_desborde" and falso.de("dm") == []


# ---------------------------------------------------------------- Messenger: «INFO» → la información


def mensaje(conn, psid, texto, hace=timedelta(minutes=1), mid=None):
    with conn:
        conn.execute("INSERT INTO mensajes (user_id, de, texto, creado_en, mid) VALUES (?, 'persona', ?, ?, ?)",
                     (psid, texto, iso(AHORA - hace), mid or f"m-{psid}-{texto}-{hace}"))


def test_quien_escribe_info_recibe_la_informacion_una_sola_vez(base, falso):
    mensaje(base, "psid-1", "Hola, ACADEMIA por favor")
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    enviados = falso.de("mensaje")
    assert len(enviados) == 1 and "utm_medium=dm" in enviados[0]["cuerpo"]["message"]["text"]
    assert contacto(base, "psid-1")["resultado"] == "info"
    mensaje(base, "psid-1", "ACADEMIA", hace=timedelta(seconds=10))
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert len(falso.de("mensaje")) == 1


@pytest.mark.parametrize("texto", ["academia", "Académia porfa", "ACADEMIA"])
def test_variantes_de_info(base, falso, texto):
    mensaje(base, "psid-1", texto)
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert len(falso.de("mensaje")) == 1


def test_quien_recibio_el_desborde_recibe_la_informacion_escriba_lo_que_escriba(base, falso):
    tope_lleno(base)
    meter_comentario(base, "c1", "Ana", user_id="fb-ana")
    procesar.procesar_comentario(base, falso.graph(), "c1", AHORA, rng())
    mensaje(base, "fb-ana", "hola!")
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert len(falso.de("mensaje")) == 1 and contacto(base, "fb-ana")["resultado"] == "info"


@pytest.mark.parametrize("texto", ["hola", "¿cuánto cuesta?", "informes de la clase", "info"])
def test_sin_info_ni_desborde_no_se_contesta(base, falso, texto):
    mensaje(base, "psid-1", texto)
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert falso.de("mensaje") == []


def test_quien_ya_recibio_el_dm_no_recibe_otra_vez_la_informacion(base, falso):
    meter_comentario(base, "c1", "Ana", user_id="psid-1")
    procesar.procesar_comentario(base, falso.graph(), "c1", AHORA, rng())  # DM normal: el falso da psid-1
    assert contacto(base, "psid-1")["resultado"] == "dm"
    mensaje(base, "psid-1", "ACADEMIA")
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert falso.de("mensaje") == []


def test_con_el_desborde_apagado_la_palabra_sigue_funcionando(base, falso):
    # Respuesta del usuario (1 dic, CONTRATOS §12): en la Página la información no depende del desborde.
    config.guardar(base, "desborde", False)
    mensaje(base, "psid-1", "ACADEMIA")
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert len(falso.de("mensaje")) == 1


def test_el_telefono_sigue_siendo_un_lead_y_no_se_manda_info(base, falso):
    mensaje(base, "psid-1", "ACADEMIA, mi número es 801 555 1234")
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert base.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 1
    assert contacto(base, "psid-1")["resultado"] != "info"


def test_pasadas_24_h_ya_no_se_manda(base, falso):
    mensaje(base, "psid-1", "ACADEMIA", hace=timedelta(hours=25))
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert falso.de("mensaje") == [] and contacto(base, "psid-1")["resultado"] == "info_fuera_de_plazo"


def test_en_limite_de_meta_la_informacion_espera(base, falso):
    en_limite(base)
    mensaje(base, "psid-1", "ACADEMIA")
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert falso.de("mensaje") == [] and contacto(base, "psid-1")["resultado"] == "info_pendiente"


def test_si_no_se_sabe_si_salio_no_se_repite(base, falso):
    falso.poner("mensaje", httpx.ReadTimeout)
    mensaje(base, "psid-1", "ACADEMIA")
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert contacto(base, "psid-1")["resultado"] == "info_incierta"
    mensaje(base, "psid-1", "ACADEMIA?", hace=timedelta(seconds=5))
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert len(falso.de("mensaje")) == 1


def test_info_enviando_colgada_pasa_a_incierta(base):
    with base:
        base.execute("INSERT INTO contactos (user_id, usuario, resultado, contactado_en) "
                     "VALUES ('psid-1', 'Ana', 'info_enviando', ?)", (iso(AHORA - timedelta(minutes=11)),))
    assert procesar.confirmaciones_colgadas(base, AHORA) == 1
    assert contacto(base, "psid-1")["resultado"] == "info_incierta"


def test_modo_de_prueba_simula_la_informacion(base, falso):
    config.guardar(base, "modo_prueba", True)
    mensaje(base, "psid-1", "ACADEMIA")
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert falso.de("mensaje") == [] and contacto(base, "psid-1")["resultado"] == "info_simulada"


def test_la_informacion_no_gasta_el_tope_de_dm(base, falso):
    mensaje(base, "psid-1", "ACADEMIA")
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    from bot import ritmo

    assert ritmo.dm_24h(base, AHORA) == 0


# ---------------------------------------------------------------- panel


@pytest.fixture
def panel(base):
    from fastapi.testclient import TestClient

    from panel import app as panel_app

    config.guardar_secretos({"PANEL_CONTRASENA": "segura123"})
    c = TestClient(panel_app.crear_app(), base_url="http://127.0.0.1")
    c.post("/entrar", data={"contrasena": "segura123"})
    return c


def test_ajustes_guarda_el_desborde_y_su_tope(panel, base):
    r = panel.post("/ajustes", data={"tope_diario_dm": "1000", "tope_diario_desborde": "250", "modo_prueba": "1"})
    assert r.status_code == 200
    assert config.leer(base, "desborde") is False and config.leer(base, "tope_diario_desborde") == 250
    panel.post("/ajustes", data={"tope_diario_dm": "1000", "tope_diario_desborde": "1000", "desborde": "1",
                                 "modo_prueba": "1"})
    assert config.leer(base, "desborde") is True
    assert 'name="desborde" value="1" checked' in panel.get("/ajustes").text


def test_ajustes_rechaza_un_tope_de_desborde_absurdo(panel, base):
    r = panel.post("/ajustes", data={"tope_diario_dm": "1000", "tope_diario_desborde": "999999", "desborde": "1"})
    assert r.status_code == 400 and config.leer(base, "tope_diario_desborde") == 1000


def test_textos_y_registro_ensenan_el_desborde(panel, base, falso):
    assert "Respuesta pública de desborde" in panel.get("/textos").text
    tope_lleno(base)
    meter_comentario(base, "c1", "Ana")
    procesar.procesar_comentario(base, falso.graph(), "c1", AHORA, rng())
    assert "había demasiados" in panel.get("/registro").text
    assert "1 en desborde" in panel.get("/publicaciones").text


@pytest.mark.parametrize("texto", ["escríbeme a academia@salvaje.com", "mi web es salvaje.academia"])
def test_info_dentro_de_un_correo_o_una_web_no_cuenta(base, falso, texto):
    mensaje(base, "psid-1", texto)
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert falso.de("mensaje") == []


def test_con_el_desborde_apagado_la_info_pendiente_sale_igual(base, falso):
    # Respuesta del usuario (1 dic, CONTRATOS §12): en la Página la información no depende del desborde.
    en_limite(base)
    mensaje(base, "psid-1", "ACADEMIA")
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    config.guardar(base, "desborde", False)
    despues = AHORA + timedelta(hours=1, minutes=1)
    freno.Freno(base).estado(despues)
    procesar.procesar_mensajes(base, falso.graph(), despues)
    assert len(falso.de("mensaje")) == 1 and contacto(base, "psid-1")["resultado"] == "info"


def test_publicacion_desactivada_con_el_desborde_marcado_no_se_publica(base, falso):
    meter_comentario(base, "c1", "Ana", estado="reintentar")
    with base:
        base.execute("UPDATE comentarios SET motivo = 'pendiente_desborde' WHERE id = 'c1'")
        base.execute("UPDATE publicaciones SET activa = 0")
    assert procesar.procesar_comentario(base, falso.graph(), "c1", AHORA, rng()) == "saltado"
    assert falso.llamadas == []
