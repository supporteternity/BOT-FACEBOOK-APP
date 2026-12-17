"""Revisión adversaria de la fase P1 (commit e1ce122, canal «perfil»). D1–D3 son defectos que encontró y ya están
corregidos (estos tests evitan que vuelvan); el resto son ataques que el código aguanta."""

import random
import sqlite3
import threading
from datetime import timedelta

import pytest
from canal_falso import CanalFalso, meter_perfil, perfil_activo
from conftest import AHORA, meter_comentario

from bot import alertas, config, db, limpieza, procesar, ritmo, textos
from bot.canal import PAGINA, PERFIL, ParadaCanal
from bot.freno import Alerta, Freno
from bot.graph import ErrorRed, GraphError
from bot.ritmo import iso

LANDING = "https://salvaje.com/info"
LUEGO = AHORA + timedelta(minutes=31)


@pytest.fixture
def correos(monkeypatch):
    enviados = []
    monkeypatch.setattr(alertas, "_enviar",
                        lambda asunto, cuerpo, dest, adjunto=None: enviados.append(asunto) or True)
    return enviados


@pytest.fixture
def base(conn, correos):
    textos.sembrar(conn)
    config.guardar(conn, "landing", LANDING)
    config.guardar(conn, "modo_prueba", False)
    config.guardar(conn, "perfil_modo_prueba", False)
    config.guardar(conn, "emails_alerta", ["a@b.com"])
    perfil_activo(conn)
    return conn


def rng():
    return random.Random(1)


def fila(conn, cid):
    return conn.execute("SELECT * FROM comentarios WHERE id = ?", (cid,)).fetchone()


def uno(conn, canal, cid, ahora=AHORA):
    return procesar.procesar_comentario(conn, canal, cid, ahora, rng(), canal=PERFIL)


# ================================================================ DEFECTOS (corregidos)


# Defecto de la revisión independiente de P1 (corregido).
def test_d1_respuesta_incierta_sin_saber_no_se_repite(base):
    canal = CanalFalso()
    cid = meter_perfil(base, 1)
    canal.poner("responder_comentario", ErrorRed("tras_enviar", quiza_enviado=True), {"id": "r"})
    assert uno(base, canal, cid) == "dm_enviado"
    assert fila(base, cid)["motivo"] == "publica_incierta"
    canal.poner("pagina_ya_respondio", None)  # el agente no pudo saberlo (como dm_ya_enviado -> None)
    uno(base, canal, cid, LUEGO)
    assert len(canal.de("responder_comentario")) == 1, "segunda respuesta pública a ciegas"


# Defecto de la revisión independiente de P1 (corregido).
def test_d2_alerta_de_cola_de_la_pagina_no_cuenta_el_perfil(base, correos):
    config.guardar(base, "cola_alerta", 2)
    for n in range(5):
        meter_perfil(base, n, persona=str(n))
    assert alertas._datos_cola(base, AHORA)[0] == 0
    assert alertas.revisar_cola(base, AHORA) is False


# Defecto de la revisión independiente de P1 (corregido).
def test_d3_alerta_pendiente_del_perfil_se_reintenta(base, monkeypatch, correos):
    def falla(*a, **k):
        raise OSError("sin internet")

    monkeypatch.setattr(alertas, "_enviar", falla)
    e = GraphError("permisos raros", status=403, code=200)
    procesar._parar_por_meta(base, e, AHORA, "prueba", PERFIL)
    assert base.execute("SELECT modo FROM estado_bot WHERE id = 2").fetchone()[0] == "parado_revision"
    assert base.execute("SELECT modo FROM estado_bot WHERE id = 1").fetchone()[0] == "activo"
    assert base.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'alerta_pendiente'").fetchone()[0] == 1
    monkeypatch.setattr(alertas, "_enviar", lambda asunto, cuerpo, dest, adjunto=None: correos.append(asunto) or True)
    assert alertas.reintentar_pendientes(base, AHORA + timedelta(hours=2)) is True


# ================================================================ ataques que aguanta


def _v1(ruta, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(db, "MIGRACIONES", db.MIGRACIONES[:1])
        m.setattr(db, "VERSION_ESQUEMA", 1)
        m.setattr(db, "INDICES", db.INDICES_V1)
        c = db.conectar(ruta)
        db.migrar(c)
        with c:
            c.execute("INSERT INTO estado_bot (id, modo, ultimo_latido, mensaje, frenado_hasta) "
                      "VALUES (1, 'token_invalido', ?, NULL, NULL)", (iso(AHORA),))
            c.execute("INSERT INTO publicaciones (id, primera_vez) VALUES ('p1', ?)", (iso(AHORA),))
            for i in range(50):
                c.execute("INSERT INTO comentarios (id, post_id, user_id, recibido_en, actualizado_en, estado, motivo) "
                          "VALUES (?, 'p1', ?, ?, ?, ?, ?)",
                          (f"c{i}", None if i % 2 else f"u{i}", iso(AHORA), iso(AHORA),
                           "dm_enviado" if i % 3 == 0 else "pendiente", "dm_incierto" if i % 5 == 0 else None))
                c.execute("INSERT INTO acciones (tipo, resultado, hecho_en) VALUES ('dm', 'ok', ?)", (iso(AHORA),))
                c.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('meta_caida', NULL, ?)",
                          (iso(AHORA),))
        c.close()


def test_migracion_concurrente_web_y_trabajar(tmp_path, monkeypatch):
    ruta = tmp_path / "bot.db"
    _v1(ruta, monkeypatch)
    errores, barrera = [], threading.Barrier(4)

    def migrar():
        try:
            c = db.conectar(ruta)
            barrera.wait()
            db.migrar(c)
            c.close()
        except Exception as e:  # noqa: BLE001
            errores.append(e)

    hilos = [threading.Thread(target=migrar) for _ in range(4)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    assert not errores
    c = db.conectar(ruta)
    assert c.execute("PRAGMA user_version").fetchone()[0] == db.VERSION_ESQUEMA
    assert c.execute("SELECT COUNT(*) FROM comentarios").fetchone()[0] == 50
    assert c.execute("SELECT COUNT(DISTINCT plataforma) FROM acciones").fetchone()[0] == 1
    assert c.execute("SELECT COUNT(*) FROM eventos WHERE plataforma = 'facebook'").fetchone()[0] == 50
    assert dict(c.execute("SELECT id, modo FROM estado_bot").fetchall()[0]) == {"id": 1, "modo": "token_invalido"}
    assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert c.execute("PRAGMA foreign_key_check").fetchall() == []
    idx = {f[1] for f in c.execute("PRAGMA index_list(comentarios)")}
    assert {"un_dm_por_persona_y_post", "idx_comentarios_canal_cola"} <= idx
    c.close()


def test_preparar_sobre_v1_vieja_conserva_la_parada_de_la_pagina(tmp_path, monkeypatch):
    monkeypatch.setenv(config.VAR_CARPETA_DATOS, str(tmp_path / "datos"))
    (tmp_path / "datos").mkdir()
    _v1(tmp_path / "datos" / "bot.db", monkeypatch)
    c = db.preparar(sembrar=False)
    assert [tuple(f) for f in c.execute("SELECT id, modo FROM estado_bot ORDER BY id")] == \
        [(1, "token_invalido"), (2, "sin_computadora")]
    assert procesar.puede_trabajar(c, PAGINA) is False and procesar.puede_trabajar(c, PERFIL) is False
    c.close()


def test_indice_un_dm_no_cruza_canales_con_ids_prefijados(base):
    a = meter_comentario(base, "111222333_1_1", "Ana", user_id="777", post="111222333_1")
    b = meter_perfil(base, 1, persona="777")
    with base:
        base.execute("UPDATE comentarios SET estado = 'dm_enviado' WHERE id IN (?, ?)", (a, b))
    with pytest.raises(sqlite3.IntegrityError), base:
        meter_perfil(base, 2, persona="777")
        base.execute("UPDATE comentarios SET estado = 'completado' WHERE id = 'perfil:500_2'")


# §41: lo que no es True estricto no confirma el DM: respuesta de error en el comentario (antes, fallido sin nada).
@pytest.mark.parametrize("ya, estado, publica", [(True, "completado", 1), (False, "completado_error", 1),
                                                 (None, "completado_error", 1), (1, "completado_error", 1),
                                                 ("si", "completado_error", 1)])
def test_dm_ya_enviado_solo_true_estricto_confirma(base, ya, estado, publica):
    canal = CanalFalso().poner("enviar_dm_comentario", ErrorRed("timeout", quiza_enviado=True))
    cid = meter_perfil(base, 1)
    assert uno(base, canal, cid) == "reintentar"
    canal.poner("dm_ya_enviado", ya)
    assert uno(base, canal, cid, LUEGO) == estado
    assert len(canal.de("enviar_dm_comentario")) == 1
    assert len(canal.publicados) == publica
    if estado == "completado_error":
        assert fila(base, cid)["dm_en"] is None and fila(base, cid)["dm_texto_id"] is not None
        assert procesar.reintentar(base, cid, LUEGO) is False


def test_dm_incierto_nunca_se_reenvia_aunque_falle_seis_veces_la_comprobacion(base):
    canal = CanalFalso().poner("enviar_dm_comentario", ErrorRed("timeout", quiza_enviado=True))
    cid = meter_perfil(base, 1)
    uno(base, canal, cid)
    canal.poner("dm_ya_enviado", RuntimeError("raro"))
    t = LUEGO
    for _ in range(10):
        uno(base, canal, cid, t)
        t += timedelta(hours=1)
    assert len(canal.de("enviar_dm_comentario")) == 1
    c = fila(base, cid)
    assert c["estado"] == "completado_error" and c["dm_texto_id"] is not None  # §41
    # otro comentario de la misma persona en la misma publicación no recibe DM
    otro = meter_perfil(base, 2)
    canal2 = CanalFalso()
    assert uno(base, canal2, otro, t) == "saltado" and not canal2.de("enviar_dm_comentario")


def test_parada_antes_y_despues_corta_el_lote_sin_tocar_otro_comentario(base):
    a, b = meter_perfil(base, 1, persona="1"), meter_perfil(base, 2, persona="2")
    canal = CanalFalso().poner("enviar_dm_comentario", ParadaCanal("checkpoint", sin_enviar=False))
    with pytest.raises(ParadaCanal):
        procesar.procesar_lote(base, canal, AHORA, rng(), canal=PERFIL)
    assert fila(base, a)["motivo"] == "dm_incierto" and fila(base, b)["estado"] == "pendiente"
    assert len(canal.de("enviar_dm_comentario")) == 1
    # Al volver, el DM en el aire se comprueba, nunca se reenvía.
    canal2 = CanalFalso().poner("dm_ya_enviado", True)
    procesar.procesar_lote(base, canal2, LUEGO, rng(), canal=PERFIL)
    assert [x[0] for x in canal2.de("enviar_dm_comentario")] == [b]
    assert fila(base, a)["estado"] == "completado"


def test_pagina_ignora_filas_y_estado_del_perfil(base):
    meter_perfil(base, 1)
    g = CanalFalso(page_id="111222333")  # haría de Graph de la Página: no debe recibir ninguna llamada
    Freno(base, PERFIL).poner("parado_revision", AHORA, "x", "perfil_revision", "x")
    assert procesar.puede_trabajar(base, PAGINA) is True
    assert procesar.procesar_lote(base, g, AHORA, rng(), canal=PAGINA) == 0
    assert procesar.procesar_comentario(base, g, "perfil:500_1", AHORA, rng()) == "pendiente"
    assert base.execute("SELECT COUNT(*) FROM acciones").fetchone()[0] == 0 and not g.llamadas


def test_limpieza_no_borra_trabajos_vivos_ni_datos_del_otro_canal(base):
    viejo = iso(AHORA - timedelta(days=60))
    with base:
        for estado in ("pendiente", "entregado", "hecho", "cancelado", "caducado"):
            base.execute("INSERT INTO trabajos_perfil (tipo, datos, estado, creado_en) VALUES ('enviar_dm', '{}', ?, ?)",
                         (estado, viejo))
    meter_perfil(base, 1)
    limpieza.podar_base(base, AHORA)
    assert sorted(f[0] for f in base.execute("SELECT estado FROM trabajos_perfil")) == ["entregado", "pendiente"]
    assert base.execute("SELECT COUNT(*) FROM comentarios").fetchone()[0] == 1


def test_calentamiento_cuenta_desde_el_primer_dm_ok_del_perfil(base):
    def dm(hace, plataforma="facebook_perfil", resultado="ok"):
        with base:
            base.execute("INSERT INTO acciones (tipo, resultado, hecho_en, plataforma) VALUES ('dm', ?, ?, ?)",
                         (resultado, iso(AHORA - hace), plataforma))

    config.guardar(base, "perfil_tope_diario_dm", 500)
    dm(timedelta(days=30), plataforma="facebook")  # DM viejo de la Página: no calienta el perfil
    dm(timedelta(days=30), resultado="simulado")
    assert ritmo.tope_dm(base, AHORA, PERFIL) == 500  # §37: sin calentamiento
    dm(timedelta(days=8))
    assert ritmo.tope_dm(base, AHORA, PERFIL) == 500
    dm(timedelta(days=15))
    assert ritmo.tope_dm(base, AHORA, PERFIL) == 500
    assert ritmo.tope_dm(base, AHORA, PAGINA) == config.leer(base, "tope_diario_dm")


def test_leads_del_perfil_toman_su_plataforma_y_la_pagina_no_los_confirma(base, monkeypatch):
    monkeypatch.setattr(alertas, "_enviar", lambda *a, **k: True)
    with base:
        base.execute("INSERT INTO mensajes (user_id, de, texto, creado_en, plataforma, mid) VALUES "
                     "('perfil:9', 'persona', 'mi numero 8015551234', ?, 'facebook_perfil', 'perfil:m1')",
                     (iso(AHORA),))
    g = CanalFalso(page_id="111222333")
    procesar.procesar_mensajes(base, g, AHORA, canal=PAGINA)
    assert base.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 0
    canal = CanalFalso()
    procesar.procesar_mensajes(base, canal, AHORA, canal=PERFIL)
    lead = base.execute("SELECT * FROM leads").fetchone()
    assert lead["plataforma"] == "facebook_perfil"
    assert lead["confirmacion"] in ("enviada", "simulada")
    assert not g.llamadas


def test_alerta_de_freno_del_perfil_no_mezcla_reanudar_de_la_pagina(base):
    Freno(base, PERFIL).poner("parado_revision", AHORA, "x", "perfil_revision", "x")
    Freno(base, PAGINA).reanudar_manual(AHORA)
    assert base.execute("SELECT modo FROM estado_bot WHERE id = 2").fetchone()[0] == "parado_revision"
    assert {tuple(f) for f in base.execute("SELECT tipo, plataforma FROM eventos")} == \
        {("perfil_revision", "facebook_perfil"), ("reanudar", "facebook")}


def test_alerta_sin_telefono_del_perfil_no_rompe(base):
    assert alertas.enviar_alerta(base, Alerta("frenado", "x", "y"), AHORA) is True


# Auditoría del registro del cliente (7 dic): la alerta «Hay que volver a entrar» que no salió el 3 dic (sin correo
# configurado) se mandó el 6 dic, cuando la sesión ya estaba bien y el perfil se había parado por otra cosa.
def _sin_correo(monkeypatch):
    def falla(*a, **k):
        raise OSError("sin internet")

    monkeypatch.setattr(alertas, "_enviar", falla)


def _con_correo(monkeypatch, correos):
    monkeypatch.setattr(alertas, "_enviar", lambda asunto, cuerpo, dest, adjunto=None: correos.append(asunto) or True)


def test_alerta_pendiente_de_otra_parada_no_sale(base, monkeypatch, correos):
    from bot.perfil import freno as freno_perfil

    _sin_correo(monkeypatch)
    freno_perfil.aplicar(base, ParadaCanal("sesion_cerrada", True, "sin sesión"), AHORA)
    assert base.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'alerta_pendiente'").fetchone()[0] == 1
    # La sesión vuelve sola (reintento) y días después el perfil se para por otra cosa.
    freno_perfil.revisar(base, AHORA + timedelta(minutes=16))
    _con_correo(monkeypatch, correos)
    despues = AHORA + timedelta(days=3)
    freno_perfil.aplicar(base, ParadaCanal("desconocido", True, "Ventana desconocida en pantalla: «Messenger»"),
                         despues)
    correos.clear()
    alertas.reintentar_pendientes(base, despues + timedelta(minutes=1))
    assert not any("volver a entrar" in a for a in correos), correos


def test_alerta_pendiente_de_sesion_cerrada_se_reintenta(base, monkeypatch, correos):
    from bot.perfil import freno as freno_perfil

    _sin_correo(monkeypatch)
    freno_perfil.aplicar(base, ParadaCanal("sesion_cerrada", True, "sin sesión"), AHORA)
    _con_correo(monkeypatch, correos)
    luego = AHORA + alertas.ESPERA_TRAS_FALLO + timedelta(minutes=1)
    assert alertas.reintentar_pendientes(base, luego) is True
    assert any("volver a entrar" in a for a in correos)
