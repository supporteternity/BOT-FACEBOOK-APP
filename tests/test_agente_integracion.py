"""Fases P3 y P4 juntas (1 dic): lo que escribe el instalador lo lee el agente, y el panel puede pedir actualizar."""

import pytest

from bot import agente
from bot.agente import actualizar, instalador


@pytest.fixture
def datos(tmp_path, monkeypatch):
    carpeta = tmp_path / "datos-pc"
    monkeypatch.setenv(agente.VAR_CARPETA, str(carpeta))
    return carpeta


def test_misma_carpeta_de_datos(datos):
    assert instalador.carpeta_datos() == agente.carpeta_datos() == datos


def test_el_agente_lee_el_vinculo_que_guarda_el_instalador(datos):
    instalador.guardar_vinculo(datos, "https://bot.salvaje.example", "tok-secreto-123")
    ajustes = agente.leer_ajustes()
    assert ajustes[agente.CLAVE_URL] == "https://bot.salvaje.example"
    assert ajustes[agente.CLAVE_TOKEN] == "tok-secreto-123"
    assert instalador.leer_vinculo(datos) == ("https://bot.salvaje.example", "tok-secreto-123")


def test_actualizar_desde_trabajo_lanza_aparte(monkeypatch):
    lanzadas = []
    monkeypatch.setattr(actualizar, "lanzar_en_segundo_plano", lambda url, sha: lanzadas.append((url, sha)))
    r = actualizar.desde_trabajo({"url": "/api/perfil/version.zip", "sha256": "a" * 64})
    assert r == {"ok": True, "lanzada": True} and lanzadas == [("/api/perfil/version.zip", "a" * 64)]


@pytest.mark.parametrize("datos_trabajo", [{}, {"url": "/x.zip"}, {"url": "/x.zip", "sha256": "corto"}])
def test_actualizar_sin_datos_validos_no_empieza(monkeypatch, datos_trabajo):
    monkeypatch.setattr(actualizar, "lanzar_en_segundo_plano", lambda *a: pytest.fail("no debía lanzar"))
    assert actualizar.desde_trabajo(datos_trabajo)["error"] == "no_empezado"


def test_una_lectura_demasiado_grande_se_recorta_por_debajo_del_limite_del_vps():
    from bot.agente.ejecutor import MAX_RESULTADO, recortar
    from bot.perfil.api import MAX_CUERPO

    datos = {"comentarios": [{"id": str(i), "texto": "x" * 5000} for i in range(2000)]}
    r = recortar(datos, "comentarios")
    import json

    assert r["recortado"] is True and 0 < len(r["comentarios"]) < 2000
    assert len(json.dumps({"resultado": {"ok": True, **r}}).encode()) < MAX_CUERPO
    assert MAX_RESULTADO < MAX_CUERPO
    assert recortar({"chats": [1, 2]}, "chats") == {"chats": [1, 2]}
