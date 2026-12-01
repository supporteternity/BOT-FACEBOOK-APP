"""Leads (copiado del bot de TikTok): `post_id` en vez de `reel_id`, correo y webhook con los datos de Facebook."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from bot import alertas, config, leads
from conftest import AHORA, PAGINA, meter_comentario


@pytest.fixture
def sin_correo(monkeypatch):
    enviados = []
    monkeypatch.setattr(alertas, "_enviar", lambda asunto, cuerpo, dest, adjunto=None: enviados.append((asunto, cuerpo)) or True)
    return enviados


def test_registrar_guarda_la_publicacion_de_origen_y_avisa(conn, sin_correo):
    meter_comentario(conn, "c1", "Ana López", post=f"{PAGINA}_7")
    lid = leads.registrar(conn, "psid-Ana López", "8015551234", AHORA)
    lead = conn.execute("SELECT * FROM leads WHERE id = ?", (lid,)).fetchone()
    assert lead["post_id"] == f"{PAGINA}_7" and lead["plataforma"] == "facebook" and lead["correo_en"]
    assert conn.execute("SELECT etapa, telefono FROM contactos").fetchone()[:] == ("C", "8015551234")
    asunto, cuerpo = sin_correo[0]
    assert "8015551234" not in asunto and "Ana López" in asunto
    assert "801 555 1234" in cuerpo and f"https://www.facebook.com/{PAGINA}_7" in cuerpo and "Meta Business Suite" in cuerpo
    assert "TikTok" not in cuerpo


def test_datos_para_el_webhook(conn, sin_correo):
    meter_comentario(conn, "c1", "Ana López")
    with conn:
        conn.execute("UPDATE publicaciones SET enlace = 'https://www.facebook.com/reel/99'")
    lid = leads.registrar(conn, "psid-Ana López", "+525512345678", AHORA)
    assert leads.datos(conn, lid) == {
        "nombre": "Ana López", "id_facebook": "psid-Ana López", "telefono": "+525512345678",
        "publicacion": "https://www.facebook.com/reel/99", "fecha": "2026-11-24T18:00:00+00:00",
        "origen": "Facebook (bot)", "plataforma": "facebook"}


def test_el_lead_llega_al_webhook_de_gohighlevel(conn, sin_correo, monkeypatch):
    recibido = []

    class Manejador(BaseHTTPRequestHandler):
        def do_POST(self):
            recibido.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Manejador)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        monkeypatch.setattr(config, "WEBHOOK_SOLO_PUBLICO", False)
        config.guardar(conn, "webhook_leads", f"http://127.0.0.1:{srv.server_port}/hook")
        meter_comentario(conn, "c1", "Ana")
        lid = leads.registrar(conn, "psid-Ana", "8015551234", AHORA)
    finally:
        srv.shutdown()
        srv.server_close()
    assert recibido and recibido[0]["telefono"] == "8015551234" and recibido[0]["origen"] == "Facebook (bot)"
    assert conn.execute("SELECT webhook_en FROM leads WHERE id = ?", (lid,)).fetchone()[0]


def test_marcar_hablado_una_sola_vez_y_sin_seguimiento_automatico(conn, sin_correo):
    meter_comentario(conn, "c1", "Ana")
    lid = leads.registrar(conn, "psid-Ana", "8015551234", AHORA)
    leads.marcar_hablado(conn, lid, "Carlos", AHORA)
    leads.marcar_hablado(conn, lid, "Otro", AHORA)  # doble clic: no cambia nada
    lead = conn.execute("SELECT * FROM leads WHERE id = ?", (lid,)).fetchone()
    assert lead["vendedor"] == "Carlos" and lead["hablado_en"]
    assert conn.execute("SELECT etapa FROM contactos").fetchone()[0] == "D"
    assert conn.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'hablado'").fetchone()[0] == 1
