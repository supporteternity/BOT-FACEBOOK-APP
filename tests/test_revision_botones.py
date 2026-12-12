"""Revisión de todos los botones del panel (7 dic, «que funcione realmente cada botón»). Cada test es un defecto que
encontró la revisión y ya está corregido."""

from datetime import UTC, datetime

from fastapi.testclient import TestClient
from test_panel_computadora import _de_tipo, entrar, vps  # noqa: F401 — fixtures
from test_panel_perfil import dueno, perfil  # noqa: F401 — fixtures

from bot import config
from panel.app import COOKIE_CANAL


def _modo_perfil(conn):
    return conn.execute("SELECT modo FROM estado_bot WHERE id = 2").fetchone()[0]


# D2 — «Guardar» en Conexión decía «Guardado.» sin guardar nada de la Página (el caso del cliente, 6 dic).
def test_conexion_vacia_no_dice_guardado_ni_inventa_el_verify_token(dueno, conn):  # noqa: F811
    r = dueno.post("/conexion", data={})
    assert r.status_code == 400 and "Guardado" not in r.text
    assert "no escribiste ningún dato" in r.text.lower()
    assert not config.cargar_secretos().get("META_VERIFY_TOKEN")


def test_conexion_a_medias_dice_lo_que_falta(dueno, conn):  # noqa: F811
    r = dueno.post("/conexion", data={"app_id": "12345"})
    assert r.status_code == 200 and config.cargar_secretos().get("META_APP_ID") == "12345"
    assert "Falta todavía" in r.text and "Page ID" in r.text and "token de la Página" in r.text


# D3 — En el Perfil, «Escribe el enlace de tu página (landing)» llevaba a unos Ajustes sin ese campo. Desde CONTRATOS
# §19, Ajustes del perfil tiene el campo y el paso lleva allí.
def test_paso_landing_del_perfil_lleva_a_los_ajustes_con_el_campo(dueno):  # noqa: F811
    html = perfil(dueno).get("/").text
    assert 'href="/ajustes?vista=perfil#landing"' in html
    ajustes = dueno.get("/ajustes?vista=perfil").text
    assert 'name="landing"' in ajustes and 'id="landing"' in ajustes


# D3b — «Abrir ventana de inicio de sesión»: sin señal de la computadora no se decía, y la página no se refrescaba.
def test_abrir_sesion_sin_senal_de_la_computadora_lo_dice_y_se_refresca(conn, vps, entrar):  # noqa: F811
    c = entrar("dueno")
    c.post("/admin/perfil/abrir-sesion")
    html = c.get("/admin/perfil").text
    assert "no da señales" in html and "data-recargar" in html


def test_ventana_ya_abierta_lo_dice_claro(conn, vps, entrar):  # noqa: F811
    _, agente, _ = vps
    c = entrar("dueno")
    c.post("/admin/perfil/abrir-sesion")
    t = agente.pedir()
    agente.devolver(t["id"], {"ok": True, "ventana": True})
    html = c.get("/admin/perfil").text
    assert "La ventana ya está abierta" in html and "Dock" in html
    assert "data-recargar" not in html  # ya no hay nada que esperar


# D5b — «Ya entré» prometía «el bot seguirá» y el perfil se quedaba parado hasta 15 min.
def test_ya_entre_reanuda_el_perfil_parado(conn, vps, entrar):  # noqa: F811
    with conn:
        conn.execute("UPDATE estado_bot SET modo = 'sesion_cerrada' WHERE id = 2")
    entrar("dueno").post("/admin/perfil/ya-entre")
    assert _modo_perfil(conn) == "activo"
    assert conn.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'reanudar' AND plataforma = 'facebook_perfil'"
                        ).fetchone()[0] == 1


def test_ya_entre_no_se_salta_el_freno_de_facebook(conn, vps, entrar):  # noqa: F811
    with conn:
        conn.execute("UPDATE estado_bot SET modo = 'frenado' WHERE id = 2")
    entrar("dueno").post("/admin/perfil/ya-entre")
    assert _modo_perfil(conn) == "frenado"


# D5 — Textos: sin «Guardado» al guardar, y un texto en blanco no hacía nada sin avisar.
def test_textos_dicen_guardado_y_avisan_del_texto_en_blanco(dueno, conn):  # noqa: F811
    from bot import textos

    textos.sembrar(conn)
    tid = conn.execute("SELECT id FROM textos WHERE tipo = 'dm' LIMIT 1").fetchone()[0]
    r = dueno.post(f"/textos/{tid}", data={"contenido": "Hola {nombre}, aquí tienes: {landing}", "activo": "1"},
                   follow_redirects=False)
    assert "hecho=guardado" in r.headers["location"]
    assert "Guardado" in dueno.get(r.headers["location"]).text
    r = dueno.post(f"/textos/{tid}", data={"contenido": "   ", "activo": "1"}, follow_redirects=False)
    assert "error=vacio" in r.headers["location"]
    assert "está en blanco" in dueno.get(r.headers["location"]).text


# D6 — Un botón del Perfil pulsado con la vista de la Página en la cookie volvía a la vista equivocada.
def test_boton_del_perfil_vuelve_a_la_vista_del_perfil(dueno, conn):  # noqa: F811
    dueno.cookies.set(COOKIE_CANAL, "pagina")
    r = dueno.post("/pausar", data={"vista": "perfil"}, follow_redirects=False)
    assert r.status_code == 303
    assert r.cookies.get(COOKIE_CANAL) == "perfil" or "vista=perfil" in r.headers["location"]


# D7 — Cambiar de canal en «Computadora del perfil» llevaba a Inicio.
def test_cambiar_de_canal_en_la_computadora_vuelve_alli(dueno):  # noqa: F811
    r = dueno.post("/ver", data={"vista": "pagina", "volver": "/admin/perfil"}, follow_redirects=False)
    assert r.headers["location"] == "/admin/perfil"


# D8 — Leads: «Ya le contesté» / «Que la atienda el bot» sin confirmación, y un id inventado decía que sí.
def test_leads_persona_confirma_y_rechaza_ids_que_no_existen(dueno, conn):  # noqa: F811
    with conn:
        conn.execute("INSERT INTO contactos (user_id, usuario, plataforma, humano, humano_motivo) "
                     "VALUES ('psid-9', 'Ana', 'facebook', 1, 'pidió hablar con alguien')")
    r = dueno.post("/leads/persona/psid-9/devolver", follow_redirects=False)
    assert r.status_code == 303 and "hecho=devuelta" in r.headers["location"]
    assert "la atiende el bot" in dueno.get(r.headers["location"]).text.lower()
    r = dueno.post("/leads/persona/psid-9/atendida", follow_redirects=False)
    assert "hecho=atendida" in r.headers["location"]
    assert dueno.post("/leads/persona/no-existe/atendida", follow_redirects=False).status_code == 404


def test_leads_del_perfil_no_mandan_a_business_suite(dueno):  # noqa: F811
    assert "Meta Business Suite" not in perfil(dueno).get("/leads").text


# D9 — Servidor de soporte: «desconectada», «encendido» y «apagado» no tenían mensaje.
def test_admin_central_tiene_mensaje_para_cada_resultado(dueno):  # noqa: F811
    for codigo, texto in (("desconectada", "Desconectada"), ("encendido", "encendido"), ("apagado", "apagado")):
        assert texto in dueno.get(f"/admin?ver=salud&central={codigo}").text, codigo


_ = (datetime, UTC, TestClient, _de_tipo)
