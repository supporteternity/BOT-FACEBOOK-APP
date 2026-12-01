"""Puerta pública (bot/publico.py): lo único que el túnel de Cloudflare deja ver desde internet. Sin VPS (decisión del
usuario, 1 dic): solo el webhook, las páginas legales y /salud; el panel no existe ahí."""

import hashlib
import hmac
import json

import pytest
from conftest import PAGINA
from fastapi.testclient import TestClient
from starlette.requests import Request

from bot import config, publico, webhook
from panel import app as panel_app

SECRETO = "secreto-de-la-app"
VERIFICAR = "token-de-verificacion"
TUNEL = "abc-def-ghi.trycloudflare.com"


@pytest.fixture(autouse=True)
def sin_rechazos_previos(monkeypatch):
    monkeypatch.setattr(webhook, "_rechazos", {"n": 0, "ultimo": None})


@pytest.fixture
def entorno(conn, monkeypatch):
    for var in ("PUBLICO_DOMINIO", "PUBLICO_PUERTO", "PANEL_DOMINIO"):
        monkeypatch.delenv(var, raising=False)
    config.guardar_secretos({"META_APP_SECRET": SECRETO, "META_VERIFY_TOKEN": VERIFICAR, "META_PAGE_ID": PAGINA,
                             "PANEL_CONTRASENA": "clave-panel", "NOMBRE_LEGAL": "Academia Salvaje LLC",
                             "CONTACTO_EMAIL": "privacidad@salvaje-ejemplo.com"})
    return conn


def puerta(host: str = TUNEL) -> TestClient:
    return TestClient(publico.crear_app(), base_url=f"https://{host}")


def firma(cuerpo: bytes) -> str:
    return "sha256=" + hmac.new(SECRETO.encode(), cuerpo, hashlib.sha256).hexdigest()


def aviso_comentario(cid: str) -> bytes:
    return json.dumps({"object": "page", "entry": [{"id": PAGINA, "time": 1, "changes": [{"field": "feed", "value": {
        "item": "comment", "verb": "add", "comment_id": cid, "post_id": f"{PAGINA}_1", "parent_id": f"{PAGINA}_1",
        "from": {"id": "u1", "name": "Ana"}, "message": "info", "created_time": 1764007200}}]}]}).encode()


# ---------------------------------------------------------------- nada del panel


@pytest.mark.parametrize("metodo,ruta", [
    ("GET", "/"), ("GET", "/entrar"), ("POST", "/entrar"), ("POST", "/entrar/crear"), ("GET", "/admin"),
    ("GET", "/admin/perfil"), ("GET", "/api/perfil/latido"), ("POST", "/api/perfil/latido"), ("GET", "/leads.csv"),
    ("GET", "/registro.csv"), ("GET", "/admin/linea.csv"), ("GET", "/conexion"), ("POST", "/conexion"),
    ("GET", "/ajustes"), ("GET", "/leads"), ("GET", "/usuarios"), ("POST", "/pausar"), ("GET", "/docs"),
    ("GET", "/openapi.json"), ("GET", "/webhook/"), ("GET", "/estaticos/../app.py"),
])
def test_lo_del_panel_no_existe_en_la_puerta(entorno, metodo, ruta):
    r = puerta().request(metodo, ruta, follow_redirects=False)
    assert r.status_code == 404
    assert "set-cookie" not in r.headers
    assert r.headers["X-Frame-Options"] == "DENY"


def test_salud_sin_datos_internos(entorno):
    r = puerta().get("/salud")
    assert r.status_code == 200 and r.json() == {"ok": True}


@pytest.mark.parametrize("ruta,texto", [("/privacidad", "Política de privacidad"), ("/terminos", "Términos"),
                                        ("/borrado-datos", "Borrado")])
def test_paginas_legales_sin_cookies_ni_usuario(entorno, ruta, texto):
    r = puerta().get(ruta)
    assert r.status_code == 200 and texto in r.text
    assert "Academia Salvaje LLC" in r.text and "privacidad@salvaje-ejemplo.com" in r.text
    assert "set-cookie" not in r.headers
    assert "/salir" not in r.text and "Cerrar sesión" not in r.text
    nonce = r.headers["Content-Security-Policy"].split("'nonce-")[1].split("'")[0]
    assert f'nonce="{nonce}"' in r.text


def test_estilo_de_las_paginas_legales(entorno):
    assert puerta().get("/estaticos/estilo.css").status_code == 200


def test_cabeceras_de_seguridad(entorno):
    h = puerta().get("/salud").headers
    assert "default-src 'self'" in h["Content-Security-Policy"] and "frame-ancestors 'none'" in h[
        "Content-Security-Policy"]
    assert h["X-Content-Type-Options"] == "nosniff" and h["Cache-Control"] == "no-store"
    assert h["Strict-Transport-Security"].startswith("max-age=")


# ---------------------------------------------------------------- dirección (Host)


@pytest.mark.parametrize("host", [TUNEL, "otro-nombre.trycloudflare.com", "127.0.0.1:8767", "localhost"])
def test_hosts_que_valen(entorno, host):
    assert puerta(host).get("/salud").status_code == 200


@pytest.mark.parametrize("host", ["otra-web.example", f"{TUNEL}.otra-web.example", "a.b.trycloudflare.com",
                                  "trycloudflare.com", "203.0.113.7", "bot.salvaje-ejemplo.com"])
def test_hosts_que_no_valen(entorno, host):
    r = puerta(host).get("/salud")
    assert r.status_code == 400 and r.headers["X-Frame-Options"] == "DENY"


def test_dominio_fijo(entorno):
    config.guardar_secretos({"PUBLICO_DOMINIO": "https://Bot.Salvaje-Ejemplo.com/"})
    assert publico.dominio_fijo() == "bot.salvaje-ejemplo.com"
    assert puerta("bot.salvaje-ejemplo.com").get("/salud").status_code == 200
    assert puerta("otro.salvaje-ejemplo.com").get("/salud").status_code == 400


def test_puerto(entorno, monkeypatch):
    assert publico.puerto() == 8767
    config.guardar_secretos({"PUBLICO_PUERTO": "9001"})
    assert publico.puerto() == 9001
    monkeypatch.setenv("PUBLICO_PUERTO", "9002")
    assert publico.puerto() == 9002
    monkeypatch.setenv("PUBLICO_PUERTO", "no")
    assert publico.puerto() == 8767


# ---------------------------------------------------------------- el webhook, igual que en el panel


def _panel() -> TestClient:
    return TestClient(panel_app.crear_app(), base_url="http://127.0.0.1:8766")


def test_verificacion_igual_que_en_el_panel(entorno):
    bien = {"hub.mode": "subscribe", "hub.verify_token": VERIFICAR, "hub.challenge": "1158201444"}
    for cliente in (puerta(), _panel()):
        r = cliente.get("/webhook", params=bien)
        assert r.status_code == 200 and r.text == "1158201444"
        assert cliente.get("/webhook", params={**bien, "hub.verify_token": "otro"}).status_code == 403


def test_aviso_con_firma_se_guarda_igual_que_en_el_panel(entorno):
    for cid, cliente in (("c-puerta", puerta()), ("c-panel", _panel())):
        cuerpo = aviso_comentario(cid)
        r = cliente.post("/webhook", content=cuerpo, headers={"X-Hub-Signature-256": firma(cuerpo)})
        assert r.status_code == 200 and r.text == "EVENT_RECEIVED"
    filas = entorno.execute("SELECT id, estado FROM comentarios ORDER BY id").fetchall()
    assert [(f["id"], f["estado"]) for f in filas] == [("c-panel", "pendiente"), ("c-puerta", "pendiente")]


def test_firma_mala_y_cuerpo_grande(entorno):
    p = puerta()
    cuerpo = aviso_comentario("c1")
    assert p.post("/webhook", content=cuerpo, headers={"X-Hub-Signature-256": "sha256=00"}).status_code == 401
    assert p.post("/webhook", content=cuerpo).status_code == 401
    grande = b"x" * (webhook.MAX_CUERPO + 1)
    assert p.post("/webhook", content=grande, headers={"X-Hub-Signature-256": firma(grande)}).status_code == 413
    assert entorno.execute("SELECT COUNT(*) FROM comentarios").fetchone()[0] == 0


# ---------------------------------------------------------------- el panel no confunde el túnel con un acceso local


def _peticion(host: str, cliente: str = "127.0.0.1", **cabeceras) -> Request:
    lista = [(b"host", host.encode())] + [(k.encode(), v.encode()) for k, v in cabeceras.items()]
    return Request({"type": "http", "method": "GET", "path": "/", "headers": lista, "client": (cliente, 1234)})


def test_por_tunel_no_confunde_cloudflare_con_local():
    """cloudflared corre en esta computadora: sus peticiones llegan desde 127.0.0.1, pero con el Host del túnel (y
    a la puerta 8767, nunca al panel 8766). Nada de eso cuenta como acceso local."""
    assert panel_app.por_tunel(_peticion("127.0.0.1:8766"))
    assert not panel_app.por_tunel(_peticion(TUNEL))
    assert not panel_app.por_tunel(_peticion(TUNEL, **{"cf-connecting-ip": "203.0.113.9",
                                                       "x-forwarded-for": "203.0.113.9"}))
    assert not panel_app.por_tunel(_peticion("127.0.0.1:8766", **{"x-forwarded-for": "203.0.113.9"}))


def test_el_panel_rechaza_el_host_del_tunel(entorno):
    c = TestClient(panel_app.crear_app(), base_url=f"https://{TUNEL}")
    for ruta in ("/entrar", "/", "/salud"):
        assert c.get(ruta, follow_redirects=False).status_code == 400
    r = c.post("/entrar/crear", data={"nueva": "del-atacante", "repetida": "del-atacante"}, follow_redirects=False)
    assert r.status_code == 400


def test_la_puerta_escucha_solo_en_local():
    assert publico.HOST == "127.0.0.1"
    assert config.PUBLICO_PUERTO_POR_DEFECTO != config.PANEL_PUERTO_POR_DEFECTO
