"""D3 (revisión independiente, sin VPS): con un proxy puesto en el sistema, lo que va a 127.0.0.1 (el panel local, con
el token del agente) no pasa por él. Para un VPS (https://…) todo sigue como antes. Un servidor HTTP de verdad en
127.0.0.1; el «proxy» es un puerto donde nadie escucha: si se usara, fallaría. Nada sale a internet."""

import json
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from bot.agente import actualizar as act
from bot.agente import instalador as inst
from bot.agente.cliente import Cliente


class Manejador(BaseHTTPRequestHandler):
    def _responder(self):
        cuerpo = json.dumps({"ok": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    do_GET = do_POST = _responder

    def log_message(self, *a):
        pass


@pytest.fixture
def local():
    servidor = ThreadingHTTPServer(("127.0.0.1", 0), Manejador)
    hilo = threading.Thread(target=servidor.serve_forever, daemon=True)
    hilo.start()
    yield f"http://127.0.0.1:{servidor.server_address[1]}"
    servidor.shutdown()
    servidor.server_close()


@pytest.fixture
def proxy(monkeypatch):
    for var in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(var, raising=False)
    for var in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(var, "http://127.0.0.1:9")
    # En Mac, urllib mira también el proxy de Ajustes del sistema: aquí solo cuentan las variables.
    monkeypatch.setattr(urllib.request, "getproxies", urllib.request.getproxies_environment)


def test_cliente_del_agente_sin_proxy_hacia_127(local, proxy):
    cliente = Cliente(local, "t" * 40)
    try:
        assert cliente.latido({}) == {"ok": True}
    finally:
        cliente.cerrar()


@pytest.mark.parametrize("url", ["http://localhost:8766", "http://127.0.0.1:8766", "http://[::1]:8766"])
def test_es_local(url):
    assert inst.es_local(url)


def test_cliente_hacia_un_vps_sigue_usando_el_proxy(proxy):
    cliente = Cliente("https://bot.salvaje-ejemplo.com", "t" * 40)
    try:
        assert cliente._http.trust_env is True
    finally:
        cliente.cerrar()
    assert not inst.es_local("https://bot.salvaje-ejemplo.com") and not inst.es_local("https://127.0.0.1.nip.io")


def test_actualizar_descarga_sin_proxy_desde_127(local, proxy):
    peticion = urllib.request.Request(f"{local}/x.zip")
    with act._abrir(peticion, 5) as r:
        assert json.loads(r.read()) == {"ok": True}


def test_actualizar_hacia_un_vps_usa_los_manejadores_de_siempre():
    assert act._manejadores("https://bot.salvaje-ejemplo.com/x.zip") == [act._SinRedirecciones]
    locales = act._manejadores("http://127.0.0.1:8766/x.zip")
    assert act._SinRedirecciones in locales
    assert any(isinstance(m, urllib.request.ProxyHandler) and m.proxies == {} for m in locales)
