"""Auditoría (1 dic): cambios entre zonas que aplica el coordinador.

- Correo: un puerto con dígitos Unicode («²») o una contraseña con un separador de línea que `.env` no admite
  daban un error 500 en vez de un aviso en el formulario.
"""

import pytest
from fastapi.testclient import TestClient

from bot import alertas, config
from panel import app as panel_app

USUARIO = "alertas.academia@gmail.com"


@pytest.fixture
def panel(conn, monkeypatch):
    config.guardar_secretos({"PANEL_CONTRASENA": "segura123"})
    monkeypatch.setattr(alertas, "probar_correo", lambda datos, a: None)  # sin red: la prueba «sale bien»
    c = TestClient(panel_app.crear_app(), base_url="http://127.0.0.1", raise_server_exceptions=False)
    c.post("/entrar", data={"contrasena": "segura123"})
    return c


def test_puerto_con_digitos_unicode_es_un_aviso_no_un_500(panel):
    r = panel.post("/correo", data={"proveedor": "otro", "correo": USUARIO, "clave": "x",
                                    "servidor": "smtp.ejemplo.com", "puerto": "²"})
    assert r.status_code == 400 and "El puerto es un número" in r.text
    assert config.cargar_secretos().get("SMTP_PUERTO") is None


@pytest.mark.parametrize("separador", ["\x85", " ", "\x0b"])
def test_contrasena_con_salto_de_linea_raro_es_un_aviso_no_un_500(panel, separador):
    r = panel.post("/correo", data={"proveedor": "otro", "correo": USUARIO, "clave": f"abc{separador}def",
                                    "servidor": "smtp.ejemplo.com", "puerto": "587"})
    assert r.status_code == 400 and "salto de línea" in r.text
    assert config.cargar_secretos().get("SMTP_CONTRASENA") is None


# ---------------------------------------------------------------- B5: el primer Dueño solo por túnel (decisión 1 dic)

DOMINIO = "bot.salvaje.com"
CREAR = {"nueva": "clave-del-dueno", "repetida": "clave-del-dueno"}


def _sin_usuarios(conn):
    return conn.execute("SELECT COUNT(*) FROM usuarios").fetchone()[0] == 0


def test_desde_internet_no_se_crea_el_dueno_y_se_explica(conn):
    config.guardar_secretos({"PANEL_DOMINIO": DOMINIO, "PANEL_HTTPS": "1"})
    c = TestClient(panel_app.crear_app(), base_url=f"https://{DOMINIO}", client=("127.0.0.1", 40000))
    cabeceras = {"X-Forwarded-For": "203.0.113.66"}
    pagina = c.get("/entrar", headers=cabeceras)
    assert "túnel" in pagina.text and 'action="/entrar/crear"' not in pagina.text
    r = c.post("/entrar/crear", data=CREAR, headers=cabeceras, follow_redirects=False)
    assert r.status_code == 403 and "túnel" in r.text
    assert _sin_usuarios(conn)


def test_por_tunel_si_se_crea_el_dueno(conn):
    config.guardar_secretos({"PANEL_DOMINIO": DOMINIO, "PANEL_HTTPS": "1"})
    c = TestClient(panel_app.crear_app(), base_url="http://127.0.0.1:8766", client=("127.0.0.1", 40000))
    assert 'action="/entrar/crear"' in c.get("/entrar").text
    r = c.post("/entrar/crear", data=CREAR, follow_redirects=False)
    assert r.status_code == 303 and not _sin_usuarios(conn)


@pytest.mark.parametrize("cliente, host, xff", [
    ("127.0.0.1", "127.0.0.1", "203.0.113.66"),  # X-Forwarded-For: viene por Caddy aunque diga localhost
    ("203.0.113.66", "localhost", None),           # PANEL_HOST abierto a internet y Host inventado
    ("127.0.0.1", DOMINIO, None),                  # túnel de Cloudflare: llega de 127.0.0.1 con el Host público
])
def test_trucos_para_parecer_un_tunel_no_valen(conn, cliente, host, xff):
    config.guardar_secretos({"PANEL_DOMINIO": DOMINIO, "PANEL_HTTPS": "1"})
    c = TestClient(panel_app.crear_app(), base_url=f"http://{host}", client=(cliente, 40000))
    r = c.post("/entrar/crear", data=CREAR, headers={"X-Forwarded-For": xff} if xff else {}, follow_redirects=False)
    assert r.status_code == 403 and _sin_usuarios(conn)


# ---------------------------------------------------------------- web.log propio (decisión 1 dic)

import json
import logging
from datetime import UTC, datetime

from bot import __main__ as principal
from panel import admin


@pytest.fixture
def sin_handlers():
    yield
    for nombre in ("bot", "panel"):
        for h in list(logging.getLogger(nombre).handlers):
            h.close()
            logging.getLogger(nombre).removeHandler(h)


def test_el_proceso_web_escribe_su_propio_log(conn, monkeypatch, sin_handlers):
    import panel.app

    monkeypatch.setattr(panel.app, "arrancar", lambda host, puerto: None)
    assert principal.main(["web"]) == 0
    logging.getLogger("panel").warning("aviso del panel")
    logging.getLogger("bot.webhook").info("aviso del webhook")
    logs = config.carpeta_datos() / "logs"
    lineas = [json.loads(x) for x in (logs / "web.log").read_text(encoding="utf-8").splitlines()]
    assert [x["mensaje"] for x in lineas] == ["aviso del panel", "aviso del webhook"]
    assert not (logs / "bot.log").exists()  # bot.log es solo de «trabajar»: RotatingFileHandler no se comparte


def test_admin_ensena_tambien_los_errores_del_web(conn, sin_handlers):
    logs = config.carpeta_datos() / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    momento = datetime.now(UTC).isoformat(timespec="seconds")
    (logs / "web.log").write_text(json.dumps({"momento": momento, "nivel": "ERROR", "origen": "panel",
                                              "mensaje": "fallo del panel"}) + "\n", encoding="utf-8")
    assert [g["mensaje"] for g in admin.errores_de_logs(logs, datetime.now(UTC))] == ["fallo del panel"]
