"""Fase 3: el panel en internet (PLAN.md «Seguridad en internet», CONTRATOS.md §7).

Dominio (PANEL_DOMINIO) más localhost, formularios solo desde https://PANEL_DOMINIO, cookie `secure` con PANEL_HTTPS=1,
límite de contraseñas por IP (X-Forwarded-For solo de Caddy), rutas públicas y cabeceras de seguridad."""

import re

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient
from starlette.requests import Request

from bot import config, webhook
from panel import app as panel_app
from panel.app import crear_app, ip_cliente

CLAVE = "clave-panel"
DOMINIO = "panel.salvaje-ejemplo.com"


@pytest.fixture
def router_falso(monkeypatch):
    """El webhook lo hace el núcleo (otro módulo): aquí uno falso que solo dice que llegó, para probar el panel."""
    r = APIRouter()

    @r.get("/webhook")
    def verificar():
        return {"webhook": "get"}

    @r.post("/webhook")
    def recibir():
        return {"webhook": "post"}

    monkeypatch.setattr(webhook, "router", r)
    return r


@pytest.fixture
def entorno(conn, router_falso):
    (config.carpeta_datos() / ".env").write_text(f"PANEL_CONTRASENA={CLAVE}\n", encoding="utf-8")
    config.guardar_secretos({"PANEL_DOMINIO": DOMINIO, "NOMBRE_LEGAL": "Academia Salvaje LLC",
                             "CONTACTO_EMAIL": "privacidad@salvaje-ejemplo.com"})
    return conn


def cliente_dominio(**kw) -> TestClient:
    return TestClient(crear_app(), base_url=f"https://{DOMINIO}", **kw)


def entrar(c, usuario="", clave=CLAVE, **kw):
    return c.post("/entrar", data={"contrasena": clave, "usuario": usuario}, follow_redirects=False, **kw)


# ---------------------------------------------------------------- Host


@pytest.mark.parametrize("host", ["otra-web.example", f"{DOMINIO}.otra-web.example", "203.0.113.7", "203.0.113.7:8766",
                                  f"x{DOMINIO}"])
def test_host_no_permitido_400(entorno, host):
    c = cliente_dominio()
    assert c.get("/entrar", headers={"Host": host}).status_code == 400
    assert c.get("/privacidad", headers={"Host": host}).status_code == 400
    assert c.post("/entrar", data={"contrasena": CLAVE}, headers={"Host": host}).status_code == 400
    assert c.post("/webhook", content=b"{}", headers={"Host": host}).status_code == 400


@pytest.mark.parametrize("host", [DOMINIO, f"{DOMINIO}:443", DOMINIO.upper(), "127.0.0.1:8766", "localhost"])
def test_dominio_y_localhost_si_entran(entorno, host):
    c = cliente_dominio()
    assert c.get("/entrar", headers={"Host": host}).status_code == 200


def test_sin_dominio_configurado_solo_localhost(conn):
    (config.carpeta_datos() / ".env").write_text(f"PANEL_CONTRASENA={CLAVE}\n", encoding="utf-8")
    c = TestClient(crear_app(), base_url=f"https://{DOMINIO}")
    r = c.get("/entrar")
    assert r.status_code == 400 and "http://127.0.0.1:8766" in r.text
    assert TestClient(crear_app(), base_url="http://127.0.0.1").get("/entrar").status_code == 200


def test_dominio_desde_el_entorno_y_con_https_escrito(conn, monkeypatch):
    """PANEL_DOMINIO puede venir de systemd (entorno) y con «https://» o barra al final: se entiende igual."""
    (config.carpeta_datos() / ".env").write_text(f"PANEL_CONTRASENA={CLAVE}\n", encoding="utf-8")
    monkeypatch.setenv("PANEL_DOMINIO", f"https://{DOMINIO.upper()}/")
    assert panel_app.dominio() == DOMINIO
    assert cliente_dominio().get("/entrar").status_code == 200


# ---------------------------------------------------------------- Origin / Referer


def test_formulario_desde_el_dominio_https_vale(entorno):
    c = cliente_dominio()
    assert entrar(c, headers={"Origin": f"https://{DOMINIO}"}).status_code == 303
    r = c.post("/pausar", headers={"Origin": f"https://{DOMINIO}"}, follow_redirects=False)
    assert r.status_code == 303 and config.leer(entorno, "orden_pausa") is True
    r = c.post("/reanudar", headers={"Referer": f"https://{DOMINIO}/"}, follow_redirects=False)
    assert r.status_code == 303 and config.leer(entorno, "orden_pausa") is False


@pytest.mark.parametrize("origen", ["https://otra-web.example", f"http://{DOMINIO}", f"https://{DOMINIO}:8443",
                                   f"https://{DOMINIO}.otra-web.example", "null", "http://127.0.0.1:8766"])
def test_formulario_de_otro_origen_403(entorno, origen):
    c = cliente_dominio()
    assert entrar(c).status_code == 303
    r = c.post("/pausar", headers={"Origin": origen}, follow_redirects=False)
    assert r.status_code == 403 and config.leer(entorno, "orden_pausa") is False
    assert entrar(cliente_dominio(), headers={"Origin": origen}).status_code == 403
    # queda en la auditoría como rechazado
    fila = entorno.execute("SELECT * FROM auditoria WHERE accion LIKE 'Rechazado (formulario de otra web)%' "
                           "ORDER BY id DESC").fetchone()
    assert fila and "403" in fila["datos"]


def test_en_local_sigue_valiendo_http(entorno):
    c = TestClient(crear_app(), base_url="http://127.0.0.1:8766")
    assert entrar(c, headers={"Origin": "http://127.0.0.1:8766"}).status_code == 303


# ---------------------------------------------------------------- cookie


def _cookie(r) -> str:
    return next(v for k, v in r.headers.multi_items() if k == "set-cookie" and v.startswith("panel_bot_fb="))


def test_cookie_secure_con_panel_https(entorno):
    config.guardar_secretos({"PANEL_HTTPS": "1"})
    c = cliente_dominio()
    cookie = _cookie(entrar(c)).lower()
    assert "secure" in cookie and "httponly" in cookie and "samesite=strict" in cookie
    assert "secure" in _cookie(c.post("/salir", follow_redirects=False)).lower()


def test_cookie_sin_secure_en_local(entorno):
    c = TestClient(crear_app(), base_url="http://127.0.0.1")
    cookie = _cookie(entrar(c)).lower()
    assert "secure" not in cookie and "httponly" in cookie and "samesite=strict" in cookie


# ---------------------------------------------------------------- rutas públicas


@pytest.mark.parametrize("ruta", ["/privacidad", "/terminos", "/borrado-datos", "/salud"])
def test_rutas_publicas_sin_login(entorno, ruta):
    r = cliente_dominio().get(ruta, follow_redirects=False)
    assert r.status_code == 200


def test_webhook_sin_login_ni_origen_y_sin_auditoria(entorno):
    c = cliente_dominio()
    r = c.get("/webhook", follow_redirects=False)
    assert r.status_code == 200 and r.json() == {"webhook": "get"}
    # Meta no manda Origin; aunque llegara uno raro, el webhook no mira el origen (lo protege la firma)
    r = c.post("/webhook", content=b"{}", headers={"Origin": "https://graph.facebook.com"}, follow_redirects=False)
    assert r.status_code == 200 and r.json() == {"webhook": "post"}
    assert entorno.execute("SELECT COUNT(*) FROM auditoria WHERE ruta LIKE '/webhook%'").fetchone()[0] == 0
    # el resto del panel sigue pidiendo entrar
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/entrar"


def test_el_webhook_de_verdad_esta_incluido_y_es_publico(conn):
    """Con el router del núcleo (bot/webhook.py): /webhook existe y responde sin login (verificación mala → no es
    ni 404 ni la redirección a /entrar)."""
    (config.carpeta_datos() / ".env").write_text(f"PANEL_CONTRASENA={CLAVE}\n", encoding="utf-8")
    config.guardar_secretos({"PANEL_DOMINIO": DOMINIO, "META_VERIFY_TOKEN": "verificacion-buena-123"})
    c = cliente_dominio()
    r = c.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "mala", "hub.challenge": "42"},
              follow_redirects=False)
    assert r.status_code not in (404, 303)
    r = c.post("/webhook", content=b"{}", headers={"X-Hub-Signature-256": "sha256=00"}, follow_redirects=False)
    assert r.status_code not in (404, 303, 403) or "formulario" not in r.text


def test_los_post_del_panel_siguen_en_la_auditoria(entorno):
    c = cliente_dominio()
    entrar(c)
    c.post("/pausar", follow_redirects=False)
    fila = entorno.execute("SELECT * FROM auditoria WHERE ruta = '/pausar'").fetchone()
    assert fila["accion"] == "Pausar el bot" and fila["usuario"] == "Dueño"


# ---------------------------------------------------------------- IP y límite de intentos


def _peticion(cliente: str | None, xff: str | None = None) -> Request:
    cabeceras = [(b"x-forwarded-for", xff.encode())] if xff is not None else []
    return Request({"type": "http", "method": "GET", "path": "/", "headers": cabeceras,
                    "client": (cliente, 1234) if cliente else None})


@pytest.mark.parametrize("cliente,xff,esperada", [
    ("203.0.113.9", None, "203.0.113.9"),
    ("203.0.113.9", "1.2.3.4", "203.0.113.9"),          # no viene de Caddy: la cabecera no se cree
    ("127.0.0.1", "1.2.3.4", "1.2.3.4"),                # Caddy
    ("::1", "1.2.3.4", "1.2.3.4"),
    ("127.0.0.1", "6.6.6.6, 1.2.3.4", "1.2.3.4"),       # la de la izquierda la inventa quien quiere
    ("127.0.0.1", "1.2.3.4, 127.0.0.1", "1.2.3.4"),     # proxies confiables a la derecha: se saltan
    ("127.0.0.1", "no-es-una-ip", "127.0.0.1"),
    ("127.0.0.1", "", "127.0.0.1"),
    ("127.0.0.1", None, "127.0.0.1"),
])
def test_ip_del_cliente(cliente, xff, esperada):
    assert ip_cliente(_peticion(cliente, xff)) == esperada


def test_limite_por_ip_detras_de_caddy(entorno, monkeypatch):
    """Probar contraseñas con muchos nombres distintos desde una IP: a los 20 fallos esa IP espera, también con un
    nombre nuevo (el límite por usuario, 5, no lo para). Otra IP sigue entrando."""
    reloj = [1000.0]
    monkeypatch.setattr(panel_app, "_reloj", lambda: reloj[0])
    caddy = cliente_dominio(client=("127.0.0.1", 40000))
    for i in range(panel_app.FALLOS_IP_ANTES_DE_ESPERAR):
        r = entrar(caddy, f"inventado{i}", "mala", headers={"X-Forwarded-For": "198.51.100.7"})
        assert r.status_code == 401, i
    r = entrar(caddy, "otro-nombre", "mala", headers={"X-Forwarded-For": "198.51.100.7"})
    assert r.status_code == 429 and "Espera" in r.text
    # ni con la contraseña buena, desde esa IP, mientras dura la espera
    assert entrar(caddy, headers={"X-Forwarded-For": "198.51.100.7"}).status_code == 429
    # cambiar la parte izquierda de la cabecera no sirve: Caddy pone la real a la derecha
    r = entrar(caddy, "x", "mala", headers={"X-Forwarded-For": "9.9.9.9, 198.51.100.7"})
    assert r.status_code == 429
    # otra persona, desde otra IP, entra
    assert entrar(caddy, headers={"X-Forwarded-For": "192.0.2.50"}).status_code == 303
    reloj[0] += 61
    assert entrar(caddy, headers={"X-Forwarded-For": "198.51.100.7"}).status_code == 303
    # la IP queda apuntada en la auditoría (la real, no la de Caddy)
    ips = {f[0] for f in entorno.execute("SELECT ip FROM auditoria WHERE accion = 'Contraseña incorrecta al entrar'")}
    assert ips == {"198.51.100.7"}


def test_sin_caddy_la_cabecera_inventada_no_salta_el_limite(entorno, monkeypatch):
    """Desde internet directo (sin pasar por Caddy), cambiar X-Forwarded-For en cada intento no cambia la IP."""
    monkeypatch.setattr(panel_app, "_reloj", lambda: 1000.0)
    directo = cliente_dominio(client=("203.0.113.66", 40000))
    for i in range(panel_app.FALLOS_IP_ANTES_DE_ESPERAR):
        assert entrar(directo, f"n{i}", "mala", headers={"X-Forwarded-For": f"10.0.0.{i}"}).status_code == 401
    assert entrar(directo, "n-final", "mala", headers={"X-Forwarded-For": "10.0.1.1"}).status_code == 429


def test_entrar_bien_no_borra_los_fallos_de_la_ip(entorno, monkeypatch):
    """Quien sabe una contraseña no puede «limpiar» su IP entrando entre intento e intento contra otros usuarios."""
    monkeypatch.setattr(panel_app, "_reloj", lambda: 1000.0)
    c = cliente_dominio(client=("203.0.113.70", 40000))
    for i in range(panel_app.FALLOS_IP_ANTES_DE_ESPERAR - 1):
        assert entrar(c, f"n{i}", "mala").status_code == 401
        if i % 4 == 3:
            assert entrar(c).status_code == 303
    assert entrar(c, "ultimo", "mala").status_code == 401
    assert entrar(c, "otro", "mala").status_code == 429


def test_el_limite_por_usuario_sigue(entorno, monkeypatch):
    monkeypatch.setattr(panel_app, "_reloj", lambda: 1000.0)
    c = cliente_dominio()
    for _ in range(panel_app.FALLOS_ANTES_DE_ESPERAR):
        assert entrar(c, "", "mala").status_code == 401
    assert entrar(c).status_code == 429


# ---------------------------------------------------------------- cabeceras de seguridad


@pytest.mark.parametrize("ruta", ["/entrar", "/privacidad", "/salud"])
def test_cabeceras_de_seguridad(entorno, ruta):
    r = cliente_dominio().get(ruta)
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "same-origin"
    csp = r.headers["content-security-policy"]
    assert "default-src 'self'" in csp and "frame-ancestors 'none'" in csp and "object-src 'none'" in csp
    assert "'unsafe-inline'" not in csp.split("script-src", 1)[1].split(";", 1)[0]  # scripts: solo con nonce
    assert r.headers["cache-control"] == "no-store"


def test_el_script_del_tema_lleva_el_nonce_de_la_respuesta(entorno):
    c = cliente_dominio()
    entrar(c)
    for ruta in ("/", "/correo", "/entrar", "/privacidad"):
        r = c.get(ruta)
        nonce = re.search(r"'nonce-([^']+)'", r.headers["content-security-policy"]).group(1)
        scripts = re.findall(r"<script(?![^>]*\bsrc=)([^>]*)>", r.text)
        assert scripts, ruta
        assert all(f'nonce="{nonce}"' in s for s in scripts), ruta
    otro = c.get("/").headers["content-security-policy"]
    assert re.search(r"'nonce-([^']+)'", otro).group(1) != nonce  # cada respuesta, el suyo


def test_tambien_en_los_rechazos_y_hsts_con_https(entorno):
    config.guardar_secretos({"PANEL_HTTPS": "1"})
    r = cliente_dominio().get("/", headers={"Host": "otra-web.example"})
    assert r.status_code == 400 and r.headers["x-frame-options"] == "DENY"
    r = cliente_dominio().get("/entrar")
    assert r.headers["strict-transport-security"].startswith("max-age=")


def test_sin_https_no_hay_hsts(entorno):
    assert "strict-transport-security" not in cliente_dominio().get("/entrar").headers


def test_estaticos_se_pueden_guardar_en_cache(entorno):
    r = cliente_dominio().get("/estaticos/estilo.css")
    assert r.status_code == 200 and r.headers.get("cache-control") != "no-store"


# ---------------------------------------------------------------- convivencia con el panel de TikTok


COOKIES_TIKTOK = {"panel_bot", "panel_bot_tras_entrar"}  # ../BOT TIK TOK/BOT-TIKTOK-APP/panel/app.py


def test_entrar_y_salir_no_tocan_la_sesion_del_panel_de_tiktok(entorno):
    """11 dic: los dos paneles corren en 127.0.0.1 y las cookies no distinguen puertos. Con el mismo nombre
    (`panel_bot`), entrar al panel de Facebook echaba del de TikTok, y «Salir» también."""
    c = TestClient(crear_app(), base_url="http://127.0.0.1:8766")
    c.cookies.set("panel_bot", "sesion-del-panel-de-tiktok")
    puestas = [v.split("=", 1)[0] for k, v in entrar(c).headers.multi_items() if k == "set-cookie"]
    puestas += [v.split("=", 1)[0] for k, v in c.post("/salir", follow_redirects=False).headers.multi_items()
                if k == "set-cookie"]
    assert "panel_bot_fb" in puestas
    assert not COOKIES_TIKTOK & set(puestas)
    assert not COOKIES_TIKTOK & {panel_app.COOKIE, panel_app.COOKIE_CANAL}
