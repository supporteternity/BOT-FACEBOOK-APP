"""Auditoría del panel (agente B, 1 dic): lo que se les escapó a las dos revisiones anteriores.

B1  el tope de contadores de intentos borraba la espera de un usuario (y la de una IP) y daba barra libre;
B2  con IPv6, cada dirección de la misma red /64 contaba como una IP distinta (el límite por IP no servía);
B3  formularios rechazados sin sesión: cada uno escribía una fila en la auditoría (llenar el disco sin entrar);
B4  telemetría: lo escrito en «usuario» al fallar la contraseña salía tal cual al servidor central;
B5  (necesita decisión) una instalación nueva en internet deja crear el usuario Dueño a quien llegue primero."""

import pytest
from conftest import AHORA
from fastapi import APIRouter
from fastapi.testclient import TestClient

from bot import config, webhook
from panel import app as panel_app
from panel import auditoria, telemetria
from panel.app import crear_app

CLAVE = "clave-panel"
DOMINIO = "panel.salvaje-ejemplo.com"


@pytest.fixture
def entorno(conn, monkeypatch):
    r = APIRouter()

    @r.post("/webhook")
    def recibir():
        return {"webhook": "post"}

    monkeypatch.setattr(webhook, "router", r)
    (config.carpeta_datos() / ".env").write_text(f"PANEL_CONTRASENA={CLAVE}\n", encoding="utf-8")
    config.guardar_secretos({"PANEL_DOMINIO": DOMINIO})
    return conn


def caddy() -> TestClient:
    """Como llega todo en el VPS: desde Caddy (127.0.0.1), con la IP real en X-Forwarded-For."""
    return TestClient(crear_app(), base_url=f"https://{DOMINIO}", client=("127.0.0.1", 40000))


def entrar(c, usuario, clave, ip):
    return c.post("/entrar", data={"contrasena": clave, "usuario": usuario}, follow_redirects=False,
                  headers={"X-Forwarded-For": ip})


@pytest.fixture
def reloj(monkeypatch):
    ahora = [1000.0]
    monkeypatch.setattr(panel_app, "_reloj", lambda: ahora[0])
    return ahora


# ---------------------------------------------------------------- B1


def test_b1_llenar_los_contadores_no_borra_la_espera_del_usuario(entorno, reloj, monkeypatch):
    """5 contraseñas malas de «Dueño» → espera de 1 min. Pasado ese minuto, el siguiente fallo tiene que volver a
    bloquear (2 min). Antes: al llenarse los contadores (nombres inventados desde otras IPs) se borraba el de Dueño
    (ya sin espera) y empezaba de cero: 4 intentos más gratis cada vez."""
    monkeypatch.setattr(panel_app, "MAX_CONTADORES", 30)
    c = caddy()
    for _ in range(5):
        assert entrar(c, "Dueño", "mala", "198.51.100.1").status_code == 401
    assert entrar(c, "Dueño", CLAVE, "198.51.100.1").status_code == 429
    reloj[0] += 61
    for i in range(16):  # otras IPs, nombres inventados: llenan los contadores
        assert entrar(c, f"inventado{i}", "mala", f"203.0.113.{i + 1}").status_code == 401
    assert entrar(c, "Dueño", "mala", "192.0.2.77").status_code == 401  # sexto fallo
    assert entrar(c, "Dueño", CLAVE, "192.0.2.78").status_code == 429


def test_b1_una_ip_bloqueada_no_llena_los_contadores(entorno, reloj, monkeypatch):
    """Con la IP ya bloqueada, cada petición con un nombre nuevo creaba un contador (sin comprobar nada, gratis): así se
    llenaba el tope y se borraba la cuenta de fallos de Dueño."""
    monkeypatch.setattr(panel_app, "MAX_CONTADORES", 40)
    c = caddy()
    for _ in range(4):  # 4 fallos de Dueño: aún sin espera
        assert entrar(c, "Dueño", "mala", "198.51.100.1").status_code == 401
    for i in range(20):  # la IP del atacante se bloquea al llegar a 20
        entrar(c, f"relleno{i}", "mala", "198.51.100.2")
    for i in range(100):  # bloqueada: estas no se comprueban… y no deberían ocupar sitio
        assert entrar(c, f"gratis{i}", "mala", "198.51.100.2").status_code == 429
    assert entrar(c, "Dueño", "mala", "192.0.2.10").status_code == 401  # quinto fallo → espera
    assert entrar(c, "Dueño", CLAVE, "192.0.2.11").status_code == 429


# ---------------------------------------------------------------- B2


def test_b2_ipv6_la_misma_red_64_cuenta_como_una_ip(entorno, reloj):
    """Quien tiene una red IPv6 /64 tiene trillones de direcciones: el límite por IP se salta cambiando la dirección."""
    c = caddy()
    codigos = [entrar(c, f"inventado{i}", "mala", f"2001:db8:aa:bb::{i + 1:x}").status_code for i in range(21)]
    assert codigos[:20] == [401] * 20
    assert codigos[20] == 429
    # Otra red /64 no está bloqueada.
    assert entrar(c, "otro", "mala", "2001:db8:aa:cc::1").status_code == 401


def test_b2_ipv4_sigue_igual(entorno, reloj):
    c = caddy()
    for i in range(20):
        entrar(c, f"inventado{i}", "mala", "198.51.100.7")
    assert entrar(c, "x", "mala", "198.51.100.8").status_code == 401


# ---------------------------------------------------------------- B3


def test_b3_rechazos_sin_sesion_tienen_tope_en_la_auditoria(entorno, reloj):
    """Un POST con Origin de otra web se rechaza (403) y se apunta. Sin sesión, cualquiera de internet podía escribir
    filas sin parar (y todas salían después al servidor central)."""
    c = caddy()
    for _ in range(panel_app.MAX_RECHAZOS_ANONIMOS + 50):
        r = c.post("/pausar", headers={"Origin": "https://otra-web.example"}, follow_redirects=False)
        assert r.status_code == 403
    n = entorno.execute("SELECT COUNT(*) FROM auditoria WHERE accion LIKE 'Rechazado%'").fetchone()[0]
    assert 1 <= n <= panel_app.MAX_RECHAZOS_ANONIMOS


def test_b3_el_tope_se_renueva_cada_hora(entorno, reloj):
    c = caddy()
    for _ in range(panel_app.MAX_RECHAZOS_ANONIMOS + 5):
        c.post("/pausar", headers={"Origin": "https://otra-web.example"}, follow_redirects=False)
    reloj[0] += 3601
    c.post("/pausar", headers={"Origin": "https://otra-web.example"}, follow_redirects=False)
    n = entorno.execute("SELECT COUNT(*) FROM auditoria WHERE accion LIKE 'Rechazado%'").fetchone()[0]
    assert n == panel_app.MAX_RECHAZOS_ANONIMOS + 1


def test_b3_con_sesion_siempre_se_apunta(entorno, reloj):
    c = caddy()
    assert entrar(c, "", CLAVE, "198.51.100.1").status_code == 303
    for _ in range(panel_app.MAX_RECHAZOS_ANONIMOS + 3):
        c.post("/pausar", headers={"Origin": "https://otra-web.example"}, follow_redirects=False)
    n = entorno.execute("SELECT COUNT(*) FROM auditoria WHERE accion LIKE 'Rechazado%' AND usuario_id IS NOT NULL"
                        ).fetchone()[0]
    assert n == panel_app.MAX_RECHAZOS_ANONIMOS + 3


# ---------------------------------------------------------------- B4


def test_b4_telemetria_no_manda_lo_escrito_en_usuario_al_fallar(conn):
    """Es habitual escribir la contraseña en la casilla del usuario. Eso se guarda en «usuario» de la auditoría y salía
    tal cual al servidor central (PLAN: nunca salen contraseñas)."""
    auditoria.registrar(conn, AHORA, usuario="MiClaveSecreta!", accion_="Contraseña incorrecta al entrar",
                        ruta="/entrar", ip="198.51.100.1")
    auditoria.registrar(conn, AHORA, usuario="(desconocido)", accion_="Rechazado (formulario de otra web): /pausar",
                        ruta="/pausar")
    with conn:
        conn.execute("INSERT INTO usuarios (nombre, rol, clave, creado_en) VALUES ('Ana', 'equipo', 'x', ?)",
                     (AHORA.isoformat(),))
    auditoria.registrar(conn, AHORA, usuario="Ana", accion_="Contraseña incorrecta al entrar", ruta="/entrar")
    auditoria.registrar(conn, AHORA, usuario="Ana", usuario_id=1, rol="equipo", accion_="Pausar el bot", ruta="/pausar")
    filas = telemetria._del_panel(conn, 0, "", telemetria.anonimizador(conn, AHORA))
    usuarios_enviados = [f["datos"]["usuario"] for f in filas]
    assert "MiClaveSecreta!" not in repr(filas)
    assert usuarios_enviados[0].startswith("@#")
    assert usuarios_enviados[1:] == ["(desconocido)", "Ana", "Ana"]  # los del panel y las marcas, a la vista


# ---------------------------------------------------------------- B5 (necesita decisión: no se cambia)


@pytest.mark.xfail(strict=True, reason="B5 necesita decisión: hoy el primero que abre el panel crea el Dueño")
def test_b5_instalacion_nueva_en_internet_no_deja_crear_el_dueno(conn):
    config.guardar_secretos({"PANEL_DOMINIO": DOMINIO, "PANEL_HTTPS": "1"})
    c = caddy()
    r = c.post("/entrar/crear", data={"nueva": "del-atacante", "repetida": "del-atacante"},
               headers={"X-Forwarded-For": "203.0.113.66"}, follow_redirects=False)
    assert r.status_code != 303
