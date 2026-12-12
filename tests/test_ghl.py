"""CONTRATOS §20: los leads van directos a GoHighLevel por su API (clave de «Private Integration»), sin el
«Inbound Webhook» de pago. Sin internet: la petición se captura en `leads._ABRIR`."""

import json
import urllib.error
from datetime import timedelta

import pytest
from conftest import AHORA, meter_comentario
from test_dm_sin_landing import PERFIL_BASE
from test_panel_perfil import dueno, perfil  # noqa: F401 (fixture)

from bot import alertas, config, leads

CLAVE = "pit-prueba-0000-1111-2222"
LOCATION = "a1B2c3D4e5F6g7H8i9J0"


class Respuesta:
    def __init__(self, status=201):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def sin_correo(monkeypatch):
    monkeypatch.setattr(alertas, "_enviar", lambda *a, **k: True)


@pytest.fixture
def ghl(monkeypatch):
    """Captura lo que el bot manda a GoHighLevel; `respuesta` decide qué contesta (código o excepción)."""
    estado = {"peticiones": [], "respuesta": 201}

    def abrir(peticion, timeout=None):
        estado["peticiones"].append(peticion)
        r = estado["respuesta"]
        if isinstance(r, Exception):
            raise r
        if r >= 400:
            raise urllib.error.HTTPError(peticion.full_url, r, "error", hdrs=None, fp=None)
        return Respuesta(r)

    monkeypatch.setattr(leads, "_ABRIR", abrir)
    return estado


def conectar(conn, clave=CLAVE, location=LOCATION):
    config.guardar_secretos({"GHL_TOKEN": clave})
    config.guardar(conn, "ghl_location_id", location)


def lead(conn, nombre="Ana López", telefono="8015551234"):
    meter_comentario(conn, "c1", nombre)
    return leads.registrar(conn, f"psid-{nombre}", telefono, AHORA)


def fila(conn, lid):
    return conn.execute("SELECT * FROM leads WHERE id = ?", (lid,)).fetchone()


def test_el_lead_crea_el_contacto_en_gohighlevel(conn, sin_correo, ghl):
    conectar(conn)
    lid = lead(conn)
    (p,) = ghl["peticiones"]
    assert p.full_url == "https://services.leadconnectorhq.com/contacts/upsert" and p.get_method() == "POST"
    cabeceras = {k.lower(): v for k, v in p.header_items()}
    assert cabeceras["authorization"] == f"Bearer {CLAVE}" and cabeceras["version"] == "2021-07-28"
    assert json.loads(p.data) == {"locationId": LOCATION, "name": "Ana López", "phone": "8015551234",
                                  "source": "Bot Facebook", "tags": ["bot facebook", "facebook pagina"]}
    assert fila(conn, lid)["webhook_en"] and fila(conn, lid)["webhook_error"] is None


def test_con_gohighlevel_el_webhook_no_se_usa(conn, sin_correo, ghl):
    conectar(conn)
    config.guardar(conn, "webhook_leads", "https://hooks.example/x")
    lead(conn)
    assert [p.full_url for p in ghl["peticiones"]] == [leads.GHL_URL]


def test_sin_location_o_sin_clave_va_al_webhook_como_antes(conn, sin_correo, ghl, monkeypatch):
    monkeypatch.setattr(config, "WEBHOOK_SOLO_PUBLICO", False)
    config.guardar_secretos({"GHL_TOKEN": CLAVE})  # sin Location ID: no está conectado
    config.guardar(conn, "webhook_leads", "http://127.0.0.1:9/hook")
    lead(conn)
    assert [p.full_url for p in ghl["peticiones"]] == ["http://127.0.0.1:9/hook"]


def test_sin_nada_configurado_no_se_manda_nada(conn, sin_correo, ghl):
    lid = lead(conn)
    assert ghl["peticiones"] == [] and fila(conn, lid)["webhook_error"] is None and not leads.hay_sistema(conn)


@pytest.mark.parametrize("codigo, texto", [(401, "no vale"), (403, "contacts.write"), (422, "Location ID"),
                                           (500, "respondió 500")])
def test_error_de_gohighlevel_se_apunta_sin_la_clave_ni_el_numero(conn, sin_correo, ghl, codigo, texto):
    conectar(conn)
    ghl["respuesta"] = codigo
    lid = lead(conn)
    error = fila(conn, lid)["webhook_error"]
    assert texto in error and CLAVE not in error and "8015551234" not in error
    assert fila(conn, lid)["webhook_en"] is None


def test_sin_conexion_se_reintenta_a_los_10_minutos(conn, sin_correo, ghl):
    conectar(conn)
    ghl["respuesta"] = urllib.error.URLError("sin red")
    lid = lead(conn)
    assert "no se pudo conectar" in fila(conn, lid)["webhook_error"]
    ghl["respuesta"] = 201
    leads.reintentar(conn, AHORA + timedelta(minutes=5))
    assert len(ghl["peticiones"]) == 1  # aún en la espera
    leads.reintentar(conn, AHORA + timedelta(minutes=11))
    assert len(ghl["peticiones"]) == 2 and fila(conn, lid)["webhook_en"]
    leads.reintentar(conn, AHORA + timedelta(minutes=30))
    assert len(ghl["peticiones"]) == 2  # ya llegó: no se repite


def test_lead_del_perfil_lleva_su_etiqueta(conn, sin_correo, ghl):
    conectar(conn)
    meter_comentario(conn, "c1", "Ana")
    with conn:
        conn.execute("UPDATE contactos SET plataforma = 'facebook_perfil'")
    leads.registrar(conn, "psid-Ana", "+525512345678", AHORA)
    cuerpo = json.loads(ghl["peticiones"][0].data)
    assert cuerpo["tags"] == ["bot facebook", "facebook perfil"] and cuerpo["phone"] == "+525512345678"


def test_location_id_raro_no_se_acepta():
    with pytest.raises(config.ErrorConfig):
        config.validar("ghl_location_id", "abc def")
    assert config.validar("ghl_location_id", LOCATION) == LOCATION and config.validar("ghl_location_id", "") == ""


# ---------------------------------------------------------------- panel


def test_panel_guarda_la_clave_en_el_env_y_no_la_ensena(dueno, conn):  # noqa: F811
    r = dueno.post("/ajustes", data={"ghl_location_id": LOCATION, "ghl_token": f"Bearer {CLAVE}"})
    assert r.status_code == 200 and "Guardado" in r.text, r.text[-2000:]
    assert config.cargar_secretos().get("GHL_TOKEN") == CLAVE and config.leer(conn, "ghl_location_id") == LOCATION
    for vista in ("pagina", "perfil"):
        html = dueno.get(f"/ajustes?vista={vista}").text
        assert CLAVE not in html and "guardada" in html and f'value="{LOCATION}"' in html
    assert CLAVE not in conn.execute("SELECT group_concat(valor) FROM config").fetchone()[0]


def test_campo_vacio_deja_la_clave_y_quitar_la_borra(dueno, conn):  # noqa: F811
    conectar(conn)
    perfil(dueno).post("/ajustes/perfil", data={**PERFIL_BASE, "ghl_location_id": LOCATION, "ghl_token": ""})
    assert config.cargar_secretos().get("GHL_TOKEN") == CLAVE
    perfil(dueno).post("/ajustes/perfil", data={**PERFIL_BASE, "ghl_location_id": LOCATION, "ghl_quitar": "1"})
    assert not config.cargar_secretos().get("GHL_TOKEN") and leads.ghl(conn) is None


def test_clave_sin_location_o_mala_no_guarda_nada(dueno, conn):  # noqa: F811
    r = dueno.post("/ajustes", data={"ghl_token": CLAVE})
    assert r.status_code == 400 and "Location ID" in r.text and CLAVE not in r.text
    r = dueno.post("/ajustes", data={"ghl_location_id": LOCATION, "ghl_token": "pit con espacios"})
    assert r.status_code == 400 and "no parece buena" in r.text
    assert not config.cargar_secretos().get("GHL_TOKEN") and config.leer(conn, "ghl_location_id") == ""


def test_la_lista_de_leads_dice_por_que_no_llego(dueno, conn, ghl, monkeypatch):  # noqa: F811
    monkeypatch.setattr(alertas, "_enviar", lambda *a, **k: True)
    conectar(conn)
    ghl["respuesta"] = 401
    lead(conn)
    html = dueno.get("/leads").text
    assert "Aún no llegó a tu sistema de ventas" in html and "la clave de GoHighLevel no vale" in html
    assert CLAVE not in html
