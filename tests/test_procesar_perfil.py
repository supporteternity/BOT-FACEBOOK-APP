"""La máquina de estados de `procesar` con el canal «perfil» (DISENO-PERFIL.md §2.2, §3.3, §3.4 y §5.4) y el
`CanalFalso`. Lo que no puede fallar: I1 (nunca dos DMs a la misma persona en la misma publicación) e I2 (nunca
«revisa tus mensajes» sin DM confirmado). Lo incierto nunca se repite a ciegas: en el perfil un DM en el aire nunca
se reenvía, se comprueba con `dm_ya_enviado`."""

import random
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from canal_falso import CanalFalso, meter_perfil, perfil_activo
from conftest import AHORA

from bot import alertas, config, procesar, textos
from bot.canal import PERFIL, ErrorPerfil, ParadaCanal
from bot.graph import ErrorRed, GraphError
from bot.ritmo import iso

LANDING = "https://salvaje.com/info"


@pytest.fixture
def base(conn, monkeypatch):
    monkeypatch.setattr(alertas, "_enviar", lambda asunto, cuerpo, dest, adjunto=None: True)
    textos.sembrar(conn)
    config.guardar(conn, "landing", LANDING)
    config.guardar(conn, "perfil_modo_prueba", False)
    perfil_activo(conn)
    return conn


@pytest.fixture
def canal():
    return CanalFalso()


def rng():
    return random.Random(1)


def fila(conn, cid):
    return conn.execute("SELECT * FROM comentarios WHERE id = ?", (cid,)).fetchone()


def uno(conn, canal, cid, ahora=AHORA):
    return procesar.procesar_comentario(conn, canal, cid, ahora, rng(), canal=PERFIL)


def lote(conn, canal, ahora=AHORA, **kw):
    return procesar.procesar_lote(conn, canal, ahora, rng(), canal=PERFIL, **kw)


LUEGO = AHORA + timedelta(minutes=31)  # pasada la espera del primer reintento


def de_fabrica(tipo, nombre="Ana"):
    return [textos.rellenar(t, nombre, None) if "{landing}" not in t else None for t in textos.TEXTOS_DE_FABRICA[tipo]]


# ---------------------------------------------------------------- camino feliz


def test_dm_confirmado_y_respuesta_publica(base, canal):
    cid = meter_perfil(base, 1)
    assert uno(base, canal, cid) == "completado"
    assert [m for m, _ in canal.llamadas] == ["comentario_en_publicacion", "enviar_dm_comentario",
                                              "responder_comentario"]  # §44.5 b: antes del DM, ¿está?
    texto = canal.enviados[0][1]
    url = next(t for t in texto.split() if t.startswith("https://"))
    q = parse_qs(urlsplit(url).query)
    assert q["utm_content"] == ["perfil-500"] and q["utm_source"] == ["facebook"] and q["utm_medium"] == ["dm"]
    assert canal.publicados[0][1] in de_fabrica("respuesta")
    c = fila(base, cid)
    assert c["dm_en"] and c["publica_en"] and c["motivo"] is None
    assert {f[0] for f in base.execute("SELECT plataforma FROM acciones")} == {"facebook_perfil"}
    k = base.execute("SELECT * FROM contactos WHERE user_id = 'perfil:777'").fetchone()
    assert k["plataforma"] == "facebook_perfil" and k["resultado"] == "dm"


def test_en_el_perfil_nunca_hay_me_gusta_ni_respuestas_a_respuestas(base, canal):
    config.guardar(base, "me_gusta", True)
    config.guardar(base, "responder_respuestas", True)
    cid = meter_perfil(base, 1)
    respuesta = meter_perfil(base, 2, persona="888", es_respuesta=1)
    assert uno(base, canal, cid) == "completado"
    assert uno(base, canal, respuesta) == "saltado"
    assert fila(base, respuesta)["motivo"] == "respuesta_a_comentario"
    assert not canal.de("me_gusta")


def test_comentario_de_la_propia_cuenta_se_salta(base, canal):
    cid = meter_perfil(base, 1, persona="100200300")  # la cuenta del perfil (page_id = perfil:100200300)
    assert uno(base, canal, cid) == "saltado" and fila(base, cid)["motivo"] == "propio"
    assert not canal.llamadas


def test_un_dm_por_persona_y_publicacion(base, canal):
    c1, c2 = meter_perfil(base, 1), meter_perfil(base, 2)
    assert uno(base, canal, c1) == "completado"
    assert uno(base, canal, c2) == "saltado" and fila(base, c2)["motivo"] == "ya_atendido"
    assert len(canal.de("enviar_dm_comentario")) == 1


def test_publicacion_desactivada_se_salta(base, canal):
    cid = meter_perfil(base, 1, post="perfil:600", activa=0)
    assert uno(base, canal, cid) == "saltado" and fila(base, cid)["motivo"] == "publicacion_inactiva"
    assert not canal.llamadas


# ---------------------------------------------------------------- §3.3: puntos de duda del DM


def test_trabajo_vencido_sin_entregar_se_reintenta_normal(base, canal):
    """El trabajo vence sin entregarse: seguro que no se hizo → se quita la marca y se reintenta con un DM normal."""
    cid = meter_perfil(base, 1)
    canal.poner("enviar_dm_comentario", ErrorRed("no_empezado", quiza_enviado=False),
                {"recipient_id": "perfil:777", "message_id": "f1"})
    assert uno(base, canal, cid) == "reintentar"
    c = fila(base, cid)
    assert c["motivo"] is None and c["intentos"] == 1
    assert uno(base, canal, cid, LUEGO) == "completado"
    assert len(canal.de("enviar_dm_comentario")) == 2
    assert not canal.de("dm_ya_enviado")


@pytest.mark.parametrize("error", ["caducado", "tras_enviar"])
def test_dm_en_el_aire_que_no_esta_en_el_chat_va_por_la_respuesta_de_error(base, canal, error):
    """El agente muere tras empezar, o pulsó Intro y no vio el mensaje: `dm_incierto`. La siguiente vez NO se reenvía:
    se mira en el chat; si no está → CONTRATOS §41: `respuesta_error` en su comentario (`completado_error`), nunca
    un segundo DM. Antes quedaba fallido sin nada público."""
    cid = meter_perfil(base, 1)
    canal.poner("enviar_dm_comentario", ErrorRed(error, quiza_enviado=True))
    assert uno(base, canal, cid) == "reintentar"
    assert fila(base, cid)["motivo"] == "dm_incierto"
    assert uno(base, canal, cid, LUEGO) == "completado_error"
    c = fila(base, cid)
    assert c["dm_en"] is None and c["dm_texto_id"] is not None
    assert len(canal.de("enviar_dm_comentario")) == 1
    assert canal.de("dm_ya_enviado") == [(cid,)]
    assert [p[1] for p in canal.publicados] and canal.publicados[0][1] in de_fabrica("respuesta_error")
    # I1: la persona cuenta como atendida en esa publicación: otro comentario suyo no recibe DM.
    otro = meter_perfil(base, 2, recibido_en=iso(AHORA))
    assert uno(base, canal, otro, LUEGO) == "saltado" and fila(base, otro)["motivo"] == "ya_atendido"
    assert len(canal.de("enviar_dm_comentario")) == 1


def test_dm_en_el_aire_que_si_esta_en_el_chat_se_da_por_enviado(base, canal):
    """Se ve el mensaje pero el resultado no llegó al VPS: `dm_ya_enviado` lo encuentra → dm_enviado → «revisa tus
    mensajes» (I2 se cumple: el DM está confirmado). Nunca un segundo DM."""
    cid = meter_perfil(base, 1)
    canal.poner("enviar_dm_comentario", ErrorRed("caducado", quiza_enviado=True))
    canal.poner("dm_ya_enviado", True)
    uno(base, canal, cid)
    assert uno(base, canal, cid, LUEGO) == "completado"
    c = fila(base, cid)
    assert c["dm_en"] and c["motivo"] is None
    assert len(canal.de("enviar_dm_comentario")) == 1
    assert canal.publicados[0][1] in de_fabrica("respuesta")
    assert base.execute("SELECT COUNT(*) FROM acciones WHERE tipo = 'dm' AND resultado = 'ok'").fetchone()[0] == 1


def test_dm_ya_enviado_sin_saberlo_va_por_la_respuesta_de_error(base, canal):
    cid = meter_perfil(base, 1, estado="reintentar", motivo="dm_incierto")
    canal.poner("dm_ya_enviado", None)
    assert uno(base, canal, cid) == "completado_error"  # §41
    assert fila(base, cid)["dm_texto_id"] is not None
    assert not canal.de("enviar_dm_comentario") and len(canal.publicados) == 1


def test_si_la_comprobacion_falla_se_reintenta_la_comprobacion_nunca_el_envio(base, canal):
    cid = meter_perfil(base, 1, estado="reintentar", motivo="dm_incierto")
    canal.poner("dm_ya_enviado", ErrorRed("sin computadora", quiza_enviado=False), True)
    assert uno(base, canal, cid) == "reintentar"
    assert fila(base, cid)["motivo"] == "dm_incierto"
    assert uno(base, canal, cid, LUEGO) == "completado"
    assert not canal.de("enviar_dm_comentario")
    assert len(canal.de("dm_ya_enviado")) == 2


def test_comprobacion_que_nunca_responde_acaba_en_respuesta_de_error(base, canal):
    """§41: tras 3 comprobaciones fallidas, respuesta de error en su comentario; el DM nunca se repite."""
    cid = meter_perfil(base, 1, estado="reintentar", motivo="dm_incierto")
    canal.poner("dm_ya_enviado", ErrorRed("sin computadora", quiza_enviado=False))
    momento = AHORA
    for _ in range(10):
        if uno(base, canal, cid, momento) in procesar.FINALES:
            break
        momento += timedelta(minutes=31)
    c = fila(base, cid)
    assert c["estado"] == "completado_error" and c["dm_texto_id"] is not None
    assert not canal.de("enviar_dm_comentario") and len(canal.publicados) == 1


def test_modo_de_prueba_con_un_dm_en_el_aire_no_lo_simula(base, canal):
    config.guardar(base, "perfil_modo_prueba", True)
    cid = meter_perfil(base, 1, estado="reintentar", motivo="dm_incierto")
    assert uno(base, canal, cid) == "fallido"
    assert fila(base, cid)["motivo"] == "dm_incierto" and not canal.llamadas


@pytest.mark.parametrize("codigo", ["perfil/cerrado", "perfil/chat_sin_confirmar"])
def test_chat_cerrado_o_sin_confirmar_va_a_la_alternativa(base, canal, codigo):
    cid = meter_perfil(base, 1)
    canal.poner("enviar_dm_comentario", ErrorPerfil("destinatario_restringido", codigo, "no se puede escribir"))
    assert uno(base, canal, cid) == "completado_alt"
    c = fila(base, cid)
    assert c["codigo_error"] == codigo and c["dm_en"] is None
    assert canal.publicados[0][1] in de_fabrica("respuesta_alt")
    assert len(canal.de("enviar_dm_comentario")) == 1


def test_publicacion_no_disponible_en_el_dm_va_a_la_alternativa(base, canal):
    cid = meter_perfil(base, 1)
    canal.poner("enviar_dm_comentario", ErrorPerfil("no_respondible", "perfil/no_disponible"))
    canal.poner("responder_comentario", ErrorPerfil("no_respondible", "perfil/no_disponible"))
    assert uno(base, canal, cid) == "fallido"  # tampoco se puede responder en público: sin DM, fallido
    assert fila(base, cid)["motivo"] == "pendiente_alt"


def test_error_perfil_solo_admite_dos_clases():
    with pytest.raises(ValueError):
        ErrorPerfil("permisos", "perfil/x")
    e = ErrorPerfil("destinatario_restringido", "perfil/cerrado", "cerrado")
    assert isinstance(e, GraphError) and e.destinatario_restringido and not e.permisos and not e.temporal
    assert e.codigo == "perfil/cerrado" and "perfil/cerrado" in e.detalle


# ---------------------------------------------------------------- ParadaCanal


def test_parada_tras_pulsar_intro_corta_el_lote_y_deja_la_marca(base, canal):
    c1 = meter_perfil(base, 1)
    c2 = meter_perfil(base, 2, persona="888", recibido_en=iso(AHORA - timedelta(minutes=5)))
    canal.poner("enviar_dm_comentario", ParadaCanal("demasiado_rapido", sin_enviar=False, detalle="vas rápido"))
    with pytest.raises(ParadaCanal):
        lote(base, canal)
    assert fila(base, c1)["motivo"] == "dm_incierto" and fila(base, c1)["estado"] == "reintentar"
    assert fila(base, c2)["estado"] == "pendiente" and fila(base, c2)["intentos"] == 0
    assert [m for m, _ in canal.llamadas] == ["comentario_en_publicacion", "enviar_dm_comentario"]
    assert base.execute("SELECT resultado FROM acciones").fetchone()[0] == "parada"
    # Al reanudar: se comprueba, nunca se reenvía.
    canal.poner("enviar_dm_comentario", {"recipient_id": "perfil:888", "message_id": "f"})
    canal.poner("dm_ya_enviado", True)
    lote(base, canal, LUEGO)
    assert fila(base, c1)["estado"] == "completado" and fila(base, c2)["estado"] == "completado"
    assert [a[0] for a in canal.de("enviar_dm_comentario")] == [c1, c2]


def test_parada_antes_de_enviar_quita_la_marca(base, canal):
    c1 = meter_perfil(base, 1)
    canal.poner("enviar_dm_comentario", ParadaCanal("captcha", sin_enviar=True))
    with pytest.raises(ParadaCanal):
        lote(base, canal)
    c = fila(base, c1)
    assert c["estado"] == "reintentar" and c["motivo"] is None


def test_parada_al_comprobar_el_dm_deja_la_marca(base, canal):
    cid = meter_perfil(base, 1, estado="reintentar", motivo="dm_incierto")
    canal.poner("dm_ya_enviado", ParadaCanal("sesion_cerrada", sin_enviar=True))
    with pytest.raises(ParadaCanal):
        lote(base, canal)
    assert fila(base, cid)["motivo"] == "dm_incierto"
    assert not canal.de("enviar_dm_comentario")


def test_parada_en_la_respuesta_publica_deja_la_marca(base, canal):
    cid = meter_perfil(base, 1)
    canal.poner("responder_comentario", ParadaCanal("demasiado_rapido", sin_enviar=False))
    with pytest.raises(ParadaCanal):
        lote(base, canal)
    c = fila(base, cid)
    assert c["estado"] == "dm_enviado" and c["motivo"] == "publica_incierta"
    # Después: primero se mira si ya está publicada.
    canal.poner("pagina_ya_respondio", True)
    lote(base, canal, LUEGO)
    assert fila(base, cid)["estado"] == "completado"
    assert len(canal.de("responder_comentario")) == 1


# ---------------------------------------------------------------- §3.4: la respuesta pública


def test_comentario_borrado_tras_el_dm_completa_con_motivo(base, canal):
    cid = meter_perfil(base, 1)
    canal.poner("responder_comentario", ErrorPerfil("no_respondible", "perfil/no_disponible"))
    assert uno(base, canal, cid) == "completado"
    assert "no publicada" in fila(base, cid)["motivo"]


def test_fallo_antes_de_publicar_se_reintenta_sin_comprobar(base, canal):
    cid = meter_perfil(base, 1)
    canal.poner("responder_comentario", ErrorRed("antes_de_enviar", quiza_enviado=False), {"id": "r"})
    assert uno(base, canal, cid) == "dm_enviado"
    assert fila(base, cid)["motivo"] is None
    assert uno(base, canal, cid, LUEGO) == "completado"
    assert not canal.de("pagina_ya_respondio")
    assert len(canal.de("enviar_dm_comentario")) == 1


def test_publica_incierta_se_comprueba_antes_de_repetir(base, canal):
    cid = meter_perfil(base, 1)
    canal.poner("responder_comentario", ErrorRed("tras_enviar", quiza_enviado=True), {"id": "r"})
    assert uno(base, canal, cid) == "dm_enviado"
    assert fila(base, cid)["motivo"] == "publica_incierta"
    canal.poner("pagina_ya_respondio", True)
    assert uno(base, canal, cid, LUEGO) == "completado"
    assert len(canal.de("responder_comentario")) == 1
    assert len(canal.de("enviar_dm_comentario")) == 1


@pytest.mark.parametrize("motivo, estado", [("publica_incierta", "dm_enviado"), ("alt_incierta", "reintentar"),
                                            ("error_incierta", "reintentar")])
def test_respuesta_en_el_aire_que_no_se_ve_nunca_se_repite(base, canal, motivo, estado):
    """CONTRATOS §28 (auditoría H2/H3): en el perfil, «no está» se lee en la pantalla y puede fallar. Como mucho una
    respuesta pública en el aire por comentario: si no se ve, no se publica otra (antes, hasta 6 en el mismo
    comentario). Queda «fallido» con la marca puesta, para una persona."""
    cid = meter_perfil(base, 1, estado=estado, motivo=motivo)
    canal.poner("pagina_ya_respondio", False)
    for i in range(6):
        uno(base, canal, cid, AHORA + timedelta(hours=i))
    assert not canal.de("responder_comentario")
    assert fila(base, cid)["estado"] == "fallido" and fila(base, cid)["motivo"] == motivo
    assert not canal.de("enviar_dm_comentario")


def test_respuesta_en_el_aire_que_no_se_ve_tras_publicarla_una_vez(base, canal):
    """El caso entero: la respuesta sale sin confirmar y al comprobarla no se ve. Una sola respuesta pública."""
    cid = meter_perfil(base, 1)
    canal.poner("responder_comentario", ErrorRed("tras_enviar", quiza_enviado=True))
    canal.poner("pagina_ya_respondio", False)
    ahora = AHORA
    for _ in range(12):
        uno(base, canal, cid, ahora)
        ahora += timedelta(hours=1)
    assert len(canal.de("responder_comentario")) == 1
    assert fila(base, cid)["estado"] == "fallido" and fila(base, cid)["motivo"] == "publica_incierta"


def test_cerrado_tras_pulsar_cuenta_como_atendida_en_esa_publicacion(base, canal):
    """CONTRATOS §29 (auditoría H4): el aviso de «no puede recibir» salió DESPUÉS de pulsar Intro. Esa persona ya
    recibió un mensaje nuestro por esta publicación: si vuelve a comentar en ella, no se le escribe otra vez."""
    c1 = meter_perfil(base, 1, persona="777")
    c2 = meter_perfil(base, 2, persona="777", recibido_en="2026-11-24T17:55:00+00:00")
    canal.poner("enviar_dm_comentario", ErrorPerfil("destinatario_restringido", "perfil/cerrado_tras_pulsar", ""))
    assert uno(base, canal, c1) == "completado_alt"
    assert fila(base, c1)["dm_texto_id"] is not None
    assert uno(base, canal, c2, AHORA + timedelta(minutes=5)) == "saltado"
    assert fila(base, c2)["motivo"] == "ya_atendido"
    assert len(canal.de("enviar_dm_comentario")) == 1


def test_cerrado_antes_de_escribir_no_cuenta_como_atendida(base, canal):
    """El chat ya estaba cerrado antes de escribir (no se pulsó Intro): no se le escribió nada. Su otro comentario
    en la misma publicación sí se intenta (como hasta ahora)."""
    c1 = meter_perfil(base, 1, persona="777")
    c2 = meter_perfil(base, 2, persona="777", recibido_en="2026-11-24T17:55:00+00:00")
    canal.poner("enviar_dm_comentario", ErrorPerfil("destinatario_restringido", "perfil/cerrado", ""),
                {"message_id": "x"})
    assert uno(base, canal, c1) == "completado_alt"
    assert fila(base, c1)["dm_texto_id"] is None
    uno(base, canal, c2, AHORA + timedelta(minutes=5))
    assert len(canal.de("enviar_dm_comentario")) == 2


def test_sin_saber_si_se_publico_no_se_publica(base, canal):
    cid = meter_perfil(base, 1, estado="dm_enviado", motivo="publica_incierta")
    canal.poner("pagina_ya_respondio", ErrorRed("sin computadora", quiza_enviado=False))
    assert uno(base, canal, cid) == "dm_enviado"
    assert fila(base, cid)["motivo"] == "publica_incierta" and not canal.de("responder_comentario")


# ---------------------------------------------------------------- «Reintentar» del Registro


def test_reintentar_no_acepta_un_dm_incierto_en_el_perfil(base, canal):
    cid = meter_perfil(base, 1, estado="fallido", motivo="dm_incierto")
    assert procesar.reintentar(base, cid, AHORA) is False
    assert fila(base, cid)["estado"] == "fallido"


def test_reintentar_en_el_perfil_si_acepta_lo_demas(base, canal):
    cid = meter_perfil(base, 1, estado="fallido", motivo="pendiente_alt")
    assert procesar.reintentar(base, cid, AHORA) is True
    assert fila(base, cid)["estado"] == "pendiente" and fila(base, cid)["motivo"] == "pendiente_alt"
    otro = meter_perfil(base, 2, persona="888", estado="fallido", motivo="dm_incierto")
    with base:
        base.execute("UPDATE comentarios SET dm_en = ? WHERE id = ?", (iso(AHORA), otro))
    assert procesar.reintentar(base, otro, AHORA) is True  # el DM sí llegó: solo se rehace la pública
    assert fila(base, otro)["estado"] == "dm_enviado"



def test_reintentar_suelta_un_lote_sospechoso_y_nada_mas_saltado(base, canal):
    """§44.5 a: «Reintentar» devuelve a la cola un `saltado/lote_sospechoso`; otros saltados, no."""
    cid = meter_perfil(base, 1, estado="saltado", motivo="lote_sospechoso")
    with base:
        base.execute("UPDATE comentarios SET intentos = 2 WHERE id = ?", (cid,))
    assert procesar.reintentar(base, cid, AHORA) is True
    c = fila(base, cid)
    assert c["estado"] == "pendiente" and c["motivo"] is None and c["intentos"] == 0
    assert procesar.reintentar(base, cid, AHORA) is False  # ya está en la cola
    anterior = meter_perfil(base, 2, persona="888", estado="saltado", motivo="anterior")
    assert procesar.reintentar(base, anterior, AHORA) is False
    assert fila(base, anterior)["estado"] == "saltado"

# ---------------------------------------------------------------- topes y desborde (§5)


def _dms_hechos(conn, n, hace=timedelta(hours=1), plataforma="facebook_perfil"):
    with conn:
        conn.executemany("INSERT INTO acciones (tipo, resultado, hecho_en, plataforma) VALUES ('dm', 'ok', ?, ?)",
                         [(iso(AHORA - hace - timedelta(seconds=i)), plataforma) for i in range(n)])


def test_calentamiento_y_tope_del_perfil(base):
    from bot import ritmo

    assert config.leer(base, "perfil_tope_diario_dm") == 1000  # Plan 2.0 (P2): tope de fábrica 1000
    config.guardar(base, "perfil_tope_diario_dm", 500)
    assert ritmo.tope_dm(base, AHORA, PERFIL) == 500  # §37: sin calentamiento, desde el primer día
    _dms_hechos(base, 1, hace=timedelta(days=8))
    assert ritmo.tope_dm(base, AHORA, PERFIL) == 500
    _dms_hechos(base, 1, hace=timedelta(days=15))
    assert ritmo.tope_dm(base, AHORA, PERFIL) == 500
    config.guardar(base, "perfil_tope_diario_dm", 1000)
    assert ritmo.tope_dm(base, AHORA, PERFIL) == 1000
    assert ritmo.tope_dm(base, AHORA) == config.leer(base, "tope_diario_dm")  # la Página no se calienta


def test_tope_del_perfil_solo_admite_los_botones():
    for valor in (100, 200, 300, 500, 750, 1000):  # CONTRATOS §14
        assert config.validar("perfil_tope_diario_dm", valor) == valor
    for valor in (0, 50, 501, 1300):
        with pytest.raises(config.ErrorConfig):
            config.validar("perfil_tope_diario_dm", valor)
    with pytest.raises(config.ErrorConfig):
        config.validar("perfil_publicaciones", "algunas")
    with pytest.raises(config.ErrorConfig):
        config.validar("perfil_descanso", "2-6")
    with pytest.raises(config.ErrorConfig):
        config.validar("perfil_zona", "Marte/Olimpo")
    # 2 dic: entrar con la cuenta y que el bot ya trabaje: todas las publicaciones recientes, sin activarlas a mano.
    assert config.DEFAULTS["perfil_publicaciones"] == "todas"
    assert config.DEFAULTS["perfil_bandeja"] == "todos"
    assert config.DEFAULTS["perfil_descanso"] == "02:00-06:00"


def test_desborde_por_tope_en_el_perfil(base, canal):
    config.guardar(base, "perfil_tope_diario_dm", 100)  # §37: sin calentamiento, el tope elegido (aquí 100, lleno)
    _dms_hechos(base, 100)
    cid = meter_perfil(base, 1)
    assert lote(base, canal) == 1
    assert fila(base, cid)["estado"] == "completado_desborde"
    assert not canal.de("enviar_dm_comentario")
    assert canal.publicados[0][1] in de_fabrica("respuesta_desborde")
    k = base.execute("SELECT * FROM contactos WHERE user_id = 'perfil:777'").fetchone()
    assert k["resultado"] == "desborde" and k["plataforma"] == "facebook_perfil"


def test_desborde_cuando_facebook_frena_al_perfil(base, canal):
    """Respuesta del dueño (pregunta 4): con el perfil frenado, el desborde sigue."""
    with base:
        base.execute("UPDATE estado_bot SET modo = 'frenado', frenado_hasta = ? WHERE id = 2",
                     (iso(AHORA + timedelta(hours=24)),))
        base.execute("INSERT INTO eventos (tipo, detalle, creado_en, plataforma) VALUES ('perfil_frenado', "
                     "'aviso: no puedes enviar mensajes', ?, 'facebook_perfil')", (iso(AHORA),))
    cid = meter_perfil(base, 1)
    assert procesar.desborde_por_modo(base, AHORA, PERFIL) == "limite"
    assert lote(base, canal, solo_desborde=True) == 1
    assert fila(base, cid)["estado"] == "completado_desborde"
    assert not canal.de("enviar_dm_comentario")


def test_si_el_freno_vino_del_desborde_se_para_todo(base, canal):
    with base:
        base.execute("UPDATE estado_bot SET modo = 'frenado' WHERE id = 2")
        base.execute("INSERT INTO eventos (tipo, detalle, creado_en, plataforma) VALUES ('perfil_frenado', ?, ?, "
                     "'facebook_perfil')", (f"{procesar.QUE_DESBORDE}, comentario x", iso(AHORA)))
    meter_perfil(base, 1)
    assert procesar.desborde_por_modo(base, AHORA, PERFIL) is None
    assert lote(base, canal, solo_desborde=True) == 0
    assert not canal.llamadas


def test_ritmo_propio_del_desborde_del_perfil(base, canal):
    config.guardar(base, "perfil_tope_diario_dm", 100)
    _dms_hechos(base, 100)
    meter_perfil(base, 1)
    meter_perfil(base, 2, persona="888")
    assert lote(base, canal) == 1  # el segundo espera sus 20 s
    assert len(canal.publicados) == 1
    assert lote(base, canal, AHORA + timedelta(seconds=21)) == 1
    config.guardar(base, "perfil_tope_diario_desborde", 2)
    meter_perfil(base, 3, persona="999")
    assert lote(base, canal, AHORA + timedelta(seconds=60)) == 0  # tope de desborde del perfil lleno


# ---------------------------------------------------------------- modo de prueba


def test_modo_de_prueba_del_perfil(base, canal):
    config.guardar(base, "perfil_modo_prueba", True)
    config.guardar(base, "perfil_usuarios_prueba", ["888"])  # el número, sin prefijo
    otro = meter_perfil(base, 1)
    prueba = meter_perfil(base, 2, persona="888")
    assert uno(base, canal, otro) == "simulado"
    assert uno(base, canal, prueba) == "completado"
    assert [a[0] for a in canal.de("enviar_dm_comentario")] == [prueba]


def test_modo_de_prueba_de_la_pagina_no_afecta_al_perfil(base, canal):
    config.guardar(base, "modo_prueba", True)
    cid = meter_perfil(base, 1)
    assert uno(base, canal, cid) == "completado"


# ---------------------------------------------------------------- mensajes del perfil (leads)


def _mensaje(conn, persona, texto, mid):
    with conn:
        conn.execute("INSERT INTO mensajes (user_id, de, texto, creado_en, plataforma, mid) "
                     "VALUES (?, 'persona', ?, ?, 'facebook_perfil', ?)", (persona, texto, iso(AHORA), mid))


def test_telefono_por_el_chat_del_perfil_da_un_lead_del_perfil(base, canal, monkeypatch):
    from bot import leads

    monkeypatch.setattr(leads, "enviar", lambda *a, **k: None)
    _mensaje(base, "perfil:777", "mi número es 801 555 1234", "perfil:f1")
    procesar.procesar_mensajes(base, canal, AHORA, canal=PERFIL)
    lead = base.execute("SELECT * FROM leads").fetchone()
    assert lead["plataforma"] == "facebook_perfil" and lead["confirmacion"] == "enviada"
    assert canal.de("enviar_mensaje")[0][0] == "perfil:777"
    bot = base.execute("SELECT plataforma FROM mensajes WHERE de = 'bot'").fetchone()
    assert bot["plataforma"] == "facebook_perfil"
    assert base.execute("SELECT plataforma FROM acciones WHERE tipo = 'chat'").fetchone()[0] == "facebook_perfil"


def test_parada_al_confirmar_el_numero_corta_y_no_lo_da_por_enviado(base, canal, monkeypatch):
    from bot import leads

    monkeypatch.setattr(leads, "enviar", lambda *a, **k: None)
    _mensaje(base, "perfil:777", "801 555 1234", "perfil:f1")
    canal.poner("enviar_mensaje", ParadaCanal("captcha", sin_enviar=True))
    with pytest.raises(ParadaCanal):
        procesar.procesar_mensajes(base, canal, AHORA, canal=PERFIL)
    assert base.execute("SELECT confirmacion FROM leads").fetchone()[0] == "pendiente"
    canal.poner("enviar_mensaje", ParadaCanal("captcha", sin_enviar=False))
    with pytest.raises(ParadaCanal):
        procesar.procesar_mensajes(base, canal, AHORA, canal=PERFIL)
    assert base.execute("SELECT confirmacion FROM leads").fetchone()[0] == "incierta"  # nunca se repite
    procesar.procesar_mensajes(base, canal, AHORA, canal=PERFIL)
    assert len(canal.de("enviar_mensaje")) == 2


def test_info_por_el_chat_del_perfil(base, canal):
    _mensaje(base, "perfil:999", "ACADEMIA por favor", "perfil:f2")  # palabra clave (CONTRATOS §12)
    procesar.procesar_mensajes(base, canal, AHORA, canal=PERFIL)
    k = base.execute("SELECT * FROM contactos WHERE user_id = 'perfil:999'").fetchone()
    assert k["resultado"] == "info" and k["plataforma"] == "facebook_perfil"
    assert [a[0] for a in canal.de("enviar_mensaje")] == ["perfil:999"]
