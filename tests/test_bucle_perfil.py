"""Proceso `perfil` (DISENO-PERFIL.md §2.1, §5 y §6.3; CONTRATOS §9.5): modos de la fila 2, latidos, computadora sin
señal, descanso, sesión, desborde con el perfil frenado y paradas."""

import itertools
import random
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
from agente_falso import CUENTA, comentario, montar

from bot import alertas, config, procesar, textos
from bot.canal import PERFIL
from bot.perfil import bucle, computadora, trabajos
from bot.perfil import ritmo as ritmo_perfil
from bot.ritmo import iso

INICIO = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)  # 11:00 en Utah
POST = "500"


@pytest.fixture
def correos(monkeypatch):
    """Los correos que salen de verdad (con la regla de alertas: la misma no se repite antes de 1 h)."""
    enviados = []

    def enviar(asunto, cuerpo, destinatarios, adjunto=None):
        enviados.append(Correo(asunto, cuerpo, adjunto))
        return True
    monkeypatch.setattr(alertas, "_enviar", enviar)
    return enviados


@dataclass
class Correo:
    asunto: str
    cuerpo: str
    captura: str | None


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


def activar_post(conn):
    with conn:
        conn.execute("INSERT OR IGNORE INTO publicaciones (id, primera_vez, activa, plataforma) VALUES (?, ?, 1, ?)",
                     (f"perfil:{POST}", iso(INICIO), PERFIL.plataforma))
        conn.execute("UPDATE publicaciones SET activa = 1 WHERE id = ?", (f"perfil:{POST}",))


# ---------------------------------------------------------------- computadora y modos


def test_sin_vincular_no_encarga_nada_pero_registra_leads(conn, monkeypatch, correos):
    _, agente, reloj = montar(conn, monkeypatch, INICIO, vincular=False)
    with conn:
        conn.execute("INSERT INTO mensajes (user_id, de, texto, creado_en, procesado, mid, plataforma) VALUES "
                     "('perfil:777', 'persona', 'Mi número es 801 555 1234', ?, 0, 'perfil:f1', ?)",
                     (iso(INICIO), PERFIL.plataforma))
    c = cerebro(conn, agente, reloj)
    assert c.vuelta() == bucle.ESPERA_LARGA
    assert modo(conn) == "sin_computadora"
    assert conn.execute("SELECT COUNT(*) FROM trabajos_perfil").fetchone()[0] == 0
    assert conn.execute("SELECT confirmacion FROM leads").fetchone()[0] == "pendiente"
    assert conn.execute("SELECT valor FROM telemetria WHERE clave = 'perfil_latido'").fetchone()[0] == iso(INICIO)


def test_con_latido_comprueba_la_sesion_apunta_la_cuenta_y_se_pone_activo(conn, vps):
    _, agente, reloj = vps
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 30)
    assert config.leer(conn, "perfil_cuenta_id") == CUENTA
    assert modo(conn) == "activo"
    assert conn.execute("SELECT COUNT(*) FROM trabajos_perfil WHERE tipo = 'comprobar_sesion'").fetchone()[0] == 1


def test_sin_latido_3_min_sin_computadora_15_min_correo_y_vuelve(conn, vps, correos):
    _, agente, reloj = vps
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 30)
    agente.conectado = False
    # 3 min sin latido, más lo que tarde en vencer el trabajo que el bucle estaba esperando (las notificaciones, cada
    # 1–2 min con 90 s de plazo; tras él no se encarga nada más: CONTRATOS §30).
    correr(c, agente, reloj, 3 * 60 + 30 + 90)
    assert modo(conn) == "computadora_desconectada"
    assert computadora.etiqueta(conn, reloj()) == "Sin computadora (no da señales)"
    assert correos == []
    correr(c, agente, reloj, 12 * 60 - 90)
    assert len(correos) == 1 and correos[0].asunto.endswith(computadora.ASUNTO_CAIDA)
    correr(c, agente, reloj, 90 * 60)
    assert len(correos) == 1  # uno por caída (decisión del usuario, 11 dic)
    agente.conectado = True
    correr(c, agente, reloj, 60)
    assert modo(conn) == "activo"
    assert "ya volvió" in correos[-1].asunto
    # Al volver se comprueba la sesión otra vez.
    assert conn.execute("SELECT COUNT(*) FROM trabajos_perfil WHERE tipo = 'comprobar_sesion'").fetchone()[0] == 2


def test_sin_internet_y_version_vieja(conn, vps):
    _, agente, reloj = vps
    c = cerebro(conn, agente, reloj)
    agente.internet = False
    agente.latido()
    c.vuelta()
    assert modo(conn) == "sin_internet_pc"
    agente.internet = True
    agente.version = "0.0.9"
    agente.latido()
    c.vuelta()
    assert modo(conn) == "actualizar_computadora"


def test_pausa_y_apagado_del_panel(conn, vps):
    _, agente, reloj = vps
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 30)
    config.guardar(conn, "perfil_orden_pausa", True)
    correr(c, agente, reloj, 30)
    assert modo(conn) == "pausado"
    config.guardar(conn, "perfil_orden_pausa", False)
    correr(c, agente, reloj, 30)
    assert modo(conn) == "activo"
    config.guardar(conn, "perfil_apagado", True)
    antes = conn.execute("SELECT COUNT(*) FROM trabajos_perfil").fetchone()[0]
    correr(c, agente, reloj, 600)
    assert conn.execute("SELECT COUNT(*) FROM trabajos_perfil").fetchone()[0] == antes


def test_descanso_de_2_a_6_nada_sale_y_los_comentarios_esperan(conn, vps):
    _, agente, reloj = vps
    activar_post(conn)
    reloj.t = datetime(2026, 12, 2, 8, 50, tzinfo=UTC)  # 01:50 en Utah
    agente.latido()
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 5 * 60)
    agente.posts[POST] = [comentario("1", "777", reloj())]
    correr(c, agente, reloj, 30 * 60)  # 02:25: descansando
    assert modo(conn) == "descansando"
    tipos = [f[0] for f in conn.execute("SELECT tipo FROM trabajos_perfil WHERE creado_en >= ?",
                                        (iso(datetime(2026, 12, 2, 9, 0, tzinfo=UTC)),))]
    assert tipos == ["autoprueba"]  # en el descanso, solo la autoprueba diaria
    reloj.t = datetime(2026, 12, 2, 13, 0, tzinfo=UTC)  # 06:00
    agente.latido()
    correr(c, agente, reloj, 20 * 60)
    assert modo(conn) == "activo"
    assert conn.execute("SELECT estado FROM comentarios WHERE id = ?", (f"perfil:{POST}_1",)).fetchone()[0] == \
        "completado"


# ---------------------------------------------------------------- sesión y paradas


def test_sin_sesion_se_para_como_sesion_cerrada(conn, vps, correos):
    _, agente, reloj = vps
    agente.sesion = False
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 30)
    assert modo(conn) == "sesion_cerrada"
    assert "volver a entrar en Facebook" in correos[-1].asunto


def _eventos(conn, tipo):
    return conn.execute("SELECT COUNT(*) FROM eventos WHERE tipo = ? AND plataforma = ?",
                        (tipo, PERFIL.plataforma)).fetchone()[0]


def test_sesion_que_vuelve_sola_queda_en_el_registro(conn, vps, correos):
    """Auditoría 7 dic: la sesión volvió sola y el registro no lo decía (solo se veían los «cerró la sesión»)."""
    _, agente, reloj = vps
    agente.sesion = False
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 30)
    assert modo(conn) == "sesion_cerrada"
    assert _eventos(conn, "perfil_sesion_ok") == 0
    agente.sesion = True
    correr(c, agente, reloj, 20 * 60)  # el reintento solo de cada 15 min
    assert modo(conn) == "activo"
    assert _eventos(conn, "perfil_sesion_ok") == 1
    correr(c, agente, reloj, 40 * 60)  # las comprobaciones normales no lo repiten
    assert _eventos(conn, "perfil_sesion_ok") == 1


def test_sin_parada_no_se_apunta_sesion_recuperada(conn, vps):
    _, agente, reloj = vps
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 30)
    assert _eventos(conn, "perfil_sesion_ok") == 0


def test_otra_cuenta_en_la_computadora_para_el_perfil(conn, vps):
    _, agente, reloj = vps
    config.guardar(conn, "perfil_cuenta_id", "999999")
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 30)
    assert modo(conn) == "sesion_cerrada"
    assert config.leer(conn, "perfil_cuenta_id") == "999999"


def test_checkpoint_corta_el_lote_y_no_pasa_al_siguiente(conn, vps, correos):
    _, agente, reloj = vps
    activar_post(conn)
    agente.posts[POST] = [comentario(str(i), str(700 + i), INICIO) for i in (1, 2)]
    agente.parar_en("enviar_dm", 1, "verificacion", sin_enviar=True)
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 10 * 60)  # antes de los 15 min del reintento solo (CONTRATOS §12.5)
    assert modo(conn) == "parado_revision"
    assert conn.execute("SELECT COUNT(*) FROM trabajos_perfil WHERE tipo = 'enviar_dm'").fetchone()[0] == 1
    estados = dict(conn.execute("SELECT id, estado FROM comentarios").fetchall())
    assert estados == {f"perfil:{POST}_1": "reintentar", f"perfil:{POST}_2": "pendiente"}
    assert agente.chats == {}


def test_con_el_perfil_frenado_sigue_el_desborde(conn, vps, correos):
    _, agente, reloj = vps
    activar_post(conn)
    agente.posts[POST] = [comentario(str(i), str(700 + i), INICIO) for i in (1, 2, 3)]
    agente.parar_en("enviar_dm", 1, "demasiado_rapido", sin_enviar=True)
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 30 * 60)
    assert modo(conn) == "frenado"
    estados = [f[0] for f in conn.execute("SELECT estado FROM comentarios ORDER BY id")]
    assert estados.count("completado_desborde") == 3
    assert agente.chats == {}  # ningún DM con el perfil frenado
    assert all(len(r) == 1 for r in agente.respuestas.values())
    # 20–40 s entre respuestas de desborde.
    horas = [datetime.fromisoformat(f[0]) for f in conn.execute(
        "SELECT hecho_en FROM acciones WHERE tipo = 'respuesta_desborde' AND resultado = 'ok' ORDER BY id")]
    assert all((b - a).total_seconds() >= 20 for a, b in itertools.pairwise(horas))


def test_si_facebook_frena_el_desborde_se_para_todo(conn, vps, correos):
    _, agente, reloj = vps
    activar_post(conn)
    agente.posts[POST] = [comentario(str(i), str(700 + i), INICIO) for i in (1, 2, 3)]
    agente.parar_en("enviar_dm", 1, "demasiado_rapido", sin_enviar=True)
    agente.parar_en("responder", 1, "demasiado_rapido", sin_enviar=True)
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 30 * 60)
    assert modo(conn) == "frenado"
    assert agente.respuestas == {} and agente.chats == {}
    assert procesar.desborde_por_modo(conn, reloj(), PERFIL) is None
    assert conn.execute("SELECT COUNT(*) FROM trabajos_perfil WHERE tipo = 'responder'").fetchone()[0] == 1


def test_trabajos_de_un_proceso_anterior_se_cierran_al_arrancar(conn, vps):
    _, _, reloj = vps
    trabajos.crear(conn, "enviar_dm", {}, reloj(), trabajos.PLAZO_DM)
    assert bucle.arrancar(conn, reloj()) == (1, 0)
    assert conn.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'perfil_arranque'").fetchone()[0] == 1


def test_candado_un_solo_proceso_perfil(tmp_path):
    primero = bucle.candado(tmp_path)
    assert primero is not None
    assert bucle.candado(tmp_path) is None
    primero.close()
    assert bucle.candado(tmp_path) is not None


def test_orden_perfil_en_la_linea_de_ordenes():
    from bot.__main__ import main

    with pytest.raises(SystemExit) as e:
        main(["perfil", "--help"])
    assert e.value.code == 0


# ---------------------------------------------------------------- CONTRATOS §13: sin correo, no trabaja


@pytest.mark.sin_correo
def test_sin_correo_el_perfil_no_encarga_nada_a_la_computadora(conn, vps, monkeypatch):
    _, agente, reloj = vps
    monkeypatch.setattr(bucle, "_correo_listo", lambda: False)
    activar_post(conn)
    agente.posts[POST] = [comentario("1", "701", INICIO)]
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 10 * 60)
    assert conn.execute("SELECT COUNT(*) FROM trabajos_perfil").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'sin_correo' AND plataforma = ?",
                        (PERFIL.plataforma,)).fetchone()[0] == 1
    monkeypatch.setattr(bucle, "_correo_listo", lambda: True)
    correr(c, agente, reloj, 60)
    assert conn.execute("SELECT COUNT(*) FROM trabajos_perfil WHERE tipo = 'comprobar_sesion'").fetchone()[0] >= 1


# ---------------------------------------------------------------- CONTRATOS §22: un intento sin salida no gasta turno


@pytest.mark.parametrize("resultado,salio", [
    ({"ok": True, "respuesta_id": "r1"}, True),
    ({"error": "antes_de_enviar", "detalle": "No se encontró el comentario"}, False),
    ({"error": "no_empezado"}, False),
    ({"error": "cerrado"}, False),
    ({"error": "no_disponible"}, False),
    ({"error": "tras_enviar"}, True),
    ({"error": "ya_empezado"}, True),
    ({"error": "chat_sin_confirmar"}, True),
    ({"error": "parada", "clase": "captcha", "sin_enviar": True}, False),
    ({"error": "parada", "clase": "captcha", "sin_enviar": False}, True),
    ({"error": "parada", "clase": "captcha"}, True),  # sin `sin_enviar` claro: quizá salió
    ({"raro": 1}, True),  # resultado no válido: ante la duda, salió
])
def test_pudo_salir(resultado, salio):
    from bot.perfil.remoto import pudo_salir

    assert pudo_salir(resultado) is salio


def test_la_publica_que_no_encuentra_el_comentario_no_frena_los_dm(conn, vps, monkeypatch):
    """El caso del cliente (12 dic): la respuesta en el reel falla sin publicar nada. Sus reintentos van primero en la
    cola, pero ya no se llevan la pausa entera: el DM del siguiente sale enseguida."""
    from bot.perfil import ritmo as ritmo_perfil

    _, agente, reloj = vps
    monkeypatch.setattr(ritmo_perfil, "pausa", lambda conn, ahora, rng: timedelta(minutes=20))
    activar_post(conn)
    agente.posts[POST] = [comentario(str(i), str(700 + i), INICIO) for i in (1, 2)]
    agente.errores["responder"] = {"error": "antes_de_enviar", "detalle": "No se encontró el comentario"}
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 5 * 60)
    dm = dict(conn.execute("SELECT id, dm_en IS NOT NULL FROM comentarios").fetchall())
    assert dm == {f"perfil:{POST}_1": 1, f"perfil:{POST}_2": 0}  # el 1.º: DM y 20 min de pausa
    correr(c, agente, reloj, 20 * 60)  # 1.ª pausa acabada: reintento fallido de la pública (30–60 s) y el DM del 2.º
    dm = dict(conn.execute("SELECT id, dm_en IS NOT NULL FROM comentarios").fetchall())
    assert dm == {f"perfil:{POST}_1": 1, f"perfil:{POST}_2": 1}
    assert agente.mensajes_con("702", "") == 1
    assert agente.respuestas == {}  # nada se publicó


# ---------------------------------------------------------------- notificaciones (CONTRATOS §30)


def _muchas_publicaciones(conn, agente, n):
    """`n` publicaciones activas y sin comentarios: la vuelta lenta (20 lecturas por hora) tarda horas en pasar por
    todas."""
    with conn:
        for i in range(n):
            pid = str(600 + i)
            agente.posts[pid] = []
            conn.execute("INSERT OR IGNORE INTO publicaciones (id, enlace, primera_vez, activa, plataforma) "
                         "VALUES (?, ?, ?, 1, ?)", (f"perfil:{pid}", f"https://www.facebook.com/{CUENTA}/posts/{pid}",
                                                     iso(INICIO - timedelta(days=2)), PERFIL.plataforma))
    agente.publicaciones = []


def _aviso(pid, firma, tuya=True):
    return {"id": pid, "url": f"https://www.facebook.com/{CUENTA}/posts/{pid}", "firma": firma, "tuya": tuya}


def test_un_aviso_nuevo_lleva_al_dm_en_pocos_minutos(conn, vps):
    """Cliente 14 dic: con 35 publicaciones, un comentario esperaba hasta 1 h a la vuelta lenta. Con el aviso de
    Facebook, la publicación se lee enseguida y el DM sale en pocos minutos."""
    _, agente, reloj = vps
    _muchas_publicaciones(conn, agente, 35)
    agente.notificaciones = [_aviso("620", "1000"), _aviso("610", "900")]
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 61 * 60)  # la vuelta lenta (repartida, §35) gasta sus 20 lecturas de la hora
    comentado = reloj()
    agente.posts["620"] = [comentario("1", "777", comentado)]
    agente.notificaciones = [_aviso("620", "1001"), _aviso("610", "900")]
    correr(c, agente, reloj, 5 * 60)
    dm = conn.execute("SELECT creado_en FROM trabajos_perfil WHERE tipo = 'enviar_dm'").fetchone()
    assert dm is not None and datetime.fromisoformat(dm[0]) - comentado <= timedelta(minutes=4)
    assert conn.execute("SELECT estado FROM comentarios WHERE id = 'perfil:620_1'").fetchone()[0] == "completado"
    # Solo se leyó la publicación del aviso que cambió.
    leidas = [f[0] for f in conn.execute("SELECT datos FROM trabajos_perfil WHERE tipo = 'leer_comentarios' "
                                         "AND creado_en >= ?", (iso(comentado),))]
    assert leidas and all('"610"' not in d for d in leidas)


def test_un_aviso_nuevo_lleva_al_dm_en_minuto_y_medio_antes_que_la_bandeja(conn, vps, monkeypatch):
    """§31 (decisión del usuario, 14 dic): el DM en ~1,5 min. Las notificaciones cada 30–60 s y, en la vuelta que
    lee el comentario, el DM va antes que la bandeja (aunque a la bandeja también le toque: leerla puede tardar)."""
    monkeypatch.setattr(ritmo_perfil, "cada_bandeja", lambda rng: timedelta(0))  # le toca en cada vuelta
    monkeypatch.setattr(ritmo_perfil, "BANDEJA_HORA", 10_000)
    _, agente, reloj = vps
    _muchas_publicaciones(conn, agente, 35)
    agente.notificaciones = [_aviso("620", "1000"), _aviso("610", "900")]
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 30 * 60)
    comentado = reloj()
    agente.posts["620"] = [comentario("1", "777", comentado)]
    agente.notificaciones = [_aviso("620", "1001"), _aviso("610", "900")]
    correr(c, agente, reloj, 5 * 60)
    dm = conn.execute("SELECT id, creado_en FROM trabajos_perfil WHERE tipo = 'enviar_dm'").fetchone()
    assert dm is not None and datetime.fromisoformat(dm[1]) - comentado <= timedelta(seconds=90)
    leida = conn.execute("SELECT MAX(id) FROM trabajos_perfil WHERE tipo = 'leer_comentarios' AND id < ?",
                         (dm[0],)).fetchone()[0]
    entre = conn.execute("SELECT COUNT(*) FROM trabajos_perfil WHERE tipo = 'leer_bandeja' AND id > ? AND id < ?",
                         (leida, dm[0])).fetchone()[0]
    assert entre == 0  # ninguna lectura de la bandeja entre leer el comentario y su DM


def test_notificaciones_cada_30_a_60_s(conn, vps):
    """§31 (decisión del usuario, 14 dic): cada 30–60 s (§30: antes, cada 1–2 min)."""
    _, agente, reloj = vps
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 30 * 60)
    horas = [datetime.fromisoformat(f[0]) for f in conn.execute(
        "SELECT creado_en FROM trabajos_perfil WHERE tipo = 'leer_notificaciones' ORDER BY id")]
    assert 29 <= len(horas) <= 61
    assert all(30 <= (b - a).total_seconds() <= 90 for a, b in itertools.pairwise(horas))


def test_avisos_solo_dicen_que_leer(conn, vps):
    _, agente, reloj = vps
    activar_post(conn)
    with conn:
        conn.execute("INSERT INTO publicaciones (id, primera_vez, activa, plataforma) VALUES ('perfil:501', ?, 0, ?)",
                     (iso(INICIO), PERFIL.plataforma))
    c = cerebro(conn, agente, reloj)
    ahora = reloj()
    c.proximas_publicaciones = ahora + timedelta(hours=1)
    # Primera lectura: solo se apuntan las firmas (lo anterior lo trae la vuelta lenta).
    c._avisos([_aviso(POST, "1"), _aviso("501", "1"), _aviso("999", "1")], ahora)
    assert c.urgentes == [] and c.proximas_publicaciones > ahora
    # Igual firma: nada.
    c._avisos([_aviso(POST, "1")], ahora)
    assert c.urgentes == []
    # Firma nueva en una activa: se lee ya. En una desactivada: nada. Basura: se ignora.
    c._avisos([_aviso(POST, "2"), _aviso("501", "2"), {"id": "x"}, "nada", _aviso("700", "")], ahora)
    assert c.urgentes == [f"perfil:{POST}"]
    assert c.proximas_publicaciones > ahora
    # De otra cuenta (no dice «tu publicación»): no se lee la biografía.
    c._avisos([_aviso("998", "1", tuya=False)], ahora)
    c._avisos([_aviso("998", "2", tuya=False)], ahora)
    assert c.proximas_publicaciones > ahora
    # Propia y aún desconocida: se vuelve a leer la biografía, como mucho cada 5 min. §42: además se da de alta con
    # la dirección del aviso y se lee ya; desde entonces es conocida (sus avisos la leen sin pasar por la biografía).
    c._avisos([_aviso("999", "2")], ahora)
    assert c.proximas_publicaciones == ahora
    assert c.urgentes == [f"perfil:{POST}", "perfil:999"]
    c.proximas_publicaciones = ahora + timedelta(hours=1)
    c._avisos([_aviso("997", "1")], ahora + timedelta(minutes=2))
    assert c.proximas_publicaciones == ahora + timedelta(hours=1)
    c._avisos([_aviso("999", "3")], ahora + timedelta(minutes=6))  # ya conocida: no pide la biografía
    assert c.proximas_publicaciones == ahora + timedelta(hours=1)
    c._avisos([_aviso("996", "1")], ahora + timedelta(minutes=6))
    assert c.proximas_publicaciones == ahora + timedelta(minutes=6)
    assert c.urgentes == [f"perfil:{POST}", "perfil:999", "perfil:997", "perfil:996"]
    assert conn.execute("SELECT COUNT(*) FROM comentarios").fetchone()[0] == 0  # un aviso nunca guarda un comentario


# ---------------------------------------------------------------- CONTRATOS §33 (auditoría del 14 dic, noche)


def test_una_publicacion_no_disponible_no_frena_los_dm(conn, vps):
    """Una publicación borrada («no disponible») hacía saltar la vuelta antes del DM y se volvía a leer en cada
    vuelta (sin `proxima_lectura`): se comía las 20 lecturas de la hora y frenaba los DMs. Ahora se aparca 12 h."""
    _, agente, reloj = vps
    activar_post(conn)
    with conn:
        conn.execute("INSERT INTO publicaciones (id, primera_vez, activa, plataforma) VALUES ('perfil:499', ?, 1, ?)",
                     (iso(INICIO + timedelta(minutes=1)), PERFIL.plataforma))
    agente.no_disponibles.add("499")
    agente.posts[POST] = [comentario("1", "701", INICIO + timedelta(minutes=2))]
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 15 * 60)
    assert conn.execute("SELECT estado FROM comentarios WHERE id = ?", (f"perfil:{POST}_1",)).fetchone()[0] \
        == "completado"
    assert conn.execute("SELECT COUNT(*) FROM trabajos_perfil WHERE tipo = 'leer_comentarios' AND datos LIKE "
                        "'%\"499\"%'").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'error' AND detalle LIKE '%ErrorPerfil%'"
                        ).fetchone()[0] == 0


def test_un_reel_nuevo_avisado_entra_y_se_lee_aunque_la_vuelta_lenta_gastara_su_cupo(conn, vps):
    """Caso del cliente (14 dic): un comentario en un reel que el bot aún no conoce. El aviso pedía releer la
    biografía, pero con el cupo de la vuelta lenta gastado (20/h) esperaba hasta 1 h; y una vez dentro, la firma ya
    estaba apuntada y el reel no se leía hasta la vuelta lenta. Ahora: biografía con el cupo de los avisos y el reel
    se lee en cuanto entra."""
    _, agente, reloj = vps
    _muchas_publicaciones(conn, agente, 35)
    agente.notificaciones = [_aviso("610", "900")]
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 61 * 60)
    comentado = reloj()
    agente.publicaciones = [{"id": "900", "url": f"https://www.facebook.com/reel/900", "tipo": "reel"}]
    agente.posts["900"] = [comentario("1", "777", comentado)]
    agente.notificaciones = [_aviso("900", "5"), _aviso("610", "900")]
    correr(c, agente, reloj, 6 * 60)
    fila = conn.execute("SELECT estado FROM comentarios WHERE id = 'perfil:900_1'").fetchone()
    assert fila is not None and fila[0] == "completado"
    dm = conn.execute("SELECT creado_en FROM trabajos_perfil WHERE tipo = 'enviar_dm' ORDER BY id DESC").fetchone()
    assert datetime.fromisoformat(dm[0]) - comentado <= timedelta(minutes=4)


def test_la_vuelta_lenta_reparte_sus_lecturas_en_la_hora(conn, vps):
    """§35 (log del cliente, 14 dic): las lecturas de la hora se gastaban en ráfaga y luego ~45 min sin leer: un
    comentario esperaba a la siguiente ráfaga. Ahora, repartidas (§36: 120 por hora, ~cada 30 s), sin pasar del tope."""
    _, agente, reloj = vps
    _muchas_publicaciones(conn, agente, 35)
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 2 * 3600)
    horas = [datetime.fromisoformat(f[0]) for f in conn.execute(
        "SELECT creado_en FROM trabajos_perfil WHERE tipo IN ('leer_publicaciones', 'leer_comentarios') ORDER BY id")]
    assert len(horas) >= 30
    huecos = [(b - a).total_seconds() for a, b in itertools.pairwise(horas)]
    assert max(huecos) <= 5 * 60 and min(huecos) >= 20  # §36: separación de 3600/120 s ±25 %
    for i, h in enumerate(horas):
        assert sum(1 for x in horas[i:] if x - h < timedelta(hours=1)) <= ritmo_perfil.LECTURAS_HORA
