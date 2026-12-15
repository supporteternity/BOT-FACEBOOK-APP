"""CONTRATOS §42 (decisión del usuario, 15 dic): ventana de publicaciones por última actividad, alta de una publicación
propia con la dirección del aviso, lo antiguo no retrasa lo nuevo, «Más relevantes» en el Registro, `comentado_en` en el
CSV del Registro y la alarma «24 h sin ninguna respuesta completa». Sin internet."""

import json
from datetime import UTC, datetime, timedelta

from agente_falso import CUENTA, comentario
from test_bucle_perfil import INICIO, POST, _aviso, cerebro, correos, correr, vps  # noqa: F401 (fixtures)

from bot import config
from bot.canal import PERFIL
from bot.perfil import detector
from bot.ritmo import iso

PLAT = PERFIL.plataforma


def sin_completados(conn, momento):
    from panel.app import sin_completados as alarma  # aquí: cada test falla por su cuenta sin el arreglo

    return alarma(conn, momento)


def publicacion(conn, numero, primera_vez, vista_en=None, enlace=None):
    with conn:
        conn.execute("INSERT INTO publicaciones (id, enlace, primera_vez, activa, plataforma, vista_en) "
                     "VALUES (?, ?, ?, 1, ?, ?)",
                     (f"perfil:{numero}", enlace or f"https://www.facebook.com/{CUENTA}/posts/{numero}",
                      iso(primera_vez), PLAT, iso(vista_en) if vista_en else None))


def estado(conn, cid):
    f = conn.execute("SELECT estado, motivo FROM comentarios WHERE id = ?", (cid,)).fetchone()
    return tuple(f) if f else None


# ---------------------------------------------------------------- 1. ventana por última actividad


def test_la_ventana_cuenta_desde_la_ultima_actividad(conn, vps):
    _, agente, reloj = vps
    hace = INICIO - timedelta(days=10)
    publicacion(conn, "701", hace)  # descubierta hace 10 días y nada más: fuera
    publicacion(conn, "702", hace, vista_en=INICIO - timedelta(days=1))  # sigue en la biografía: dentro
    publicacion(conn, "703", hace)  # un comentario hace 2 días: dentro
    with conn:
        conn.execute("INSERT INTO comentarios (id, post_id, user_id, texto, plataforma, recibido_en, estado, "
                     "actualizado_en) VALUES ('perfil:703_1', 'perfil:703', 'perfil:9', 'x', ?, ?, 'completado', ?)",
                     (PLAT, iso(INICIO - timedelta(days=2)), iso(INICIO - timedelta(days=2))))
    c = cerebro(conn, agente, reloj)
    assert {p["id"] for p in c._posts(INICIO)} == {"perfil:702", "perfil:703"}


def test_la_biografia_renueva_la_actividad(conn, vps):
    publicacion(conn, "701", INICIO - timedelta(days=10))
    detector.guardar_publicaciones(conn, [{"id": "701", "url": "https://www.facebook.com/reel/701", "tipo": "reel"}],
                                   INICIO)
    assert conn.execute("SELECT vista_en FROM publicaciones WHERE id = 'perfil:701'").fetchone()[0] == iso(INICIO)


def test_a_la_semana_de_instalarlo_sigue_leyendo_los_reels_de_la_biografia(conn, vps):
    """Caso del cliente: todos los reels se descubrieron el 11–12 dic. El 18–19 dic (`primera_vez` + 7 días) el bot
    dejaba de leerlos todos aunque siguieran en la biografía."""
    _, agente, reloj = vps
    publicacion(conn, POST, INICIO - timedelta(days=8))
    agente.posts[POST] = [comentario("1", "777", INICIO + timedelta(minutes=1))]
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 10 * 60)
    assert estado(conn, f"perfil:{POST}_1") == ("completado", None)


def test_un_aviso_reactiva_una_publicacion_caducada_y_se_lee_ya(conn, vps):
    _, agente, reloj = vps
    publicacion(conn, "610", INICIO - timedelta(days=10))  # ya no sale en la biografía
    c = cerebro(conn, agente, reloj)
    assert "perfil:610" not in {p["id"] for p in c._posts(INICIO)}
    c._avisos([_aviso("610", "1")], INICIO)  # primera lectura: solo se apunta
    c._avisos([_aviso("610", "2")], INICIO)
    assert c.urgentes == ["perfil:610"]
    assert "perfil:610" in {p["id"] for p in c._posts(INICIO)}


# ---------------------------------------------------------------- 2. aviso de un reel fuera de los 30 primeros


def _aviso_reel(numero, firma):
    return {"id": numero, "url": f"https://www.facebook.com/reel/{numero}/?notif_id=1&ref=notif", "firma": firma,
            "tuya": True}


def test_un_reel_fuera_de_la_biografia_se_da_de_alta_con_el_aviso_y_se_lee(conn, vps):
    """El aviso «comentó tu reel» de un reel más antiguo que los 30 primeros: la biografía no lo trae nunca. Antes el
    aviso se perdía; ahora se da de alta con la dirección del aviso y se lee ya."""
    _, agente, reloj = vps
    agente.notificaciones = [_aviso_reel("777", "1")]
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 2 * 60)
    agente.posts["777"] = [comentario("5", "555", reloj())]
    agente.notificaciones = [_aviso_reel("777", "2")]
    correr(c, agente, reloj, 4 * 60)
    assert estado(conn, "perfil:777_5") == ("completado", None)
    p = conn.execute("SELECT enlace, tipo FROM publicaciones WHERE id = 'perfil:777'").fetchone()
    assert tuple(p) == ("https://www.facebook.com/reel/777/?notif_id=1&ref=notif", "reel")
    assert conn.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'perfil_alta_aviso'").fetchone()[0] == 1


def test_regla_minima_del_comentario_sin_fecha_de_una_publicacion_dada_de_alta_por_aviso(conn, vps):
    """Sin fecha, la primera lectura marca `anterior` (nunca se escribe a quien comentó antes de vincular). Si la
    publicación entró por un aviso nuevo, el primero sin fecha (el más reciente, con «Más recientes») es el del
    aviso: solo ese queda pendiente."""
    def sin_fecha(cid, autor, respuesta_a=None):
        return dict(comentario(cid, autor, INICIO, respuesta_a=respuesta_a), fecha=None)

    lista = [sin_fecha("1", "11", respuesta_a="9"), sin_fecha("2", "12"), sin_fecha("3", "13")]
    ahora = INICIO + timedelta(hours=1)
    assert detector.guardar_comentarios(conn, "perfil:801", lista, ahora, aviso_nuevo=True) == 1
    assert [estado(conn, f"perfil:801_{n}") for n in "123"] == [
        ("saltado", "anterior"), ("pendiente", None), ("saltado", "anterior")]
    # Sin el aviso: todo `anterior` (lo de siempre).
    assert detector.guardar_comentarios(conn, "perfil:802", [sin_fecha("4", "14")], ahora) == 0
    assert estado(conn, "perfil:802_4") == ("saltado", "anterior")
    # Si alguno trae fecha posterior a vincular, ese es el del aviso: los sin fecha, `anterior`.
    lista = [sin_fecha("5", "15"), comentario("6", "16", INICIO + timedelta(minutes=30))]
    assert detector.guardar_comentarios(conn, "perfil:803", lista, ahora, aviso_nuevo=True) == 1
    assert estado(conn, "perfil:803_5") == ("saltado", "anterior")
    assert estado(conn, "perfil:803_6") == ("pendiente", None)
    # Solo en la primera lectura.
    assert detector.guardar_comentarios(conn, "perfil:803", [sin_fecha("7", "17")], ahora, aviso_nuevo=True) == 1
    assert detector.guardar_comentarios(conn, "perfil:801", [sin_fecha("8", "18")], ahora, aviso_nuevo=True) == 1


def _leer_sin_fecha(agente, **extra):
    original = agente._leer_comentarios

    def leer(d):
        r = original(d)
        if r.get("ok"):
            r["comentarios"] = [dict(c, fecha=None) for c in r["comentarios"]]
            r.update(extra)
        return r
    agente._leer_comentarios = leer


def test_el_comentario_del_aviso_sin_fecha_recibe_su_dm_solo_con_mas_recientes(conn, vps):
    _, agente, reloj = vps
    _leer_sin_fecha(agente, filtro=True)
    agente.notificaciones = [_aviso_reel("777", "1")]
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 2 * 60)
    agente.posts["777"] = [comentario("5", "555", reloj()), comentario("4", "444", INICIO - timedelta(days=30))]
    agente.notificaciones = [_aviso_reel("777", "2")]
    correr(c, agente, reloj, 4 * 60)
    assert estado(conn, "perfil:777_5") == ("completado", None)
    assert estado(conn, "perfil:777_4") == ("saltado", "anterior")  # lo de antes de vincular: nunca


def test_con_mas_relevantes_nada_sin_fecha_y_queda_en_el_registro(conn, vps):
    _, agente, reloj = vps
    _leer_sin_fecha(agente, filtro=False, orden="relevantes")
    agente.notificaciones = [_aviso_reel("777", "1")]
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 2 * 60)
    agente.posts["777"] = [comentario("5", "555", reloj())]
    agente.notificaciones = [_aviso_reel("777", "2")]
    correr(c, agente, reloj, 4 * 60)
    assert estado(conn, "perfil:777_5") == ("saltado", "anterior")  # sin el orden por fecha, no se arriesga
    eventos = conn.execute("SELECT detalle FROM eventos WHERE tipo = 'perfil_orden_relevantes' "
                           "AND detalle LIKE 'perfil:777:%'").fetchall()
    assert len(eventos) == 1  # como mucho uno por publicación y hora
    assert conn.execute("SELECT COUNT(*) FROM trabajos_perfil WHERE tipo = 'leer_comentarios' AND datos LIKE "
                        "'%\"777\"%'").fetchone()[0] >= 2


def test_sin_el_campo_orden_no_hay_evento(conn, vps):
    _, agente, reloj = vps
    publicacion(conn, POST, INICIO)
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 5 * 60)
    assert conn.execute("SELECT COUNT(*) FROM trabajos_perfil WHERE tipo = 'leer_comentarios'").fetchone()[0] >= 1
    assert conn.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'perfil_orden_relevantes'").fetchone()[0] == 0


# ---------------------------------------------------------------- 3. lo antiguo no retrasa lo nuevo


def _antiguo(conn, numero, hace_dias):
    cid = f"perfil:{POST}_{numero}"
    with conn:
        conn.execute(
            "INSERT INTO comentarios (id, post_id, user_id, nombre, texto, plataforma, comentado_en, recibido_en, "
            "estado, motivo, actualizado_en) VALUES (?, ?, ?, ?, 'Ventas', ?, ?, ?, 'saltado', 'anterior', ?)",
            (cid, f"perfil:{POST}", f"perfil:{9000 + numero}", f"Persona {numero}", PLAT,
             iso(INICIO - timedelta(days=hace_dias)), iso(INICIO), iso(INICIO)))
    return cid


def test_lo_antiguo_no_cuenta_para_el_descanso_largo_ni_retrasa_lo_nuevo(conn, vps):
    _, agente, reloj = vps
    config.guardar(conn, "perfil_antiguos", True)
    config.guardar(conn, "perfil_cada_dm", 450)  # pausa de 225–675 s: lo nuevo no puede esperarla
    publicacion(conn, POST, INICIO)
    viejos = [_antiguo(conn, n, 10 + n) for n in (1, 2, 3)]
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 60)
    salidos = [v for v in viejos if conn.execute("SELECT dm_en FROM comentarios WHERE id = ?", (v,)).fetchone()[0]]
    assert len(salidos) == 1
    assert c.contador.hechas == 0  # lo antiguo no cuenta para el descanso largo
    antiguo_en = datetime.fromisoformat(
        conn.execute("SELECT dm_en FROM comentarios WHERE id = ?", (salidos[0],)).fetchone()[0])
    agente.posts[POST] = [comentario("77", "555", reloj())]
    correr(c, agente, reloj, 6 * 60)
    nuevo = conn.execute("SELECT estado, dm_en FROM comentarios WHERE id = ?", (f"perfil:{POST}_77",)).fetchone()
    assert nuevo["estado"] == "completado"
    espera = datetime.fromisoformat(nuevo["dm_en"]) - antiguo_en
    assert timedelta(seconds=30) <= espera < timedelta(seconds=225), espera
    # Ningún antiguo salió entre el primero y el nuevo, y los antiguos siguen espaciados por «Cada cuánto escribe».
    momentos = sorted(datetime.fromisoformat(f[0]) for f in conn.execute(
        "SELECT dm_en FROM comentarios WHERE dm_en IS NOT NULL AND motivo = 'antiguo'"))
    assert momentos[0] == antiguo_en
    assert all(m > datetime.fromisoformat(nuevo["dm_en"]) for m in momentos[1:])


def test_adelantar_solo_tras_un_antiguo_con_algo_nuevo_y_la_pausa_minima(conn, vps):
    _, agente, reloj = vps
    c = cerebro(conn, agente, reloj)
    t = INICIO
    assert not c._adelantar(t + timedelta(minutes=5))  # sin antiguo: nunca
    c.antiguo_en = t
    assert not c._adelantar(t + timedelta(minutes=5))  # sin nada nuevo en la cola
    publicacion(conn, POST, INICIO)
    with conn:
        conn.execute("INSERT INTO comentarios (id, post_id, user_id, texto, plataforma, recibido_en, estado, "
                     "actualizado_en) VALUES (?, ?, 'perfil:5', 'info', ?, ?, 'pendiente', ?)",
                     (f"perfil:{POST}_9", f"perfil:{POST}", PLAT, iso(t), iso(t)))
    assert not c._adelantar(t + timedelta(seconds=29))  # la pausa mínima, siempre
    assert c._adelantar(t + timedelta(seconds=30))


# ---------------------------------------------------------------- 4. CSV del Registro


def test_csv_del_registro_lleva_comentado_en_al_final(conn):
    import csv
    import io

    from test_panel_perfil import CLAVE, entrar, meter, nuevo_cliente, perfil

    (config.carpeta_datos() / ".env").write_text(f"PANEL_CONTRASENA={CLAVE}\n", encoding="utf-8")
    c = nuevo_cliente()
    assert entrar(c).status_code == 303
    cid = meter(conn, "1", "pepeperfil", plataforma=PLAT)
    comentado = conn.execute("SELECT comentado_en FROM comentarios WHERE id = ?", (cid,)).fetchone()[0]
    filas = list(csv.reader(io.StringIO(perfil(c).get("/registro.csv").text.lstrip("﻿"))))
    assert filas[0] == ["id", "post_id", "nombre", "texto", "estado", "motivo", "intentos", "codigo_error",
                        "ultimo_error", "recibido_en", "actualizado_en", "comentado_en"]
    assert filas[1][0] == cid and filas[1][-1] == comentado


# ---------------------------------------------------------------- 5. alarma «sin completados»

AHORA = datetime(2026, 12, 15, 18, 0, tzinfo=UTC)


def detectado(conn, n, estado_="completado_alt", hace=timedelta(hours=2), plataforma=PLAT, publica_en=None):
    with conn:
        conn.execute("INSERT OR IGNORE INTO publicaciones (id, primera_vez, plataforma) VALUES ('perfil:1', ?, ?)",
                     (iso(AHORA - timedelta(days=3)), PLAT))
        conn.execute("INSERT INTO comentarios (id, post_id, user_id, texto, plataforma, recibido_en, estado, "
                     "actualizado_en, publica_en) VALUES (?, 'perfil:1', ?, 'info', ?, ?, ?, ?, ?)",
                     (f"perfil:1_{n}", f"perfil:{n}", plataforma, iso(AHORA - hace), estado_,
                      iso(AHORA - hace + timedelta(minutes=5)), publica_en))


def test_sin_completados_salta_con_3_detectados_y_ninguno_completo(conn):
    for n, e in ((1, "completado_alt"), (2, "fallido"), (3, "pendiente")):
        detectado(conn, n, e)
    assert sin_completados(conn, AHORA)


def test_sin_completados_no_salta_si_alguno_se_completo(conn):
    for n in (1, 2, 3):
        detectado(conn, n)
    detectado(conn, 4, "completado", hace=timedelta(hours=30), publica_en=iso(AHORA - timedelta(hours=1)))
    assert not sin_completados(conn, AHORA)


def test_sin_completados_no_cuenta_saltados_simulados_recientes_ni_la_pagina(conn):
    detectado(conn, 1)
    detectado(conn, 2)
    detectado(conn, 3, "saltado")
    detectado(conn, 4, "simulado")
    detectado(conn, 5, hace=timedelta(minutes=10))  # aún puede estar en la cola
    detectado(conn, 6, hace=timedelta(hours=25))  # fuera de las 24 h
    with conn:
        conn.execute("INSERT INTO comentarios (id, post_id, texto, plataforma, recibido_en, estado, actualizado_en) "
                     "VALUES ('p_1', 'perfil:1', 'x', 'facebook', ?, 'fallido', ?)",
                     (iso(AHORA - timedelta(hours=2)), iso(AHORA)))
    assert not sin_completados(conn, AHORA)
    detectado(conn, 7)
    assert sin_completados(conn, AHORA)


def test_el_panel_del_perfil_ensena_la_alarma(conn, monkeypatch):
    from test_panel_perfil import CLAVE, entrar, latido_perfil, nuevo_cliente, perfil, poner_modo, vincular

    import panel.app
    from bot import alertas, textos
    from bot.perfil import computadora

    monkeypatch.setattr(alertas, "correo_configurado", lambda: True)
    monkeypatch.setattr(panel.app, "sin_trabajar", lambda conn, momento: False)
    textos.sembrar(conn)
    config.guardar(conn, "landing", "https://salvaje.example/info")
    config.guardar(conn, "perfil_modo_prueba", False)
    config.guardar(conn, "perfil_cuenta_id", CUENTA)
    vincular()
    ahora = datetime.now(UTC)
    with conn:
        conn.execute("INSERT INTO telemetria (clave, valor) VALUES (?, ?)",
                     (computadora.CLAVE, json.dumps({"recibido_en": iso(ahora), "cuenta": CUENTA})))
    poner_modo(conn, 2, "activo")
    latido_perfil(conn)
    (config.carpeta_datos() / ".env").write_text(
        (config.carpeta_datos() / ".env").read_text(encoding="utf-8") + f"PANEL_CONTRASENA={CLAVE}\n",
        encoding="utf-8")
    c = nuevo_cliente()
    assert entrar(c).status_code == 303
    html = perfil(c).get("/").text
    assert "Trabajando" in html and "24 h sin ninguna respuesta completa" not in html
    with conn:
        conn.execute("INSERT INTO publicaciones (id, primera_vez, plataforma) VALUES ('perfil:1', ?, ?)",
                     (iso(ahora), PLAT))
        for n in (1, 2, 3):
            conn.execute("INSERT INTO comentarios (id, post_id, user_id, texto, plataforma, recibido_en, estado, "
                         "actualizado_en) VALUES (?, 'perfil:1', ?, 'info', ?, ?, 'completado_alt', ?)",
                         (f"perfil:1_{n}", f"perfil:{n}", PLAT, iso(ahora - timedelta(hours=2)), iso(ahora)))
    html = perfil(c).get("/").text
    assert "24 h sin ninguna respuesta completa" in html and "Revisa el Registro" in html
    assert "Perfil: Sin respuestas completas" in perfil(c).get("/registro").text

