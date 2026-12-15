"""Auditoría del perfil (decisiones del usuario, 7 dic; CONTRATOS §15), parte del cerebro: puntos 2, 3, 5, 7, 8, 9
y 10. Sin navegador ni internet: `CanalFalso` para `procesar` y `AgenteFalso` (API de verdad) para el bucle."""

import random
from datetime import UTC, datetime, timedelta

import pytest
from agente_falso import CUENTA, comentario, montar
from canal_falso import CanalFalso, meter_perfil, perfil_activo
from conftest import AHORA

from bot import alertas, config, procesar, ritmo, textos
from bot.canal import PAGINA, PERFIL, ParadaCanal
from bot.graph import ErrorRed
from bot.perfil import bucle
from bot.perfil import freno as freno_perfil
from bot.ritmo import iso

MINUTO = timedelta(minutes=1)
INICIO = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)  # 11:00 en Utah
POST = "500"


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


@pytest.fixture
def vps(conn, monkeypatch, correos):
    textos.sembrar(conn)
    config.guardar(conn, "landing", "https://salvaje.example/info")
    config.guardar(conn, "perfil_modo_prueba", False)
    cliente, agente, reloj = montar(conn, monkeypatch, INICIO)
    agente.publicaciones = [{"id": POST, "url": f"https://www.facebook.com/{CUENTA}/posts/{POST}", "tipo": "post"}]
    agente.posts[POST] = []
    return cliente, agente, reloj


def cerebro(conn, agente, reloj):
    def dormir(s):
        reloj.avanzar(s)
        agente.paso()
    return bucle.Cerebro(conn, reloj=reloj, dormir=dormir, rng=random.Random(7), sondeo_s=2)


def correr(c, agente, reloj, segundos):
    fin = reloj() + timedelta(seconds=segundos)
    while reloj() < fin:
        agente.latir_si_toca()
        espera = c.vuelta()
        reloj.avanzar(espera)
        agente.paso()


def modo(conn):
    return conn.execute("SELECT modo FROM estado_bot WHERE id = 2").fetchone()[0]


def trabajos_de(conn, tipo=None):
    if tipo is None:
        return conn.execute("SELECT COUNT(*) FROM trabajos_perfil").fetchone()[0]
    return conn.execute("SELECT COUNT(*) FROM trabajos_perfil WHERE tipo = ?", (tipo,)).fetchone()[0]


def eventos(conn, tipo):
    return conn.execute("SELECT COUNT(*) FROM eventos WHERE tipo = ? AND plataforma = 'facebook_perfil'",
                        (tipo,)).fetchone()[0]


def fila(conn, cid):
    return conn.execute("SELECT * FROM comentarios WHERE id = ?", (cid,)).fetchone()


def uno(conn, canal, cid, ahora=AHORA):
    return procesar.procesar_comentario(conn, canal, cid, ahora, random.Random(1), canal=PERFIL)


def activar_post(conn):
    with conn:
        conn.execute("INSERT OR IGNORE INTO publicaciones (id, primera_vez, activa, plataforma) VALUES (?, ?, 1, ?)",
                     (f"perfil:{POST}", iso(INICIO), PERFIL.plataforma))


# ---------------------------------------------------------------- 2. `no_empezado` no gasta intentos


def no_empezado(tipo="enviar_dm"):
    # Así lo lanza `remoto.interpretar` con un `no_empezado` del agente (sin internet en la computadora).
    return ErrorRed(f"{tipo}: no_empezado sin internet", quiza_enviado=False)


def test_un_no_empezado_en_el_dm_no_gasta_intentos(base):
    cid = meter_perfil(base, 1)
    canal = CanalFalso().poner("enviar_dm_comentario", no_empezado())
    for i in range(6):
        assert uno(base, canal, cid, AHORA + i * MINUTO) == "reintentar"
    c = fila(base, cid)
    assert c["intentos"] == 0 and c["motivo"] is None  # nunca va a `respuesta_error` por esto
    canal.poner("enviar_dm_comentario", {"message_id": "m1"})
    assert uno(base, canal, cid, AHORA + 6 * MINUTO) == "completado"


def test_otro_error_sin_envio_si_gasta_intentos(base):
    cid = meter_perfil(base, 1)
    canal = CanalFalso().poner("enviar_dm_comentario", ErrorRed("enviar_dm: antes_de_enviar", quiza_enviado=False))
    for i in range(3):
        uno(base, canal, cid, AHORA + i * MINUTO)
    assert fila(base, cid)["motivo"] == "pendiente_error"


def test_un_no_empezado_en_la_respuesta_publica_no_gasta_intentos(base):
    cid = meter_perfil(base, 1)
    canal = CanalFalso().poner("responder_comentario", no_empezado("responder"))
    assert uno(base, canal, cid) == "dm_enviado"
    momento = AHORA
    for _ in range(10):
        momento += timedelta(minutes=31)
        assert uno(base, canal, cid, momento) == "dm_enviado"
    assert fila(base, cid)["intentos"] <= 1


def test_sin_internet_en_la_computadora_no_se_encarga_nada(conn, vps):
    _, agente, reloj = vps
    activar_post(conn)
    agente.posts[POST] = [comentario("1", "701", INICIO)]
    agente.internet = False
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 5 * 60)
    assert modo(conn) == "sin_internet_pc"
    assert trabajos_de(conn) == 0


# ---------------------------------------------------------------- 3. la computadora no puede trabajar


def test_15_min_sin_comprobar_la_sesion_computadora_con_problemas(conn, vps, correos):
    _, agente, reloj = vps
    agente.errores["comprobar_sesion"] = {"error": "no_empezado", "detalle": "Chrome no abre"}
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 14 * 60)
    assert modo(conn) == "activo"
    assert correos == []
    assert trabajos_de(conn, "comprobar_sesion") <= 15  # como mucho una prueba por minuto
    correr(c, agente, reloj, 2 * 60)
    assert modo(conn) == "computadora_con_problemas"
    assert eventos(conn, "perfil_estado") >= 1
    assert len(correos) == 1 and "persona" in correos[0][0].lower()
    antes = trabajos_de(conn, "comprobar_sesion")
    correr(c, agente, reloj, 3 * 60 * 60)
    assert len(correos) == 1  # como mucho uno al día
    assert trabajos_de(conn, "comprobar_sesion") - antes <= 3 * 60 + 1
    assert trabajos_de(conn) == trabajos_de(conn, "comprobar_sesion")  # nada más que la prueba
    del agente.errores["comprobar_sesion"]
    correr(c, agente, reloj, 2 * 60)
    assert modo(conn) == "activo"


def test_computadora_con_problemas_correo_otra_vez_al_dia_siguiente(conn, vps, correos):
    _, agente, reloj = vps
    agente.errores["comprobar_sesion"] = {"error": "no_empezado"}
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 16 * 60)
    assert len(correos) == 1
    correr(c, agente, reloj, 24 * 60 * 60)
    assert len(correos) == 2


def test_con_la_ventana_de_sesion_abierta_no_se_encargan_trabajos(conn, vps):
    _, agente, reloj = vps
    activar_post(conn)
    agente.posts[POST] = [comentario("1", "701", INICIO)]
    agente.ventana_sesion = True
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 5 * 60)
    assert modo(conn) == "ventana_sesion_abierta"
    assert trabajos_de(conn) == 0
    agente.ventana_sesion = False
    agente.latido()
    correr(c, agente, reloj, 60)
    assert modo(conn) == "activo"
    assert trabajos_de(conn, "comprobar_sesion") == 1


def test_modos_nuevos_con_nombre_en_el_panel():
    from pathlib import Path

    from panel import app as panel_app
    from panel import telemetria

    for m in ("computadora_con_problemas", "ventana_sesion_abierta"):
        assert m in panel_app.NOMBRES_MODO
        assert m in panel_app.MODOS_ESPERA_PERFIL
        assert m in bucle.MENSAJES
        assert f"'{m}'" in (Path(panel_app.__file__).parent / "plantillas" / "_comun.html").read_text()
        assert telemetria._MODO_PERFIL_EQUIVALENTE[m] in telemetria.MODOS_PERFIL
    assert "computadora_con_problemas" in alertas.MODOS_ESPERA_PERSONA


# ---------------------------------------------------------------- 5. mensajes por Messenger del perfil


def mensaje_de(conn, persona, texto, n):
    with conn:
        conn.execute("INSERT INTO mensajes (user_id, de, texto, creado_en, procesado, mid, plataforma) VALUES "
                     "(?, 'persona', ?, ?, 0, ?, 'facebook_perfil')", (persona, texto, iso(AHORA), f"perfil:m{n}"))


def test_como_mucho_un_mensaje_por_vez_y_los_leads_se_registran_todos(base):
    mensaje_de(base, "perfil:1", "mi número es 801 555 1234", 1)
    mensaje_de(base, "perfil:2", "llámame al 801 555 9876", 2)
    mensaje_de(base, "perfil:3", "ACADEMIA", 3)
    canal = CanalFalso()
    procesar.procesar_mensajes(base, canal, AHORA, canal=PERFIL, salidas=1)
    assert base.execute("SELECT COUNT(*) FROM leads WHERE plataforma = 'facebook_perfil'").fetchone()[0] == 2
    assert len(canal.de("enviar_mensaje")) == 1
    procesar.procesar_mensajes(base, canal, AHORA, canal=PERFIL, salidas=0)
    assert len(canal.de("enviar_mensaje")) == 1
    procesar.procesar_mensajes(base, canal, AHORA, canal=PERFIL, salidas=1)
    procesar.procesar_mensajes(base, canal, AHORA, canal=PERFIL, salidas=1)
    assert len(canal.de("enviar_mensaje")) == 3
    # Sin límite (la Página), todos de una vez, como antes.
    mensaje_de(base, "perfil:4", "801 555 4444", 4)
    mensaje_de(base, "perfil:5", "801 555 5555", 5)
    procesar.procesar_mensajes(base, canal, AHORA, canal=PERFIL)
    assert len(canal.de("enviar_mensaje")) == 5


def _accion(conn, tipo, plataforma, momento, resultado="ok"):
    with conn:
        conn.execute("INSERT INTO acciones (tipo, resultado, hecho_en, plataforma) VALUES (?, ?, ?, ?)",
                     (tipo, resultado, iso(momento), plataforma))


def test_los_chats_del_perfil_cuentan_para_el_tope_y_el_calentamiento(conn):
    _accion(conn, "chat", "facebook_perfil", AHORA - timedelta(hours=1))
    _accion(conn, "chat", "facebook_perfil", AHORA - timedelta(hours=1), "simulado")
    _accion(conn, "dm", "facebook_perfil", AHORA - timedelta(hours=2))
    _accion(conn, "chat", "facebook", AHORA - timedelta(hours=1))
    assert ritmo.dm_24h(conn, AHORA, PERFIL) == 2
    assert len(ritmo.dm_ultimas_24h(conn, AHORA, PERFIL)) == 2
    assert ritmo.dm_24h(conn, AHORA, PAGINA) == 0  # la Página no cambia
    # Calentamiento: cuenta desde el primer mensaje (DM o chat) que salió.
    config.guardar(conn, "perfil_tope_diario_dm", 500)
    _accion(conn, "chat", "facebook_perfil", AHORA - timedelta(days=15))
    assert ritmo.tope_dm(conn, AHORA, PERFIL) == 500


def test_en_el_bucle_un_mensaje_por_paso_con_la_pausa(conn, vps, monkeypatch):
    _, agente, reloj = vps
    # La pausa fija de 15 min (su valor sale de «Cada cuánto escribe», CONTRATOS §21): aquí se mira que se use.
    from bot.perfil import ritmo as ritmo_perfil

    monkeypatch.setattr(ritmo_perfil, "pausa", lambda conn, ahora, rng: timedelta(minutes=15))
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 30)
    with conn:  # gente que ya comentó: sus mensajes cuentan desde el primero (CONTRATOS §15.12)
        for n in ("801", "802"):
            conn.execute("INSERT INTO contactos (user_id, usuario, plataforma) VALUES (?, 'x', 'facebook_perfil')",
                         (f"perfil:{n}",))
    agente.escribe_la_persona("801", "mi número es 801 555 1234")
    agente.escribe_la_persona("802", "mi número es 801 555 9876")
    correr(c, agente, reloj, 4 * 60)  # la bandeja se lee cada 3–6 min
    correr(c, agente, reloj, 7 * 60)
    assert conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 2
    assert trabajos_de(conn, "enviar_mensaje") == 1
    assert c.proximo_paso is not None and c.proximo_paso - reloj() >= timedelta(seconds=30)
    correr(c, agente, reloj, 40 * 60)
    assert trabajos_de(conn, "enviar_mensaje") == 2


# ---------------------------------------------------------------- 7. publicaciones nuevas cada 20 min


def test_publicaciones_cada_20_min():
    assert bucle.CADA_PUBLICACIONES == timedelta(minutes=5)  # §36 (antes 20 min)


# ---------------------------------------------------------------- 8. DM sin la marca


def test_dm_del_perfil_sin_la_marca_no_se_envia(base):
    with base:
        base.execute("UPDATE textos SET contenido = 'Hola {nombre}, te escribo por tu comentario' WHERE tipo = 'dm'")
    cid = meter_perfil(base, 1)
    canal = CanalFalso()
    uno(base, canal, cid)
    assert canal.de("enviar_dm_comentario") == []
    assert fila(base, cid)["estado"] == "pendiente"
    assert eventos(base, "falta_texto") == 1


def test_dm_del_perfil_con_la_marca_si_se_envia(base):
    cid = meter_perfil(base, 1)
    canal = CanalFalso()
    assert uno(base, canal, cid) == "completado"
    assert "utm_content=perfil-500" in canal.de("enviar_dm_comentario")[0][1]
    assert eventos(base, "falta_texto") == 0


# ---------------------------------------------------------------- 9. contenido y suspendida: sin reintento solo


@pytest.mark.parametrize("clase", ["contenido", "suspendida"])
def test_contenido_y_suspendida_esperan_a_una_persona(base, correos, clase):
    assert freno_perfil.aplicar(base, ParadaCanal(clase, True, "x"), AHORA) == "parado_revision"
    assert base.execute("SELECT frenado_hasta FROM estado_bot WHERE id = 2").fetchone()[0] is None
    assert freno_perfil.revisar(base, AHORA + timedelta(days=2)) == "parado_revision"
    assert "15 min" not in correos[-1][1]
    assert "cada 15" not in base.execute("SELECT mensaje FROM estado_bot WHERE id = 2").fetchone()[0]
    freno_perfil.reanudar(base, AHORA + timedelta(days=2))
    assert freno_perfil.revisar(base, AHORA + timedelta(days=2)) == "activo"


# ---------------------------------------------------------------- 10. con «Pausa», tampoco lee


def test_con_pausa_y_frenado_no_lee_nada(conn, vps):
    _, agente, reloj = vps
    activar_post(conn)
    agente.posts[POST] = [comentario("1", "701", INICIO)]
    with conn:
        conn.execute("UPDATE estado_bot SET modo = 'frenado', frenado_hasta = ? WHERE id = 2",
                     (iso(INICIO + timedelta(hours=24)),))
    config.guardar(conn, "perfil_orden_pausa", True)
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 20 * 60)
    assert trabajos_de(conn) == 0
    config.guardar(conn, "perfil_orden_pausa", False)
    correr(c, agente, reloj, 60)
    assert trabajos_de(conn) > 0
