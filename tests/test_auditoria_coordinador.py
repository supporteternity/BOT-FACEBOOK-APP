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
