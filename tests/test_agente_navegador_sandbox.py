"""El Chrome del bot se abre CON su aislamiento de seguridad (cliente, 11 dic: salía la barra «--no-sandbox»).
Playwright pone --no-sandbox salvo que se le pida chromium_sandbox=True. Sin abrir Chrome."""

from __future__ import annotations

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright no está instalado (uv sync --group perfil)")

from bot.agente import navegador


def test_el_chrome_del_bot_se_abre_con_sandbox(monkeypatch, tmp_path):
    monkeypatch.setenv("BOT_FB_AGENTE_DATOS", str(tmp_path))
    visto = {}

    class Contexto:
        pages = []

        def new_page(self):
            raise RuntimeError("fin")

    class Chromium:
        def launch_persistent_context(self, **kw):
            visto.update(kw)
            return Contexto()

    class Pw:
        chromium = Chromium()

        def stop(self):
            pass

    monkeypatch.setattr(navegador, "sync_playwright", lambda: type("S", (), {"start": lambda s: Pw()})())
    monkeypatch.setattr(navegador, "opciones_chrome", lambda: {"channel": "chrome"})
    try:
        navegador.Navegador(visible=False).abrir()
    except Exception:  # noqa: BLE001 — solo interesa con qué se pidió abrir Chrome
        pass
    assert visto.get("chromium_sandbox") is True
    assert "--no-sandbox" not in visto.get("args", [])
