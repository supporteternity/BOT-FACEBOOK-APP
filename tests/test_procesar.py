"""Flujo de un comentario (CONTRATOS §2 y §5; portado de la lógica de hushreply src/handle.ts y
test/autoreply.test.ts) con el Graph falso: nada sale a internet."""

import random
import sqlite3
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from conftest import AHORA, PAGINA, meter_comentario
from graph_falso import OK, OK_DM, GraphFalso, error

from bot import alertas, config, db, freno, procesar, textos, webhook
from bot.ritmo import iso

POST, OTRO_POST = f"{PAGINA}_1", f"{PAGINA}_2"


@pytest.fixture
def correos(monkeypatch):
    enviados = []
    monkeypatch.setattr(alertas, "_enviar",
                        lambda asunto, cuerpo, dest, adjunto=None: enviados.append((asunto, cuerpo)) or True)
    return enviados


@pytest.fixture
def base(conn, correos):
    textos.sembrar(conn)
    config.guardar(conn, "modo_prueba", False)
    config.guardar(conn, "emails_alerta", ["dueno@salvaje.com"])
    return conn


@pytest.fixture
def falso():
    return GraphFalso()


def rng():
    return random.Random(1)


def fila(conn, cid):
    return conn.execute("SELECT * FROM comentarios WHERE id = ?", (cid,)).fetchone()


def modo(conn):
    return conn.execute("SELECT modo FROM estado_bot").fetchone()[0]


def eventos(conn, tipo):
    return conn.execute("SELECT COUNT(*) FROM eventos WHERE tipo = ?", (tipo,)).fetchone()[0]


def acciones(conn):
    return [tuple(f) for f in conn.execute("SELECT tipo, comentario_id, resultado FROM acciones ORDER BY id")]


def procesar_uno(conn, falso, cid, ahora=AHORA):
    return procesar.procesar_comentario(conn, falso.graph(), cid, ahora, rng())


# ---------------------------------------------------------------- camino feliz


def test_dm_bien_y_respuesta_publica(base, falso):
    meter_comentario(base, "c1", "Ana López")
    assert procesar_uno(base, falso, "c1") == "completado"
    assert [ll["clave"] for ll in falso.llamadas] == ["dm", "respuesta"]
    dm = falso.de("dm")[0]["cuerpo"]
    assert dm["recipient"] == {"comment_id": "c1"}
    texto = dm["message"]["text"]
    assert "Ana" in texto and "López" not in texto
    url = next(t for t in texto.split() if t.startswith("https://"))
    q = parse_qs(urlsplit(url).query)
    assert q["utm_source"] == ["facebook"] and q["utm_content"] == [POST] and q["utm_medium"] == ["dm"]
    publica = falso.de("respuesta")[0]["cuerpo"]["message"]
    assert publica in [textos.rellenar(t, "Ana", None) for t in textos.TEXTOS_DE_FABRICA["respuesta"]]
    c = fila(base, "c1")
    assert c["dm_en"] and c["publica_en"] and c["dm_texto_id"] and c["publica_texto_id"]
    assert c["motivo"] is None and c["codigo_error"] is None
    assert acciones(base) == [("dm", "c1", "ok"), ("respuesta", "c1", "ok")]
    assert base.execute("SELECT post_id, duracion_ms FROM acciones").fetchone()[0] == POST
    # El contacto queda con el PSID que devuelve Meta y la publicación de origen (para los leads por Messenger).
    k = base.execute("SELECT * FROM contactos WHERE user_id = 'psid-1'").fetchone()
    assert k["post_origen"] == POST and k["usuario"] == "Ana López" and k["contactado"] == 1


def test_me_gusta_opcional_y_su_fallo_no_importa(base, falso):
    config.guardar(base, "me_gusta", True)
    meter_comentario(base, "c1", "Ana")
    meter_comentario(base, "c2", "Luis")
    falso.poner("like", error(3), OK)
    assert procesar_uno(base, falso, "c1") == "completado"
    assert procesar_uno(base, falso, "c2") == "completado"
    assert len(falso.de("like")) == 2 and modo(base) == "activo"
    assert ("me_gusta", "c1", "permisos") in acciones(base) and ("me_gusta", "c2", "ok") in acciones(base)


def test_sin_me_gusta_no_hay_like(base, falso):
    meter_comentario(base, "c1", "Ana")
    procesar_uno(base, falso, "c1")
    assert falso.de("like") == []


# ---------------------------------------------------------------- el DM no se puede entregar


@pytest.mark.parametrize("respuesta", [error(10900), error(100, 2534025), error(100, 2534014), error(10903),
                                       error(551), error(None, 1893049), error(10, 2018108)])
def test_dm_no_entregable_respuesta_alternativa(base, falso, respuesta):
    meter_comentario(base, "c1", "Ana")
    falso.poner("dm", respuesta)
    assert procesar_uno(base, falso, "c1") == "completado_alt"
    publica = falso.de("respuesta")[0]["cuerpo"]["message"]
    assert publica in [textos.rellenar(t, "Ana", None) for t in textos.TEXTOS_DE_FABRICA["respuesta_alt"]]
    assert "revisa tus mensajes" not in publica.lower()
    c = fila(base, "c1")
    assert c["dm_en"] is None and c["codigo_error"] and c["motivo"] is None
    assert [a[0] for a in acciones(base)] == ["dm", "respuesta_alt"] and modo(base) == "activo"


def test_respuesta_alternativa_que_falla_se_reintenta_sin_volver_al_dm(base, falso):
    meter_comentario(base, "c1", "Ana")
    falso.poner("dm", error(10903))
    falso.poner("respuesta", error(None, None, 500), OK)
    assert procesar_uno(base, falso, "c1") == "reintentar"
    c = fila(base, "c1")
    # Un 500 puede haber publicado: queda «en el aire» y antes de repetir se mira en Meta.
    assert c["motivo"] == procesar.ALT_INCIERTA and c["listo_desde"] == iso(AHORA + timedelta(minutes=1))
    assert procesar_uno(base, falso, "c1", AHORA + timedelta(minutes=1)) == "completado_alt"
    assert len(falso.de("dm")) == 1 and len(falso.de("respuesta")) == 2 and len(falso.de("comprobar")) == 1


# ---------------------------------------------------------------- permisos, token y límite


@pytest.mark.parametrize(("respuesta", "modo_esperado", "evento"), [
    (error(200), "parado_revision", "meta_permisos"),
    (error(10904), "parado_revision", "meta_permisos"),
    (error(100, 33), "parado_revision", "meta_permisos"),
    (error(190), "token_invalido", "meta_token"),
    (error(None, None, 401), "token_invalido", "meta_token"),
])
def test_dm_sin_permisos_o_token_para_el_bot(base, falso, correos, respuesta, modo_esperado, evento):
    meter_comentario(base, "c1", "Ana")
    meter_comentario(base, "c2", "Luis")
    falso.poner("dm", respuesta)
    assert procesar.procesar_lote(base, falso.graph(), AHORA, rng()) == 1
    # CONTRATOS §12: el comentario no queda fallido; vuelve a la cola y el bot prueba otra vez solo a los 15 min.
    assert fila(base, "c1")["estado"] == "reintentar" and falso.de("respuesta") == []
    assert base.execute("SELECT frenado_hasta FROM estado_bot WHERE id = 1").fetchone()[0] == \
        iso(AHORA + timedelta(minutes=15))
    assert fila(base, "c2")["estado"] == "pendiente"  # el lote se para: nadie más recibe nada
    assert modo(base) == modo_esperado and eventos(base, evento) == 1
    assert len(correos) == 1 and correos[0][0].startswith("🔴")
    if respuesta == error(100, 33):
        assert "100/33" in correos[0][1] and "Advanced Access" in correos[0][1]
    # Parado, el bot no hace nada más.
    assert procesar_uno(base, falso, "c2") == "pendiente" and len(falso.de("dm")) == 1


def test_reanudar_desde_el_panel_y_seguir(base, falso):
    meter_comentario(base, "c1", "Ana")
    falso.poner("dm", error(190), OK_DM)
    procesar_uno(base, falso, "c1")
    freno.Freno(base).reanudar_manual(AHORA)
    assert procesar.reintentar(base, "c1", AHORA) is False  # §12: ya está en la cola, no hace falta «Reintentar»
    assert procesar_uno(base, falso, "c1") == "completado"


def test_limite_de_meta_escalera_y_vuelta_a_activo(base, falso):
    config.guardar(base, "desborde", False)  # sin desborde: el 613 espera al fin de la pausa (con él: §12)
    meter_comentario(base, "c1", "Ana")
    falso.poner("dm", error(613), error(4), error(32), OK_DM)
    assert procesar_uno(base, falso, "c1") == "reintentar"
    c = fila(base, "c1")
    assert modo(base) == "limite_meta" and c["listo_desde"] == iso(AHORA + timedelta(hours=1))
    assert c["intentos"] == 0 and c["codigo_error"] == "613" and eventos(base, "meta_limite") == 1
    # Mientras dure la espera no se hace nada.
    assert procesar_uno(base, falso, "c1", AHORA + timedelta(minutes=30)) == "reintentar"
    momentos = [AHORA + timedelta(hours=1), AHORA + timedelta(hours=5)]
    esperas = [timedelta(hours=4), timedelta(hours=24)]
    for momento, espera in zip(momentos, esperas, strict=True):
        assert freno.Freno(base).estado(momento).modo == "activo"
        assert procesar_uno(base, falso, "c1", momento) == "reintentar"
        assert fila(base, "c1")["listo_desde"] == iso(momento + espera)
    final = AHORA + timedelta(hours=29)
    assert freno.Freno(base).estado(final).modo == "activo"
    assert procesar_uno(base, falso, "c1", final) == "completado"
    assert eventos(base, "meta_limite") == 3


def test_la_escalera_vuelve_a_una_hora_tras_un_dia_tranquilo(base, falso):
    config.guardar(base, "desborde", False)  # sin desborde: el 613 espera al fin de la pausa (con él: §12)
    meter_comentario(base, "c1", "Ana")
    meter_comentario(base, "c2", "Luis", hace_min=5)
    falso.poner("dm", error(613))
    procesar_uno(base, falso, "c1")
    luego = AHORA + timedelta(hours=30)
    freno.Freno(base).estado(luego)
    with base:
        base.execute("UPDATE comentarios SET comentado_en = ?", (iso(luego),))
    procesar_uno(base, falso, "c2", luego)
    assert fila(base, "c2")["listo_desde"] == iso(luego + timedelta(hours=1))


def test_limite_que_llega_tarde_caduca(base, falso):
    config.guardar(base, "desborde", False)  # sin desborde: el 613 espera al fin de la pausa (con él: §12)
    meter_comentario(base, "c1", "Ana", hace_min=7 * 24 * 60 - 30)  # le quedan 30 min de los 7 días
    falso.poner("dm", error(613))
    assert procesar_uno(base, falso, "c1") == "saltado"
    assert fila(base, "c1")["motivo"] == "caducado"


# ---------------------------------------------------------------- errores temporales


def test_reintentos_cada_minuto_3_intentos_y_fallido_si_quedo_en_el_aire(base, falso):
    # CONTRATOS §12: en la Página, 3 intentos al minuto (antes 1, 2, 5, 15, 30). Un 5xx pudo entregarlo: nada público.
    meter_comentario(base, "c1", "Ana")
    falso.poner("dm", error(None, None, 500))
    momento = AHORA
    for _ in range(2):
        assert procesar_uno(base, falso, "c1", momento) == "reintentar"
        c = fila(base, "c1")
        assert c["listo_desde"] == iso(momento + timedelta(minutes=1)) and c["codigo_error"] == "http500"
        momento += timedelta(minutes=1)
    assert procesar_uno(base, falso, "c1", momento) == "fallido"
    assert fila(base, "c1")["motivo"] == procesar.DM_INCIERTO
    assert len(falso.de("dm")) == 3 and falso.de("respuesta") == [] and modo(base) == "activo"


def test_error_de_red_sin_conexion_se_reintenta(base, falso):
    meter_comentario(base, "c1", "Ana")
    falso.poner("dm", httpx.ConnectError, OK_DM)
    assert procesar_uno(base, falso, "c1") == "reintentar"
    assert fila(base, "c1")["codigo_error"] == "red" and fila(base, "c1")["motivo"] is None
    assert procesar_uno(base, falso, "c1", AHORA + timedelta(minutes=1)) == "completado"


def test_dm_en_el_aire_y_despues_10900_no_publica_nada(base, falso):
    meter_comentario(base, "c1", "Ana")
    falso.poner("dm", httpx.ReadTimeout, error(10900))
    assert procesar_uno(base, falso, "c1") == "reintentar"
    assert fila(base, "c1")["motivo"] == procesar.DM_INCIERTO
    assert procesar_uno(base, falso, "c1", AHORA + timedelta(minutes=1)) == "fallido"
    assert falso.de("respuesta") == [] and fila(base, "c1")["motivo"] == procesar.DM_INCIERTO


def test_10900_a_la_primera_si_es_respuesta_alternativa(base, falso):
    meter_comentario(base, "c1", "Ana")
    falso.poner("dm", error(10900))
    assert procesar_uno(base, falso, "c1") == "completado_alt"


# ---------------------------------------------------------------- la respuesta pública falla


def test_publica_temporal_se_reintenta_sin_repetir_el_dm(base, falso):
    meter_comentario(base, "c1", "Ana")
    falso.poner("respuesta", httpx.ReadTimeout, OK)
    assert procesar_uno(base, falso, "c1") == "dm_enviado"
    assert fila(base, "c1")["listo_desde"] == iso(AHORA + timedelta(minutes=1))
    assert procesar_uno(base, falso, "c1", AHORA + timedelta(minutes=1)) == "completado"
    assert len(falso.de("dm")) == 1 and len(falso.de("respuesta")) == 2


def test_publica_que_nunca_sale_acaba_completado_con_motivo(base, falso):
    meter_comentario(base, "c1", "Ana")
    falso.poner("respuesta", error(2))
    momento = AHORA
    for espera in (1, 2, 5, 15, 30):
        assert procesar_uno(base, falso, "c1", momento) == "dm_enviado"
        momento += timedelta(minutes=espera)
    assert procesar_uno(base, falso, "c1", momento) == "completado"
    c = fila(base, "c1")
    assert "no publicada" in c["motivo"] and c["publica_en"] is None and c["dm_en"]
    assert len(falso.de("dm")) == 1 and len(falso.de("respuesta")) == 6


def test_publica_comentario_borrado_completado(base, falso):
    meter_comentario(base, "c1", "Ana")
    falso.poner("respuesta", error(100, 2534025))
    assert procesar_uno(base, falso, "c1") == "completado"
    assert "no publicada" in fila(base, "c1")["motivo"]


def test_publica_sin_permisos_para_el_bot_y_sigue_tras_reanudar(base, falso, correos):
    meter_comentario(base, "c1", "Ana")
    falso.poner("respuesta", error(200), OK)
    assert procesar_uno(base, falso, "c1") == "dm_enviado"
    assert modo(base) == "parado_revision" and len(correos) == 1
    freno.Freno(base).reanudar_manual(AHORA)
    assert procesar_uno(base, falso, "c1") == "completado"
    assert len(falso.de("dm")) == 1


# ---------------------------------------------------------------- el proceso muere


def test_el_proceso_muere_tras_el_dm_y_al_rearrancar_solo_publica(base, falso, monkeypatch):
    meter_comentario(base, "c1", "Ana")

    def muere(*_a, **_k):
        raise SystemExit("kill -9")

    original = procesar._publica
    monkeypatch.setattr(procesar, "_publica", muere)
    with pytest.raises(SystemExit):
        procesar_uno(base, falso, "c1")
    assert fila(base, "c1")["estado"] == "dm_enviado" and not base.in_transaction
    monkeypatch.setattr(procesar, "_publica", original)
    # «Rearranca»: conexión nueva, el lote toma el comentario.
    assert procesar.procesar_lote(base, falso.graph(), AHORA, rng()) == 1
    assert fila(base, "c1")["estado"] == "completado"
    assert len(falso.de("dm")) == 1 and len(falso.de("respuesta")) == 1


def test_el_proceso_muere_durante_el_dm_y_meta_dice_ya_respondido(base, falso, monkeypatch):
    """Murió con el DM en el aire: al rearrancar, si Meta dice 10900, no se publica «no pudimos escribirte»."""
    meter_comentario(base, "c1", "Ana")
    with base:
        base.execute("UPDATE comentarios SET motivo = ?, intentos = 1", (procesar.DM_INCIERTO,))
    falso.poner("dm", error(10900))
    assert procesar_uno(base, falso, "c1") == "fallido" and falso.de("respuesta") == []


# ---------------------------------------------------------------- reintentar desde el panel


def test_reintentar_fallido_con_dm_solo_rehace_la_publica(base, falso):
    meter_comentario(base, "c1", "Ana")
    with base:
        base.execute("UPDATE comentarios SET estado = 'fallido', dm_en = ?, intentos = 5, listo_desde = ?",
                     (iso(AHORA), iso(AHORA + timedelta(hours=1))))
    assert procesar.reintentar(base, "c1", AHORA) is True
    c = fila(base, "c1")
    assert (c["estado"], c["intentos"], c["listo_desde"]) == ("dm_enviado", 0, None)
    assert procesar_uno(base, falso, "c1") == "completado"
    assert falso.de("dm") == [] and len(falso.de("respuesta")) == 1
    assert eventos(base, "reintentar") == 1


def test_reintentar_fallido_sin_dm_vuelve_a_la_cola(base, falso):
    meter_comentario(base, "c1", "Ana")
    with base:
        base.execute("UPDATE comentarios SET estado = 'fallido', intentos = 5, listo_desde = ?, motivo = 'x'",
                     (iso(AHORA + timedelta(hours=1)),))
    assert procesar.reintentar(base, "c1", AHORA) is True
    c = fila(base, "c1")
    assert (c["estado"], c["intentos"], c["listo_desde"], c["motivo"]) == ("pendiente", 0, None, None)
    assert procesar_uno(base, falso, "c1") == "completado"


def test_reintentar_solo_vale_para_fallido(base):
    meter_comentario(base, "c1", "Ana", estado="completado")
    assert procesar.reintentar(base, "c1", AHORA) is False
    assert procesar.reintentar(base, "no-existe", AHORA) is False
    assert fila(base, "c1")["estado"] == "completado"


def test_reintentar_no_duplica_el_dm_de_la_misma_persona(base):
    meter_comentario(base, "c1", "Ana", estado="completado")
    meter_comentario(base, "c2", "Ana")
    with base:
        base.execute("UPDATE comentarios SET estado = 'fallido', dm_en = ? WHERE id = 'c2'", (iso(AHORA),))
    assert procesar.reintentar(base, "c2", AHORA) is False


# ---------------------------------------------------------------- reglas


def test_el_mismo_comment_id_dos_veces_una_sola_accion(base, falso):
    evento = webhook.EventoComentario("c1", POST, "u1", "Ana", "info", iso(AHORA), False, PAGINA)
    webhook.guardar(base, [evento], [], AHORA)
    webhook.guardar(base, [evento], [], AHORA)
    procesar.procesar_lote(base, falso.graph(), AHORA, rng())
    procesar.procesar_lote(base, falso.graph(), AHORA, rng())
    assert len(falso.de("dm")) == 1 and len(falso.de("respuesta")) == 1


def test_la_misma_persona_un_dm_por_publicacion(base, falso):
    meter_comentario(base, "c1", "Ana", hace_min=12)
    meter_comentario(base, "c2", "Ana", hace_min=11)
    meter_comentario(base, "c3", "Ana", post=OTRO_POST, hace_min=10)
    assert procesar.procesar_lote(base, falso.graph(), AHORA, rng()) == 3
    assert [fila(base, c)["estado"] for c in ("c1", "c2", "c3")] == ["completado", "saltado", "completado"]
    assert fila(base, "c2")["motivo"] == "ya_atendido"
    assert [ll["cuerpo"]["recipient"]["comment_id"] for ll in falso.de("dm")] == ["c1", "c3"]


def test_ya_atendido_cuenta_aunque_la_publica_fallara(base, falso):
    meter_comentario(base, "c1", "Ana", estado="fallido")
    with base:
        base.execute("UPDATE comentarios SET dm_en = ? WHERE id = 'c1'", (iso(AHORA),))
    meter_comentario(base, "c2", "Ana")
    assert procesar_uno(base, falso, "c2") == "saltado" and falso.llamadas == []


@pytest.mark.parametrize(("preparar", "motivo"), [
    (lambda c: meter_comentario(c, "c1", "SALVAJE", user_id=PAGINA), "propio"),
    (lambda c: (config.guardar(c, "cuentas_equipo", ["carlos vendedor"]),
                meter_comentario(c, "c1", "Carlos Vendedor")), "equipo"),
    (lambda c: (config.guardar(c, "cuentas_equipo", ["psid-Luis"]), meter_comentario(c, "c1", "Luis")), "equipo"),
    (lambda c: meter_comentario(c, "c1", "Ana", texto="eres un IDIOTA"), "ofensivo"),
    (lambda c: (meter_comentario(c, "c1", "Ana"), c.execute("UPDATE comentarios SET es_respuesta = 1"),
                c.commit()), "respuesta_a_comentario"),
    (lambda c: (meter_comentario(c, "c1", "Ana"), c.execute("UPDATE publicaciones SET activa = 0"), c.commit()),
     "publicacion_inactiva"),
    (lambda c: meter_comentario(c, "c1", "Ana", hace_min=7 * 24 * 60 + 1), "caducado"),
])
def test_reglas_que_saltan_sin_llamar_a_meta(base, falso, preparar, motivo):
    preparar(base)
    assert procesar_uno(base, falso, "c1") == "saltado"
    assert fila(base, "c1")["motivo"] == motivo and falso.llamadas == []


def test_responder_respuestas_activado(base, falso):
    config.guardar(base, "responder_respuestas", True)
    meter_comentario(base, "c1", "Ana")
    with base:
        base.execute("UPDATE comentarios SET es_respuesta = 1")
    assert procesar_uno(base, falso, "c1") == "completado"


# ---------------------------------------------------------------- modo de prueba


def test_modo_de_prueba_no_llama_a_meta_salvo_usuarios_de_prueba(base, falso):
    config.guardar(base, "modo_prueba", True)
    config.guardar(base, "usuarios_prueba", ["psid-Luis Prueba"])
    meter_comentario(base, "c1", "Ana López", hace_min=12)
    meter_comentario(base, "c2", "Luis Prueba", hace_min=11)
    assert procesar.procesar_lote(base, falso.graph(), AHORA, rng()) == 2
    c1 = fila(base, "c1")
    assert c1["estado"] == "simulado" and "habría enviado" in c1["motivo"] and "Ana" in c1["motivo"]
    assert "utm_source=facebook" in c1["motivo"]
    assert fila(base, "c2")["estado"] == "completado"
    assert [ll["cuerpo"]["recipient"]["comment_id"] for ll in falso.de("dm")] == ["c2"]
    assert ("dm", "c1", "simulado") in acciones(base)


def test_modo_de_prueba_por_psid(base, falso):
    config.guardar(base, "modo_prueba", True)
    config.guardar(base, "usuarios_prueba", ["psid-Ana"])
    meter_comentario(base, "c1", "Ana")
    assert procesar_uno(base, falso, "c1") == "completado"


# ---------------------------------------------------------------- tope diario y caducados


def test_tope_diario_el_comentario_espera_sin_perderse(base, falso):
    config.guardar(base, "desborde", False)  # el comportamiento sin desborde (con desborde: test_desborde.py)
    config.guardar(base, "tope_diario_dm", 1)
    meter_comentario(base, "c1", "Ana", hace_min=12)
    meter_comentario(base, "c2", "Luis", hace_min=11)
    assert procesar.procesar_lote(base, falso.graph(), AHORA, rng()) == 1
    c2 = fila(base, "c2")
    assert c2["estado"] == "pendiente" and c2["intentos"] == 0 and len(falso.de("dm")) == 1
    # Al día siguiente sí hay cupo.
    assert procesar.procesar_lote(base, falso.graph(), AHORA + timedelta(hours=24, seconds=1), rng()) == 1
    assert fila(base, "c2")["estado"] == "completado"


def test_tope_diario_si_va_a_caducar_se_marca_caducado(base, falso):
    config.guardar(base, "desborde", False)  # el comportamiento sin desborde (con desborde: test_desborde.py)
    config.guardar(base, "tope_diario_dm", 1)
    meter_comentario(base, "c1", "Ana", hace_min=20)
    meter_comentario(base, "c2", "Luis", hace_min=7 * 24 * 60 - 60)  # caduca en 1 h; el cupo vuelve en 24 h
    procesar_uno(base, falso, "c1")
    assert procesar_uno(base, falso, "c2") == "saltado" and fila(base, "c2")["motivo"] == "caducado"


def test_tope_cero_no_manda_nada(base, falso):
    config.guardar(base, "desborde", False)  # el comportamiento sin desborde (con desborde: test_desborde.py)
    config.guardar(base, "tope_diario_dm", 0)
    meter_comentario(base, "c1", "Ana")
    assert procesar.procesar_lote(base, falso.graph(), AHORA, rng()) == 0
    assert falso.llamadas == [] and fila(base, "c1")["estado"] == "pendiente"


# ---------------------------------------------------------------- textos


def test_sin_textos_el_comentario_espera(base, falso):
    with base:
        base.execute("UPDATE textos SET activo = 0 WHERE tipo = 'dm'")
    meter_comentario(base, "c1", "Ana")
    assert procesar_uno(base, falso, "c1") == "pendiente"
    assert falso.llamadas == [] and fila(base, "c1")["listo_desde"] and eventos(base, "error") == 1


def test_una_respuesta_publica_con_telefono_nunca_se_publica(base, falso):
    with base:
        base.execute("UPDATE textos SET contenido = 'Llámanos al 801 555 1234' WHERE tipo = 'respuesta'")
    meter_comentario(base, "c1", "Ana")
    assert procesar_uno(base, falso, "c1") == "dm_enviado"
    assert falso.de("respuesta") == []


# ---------------------------------------------------------------- lote y cortacircuitos


def test_el_lote_va_por_orden_de_llegada_y_primero_las_publicas(base, falso):
    meter_comentario(base, "nuevo", "Ana", hace_min=1)
    meter_comentario(base, "viejo", "Luis", hace_min=30)
    meter_comentario(base, "con_dm", "Eva", hace_min=2, estado="dm_enviado")
    with base:
        base.execute("UPDATE comentarios SET dm_en = ? WHERE id = 'con_dm'", (iso(AHORA),))
    procesar.procesar_lote(base, falso.graph(), AHORA, rng())
    orden = [ll["url"].split("/")[-2] if ll["clave"] == "respuesta" else ll["cuerpo"]["recipient"]["comment_id"]
             for ll in falso.llamadas]
    assert orden == ["con_dm", "viejo", "viejo", "nuevo", "nuevo"]


def test_cortacircuitos_tras_5_temporales_seguidos(base, falso, correos):
    for i in range(7):
        meter_comentario(base, f"c{i}", f"Persona{i}", hace_min=30 - i)
    falso.poner("dm", error(None, None, 503))
    # CONTRATOS §12: la Página avisa pero no pausa; el lote sigue con todos.
    assert procesar.procesar_lote(base, falso.graph(), AHORA, rng()) == 7
    assert eventos(base, "meta_caida") == 1 and modo(base) == "activo"
    assert procesar.circuito_abierto(base, AHORA) is None
    assert any("Meta no responde" in a for a, _ in correos)
    assert procesar.procesar_lote(base, falso.graph(), AHORA + timedelta(minutes=1), rng()) == 7


def test_un_exito_pone_el_contador_a_cero(base, falso):
    for i in range(8):
        meter_comentario(base, f"c{i}", f"Persona{i}", hace_min=30 - i)
    falso.poner("dm", *([error(None, None, 503)] * 4 + [OK_DM] + [error(None, None, 503)] * 3))
    procesar.procesar_lote(base, falso.graph(), AHORA, rng())
    assert eventos(base, "meta_caida") == 0


def test_un_fallo_inesperado_no_para_la_cola(base, falso, monkeypatch):
    meter_comentario(base, "c1", "Ana", hace_min=12)
    meter_comentario(base, "c2", "Luis", hace_min=11)
    original = procesar._motivo_salto

    def raro(conn, c, *a):
        if c["id"] == "c1":
            raise ValueError("dato raro")
        return original(conn, c, *a)

    monkeypatch.setattr(procesar, "_motivo_salto", raro)
    assert procesar.procesar_lote(base, falso.graph(), AHORA, rng()) == 2
    assert fila(base, "c1")["estado"] == "reintentar" and fila(base, "c2")["estado"] == "completado"
    assert eventos(base, "error") == 1


def test_parado_o_en_pausa_no_procesa(base, falso):
    meter_comentario(base, "c1", "Ana")
    config.guardar(base, "orden_pausa", True)
    assert procesar.procesar_lote(base, falso.graph(), AHORA, rng()) == 0
    config.guardar(base, "orden_pausa", False)
    config.guardar(base, "apagado", True)
    assert procesar.procesar_lote(base, falso.graph(), AHORA, rng()) == 0
    assert falso.llamadas == []


# ---------------------------------------------------------------- nunca un segundo DM ni una pública repetida


@pytest.mark.parametrize("estado", ["reintentar", "fallido"])
def test_dm_en_el_aire_cuenta_como_ya_atendido(base, falso, estado):
    meter_comentario(base, "c1", "Ana", estado=estado, hace_min=12)
    with base:
        base.execute("UPDATE comentarios SET motivo = ?, listo_desde = ? WHERE id = 'c1'",
                     (procesar.DM_INCIERTO, iso(AHORA + timedelta(hours=1))))
    meter_comentario(base, "c2", "Ana", hace_min=11)
    assert procesar_uno(base, falso, "c2") == "saltado" and fila(base, "c2")["motivo"] == "ya_atendido"
    assert falso.llamadas == []


def test_dm_en_el_aire_que_caduca_sigue_bloqueando(base, falso):
    meter_comentario(base, "c1", "Ana", estado="reintentar", hace_min=7 * 24 * 60 + 5)
    with base:
        base.execute("UPDATE comentarios SET motivo = ? WHERE id = 'c1'", (procesar.DM_INCIERTO,))
    assert procesar_uno(base, falso, "c1") == "fallido"
    assert fila(base, "c1")["motivo"] == procesar.DM_INCIERTO
    meter_comentario(base, "c2", "Ana")
    assert procesar_uno(base, falso, "c2") == "saltado" and falso.llamadas == []


def test_publica_en_el_aire_ya_publicada_no_se_repite(base, falso):
    meter_comentario(base, "c1", "Ana")
    falso.poner("respuesta", httpx.ReadTimeout)
    falso.poner("comprobar", (200, {"data": [{"from": {"id": "otro"}}, {"from": {"id": PAGINA}}]}))
    assert procesar_uno(base, falso, "c1") == "dm_enviado"
    assert fila(base, "c1")["motivo"] == procesar.PUBLICA_INCIERTA
    assert procesar_uno(base, falso, "c1", AHORA + timedelta(minutes=1)) == "completado"
    assert len(falso.de("respuesta")) == 1 and len(falso.de("comprobar")) == 1
    ll = falso.de("comprobar")[0]
    assert ll["metodo"] == "GET" and ll["url"].endswith("/c1/comments?fields=from%7Bid%7D&limit=50")
    c = fila(base, "c1")
    assert c["publica_en"] and c["motivo"] is None


def test_publica_en_el_aire_no_publicada_se_repite(base, falso):
    meter_comentario(base, "c1", "Ana")
    falso.poner("respuesta", error(None, None, 502), OK)
    falso.poner("comprobar", (200, {"data": [{"from": {"id": "otro"}}]}))
    procesar_uno(base, falso, "c1")
    assert procesar_uno(base, falso, "c1", AHORA + timedelta(minutes=1)) == "completado"
    assert len(falso.de("respuesta")) == 2


def test_si_no_se_puede_comprobar_no_se_publica(base, falso):
    meter_comentario(base, "c1", "Ana")
    falso.poner("respuesta", httpx.ReadTimeout)
    falso.poner("comprobar", httpx.ConnectError)
    procesar_uno(base, falso, "c1")
    assert procesar_uno(base, falso, "c1", AHORA + timedelta(minutes=1)) == "dm_enviado"
    assert len(falso.de("respuesta")) == 1
    assert fila(base, "c1")["motivo"] == procesar.PUBLICA_INCIERTA


def test_publica_sin_conexion_se_repite_sin_comprobar(base, falso):
    meter_comentario(base, "c1", "Ana")
    falso.poner("respuesta", httpx.ConnectError, OK)
    procesar_uno(base, falso, "c1")
    assert fila(base, "c1")["motivo"] is None
    assert procesar_uno(base, falso, "c1", AHORA + timedelta(minutes=1)) == "completado"
    assert falso.de("comprobar") == []


def test_proceso_muerto_durante_la_publica_comprueba_antes(base, falso):
    meter_comentario(base, "c1", "Ana", estado="dm_enviado")
    with base:
        base.execute("UPDATE comentarios SET dm_en = ?, motivo = ?", (iso(AHORA), procesar.PUBLICA_INCIERTA))
    falso.poner("comprobar", (200, {"data": [{"from": {"id": PAGINA}}]}))
    assert procesar_uno(base, falso, "c1") == "completado" and falso.de("respuesta") == []


def test_alternativa_en_el_aire_ya_publicada(base, falso):
    meter_comentario(base, "c1", "Ana")
    falso.poner("dm", error(10903))
    falso.poner("respuesta", httpx.ReadTimeout)
    falso.poner("comprobar", (200, {"data": [{"from": {"id": PAGINA}}]}))
    procesar_uno(base, falso, "c1")
    assert procesar_uno(base, falso, "c1", AHORA + timedelta(minutes=1)) == "completado_alt"
    assert len(falso.de("dm")) == 1 and len(falso.de("respuesta")) == 1


# ---------------------------------------------------------------- revisión independiente (30 nov)


def test_si_la_base_falla_tras_publicar_no_se_publica_dos_veces(base, falso, monkeypatch):
    """La pública sale bien y la escritura de después falla («database is locked»): la marca publica_incierta se
    conserva y, antes de repetir, se mira en Meta (que ya tiene la respuesta)."""
    meter_comentario(base, "c1", "Ana")
    original = procesar._usado
    veces = {"n": 0}

    def roto(conn, texto_id):
        veces["n"] += 1
        if veces["n"] == 2:  # 1.º = DM, 2.º = pública
            raise sqlite3.OperationalError("database is locked")
        return original(conn, texto_id)

    monkeypatch.setattr(procesar, "_usado", roto)
    procesar.procesar_lote(base, falso.graph(), AHORA, rng())
    c = fila(base, "c1")
    assert c["estado"] == "dm_enviado" and c["motivo"] == procesar.PUBLICA_INCIERTA
    monkeypatch.setattr(procesar, "_usado", original)
    falso.poner("comprobar", (200, {"data": [{"from": {"id": PAGINA}}]}))
    for minutos in (2, 5, 10):
        procesar.procesar_lote(base, falso.graph(), AHORA + timedelta(minutes=minutos), rng())
    assert len(falso.de("respuesta")) == 1 and len(falso.de("dm")) == 1
    assert fila(base, "c1")["estado"] == "completado"


def test_fallo_inesperado_en_la_alternativa_conserva_la_marca(base, falso, monkeypatch):
    meter_comentario(base, "c1", "Ana")
    falso.poner("dm", error(10903))
    original = procesar._usado

    def roto(conn, texto_id):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(procesar, "_usado", roto)
    procesar.procesar_lote(base, falso.graph(), AHORA, rng())
    c = fila(base, "c1")
    assert c["estado"] == "reintentar" and c["motivo"] == procesar.ALT_INCIERTA
    monkeypatch.setattr(procesar, "_usado", original)
    falso.poner("comprobar", (200, {"data": [{"from": {"id": PAGINA}}]}))
    procesar.procesar_lote(base, falso.graph(), AHORA + timedelta(minutes=5), rng())
    assert len(falso.de("dm")) == 1 and len(falso.de("respuesta")) == 1
    assert fila(base, "c1")["estado"] == "completado_alt"


@pytest.mark.parametrize("respuesta", [(200, "<html>proxy</html>"), (200, {}), (200, {"recipient_id": "p"}),
                                       (302, {"x": 1})])
def test_dm_sin_confirmacion_de_meta_queda_en_el_aire(base, falso, respuesta):
    meter_comentario(base, "c1", "Ana")
    falso.poner("dm", respuesta)
    assert procesar_uno(base, falso, "c1") == "reintentar"
    assert fila(base, "c1")["motivo"] == procesar.DM_INCIERTO and falso.de("respuesta") == []


def test_modo_de_prueba_un_desconocido_con_el_mismo_nombre_no_es_de_prueba(base, falso):
    config.guardar(base, "modo_prueba", True)
    config.guardar(base, "usuarios_prueba", ["Luis Pérez"])
    meter_comentario(base, "c1", "luis perez", user_id="desconocido-999")
    assert procesar_uno(base, falso, "c1") == "simulado" and falso.llamadas == []


def test_modo_de_prueba_por_nombre_solo_sin_id(base, falso):
    config.guardar(base, "modo_prueba", True)
    config.guardar(base, "usuarios_prueba", ["Luis Pérez"])
    evento = webhook.EventoComentario("c1", POST, None, "luis perez", "info", iso(AHORA), False, PAGINA)
    webhook.guardar(base, [evento], [], AHORA)
    assert procesar_uno(base, falso, "c1") == "completado"


def test_sin_from_id_el_psid_queda_para_ya_atendido(base, falso):
    """Sin from.id no se puede saber quién es antes del DM (limitación conocida hasta la fase 0). Tras el DM, el
    PSID que devuelve Meta queda como user_id del comentario y bloquea los siguientes con ese id."""
    eventos_ = [webhook.EventoComentario("c1", POST, None, "Ana", "info", iso(AHORA), False, PAGINA),
                webhook.EventoComentario("c2", POST, "psid-1", "Ana", "info", iso(AHORA), False, PAGINA)]
    webhook.guardar(base, eventos_, [], AHORA)
    procesar.procesar_lote(base, falso.graph(), AHORA, rng())
    assert fila(base, "c1")["user_id"] == "psid-1" and fila(base, "c1")["estado"] == "completado"
    assert fila(base, "c2")["motivo"] == "ya_atendido" and len(falso.de("dm")) == 1


def test_100_33_con_el_comentario_borrado_solo_salta_ese(base, falso):
    meter_comentario(base, "c1", "Ana", hace_min=12)
    meter_comentario(base, "c2", "Luis", hace_min=11)
    falso.poner("dm", error(100, 33), OK_DM)
    falso.poner("existe", error(100, 33), (200, {"id": "c2"}))
    procesar.procesar_lote(base, falso.graph(), AHORA, rng())
    assert modo(base) == "activo"
    assert (fila(base, "c1")["estado"], fila(base, "c1")["motivo"]) == ("saltado", "comentario_borrado")
    assert fila(base, "c2")["estado"] == "completado"
    assert [ll["url"].split("/")[-2] for ll in falso.de("respuesta")] == ["c2"]
    assert len(falso.de("me")) == 1


def test_100_33_con_el_comentario_ahi_es_permisos(base, falso, correos):
    meter_comentario(base, "c1", "Ana")
    falso.poner("dm", error(100, 33))
    assert procesar_uno(base, falso, "c1") == "reintentar"  # §12: vuelve a la cola, no fallido
    assert modo(base) == "parado_revision" and len(falso.de("existe")) == 1


def test_100_33_con_el_token_mal_es_token(base, falso):
    meter_comentario(base, "c1", "Ana")
    falso.poner("dm", error(100, 33))
    falso.poner("me", error(190))
    procesar_uno(base, falso, "c1")
    assert modo(base) == "token_invalido"


def test_100_33_muchos_borrados_seguidos_es_permisos(base, falso):
    for i in range(3):
        meter_comentario(base, f"c{i}", f"Persona{i}", hace_min=20 - i)
    falso.poner("dm", error(100, 33))
    falso.poner("existe", error(100, 33))
    procesar.procesar_lote(base, falso.graph(), AHORA, rng())
    assert [fila(base, f"c{i}")["motivo"] for i in range(2)] == ["comentario_borrado"] * 2
    assert fila(base, "c2")["estado"] == "reintentar" and modo(base) == "parado_revision"


def test_100_33_en_la_publica_comentario_borrado(base, falso):
    meter_comentario(base, "c1", "Ana")
    falso.poner("respuesta", error(100, 33))
    falso.poner("existe", error(100, 33))
    assert procesar_uno(base, falso, "c1") == "completado"
    assert "borrado" in fila(base, "c1")["motivo"] and modo(base) == "activo"


@pytest.mark.parametrize("code", [80006, 368, 17])
def test_limites_nuevos_no_martillean(base, falso, code):
    config.guardar(base, "desborde", False)  # sin desborde: el 613 espera al fin de la pausa (con él: §12)
    meter_comentario(base, "c1", "Ana")
    falso.poner("dm", error(code))
    assert procesar_uno(base, falso, "c1") == "reintentar"
    assert modo(base) == "limite_meta" and fila(base, "c1")["motivo"] is None
    assert fila(base, "c1")["listo_desde"] == iso(AHORA + timedelta(hours=1))


def test_dm_rechazado_con_claridad_no_bloquea_a_la_persona(base, falso):
    # CONTRATOS §12: en vez de quedarse fallido, respuesta pública de error (sin DM).
    meter_comentario(base, "c1", "Ana")
    falso.poner("dm", error(100, 12345), OK_DM)
    assert procesar_uno(base, falso, "c1") == "completado_error"
    assert fila(base, "c1")["dm_en"] is None and len(falso.de("respuesta")) == 1
    meter_comentario(base, "c2", "Ana")
    assert procesar_uno(base, falso, "c2") == "completado"


def test_alternativa_pendiente_con_modo_de_prueba_no_publica(base, falso):
    meter_comentario(base, "c1", "Ana")
    with base:
        base.execute("UPDATE comentarios SET estado = 'fallido', motivo = 'pendiente_alt'")
    config.guardar(base, "modo_prueba", True)
    assert procesar.reintentar(base, "c1", AHORA)
    assert procesar_uno(base, falso, "c1") == "simulado" and falso.llamadas == []


def test_publica_pendiente_con_modo_de_prueba_no_publica(base, falso):
    meter_comentario(base, "c1", "Ana", estado="dm_enviado")
    with base:
        base.execute("UPDATE comentarios SET dm_en = ?", (iso(AHORA),))
    config.guardar(base, "modo_prueba", True)
    assert procesar_uno(base, falso, "c1") == "simulado" and falso.llamadas == []
    meter_comentario(base, "c2", "Ana")
    config.guardar(base, "modo_prueba", False)
    assert procesar_uno(base, falso, "c2") == "saltado"  # el DM sí había salido: sigue contando


def test_dos_trabajadores_con_la_fila_vieja_no_repiten(base, falso):
    """Otro proceso leyó la fila antes de que este la completara: su paso no se reclama y no llama a Meta."""
    meter_comentario(base, "c1", "Ana")
    otra = db.conectar()
    try:
        vieja = otra.execute("SELECT * FROM comentarios WHERE id = 'c1'").fetchone()
        procesar_uno(base, falso, "c1")
        cfg = config.leer_todo(otra)
        assert procesar._dm(otra, falso.graph(), vieja, 1, "hola", AHORA, rng(), cfg) == "completado"
    finally:
        otra.close()
    assert len(falso.de("dm")) == 1 and len(falso.de("respuesta")) == 1


@pytest.mark.parametrize("alt", [False, True])
def test_dos_trabajadores_la_publica_ya_hecha_no_se_repite(base, falso, alt):
    """El otro proceso vio el comentario esperando la pública (o la alternativa), pero este la publicó antes: al
    llegar a la respuesta, el otro no la reclama (la fila ya está completada) y no publica otra vez."""
    meter_comentario(base, "c1", "Ana")
    if alt:
        falso.poner("dm", error(10903))
    falso.poner("respuesta", httpx.ConnectError, OK)  # 1.ª sin conexión: no salió, queda esperando
    assert procesar_uno(base, falso, "c1") in ("dm_enviado", "reintentar")
    assert procesar_uno(base, falso, "c1", AHORA + timedelta(minutes=2)) == ("completado_alt" if alt
                                                                            else "completado")
    otra = db.conectar()
    try:
        cfg = config.leer_todo(otra)
        r = procesar._responder(otra, falso.graph(), "c1", AHORA + timedelta(minutes=2), rng(), cfg, alt=alt)
    finally:
        otra.close()
    assert r == ("completado_alt" if alt else "completado")
    assert len(falso.de("respuesta")) == 2  # la 1.ª (sin conexión) y la buena; ninguna más
    assert len(falso.de("dm")) == 1


def test_el_lote_recalcula_la_hora_por_comentario(base, falso):
    meter_comentario(base, "c1", "Ana", hace_min=12)
    meter_comentario(base, "c2", "Luis", hace_min=11)
    horas = iter([AHORA, AHORA + timedelta(minutes=3)])
    procesar.procesar_lote(base, falso.graph(), AHORA, rng(), reloj=lambda: next(horas))
    assert fila(base, "c1")["dm_en"] == iso(AHORA) and fila(base, "c2")["dm_en"] == iso(AHORA + timedelta(minutes=3))


@pytest.mark.parametrize("codigo", [error(551), error(10903), error(10, 2018108), error(100, 2534025)])
def test_dm_en_el_aire_y_despues_no_entregable_no_publica_y_sigue_bloqueando(base, falso, codigo):
    """1.º intento: timeout (el DM quizá llegó). 2.º: Meta dice que no se puede entregar. No se sabe si el primero
    llegó: no se publica nada y la marca dm_incierto se conserva, así otro comentario de la misma persona en la
    misma publicación no recibe un segundo DM (revisión del 1 dic)."""
    falso.poner("dm", httpx.ReadTimeout, codigo, OK_DM)
    meter_comentario(base, "c1", "Ana")
    assert procesar_uno(base, falso, "c1") == "reintentar"
    assert procesar_uno(base, falso, "c1", AHORA + timedelta(minutes=3)) == "fallido"
    c = fila(base, "c1")
    assert c["motivo"] == procesar.DM_INCIERTO and falso.de("respuesta") == []
    meter_comentario(base, "c2", "Ana", hace_min=1)
    assert procesar_uno(base, falso, "c2", AHORA + timedelta(hours=2)) == "saltado"
    assert fila(base, "c2")["motivo"] == "ya_atendido" and len(falso.de("dm")) == 2


@pytest.mark.parametrize("donde", ["me", "existe"])
def test_100_33_con_meta_caida_al_comprobar_se_reintenta_sin_parar(base, falso, donde):
    """Si la comprobación del 100/33 da un error temporal de Meta (5xx), no se para el bot: se reintenta."""
    falso.poner("dm", error(100, 33)).poner(donde, error(1, status=500))
    meter_comentario(base, "c1", "Ana")
    assert procesar_uno(base, falso, "c1") == "reintentar"
    assert modo(base) == "activo" and falso.de("respuesta") == []


def test_100_33_con_limite_al_comprobar_espera_la_escalera(base, falso):
    falso.poner("dm", error(100, 33)).poner("me", error(613))
    meter_comentario(base, "c1", "Ana")
    procesar_uno(base, falso, "c1")
    assert modo(base) == "limite_meta" and falso.de("respuesta") == []
    assert fila(base, "c1")["estado"] in ("pendiente", "reintentar")
