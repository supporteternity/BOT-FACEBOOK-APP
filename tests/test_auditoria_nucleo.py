"""Auditoría del núcleo (1 dic): cada test reproduce un fallo encontrado (A1, A2…). Graph falso: nada sale a internet."""

import random
import sqlite3
from datetime import timedelta

import httpx
import pytest
from conftest import AHORA, PAGINA, meter_comentario
from graph_falso import GraphFalso

from bot import alertas, config, leads, procesar, textos, trabajador, webhook
from bot.ritmo import iso

POST = f"{PAGINA}_1"
PSID = "psid-ana"


@pytest.fixture
def base(conn, monkeypatch):
    textos.sembrar(conn)
    config.guardar(conn, "modo_prueba", False)
    config.guardar(conn, "emails_alerta", ["dueno@salvaje.com"])
    monkeypatch.setattr(alertas, "_enviar", lambda *a, **k: True)
    return conn


def fila(conn, cid):
    return conn.execute("SELECT * FROM comentarios WHERE id = ?", (cid,)).fetchone()


def procesar_uno(conn, falso, cid, ahora=AHORA):
    return procesar.procesar_comentario(conn, falso.graph(), cid, ahora, random.Random(1))


# ---------------------------------------------------------------- A1 (I1)


def test_a1_modo_prueba_no_borra_la_marca_de_dm_en_el_aire(base):
    """Un DM quedó en el aire (timeout). Después se activa el modo de prueba: el comentario pasaba a `simulado` y
    perdía la marca `dm_incierto`. Al quitar el modo de prueba, otro comentario de la misma persona en la misma
    publicación recibía un segundo DM (I1)."""
    falso = GraphFalso().poner("dm", httpx.ReadTimeout)
    meter_comentario(base, "c1", "Ana", user_id=PSID)
    assert procesar_uno(base, falso, "c1") == "reintentar"
    assert fila(base, "c1")["motivo"] == procesar.DM_INCIERTO

    config.guardar(base, "modo_prueba", True)
    procesar_uno(base, falso, "c1", AHORA + timedelta(minutes=5))
    config.guardar(base, "modo_prueba", False)

    meter_comentario(base, "c2", "Ana", user_id=PSID, hace_min=1)
    falso2 = GraphFalso()
    procesar_uno(base, falso2, "c2", AHORA + timedelta(minutes=6))
    assert falso2.de("dm") == []  # nunca un segundo DM a la misma persona en la misma publicación
    assert fila(base, "c2")["motivo"] == "ya_atendido"


# ---------------------------------------------------------------- A2 (lead perdido)


def test_a2_base_bloqueada_cinco_veces_no_descarta_un_lead(base, monkeypatch):
    """Con «database is locked» cinco vueltas seguidas al guardar el lead, el mensaje con el teléfono se daba por
    revisado y descartado: el lead se perdía."""
    webhook.guardar(base, [], [webhook.EventoMensaje("m1", PSID, "mi número 801 555 1234",
                                                      iso(AHORA - timedelta(minutes=1)), PAGINA, False)], AHORA)
    original = leads.apuntar

    def roto(*_a, **_k):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(leads, "apuntar", roto)
    for i in range(6):
        procesar.procesar_mensajes(base, None, AHORA + timedelta(minutes=i))
    monkeypatch.setattr(leads, "apuntar", original)
    procesar.procesar_mensajes(base, None, AHORA + timedelta(minutes=7))
    assert base.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 1


# ---------------------------------------------------------------- A3 (SMTP del trabajador)


def test_a3_correo_del_lead_desde_el_trabajador_espera_como_mucho_10_s(base, monkeypatch):
    """El correo de un lead nuevo sale desde «trabajar» (procesar_mensajes) y desde leads.reintentar: usaba el
    timeout SMTP por defecto (30 s por operación) y podía parar la cola mucho más de 10 s."""
    tiempos = []
    monkeypatch.setattr(alertas, "_enviar", lambda *a, **k: tiempos.append(alertas._tiempo_smtp()) or True)
    webhook.guardar(base, [], [webhook.EventoMensaje("m1", PSID, "801 555 1234",
                                                      iso(AHORA - timedelta(minutes=1)), PAGINA, False)], AHORA)
    procesar.procesar_mensajes(base, None, AHORA)
    assert tiempos and max(tiempos) <= procesar.TIEMPO_SMTP_TRABAJADOR

    # Reintento desde la vuelta del trabajador.
    tiempos.clear()
    with base:
        base.execute("UPDATE leads SET correo_en = NULL")
    monkeypatch.setattr(alertas, "correo_configurado", lambda: True)
    t = trabajador.Trabajador(base, GraphFalso().graph, espera_corta=(0.0, 0.0), espera_larga=5.0)
    t.vuelta(AHORA + timedelta(minutes=1))
    assert tiempos and max(tiempos) <= procesar.TIEMPO_SMTP_TRABAJADOR


# ---------------------------------------------------------------- A4 (confirmación colgada)


def test_a4_confirmacion_enviando_reciente_al_arrancar_no_se_queda_colgada(base):
    """Si «trabajar» muere en mitad de una confirmación y rearranca antes de 10 min, la confirmación se quedaba en
    `enviando` para siempre (solo se revisaba al arrancar)."""
    with base:
        base.execute("INSERT INTO contactos (user_id, usuario) VALUES ('p', 'Ana')")
        base.execute("INSERT INTO leads (user_id, usuario, telefono, creado_en, mensaje_en, confirmacion, "
                     "confirmacion_en) VALUES ('p', 'Ana', '8015551234', ?, ?, 'enviando', ?)",
                     (iso(AHORA), iso(AHORA), iso(AHORA - timedelta(minutes=2))))
    procesar.confirmaciones_colgadas(base, AHORA)  # el arranque
    t = trabajador.Trabajador(base, GraphFalso().graph, espera_corta=(0.0, 0.0), espera_larga=5.0)
    for m in range(0, 30, 2):
        t.vuelta(AHORA + timedelta(minutes=m))
    assert base.execute("SELECT confirmacion FROM leads").fetchone()[0] == "incierta"


# ---------------------------------------------------------------- A5 (I2: más de 50 respuestas)


def test_a5_pagina_ya_respondio_mira_mas_alla_de_50_respuestas(base):
    """Antes de repetir una respuesta pública en el aire se mira si la Página ya respondió, pero solo en las 50
    primeras respuestas. En un comentario con más de 50 respuestas, la de la Página no se veía y se publicaba otra
    vez (I2)."""
    otras = {"data": [{"from": {"id": f"u{i}"}} for i in range(50)],
             "paging": {"cursors": {"after": "CUR1"}, "next": "https://graph.facebook.com/x"}}
    pagina = {"data": [{"from": {"id": PAGINA}}], "paging": {"cursors": {"after": "CUR2"}}}
    falso = GraphFalso().poner("comprobar", (200, otras), (200, pagina))
    assert falso.graph().pagina_ya_respondio("c1") is True
    segunda = falso.de("comprobar")[1]["url"]
    assert "after=CUR1" in segunda and "access_token" not in segunda

    # Y en el flujo: la pública en el aire no se publica dos veces.
    meter_comentario(base, "c1", "Ana", user_id=PSID)
    with base:
        base.execute("UPDATE comentarios SET estado = 'dm_enviado', dm_en = ?, motivo = ? WHERE id = 'c1'",
                     (iso(AHORA), procesar.PUBLICA_INCIERTA))
    falso = GraphFalso().poner("comprobar", (200, otras), (200, pagina))
    assert procesar_uno(base, falso, "c1") == "completado"
    assert falso.de("respuesta") == []


def test_a5_sin_mas_paginas_responde_que_no(base):
    falso = GraphFalso().poner("comprobar", (200, {"data": [{"from": {"id": "u1"}}], "paging": {}}))
    assert falso.graph().pagina_ya_respondio("c1") is False
    assert len(falso.de("comprobar")) == 1


def test_a5_demasiadas_paginas_no_se_sabe(base):
    """Si tras muchas páginas aún hay más, no se sabe: error (y el flujo no publica: reintenta)."""
    otras = {"data": [{"from": {"id": "u"}}], "paging": {"cursors": {"after": "C"}, "next": "x"}}
    falso = GraphFalso().poner("comprobar", (200, otras))
    with pytest.raises(Exception):  # noqa: B017
        falso.graph().pagina_ya_respondio("c1")


# ---------------------------------------------------------------- A6 (alta y baja en el mismo aviso)


def test_a6_alta_y_borrado_en_el_mismo_aviso_no_deja_el_comentario_en_cola(base):
    """Un aviso con `verb=add` y `verb=remove` del mismo comentario: el borrado se miraba antes de guardar el alta,
    no encontraba nada y el comentario (ya borrado) quedaba `pendiente`."""
    cuerpo = {"object": "page", "entry": [{"id": PAGINA, "changes": [
        {"field": "feed", "value": {"item": "comment", "verb": "add", "comment_id": "c9", "post_id": POST,
                                    "from": {"id": PSID, "name": "Ana"}, "message": "info"}},
        {"field": "feed", "value": {"item": "comment", "verb": "remove", "comment_id": "c9", "post_id": POST}},
    ]}]}
    webhook.guardar(base, webhook.parsear_comentarios(cuerpo), [], AHORA, "feed", webhook.parsear_borrados(cuerpo))
    c = fila(base, "c9")
    assert (c["estado"], c["motivo"]) == ("saltado", "comentario_borrado")



# ---------------------------------------------------------------- A7 (token con caracteres raros)


@pytest.mark.parametrize("token", ["EAAñtoken", "EAA\x00tok", "EAA\x7ftok"])
def test_a7_token_no_ascii_es_sin_secretos(token):
    """Un token con caracteres no ASCII (pegado a mano en el .env) hacía que Graph() lanzara UnicodeEncodeError (y uno
    con caracteres de control fallaba después, en cada envío, como error de red «quizá enviado»)."""
    from bot import graph

    with pytest.raises(graph.SinSecretos):
        graph.Graph(PAGINA, token)


def test_a7_con_token_roto_los_leads_se_registran_igual(base):
    """La vuelta del trabajador petaba antes de revisar los mensajes: los leads no se registraban."""
    from bot import graph

    webhook.guardar(base, [], [webhook.EventoMensaje("m1", PSID, "801 555 1234",
                                                      iso(AHORA - timedelta(minutes=1)), PAGINA, False)], AHORA)
    t = trabajador.Trabajador(base, lambda: graph.Graph(PAGINA, "EAAñtoken"), espera_corta=(0.0, 0.0),
                              espera_larga=5.0)
    t.vuelta(AHORA)
    assert base.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 1


# ---------------------------------------------------------------- A8 (sin textos de confirmación: eventos sin fin)


def test_a8_sin_textos_de_confirmacion_no_llena_el_registro(base):
    """Sin variantes activas de `confirmar_numero`, cada vuelta (1–10 s) apuntaba un evento de error por cada lead
    pendiente: miles al día en el Registro."""
    webhook.guardar(base, [], [webhook.EventoMensaje("m1", PSID, "801 555 1234",
                                                      iso(AHORA - timedelta(minutes=1)), PAGINA, False)], AHORA)
    with base:
        base.execute("UPDATE textos SET activo = 0 WHERE tipo = 'confirmar_numero'")
    falso = GraphFalso()
    for s in range(0, 600, 10):  # 10 min de vueltas
        procesar.procesar_mensajes(base, falso.graph(), AHORA + timedelta(seconds=s))
    n = base.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'error' AND detalle LIKE '%confirmación del número%'"
                     ).fetchone()[0]
    assert n == 1
    assert base.execute("SELECT confirmacion FROM leads").fetchone()[0] == "pendiente"  # sigue esperando
