"""Revisión independiente (adversaria) del último cambio del núcleo: modo de prueba con marcas, paginación de
`pagina_ya_respondio`, altas + borrados en el mismo aviso, base bloqueada en los mensajes, tokens raros y
confirmaciones colgadas. Graph falso: nada sale a internet.

El único fallo real que encontró (`paging.next` sin cursor → se publicaba dos veces) ya está arreglado; sus tests quedan como red."""

import random
import sqlite3
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from conftest import AHORA, PAGINA, meter_comentario
from graph_falso import OK_DM, TOKEN, GraphFalso, error

from bot import alertas, config, db, graph, leads, procesar, textos, trabajador, webhook
from bot.graph import ErrorRed, Graph, SinSecretos
from bot.ritmo import iso

POST = f"{PAGINA}_1"


@pytest.fixture
def base(conn, monkeypatch):
    textos.sembrar(conn)
    config.guardar(conn, "modo_prueba", False)
    monkeypatch.setattr(alertas, "_enviar", lambda *a, **k: True)
    return conn


@pytest.fixture
def falso():
    return GraphFalso()


def fila(conn, cid):
    return conn.execute("SELECT * FROM comentarios WHERE id = ?", (cid,)).fetchone()


def uno(conn, falso, cid, ahora=AHORA):
    return procesar.procesar_comentario(conn, falso.graph(), cid, ahora, random.Random(1))


def poner(conn, cid, **campos):
    with conn:
        conn.execute(f"UPDATE comentarios SET {', '.join(f'{k} = ?' for k in campos)} WHERE id = ?",
                     (*campos.values(), cid))


def claves(falso):
    return [ll["clave"] for ll in falso.llamadas]


def pagina(ids, after=None, next_=True):
    """Una página de respuestas de /comments con autores `ids`."""
    datos = {"data": [{"id": f"r{i}", "from": {"id": a}} for i, a in enumerate(ids)]}
    if after is not None or next_:
        datos["paging"] = {"cursors": {"after": after} if after is not None else {}}
        if next_:
            datos["paging"]["next"] = "https://graph.facebook.com/v27.0/x/comments?after=zz"
    return (200, datos)


def publica_incierta(conn, cid="c1", nombre="Ana", user_id=None):
    meter_comentario(conn, cid, nombre, estado="dm_enviado", user_id=user_id)
    poner(conn, cid, dm_en=iso(AHORA - timedelta(minutes=5)), motivo=procesar.PUBLICA_INCIERTA)


# ================================================================ A. modo de prueba con marcas


@pytest.mark.parametrize("estado", ["pendiente", "reintentar"])
def test_prueba_con_dm_incierto_queda_fallido_y_bloquea_otro_dm(base, falso, estado):
    meter_comentario(base, "c1", "Ana", estado=estado)
    poner(base, "c1", motivo=procesar.DM_INCIERTO, intentos=1)
    config.guardar(base, "modo_prueba", True)
    assert uno(base, falso, "c1") == "fallido"
    f = fila(base, "c1")
    assert f["motivo"] == procesar.DM_INCIERTO and falso.llamadas == []
    # Otro comentario de la misma persona en la misma publicación, ya sin modo de prueba: nunca un 2.º DM.
    config.guardar(base, "modo_prueba", False)
    meter_comentario(base, "c2", "Ana", hace_min=1)
    assert uno(base, falso, "c2") == "saltado"
    assert fila(base, "c2")["motivo"] == "ya_atendido" and falso.de("dm") == []


def test_prueba_reintentar_del_panel_con_prueba_activa_no_llama_a_meta(base, falso):
    meter_comentario(base, "c1", "Ana")
    poner(base, "c1", motivo=procesar.DM_INCIERTO)
    config.guardar(base, "modo_prueba", True)
    uno(base, falso, "c1")
    assert procesar.reintentar(base, "c1", AHORA)
    assert fila(base, "c1")["estado"] == "pendiente" and fila(base, "c1")["motivo"] == procesar.DM_INCIERTO
    assert uno(base, falso, "c1") == "fallido"
    assert falso.llamadas == [] and fila(base, "c1")["motivo"] == procesar.DM_INCIERTO


def test_prueba_luego_reintentar_sin_prueba_meta_dice_10900_no_publica_nada(base, falso):
    meter_comentario(base, "c1", "Ana")
    poner(base, "c1", motivo=procesar.DM_INCIERTO)
    config.guardar(base, "modo_prueba", True)
    uno(base, falso, "c1")
    config.guardar(base, "modo_prueba", False)
    assert procesar.reintentar(base, "c1", AHORA)
    falso.poner("dm", error(10900))
    assert uno(base, falso, "c1") == "fallido"
    assert falso.de("respuesta") == [] and fila(base, "c1")["motivo"] == procesar.DM_INCIERTO


def test_prueba_reintentar_con_otro_dm_ya_entregado_no_manda_otro(base, falso):
    meter_comentario(base, "c0", "Ana", estado="completado", hace_min=20)
    poner(base, "c0", dm_en=iso(AHORA - timedelta(minutes=20)))
    meter_comentario(base, "c1", "Ana")
    poner(base, "c1", motivo=procesar.DM_INCIERTO)
    config.guardar(base, "modo_prueba", True)
    uno(base, falso, "c1")
    config.guardar(base, "modo_prueba", False)
    assert procesar.reintentar(base, "c1", AHORA)
    assert uno(base, falso, "c1") == "fallido"
    assert falso.llamadas == [] and fila(base, "c1")["motivo"] == procesar.DM_INCIERTO


@pytest.mark.parametrize("estado,motivo", [("dm_enviado", "publica_incierta"), ("dm_enviado", None),
                                           ("reintentar", "alt_incierta"), ("reintentar", "pendiente_alt")])
def test_prueba_con_publica_o_alt_en_curso_no_llama_a_meta(base, falso, estado, motivo):
    meter_comentario(base, "c1", "Ana", estado=estado)
    poner(base, "c1", motivo=motivo, dm_en=iso(AHORA) if estado == "dm_enviado" else None)
    config.guardar(base, "modo_prueba", True)
    assert uno(base, falso, "c1") == "simulado"
    assert falso.llamadas == []
    if estado == "dm_enviado":  # el DM sí salió: sigue contando como atendido
        config.guardar(base, "modo_prueba", False)
        meter_comentario(base, "c2", "Ana", hace_min=1)
        assert uno(base, falso, "c2") == "saltado" and falso.de("dm") == []


def test_prueba_usuario_de_prueba_con_dm_incierto_sigue_el_camino_real(base, falso):
    meter_comentario(base, "c1", "Ana", user_id="psid-prueba")
    poner(base, "c1", motivo=procesar.DM_INCIERTO)
    config.guardar(base, "modo_prueba", True)
    config.guardar(base, "usuarios_prueba", ["psid-prueba"])
    falso.poner("dm", error(10900))  # el intento anterior sí llegó
    assert uno(base, falso, "c1") == "fallido"
    assert falso.de("respuesta") == []


def test_prueba_sin_marca_sigue_simulando(base, falso):
    meter_comentario(base, "c1", "Ana")
    config.guardar(base, "modo_prueba", True)
    assert uno(base, falso, "c1") == "simulado" and falso.llamadas == []


# ================================================================ B. paginación de pagina_ya_respondio


def test_pagina_respondio_en_la_tercera_pagina(falso):
    falso.poner("comprobar", pagina(["u1"] * 3, after="cur1"), pagina(["u2"], after="cur2"),
                pagina(["u3", PAGINA], after="cur3"))
    assert falso.graph().pagina_ya_respondio("c1") is True
    gets = falso.de("comprobar")
    assert len(gets) == 3
    afters = [parse_qs(urlsplit(g["url"]).query).get("after") for g in gets]
    assert afters == [None, ["cur1"], ["cur2"]]
    assert all(TOKEN not in g["url"] for g in gets)


def test_pagina_cursor_raro_va_codificado(falso):
    raro = "a&access_token=robado#x=1 y"
    falso.poner("comprobar", pagina(["u1"], after=raro), pagina([PAGINA], next_=False))
    assert falso.graph().pagina_ya_respondio("c1") is True
    q = parse_qs(urlsplit(falso.de("comprobar")[1]["url"]).query)
    assert q["after"] == [raro] and "access_token" not in q


def test_pagina_cursor_repetido_no_publica(falso):
    falso.poner("comprobar", pagina(["u1"], after="mismo"))
    with pytest.raises(ErrorRed) as e:
        falso.graph().pagina_ya_respondio("c1")
    assert e.value.quiza_enviado is False
    assert len(falso.de("comprobar")) == Graph.PAGINAS_RESPUESTAS


def test_pagina_justo_diez_paginas_y_fin(falso):
    paginas = [pagina(["u"], after=f"c{i}") for i in range(9)] + [pagina(["u"], next_=False)]
    falso.poner("comprobar", *paginas)
    assert falso.graph().pagina_ya_respondio("c1") is False
    assert len(falso.de("comprobar")) == 10


def test_pagina_cursor_sin_next_es_la_ultima(falso):
    falso.poner("comprobar", pagina(["u"], after="c1", next_=False), pagina([PAGINA]))
    assert falso.graph().pagina_ya_respondio("c1") is False
    assert len(falso.de("comprobar")) == 1


def test_pagina_data_rara_y_from_numerico(falso):
    falso.poner("comprobar", (200, {"data": "basura", "paging": {"next": "x", "cursors": {"after": "k"}}}),
                (200, {"data": [None, 5, {"from": None}, {"from": {"id": int(PAGINA)}}]}))
    assert falso.graph().pagina_ya_respondio("c1") is True


# Fallo real que encontró la revisión (arreglado en graph.py): `next` sin cursor → no se sabe → ErrorRed.
@pytest.mark.parametrize("cursores", [{}, {"after": ""}, {"after": 123}, None, "basura"])
def test_pagina_next_sin_cursor_no_debe_dar_por_no_respondida(falso, cursores):
    paging = {"next": "https://graph.facebook.com/v27.0/c1/comments?after=QVFI"}
    if cursores is not None:
        paging["cursors"] = cursores
    falso.poner("comprobar", (200, {"data": [{"from": {"id": "u1"}}], "paging": paging}))
    with pytest.raises(ErrorRed):
        falso.graph().pagina_ya_respondio("c1")


def test_flujo_next_sin_cursor_no_publica_dos_veces(base, falso):
    publica_incierta(base)
    falso.poner("comprobar", (200, {"data": [{"from": {"id": "u1"}}], "paging": {"next": "https://x/y"}}))
    uno(base, falso, "c1")
    assert falso.de("respuesta") == []


def test_flujo_respuesta_de_la_pagina_en_pagina_2_no_repite(base, falso):
    publica_incierta(base)
    falso.poner("comprobar", pagina(["u"] * 50, after="k1"), pagina([PAGINA], next_=False))
    assert uno(base, falso, "c1") == "completado"
    assert falso.de("respuesta") == [] and len(falso.de("comprobar")) == 2


@pytest.mark.parametrize("fallo", [httpx.ReadTimeout, error(status=500, code=1), error(code=4),
                                   error(code=190), error(code=100, subcode=33)])
def test_flujo_error_a_mitad_de_paginacion_no_publica(base, falso, fallo):
    publica_incierta(base)
    falso.poner("comprobar", pagina(["u"], after="k1"), fallo)
    assert uno(base, falso, "c1") == "dm_enviado"
    f = fila(base, "c1")
    assert f["motivo"] == procesar.PUBLICA_INCIERTA and f["listo_desde"]
    assert falso.de("respuesta") == []


def test_flujo_cursor_repetido_seis_vueltas_nunca_publica(base, falso):
    publica_incierta(base)
    falso.poner("comprobar", pagina(["u"], after="mismo"))
    ahora = AHORA
    for _ in range(8):
        uno(base, falso, "c1", ahora)
        ahora += timedelta(minutes=31)
    f = fila(base, "c1")
    assert f["estado"] == "completado" and "no publicada" in f["motivo"]
    assert falso.de("respuesta") == [] and falso.de("dm") == []


def test_flujo_alt_incierta_con_respuesta_en_pagina_2(base, falso):
    meter_comentario(base, "c1", "Ana", estado="reintentar")
    poner(base, "c1", motivo=procesar.ALT_INCIERTA)
    falso.poner("comprobar", pagina(["u"], after="k1"), pagina([PAGINA], next_=False))
    assert uno(base, falso, "c1") == "completado_alt"
    assert falso.de("respuesta") == [] and falso.de("dm") == []


def test_flujo_alt_incierta_agota_intentos_y_reintentar_del_panel_vuelve_a_comprobar(base, falso):
    meter_comentario(base, "c1", "Ana", estado="reintentar")
    poner(base, "c1", motivo=procesar.ALT_INCIERTA)
    falso.poner("comprobar", pagina(["u"], after="mismo"))
    ahora = AHORA
    for _ in range(8):
        uno(base, falso, "c1", ahora)
        ahora += timedelta(minutes=31)
    assert fila(base, "c1")["estado"] == "fallido" and fila(base, "c1")["motivo"] == procesar.ALT_INCIERTA
    assert procesar.reintentar(base, "c1", ahora)
    falso.poner("comprobar", pagina([PAGINA], next_=False))
    assert uno(base, falso, "c1", ahora) == "completado_alt"
    assert falso.de("respuesta") == [] and falso.de("dm") == []


def test_flujo_publica_normal_no_pagina(base, falso):
    """Regresión: sin marca de incierta no se comprueba nada y se publica una sola vez."""
    meter_comentario(base, "c1", "Ana", estado="dm_enviado")
    poner(base, "c1", dm_en=iso(AHORA))
    assert uno(base, falso, "c1") == "completado"
    assert claves(falso) == ["respuesta"]


# ================================================================ C. altas y borrados en el mismo aviso


def ev(cid, user="psid-ana", nombre="Ana"):
    return webhook.EventoComentario(cid, POST, user, nombre, "info", iso(AHORA - timedelta(minutes=1)), False, PAGINA)


def test_alta_y_borrado_en_el_mismo_aviso(base, falso):
    webhook.guardar(base, [ev("c1")], [], AHORA, borrados=["c1", "c1"])
    assert fila(base, "c1")["estado"] == "saltado" and fila(base, "c1")["motivo"] == "comentario_borrado"
    assert procesar.procesar_lote(base, falso.graph(), AHORA, random.Random(1)) == 0
    assert falso.llamadas == []


def test_alta_repetida_y_borrado_no_tocan_un_dm_en_el_aire_ni_entregado(base, falso):
    meter_comentario(base, "c1", "Ana", estado="reintentar", user_id="psid-ana")
    poner(base, "c1", motivo=procesar.DM_INCIERTO)
    meter_comentario(base, "c2", "Bea", estado="dm_enviado", user_id="psid-bea")
    poner(base, "c2", dm_en=iso(AHORA))
    webhook.guardar(base, [ev("c1"), ev("c2", "psid-bea", "Bea")], [], AHORA, borrados=["c1", "c2"])
    assert fila(base, "c1")["estado"] == "reintentar" and fila(base, "c1")["motivo"] == procesar.DM_INCIERTO
    assert fila(base, "c2")["estado"] == "dm_enviado"
    assert base.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'comentario_borrado'").fetchone()[0] == 2


def test_borrado_entre_leer_y_reclamar_el_dm(base, falso, monkeypatch):
    meter_comentario(base, "c1", "Ana")
    original = textos.preparar

    def preparar(conn, tipo, *a, **k):
        if tipo == "dm":
            webhook.guardar(conn, [], [], AHORA, borrados=["c1"])
        return original(conn, tipo, *a, **k)

    monkeypatch.setattr(procesar.textos, "preparar", preparar)
    assert uno(base, falso, "c1") == "saltado"
    assert falso.llamadas == []


def test_borrado_entre_los_dos_reclamos_de_la_alternativa(base, falso, monkeypatch):
    meter_comentario(base, "c1", "Ana", estado="reintentar")
    poner(base, "c1", motivo=procesar.PENDIENTE_ALT)
    original = textos.preparar

    def preparar(conn, tipo, *a, **k):
        if tipo == "respuesta_alt":
            webhook.guardar(conn, [], [], AHORA, borrados=["c1"])
        return original(conn, tipo, *a, **k)

    monkeypatch.setattr(procesar.textos, "preparar", preparar)
    assert uno(base, falso, "c1") == "saltado"
    assert falso.de("respuesta") == []


# ================================================================ D. base bloqueada con mensajes (leads)


def llega(conn, texto, mid="m1", psid="psid-ana"):
    webhook.guardar(conn, [], [webhook.EventoMensaje(mid, psid, texto, iso(AHORA - timedelta(minutes=1)), PAGINA,
                                                     False)], AHORA)


def test_base_bloqueada_a_ratos_no_descarta_un_lead(base, monkeypatch):
    llega(base, "mi número es 801 555 1234")
    llega(base, "y el de mi hermana 801 555 9999", mid="m2", psid="psid-bea")
    original, veces = leads.apuntar, {"n": 0}

    def apuntar(*a, **k):
        veces["n"] += 1
        if veces["n"] <= 8:
            raise sqlite3.OperationalError("database is locked")
        return original(*a, **k)

    monkeypatch.setattr(procesar.leads, "apuntar", apuntar)
    for i in range(8):
        procesar.procesar_mensajes(base, None, AHORA + timedelta(seconds=i))
    assert base.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 0
    assert base.execute("SELECT COUNT(*) FROM mensajes WHERE procesado = 0").fetchone()[0] == 2
    procesar.procesar_mensajes(base, None, AHORA + timedelta(minutes=1))
    assert base.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 2
    assert base.execute("SELECT COUNT(*) FROM eventos WHERE detalle LIKE '%descartado%'").fetchone()[0] == 0


def test_base_bloqueada_de_verdad_por_otro_proceso(base):
    llega(base, "mi número es 801 555 1234")
    base.execute("PRAGMA busy_timeout = 50")
    otra = db.conectar()
    otra.execute("PRAGMA busy_timeout = 50")
    try:
        otra.execute("BEGIN IMMEDIATE")
        for _ in range(7):
            procesar.procesar_mensajes(base, None, AHORA)
        otra.rollback()
    finally:
        otra.close()
    assert base.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 0
    procesar.procesar_mensajes(base, None, AHORA)
    assert base.execute("SELECT telefono FROM leads").fetchone()[0] == "8015551234"


def test_fallo_no_de_base_se_sigue_descartando_al_quinto(base, monkeypatch):
    """Regresión: un mensaje raro (fallo que no es de la base) no se queda atascado para siempre."""
    llega(base, "hola sin número")
    monkeypatch.setattr(procesar.conversacion, "extraer_telefono", lambda t: (_ for _ in ()).throw(ValueError("x")))
    for i in range(procesar.INTENTOS_MENSAJE):
        procesar.procesar_mensajes(base, None, AHORA + timedelta(seconds=i))
    assert base.execute("SELECT procesado FROM mensajes").fetchone()[0] == 1


# ================================================================ E. tokens raros


@pytest.mark.parametrize("token", ["", " ", "tok en", "tok\ten", "tokén", "abc\u200bdef", "abc\x7f",
                                   "abc\x00", "abc def", "abc\n", "EAA x"])
def test_token_raro_es_sin_secretos(token):
    with pytest.raises(SinSecretos):
        Graph(PAGINA, token, transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})))


@pytest.mark.parametrize("token", ["EAAtokendeprueba123", "123456|abc-DEF_ghi.jkl", "EAA~!@$%^&*()=+[]{}:;'\",<>?/"])
def test_token_normal_sigue_valiendo(token):
    vistos = []

    def manejar(r):
        vistos.append(r.headers["authorization"])
        return httpx.Response(200, json={"id": PAGINA, "name": "x"})

    g = Graph(PAGINA, token, transport=httpx.MockTransport(manejar))
    g.comprobar_token()
    assert vistos == [f"Bearer {token}"]


def test_trabajador_con_token_raro_no_toca_comentarios_y_registra_leads(base):
    meter_comentario(base, "c1", "Ana")
    llega(base, "mi número es 801 555 1234")
    t = trabajador.Trabajador(base, lambda: graph.Graph(PAGINA, "EAAñ"), espera_corta=(0.0, 0.0),
                              espera_larga=5.0)
    t.vuelta(AHORA)
    assert fila(base, "c1")["estado"] == "pendiente"
    assert base.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 1
    assert base.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'sin_secretos'").fetchone()[0] == 1


# ================================================================ F. confirmaciones colgadas


def lead(conn, user="psid-ana", confirmacion="pendiente", confirmacion_en=None):
    with conn:
        conn.execute("INSERT OR IGNORE INTO contactos (user_id, usuario) VALUES (?, 'Ana')", (user,))
        return conn.execute(
            "INSERT INTO leads (user_id, usuario, telefono, creado_en, mensaje_en, confirmacion, confirmacion_en, "
            "correo_en) VALUES (?, 'Ana', '8015551234', ?, ?, ?, ?, ?)",
            (user, iso(AHORA), iso(AHORA - timedelta(minutes=1)), confirmacion,
             iso(confirmacion_en) if confirmacion_en else None, iso(AHORA))).lastrowid


def confirmacion(conn, lid):
    return conn.execute("SELECT confirmacion FROM leads WHERE id = ?", (lid,)).fetchone()[0]


def test_colgada_vieja_pasa_a_incierta_y_reciente_no(base, falso):
    vieja = lead(base, "psid-a", "enviando", AHORA - timedelta(minutes=11))
    reciente = lead(base, "psid-b", "enviando", AHORA - timedelta(minutes=5))
    t = trabajador.Trabajador(base, falso.graph, espera_corta=(0.0, 0.0), espera_larga=5.0)
    t.vuelta(AHORA)
    assert confirmacion(base, vieja) == "incierta" and confirmacion(base, reciente) == "enviando"
    assert falso.de("mensaje") == []
    t.vuelta(AHORA + timedelta(minutes=6))
    assert confirmacion(base, reciente) == "incierta" and falso.de("mensaje") == []


def test_confirmacion_enviada_pero_sin_apuntar_nunca_se_repite(base, falso, monkeypatch):
    lid = lead(base)
    original = procesar._confirmacion

    def _confirmacion(conn, lead_id, estado, ahora, antes=None):
        if estado == "enviada":
            raise sqlite3.OperationalError("database is locked")
        return original(conn, lead_id, estado, ahora, antes)

    monkeypatch.setattr(procesar, "_confirmacion", _confirmacion)
    t = trabajador.Trabajador(base, falso.graph, espera_corta=(0.0, 0.0), espera_larga=5.0)
    ahora = AHORA
    for _ in range(15):
        t.vuelta(ahora)
        ahora += timedelta(minutes=1)
    assert len(falso.de("mensaje")) == 1
    assert confirmacion(base, lid) == "incierta"


def test_confirmacion_sin_textos_un_aviso_cada_15_min_y_no_sale(base, falso):
    lid = lead(base)
    with base:
        base.execute("DELETE FROM textos WHERE tipo = 'confirmar_numero'")
    for i in range(20):
        procesar.confirmar_pendientes(base, falso.graph(), AHORA + timedelta(minutes=i))
    avisos = base.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'error' AND detalle LIKE "
                          "'No se puede preparar la confirmación%'").fetchone()[0]
    assert avisos == 2 and confirmacion(base, lid) == "pendiente" and falso.llamadas == []


# ================================================================ G. vueltas seguidas con «Reintentar» del panel


def test_dm_incierto_10900_reintentar_del_panel_no_publica_nunca(base, falso):
    meter_comentario(base, "c1", "Ana")
    falso.poner("dm", httpx.ReadTimeout, error(10900))
    assert uno(base, falso, "c1") == "reintentar"
    assert uno(base, falso, "c1", AHORA + timedelta(minutes=2)) == "fallido"
    for i in range(3):
        assert procesar.reintentar(base, "c1", AHORA + timedelta(minutes=3 + i))
        uno(base, falso, "c1", AHORA + timedelta(minutes=3 + i))
        assert fila(base, "c1")["motivo"] == procesar.DM_INCIERTO
    assert falso.de("respuesta") == []


def test_dm_ok_sin_message_id_y_luego_ok_publica_una_vez(base, falso):
    meter_comentario(base, "c1", "Ana")
    falso.poner("dm", (200, {"recipient_id": "psid-Ana"}), OK_DM)
    uno(base, falso, "c1")
    assert falso.de("respuesta") == []
    uno(base, falso, "c1", AHORA + timedelta(minutes=2))
    uno(base, falso, "c1", AHORA + timedelta(minutes=10))
    assert len(falso.de("respuesta")) == 1
