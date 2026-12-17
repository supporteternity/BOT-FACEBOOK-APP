"""Separación de canales (DISENO-PERFIL.md §2.3 y §7.2): la cola, los topes, el cortacircuitos, el desborde, el freno
y los mensajes de un canal no ven los del otro. El `trabajar` de la Página nunca toca filas `facebook_perfil`, y el
perfil nunca toca filas de la Página."""

import random
from datetime import timedelta

import pytest
from canal_falso import CanalFalso, meter_perfil, perfil_activo
from conftest import AHORA, PAGINA, meter_comentario
from graph_falso import GraphFalso

from bot import alertas, config, procesar, ritmo, textos, trabajador
from bot.canal import CLAVES_DE_CANAL, PERFIL, ajustes, clave, de_plataforma
from bot.canal import PAGINA as CANAL_PAGINA
from bot.freno import Freno
from bot.graph import ErrorRed, GraphError
from bot.ritmo import iso

LANDING = "https://salvaje.com/info"


@pytest.fixture
def base(conn, monkeypatch):
    monkeypatch.setattr(alertas, "_enviar", lambda asunto, cuerpo, dest, adjunto=None: True)
    textos.sembrar(conn)
    config.guardar(conn, "landing", LANDING)
    config.guardar(conn, "modo_prueba", False)
    config.guardar(conn, "perfil_modo_prueba", False)
    perfil_activo(conn)
    return conn


def rng():
    return random.Random(1)


def fila(conn, cid):
    return conn.execute("SELECT * FROM comentarios WHERE id = ?", (cid,)).fetchone()


def modos(conn):
    return [f[0] for f in conn.execute("SELECT modo FROM estado_bot ORDER BY id")]


def _acciones(conn, n, tipo="dm", resultado="ok", plataforma="facebook", hace=timedelta(hours=1)):
    with conn:
        conn.executemany("INSERT INTO acciones (tipo, comentario_id, resultado, hecho_en, plataforma) "
                         "VALUES (?, ?, ?, ?, ?)",
                         [(tipo, f"x{i}", resultado, iso(AHORA - hace - timedelta(seconds=i)), plataforma)
                          for i in range(n)])


# ---------------------------------------------------------------- el descriptor


def test_descriptor_de_los_dos_canales():
    assert (CANAL_PAGINA.plataforma, CANAL_PAGINA.fila_estado, CANAL_PAGINA.prefijo_config) == ("facebook", 1, "")
    assert (PERFIL.plataforma, PERFIL.fila_estado, PERFIL.prefijo_config) == ("facebook_perfil", 2, "perfil_")
    assert CANAL_PAGINA.reintento_dm_seguro and not PERFIL.reintento_dm_seguro
    assert CANAL_PAGINA.desborde_por_freno and PERFIL.desborde_por_freno  # respuesta del dueño (pregunta 4)
    assert de_plataforma("facebook") is CANAL_PAGINA and de_plataforma("facebook_perfil") is PERFIL
    assert clave(PERFIL, "tope_diario_dm") == "perfil_tope_diario_dm" and clave(PERFIL, "landing") == "landing"
    assert clave(CANAL_PAGINA, "tope_diario_dm") == "tope_diario_dm"
    for c in CLAVES_DE_CANAL:
        assert clave(PERFIL, c) in config.DEFAULTS
    cfg = ajustes(dict(config.DEFAULTS, me_gusta=True), PERFIL)
    assert cfg["tope_diario_dm"] == 1000 and cfg["me_gusta"] is False and cfg["responder_respuestas"] is False
    assert ajustes(dict(config.DEFAULTS), CANAL_PAGINA)["tope_diario_dm"] == 1000
    with pytest.raises(ValueError):
        de_plataforma("instagram")


# ---------------------------------------------------------------- la cola


def test_el_lote_de_la_pagina_ignora_los_comentarios_del_perfil(base):
    falso = GraphFalso()
    perfil = meter_perfil(base, 1)  # llegó antes
    pagina = meter_comentario(base, "c1", "Luis", hace_min=5)
    assert procesar.procesar_lote(base, falso.graph(), AHORA, rng()) == 1
    assert fila(base, pagina)["estado"] == "completado"
    p = fila(base, perfil)
    assert p["estado"] == "pendiente" and p["intentos"] == 0 and p["actualizado_en"] == p["recibido_en"]
    assert {ll["cuerpo"].get("recipient", {}).get("comment_id") for ll in falso.de("dm")} == {pagina}


def test_el_lote_del_perfil_ignora_los_comentarios_de_la_pagina(base):
    canal = CanalFalso()
    pagina = meter_comentario(base, "c1", "Luis", hace_min=20)  # llegó antes
    perfil = meter_perfil(base, 1)
    assert procesar.procesar_lote(base, canal, AHORA, rng(), canal=PERFIL) == 1
    assert fila(base, perfil)["estado"] == "completado"
    assert fila(base, pagina)["estado"] == "pendiente" and fila(base, pagina)["intentos"] == 0
    assert [a[0] for a in canal.de("enviar_dm_comentario")] == [perfil]


def test_procesar_comentario_no_toca_una_fila_del_otro_canal(base):
    falso, canal = GraphFalso(), CanalFalso()
    perfil = meter_perfil(base, 1)
    pagina = meter_comentario(base, "c1", "Luis")
    assert procesar.procesar_comentario(base, falso.graph(), perfil, AHORA, rng()) == "pendiente"
    assert procesar.procesar_comentario(base, canal, pagina, AHORA, rng(), canal=PERFIL) == "pendiente"
    assert not falso.llamadas and not canal.llamadas
    assert fila(base, perfil)["intentos"] == 0 and fila(base, pagina)["intentos"] == 0


def test_el_trabajador_de_la_pagina_no_toca_nada_del_perfil(base, monkeypatch):
    from bot import leads

    monkeypatch.setattr(leads, "enviar", lambda *a, **k: None)
    falso = GraphFalso()
    perfil = meter_perfil(base, 1)
    with base:
        base.execute("INSERT INTO mensajes (user_id, de, texto, creado_en, plataforma, mid) VALUES "
                     "('perfil:777', 'persona', 'mi número 801 555 1234', ?, 'facebook_perfil', 'perfil:f1')",
                     (iso(AHORA),))
        base.execute("UPDATE estado_bot SET ultimo_latido = 'antes' WHERE id = 2")
    t = trabajador.Trabajador(base, graph_factory=falso.graph)
    t.vuelta(AHORA)
    t.vuelta(AHORA + timedelta(minutes=2))
    assert fila(base, perfil)["estado"] == "pendiente" and fila(base, perfil)["intentos"] == 0
    assert base.execute("SELECT procesado FROM mensajes").fetchone()[0] == 0
    assert base.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 0
    assert base.execute("SELECT ultimo_latido FROM estado_bot WHERE id = 2").fetchone()[0] == "antes"
    assert not falso.llamadas
    assert modos(base) == ["activo", "activo"]


def test_el_lote_del_perfil_no_procesa_mensajes_de_la_pagina(base, monkeypatch):
    from bot import leads

    monkeypatch.setattr(leads, "enviar", lambda *a, **k: None)
    with base:
        base.execute("INSERT INTO mensajes (user_id, de, texto, creado_en, mid) VALUES "
                     "('psid-luis', 'persona', 'mi número 801 555 1234', ?, 'm1')", (iso(AHORA),))
    canal = CanalFalso()
    assert procesar.procesar_mensajes(base, canal, AHORA, canal=PERFIL) == 0
    assert base.execute("SELECT procesado FROM mensajes").fetchone()[0] == 0
    # Y la Página sí lo procesa, con su lead de la Página.
    procesar.procesar_mensajes(base, GraphFalso().graph(), AHORA)
    assert base.execute("SELECT plataforma FROM leads").fetchone()[0] == "facebook"
    assert not canal.llamadas


def test_confirmaciones_e_info_pendientes_no_cruzan_de_canal(base):
    with base:
        base.execute("INSERT INTO contactos (user_id, usuario, resultado) VALUES ('psid-luis', 'Luis', "
                     "'info_pendiente')")
        base.execute("INSERT INTO contactos (user_id, usuario, resultado, plataforma) VALUES ('perfil:9', 'Eva', "
                     "'info_enviando', 'facebook_perfil')")
        base.execute("INSERT INTO mensajes (user_id, de, texto, creado_en, mid) VALUES ('psid-luis', 'persona', "
                     "'info', ?, 'm1')", (iso(AHORA),))
        base.execute("INSERT INTO leads (user_id, usuario, telefono, creado_en, mensaje_en, confirmacion) VALUES "
                     "('psid-luis', 'Luis', '600111222', ?, ?, 'pendiente')", (iso(AHORA), iso(AHORA)))
    canal = CanalFalso()
    assert procesar.confirmar_pendientes(base, canal, AHORA, canal=PERFIL) == 0
    assert procesar.enviar_info_pendientes(base, canal, AHORA, canal=PERFIL) == 0
    assert not canal.llamadas
    # Una información del perfil colgada no la cierra la Página.
    assert procesar.confirmaciones_colgadas(base, AHORA + timedelta(hours=1)) == 0
    assert procesar.confirmaciones_colgadas(base, AHORA + timedelta(hours=1), canal=PERFIL) == 1


# ---------------------------------------------------------------- topes


def test_el_tope_de_cada_canal_cuenta_solo_sus_dms(base):
    config.guardar(base, "tope_diario_dm", 3)
    _acciones(base, 3, plataforma="facebook")
    assert not ritmo.cupo_dm(base, AHORA).ok
    assert ritmo.cupo_dm(base, AHORA, PERFIL).ok
    assert ritmo.dm_24h(base, AHORA) == 3 and ritmo.dm_24h(base, AHORA, PERFIL) == 0
    config.guardar(base, "perfil_tope_diario_dm", 100)  # §37: sin calentamiento, vale el tope elegido
    _acciones(base, 100, plataforma="facebook_perfil")
    assert not ritmo.cupo_dm(base, AHORA, PERFIL).ok
    config.guardar(base, "tope_diario_dm", 4)
    assert ritmo.cupo_dm(base, AHORA).ok  # los 100 del perfil no cuentan para la Página
    assert len(ritmo.dm_ultimas_24h(base, AHORA)) == 3
    assert len(ritmo.dm_ultimas_24h(base, AHORA, PERFIL)) == 100


def test_con_el_tope_de_la_pagina_lleno_el_perfil_sigue_con_dms(base):
    config.guardar(base, "tope_diario_dm", 1)
    _acciones(base, 1, plataforma="facebook")
    pagina = meter_comentario(base, "c1", "Luis")
    perfil = meter_perfil(base, 1)
    canal = CanalFalso()
    procesar.procesar_lote(base, GraphFalso().graph(), AHORA, rng())
    procesar.procesar_lote(base, canal, AHORA, rng(), canal=PERFIL)
    assert fila(base, pagina)["estado"] == "completado_desborde"
    assert fila(base, perfil)["estado"] == "completado" and canal.de("enviar_dm_comentario")


# ---------------------------------------------------------------- cortacircuitos


def test_el_cortacircuitos_de_un_canal_no_para_al_otro(base):
    _acciones(base, 5, resultado="temporal", plataforma="facebook_perfil", hace=timedelta(minutes=1))
    assert procesar.revisar_cortacircuitos(base, AHORA) is False  # la Página no ve los errores del perfil
    assert procesar.circuito_abierto(base, AHORA) is None
    # CONTRATOS §12.5: el perfil tampoco pausa; solo apunta su aviso (en su plataforma).
    assert procesar.revisar_cortacircuitos(base, AHORA, PERFIL) is False
    assert procesar.circuito_abierto(base, AHORA, PERFIL) is None
    assert procesar.circuito_abierto(base, AHORA) is None
    ev = base.execute("SELECT tipo, plataforma FROM eventos WHERE tipo LIKE '%caida'").fetchall()
    assert [tuple(e) for e in ev] == [("perfil_caida", "facebook_perfil")]
    # La Página sigue trabajando.
    pagina = meter_comentario(base, "c1", "Luis")
    assert procesar.procesar_lote(base, GraphFalso().graph(), AHORA, rng()) == 1
    assert fila(base, pagina)["estado"] == "completado"


def test_meta_caida_no_para_al_perfil(base):
    _acciones(base, 5, resultado="temporal", plataforma="facebook", hace=timedelta(minutes=1))
    # La Página ya no pausa (CONTRATOS §12): solo apunta el aviso. El perfil no se entera.
    assert procesar.revisar_cortacircuitos(base, AHORA) is False
    assert base.execute("SELECT plataforma FROM eventos WHERE tipo = 'meta_caida'").fetchone()[0] == "facebook"
    assert procesar.circuito_abierto(base, AHORA, PERFIL) is None
    perfil = meter_perfil(base, 1)
    assert procesar.procesar_lote(base, CanalFalso(), AHORA, rng(), canal=PERFIL) == 1
    assert fila(base, perfil)["estado"] == "completado"


def test_errores_del_perfil_cuentan_en_su_cortacircuitos(base):
    canal = CanalFalso().poner("enviar_dm_comentario", ErrorRed("sin computadora", quiza_enviado=False))
    for i in range(5):
        meter_perfil(base, i, persona=str(800 + i))
    procesar.procesar_lote(base, canal, AHORA, rng(), canal=PERFIL)
    # §12.5: sin pausa; el aviso de caída queda en el perfil y nunca en la Página.
    assert base.execute("SELECT plataforma FROM eventos WHERE tipo LIKE '%caida'").fetchall()[0][0] == "facebook_perfil"
    assert procesar.circuito_abierto(base, AHORA) is None
    assert {f[0] for f in base.execute("SELECT plataforma FROM acciones")} == {"facebook_perfil"}


# ---------------------------------------------------------------- modo, pausa y desborde


def test_pausa_y_apagado_son_de_cada_canal(base):
    assert procesar.puede_trabajar(base) and procesar.puede_trabajar(base, PERFIL)
    config.guardar(base, "perfil_apagado", True)
    assert procesar.puede_trabajar(base) and not procesar.puede_trabajar(base, PERFIL)
    config.guardar(base, "perfil_apagado", False)
    config.guardar(base, "orden_pausa", True)
    assert not procesar.puede_trabajar(base) and procesar.puede_trabajar(base, PERFIL)
    config.guardar(base, "orden_pausa", False)
    with base:
        base.execute("UPDATE estado_bot SET modo = 'sin_computadora' WHERE id = 2")
    assert procesar.puede_trabajar(base) and not procesar.puede_trabajar(base, PERFIL)


def test_el_desborde_de_cada_canal_mira_su_propio_modo(base):
    Freno(base).poner("limite_meta", AHORA, "Meta pidió esperar", "meta_limite", "comentario x",
                      AHORA + timedelta(hours=1))
    assert procesar.desborde_por_modo(base, AHORA) == "limite"
    assert procesar.desborde_por_modo(base, AHORA, PERFIL) is None  # el perfil está activo: no hay desborde por modo
    Freno(base).reanudar_manual(AHORA)
    Freno(base, PERFIL).poner("frenado", AHORA, "Facebook pidió esperar", "perfil_frenado", "aviso",
                              AHORA + timedelta(hours=24))
    assert procesar.desborde_por_modo(base, AHORA) is None
    assert procesar.desborde_por_modo(base, AHORA, PERFIL) == "limite"
    config.guardar(base, "perfil_desborde", False)
    assert procesar.desborde_por_modo(base, AHORA, PERFIL) is None
    assert modos(base) == ["activo", "frenado"]


def test_el_hueco_del_desborde_es_de_cada_canal(base):
    _acciones(base, 1, tipo="respuesta_desborde", plataforma="facebook_perfil", hace=timedelta(seconds=1))
    config.guardar(base, "tope_diario_dm", 1)
    _acciones(base, 1, plataforma="facebook")
    pagina = meter_comentario(base, "c1", "Luis")
    procesar.procesar_lote(base, GraphFalso().graph(), AHORA, rng())
    assert fila(base, pagina)["estado"] == "completado_desborde"  # el desborde del perfil hace 1 s no cuenta


# ---------------------------------------------------------------- freno


def test_el_freno_de_cada_canal_solo_toca_su_fila(base):
    Freno(base, PERFIL).poner("parado_revision", AHORA, "Necesita a una persona", "perfil_revision", "captcha")
    assert modos(base) == ["activo", "parado_revision"]
    assert Freno(base).estado(AHORA).modo == "activo"
    assert Freno(base, PERFIL).estado(AHORA).modo == "parado_revision"
    assert base.execute("SELECT plataforma FROM eventos WHERE tipo = 'perfil_revision'").fetchone()[0] == \
        "facebook_perfil"
    Freno(base).reanudar_manual(AHORA)
    assert modos(base) == ["activo", "parado_revision"]
    Freno(base, PERFIL).reanudar_manual(AHORA)
    assert modos(base) == ["activo", "activo"]


def test_un_error_de_permisos_en_el_perfil_nunca_para_la_pagina(base):
    """No debería pasar (el perfil solo lanza ErrorPerfil, ErrorRed o ParadaCanal), pero si pasa, se para el perfil y
    la Página sigue."""
    perfil = meter_perfil(base, 1)
    canal = CanalFalso().poner("enviar_dm_comentario", GraphError("sin permiso", 400, 200))
    procesar.procesar_lote(base, canal, AHORA, rng(), canal=PERFIL)
    assert fila(base, perfil)["estado"] == "reintentar"  # §12.5: vuelve a la cola, no fallido
    assert modos(base) == ["activo", "parado_revision"]
    canal2 = CanalFalso().poner("enviar_dm_comentario", GraphError("espera", 400, 368))
    otro = meter_perfil(base, 2, persona="888")
    Freno(base, PERFIL).reanudar_manual(AHORA)
    procesar.procesar_lote(base, canal2, AHORA, rng(), canal=PERFIL)
    # El primero sigue en la cola (§12.5) y va delante: él recibe el límite; el otro espera.
    assert fila(base, perfil)["estado"] == "reintentar" and fila(base, otro)["estado"] == "pendiente"
    assert modos(base) == ["activo", "frenado"]
    assert base.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'meta_limite'").fetchone()[0] == 0
    assert base.execute("SELECT plataforma FROM eventos WHERE tipo = 'perfil_frenado'").fetchone()[0] == \
        "facebook_perfil"


# ---------------------------------------------------------------- textos y limpieza


def test_utm_del_perfil(base):
    assert "utm_content=perfil-500" in textos.landing_con_utm(LANDING, {}, "perfil:500", "dm")
    assert f"utm_content={PAGINA}_1" in textos.landing_con_utm(LANDING, {}, f"{PAGINA}_1", "dm")


def test_la_poda_borra_trabajos_terminados_de_mas_de_30_dias(base):
    from bot import limpieza

    viejo, nuevo = iso(AHORA - timedelta(days=31)), iso(AHORA - timedelta(days=29))
    with base:
        for estado, fecha in (("hecho", viejo), ("cancelado", viejo), ("caducado", viejo), ("pendiente", viejo),
                              ("entregado", viejo), ("hecho", nuevo)):
            base.execute("INSERT INTO trabajos_perfil (tipo, datos, estado, creado_en, terminado_en) "
                         "VALUES ('enviar_dm', '{}', ?, ?, ?)",
                         (estado, fecha, fecha if estado in ("hecho", "cancelado", "caducado") else None))
    borrados = limpieza.podar_base(base, AHORA)
    assert borrados["trabajos_perfil"] == 3
    assert sorted(f[0] for f in base.execute("SELECT estado FROM trabajos_perfil")) == [
        "entregado", "hecho", "pendiente"]
