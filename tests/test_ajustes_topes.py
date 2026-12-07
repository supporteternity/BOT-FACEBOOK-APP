"""Ajustes: el tope de mensajes privados de la Página se elige con botones (1000 recomendado, 1300, 1500).
Decisión del usuario, 1 dic."""

import pytest
from fastapi.testclient import TestClient

from bot import config
from panel import app as panel_app


@pytest.fixture
def panel(conn):
    config.guardar_secretos({"PANEL_CONTRASENA": "segura123"})
    c = TestClient(panel_app.crear_app(), base_url="http://127.0.0.1")
    c.post("/entrar", data={"contrasena": "segura123"})
    return c


def test_tres_botones_con_1000_recomendado_y_marcado(panel):
    html = panel.get("/ajustes").text
    for valor in ("1000", "1300", "1500"):
        assert f'name="tope_diario_dm" value="{valor}"' in html
    assert 'name="tope_diario_dm" value="1000" checked' in html
    assert "Recomendado" in html


@pytest.mark.parametrize("valor", [1300, 1500, 1000])
def test_cada_boton_guarda_su_valor(panel, conn, valor):
    r = panel.post("/ajustes", data={"tope_diario_dm": str(valor), "tope_diario_desborde": "1000", "desborde": "1"})
    assert r.status_code == 200 and config.leer(conn, "tope_diario_dm") == valor
    assert f'name="tope_diario_dm" value="{valor}" checked' in panel.get("/ajustes").text


def test_un_valor_antiguo_se_ensena_y_se_conserva(panel, conn):
    config.guardar(conn, "tope_diario_dm", 300)
    html = panel.get("/ajustes").text
    assert 'name="tope_diario_dm" value="300" checked' in html
    assert html.count('name="tope_diario_dm"') == 6  # 5 botones (CONTRATOS §14) + el antiguo
