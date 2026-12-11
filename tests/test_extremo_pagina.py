"""Página de punta a punta, sin internet: lo que Meta mandaría al túnel entra por la puerta pública de verdad (firma
HMAC), el proceso «trabajar» de verdad (`Trabajador.vuelta`) lo atiende con el Graph falso, y el teléfono que la
persona contesta por Messenger acaba en lead, correo (SMTP local), webhook de GoHighLevel (servidor en 127.0.0.1) y
`confirmar_numero`. También quien no acepta mensajes: solo `respuesta_alt`, nunca «revisa tus mensajes»."""

import hashlib
import hmac
import json
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from conftest import AHORA, PAGINA
from fastapi.testclient import TestClient
from graph_falso import GraphFalso, error
from smtp_local import ServidorLocal

from bot import alertas, config, publico, textos, trabajador, webhook

SECRETO = "secreto-de-la-app"
TUNEL = "abc-def-ghi.trycloudflare.com"
POST = f"{PAGINA}_7"
ANA, LUIS = "psid-ana", "psid-luis"


@pytest.fixture(autouse=True)
def sin_rechazos_previos(monkeypatch):
    monkeypatch.setattr(webhook, "_rechazos", {"n": 0, "ultimo": None})


@pytest.fixture
def gohighlevel(monkeypatch):
    recibido = []

    class Manejador(BaseHTTPRequestHandler):
        def do_POST(self):
            recibido.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Manejador)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(config, "WEBHOOK_SOLO_PUBLICO", False)
    yield f"http://127.0.0.1:{srv.server_port}/hook", recibido
    srv.shutdown()


@pytest.fixture
def smtp(monkeypatch):
    with ServidorLocal() as s:
        monkeypatch.setattr(alertas, "_contexto_tls", s.contexto_cliente)
        yield s


@pytest.fixture
def pagina(conn, smtp, gohighlevel, monkeypatch):
    for var in ("PUBLICO_DOMINIO", "PUBLICO_PUERTO", "PANEL_DOMINIO"):
        monkeypatch.delenv(var, raising=False)
    config.guardar_secretos({"META_APP_SECRET": SECRETO, "META_VERIFY_TOKEN": "verificar", "META_PAGE_ID": PAGINA,
                             **smtp.datos()})
    textos.sembrar(conn)
    config.guardar(conn, "modo_prueba", False)
    config.guardar(conn, "landing", "https://salvaje.example/info")
    config.guardar(conn, "emails_alerta", ["dueno@salvaje.example"])
    config.guardar(conn, "webhook_leads", gohighlevel[0])
    return conn


def firmado(puerta: TestClient, cuerpo: dict) -> int:
    crudo = json.dumps(cuerpo).encode()
    firma = "sha256=" + hmac.new(SECRETO.encode(), crudo, hashlib.sha256).hexdigest()
    return puerta.post("/webhook", content=crudo, headers={"X-Hub-Signature-256": firma}).status_code


def aviso_comentario(cid: str, psid: str, nombre: str) -> dict:
    return {"object": "page", "entry": [{"id": PAGINA, "time": 1, "changes": [{"field": "feed", "value": {
        "item": "comment", "verb": "add", "comment_id": cid, "post_id": POST, "parent_id": POST,
        "from": {"id": psid, "name": nombre}, "message": "info", "created_time": int(AHORA.timestamp())}}]}]}


def aviso_mensaje(mid: str, psid: str, texto: str, cuando) -> dict:
    return {"object": "page", "entry": [{"id": PAGINA, "time": 1, "messaging": [{
        "sender": {"id": psid}, "recipient": {"id": PAGINA}, "timestamp": int(cuando.timestamp() * 1000),
        "message": {"mid": mid, "text": texto}}]}]}


def test_pagina_de_punta_a_punta(pagina, smtp, gohighlevel):
    conn, (_, ghl) = pagina, gohighlevel
    puerta = TestClient(publico.crear_app(), base_url=f"https://{TUNEL}")
    falso = GraphFalso()
    # Luis no acepta mensajes (10903): su DM falla y solo recibe la respuesta alternativa.
    falso.respuestas["dm"] = []
    dms = {"c-ana": (200, {"recipient_id": ANA, "message_id": "m_ana"}), "c-luis": error(10903)}
    original = falso.manejar

    def manejar(request):
        cuerpo = json.loads(request.content) if request.content else {}
        cid = (cuerpo.get("recipient") or {}).get("comment_id")
        if cid in dms:
            falso.respuestas["dm"] = [dms[cid]]
        return original(request)

    falso.manejar = manejar
    t = trabajador.Trabajador(conn, falso.graph, espera_corta=(0.0, 0.0), espera_larga=5.0)

    # 1. Meta avisa de dos comentarios (y reenvía uno: no se duplica).
    assert firmado(puerta, aviso_comentario("c-ana", ANA, "Ana López")) == 200
    assert firmado(puerta, aviso_comentario("c-ana", ANA, "Ana López")) == 200
    assert firmado(puerta, aviso_comentario("c-luis", LUIS, "Luis Pérez")) == 200
    assert conn.execute("SELECT COUNT(*) FROM comentarios").fetchone()[0] == 2

    # 2. Una vuelta de «trabajar»: DM y, solo si llegó, «revisa tus mensajes»; si no, `respuesta_alt`.
    ahora = AHORA + timedelta(minutes=1)
    for i in range(10):
        t.vuelta(ahora + timedelta(seconds=i))
    estados = dict(conn.execute("SELECT id, estado FROM comentarios").fetchall())
    assert estados == {"c-ana": "completado", "c-luis": "completado_alt"}
    assert [d["cuerpo"]["recipient"] for d in falso.de("dm")] == [{"comment_id": "c-ana"}, {"comment_id": "c-luis"}]
    assert "salvaje.example/info" in falso.de("dm")[0]["cuerpo"]["message"]["text"]
    publicadas = {r["url"].split("/")[-2]: r["cuerpo"]["message"] for r in falso.de("respuesta")}
    assert set(publicadas) == {"c-ana", "c-luis"}
    fabrica = textos.TEXTOS_DE_FABRICA
    hechas = {(f[0], f[1]) for f in conn.execute("SELECT comentario_id, tipo FROM acciones WHERE resultado = 'ok' "
                                                   "AND tipo IN ('dm', 'respuesta', 'respuesta_alt')")}
    assert hechas == {("c-ana", "dm"), ("c-ana", "respuesta"), ("c-luis", "respuesta_alt")}
    assert "Ana" in publicadas["c-ana"] and "Luis" in publicadas["c-luis"]

    # 3. Ana contesta por Messenger con su teléfono → lead, correo, GoHighLevel y confirmación.
    assert firmado(puerta, aviso_mensaje("m-1", ANA, "Mi número es (801) 555-1234", ahora)) == 200
    for i in range(5):
        t.vuelta(ahora + timedelta(minutes=1, seconds=i))
    lead = conn.execute("SELECT * FROM leads").fetchone()
    assert lead["telefono"] == "8015551234" and lead["post_id"] == POST and lead["confirmacion"] == "enviada"
    assert len(smtp.mensajes) == 1 and "801 555 1234" in smtp.mensajes[0].get_payload(decode=True).decode()
    assert [(g["nombre"], g["telefono"]) for g in ghl] == [("Ana López", "8015551234")]
    [confirmacion] = falso.de("mensaje")
    assert confirmacion["cuerpo"]["recipient"] == {"id": ANA}
    assert confirmacion["cuerpo"]["message"]["text"] in fabrica["confirmar_numero"]
    # Nada se duplicó: un DM por persona, una respuesta por comentario.
    assert len(falso.de("dm")) == 2 and len(falso.de("respuesta")) == 2
    assert conn.execute("SELECT ultimo_latido FROM estado_bot WHERE id = 1").fetchone()[0]
