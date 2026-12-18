"""Auditoría del panel (17 dic).

W1  una landing como `https://academia.com]/x` pasaba la validación y luego `urlsplit` daba 500 (Ajustes, Textos);
W3  «Encender» la Página escribía un latido falso: con el bot muerto, 10 min sin «El bot no responde»;
W5  editar un texto que no existe decía «guardado»."""

import pytest
from fastapi.testclient import TestClient

from bot import config
from panel.app import crear_app

CONTRASENA = "clave-de-prueba"


@pytest.fixture
def cliente(conn):
    (config.carpeta_datos() / ".env").write_text(f"PANEL_CONTRASENA={CONTRASENA}\n", encoding="utf-8")
    c = TestClient(crear_app(), base_url="http://127.0.0.1")
    assert c.post("/entrar", data={"contrasena": CONTRASENA}, follow_redirects=False).status_code == 303
    return c


def test_w1_landing_que_urlsplit_no_entiende_se_rechaza_sin_500(cliente, conn):
    r = cliente.post("/ajustes", data={"landing": "https://academia.com]/x", "tope_diario_dm": "150"})
    assert r.status_code == 400
    assert "enlace de tu página" in r.text
    assert config.leer(conn, "landing") != "https://academia.com]/x"
    assert cliente.get("/textos").status_code == 200


def test_w3_encender_no_inventa_latido(cliente, conn):
    with conn:
        conn.execute("UPDATE estado_bot SET ultimo_latido = '2020-01-01T00:00:00+00:00' WHERE id = 1")
    cliente.post("/apagar", data={"vista": "pagina"})
    cliente.post("/encender", data={"vista": "pagina"})
    assert conn.execute("SELECT ultimo_latido FROM estado_bot WHERE id = 1").fetchone()[0].startswith("2020-")


def test_w5_editar_texto_que_no_existe_no_dice_guardado(cliente, conn):
    r = cliente.post("/textos/99999", data={"contenido": "Hola", "activo": "1"}, follow_redirects=False)
    assert "hecho=guardado" not in r.headers.get("location", "")
    assert r.status_code == 404
