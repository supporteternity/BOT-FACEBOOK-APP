"""Fase P5-C: leads, equipo, alertas y telemetría con los dos canales (Página y perfil personal).

Sin internet: el correo se captura cambiando `alertas._enviar` y el webhook es un servidor HTTP local."""

import json
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from conftest import AHORA, PAGINA, meter_comentario

from bot import alertas, config, leads, reglas
from bot.perfil import computadora, vinculo
from bot.ritmo import iso
from panel import telemetria

TELEFONO = "8015551234"


@pytest.fixture
def correos(monkeypatch):
    enviados = []
    monkeypatch.setattr(alertas, "_enviar",
                        lambda asunto, cuerpo, dest, adjunto=None: enviados.append((asunto, cuerpo)) or True)
    return enviados


def contacto_perfil(conn, user_id, nombre, post="perfil:555", enlace=None):
    with conn:
        conn.execute("INSERT OR IGNORE INTO publicaciones (id, enlace, primera_vez, plataforma) "
                     "VALUES (?, ?, ?, 'facebook_perfil')", (post, enlace, iso(AHORA)))
        conn.execute("INSERT INTO contactos (user_id, usuario, post_origen, plataforma) "
                     "VALUES (?, ?, ?, 'facebook_perfil')", (user_id, nombre, post))


def vincular():
    config.guardar_secretos({vinculo.CLAVE_TOKEN: "sha256$prueba"})


# ---------------------------------------------------------------- leads con canal


def test_webhook_de_la_pagina_lleva_plataforma_facebook(conn, correos):
    meter_comentario(conn, "c1", "Ana López", post=f"{PAGINA}_7")
    lid = leads.registrar(conn, "psid-Ana López", TELEFONO, AHORA)
    d = leads.datos(conn, lid)
    assert d["plataforma"] == "facebook" and d["origen"] == "Facebook (bot)"
    _, cuerpo = correos[0]
    assert "Canal: Página de Facebook" in cuerpo and "Meta Business Suite" in cuerpo
    assert "Su perfil de Facebook" not in cuerpo


def test_lead_del_perfil_correo_y_webhook_con_su_canal(conn, correos, monkeypatch):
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
        contacto_perfil(conn, "perfil:100012345678", "Luis Pérez")
        lid = leads.registrar(conn, "perfil:100012345678", TELEFONO, AHORA)
    finally:
        srv.shutdown()
        srv.server_close()
    [envio] = recibido
    assert envio["plataforma"] == "facebook_perfil" and envio["telefono"] == TELEFONO
    assert envio["origen"] == "Facebook (bot)"  # lo de siempre no cambia: solo se añade `plataforma`
    assert envio["publicacion"] == "https://www.facebook.com/555"  # sin «perfil:» en el enlace
    lead = conn.execute("SELECT * FROM leads WHERE id = ?", (lid,)).fetchone()
    assert lead["plataforma"] == "facebook_perfil" and lead["webhook_en"] and lead["correo_en"]
    asunto, cuerpo = correos[0]
    assert TELEFONO not in asunto and "Luis Pérez" in asunto
    assert "Canal: Perfil personal de Facebook" in cuerpo
    assert "Su perfil de Facebook: https://www.facebook.com/profile.php?id=100012345678" in cuerpo
    assert "Meta Business Suite" not in cuerpo and "Messenger del perfil" in cuerpo
    ev = conn.execute("SELECT plataforma FROM eventos WHERE tipo = 'lead'").fetchone()
    assert ev["plataforma"] == "facebook_perfil"


def test_lead_del_perfil_con_alias_y_enlace_guardado(conn, correos):
    contacto_perfil(conn, "perfil:u:luis.perez", "Luis", enlace="https://www.facebook.com/luis/posts/1")
    lid = leads.registrar(conn, "perfil:u:luis.perez", TELEFONO, AHORA)
    assert leads.datos(conn, lid)["publicacion"] == "https://www.facebook.com/luis/posts/1"
    assert "Su perfil de Facebook: https://www.facebook.com/luis.perez" in correos[0][1]


@pytest.mark.parametrize("uid, enlace", [
    ("psid-123", ""),  # la Página: el PSID no abre un perfil
    ("perfil:100012345678", "https://www.facebook.com/profile.php?id=100012345678"),
    ("perfil:u:ana.lopez", "https://www.facebook.com/ana.lopez"),
    ("perfil:u:ana/../x", ""),  # alias raro: sin enlace
    ("perfil:12ab", ""),
    ("perfil:u:", ""),
])
def test_enlace_al_perfil_solo_si_es_seguro(uid, enlace):
    assert leads.url_persona(uid) == enlace


def test_avisar_equipo_en_el_perfil_no_manda_a_business_suite(conn, correos):
    contacto_perfil(conn, "perfil:u:luis.perez", "Luis")
    leads.avisar_equipo(conn, "perfil:u:luis.perez", "pidió hablar con alguien", AHORA)
    _, cuerpo = correos[0]
    assert "Messenger del perfil personal" in cuerpo and "Business Suite" not in cuerpo
    assert conn.execute("SELECT plataforma FROM eventos WHERE tipo = 'pasado_a_persona'").fetchone()[0] == \
        "facebook_perfil"


def test_marcar_hablado_funciona_con_ids_del_perfil(conn, correos):
    contacto_perfil(conn, "perfil:u:luis.perez", "Luis")
    lid = leads.registrar(conn, "perfil:u:luis.perez", TELEFONO, AHORA)
    leads.marcar_hablado(conn, lid, "Marta", AHORA)
    assert conn.execute("SELECT etapa FROM contactos WHERE user_id = 'perfil:u:luis.perez'").fetchone()[0] == "D"


# ---------------------------------------------------------------- equipo con ids del perfil


@pytest.mark.parametrize("entrada", ["100012345678", "perfil:100012345678", " PERFIL:100012345678 "])
def test_equipo_reconoce_el_numero_del_perfil(entrada):
    assert reglas.es_equipo("perfil:100012345678", "Otro Nombre", [entrada])


@pytest.mark.parametrize("entrada", ["ana.lopez", "@ana.lopez", "perfil:u:ana.lopez", "perfil:ana.lopez",
                                     "u:ana.lopez", "Ana.Lopez"])
def test_equipo_reconoce_el_alias_del_perfil(entrada):
    assert reglas.es_equipo("perfil:u:ana.lopez", None, [entrada])


def test_equipo_del_perfil_no_confunde_a_otros():
    assert not reglas.es_equipo("perfil:100012345678", "Luis", ["10001234567", "perfil:u:luis.perez"])
    assert not reglas.es_equipo("perfil:u:ana.lopez", None, ["ana", "perfil:100012345678"])
    assert not reglas.es_equipo("perfil:u:ana.lopez", None, [])


def test_equipo_en_la_pagina_igual_que_antes():
    assert reglas.es_equipo("psid-1", "Ana López", ["ana lopez"])
    assert reglas.es_equipo("12345", None, ["12345"])
    assert not reglas.es_equipo("12345", None, ["perfil:12345"])  # el prefijo del perfil no vale para la Página
    assert not reglas.es_equipo(None, None, ["x"])


# ---------------------------------------------------------------- resumen diario


def _con_actividad(conn):
    config.guardar(conn, "modo_prueba", False)
    ayer = iso(AHORA - timedelta(days=1))
    with conn:
        conn.execute("INSERT INTO acciones (tipo, resultado, hecho_en) VALUES ('dm','ok',?), ('respuesta','ok',?)",
                     (ayer, ayer))
    meter_comentario(conn, "c1", "Ana López", hace_min=60 * 24)


def test_resumen_sin_perfil_es_identico_al_de_antes(conn):
    _con_actividad(conn)
    asunto, cuerpo = alertas.texto_resumen(conn, AHORA)
    assert not alertas.perfil_en_uso(conn)
    assert "Perfil" not in cuerpo and "Página de Facebook" not in cuerpo
    assert asunto == "📊 Bot de Facebook · Ayer: 1 mensaje y 1 respuesta"
    assert cuerpo == (
        "Resumen de ayer, " + cuerpo.split("Resumen de ayer, ")[1].split(" (hora de Utah)")[0] + " (hora de Utah)\n\n"
        "Mensajes privados enviados: 1\nRespuestas en público: 1\n"
        "Personas a las que no se pudo escribir (se les contestó en público): 0\nComentarios nuevos: 1\n"
        "Saltados (Página, equipo, ya atendidos u ofensivos): 0\nLeads (dejaron su número): 0\nFallidos: 0\n"
        "Errores del bot: 0\n\nAhora mismo\n"
        "Esperando respuesta: 1 persona (la que más, desde hace 24 h); atendidas en unos " +
        cuerpo.split("atendidas en unos ")[1].split(".\n")[0] + ".\n"
        "\nSi una mañana no te llega este resumen, el bot está apagado o sin conexión: avisa a soporte.")


def test_resumen_con_perfil_lleva_su_seccion_sin_datos_personales(conn):
    _con_actividad(conn)
    ayer = iso(AHORA - timedelta(days=1))
    contacto_perfil(conn, "perfil:100012345678", "Luis Pérez")
    with conn:
        conn.execute("INSERT INTO acciones (tipo, resultado, hecho_en, plataforma) VALUES "
                     "('dm','ok',?,'facebook_perfil'), ('dm','ok',?,'facebook_perfil'), "
                     "('respuesta','ok',?,'facebook_perfil')", (ayer, ayer, ayer))
        conn.execute("INSERT INTO leads (user_id, usuario, nombre, telefono, creado_en, plataforma) VALUES "
                     "('perfil:100012345678', 'Luis Pérez', 'Luis', ?, ?, 'facebook_perfil')", (TELEFONO, ayer))
        conn.execute("UPDATE estado_bot SET modo = 'frenado' WHERE id = 2")
    asunto, cuerpo = alertas.texto_resumen(conn, AHORA)
    assert alertas.perfil_en_uso(conn)
    assert asunto.endswith("Ayer: 3 mensajes y 2 respuestas")  # Página + perfil
    pagina, perfil = cuerpo.split("Perfil personal de Facebook (ayer)")
    assert "Página de Facebook\nMensajes privados enviados: 1\n" in pagina and "Leads (dejaron su número): 0" in pagina
    assert "Mensajes privados enviados: 2\n" in perfil
    assert "Respuestas en público: 1\n" in perfil and "desborde" not in perfil  # Plan 2.0 (P6)
    assert "Leads (dejaron su número): 1\n" in perfil
    assert "Sin computadora vinculada" in perfil and "estado del perfil: frenado" in perfil
    for dato in (TELEFONO, "801 555", "Luis", "100012345678", "perfil:1", "perfil:u"):
        assert dato not in cuerpo and dato not in asunto


def test_resumen_con_computadora_vinculada_aunque_no_haya_filas(conn):
    vincular()
    _, cuerpo = alertas.texto_resumen(conn, AHORA)
    assert "Perfil personal de Facebook (ayer)" in cuerpo and "Sin computadora (no da señales)" in cuerpo


# ---------------------------------------------------------------- latido del proceso del perfil


def test_latido_del_perfil_solo_con_computadora_vinculada(conn, correos):
    assert not alertas.revisar_latido_perfil(conn, AHORA)  # sin vincular: nada
    vincular()
    with conn:
        conn.execute("INSERT INTO telemetria (clave, valor) VALUES ('perfil_latido', ?)",
                     (iso(AHORA - timedelta(minutes=5)),))
    assert not alertas.revisar_latido_perfil(conn, AHORA)
    with conn:
        conn.execute("UPDATE telemetria SET valor = ? WHERE clave = 'perfil_latido'",
                     (iso(AHORA - timedelta(minutes=20)),))
    assert alertas.revisar_latido_perfil(conn, AHORA)
    assert not alertas.revisar_latido_perfil(conn, AHORA + timedelta(minutes=5))
    assert not alertas.revisar_latido_perfil(conn, AHORA + timedelta(hours=3))  # uno por caída (11 dic)
    assert len(correos) == 1
    asunto, cuerpo = correos[0]
    assert "perfil no responde" in asunto and "La Página sigue igual" in cuerpo
    with conn:  # vuelve y se cae otra vez: otro correo
        conn.execute("UPDATE telemetria SET valor = ? WHERE clave = 'perfil_latido'", (iso(AHORA + timedelta(hours=4)),))
    assert alertas.revisar_latido_perfil(conn, AHORA + timedelta(hours=4, minutes=16)) and len(correos) == 2
    with conn:
        conn.execute("UPDATE telemetria SET valor = ? WHERE clave = 'perfil_latido'", (iso(AHORA + timedelta(hours=5)),))
    config.guardar(conn, "perfil_apagado", True)
    assert not alertas.revisar_latido_perfil(conn, AHORA + timedelta(hours=7))


def test_el_vigilante_del_panel_revisa_el_latido_del_perfil(conn, correos):
    vincular()
    with conn:
        conn.execute("INSERT INTO telemetria (clave, valor) VALUES ('perfil_latido', ?)",
                     (iso(AHORA - timedelta(hours=1)),))
        conn.execute("UPDATE estado_bot SET modo = 'activo', ultimo_latido = ? WHERE id = 1", (iso(AHORA),))
    alertas.vigilar_una_vez(conn, AHORA)
    assert any("perfil no responde" in a for a, _ in correos)


# ---------------------------------------------------------------- telemetría


def test_latido_sin_perfil_no_lleva_datos_del_perfil(conn):
    lat = telemetria._latido(conn, AHORA)
    assert "perfil" not in lat["datos"]


def test_latido_con_perfil_solo_cifras_y_estados(conn):
    vincular()
    contacto_perfil(conn, "perfil:100012345678", "Luis Pérez")
    meter_comentario(conn, "c-pag", "Ana López")  # cola de la Página: 1
    with conn:
        conn.execute("INSERT INTO comentarios (id, post_id, user_id, nombre, texto, comentado_en, recibido_en, estado, "
                     "actualizado_en, plataforma) VALUES ('perfil:555_1', 'perfil:555', 'perfil:100012345678', "
                     "'Luis Pérez', 'info 8015551234', ?, ?, 'pendiente', ?, 'facebook_perfil')",
                     (iso(AHORA), iso(AHORA), iso(AHORA)))
        conn.execute("INSERT INTO acciones (tipo, resultado, hecho_en, plataforma) VALUES "
                     "('dm','ok',?,'facebook_perfil'), ('dm','ok',?,'facebook')",
                     (iso(AHORA - timedelta(hours=1)), iso(AHORA - timedelta(hours=1))))
        conn.execute("UPDATE estado_bot SET modo = 'sesion_cerrada' WHERE id = 2")
    computadora.guardar_latido(conn, {"version": "9.9.9", "cuenta": "100099999999", "internet": True}, AHORA)
    an = telemetria.anonimizador(conn, AHORA)
    datos = telemetria._latido(conn, AHORA, an)["datos"]
    assert datos["perfil"] == {"modo": "sesion_cerrada", "cola": 1, "dm_24h": 1, "pc_conectada": True}
    assert datos["cola"] == 1 and datos["dm_24h"] == 1  # las de arriba, solo de la Página
    texto = json.dumps(datos, ensure_ascii=False)
    for dato in ("Luis", "100012345678", "100099999999", "8015551234", "perfil:", "info"):
        assert dato not in texto


@pytest.mark.parametrize("modo, esperado", [
    ("activo", "activo"), ("descansando", "descansando"), ("frenado", "frenado"),
    ("sesion_cerrada", "sesion_cerrada"), ("parado_revision", "parado_revision"),
    ("sin_computadora", "falta_configurar"), ("computadora_desconectada", "sin_senal"),
    ("sin_internet_pc", "sin_internet"), ("actualizar_computadora", "parado_revision"), ("raro", "parado_revision"),
])
def test_modos_del_perfil_con_nombres_del_central(modo, esperado):
    assert telemetria.modo_perfil(modo) == esperado
    assert telemetria.modo_perfil(modo, apagado=True) == "apagado"


def test_latido_con_perfil_apagado(conn):
    vincular()
    config.guardar(conn, "perfil_apagado", True)
    perfil = telemetria._latido(conn, AHORA)["datos"]["perfil"]
    assert perfil["modo"] == "apagado" and perfil["pc_conectada"] is False


def test_eventos_del_perfil_con_su_nivel_y_sin_datos_personales(conn):
    contacto_perfil(conn, "perfil:u:luis.perez", "Luis Pérez")
    with conn:
        conn.execute("INSERT INTO eventos (tipo, detalle, creado_en, plataforma) VALUES "
                     "('perfil_sesion', 'Facebook cerró la sesión', ?, 'facebook_perfil'), "
                     "('perfil_frenado', 'aviso a luis.perez y perfil:u:luis.perez', ?, 'facebook_perfil'), "
                     "('perfil_estado', 'activo → descansando', ?, 'facebook_perfil'), "
                     "('error', 'x', ?, 'facebook')", (iso(AHORA),) * 4)
    eventos = telemetria._del_bot(conn, 0, "", telemetria.anonimizador(conn, AHORA))
    por_tipo = {e["tipo"]: e for e in eventos}
    assert por_tipo["perfil_sesion"]["nivel"] == "critico"
    assert por_tipo["perfil_frenado"]["nivel"] == "aviso" and por_tipo["perfil_estado"]["nivel"] == "info"
    assert por_tipo["perfil_sesion"]["datos"]["plataforma"] == "facebook_perfil"
    assert "plataforma" not in por_tipo["error"]["datos"]  # los de la Página, igual que antes
    detalle = por_tipo["perfil_frenado"]["detalle"]
    assert "luis.perez" not in detalle and "@#" in detalle


def test_anonimizador_quita_los_ids_de_prueba_del_perfil(conn):
    config.guardar(conn, "perfil_usuarios_prueba", ["perfil:u:marta.gil"])
    an = telemetria.anonimizador(conn, AHORA)
    assert "marta.gil" not in an("probado con marta.gil")
