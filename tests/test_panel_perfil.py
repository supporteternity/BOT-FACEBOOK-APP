"""Panel con el canal «perfil» (fase P5-A; DISENO-PERFIL §2.6): selector Página · Perfil (cookie del navegador),
filtros por `plataforma`, Inicio del perfil (estado, cola, tope con calentamiento), botones que solo tocan su canal,
topes 500 · 750 · 1000 con «Entiendo el riesgo», Ajustes del perfil, publicaciones y «Reintentar» de un DM incierto.
Sin internet."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from bot import config
from bot.ritmo import iso
from panel.app import COOKIE_CANAL, crear_app

CLAVE = "clave-panel"


def nuevo_cliente():
    return TestClient(crear_app(), base_url="http://127.0.0.1")


def entrar(c, clave=CLAVE, usuario=""):
    return c.post("/entrar", data={"contrasena": clave, "usuario": usuario}, follow_redirects=False)


@pytest.fixture
def dueno(conn):
    (config.carpeta_datos() / ".env").write_text(f"PANEL_CONTRASENA={CLAVE}\n", encoding="utf-8")
    c = nuevo_cliente()
    assert entrar(c).status_code == 303
    return c


@pytest.fixture
def equipo(conn, dueno):
    r = dueno.post("/usuarios/nuevo", data={"nombre": "Carla", "rol": "equipo", "clave": "equipo-123"},
                   follow_redirects=False)
    assert r.status_code == 303, r.text
    c = nuevo_cliente()
    assert entrar(c, "equipo-123", "Carla").status_code == 303
    return c


def vincular():
    """Computadora vinculada: el token (solo su resumen) en el .env, como lo deja `vinculo` al dar de alta."""
    from bot.perfil import vinculo

    config.guardar_secretos({vinculo.CLAVE_TOKEN: "sha256$" + "0" * 64})


def perfil(c):
    c.cookies.set(COOKIE_CANAL, "perfil")
    return c


def ahora():
    return datetime.now(UTC)


def meter(conn, cid, nombre, plataforma="facebook", estado="pendiente", motivo=None, dm_en=None, activa=1,
          hace_min=10):
    """Publicación + contacto + comentario del canal. En el perfil, ids con «perfil:» (CONTRATOS §8.2)."""
    pre = "perfil:" if plataforma == "facebook_perfil" else ""
    post, user = f"{pre}9001", f"{pre}{nombre}-id"
    momento = iso(ahora() - timedelta(minutes=hace_min))
    with conn:
        conn.execute("INSERT OR IGNORE INTO publicaciones (id, primera_vez, plataforma, activa) VALUES (?, ?, ?, ?)",
                     (post, momento, plataforma, activa))
        conn.execute("INSERT OR IGNORE INTO contactos (user_id, usuario, plataforma) VALUES (?, ?, ?)",
                     (user, nombre, plataforma))
        conn.execute("INSERT INTO comentarios (id, post_id, user_id, nombre, texto, comentado_en, recibido_en, estado, "
                     "motivo, dm_en, actualizado_en, plataforma) VALUES (?, ?, ?, ?, 'info', ?, ?, ?, ?, ?, ?, ?)",
                     (f"{post}_{cid}", post, user, nombre, momento, momento, estado, motivo, dm_en, momento,
                      plataforma))
    return f"{post}_{cid}"


def meter_lead(conn, nombre, plataforma="facebook"):
    pre = "perfil:" if plataforma == "facebook_perfil" else ""
    with conn:
        conn.execute("INSERT INTO leads (user_id, usuario, telefono, creado_en, plataforma) VALUES (?, ?, ?, ?, ?)",
                     (f"{pre}{nombre}-id", nombre, "+18015550000", iso(ahora()), plataforma))


def dm(conn, hace: timedelta, plataforma="facebook_perfil", resultado="ok"):
    with conn:
        conn.execute("INSERT INTO acciones (tipo, resultado, hecho_en, plataforma) VALUES ('dm', ?, ?, ?)",
                     (resultado, iso(ahora() - hace), plataforma))


def latido_perfil(conn):
    """El proceso «perfil» está vivo (si no, la cabecera dice «El bot no responde»)."""
    with conn:
        conn.execute("INSERT INTO telemetria (clave, valor) VALUES ('perfil_latido', ?) ON CONFLICT(clave) DO UPDATE "
                     "SET valor = excluded.valor", (iso(ahora()),))


def modo(conn, fila):
    return conn.execute("SELECT modo FROM estado_bot WHERE id = ?", (fila,)).fetchone()[0]


def poner_modo(conn, fila, valor, hasta=None):
    with conn:
        conn.execute("UPDATE estado_bot SET modo = ?, frenado_hasta = ? WHERE id = ?", (valor, hasta, fila))


# ---------------------------------------------------------------- selector


def test_el_selector_guarda_una_cookie_del_navegador(dueno):
    r = dueno.post("/ver", data={"vista": "perfil", "volver": "/registro"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/registro"
    galleta = r.headers["set-cookie"]
    assert f"{COOKIE_CANAL}=perfil" in galleta and "HttpOnly" in galleta and "samesite=strict" in galleta.lower()
    assert "El perfil está" in dueno.get("/").text
    dueno.post("/ver", data={"vista": "pagina"})
    assert "El perfil está" not in dueno.get("/").text


def test_con_https_la_cookie_es_secure(dueno, monkeypatch):
    monkeypatch.setenv("PANEL_HTTPS", "1")
    r = dueno.post("/ver", data={"vista": "perfil"}, follow_redirects=False)
    assert "Secure" in r.headers["set-cookie"]


@pytest.mark.parametrize("volver", ["//otra.web", "https://otra.web/", "/ajustes?x=1", "/../admin", ""])
def test_el_selector_solo_vuelve_a_secciones_del_panel(dueno, volver):
    r = dueno.post("/ver", data={"vista": "perfil", "volver": volver}, follow_redirects=False)
    assert r.headers["location"] == "/"


@pytest.mark.parametrize("valor", ["", "PERFIL", "pagina2", "otra", "1"])
def test_cookie_invalida_o_ausente_es_la_pagina(dueno, valor):
    dueno.cookies.set(COOKIE_CANAL, valor)
    html = dueno.get("/").text
    assert "El bot está" in html and "El perfil está" not in html
    assert "Conexión con Facebook" in html


def test_un_valor_raro_en_el_selector_elige_la_pagina(dueno):
    r = dueno.post("/ver", data={"vista": "otra"}, follow_redirects=False)
    assert f"{COOKIE_CANAL}=pagina" in r.headers["set-cookie"]


def test_con_pagina_no_hay_nada_del_perfil(dueno, conn):
    meter(conn, "1", "ana")
    meter(conn, "2", "pepe", plataforma="facebook_perfil")
    html = dueno.get("/").text
    assert "chats individuales del perfil" not in html and "calentamiento" not in html.lower()
    assert 'data-cifra="cola">1<' in html


# ---------------------------------------------------------------- filtros por canal


def test_registro_y_csv_filtran_por_canal(dueno, conn):
    meter(conn, "1", "anapagina")
    meter(conn, "2", "pepeperfil", plataforma="facebook_perfil")
    html, csv = dueno.get("/registro").text, dueno.get("/registro.csv").text
    assert "anapagina" in html and "pepeperfil" not in html
    assert "anapagina" in csv and "pepeperfil" not in csv
    perfil(dueno)
    html, csv = dueno.get("/registro").text, dueno.get("/registro.csv").text
    assert "pepeperfil" in html and "anapagina" not in html
    assert "pepeperfil" in csv and "anapagina" not in csv
    for filtro in ("pendientes", "pendiente", "atender"):
        assert "anapagina" not in dueno.get(f"/registro?estado={filtro}").text


def test_atender_e_inicio_cuentan_solo_su_canal(dueno, conn):
    meter(conn, "1", "anapagina", estado="fallido")
    meter(conn, "2", "pepeperfil", plataforma="facebook_perfil", estado="fallido")
    meter(conn, "3", "luisperfil", plataforma="facebook_perfil")
    meter(conn, "4", "evaperfil", plataforma="facebook_perfil")
    assert 'data-cifra="cola">0<' in dueno.get("/").text
    assert "anapagina" in dueno.get("/registro?estado=atender").text
    perfil(dueno)
    html = dueno.get("/").text
    assert 'data-cifra="cola">2<' in html and "1 persona necesita" in html
    atender = dueno.get("/registro?estado=atender").text
    assert "pepeperfil" in atender and "anapagina" not in atender


def test_leads_y_csv_filtran_por_canal(dueno, conn):
    meter_lead(conn, "leadpagina")
    meter_lead(conn, "leadperfil", "facebook_perfil")
    html, csv = dueno.get("/leads").text, dueno.get("/leads.csv").text
    assert "leadpagina" in html and "leadperfil" not in html
    assert "leadpagina" in csv and "leadperfil" not in csv
    perfil(dueno)
    html, csv = dueno.get("/leads").text, dueno.get("/leads.csv").text
    assert "leadperfil" in html and "leadpagina" not in html
    assert "leadperfil" in csv and "leadpagina" not in csv
    assert "facebook.com/perfil:" not in html  # una publicación del perfil sin enlace no se inventa


def test_publicaciones_filtran_por_canal(dueno, conn):
    meter(conn, "1", "ana")
    meter(conn, "2", "pepe", plataforma="facebook_perfil", activa=0)
    html = dueno.get("/publicaciones").text
    assert "…9001" in html and "Las nuevas llegan desactivadas" not in html
    assert "/publicaciones/perfil" not in html
    perfil(dueno)
    html = dueno.get("/publicaciones").text
    assert "/publicaciones/perfil%3A9001/activa" in html and "Las nuevas llegan desactivadas" in html
    assert 'action="/publicaciones/9001/activa"' not in html


# ---------------------------------------------------------------- publicaciones del perfil


def test_activar_una_publicacion_del_perfil(dueno, conn):
    meter(conn, "1", "pepe", plataforma="facebook_perfil", activa=0)
    perfil(dueno)
    r = dueno.post("/publicaciones/perfil:9001/activa", data={"activa": "1", "vista": "perfil"},
                   follow_redirects=False)
    assert r.status_code == 303
    assert conn.execute("SELECT activa FROM publicaciones WHERE id = 'perfil:9001'").fetchone()[0] == 1


def test_el_interruptor_no_toca_publicaciones_de_otro_canal(dueno, conn):
    meter(conn, "1", "ana")
    meter(conn, "2", "pepe", plataforma="facebook_perfil", activa=0)
    r = dueno.post("/publicaciones/9001/activa", data={"activa": "0", "vista": "perfil"}, follow_redirects=False)
    assert r.status_code == 404
    assert conn.execute("SELECT activa FROM publicaciones WHERE id = '9001'").fetchone()[0] == 1
    dueno.cookies.set(COOKIE_CANAL, "pagina")
    assert dueno.post("/publicaciones/perfil:9001/activa", data={"activa": "1"},
                      follow_redirects=False).status_code == 404
    assert conn.execute("SELECT activa FROM publicaciones WHERE id = 'perfil:9001'").fetchone()[0] == 0


# ---------------------------------------------------------------- botones de estado


def test_pausar_y_reanudar_el_perfil_no_tocan_la_pagina(dueno, conn):
    perfil(dueno)
    assert dueno.post("/pausar", data={"vista": "perfil"}, follow_redirects=False).status_code == 303
    assert config.leer(conn, "perfil_orden_pausa") is True and config.leer(conn, "orden_pausa") is False
    dueno.post("/reanudar", data={"vista": "perfil"})
    assert config.leer(conn, "perfil_orden_pausa") is False


def test_pausar_la_pagina_no_toca_el_perfil(dueno, conn):
    perfil(dueno)
    dueno.post("/pausar", data={"vista": "pagina"})  # el formulario manda sobre el selector (dos pestañas)
    assert config.leer(conn, "orden_pausa") is True and config.leer(conn, "perfil_orden_pausa") is False
    dueno.cookies.set(COOKIE_CANAL, "pagina")
    dueno.post("/pausar")  # sin campo: el selector
    assert config.leer(conn, "perfil_orden_pausa") is False


def test_sin_campo_es_la_pagina_aunque_el_selector_diga_perfil(dueno, conn):
    """Revisión P5, D1: la cookie es de todo el navegador; otra pestaña pudo cambiarla."""
    perfil(dueno)
    dueno.post("/pausar")
    assert config.leer(conn, "orden_pausa") is True and config.leer(conn, "perfil_orden_pausa") is False


def test_apagar_y_encender_el_perfil_no_tocan_la_pagina(dueno, conn):
    poner_modo(conn, 2, "activo")
    perfil(dueno)
    dueno.post("/apagar", data={"vista": "perfil"})
    assert config.leer(conn, "perfil_apagado") is True and config.leer(conn, "apagado") is False
    assert modo(conn, 1) == "activo" and modo(conn, 2) == "activo"  # la fila 2 la decide el proceso «perfil»
    ev = conn.execute("SELECT plataforma FROM eventos WHERE tipo = 'apagado'").fetchall()
    assert [e[0] for e in ev] == ["facebook_perfil"]
    latido_perfil(conn)
    html = dueno.get("/").text
    assert "Apagado" in html and 'action="/encender"' in html and 'name="vista" value="perfil"' in html
    config.guardar(conn, "perfil_orden_pausa", True)
    dueno.post("/encender", data={"vista": "perfil"})
    assert config.leer(conn, "perfil_apagado") is False and config.leer(conn, "perfil_orden_pausa") is False
    assert config.leer(conn, "apagado") is False


def test_apagar_la_pagina_no_toca_el_perfil(dueno, conn):
    poner_modo(conn, 2, "descansando")
    perfil(dueno)
    dueno.post("/apagar", data={"vista": "pagina"})
    assert config.leer(conn, "apagado") is True and modo(conn, 1) == "apagado"
    assert config.leer(conn, "perfil_apagado") is False and modo(conn, 2) == "descansando"
    dueno.post("/encender", data={"vista": "pagina"})
    assert modo(conn, 2) == "descansando"


def test_encender_el_perfil_no_borra_una_parada(dueno, conn):
    poner_modo(conn, 2, "sesion_cerrada")
    config.guardar(conn, "perfil_apagado", True)
    dueno.post("/encender", data={"vista": "perfil"})
    assert modo(conn, 2) == "sesion_cerrada"
    poner_modo(conn, 2, "apagado")  # el bucle no quita «apagado»: encender lo devuelve a activo
    dueno.post("/encender", data={"vista": "perfil"})
    assert modo(conn, 2) == "activo"


@pytest.mark.parametrize("parada", ["sesion_cerrada", "parado_revision"])
def test_reanudar_el_perfil_quita_una_parada_de_persona(dueno, conn, parada):
    poner_modo(conn, 2, parada)
    poner_modo(conn, 1, "parado_revision")
    dueno.post("/reanudar", data={"vista": "perfil"})
    assert modo(conn, 2) == "activo" and modo(conn, 1) == "parado_revision"
    ev = conn.execute("SELECT plataforma FROM eventos WHERE tipo = 'reanudar'").fetchall()
    assert [e[0] for e in ev] == ["facebook_perfil"]


def test_reanudar_no_se_salta_la_espera_de_facebook(dueno, conn):
    hasta = iso(ahora() + timedelta(hours=20))
    poner_modo(conn, 2, "frenado", hasta)
    config.guardar(conn, "perfil_orden_pausa", True)
    dueno.post("/reanudar", data={"vista": "perfil"})
    assert modo(conn, 2) == "frenado" and config.leer(conn, "perfil_orden_pausa") is False


def test_reanudar_la_pagina_no_toca_el_perfil(dueno, conn):
    poner_modo(conn, 2, "sesion_cerrada")
    poner_modo(conn, 1, "parado_revision")
    perfil(dueno)
    dueno.post("/reanudar", data={"vista": "pagina"})
    assert modo(conn, 1) == "activo" and modo(conn, 2) == "sesion_cerrada"


# ---------------------------------------------------------------- cabecera e Inicio del perfil


@pytest.mark.parametrize("valor, texto", [
    ("activo", "Le falta algo para trabajar"), ("descansando", "Descansando"), ("pausado", "Reanudando"),
    ("frenado", "Facebook frenó al perfil"), ("parado_revision", "Necesita a una persona"),
    ("sesion_cerrada", "Hay que volver a entrar en Facebook"), ("sin_computadora", "Falta vincular la computadora"),
    ("computadora_desconectada", "La computadora no da señales"),
    ("actualizar_computadora", "Hay que actualizar la computadora"),
    ("sin_internet_pc", "La computadora no tiene internet"),
    ("sin_trabajar", "Lleva 1 hora sin trabajar"),  # §39
])
def test_cabecera_e_inicio_con_el_estado_del_perfil(dueno, conn, valor, texto):
    vincular()
    poner_modo(conn, 2, valor)
    poner_modo(conn, 1, "limite_meta", iso(ahora() + timedelta(hours=1)))
    latido_perfil(conn)
    html = perfil(dueno).get("/").text
    assert texto in html and "Perfil:" in html
    assert "En espera por Meta" not in html  # la Página no se cuela en la vista del perfil


def test_pausado_no_tapa_una_sesion_cerrada(dueno, conn):
    poner_modo(conn, 2, "sesion_cerrada")
    config.guardar(conn, "perfil_orden_pausa", True)
    latido_perfil(conn)
    html = perfil(dueno).get("/").text
    assert "Hay que volver a entrar en Facebook" in html and 'action="/reanudar"' in html


def test_sin_latido_del_proceso_perfil_no_responde(dueno, conn):
    vincular()  # sin computadora vinculada lo que se enseña es «Falta vincular la computadora»
    poner_modo(conn, 2, "activo")
    assert "El bot no responde" in perfil(dueno).get("/").text


def test_inicio_del_perfil_avisa_de_los_chats(dueno):
    html = perfil(dueno).get("/").text
    assert ("El bot lee todos los chats individuales del perfil (no los de grupo): si un amigo o familiar escribe un "
            "teléfono o \"info\", también se trata como lead") in html.replace("&#34;", '"')
    assert 'name="vista" value="perfil"' in html  # los botones dicen su canal


def test_primeros_pasos_del_perfil_piden_la_computadora_no_la_pagina(dueno):
    html = perfil(dueno).get("/").text
    assert "Vincula la computadora del perfil" in html and "Conecta la Página de Facebook" not in html
    assert "Conecta la Página de Facebook" in dueno.get("/", cookies={COOKIE_CANAL: "pagina"}).text


# ------------------------------------------- Inicio del perfil: botón «Conectar Facebook» (equivale a «Conexión»)

BOTON_FB = 'href="/admin/perfil#t-sesion"'


def latido_computadora(conn, cuenta=None):
    from bot.perfil import computadora

    computadora.guardar_latido(conn, {"version": "9.9.9", "cuenta": cuenta, "internet": True}, ahora())


def test_sin_computadora_el_paso_de_facebook_espera_a_vincularla(dueno):
    html = perfil(dueno).get("/").text
    assert "Conecta Facebook con la cuenta del perfil" in html
    assert BOTON_FB not in html  # sin computadora el botón no haría nada: primero «Vincular»


def test_vinculada_sin_sesion_sale_el_boton_conectar_facebook(dueno, conn):
    vincular()
    latido_computadora(conn)  # la computadora responde, pero sin cuenta de Facebook abierta
    html = perfil(dueno).get("/").text
    assert BOTON_FB in html and "Conectar Facebook" in html
    assert "Vincula la computadora del perfil" not in html


def test_con_la_cuenta_abierta_el_paso_queda_hecho(dueno, conn):
    vincular()
    latido_computadora(conn, cuenta="1000123")
    html = perfil(dueno).get("/").text
    assert BOTON_FB not in html and "Conecta Facebook con la cuenta del perfil" not in html


def test_otra_cuenta_abierta_pide_conectar_facebook(dueno, conn):
    vincular()
    config.guardar(conn, "perfil_cuenta_id", "1000123")
    latido_computadora(conn, cuenta="999")
    assert BOTON_FB in perfil(dueno).get("/").text


def test_sesion_cerrada_tiene_boton_para_volver_a_entrar(dueno, conn):
    vincular()
    latido_computadora(conn, cuenta="1000123")
    latido_perfil(conn)
    poner_modo(conn, 2, "sesion_cerrada")
    html = perfil(dueno).get("/").text
    assert "Hay que volver a entrar en Facebook" in html and BOTON_FB in html


def test_el_equipo_no_ve_el_boton_conectar_facebook(conn, equipo):
    vincular()
    latido_computadora(conn)
    poner_modo(conn, 2, "sesion_cerrada")
    html = perfil(equipo).get("/").text
    assert "Conecta Facebook con la cuenta del perfil" in html and BOTON_FB not in html


# ---------------------------------------------------------------- calentamiento


@pytest.mark.parametrize("primero, texto, tope", [  # §37: sin calentamiento, siempre el tope elegido
    (None, "Hasta 750 al día (tu tope)", 750),
    (timedelta(days=3), "Hasta 750 al día (tu tope)", 750),
    (timedelta(days=8), "Hasta 750 al día (tu tope)", 750),
    (timedelta(days=20), "Hasta 750 al día (tu tope)", 750),
])
def test_sin_calentamiento_el_tope_elegido(dueno, conn, primero, texto, tope):
    config.guardar(conn, "perfil_tope_diario_dm", 750)
    if primero:
        dm(conn, primero)
    dm(conn, timedelta(hours=1))  # uno en las últimas 24 h
    dm(conn, timedelta(hours=1), plataforma="facebook")  # los de la Página no cuentan
    html = perfil(dueno).get("/").text
    assert texto in html
    assert f'data-cifra="dms_24h">1</strong> de {tope} mensajes privados' in html


def test_el_tope_de_la_pagina_no_lleva_calentamiento(dueno, conn):
    dm(conn, timedelta(hours=1), plataforma="facebook")
    html = dueno.get("/").text
    assert 'data-cifra="dms_24h">1</strong> de 1000 mensajes privados' in html


# ---------------------------------------------------------------- Ajustes del perfil y topes


def test_ajustes_del_perfil_tres_botones_y_sin_lo_fijado(dueno):
    html = perfil(dueno).get("/ajustes").text
    for valor in ("100", "200", "300", "500", "750", "1000"):  # CONTRATOS §14
        assert f'name="perfil_tope_diario_dm" value="{valor}"' in html
    assert 'name="perfil_tope_diario_dm" value="1000" checked' in html and "Recomendado" in html  # Plan 2.0 (P2): tope de fábrica 1000
    assert html.count("opcion-riesgo") == 2 and 'name="entiendo_riesgo"' in html
    assert "100 al día la primera semana y 250 la segunda" not in html  # §37: sin calentamiento
    assert "perfil_publicaciones" not in html and "perfil_bandeja" not in html
    assert 'name="tope_diario_dm"' not in html  # los de la Página, en la vista de la Página


@pytest.mark.parametrize("valor", [750, 1000])
def test_750_y_1000_sin_entiendo_el_riesgo_no_se_guardan(dueno, conn, valor):
    config.guardar(conn, "perfil_tope_diario_dm", 500)
    r = perfil(dueno).post("/ajustes/perfil", data={"perfil_tope_diario_dm": str(valor)})
    assert r.status_code == 400 and "Entiendo el riesgo" in r.text and "No se ha guardado" in r.text
    assert config.leer(conn, "perfil_tope_diario_dm") == 500


@pytest.mark.parametrize("valor", [750, 1000])
def test_750_y_1000_con_entiendo_el_riesgo_se_guardan(dueno, conn, valor):
    r = perfil(dueno).post("/ajustes/perfil", data={"perfil_tope_diario_dm": str(valor), "entiendo_riesgo": "1"})
    assert r.status_code == 200 and config.leer(conn, "perfil_tope_diario_dm") == valor
    assert f'name="perfil_tope_diario_dm" value="{valor}" checked' in r.text
    # Guardar otra cosa con el mismo tope no vuelve a pedir la casilla.
    r = dueno.post("/ajustes/perfil", data={"perfil_tope_diario_dm": str(valor), "perfil_modo_prueba": "1"})
    assert r.status_code == 200 and config.leer(conn, "perfil_tope_diario_dm") == valor


def test_volver_a_500_no_pide_la_casilla(dueno, conn):
    config.guardar(conn, "perfil_tope_diario_dm", 1000)
    r = perfil(dueno).post("/ajustes/perfil", data={"perfil_tope_diario_dm": "500"})
    assert r.status_code == 200 and config.leer(conn, "perfil_tope_diario_dm") == 500


@pytest.mark.parametrize("valor", ["600", "muchos", "1300", "50"])
def test_otros_topes_no_valen(dueno, conn, valor):
    r = perfil(dueno).post("/ajustes/perfil", data={"perfil_tope_diario_dm": valor, "entiendo_riesgo": "1"})
    assert r.status_code == 400 and config.leer(conn, "perfil_tope_diario_dm") == 1000


def test_ajustes_del_perfil_se_guardan_y_no_tocan_la_pagina(dueno, conn):
    r = perfil(dueno).post("/ajustes/perfil", data={
        "perfil_tope_diario_dm": "500", "perfil_tope_diario_desborde": "120", "perfil_desborde": "1",
        "perfil_usuarios_prueba": "100012345\n@amiga.prueba", "descanso_desde": "01:30", "descanso_hasta": "05:30",
        "perfil_zona": "America/Mexico_City"})
    assert r.status_code == 200, r.text
    assert config.leer(conn, "perfil_tope_diario_desborde") == 120
    assert config.leer(conn, "perfil_modo_prueba") is False  # casilla desmarcada
    assert config.leer(conn, "perfil_usuarios_prueba") == ["100012345", "amiga.prueba"]
    assert config.leer(conn, "perfil_descanso") == "01:30-05:30"
    assert config.leer(conn, "perfil_zona") == "America/Mexico_City"
    assert config.leer(conn, "modo_prueba") is True and config.leer(conn, "tope_diario_desborde") != 120
    ev = conn.execute("SELECT plataforma FROM eventos WHERE tipo = 'modo_prueba'").fetchall()
    assert [e[0] for e in ev] == ["facebook_perfil"]


@pytest.mark.parametrize("datos, texto", [
    ({"perfil_tope_diario_desborde": "5000"}, "entre 0 y 1000"),
    ({"perfil_tope_diario_desborde": "x"}, "tiene que ser un número"),
    ({"perfil_zona": "Marte/Base"}, "zona horaria"),
    ({"descanso_desde": "02:00", "descanso_hasta": "02:00"}, "descanso diario"),
])
def test_ajustes_del_perfil_malos_no_se_guardan(dueno, conn, datos, texto):
    antes = config.leer_todo(conn)
    r = perfil(dueno).post("/ajustes/perfil", data={"perfil_tope_diario_dm": "500", **datos})
    assert r.status_code == 400 and texto in r.text
    despues = config.leer_todo(conn)
    assert {k: v for k, v in despues.items() if k.startswith("perfil_")} == \
           {k: v for k, v in antes.items() if k.startswith("perfil_")}


def test_ajustes_de_la_pagina_siguen_igual_con_el_selector_en_perfil(dueno, conn):
    r = perfil(dueno).post("/ajustes", data={"tope_diario_dm": "1300", "tope_diario_desborde": "100"})
    assert r.status_code == 200 and config.leer(conn, "tope_diario_dm") == 1300
    assert 'name="tope_diario_dm" value="1300" checked' in r.text  # responde con la vista de la Página


def test_modo_de_prueba_de_la_cabecera_es_el_del_canal(dueno, conn):
    config.guardar(conn, "modo_prueba", False)
    assert "Modo de prueba activo" not in dueno.get("/registro").text
    assert "Modo de prueba activo en el perfil" in perfil(dueno).get("/registro").text


# ---------------------------------------------------------------- Reintentar un DM incierto del perfil


def test_reintentar_un_dm_incierto_del_perfil_dice_miralo_en_el_chat(dueno, conn):
    cid = meter(conn, "1", "pepe", plataforma="facebook_perfil", estado="fallido", motivo="dm_incierto")
    perfil(dueno)
    html = dueno.get("/registro?estado=fallido").text
    assert "No se sabe si llegó: míralo en el chat." in html and "/reintentar" not in html
    r = dueno.post(f"/registro/{cid}/reintentar", follow_redirects=False)
    assert r.status_code == 303 and "fallo=dm-incierto" in r.headers["location"]
    assert "No se sabe si llegó: míralo en el chat" in dueno.get(r.headers["location"]).text
    fila = conn.execute("SELECT estado, motivo FROM comentarios WHERE id = ?", (cid,)).fetchone()
    assert tuple(fila) == ("fallido", "dm_incierto")


def test_reintentar_un_fallido_normal_del_perfil_si_vale(dueno, conn):
    cid = meter(conn, "1", "pepe", plataforma="facebook_perfil", estado="fallido")
    r = perfil(dueno).post(f"/registro/{cid}/reintentar", follow_redirects=False)
    assert "hecho=reintentar" in r.headers["location"]
    assert conn.execute("SELECT estado FROM comentarios WHERE id = ?", (cid,)).fetchone()[0] == "pendiente"


def test_en_la_pagina_un_dm_incierto_se_sigue_reintentando(dueno, conn):
    cid = meter(conn, "1", "ana", estado="fallido", motivo="dm_incierto")
    assert "/reintentar" in dueno.get("/registro?estado=fallido").text
    r = dueno.post(f"/registro/{cid}/reintentar", follow_redirects=False)
    assert "hecho=reintentar" in r.headers["location"]


# ---------------------------------------------------------------- permisos


def test_el_equipo_usa_el_selector_y_ve_el_perfil(conn, equipo):
    meter(conn, "2", "pepeperfil", plataforma="facebook_perfil")
    meter_lead(conn, "leadperfil", "facebook_perfil")
    r = equipo.post("/ver", data={"vista": "perfil", "volver": "/"}, follow_redirects=False)
    assert r.status_code == 303
    assert "El perfil está" in equipo.get("/").text
    assert "pepeperfil" in equipo.get("/registro").text
    assert "leadperfil" in equipo.get("/leads").text
    assert equipo.get("/publicaciones").status_code == 200
    assert equipo.get("/registro.csv").status_code == 200 and equipo.get("/leads.csv").status_code == 200
    # Pausar y reanudar sí; apagar, ajustes y topes no.
    assert equipo.post("/pausar", data={"vista": "perfil"}, follow_redirects=False).status_code == 303
    assert config.leer(conn, "perfil_orden_pausa") is True
    assert equipo.post("/apagar", data={"vista": "perfil"}, follow_redirects=False).status_code == 403
    assert equipo.get("/ajustes", follow_redirects=False).status_code == 403
    r = equipo.post("/ajustes/perfil", data={"perfil_tope_diario_dm": "1000", "entiendo_riesgo": "1"},
                    follow_redirects=False)
    assert r.status_code == 403 and config.leer(conn, "perfil_tope_diario_dm") == 1000
    assert config.leer(conn, "perfil_apagado") is False
    html = equipo.get("/").text
    assert 'href="/ajustes#tope-perfil"' not in html and 'href="/admin/perfil"' not in html


def test_cambiar_de_canal_queda_en_la_auditoria(conn, dueno):
    dueno.post("/ver", data={"vista": "perfil"})
    fila = conn.execute("SELECT accion FROM auditoria WHERE ruta = '/ver'").fetchone()
    assert fila and "canal" in fila[0]


# ---------------------------------------------------------------- capturas P5: sin computadora no es «no responde»

def test_sin_computadora_vinculada_no_dice_que_el_bot_no_responde(conn, dueno):
    """Sin computadora vinculada (y sin proceso perfil) el Inicio del perfil pedía «Avisa a soporte». Lo que falta
    es vincular la computadora."""
    r = perfil(dueno).get("/")
    assert "Falta vincular la computadora" in r.text
    assert "El bot no responde" not in r.text


def test_perfil_apagado_sin_computadora_sigue_diciendo_apagado(conn, dueno):
    config.guardar(conn, "perfil_apagado", True)
    r = perfil(dueno).get("/")
    assert "Falta vincular la computadora" not in r.text.split("Antes de que", 1)[-1].split("Hoy en el perfil", 1)[0]
