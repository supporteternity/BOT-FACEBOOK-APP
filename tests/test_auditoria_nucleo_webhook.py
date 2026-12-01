"""Auditoría del núcleo (1 dic): el webhook ante cuerpos hostiles (bien firmados: quien tenga el secreto o Meta con
un formato inesperado). Nunca un 500 ni un comentario a medias."""

import json

import pytest
from conftest import PAGINA
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_webhook import SECRETO, VERIFICAR, comentario, feed, firma

from bot import config, webhook

POST = f"{PAGINA}_1"


@pytest.fixture(autouse=True)
def sin_rechazos_previos(monkeypatch):
    monkeypatch.setattr(webhook, "_rechazos", {"n": 0, "ultimo": None})


@pytest.fixture
def cliente(conn):
    config.guardar_secretos({"META_APP_SECRET": SECRETO, "META_VERIFY_TOKEN": VERIFICAR, "META_PAGE_ID": PAGINA})
    app = FastAPI()
    app.include_router(webhook.router)
    return TestClient(app, raise_server_exceptions=False)


def _post(cliente, cuerpo: bytes, **cabeceras):
    return cliente.post("/webhook", content=cuerpo, headers={"X-Hub-Signature-256": firma(cuerpo), **cabeceras})


def test_chunked_de_mas_de_1_mb_sin_content_length_413(cliente, conn):
    trozo = b"a" * 65536

    def trozos():
        yield b'{"x":"'
        for _ in range(20):
            yield trozo
        yield b'"}'

    r = cliente.post("/webhook", content=trozos(), headers={"X-Hub-Signature-256": "sha256=00"})
    assert r.status_code == 413
    assert conn.execute("SELECT COUNT(*) FROM avisos_meta").fetchone()[0] == 0


@pytest.mark.parametrize("valor", [
    {"comment_id": ["c1"]}, {"comment_id": None}, {"comment_id": 12345.5}, {"post_id": {"a": 1}},
    {"from": ["u1", "Ana"]}, {"from": {"id": {"x": 1}, "name": ["Ana"]}}, {"message": {"text": "hola"}},
    {"created_time": float("nan")}, {"created_time": 10 ** 30}, {"created_time": "mañana"}, {"verb": ["add"]},
    {"parent_id": [1, 2]},
])
def test_tipos_inesperados_en_un_comentario_no_dan_500(cliente, conn, valor):
    cuerpo = json.dumps(feed({**comentario("c1"), **valor})).encode()
    r = _post(cliente, cuerpo)
    assert r.status_code == 200
    fila = conn.execute("SELECT * FROM comentarios").fetchone()
    if fila is not None:  # si entra, entra completo y con texto
        assert fila["id"] and fila["post_id"] and isinstance(fila["texto"], str)


@pytest.mark.parametrize("cuerpo", [
    {"object": "page", "entry": None}, {"object": "page", "entry": {"id": PAGINA}}, {"object": "page", "entry": [None, 1, "x"]},
    {"object": "page", "entry": [{"id": PAGINA, "changes": "x", "messaging": {"a": 1}}]},
    {"object": "page", "entry": [{"id": PAGINA, "messaging": [{"sender": "x", "message": "hola"}]}]},
    [], 12, "texto", None,
])
def test_formas_raras_del_aviso_no_dan_500(cliente, cuerpo):
    assert _post(cliente, json.dumps(cuerpo).encode()).status_code == 200


def test_un_aviso_con_miles_de_cambios(cliente, conn):
    cuerpo = json.dumps(feed(*[comentario(f"c{i}", quien=(f"u{i}", "Ana")) for i in range(4000)])).encode()
    assert len(cuerpo) < webhook.MAX_CUERPO
    assert _post(cliente, cuerpo).status_code == 200
    assert conn.execute("SELECT COUNT(*) FROM comentarios").fetchone()[0] == 4000


def test_content_length_raro_413(cliente):
    cuerpo = json.dumps(feed(comentario())).encode()
    for largo in ("-1", "abc", str(10 ** 30)):
        r = cliente.post("/webhook", content=cuerpo, headers={"X-Hub-Signature-256": firma(cuerpo),
                                                               "Content-Length": largo})
        assert r.status_code in (400, 413)


def test_firma_con_caracteres_no_ascii_401(cliente):
    cuerpo = b"{}"
    r = cliente.post("/webhook", content=cuerpo, headers={"X-Hub-Signature-256": "sha256=ñ".encode("latin-1")})
    assert r.status_code == 401
