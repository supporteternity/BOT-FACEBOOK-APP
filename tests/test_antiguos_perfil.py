"""Lo antiguo con palabra clave (CONTRATOS §38): comentarios `saltado/anterior` y chats sin contestar que llevan una
palabra de `perfil_palabras_antiguos` reciben el mensaje privado solo cuando no queda nada nuevo, del más reciente al
más viejo, un solo mensaje por persona y con su tope diario. Plan 2.0 (D4): el comentario antiguo sigue el flujo nuevo
(respuesta pública → 5 s → DM por la cola); los fallos del DM son los de la cola (tests/test_v2_antiguos.py)."""

import random
from datetime import timedelta

import pytest
from canal_falso import PLATAFORMA, CanalFalso, perfil_activo
from conftest import AHORA

from bot import alertas, config, procesar, textos
from bot.agente.pantallas.chat import Mensaje, firmas
from bot.canal import PERFIL, ErrorPerfil, ParadaCanal
from bot.graph import ErrorRed
from bot.perfil import antiguos
from bot.ritmo import iso

LANDING = "https://salvaje.com/info"
LEIDO = iso(AHORA - timedelta(days=3))  # cuando el bot leyó lo antiguo


@pytest.fixture
def base(conn, monkeypatch):
    monkeypatch.setattr(alertas, "_enviar", lambda asunto, cuerpo, dest, adjunto=None: True)
    textos.sembrar(conn)
    config.guardar(conn, "landing", LANDING)
    config.guardar(conn, "perfil_modo_prueba", False)
    config.guardar(conn, "perfil_antiguos", True)
    perfil_activo(conn)
    return conn


@pytest.fixture
def canal():
    return CanalFalso()


def antiguo(conn, numero, texto="Ventas", persona=None, post="perfil:500", hace_dias=20, motivo="anterior",
            estado="saltado", con_fecha=True):
    """Un comentario como lo guarda el detector (`saltado/anterior`). Devuelve su id."""
    cid = f"{post}_{numero}"
    comentado = iso(AHORA - timedelta(days=hace_dias)) if con_fecha else None
    with conn:
        conn.execute("INSERT OR IGNORE INTO publicaciones (id, primera_vez, activa, plataforma) VALUES (?, ?, 1, ?)",
                     (post, LEIDO, PLATAFORMA))
        conn.execute(
            "INSERT INTO comentarios (id, post_id, user_id, nombre, texto, plataforma, comentado_en, recibido_en, "
            "estado, motivo, actualizado_en) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (cid, post, f"perfil:{persona or 9000 + numero}", f"Persona {numero}", texto, PLATAFORMA, comentado,
             LEIDO, estado, motivo, LEIDO))
    return cid


def fila(conn, cid):
    return conn.execute("SELECT * FROM comentarios WHERE id = ?", (cid,)).fetchone()


def atender(conn, canal, ahora=AHORA):
    return antiguos.atender(conn, canal, ahora, random.Random(1))


def ciclo(conn, canal, ahora=AHORA):
    """Plan 2.0: lo antiguo (la respuesta pública de un comentario o la información de un chat) y, 5 s después, la cola
    (el DM del comentario)."""
    hecho = atender(conn, canal, ahora)
    if hecho:
        procesar.procesar_lote(conn, canal, ahora + procesar.ESPERA_ANTES_DEL_DM, random.Random(1), maximo=1,
                               canal=PERFIL)
    return hecho


# ---------------------------------------------------------------- comentarios


def test_con_palabra_clave_respuesta_publica_y_dm(base, canal):
    cid = antiguo(base, 1, "VENTAS!!")
    assert ciclo(base, canal) is True
    assert [m for m, _ in canal.llamadas] == ["responder_comentario", "enviar_dm_comentario"]
    assert "utm_content=perfil-500" in canal.enviados[0][1]
    c = fila(base, cid)
    assert (c["estado"], c["motivo"]) == ("completado", None) and c["dm_en"] and c["publica_en"]
    assert [x[0] for x in canal.publicados] == [cid]
    k = base.execute("SELECT resultado FROM contactos WHERE user_id = ?", (c["user_id"],)).fetchone()
    assert k["resultado"] == "dm"
    assert base.execute("SELECT resultado FROM acciones WHERE tipo = 'dm'").fetchone()[0] == "ok"


def test_sin_palabra_clave_no_se_toca(base, canal):
    cid = antiguo(base, 1, "Pilas padrino, salvaje")
    assert atender(base, canal) is False
    assert canal.llamadas == []
    assert (fila(base, cid)["estado"], fila(base, cid)["motivo"]) == ("saltado", "anterior")


def test_palabras_propias_acentos_y_palabra_entera(base, canal):
    assert procesar.escribio_palabra("Me interesa la INFORMACION", config.leer(base, "perfil_palabras_antiguos"))
    assert not procesar.escribio_palabra("vendedor de ventanas", config.leer(base, "perfil_palabras_antiguos"))
    config.guardar(base, "perfil_palabras_antiguos", ["salvaje"])
    cid = antiguo(base, 1, "Salvaje")
    antiguo(base, 2, "Ventas")
    assert ciclo(base, canal) is True
    assert canal.de("enviar_dm_comentario")[0][0] == cid
    assert config.leer(base, "palabras_clave") == ["Salvaje"]  # la lista de los textos no cambia


def test_apagado_no_hace_nada(base, canal):
    config.guardar(base, "perfil_antiguos", False)
    antiguo(base, 1)
    assert atender(base, canal) is False and canal.llamadas == []


def test_sin_limite_de_antiguedad_y_tambien_sin_fecha(base, canal):
    viejo = antiguo(base, 1, hace_dias=400)
    sin_fecha = antiguo(base, 2, con_fecha=False)
    assert ciclo(base, canal) and ciclo(base, canal)
    assert fila(base, viejo)["estado"] == "completado" and fila(base, sin_fecha)["estado"] == "completado"
    # El más reciente primero; los que no traen fecha, al final.
    assert [a[0] for a in canal.de("enviar_dm_comentario")] == [viejo, sin_fecha]


def test_del_mas_reciente_al_mas_viejo(base, canal):
    a = antiguo(base, 1, hace_dias=30)
    b = antiguo(base, 2, hace_dias=2)
    c = antiguo(base, 3, hace_dias=10)
    for _ in range(3):
        assert ciclo(base, canal)
    assert [x[0] for x in canal.de("enviar_dm_comentario")] == [b, c, a]


def test_lo_nuevo_siempre_primero(base, canal):
    viejo = antiguo(base, 1)
    with base:
        base.execute("INSERT INTO comentarios (id, post_id, user_id, nombre, texto, plataforma, comentado_en, "
                     "recibido_en, estado, actualizado_en) VALUES ('perfil:500_77', 'perfil:500', 'perfil:555', "
                     "'Nueva', 'info', ?, ?, ?, 'pendiente', ?)", (PLATAFORMA, iso(AHORA), iso(AHORA), iso(AHORA)))
    assert antiguos.hay_nuevo(base, AHORA)
    assert atender(base, canal) is False and canal.llamadas == []
    procesar.procesar_lote(base, canal, AHORA, random.Random(1), maximo=1, canal=PERFIL)
    procesar.procesar_lote(base, canal, AHORA + timedelta(seconds=5), random.Random(1), maximo=1, canal=PERFIL)
    assert fila(base, "perfil:500_77")["estado"] == "completado"
    assert ciclo(base, canal) is True
    assert [a[0] for a in canal.de("enviar_dm_comentario")] == ["perfil:500_77", viejo]


@pytest.mark.parametrize("que", ["mensaje", "info", "confirmacion"])
def test_mensajes_nuevos_por_messenger_tambien_van_antes(base, canal, que):
    antiguo(base, 1)
    with base:
        if que == "mensaje":
            base.execute("INSERT INTO mensajes (user_id, de, texto, creado_en, procesado, plataforma) VALUES "
                         "('perfil:1', 'persona', 'hola', ?, 0, ?)", (iso(AHORA), PLATAFORMA))
        elif que == "info":
            base.execute("INSERT INTO contactos (user_id, usuario, resultado, plataforma) VALUES "
                         "('perfil:1', 'X', 'info_pendiente', ?)", (PLATAFORMA,))
        else:
            base.execute("INSERT INTO leads (user_id, usuario, telefono, creado_en, confirmacion, plataforma) "
                         "VALUES ('perfil:1', 'X', '8015551234', ?, 'pendiente', ?)", (iso(AHORA), PLATAFORMA))
    assert atender(base, canal) is False and canal.llamadas == []


def test_un_reintento_que_aun_no_toca_no_frena_lo_antiguo(base, canal):
    antiguo(base, 1)
    with base:
        base.execute("INSERT INTO comentarios (id, post_id, user_id, texto, plataforma, recibido_en, estado, "
                     "listo_desde, actualizado_en) VALUES ('perfil:500_77', 'perfil:500', 'perfil:555', 'info', ?, ?, "
                     "'reintentar', ?, ?)", (PLATAFORMA, iso(AHORA), iso(AHORA + timedelta(minutes=5)), iso(AHORA)))
    assert atender(base, canal) is True


def test_un_solo_mensaje_por_persona(base, canal):
    antiguo(base, 99, "hola", persona="1")  # crea la publicación
    # Ya recibió un DM en otra publicación.
    with base:
        base.execute("INSERT INTO comentarios (id, post_id, user_id, texto, plataforma, recibido_en, estado, dm_en, "
                     "actualizado_en) VALUES ('perfil:600_5', 'perfil:500', 'perfil:42', 'info', ?, ?, 'completado', "
                     "?, ?)", (PLATAFORMA, iso(AHORA), iso(AHORA), iso(AHORA)))
    ya = antiguo(base, 1, persona="42")
    # Dos comentarios antiguos de la misma persona en dos publicaciones: solo uno.
    uno = antiguo(base, 2, persona="43", hace_dias=5)
    otro = antiguo(base, 3, persona="43", post="perfil:700", hace_dias=8)
    # Ya tiene la información por Messenger.
    info = antiguo(base, 4, persona="44")
    with base:
        base.execute("INSERT INTO contactos (user_id, usuario, resultado, plataforma) VALUES ('perfil:44', 'X', "
                     "'info', ?)", (PLATAFORMA,))
    while ciclo(base, canal):
        pass
    assert [a[0] for a in canal.de("enviar_dm_comentario")] == [uno]
    for cid in (ya, otro, info):
        assert fila(base, cid)["motivo"] == "anterior"


def test_tope_diario_de_lo_antiguo(base, canal):
    config.guardar(base, "perfil_antiguos_dia", 2)
    for n in range(1, 5):
        antiguo(base, n, hace_dias=n)
    while ciclo(base, canal):
        pass
    assert len(canal.de("enviar_dm_comentario")) == 2
    assert antiguos.enviados_24h(base, AHORA) == 2
    # Al día siguiente, otros dos.
    luego = AHORA + timedelta(hours=24, minutes=1)
    while ciclo(base, canal, luego):
        pass
    assert len(canal.de("enviar_dm_comentario")) == 4


def test_cuenta_para_el_tope_diario_del_perfil(base, canal):
    config.guardar(base, "perfil_tope_diario_dm", 100)
    with base:
        base.executemany("INSERT INTO acciones (tipo, resultado, hecho_en, plataforma) VALUES ('dm', 'ok', ?, ?)",
                         [(iso(AHORA - timedelta(minutes=i)), PLATAFORMA) for i in range(100)])
    antiguo(base, 1)
    assert atender(base, canal) is False and canal.llamadas == []


def test_modo_de_prueba_solo_usuarios_de_prueba_y_el_resto_no_se_quema(base, canal):
    config.guardar(base, "perfil_modo_prueba", True)
    config.guardar(base, "perfil_usuarios_prueba", ["4242"])
    otro = antiguo(base, 1, hace_dias=1)
    prueba = antiguo(base, 2, persona="4242", hace_dias=9)
    while ciclo(base, canal):
        pass
    assert [a[0] for a in canal.de("enviar_dm_comentario")] == [prueba]
    assert (fila(base, otro)["estado"], fila(base, otro)["motivo"]) == ("saltado", "anterior")


def test_respuestas_e_inactivas_no_entran(base, canal):
    """Plan 2.0 (P5): el equipo y los insultos ya no se filtran; las respuestas y las publicaciones apagadas, sí."""
    with base:
        base.execute("INSERT INTO publicaciones (id, primera_vez, activa, plataforma) VALUES ('perfil:900', ?, 0, ?)",
                     (LEIDO, PLATAFORMA))
    r = antiguo(base, 1)
    with base:
        base.execute("UPDATE comentarios SET es_respuesta = 1 WHERE id = ?", (r,))
    antiguo(base, 4, post="perfil:900")
    assert atender(base, canal) is False and canal.llamadas == []


def test_cerrado_no_se_vuelve_a_intentar(base, canal):
    canal.poner("enviar_dm_comentario", ErrorPerfil("destinatario_restringido", "perfil/cerrado"))
    cid = antiguo(base, 1, persona="42")
    antiguo(base, 2, persona="42", post="perfil:700", hace_dias=30)
    assert ciclo(base, canal) is True
    c = fila(base, cid)
    assert (c["estado"], c["motivo"], c["dm_texto_id"]) == ("completado", procesar.NO_ACEPTA_DM, None)
    assert ciclo(base, canal) is False  # ni este ni otro comentario suyo
    assert len(canal.publicados) == 1 and len(canal.de("enviar_dm_comentario")) == 1


def test_en_el_aire_nunca_se_repite(base, canal):
    canal.poner("enviar_dm_comentario", ErrorRed("enviar_dm: tras_enviar", quiza_enviado=True))
    cid = antiguo(base, 1, persona="42")
    antiguo(base, 2, persona="42", post="perfil:700", hace_dias=30)  # otro comentario antiguo de la misma persona
    assert ciclo(base, canal) is True
    c = fila(base, cid)
    assert (c["estado"], c["motivo"]) == ("completado", "dm_incierto") and c["dm_texto_id"] and c["dm_en"]
    assert ciclo(base, canal) is False and len(canal.de("enviar_dm_comentario")) == 1
    assert procesar.reintentar(base, cid, AHORA) is False


def test_si_el_proceso_muere_al_enviar_no_se_repite(base, canal):
    cid = antiguo(base, 1)
    with base:  # quedó así: tomado y sin resultado
        base.execute("UPDATE comentarios SET motivo = 'antiguo_enviando', dm_texto_id = 1 WHERE id = ?", (cid,))
    antiguo(base, 2, persona=fila(base, cid)["user_id"].removeprefix("perfil:"), post="perfil:700")
    assert atender(base, canal) is False and canal.llamadas == []


def test_parada_del_perfil_sale_y_el_comentario_vuelve(base, canal):
    canal.poner("responder_comentario", ParadaCanal("captcha", sin_enviar=True))
    cid = antiguo(base, 1)
    with pytest.raises(ParadaCanal):
        atender(base, canal)
    assert fila(base, cid)["motivo"] == "anterior"


def test_perfil_parado_no_atiende_lo_antiguo(base, canal):
    with base:
        base.execute("UPDATE estado_bot SET modo = 'frenado' WHERE id = 2")
    antiguo(base, 1)
    assert atender(base, canal) is False and canal.llamadas == []


# ---------------------------------------------------------------- chats de Messenger


def chat(conn, numero: str, mensajes: list[tuple[bool, str]], resultado=None):
    """Un chat leído en la primera lectura de la bandeja: los mensajes de la persona guardados con `procesado = 1`, con
    la firma de verdad (`chat.firmas`), y `ultimo_visto` = la firma del último mensaje del chat."""
    lista = [Mensaje(propio, texto) for propio, texto in mensajes]
    fs = firmas(numero, lista)
    uid = f"perfil:{numero}"
    with conn:
        conn.execute("INSERT INTO contactos (user_id, usuario, origen, plataforma, resultado, ultimo_visto) VALUES "
                     "(?, ?, 'mensaje', ?, ?, ?)", (uid, f"Persona {numero}", PLATAFORMA, resultado, fs[-1]))
        for m, f in zip(lista, fs, strict=True):
            if not m.propio:
                conn.execute("INSERT INTO mensajes (user_id, de, texto, creado_en, procesado, mid, plataforma) "
                             "VALUES (?, 'persona', ?, ?, 1, ?, ?)", (uid, m.texto, LEIDO, f"perfil:{f}", PLATAFORMA))
    return uid


def test_chat_sin_contestar_con_palabra_recibe_la_informacion(base, canal):
    uid = chat(base, "301", [(False, "Hola"), (False, "quiero info")])
    assert atender(base, canal) is True
    assert canal.de("enviar_mensaje") == [(uid, canal.enviados[0][1])]
    assert LANDING in canal.enviados[0][1]
    k = base.execute("SELECT resultado FROM contactos WHERE user_id = ?", (uid,)).fetchone()
    assert k["resultado"] == "info"
    assert base.execute("SELECT clase FROM mensajes WHERE user_id = ? AND de = 'bot'", (uid,)).fetchone()[0] == "antigua"
    assert antiguos.enviados_24h(base, AHORA) == 1
    assert atender(base, canal) is False  # una sola vez


def test_chat_sin_regla_de_24_horas(base, canal):
    chat(base, "301", [(False, "Ventas")])
    assert atender(base, canal, AHORA + timedelta(days=30)) is True


def test_chat_contestado_no_entra(base, canal):
    chat(base, "301", [(False, "info"), (True, "Te escribo ahora")])
    assert atender(base, canal) is False and canal.llamadas == []


def test_chat_la_palabra_en_los_ultimos_seguidos(base, canal):
    chat(base, "301", [(True, "Hola, ¿en qué te ayudo?"), (False, "ventas"), (False, "hola?"), (False, "??")])
    assert atender(base, canal) is True


def test_chat_la_palabra_antes_de_nuestra_respuesta_no_cuenta(base, canal):
    chat(base, "301", [(False, "info"), (True, "Te paso el enlace"), (False, "gracias")])
    assert atender(base, canal) is False and canal.llamadas == []


def test_chat_de_quien_ya_tuvo_dm_o_lo_atiende_el_equipo(base, canal):
    chat(base, "301", [(False, "info")], resultado="dm")
    uid = chat(base, "302", [(False, "info")])
    with base:
        base.execute("UPDATE contactos SET humano = 1 WHERE user_id = ?", (uid,))
    chat(base, "303", [(False, "info")])
    antiguo(base, 99, "hola", persona="1")  # crea la publicación
    with base:  # le llegó un DM por un comentario
        base.execute("INSERT INTO comentarios (id, post_id, user_id, texto, plataforma, recibido_en, estado, dm_en, "
                     "actualizado_en) VALUES ('perfil:500_9', 'perfil:500', 'perfil:303', 'x', ?, ?, 'completado', ?, "
                     "?)", (PLATAFORMA, LEIDO, LEIDO, LEIDO))
    assert atender(base, canal) is False and canal.llamadas == []


def test_chat_info_fuera_de_plazo_si_entra(base, canal):
    chat(base, "301", [(False, "Información por favor")], resultado="info_fuera_de_plazo")
    assert atender(base, canal) is True


def test_comentarios_antes_que_chats_y_una_persona_una_vez(base, canal):
    cid = antiguo(base, 1, persona="301")
    chat(base, "301", [(False, "info")])
    chat(base, "302", [(False, "info")])
    while ciclo(base, canal):
        pass
    assert [m for m, _ in canal.llamadas] == ["responder_comentario", "enviar_dm_comentario", "enviar_mensaje"]
    assert canal.de("enviar_dm_comentario")[0][0] == cid
    assert canal.de("enviar_mensaje")[0][0] == "perfil:302"


def test_chat_en_el_aire_nunca_se_repite(base, canal):
    canal.poner("enviar_mensaje", ErrorRed("enviar_mensaje: tras_enviar", quiza_enviado=True))
    uid = chat(base, "301", [(False, "info")])
    assert atender(base, canal) is True
    assert base.execute("SELECT resultado FROM contactos WHERE user_id = ?", (uid,)).fetchone()[0] == "info_incierta"
    assert atender(base, canal) is False


def test_chat_sin_enviar_una_vez_mas_y_despues_se_deja(base, canal):
    canal.poner("enviar_mensaje", ErrorRed("enviar_mensaje: antes_de_enviar", quiza_enviado=False))
    uid = chat(base, "301", [(False, "info")])
    atender(base, canal)
    assert base.execute("SELECT resultado FROM contactos WHERE user_id = ?", (uid,)).fetchone()[0] == \
        "info_antigua_reintentar"
    atender(base, canal)
    assert base.execute("SELECT resultado FROM contactos WHERE user_id = ?", (uid,)).fetchone()[0] == "info_error"
    assert atender(base, canal) is False and len(canal.de("enviar_mensaje")) == 2


def test_ultimos_seguidos_se_para_donde_no_se_puede_comprobar():
    lista = [Mensaje(False, "a"), Mensaje(True, "nuestro"), Mensaje(False, "b"), Mensaje(False, "c"),
             Mensaje(False, "d")]
    fs = firmas("1", lista)
    filas = [{"texto": m.texto, "mid": f"perfil:{f}"} for m, f in zip(lista, fs, strict=True) if not m.propio]
    # «b» va justo antes de «c», pero su anterior es nuestro: la firma de «c» lo confirma; la de «b» ya no deja
    # comprobar «a» (hay un mensaje nuestro en medio).
    assert antiguos.ultimos_seguidos("1", filas) == ["d", "c", "b"]
    solo = [Mensaje(False, "x"), Mensaje(False, "y")]
    fs = firmas("1", solo)
    assert antiguos.ultimos_seguidos("1", [{"texto": m.texto, "mid": f"perfil:{f}"}
                                           for m, f in zip(solo, fs, strict=True)]) == ["y", "x"]


# ---------------------------------------------------------------- con el cerebro y el agente falso


def test_cerebro_lo_nuevo_primero_lo_antiguo_despues_con_el_flujo_nuevo(conn, monkeypatch):
    """De punta a punta: tres comentarios antiguos con palabra (y uno sin ella) esperan en la base y, mientras salen,
    llega uno nuevo. Desde que el nuevo entra en la base, ningún antiguo sale antes que su DM. Los antiguos salen del
    más reciente al más viejo con el flujo nuevo (Plan 2.0, D4): respuesta pública, 5 s y el DM. Nadie recibe dos."""
    from agente_falso import CUENTA, comentario, montar

    from bot.perfil import bucle

    monkeypatch.setattr(alertas, "_enviar", lambda asunto, cuerpo, dest, adjunto=None: True)
    textos.sembrar(conn)
    config.guardar(conn, "landing", LANDING)
    config.guardar(conn, "perfil_modo_prueba", False)
    config.guardar(conn, "perfil_antiguos", True)
    inicio = AHORA + timedelta(days=10)
    _, agente, reloj = montar(conn, monkeypatch, inicio)
    post = "500"
    agente.publicaciones = [{"id": post, "url": f"https://www.facebook.com/{CUENTA}/posts/{post}", "tipo": "post"}]
    viejos = [antiguo(conn, 1, "Ventas", hace_dias=40), antiguo(conn, 2, "info porfa", hace_dias=12),
              antiguo(conn, 3, "VENTA", hace_dias=20)]
    sin_palabra = antiguo(conn, 4, "pilas compa", hace_dias=11)
    # En Facebook siguen ahí (la respuesta pública los busca en su publicación).
    agente.posts[post] = [comentario(str(n), str(9000 + n), inicio - timedelta(days=d), texto=t)
                          for n, d, t in ((1, 40, "Ventas"), (2, 12, "info porfa"), (3, 20, "VENTA"),
                                          (4, 11, "pilas compa"))]
    with conn:
        conn.execute("UPDATE publicaciones SET enlace = ?, activa = 1, primera_vez = ? WHERE id = 'perfil:500'",
                     (f"https://www.facebook.com/{CUENTA}/posts/{post}", iso(inicio)))

    def dormir(s):
        reloj.avanzar(s)
        agente.paso()
    c = bucle.Cerebro(conn, reloj=reloj, dormir=dormir, rng=random.Random(7), sondeo_s=2)

    def correr(minutos):
        fin = reloj() + timedelta(minutes=minutos)
        while reloj() < fin:
            agente.latir_si_toca()
            reloj.avanzar(c.vuelta())
            agente.paso()

    correr(1)
    assert len([v for v in viejos if fila(conn, v)["dm_en"]]) == 1  # sin nada nuevo, sale el primer antiguo
    agente.posts[post].append(comentario("77", "555", reloj()))
    correr(30)

    filas = {f["id"]: f for f in conn.execute("SELECT * FROM comentarios")}
    nuevo = filas["perfil:500_77"]
    assert nuevo["estado"] == "completado" and nuevo["publica_en"]
    for v in viejos:
        assert filas[v]["estado"] == "completado" and filas[v]["publica_en"] and filas[v]["dm_en"]
        assert datetime_de(filas[v]["dm_en"]) - datetime_de(filas[v]["publica_en"]) >= timedelta(seconds=5)
    assert (filas[sin_palabra]["estado"], filas[sin_palabra]["motivo"]) == ("saltado", "anterior")
    # Ningún antiguo sale entre que el nuevo entra en la base y su DM.
    assert not [v for v in viejos if nuevo["recibido_en"] <= filas[v]["dm_en"] <= nuevo["dm_en"]]
    # Del más reciente al más viejo (12, 20 y 40 días), con la pausa de «Cada cuánto escribe» (mínimo 30 s).
    orden = sorted(viejos, key=lambda v: filas[v]["dm_en"])
    assert orden == [viejos[1], viejos[2], viejos[0]]
    momentos = sorted([datetime_de(filas[v]["dm_en"]) for v in viejos] + [datetime_de(nuevo["dm_en"])])
    assert all(b - a >= timedelta(seconds=30) for a, b in zip(momentos, momentos[1:], strict=False))
    assert sorted(agente.respuestas) == ["1", "2", "3", "77"]  # una respuesta pública a cada uno
    assert all(len(r) == 1 for r in agente.respuestas.values())
    for numero in ("9001", "9002", "9003", "555"):
        assert sum(1 for m in agente.chats.get(numero, []) if m["propio"]) == 1
    assert agente.chats.get("9004") is None


def datetime_de(texto):
    from datetime import datetime

    return datetime.fromisoformat(texto)


# ---------------------------------------------------------------- panel


def test_ajustes_del_perfil_guardan_lo_antiguo(conn):
    from test_panel_perfil import CLAVE, entrar, nuevo_cliente, perfil

    assert (config.leer(conn, "perfil_antiguos"), config.leer(conn, "perfil_antiguos_dia")) == (False, 50)
    assert config.leer(conn, "perfil_palabras_antiguos") == ["ventas", "venta", "info", "información"]
    (config.carpeta_datos() / ".env").write_text(f"PANEL_CONTRASENA={CLAVE}\n", encoding="utf-8")
    c = nuevo_cliente()
    assert entrar(c).status_code == 303
    html = perfil(c).get("/ajustes").text
    assert 'name="perfil_antiguos"' in html and 'name="perfil_antiguos_dia" value="50"' in html
    r = c.post("/ajustes/perfil", data={"perfil_tope_diario_dm": "500", "perfil_antiguos": "1",
                                        "perfil_antiguos_dia": "10", "perfil_palabras_antiguos": "Ventas\nInfo\n"})
    assert r.status_code == 200, r.text
    assert config.leer(conn, "perfil_antiguos") is True and config.leer(conn, "perfil_antiguos_dia") == 10
    assert config.leer(conn, "perfil_palabras_antiguos") == ["Ventas", "Info"]
    assert config.leer(conn, "palabras_clave") == ["Salvaje"]
    for dia in ("0", "201", "muchos"):
        r = c.post("/ajustes/perfil", data={"perfil_tope_diario_dm": "500", "perfil_antiguos_dia": dia})
        assert r.status_code == 400 and "mensajes antiguos al día" in r.text
    r = c.post("/ajustes/perfil", data={"perfil_tope_diario_dm": "500", "perfil_palabras_antiguos": ""})
    assert r.status_code == 400 and "Palabras para lo antiguo: hace falta" in r.text
    assert config.leer(conn, "perfil_antiguos_dia") == 10
    # Sin la casilla, se apaga.
    r = c.post("/ajustes/perfil", data={"perfil_tope_diario_dm": "500"})
    assert r.status_code == 200 and config.leer(conn, "perfil_antiguos") is False


# ---------------------------------------------------------------- revisión (huecos de cobertura)

from bot.graph import GraphError  # noqa: E402

LIMITE = GraphError("límite", 400, 613)
PERMISOS = GraphError("permisos", 403, 10)


def test_persona_con_comentario_en_la_cola_que_aun_no_toca_no_entra(base, canal):
    antiguo(base, 1, persona="555")
    with base:
        base.execute("INSERT INTO comentarios (id, post_id, user_id, texto, plataforma, recibido_en, estado, "
                     "listo_desde, actualizado_en) VALUES ('perfil:500_77', 'perfil:500', 'perfil:555', 'info', ?, ?, "
                     "'reintentar', ?, ?)", (PLATAFORMA, iso(AHORA), iso(AHORA + timedelta(minutes=5)), iso(AHORA)))
    assert atender(base, canal) is False and canal.llamadas == []


@pytest.mark.parametrize("error", [LIMITE, PERMISOS], ids=["limite", "permisos"])
def test_limite_o_permisos_vuelve_a_esperar_y_para_el_perfil(base, canal, error):
    canal.poner("responder_comentario", error)
    cid = antiguo(base, 1)
    assert atender(base, canal) is True
    c = fila(base, cid)
    # El freno es del perfil, no del comentario: vuelve a lo antiguo sin gastar intento (auditoría del 15 dic).
    assert (c["estado"], c["motivo"], c["dm_texto_id"], c["intentos"]) == ("saltado", "anterior", None, 0)
    assert base.execute("SELECT modo FROM estado_bot WHERE id = 2").fetchone()[0] != "activo"
    assert atender(base, canal) is False and len(canal.de("responder_comentario")) == 1
    assert canal.de("enviar_dm_comentario") == [] and antiguos.enviados_24h(base, AHORA) == 0


def test_un_5xx_queda_en_el_aire(base, canal):
    canal.poner("enviar_dm_comentario", GraphError("caído", 503))
    cid = antiguo(base, 1)
    ciclo(base, canal)
    assert (fila(base, cid)["estado"], fila(base, cid)["motivo"]) == ("completado", "dm_incierto")


def test_cerrado_tras_pulsar_deja_escrito_y_no_sale_otro(base, canal):
    canal.poner("enviar_dm_comentario", ErrorPerfil("destinatario_restringido", "perfil/cerrado_tras_pulsar"))
    cid = antiguo(base, 1, persona="42")
    antiguo(base, 2, persona="42", post="perfil:700", hace_dias=30)
    assert ciclo(base, canal) is True
    c = fila(base, cid)
    assert (c["estado"], c["motivo"]) == ("completado", procesar.NO_ACEPTA_DM) and c["dm_texto_id"] is not None
    assert ciclo(base, canal) is False and len(canal.de("enviar_dm_comentario")) == 1


def test_parada_que_quiza_salio_no_se_repite_y_cuenta(base, canal):
    canal.poner("responder_comentario", ParadaCanal("captcha", sin_enviar=False))
    cid = antiguo(base, 1)
    with pytest.raises(ParadaCanal):
        atender(base, canal)
    assert fila(base, cid)["estado"] == procesar.PUBLICA_ENVIADA  # la pública nunca se repite; falta el DM
    assert antiguos.enviados_24h(base, AHORA) == 1


def test_alias_que_pasa_a_numero(base, canal):
    canal.poner("enviar_dm_comentario", {"recipient_id": "perfil:77", "message_id": "x"})
    a = antiguo(base, 1, persona="u:ana")
    b = antiguo(base, 2, "Ventas", persona="u:ana", post="perfil:700", hace_dias=30)
    assert ciclo(base, canal) is True
    assert fila(base, a)["user_id"] == "perfil:77"
    assert fila(base, b)["motivo"] == "ya_atendido"  # su otro comentario antiguo ya no entra
    assert base.execute("SELECT resultado FROM contactos WHERE user_id = 'perfil:77'").fetchone()[0] == "dm"
    assert ciclo(base, canal) is False and len(canal.de("enviar_dm_comentario")) == 1


def test_cuenta_propia_humano_y_dm_incierto_en_otra_no_entran(base, canal):
    antiguo(base, 1, persona=canal.page_id.removeprefix("perfil:"))
    antiguo(base, 2, persona="60")
    antiguo(base, 3, persona="61")
    antiguo(base, 4, "hola", persona="62", post="perfil:700")
    with base:
        base.execute("INSERT INTO contactos (user_id, usuario, humano, plataforma) VALUES ('perfil:60', 'X', 1, ?)",
                     (PLATAFORMA,))
        base.execute("UPDATE comentarios SET estado = 'fallido', motivo = 'dm_incierto' WHERE id = 'perfil:700_4'")
        base.execute("UPDATE comentarios SET user_id = 'perfil:61' WHERE id = 'perfil:700_4'")
    assert atender(base, canal) is False and canal.llamadas == []


def test_antiguo_enviando_sin_dm_texto_id_tambien_frena(base, canal):
    antiguo(base, 1, persona="42")
    antiguo(base, 2, "hola", persona="42", post="perfil:700")
    with base:
        base.execute("UPDATE comentarios SET motivo = 'antiguo_enviando' WHERE id = 'perfil:700_2'")
    assert atender(base, canal) is False


def test_cortacircuitos_abierto_no_atiende(base, canal, monkeypatch):
    monkeypatch.setattr(procesar, "circuito_abierto", lambda conn, ahora, canal=None: AHORA + timedelta(minutes=5))
    antiguo(base, 1)
    assert atender(base, canal) is False and canal.llamadas == []


def test_tope_diario_cuenta_comentarios_y_chats_juntos(base, canal):
    config.guardar(base, "perfil_antiguos_dia", 1)
    antiguo(base, 1)
    chat(base, "301", [(False, "info")])
    while ciclo(base, canal):
        pass
    assert [m for m, _ in canal.llamadas] == ["responder_comentario", "enviar_dm_comentario"]


def test_chat_con_mensaje_del_bot_despues_no_entra(base, canal):
    uid = chat(base, "301", [(False, "info")])
    with base:
        base.execute("INSERT INTO mensajes (user_id, de, texto, creado_en, procesado, plataforma) VALUES "
                     "(?, 'bot', 'hola', ?, 1, ?)", (uid, LEIDO, PLATAFORMA))
    assert atender(base, canal) is False and canal.llamadas == []


def test_chat_con_mensaje_sin_revisar_no_entra(base, canal):
    uid = chat(base, "301", [(False, "info")])
    with base:
        base.execute("UPDATE mensajes SET procesado = 0 WHERE user_id = ?", (uid,))
    assert antiguos.siguiente_chat(base, procesar._cfg(base, PERFIL)) is None


def test_chat_con_insulto_entra(base, canal):
    """Plan 2.0 (P5): sin filtro de palabras ofensivas."""
    chat(base, "301", [(False, "info pendejo")])
    assert atender(base, canal) is True and canal.de("enviar_mensaje")


def test_chat_con_modo_de_prueba_solo_usuarios_de_prueba(base, canal):
    config.guardar(base, "perfil_modo_prueba", True)
    config.guardar(base, "perfil_usuarios_prueba", ["302"])
    chat(base, "301", [(False, "info")])
    chat(base, "302", [(False, "info")])
    while atender(base, canal):
        pass
    assert [a[0] for a in canal.de("enviar_mensaje")] == ["perfil:302"]


@pytest.mark.parametrize(("error", "queda"), [
    (ErrorPerfil("destinatario_restringido", "perfil/cerrado"), "info_error"),
    (LIMITE, None),
], ids=["cerrado", "limite"])
def test_chat_errores_claros(base, canal, error, queda):
    canal.poner("enviar_mensaje", error)
    uid = chat(base, "301", [(False, "info")])
    atender(base, canal)
    assert base.execute("SELECT resultado FROM contactos WHERE user_id = ?", (uid,)).fetchone()[0] == queda


def test_chat_no_empezado_vuelve_a_lo_de_antes(base, canal):
    e = ErrorRed("enviar_mensaje: no_empezado", quiza_enviado=False)
    e.no_empezado = True
    canal.poner("enviar_mensaje", e)
    uid = chat(base, "301", [(False, "info")], resultado="desborde")
    atender(base, canal)
    assert base.execute("SELECT resultado FROM contactos WHERE user_id = ?", (uid,)).fetchone()[0] == "desborde"


def test_informacion_antigua_cortada_no_se_repite_aunque_escriba(base, canal):
    """Revisión: el proceso murió a mitad de la información antigua. Si la persona escribe después, §36 no puede
    mandársela otra vez; y a los 10 min se da por incierta (nunca se repite)."""
    uid = chat(base, "301", [(False, "info")], resultado=antiguos.INFO_ENVIANDO)
    with base:
        base.execute("UPDATE contactos SET contactado_en = ? WHERE user_id = ?", (iso(AHORA), uid))
        base.execute("INSERT INTO mensajes (user_id, de, texto, creado_en, procesado, mid, plataforma) VALUES "
                     "(?, 'persona', 'gracias', ?, 0, 'perfil:nuevo1', ?)", (uid, iso(AHORA), PLATAFORMA))
    procesar.procesar_mensajes(base, canal, AHORA, canal=PERFIL)
    assert canal.de("enviar_mensaje") == []
    procesar.confirmaciones_colgadas(base, AHORA + timedelta(minutes=11), PERFIL)
    assert base.execute("SELECT resultado FROM contactos WHERE user_id = ?", (uid,)).fetchone()[0] == "info_incierta"


def test_dm_antiguo_cortado_pasa_a_en_el_aire_con_aviso(base, canal):
    cid = antiguo(base, 1)
    with base:
        base.execute("UPDATE comentarios SET motivo = 'antiguo_enviando', dm_texto_id = 1, actualizado_en = ? "
                     "WHERE id = ?", (iso(AHORA), cid))
    procesar.confirmaciones_colgadas(base, AHORA + timedelta(minutes=5), PERFIL)
    assert fila(base, cid)["motivo"] == "antiguo_enviando"
    procesar.confirmaciones_colgadas(base, AHORA + timedelta(minutes=11), PERFIL)
    assert (fila(base, cid)["estado"], fila(base, cid)["motivo"]) == ("fallido", "dm_incierto")
    assert base.execute("SELECT 1 FROM eventos WHERE tipo = 'atencion'").fetchone()


# ---------------------------------------------------------------- auditoría del 15 dic (puntos 2 a 6)


def test_sin_landing_en_el_dm_los_chats_siguen_y_se_avisa_una_vez(base, canal):
    """Punto 2: un comentario cuyo DM no se puede preparar no frena lo demás ni se queda callado."""
    with base:
        base.execute("UPDATE textos SET contenido = 'Hola {nombre}, te paso la información' WHERE tipo = 'dm'")
    cid = antiguo(base, 1)
    chat(base, "301", [(False, "info")])
    assert atender(base, canal) is True
    assert [m for m, _ in canal.llamadas] == ["enviar_mensaje"]
    assert (fila(base, cid)["motivo"], fila(base, cid)["intentos"]) == ("anterior", 0)
    assert atender(base, canal, AHORA + timedelta(minutes=5)) is False
    avisos = base.execute("SELECT detalle FROM eventos WHERE tipo = 'falta_texto'").fetchall()
    assert len(avisos) == 1 and "{landing}" in avisos[0][0]


def test_el_tope_cuenta_tambien_lo_que_quedo_en_el_aire(base, canal):
    """Punto 3: con todo «en el aire», el tope de lo antiguo frena igual."""
    config.guardar(base, "perfil_antiguos_dia", 2)
    canal.poner("enviar_dm_comentario", ErrorRed("enviar_dm: tras_enviar", quiza_enviado=True))
    for n in range(1, 6):
        antiguo(base, n, hace_dias=n)
    while ciclo(base, canal):
        pass
    assert len(canal.de("enviar_dm_comentario")) == 2
    assert antiguos.enviados_24h(base, AHORA) == 2


def test_lo_que_seguro_no_salio_no_cuenta_para_el_tope(base, canal):
    config.guardar(base, "perfil_antiguos_dia", 1)
    canal.poner("responder_comentario", {"existe": False}, {"id": "r"})  # el primero ya no existe: nada sale
    uno = antiguo(base, 1, hace_dias=1)
    otro = antiguo(base, 2, hace_dias=2)
    assert ciclo(base, canal) and ciclo(base, canal)
    assert fila(base, uno)["motivo"] == procesar.NO_EXISTE and fila(base, otro)["estado"] == "completado"
    assert antiguos.enviados_24h(base, AHORA) == 1


def test_tres_frenos_no_pierden_el_comentario(base, canal):
    """Punto 4: el límite de Facebook no gasta los intentos del comentario."""
    canal.poner("responder_comentario", LIMITE, LIMITE, LIMITE, {"id": "r"})
    cid = antiguo(base, 1)
    for _ in range(3):
        assert atender(base, canal) is True
        perfil_activo(base)  # la persona reanuda tras cada freno
    assert fila(base, cid)["motivo"] == "anterior"
    assert ciclo(base, canal) is True
    assert fila(base, cid)["estado"] == "completado" and fila(base, cid)["publica_en"]


@pytest.mark.parametrize("error", [ErrorPerfil("destinatario_restringido", "perfil/cerrado"),
                                   ErrorRed("enviar_dm: antes_de_enviar", quiza_enviado=False)],
                         ids=["no_deja", "dos_fallos"])
def test_no_se_insiste_por_otro_comentario(base, canal, error):
    """Punto 5: a quien Facebook no deja escribir (o cuyo DM ya falló) no se le intenta por sus otros comentarios."""
    canal.poner("enviar_dm_comentario", error)
    for n, post in enumerate(("perfil:500", "perfil:700", "perfil:800"), start=1):
        antiguo(base, n, persona="42", post=post, hace_dias=n)
    momento = AHORA
    while ciclo(base, canal, momento):
        momento += timedelta(minutes=10)
        procesar.procesar_lote(base, canal, momento, random.Random(1), maximo=1, canal=PERFIL)  # el reintento
    # Cerrado: 1 intento. Sin enviar: el intento y el reintento a los 5 min del primer comentario, y nada más.
    assert len(canal.de("enviar_dm_comentario")) == (1 if isinstance(error, ErrorPerfil) else 2)
    assert len(canal.de("responder_comentario")) == 1
    assert base.execute("SELECT COUNT(*) FROM comentarios WHERE user_id = 'perfil:42' AND motivo = 'anterior'"
                        ).fetchone()[0] == 2


def test_el_registro_explica_lo_antiguo(conn):
    """Punto 6: el Registro enseña textos, no códigos, y el evento `antiguo` tiene nombre."""
    from test_panel_perfil import CLAVE, entrar, meter, nuevo_cliente, perfil

    from panel import admin

    (config.carpeta_datos() / ".env").write_text(f"PANEL_CONTRASENA={CLAVE}\n", encoding="utf-8")
    c = nuevo_cliente()
    assert entrar(c).status_code == 303
    meter(conn, "1", "anaantigua", plataforma="facebook_perfil", estado="completado", motivo="antiguo")
    meter(conn, "2", "pepeantiguo", plataforma="facebook_perfil", estado="saltado", motivo="antiguo_no_enviado")
    html = perfil(c).get("/registro").text
    assert "sin respuesta en el comentario" in html and "Facebook no deja escribirle por privado" in html
    assert "antiguo_no_enviado" not in html
    assert "antiguo" in admin.EVENTOS


def test_confirmacion_sin_texto_activo_no_frena_lo_antiguo(base, canal):
    """CONTRATOS §43.5: un lead que espera `confirmar_numero` sin ningún texto activo de ese tipo no puede salir (se
    queda «pendiente» hasta 24 h). Antes frenaba todo lo antiguo ese tiempo."""
    cid = antiguo(base, 1)
    with base:
        base.execute("INSERT INTO leads (user_id, usuario, telefono, creado_en, confirmacion, plataforma) "
                     "VALUES ('perfil:1', 'X', '8015551234', ?, 'pendiente', ?)", (iso(AHORA), PLATAFORMA))
        base.execute("UPDATE textos SET activo = 0 WHERE tipo = 'confirmar_numero'")
    assert not antiguos.hay_nuevo(base, AHORA)
    assert ciclo(base, canal) is True
    assert [a[0] for a in canal.de("enviar_dm_comentario")] == [cid]
