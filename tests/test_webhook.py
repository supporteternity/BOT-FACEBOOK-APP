"""Webhook de Meta (CONTRATOS §4): verificación GET, firma, tamaño, parseo (portado de hushreply test/parse.test.ts)
y guardado idempotente."""

import hashlib
import hmac
import json
from datetime import timedelta

import pytest
from conftest import AHORA, PAGINA
from fastapi import FastAPI
from fastapi.testclient import TestClient

from bot import config, webhook
from bot.ritmo import iso

SECRETO = "secreto-de-la-app"
VERIFICAR = "token-de-verificacion"
POST = f"{PAGINA}_1"


def feed(*valores, objeto="page", pagina=PAGINA):
    return {"object": objeto, "entry": [{"id": pagina, "time": 1, "changes": [{"field": "feed", "value": v}
                                                                              for v in valores]}]}


def comentario(cid="c1", post=POST, padre=None, quien=("u1", "Ana López"), mensaje="info", **extra):
    v = {"item": "comment", "verb": "add", "comment_id": cid, "post_id": post, "parent_id": padre or post,
         "created_time": 1764007200}
    if quien:
        v["from"] = {"id": quien[0], "name": quien[1]}
    if mensaje is not None:
        v["message"] = mensaje
    v.update(extra)
    return v


def firma(cuerpo: bytes, secreto: str = SECRETO) -> str:
    return "sha256=" + hmac.new(secreto.encode(), cuerpo, hashlib.sha256).hexdigest()


@pytest.fixture(autouse=True)
def sin_rechazos_previos(monkeypatch):
    monkeypatch.setattr(webhook, "_rechazos", {"n": 0, "ultimo": None})


@pytest.fixture
def cliente(conn):
    config.guardar_secretos({"META_APP_SECRET": SECRETO, "META_VERIFY_TOKEN": VERIFICAR, "META_PAGE_ID": PAGINA})
    app = FastAPI()
    app.include_router(webhook.router)
    return TestClient(app)


def enviar(cliente, datos, cabecera=None, crudo=None):
    cuerpo = crudo if crudo is not None else json.dumps(datos).encode()
    return cliente.post("/webhook", content=cuerpo, headers={
        "X-Hub-Signature-256": cabecera if cabecera is not None else firma(cuerpo),
        "Content-Type": "application/json"})


# ---------------------------------------------------------------- verificación y firma


def test_get_de_verificacion(cliente):
    bien = {"hub.mode": "subscribe", "hub.verify_token": VERIFICAR, "hub.challenge": "1158201444"}
    r = cliente.get("/webhook", params=bien)
    assert r.status_code == 200 and r.text == "1158201444"
    assert cliente.get("/webhook", params={**bien, "hub.verify_token": "otro"}).status_code == 403
    assert cliente.get("/webhook", params={**bien, "hub.mode": "unsubscribe"}).status_code == 403
    assert cliente.get("/webhook", params={"hub.mode": "subscribe", "hub.challenge": "1"}).status_code == 403


def test_get_sin_verify_token_configurado(conn):
    app = FastAPI()
    app.include_router(webhook.router)
    r = TestClient(app).get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "", "hub.challenge": "1"})
    assert r.status_code == 403


def test_verificar_firma():
    cuerpo = b'{"a":1}'
    assert webhook.verificar_firma(cuerpo, firma(cuerpo), SECRETO)
    assert webhook.verificar_firma(cuerpo, firma(cuerpo).upper().replace("SHA256=", "sha256="), SECRETO)
    assert not webhook.verificar_firma(cuerpo + b" ", firma(cuerpo), SECRETO)
    assert not webhook.verificar_firma(cuerpo, firma(cuerpo, "otro"), SECRETO)
    assert not webhook.verificar_firma(cuerpo, None, SECRETO)
    assert not webhook.verificar_firma(cuerpo, "sha1=abc", SECRETO)
    assert not webhook.verificar_firma(cuerpo, firma(cuerpo, ""), "")
    assert not webhook.verificar_firma(cuerpo, "sha256=ñ", SECRETO)


def test_post_bien_firmado_guarda_y_contesta(cliente, conn):
    r = enviar(cliente, feed(comentario()))
    assert r.status_code == 200 and r.text == "EVENT_RECEIVED"
    c = conn.execute("SELECT * FROM comentarios").fetchone()
    assert (c["id"], c["post_id"], c["user_id"], c["nombre"], c["texto"], c["estado"]) == (
        "c1", POST, "u1", "Ana López", "info", "pendiente")
    assert c["comentado_en"] == "2025-11-24T18:00:00+00:00" and c["es_respuesta"] == 0
    aviso = conn.execute("SELECT * FROM avisos_meta").fetchone()
    assert aviso["firma_ok"] == 1 and aviso["campo"] == "feed" and "Ana" not in aviso["resumen"]


def test_firma_mala_o_ausente_401_y_se_apunta_como_mucho_una_vez_por_minuto(cliente, conn):
    assert enviar(cliente, feed(comentario()), cabecera=firma(b"otra cosa")).status_code == 401
    for _ in range(20):
        assert enviar(cliente, feed(comentario()), cabecera="").status_code == 401
    assert conn.execute("SELECT COUNT(*) FROM comentarios").fetchone()[0] == 0
    assert [tuple(f) for f in conn.execute("SELECT firma_ok, resumen FROM avisos_meta")] == [
        (0, "firma no válida (1 rechazo(s) desde el último apunte)")]
    webhook._rechazos["ultimo"] -= timedelta(minutes=1)  # pasa un minuto
    assert enviar(cliente, feed(comentario()), cabecera="").status_code == 401
    assert conn.execute("SELECT resumen FROM avisos_meta ORDER BY id DESC").fetchone()[0] == (
        "firma no válida (21 rechazo(s) desde el último apunte)")


def test_json_demasiado_anidado_400(cliente):
    """Revisión: un JSON con 200 000 corchetes tumbaba la petición con RecursionError (500)."""
    cuerpo = (b"[" * 200000 + b"]" * 200000)[:1000000]
    assert enviar(cliente, None, crudo=cuerpo).status_code == 400


def test_comentario_borrado_antes_del_dm(cliente, conn):
    assert enviar(cliente, feed(comentario("c1"), comentario("c2", quien=("u2", "Luis")))).status_code == 200
    with conn:
        conn.execute("UPDATE comentarios SET estado = 'completado', dm_en = ? WHERE id = 'c2'", (iso(AHORA),))
    borrar = [{"item": "comment", "verb": "remove", "comment_id": c, "post_id": POST} for c in ("c1", "c2", "nada")]
    assert enviar(cliente, feed(*borrar)).status_code == 200
    assert tuple(conn.execute("SELECT estado, motivo FROM comentarios WHERE id = 'c1'").fetchone()) == (
        "saltado", "comentario_borrado")
    assert conn.execute("SELECT estado FROM comentarios WHERE id = 'c2'").fetchone()[0] == "completado"
    assert conn.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'comentario_borrado'").fetchone()[0] == 1
    assert "3 borrado(s)" in conn.execute("SELECT resumen FROM avisos_meta ORDER BY id DESC").fetchone()[0]


def test_comentario_borrado_con_el_dm_en_el_aire_no_se_toca(conn):
    webhook.guardar(conn, webhook.parsear_comentarios(feed(comentario("c1"))), [], AHORA)
    with conn:
        conn.execute("UPDATE comentarios SET estado = 'reintentar', motivo = 'dm_incierto'")
    webhook.guardar(conn, [], [], AHORA, borrados=["c1"])
    assert tuple(conn.execute("SELECT estado, motivo FROM comentarios").fetchone()) == ("reintentar", "dm_incierto")


def test_parsear_borrados():
    cuerpo = feed({"item": "comment", "verb": "remove", "comment_id": "c9", "post_id": POST},
                  {"item": "comment", "verb": "edited", "comment_id": "c8", "post_id": POST},
                  {"item": "reaction", "verb": "remove", "comment_id": "c7"})
    assert webhook.parsear_borrados(cuerpo) == ["c9"]
    assert webhook.parsear_comentarios(cuerpo) == []
    assert webhook.parsear_borrados({"object": "instagram"}) == [] and webhook.parsear_borrados(None) == []


def test_sin_secreto_de_la_app_no_se_acepta_nada(conn):
    app = FastAPI()
    app.include_router(webhook.router)
    cuerpo = json.dumps(feed(comentario())).encode()
    r = TestClient(app).post("/webhook", content=cuerpo, headers={"X-Hub-Signature-256": firma(cuerpo, "")})
    assert r.status_code == 401 and conn.execute("SELECT COUNT(*) FROM comentarios").fetchone()[0] == 0


def test_cuerpo_de_mas_de_1_mb_413(cliente, conn):
    grande = b'{"x":"' + b"a" * (1024 * 1024) + b'"}'
    assert enviar(cliente, None, crudo=grande).status_code == 413
    assert conn.execute("SELECT COUNT(*) FROM avisos_meta").fetchone()[0] == 0


def test_json_ilegible_400(cliente):
    assert enviar(cliente, None, crudo=b"{no es json").status_code == 400
    assert enviar(cliente, None, crudo=b"\xff\xfe").status_code == 400


def test_otra_pagina_se_ignora(cliente, conn):
    assert enviar(cliente, feed(comentario(), pagina="999")).status_code == 200
    assert conn.execute("SELECT COUNT(*) FROM comentarios").fetchone()[0] == 0


def test_el_mismo_aviso_dos_veces_un_solo_comentario(cliente, conn):
    for _ in range(2):
        assert enviar(cliente, feed(comentario())).status_code == 200
    assert conn.execute("SELECT COUNT(*) FROM comentarios").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM publicaciones").fetchone()[0] == 1


# ---------------------------------------------------------------- parseo de comentarios


def test_parsea_un_comentario_nuevo():
    [e] = webhook.parsear_comentarios(feed(comentario()))
    assert e == webhook.EventoComentario(comment_id="c1", post_id=POST, user_id="u1", nombre="Ana López",
                                         texto="info", comentado_en="2025-11-24T18:00:00+00:00", es_respuesta=False,
                                         page_id=PAGINA)


def test_ignora_lo_que_no_es_un_comentario_nuevo():
    ruido = [
        {"item": "comment", "verb": "edited", "comment_id": "c", "post_id": "p", "message": "x"},
        {"item": "comment", "verb": "remove", "comment_id": "c", "post_id": "p"},
        {"item": "comment", "verb": "hide", "comment_id": "c", "post_id": "p"},
        {"item": "reaction", "verb": "add", "post_id": "p", "reaction_type": "like"},
        {"item": "like", "verb": "add", "post_id": "p"},
        {"item": "status", "verb": "add", "post_id": "p", "message": "x"},
        {"item": "share", "verb": "add", "post_id": "p", "share_id": "s"},
        {"item": "comment", "verb": "add", "post_id": "p"},  # sin comment_id
        {"item": "comment", "verb": "add", "comment_id": "c"},  # sin post_id
        {"item": "comment", "verb": "add", "comment_id": "../x", "post_id": "p"},  # id raro
    ]
    for valor in ruido:
        assert webhook.parsear_comentarios(feed(valor)) == [], valor
    assert webhook.parsear_comentarios(feed(comentario(), objeto="instagram")) == []
    otro_campo = {"object": "page", "entry": [{"id": PAGINA, "changes": [{"field": "mention", "value": comentario()}]}]}
    assert webhook.parsear_comentarios(otro_campo) == []


def test_sticker_sin_message_entra_con_texto_vacio():
    [e] = webhook.parsear_comentarios(feed(comentario(mensaje=None)))
    assert e.texto == "" and e.comment_id == "c1"


def test_respuesta_a_otro_comentario():
    [e] = webhook.parsear_comentarios(feed(comentario("c2", padre="c1")))
    assert e.es_respuesta
    [e] = webhook.parsear_comentarios(feed(comentario("c3", padre=None)))
    assert not e.es_respuesta


def test_varios_entry_y_changes():
    cuerpo = {"object": "page", "entry": [
        {"id": PAGINA, "changes": [{"field": "feed", "value": comentario("c1")},
                                   {"field": "feed", "value": {"item": "reaction", "verb": "add", "post_id": "p"}},
                                   {"field": "feed", "value": comentario("c2", quien=("u2", "Luis"))}]},
        {"id": PAGINA, "changes": [{"field": "feed", "value": comentario("c3", post=f"{PAGINA}_2")}]}]}
    assert [e.comment_id for e in webhook.parsear_comentarios(cuerpo)] == ["c1", "c2", "c3"]


def test_aguanta_basura_sin_romperse():
    raros = [{}, None, [], "texto", 3, {"object": "page"}, {"object": "page", "entry": None},
             {"object": "page", "entry": [None, 1, "x", {}]}, {"object": "page", "entry": [{"changes": [None, {}]}]},
             {"object": "page", "entry": [{"changes": [{"field": "feed", "value": None}]}]},
             {"object": "page", "entry": [{"changes": [{"field": "feed", "value": "x"}]}]},
             {"object": "page", "entry": [{"messaging": [None, {}, {"message": "x"}, {"sender": "x"}]}]},
             feed(comentario(quien=None)), feed(comentario(**{"from": "x"})),
             feed(comentario(created_time="mañana")), feed(comentario(created_time=10**20)),
             feed(comentario(message={"a": 1}))]
    for cuerpo in raros:
        webhook.parsear_comentarios(cuerpo)
        webhook.parsear_mensajes(cuerpo)
    [e] = webhook.parsear_comentarios(feed(comentario(quien=None)))
    assert e.user_id is None and e.nombre is None
    [e] = webhook.parsear_comentarios(feed(comentario(created_time="2026-11-24T18:00:00+0000")))
    assert e.comentado_en == "2026-11-24T18:00:00+00:00"
    [e] = webhook.parsear_comentarios(feed(comentario(created_time="mañana", message={"a": 1})))
    assert e.comentado_en is None and e.texto == ""
    [e] = webhook.parsear_comentarios(feed(comentario(cid=12345, post=678)))
    assert (e.comment_id, e.post_id) == ("12345", "678")


# ---------------------------------------------------------------- mensajes


def mensajeria(*eventos, pagina=PAGINA):
    return {"object": "page", "entry": [{"id": pagina, "time": 1, "messaging": list(eventos)}]}


def mensaje(texto="hola", mid="m1", psid="psid-1", **extra):
    m = {"sender": {"id": psid}, "recipient": {"id": PAGINA}, "timestamp": 1764007200000,
         "message": {"mid": mid, "text": texto}}
    m["message"].update(extra)
    return m


def test_parsea_mensajes_e_ignora_ecos_entregas_lecturas_y_sin_texto():
    cuerpo = mensajeria(
        mensaje("mi número es 801 555 1234"),
        mensaje("eco", mid="m2", is_echo=True),
        {"sender": {"id": "psid-1"}, "recipient": {"id": PAGINA}, "delivery": {"mids": ["m1"]}},
        {"sender": {"id": "psid-1"}, "recipient": {"id": PAGINA}, "read": {"watermark": 1}},
        {"sender": {"id": "psid-1"}, "recipient": {"id": PAGINA}, "message": {"mid": "m3", "attachments": [{}]}},
        mensaje("   ", mid="m4"),
        mensaje("de la página", mid="m5", psid=PAGINA),
    )
    [e] = webhook.parsear_mensajes(cuerpo)
    assert e == webhook.EventoMensaje(mid="m1", psid="psid-1", texto="mi número es 801 555 1234",
                                      recibido_en="2025-11-24T18:00:00+00:00", page_id=PAGINA, es_eco=False)
    assert webhook.parsear_comentarios(cuerpo) == []


def test_mensajes_se_guardan_una_vez(cliente, conn):
    for _ in range(2):
        assert enviar(cliente, mensajeria(mensaje("hola"))).status_code == 200
    filas = conn.execute("SELECT * FROM mensajes").fetchall()
    assert len(filas) == 1 and filas[0]["de"] == "persona" and filas[0]["procesado"] == 0
    assert filas[0]["mid"] == "m1" and filas[0]["user_id"] == "psid-1"
    assert conn.execute("SELECT campo FROM avisos_meta").fetchone()[0] == "messages"


# ---------------------------------------------------------------- guardar


def test_guardar_en_una_transaccion_con_poda_de_avisos(conn):
    with conn:
        conn.execute("INSERT INTO avisos_meta (recibido_en, campo, resumen, firma_ok) VALUES (?, 'feed', 'viejo', 1)",
                     (iso(AHORA - timedelta(days=8)),))
    comentarios = webhook.parsear_comentarios(feed(comentario("c1"), comentario("c2", post=f"{PAGINA}_2")))
    webhook.guardar(conn, comentarios, [], AHORA)
    webhook.guardar(conn, comentarios, [], AHORA)
    assert conn.execute("SELECT COUNT(*) FROM comentarios").fetchone()[0] == 2
    assert {f[0] for f in conn.execute("SELECT id FROM publicaciones")} == {POST, f"{PAGINA}_2"}
    assert [f[0] for f in conn.execute("SELECT resumen FROM avisos_meta")] == [
        "2 comentario(s) (2 nuevo(s)), 0 mensaje(s) (0 nuevo(s))",
        "2 comentario(s) (0 nuevo(s)), 0 mensaje(s) (0 nuevo(s))"]
    assert not conn.in_transaction


def test_guardar_si_algo_falla_no_deja_nada_a_medias(conn, monkeypatch):
    def roto(*_a, **_k):
        raise RuntimeError("disco lleno")

    monkeypatch.setattr(webhook, "_aviso", roto)  # falla lo último: lo de antes tampoco se guarda
    with pytest.raises(RuntimeError):
        webhook.guardar(conn, webhook.parsear_comentarios(feed(comentario("c1"))), [], AHORA)
    assert not conn.in_transaction
    assert conn.execute("SELECT COUNT(*) FROM comentarios").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM avisos_meta").fetchone()[0] == 0


def test_el_comentario_de_la_propia_pagina_se_guarda_y_procesar_decide(cliente, conn):
    assert enviar(cliente, feed(comentario(quien=(PAGINA, "SALVAJE")))).status_code == 200
    assert conn.execute("SELECT estado, user_id FROM comentarios").fetchone()[:] == ("pendiente", PAGINA)
