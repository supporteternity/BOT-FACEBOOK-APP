"""`PerfilRemoto` y las reglas de entrega (DISENO-PERFIL.md §2.7; CONTRATOS §9.3): vencimientos, carreras, resultados
tardíos, arranque con trabajos colgados y cómo cada resultado llega a `procesar`."""

import json
import random
from datetime import UTC, datetime

import pytest
from agente_falso import CUENTA, comentario, montar

from bot import config, procesar, textos
from bot.canal import PERFIL, ErrorPerfil, ParadaCanal
from bot.graph import ErrorRed
from bot.perfil import bucle, trabajos
from bot.perfil.remoto import PerfilRemoto, interpretar, marca
from bot.ritmo import iso

INICIO = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)
POST = "500"


@pytest.fixture
def vps(conn, monkeypatch):
    cliente, agente, reloj = montar(conn, monkeypatch, INICIO)
    agente.latido()
    return cliente, agente, reloj


def remoto(conn, reloj, agente=None, rng=None):
    def dormir(s):
        reloj.avanzar(s)
        if agente is not None:
            agente.paso()
    return PerfilRemoto(conn, CUENTA, reloj=reloj, dormir=dormir, rng=rng or random.Random(1), sondeo_s=2)


def comentario_perfil(conn, numero="1", persona="777", post=POST, estado="pendiente", motivo=None, momento=INICIO):
    cid = f"perfil:{post}_{numero}"
    with conn:
        conn.execute("INSERT OR IGNORE INTO publicaciones (id, primera_vez, activa, plataforma) VALUES (?, ?, 1, ?)",
                     (f"perfil:{post}", iso(momento), PERFIL.plataforma))
        conn.execute("INSERT INTO comentarios (id, post_id, user_id, nombre, texto, plataforma, comentado_en, "
                     "recibido_en, estado, motivo, actualizado_en) VALUES (?, ?, ?, 'Ana López', 'info', ?, ?, ?, ?, ?, "
                     "?)", (cid, f"perfil:{post}", f"perfil:{persona}", PERFIL.plataforma, iso(momento), iso(momento),
                            estado, motivo, iso(momento)))
    return cid


# ---------------------------------------------------------------- vencimientos


def test_sin_entregar_al_vencer_se_cancela_y_es_seguro(conn, vps):
    _, _, reloj = vps
    r = remoto(conn, reloj)  # nadie pide trabajos
    with pytest.raises(ErrorRed) as e:
        r.encargar("enviar_dm", {"numero": "1"}, trabajos.PLAZO_DM)
    assert e.value.quiza_enviado is False
    assert trabajos.leer(conn, r.ultimo[0])["estado"] == "cancelado"


def test_entregado_sin_resultado_al_vencer_caduca_y_es_incierto(conn, vps):
    _, agente, reloj = vps
    agente.cortar("enviar_dm", 1)
    cid = comentario_perfil(conn)
    r = remoto(conn, reloj, agente)
    with pytest.raises(ErrorRed) as e:
        r.enviar_dm_comentario(cid, "Hola")
    assert e.value.quiza_enviado is True
    assert trabajos.leer(conn, r.ultimo[0])["estado"] == "caducado"
    assert agente.mensajes_con("777", marca(POST)) == 0  # sin marca en el texto: «Hola»
    assert len(agente.chats["777"]) == 1  # se hizo en Facebook


def test_carrera_vencer_antes_de_entregar(conn, vps):
    _, agente, reloj = vps
    tid = trabajos.crear(conn, "enviar_dm", {}, reloj(), trabajos.PLAZO_DM)
    reloj.avanzar(180)
    assert trabajos.vencer(conn, tid, reloj()) == "cancelado"
    assert agente.pedir() is None  # ya no se entrega
    assert trabajos.leer(conn, tid)["estado"] == "cancelado"


def test_carrera_entregar_antes_de_vencer(conn, vps):
    _, agente, reloj = vps
    tid = trabajos.crear(conn, "enviar_dm", {}, reloj(), trabajos.PLAZO_DM)
    reloj.avanzar(90)  # §15.11: un DM se entrega con al menos 85 s de plazo
    assert agente.pedir()["id"] == tid
    reloj.avanzar(91)
    assert trabajos.vencer(conn, tid, reloj()) == "caducado"  # nunca «cancelado» si ya se entregó
    assert trabajos.vencer(conn, tid, reloj()) == "caducado"


def test_resultado_que_llega_justo_al_vencer_vale(conn, vps):
    _, agente, reloj = vps
    tid = trabajos.crear(conn, "enviar_dm", {}, reloj(), trabajos.PLAZO_DM)
    agente.pedir()
    reloj.avanzar(181)
    assert agente.devolver(tid, {"ok": True, "message_id": "m"}) == 200  # antes de que el VPS lo dé por caducado
    assert trabajos.vencer(conn, tid, reloj()) == "hecho"


def test_resultado_tardio_no_cambia_la_fila_del_comentario(conn, vps):
    _, agente, reloj = vps
    agente.cortar("enviar_dm", 1)
    cid = comentario_perfil(conn)
    agente.posts[POST] = [comentario("1", "777", INICIO)]  # §44.5 b: está en su publicación
    r = remoto(conn, reloj, agente)
    textos.sembrar(conn)
    config.guardar(conn, "landing", "https://salvaje.example/info")
    with conn:
        conn.execute("UPDATE estado_bot SET modo = 'activo' WHERE id = 2")
    config.guardar(conn, "perfil_modo_prueba", False)
    estado = procesar.procesar_comentario(conn, r, cid, reloj(), random.Random(1), PERFIL)
    assert estado == "reintentar"
    fila = conn.execute("SELECT * FROM comentarios WHERE id = ?", (cid,)).fetchone()
    tid = agente.perdidos[0][0]
    # Ahora llega el resultado perdido: se guarda (tarde) y la fila no cambia.
    assert agente.devolver(tid, {"ok": True, "recipient_id": "perfil:777", "message_id": "x"}) == 200
    assert trabajos.leer(conn, tid)["tarde"] == 1
    assert dict(conn.execute("SELECT * FROM comentarios WHERE id = ?", (cid,)).fetchone()) == dict(fila)
    assert fila["motivo"] == procesar.DM_INCIERTO


def test_al_arrancar_pendiente_se_cancela_y_entregado_caduca(conn, vps):
    _, agente, reloj = vps
    cid = comentario_perfil(conn, estado="reintentar", motivo=procesar.DM_INCIERTO)
    entregado = trabajos.crear(conn, "enviar_dm", {}, reloj(), trabajos.PLAZO_DM, cid)
    assert agente.pedir()["id"] == entregado
    hecho = trabajos.crear(conn, "leer_bandeja", {}, reloj(), trabajos.PLAZO_LECTURA)
    assert agente.pedir()["id"] == hecho
    assert agente.devolver(hecho, {"ok": True, "chats": []}) == 200
    pendiente = trabajos.crear(conn, "responder", {}, reloj(), trabajos.PLAZO_RESPUESTA)
    assert bucle.arrancar(conn, reloj()) == (1, 1)
    estados = {t: trabajos.leer(conn, t)["estado"] for t in (pendiente, entregado, hecho)}
    assert estados == {pendiente: "cancelado", entregado: "caducado", hecho: "hecho"}
    # Las marcas de los comentarios no se tocan.
    assert conn.execute("SELECT motivo FROM comentarios WHERE id = ?", (cid,)).fetchone()[0] == procesar.DM_INCIERTO
    assert agente.pedir() is None


# ---------------------------------------------------------------- resultado → excepción


@pytest.mark.parametrize("tipo,resultado,clase,quiza", [
    ("enviar_dm", {"error": "antes_de_enviar"}, ErrorRed, False),
    ("enviar_dm", {"error": "no_empezado"}, ErrorRed, False),
    ("enviar_dm", {"error": "tras_enviar"}, ErrorRed, True),
    ("enviar_dm", {"error": "ya_empezado"}, ErrorRed, True),
    ("responder", {"error": "tras_enviar"}, ErrorRed, True),
    ("enviar_dm", {"rarisimo": 1}, ErrorRed, True),  # escribe: sin saberlo, incierto
    ("leer_bandeja", {"rarisimo": 1}, ErrorRed, False),
    ("enviar_dm", {"error": "parada", "clase": "captcha", "sin_enviar": True}, ParadaCanal, False),
    ("enviar_dm", {"error": "parada", "clase": "demasiado_rapido"}, ParadaCanal, True),
])
def test_interpretar_errores_de_red_y_paradas(tipo, resultado, clase, quiza):
    with pytest.raises(clase) as e:
        interpretar(tipo, resultado)
    assert type(e.value) is clase
    assert e.value.quiza_enviado is quiza


@pytest.mark.parametrize("error,clase,codigo", [("cerrado", "destinatario_restringido", "perfil/cerrado"),
                                                ("chat_sin_confirmar", "destinatario_restringido",
                                                 "perfil/chat_sin_confirmar"),
                                                ("no_disponible", "no_respondible", "perfil/no_disponible")])
def test_interpretar_errores_del_perfil(error, clase, codigo):
    with pytest.raises(ErrorPerfil) as e:
        interpretar("enviar_dm", {"error": error})
    assert e.value.clase == clase and e.value.codigo == codigo


def test_cerrado_tras_pulsar_lleva_su_codigo():
    """CONTRATOS §29: el VPS distingue el «cerrado» que salió después de pulsar Intro (ya se le escribió)."""
    from bot.perfil.remoto import pudo_salir
    with pytest.raises(ErrorPerfil) as e:
        interpretar("enviar_dm", {"error": "cerrado", "detalle": "tras_pulsar"})
    assert e.value.clase == "destinatario_restringido" and e.value.codigo == "perfil/cerrado_tras_pulsar"
    assert pudo_salir({"error": "cerrado", "detalle": "tras_pulsar"}) is True
    assert pudo_salir({"error": "cerrado"}) is False


def test_parada_contenido_es_una_parada_con_su_clase():
    with pytest.raises(ParadaCanal) as e:
        interpretar("enviar_dm", {"error": "parada", "clase": "contenido", "sin_enviar": False})
    assert e.value.clase_parada == "contenido"


def test_otra_publicacion_no_salio_y_lleva_su_marca():
    """CONTRATOS §45: nada escrito → `quiza_enviado = False` y `otra_publicacion` (procesar no manda el DM)."""
    with pytest.raises(ErrorRed) as e:
        interpretar("responder", {"error": "otra_publicacion", "detalle": "la página era otra"})
    assert e.value.quiza_enviado is False and e.value.otra_publicacion is True
    assert not getattr(e.value, "sin_caja", False)


def test_sin_caja_llega_como_sin_caja_y_no_como_resultado_no_valido():
    """contracts/agente-vps.md: `sin_caja` → nada publicado (`quiza_enviado = False`) y su marca, para que procesar
    deje `publica_fallida` y mande el DM. Antes faltaba en ERRORES y llegaba como «resultado no válido» (incierto)."""
    with pytest.raises(ErrorRed) as e:
        interpretar("responder", {"error": "sin_caja", "detalle": "ni caja ni @mención"})
    assert e.value.quiza_enviado is False and e.value.sin_caja is True
    assert "no válido" not in str(e.value)


def test_ok_devuelve_los_datos():
    assert interpretar("comprobar_sesion", {"ok": True, "cuenta_id": "1", "sesion": True}) == {"cuenta_id": "1",
                                                                                               "sesion": True}


# ---------------------------------------------------------------- métodos


def test_datos_del_dm_llevan_numero_marca_y_cuenta(conn, vps):
    _, agente, reloj = vps
    cid = comentario_perfil(conn, numero="42", persona="777")
    r = remoto(conn, reloj, agente)
    salida = r.enviar_dm_comentario(cid, "Hola, mira https://x.example/?utm_content=perfil-500")
    datos = json.loads(trabajos.leer(conn, r.ultimo[0])["datos"])
    assert datos == {"numero": "777", "texto": "Hola, mira https://x.example/?utm_content=perfil-500",
                     "marca": "utm_content=perfil-500", "comentario_id": "42", "cuenta_id": CUENTA}
    assert salida["recipient_id"] == "perfil:777"


def test_id_de_comentario_raro_no_crea_trabajo(conn, vps):
    _, _, reloj = vps
    with pytest.raises(ErrorRed):
        remoto(conn, reloj).enviar_dm_comentario("perfil:abc", "Hola")
    assert conn.execute("SELECT COUNT(*) FROM trabajos_perfil").fetchone()[0] == 0


def test_dm_manda_el_chat_que_devolvio_el_agente_la_vez_siguiente(conn, vps):
    """contracts/agente-vps.md (`enviar_dm`): el primer DM a una persona va sin `chat`; el agente devuelve `chat` y el
    siguiente DM a esa persona lo lleva. Otra persona, sin `chat`."""
    _, agente, reloj = vps
    r = remoto(conn, reloj, agente)
    primero = comentario_perfil(conn, numero="1", persona="777", post="500")
    segundo = comentario_perfil(conn, numero="2", persona="777", post="501")
    otra = comentario_perfil(conn, numero="3", persona="888", post="500")
    for cid in (primero, segundo, otra):
        r.enviar_dm_comentario(cid, "Hola")
    assert agente.chats_pedidos == [None, "/messages/t/777/", None]
    assert "chat" not in json.loads(trabajos.leer(conn, r.ultimo[0])["datos"])


def test_chat_raro_del_agente_no_se_recuerda(conn, vps):
    _, agente, reloj = vps
    r = remoto(conn, reloj, agente)
    r._recordar_chat("perfil:777", {"chat": "https://evil.example/messages/t/1"})
    r._recordar_chat("perfil:777", {"chat": "/messages/t/abc"})
    assert r._chat_de("perfil:777") == {}
    r._recordar_chat("perfil:777", {"chat": "/messages/e2ee/t/9"})
    assert r._chat_de("perfil:777") == {"chat": "/messages/e2ee/t/9"}


def test_la_respuesta_publica_no_espera_nada(conn, vps):
    """Plan 2.0: la pública va antes del DM; ya no hay pausa entre el DM y la respuesta (quitado `_esperar_tras_dm`)."""
    _, agente, reloj = vps
    agente.posts[POST] = [comentario("1", "777", INICIO)]
    cid = comentario_perfil(conn)
    dormidos = []
    r = PerfilRemoto(conn, CUENTA, reloj=reloj, dormir=lambda s: (dormidos.append(s), reloj.avanzar(s), agente.paso()),
                     rng=random.Random(1), sondeo_s=2)
    r.enviar_dm_comentario(cid, "Hola")
    dormidos.clear()
    r.responder_comentario(cid, "Revisa tus mensajes")
    assert all(s == 2 for s in dormidos)  # solo el sondeo del trabajo, nada de 5–20 s


def test_me_gusta_nombre_y_comentario_existe_no_crean_trabajos(conn, vps):
    _, _, reloj = vps
    r = remoto(conn, reloj)
    assert r.me_gusta("x") is None and r.nombre_de("perfil:1") is None and r.comentario_existe("x") is True
    assert conn.execute("SELECT COUNT(*) FROM trabajos_perfil").fetchone()[0] == 0
    assert r.page_id == f"perfil:{CUENTA}"
