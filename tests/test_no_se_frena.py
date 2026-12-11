"""«Que el bot no se frene» en la Página (PLAN.md, decisiones del usuario del 1 dic; CONTRATOS §12). Con el Graph
falso: nada sale a internet.

Sin cambiar: un privado por persona y publicación, nunca duplicar, nunca «revisa tus mensajes» si el privado no
llegó, tope diario y modo de prueba."""

import random
from datetime import UTC, timedelta

import httpx
import pytest
from conftest import AHORA, PAGINA, meter_comentario
from graph_falso import GraphFalso, error

from bot import alertas, config, freno, procesar, ritmo, textos, trabajador
from bot.canal import PAGINA as CANAL_PAGINA
from bot.canal import PERFIL
from bot.ritmo import iso

POST = f"{PAGINA}_1"
MINUTO = timedelta(minutes=1)


@pytest.fixture
def correos(monkeypatch):
    enviados = []

    def enviar(asunto, cuerpo, dest, adjunto=None):
        enviados.append((asunto, cuerpo))
        return True

    monkeypatch.setattr(alertas, "_enviar", enviar)
    return enviados


@pytest.fixture
def base(conn, correos):
    textos.sembrar(conn)
    config.guardar(conn, "modo_prueba", False)
    config.guardar(conn, "descanso", config.DEFAULTS["descanso"])  # conftest lo quita; aquí, el de fábrica
    return conn


@pytest.fixture
def falso():
    return GraphFalso()


def rng():
    return random.Random(1)


def fila(conn, cid):
    return conn.execute("SELECT * FROM comentarios WHERE id = ?", (cid,)).fetchone()


def modo(conn, fila_estado=1):
    return conn.execute("SELECT * FROM estado_bot WHERE id = ?", (fila_estado,)).fetchone()


def eventos(conn, tipo):
    return [f[0] for f in conn.execute("SELECT detalle FROM eventos WHERE tipo = ? ORDER BY id", (tipo,))]


def publicados(falso):
    return [ll["cuerpo"].get("message", "") for ll in falso.de("respuesta")]


def mensaje(conn, psid, texto, cuando=AHORA - MINUTO, mid=None):
    with conn:
        conn.execute("INSERT INTO mensajes (user_id, de, texto, creado_en, mid) VALUES (?, 'persona', ?, ?, ?)",
                     (psid, texto, iso(cuando), mid or f"m-{psid}-{texto}-{cuando}"))


def info_mandada(falso):
    return [ll["cuerpo"]["message"]["text"] for ll in falso.de("mensaje")]


# ---------------------------------------------------------------- 1. límite de Meta


def test_el_comentario_que_recibe_el_613_va_por_el_desborde_durante_la_espera(base, falso):
    meter_comentario(base, "c1", "Ana", user_id="fb-ana")
    falso.poner("dm", error(613))
    assert procesar.procesar_comentario(base, falso.graph(), "c1", AHORA, rng()) == "reintentar"
    assert modo(base)["modo"] == "limite_meta"
    assert fila(base, "c1")["listo_desde"] is None  # no espera al fin de la pausa
    assert procesar.procesar_lote(base, falso.graph(), AHORA + MINUTO, rng(), solo_desborde=True) == 1
    c = fila(base, "c1")
    assert c["estado"] == "completado_desborde" and c["dm_en"] is None
    assert len(falso.de("dm")) == 1  # ningún privado durante la espera
    assert "ACADEMIA" in publicados(falso)[0] and "revisa" not in publicados(falso)[0].lower()


def test_con_el_desborde_apagado_el_613_espera_al_fin_de_la_pausa(base, falso):
    config.guardar(base, "desborde", False)
    meter_comentario(base, "c1", "Ana")
    falso.poner("dm", error(613), (200, {"recipient_id": "psid-1", "message_id": "m_1"}))
    procesar.procesar_comentario(base, falso.graph(), "c1", AHORA, rng())
    assert procesar.procesar_lote(base, falso.graph(), AHORA + MINUTO, rng(), solo_desborde=True) == 0
    assert falso.de("respuesta") == [] and fila(base, "c1")["estado"] == "reintentar"


# ---------------------------------------------------------------- 2. token o permisos: reintenta solo


@pytest.mark.parametrize("codigo, modo_esperado", [(200, "parado_revision"), (190, "token_invalido")])
def test_permisos_o_token_no_deja_el_comentario_fallido_y_reintenta_solo_a_los_15_min(base, falso, codigo,
                                                                                      modo_esperado):
    meter_comentario(base, "c1", "Ana")
    falso.poner("dm", error(codigo), (200, {"recipient_id": "psid-1", "message_id": "m_1"}))
    assert procesar.procesar_comentario(base, falso.graph(), "c1", AHORA, rng()) == "reintentar"
    c = fila(base, "c1")
    assert c["intentos"] == 0 and c["listo_desde"] is None and c["dm_en"] is None
    assert modo(base)["modo"] == modo_esperado
    assert freno.Freno(base).estado(AHORA + timedelta(minutes=14)).modo == modo_esperado
    assert freno.Freno(base).estado(AHORA + timedelta(minutes=15)).modo == "activo"
    assert eventos(base, "reintento_meta")
    # En cuanto Meta acepta, sigue: DM y «revisa tus mensajes».
    assert procesar.procesar_comentario(base, falso.graph(), "c1", AHORA + timedelta(minutes=15), rng()) == "completado"
    assert len(falso.de("dm")) == 2


def test_correo_al_pararse_y_despues_como_mucho_uno_al_dia(base, falso, correos):
    meter_comentario(base, "c1", "Ana")
    falso.poner("dm", error(200))
    momento = AHORA
    procesar.procesar_comentario(base, falso.graph(), "c1", momento, rng())
    assert len(correos) == 1
    for _ in range(8):  # 2 h de reintentos cada 15 min, todos con el mismo error
        momento += timedelta(minutes=15)
        assert freno.Freno(base).estado(momento).modo == "activo"
        procesar.procesar_comentario(base, falso.graph(), "c1", momento, rng())
        assert modo(base)["modo"] == "parado_revision"
    assert len(correos) == 1
    momento = AHORA + timedelta(hours=24, minutes=15)
    freno.Freno(base).estado(momento)
    procesar.procesar_comentario(base, falso.graph(), "c1", momento, rng())
    assert len(correos) == 2  # el recordatorio del día


def test_cuando_vuelve_a_funcionar_solo_avisa_una_vez(base, falso, correos):
    meter_comentario(base, "c1", "Ana")
    falso.poner("dm", error(190), (200, {"recipient_id": "psid-1", "message_id": "m_1"}))
    procesar.procesar_comentario(base, falso.graph(), "c1", AHORA, rng())
    assert procesar.revisar_recuperacion(base, AHORA) is False  # sigue parado
    despues = AHORA + timedelta(minutes=15)
    freno.Freno(base).estado(despues)
    procesar.procesar_comentario(base, falso.graph(), "c1", despues, rng())
    assert procesar.revisar_recuperacion(base, despues) is True
    assert eventos(base, "meta_recuperado") and "volvió" in correos[-1][0]
    assert procesar.revisar_recuperacion(base, despues + MINUTO) is False


def test_reanudar_a_mano_sigue_valiendo_al_momento(base, falso):
    meter_comentario(base, "c1", "Ana")
    falso.poner("dm", error(10))
    procesar.procesar_comentario(base, falso.graph(), "c1", AHORA, rng())
    freno.Freno(base).reanudar_manual(AHORA + MINUTO)
    assert freno.Freno(base).estado(AHORA + MINUTO).modo == "activo"


# ---------------------------------------------------------------- 3. Meta no responde


def test_sin_internet_reintenta_cada_minuto_y_tras_3_intentos_responde_en_publico(base, falso):
    meter_comentario(base, "c1", "Ana", user_id="fb-ana")
    falso.poner("dm", httpx.ConnectError)  # seguro que no salió
    g = falso.graph()
    assert procesar.procesar_comentario(base, g, "c1", AHORA, rng()) == "reintentar"
    assert fila(base, "c1")["listo_desde"] == iso(AHORA + MINUTO)
    assert procesar.procesar_comentario(base, g, "c1", AHORA + MINUTO, rng()) == "reintentar"
    assert fila(base, "c1")["listo_desde"] == iso(AHORA + 2 * MINUTO)
    procesar.procesar_comentario(base, g, "c1", AHORA + 2 * MINUTO, rng())
    assert fila(base, "c1")["motivo"] == "pendiente_error"
    assert procesar.procesar_comentario(base, g, "c1", AHORA + 2 * MINUTO, rng()) == "completado_error"
    assert len(falso.de("dm")) == 3
    texto = publicados(falso)[0]
    assert "ACADEMIA" in texto and "revisa" not in texto.lower()
    assert base.execute("SELECT resultado FROM acciones WHERE tipo = 'respuesta_error'").fetchone()[0] == "ok"


def test_privado_en_el_aire_tras_3_intentos_no_publica_nada_y_pide_atencion(base, falso, correos):
    meter_comentario(base, "c1", "Ana López")
    falso.poner("dm", httpx.ReadTimeout)  # quizá llegó
    g = falso.graph()
    for i in range(3):
        procesar.procesar_comentario(base, g, "c1", AHORA + i * MINUTO, rng())
    c = fila(base, "c1")
    assert c["estado"] == "fallido" and c["motivo"] == "dm_incierto"
    assert falso.de("respuesta") == [] and len(falso.de("dm")) == 3
    assert eventos(base, "atencion")
    assert procesar.avisar_atencion(base, AHORA + 3 * MINUTO) is True
    assert "Ana" in correos[-1][1] and "c1" in correos[-1][1]
    assert procesar.avisar_atencion(base, AHORA + 30 * MINUTO) is False  # nada nuevo


def test_avisos_de_atencion_agrupados_como_mucho_cada_15_min(base, correos):
    procesar._atencion(base, "c1", "Ana", "x", AHORA, CANAL_PAGINA)
    assert procesar.avisar_atencion(base, AHORA) is True
    procesar._atencion(base, "c2", "Luis", "x", AHORA + MINUTO, CANAL_PAGINA)
    procesar._atencion(base, "c3", "Eva", "x", AHORA + MINUTO, CANAL_PAGINA)
    assert procesar.avisar_atencion(base, AHORA + 5 * MINUTO) is False
    assert procesar.avisar_atencion(base, AHORA + 15 * MINUTO) is True
    assert "Luis" in correos[-1][1] and "Eva" in correos[-1][1] and "Ana" not in correos[-1][1]


def test_ni_la_pagina_ni_el_perfil_pausan_30_min(base):
    with base:
        base.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('meta_caida', 'x', ?)",
                     (iso(AHORA - MINUTO),))
        base.execute("INSERT INTO eventos (tipo, detalle, creado_en, plataforma) VALUES ('perfil_caida', 'x', ?, "
                     "'facebook_perfil')", (iso(AHORA - MINUTO),))
    assert procesar.circuito_abierto(base, AHORA) is None
    assert procesar.circuito_abierto(base, AHORA, PERFIL) is None  # §12.5: el perfil, igual


def test_racha_de_errores_avisa_como_mucho_una_vez_por_hora_y_no_para(base, falso, correos):
    for i in range(6):
        meter_comentario(base, f"c{i}", f"P{i}", hace_min=20 - i)
    falso.poner("dm", error(None, None, 500))
    assert procesar.procesar_lote(base, falso.graph(), AHORA, rng()) == 6  # no corta el lote
    assert len(eventos(base, "meta_caida")) == 1
    procesar.procesar_lote(base, falso.graph(), AHORA + MINUTO, rng())
    assert len(eventos(base, "meta_caida")) == 1
    assert sum("Meta no responde" in a for a, _ in correos) == 1


def _acciones(conn, canal, resultado, ids, momento):
    with conn:
        for i in ids:
            conn.execute("INSERT INTO acciones (tipo, comentario_id, resultado, hecho_en, plataforma) "
                         "VALUES ('dm', ?, ?, ?, ?)", (i, resultado, iso(momento), canal.plataforma))


@pytest.mark.parametrize("canal", [CANAL_PAGINA, PERFIL])
def test_no_responde_un_solo_correo_por_caida(base, correos, canal):
    """Decisión del usuario, 11 dic: «Meta no responde» (y «El perfil no responde») salía cada hora mientras durara
    la caída. Ahora, uno por caída: no se repite hasta que algo vuelve a salir bien y se cae otra vez."""
    quien = "Meta no responde" if canal is CANAL_PAGINA else "El perfil no responde"
    momento = AHORA
    _acciones(base, canal, "temporal", [f"a{i}" for i in range(5)], momento)
    procesar.revisar_cortacircuitos(base, momento, canal)
    for horas in (1, 2, 5):  # la caída sigue: más errores, ningún correo más
        momento = AHORA + timedelta(hours=horas, minutes=1)
        _acciones(base, canal, "temporal", [f"b{horas}{i}" for i in range(5)], momento)
        procesar.revisar_cortacircuitos(base, momento, canal)
    assert sum(quien in a for a, _ in correos) == 1
    assert len(eventos(base, canal.ev_caida)) == 1
    # Algo sale bien (vuelve) y se cae otra vez: otra caída, otro correo.
    momento += MINUTO
    _acciones(base, canal, "ok", ["ok1"], momento)
    momento += MINUTO
    _acciones(base, canal, "temporal", [f"c{i}" for i in range(5)], momento)
    procesar.revisar_cortacircuitos(base, momento, canal)
    assert sum(quien in a for a, _ in correos) == 2


# ---------------------------------------------------------------- 4. error raro de Meta


def test_error_raro_en_el_dm_responde_en_publico_con_texto_editable(base, falso):
    meter_comentario(base, "c1", "Ana", user_id="fb-ana")
    falso.poner("dm", error(12345, status=400))
    assert procesar.procesar_comentario(base, falso.graph(), "c1", AHORA, rng()) == "completado_error"
    c = fila(base, "c1")
    assert c["dm_en"] is None and c["publica_en"]
    texto = publicados(falso)[0]
    assert "Ana" in texto and "ACADEMIA" in texto and "revisa" not in texto.lower()
    assert base.execute("SELECT resultado FROM contactos WHERE user_id = 'fb-ana'").fetchone()[0] == "desborde"


def test_respuesta_error_es_un_tipo_publico_con_variantes(base):
    assert "respuesta_error" in textos.TIPOS and "respuesta_error" in textos.PUBLICOS
    variantes = [f[0] for f in base.execute("SELECT contenido FROM textos WHERE tipo = 'respuesta_error'")]
    assert len(variantes) == 3 and all("{palabra}" in v for v in variantes)
    assert not any("{landing}" in v for v in variantes)


def test_si_la_respuesta_de_error_agota_sus_reintentos_pide_atencion(base, falso):
    meter_comentario(base, "c1", "Ana")
    falso.poner("dm", error(12345, status=400))
    falso.poner("respuesta", error(None, None, 400, "raro"))
    momento = AHORA
    estado = procesar.procesar_comentario(base, falso.graph(), "c1", momento, rng())
    for _ in range(10):
        if estado == "fallido":
            break
        momento += timedelta(hours=1)
        estado = procesar.procesar_comentario(base, falso.graph(), "c1", momento, rng())
    assert estado == "fallido" and eventos(base, "atencion")


# ---------------------------------------------------------------- 5. palabra clave


def test_la_palabra_por_defecto_es_academia_y_sustituye_a_info(base):
    assert config.leer(base, "palabras_clave") == ["ACADEMIA"]
    _, texto = textos.preparar(base, "respuesta_desborde", "Ana", POST, rng())
    assert "ACADEMIA" in texto and "INFO" not in texto


def test_palabras_clave_editables_la_primera_va_en_los_textos(base):
    config.guardar(base, "palabras_clave", ["Salvaje", "curso gratis"])
    _, texto = textos.preparar(base, "respuesta_error", "Ana", POST, rng())
    assert "Salvaje" in texto


@pytest.mark.parametrize("texto, pide", [
    ("ACADEMIA", True), ("hola, académia por favor", True), ("Academia!", True),
    ("info", False), ("academiasalvaje", False), ("academia@gmail.com", False), ("www.academia.com", False),
])
def test_reconoce_la_palabra_sin_mayusculas_ni_acentos(texto, pide):
    assert procesar.escribio_palabra(texto, ["ACADEMIA"]) is pide


def test_reconoce_varias_palabras_y_frases():
    assert procesar.escribio_palabra("quiero el CURSO   gratis ya", ["Salvaje", "curso gratis"])
    assert not procesar.escribio_palabra("curso", ["Salvaje", "curso gratis"])


@pytest.mark.parametrize("valor", [[], ["a"], ["{x}"], ["555 123 4567"], ["x" * 41], ["ok"] * 11])
def test_palabras_clave_no_validas(valor):
    with pytest.raises(config.ErrorConfig):
        config.validar("palabras_clave", valor)


def test_sembrar_cambia_los_textos_de_fabrica_viejos_con_info_pero_no_los_del_cliente(conn):
    viejo = ("{nombre}, ¡gracias por comentar! 🔥 Escríbenos «INFO» por Messenger y te mandamos todo enseguida.")
    propio = "Escríbenos INFO, {nombre}"
    with conn:
        conn.execute("INSERT INTO textos (tipo, contenido) VALUES ('respuesta_desborde', ?)", (viejo,))
        conn.execute("INSERT INTO textos (tipo, contenido) VALUES ('respuesta_desborde', ?)", (propio,))
    textos.sembrar(conn)
    contenidos = [f[0] for f in conn.execute("SELECT contenido FROM textos WHERE tipo = 'respuesta_desborde'")]
    assert viejo not in contenidos and propio in contenidos
    assert any("{palabra}" in c for c in contenidos)


# ---------------------------------------------------------------- 6. información por Messenger


def test_quien_recibio_la_alternativa_y_escribe_cualquier_cosa_recibe_la_info_una_vez(base, falso):
    meter_comentario(base, "c1", "Ana", user_id="fb-ana")
    falso.poner("dm", error(10903))
    assert procesar.procesar_comentario(base, falso.graph(), "c1", AHORA, rng()) == "completado_alt"
    mensaje(base, "fb-ana", "hola")
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    mensaje(base, "fb-ana", "¿sigues?", cuando=AHORA)
    procesar.procesar_mensajes(base, falso.graph(), AHORA + MINUTO)
    assert len(info_mandada(falso)) == 1 and "academiasalvaje.com" in info_mandada(falso)[0]


def test_quien_no_comento_y_escribe_la_palabra_la_recibe_aunque_el_desborde_este_apagado(base, falso):
    config.guardar(base, "desborde", False)
    mensaje(base, "psid-nuevo", "Hola! ACADEMIA")
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert len(info_mandada(falso)) == 1


def test_info_ya_no_se_dispara_con_la_palabra_info(base, falso):
    mensaje(base, "psid-nuevo", "info por favor")
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert info_mandada(falso) == []


def test_quien_recibio_el_privado_nunca_recibe_la_info(base, falso):
    meter_comentario(base, "c1", "Ana", user_id="psid-1")
    procesar.procesar_comentario(base, falso.graph(), "c1", AHORA, rng())
    assert fila(base, "c1")["estado"] == "completado"
    mensaje(base, "psid-1", "ACADEMIA")
    procesar.procesar_mensajes(base, falso.graph(), AHORA + MINUTO)
    assert info_mandada(falso) == []


# ---------------------------------------------------------------- 7. descanso de noche


UTAH = AHORA.replace(hour=9)  # 02:00 en Utah (MST, UTC-7)


def test_fin_del_descanso_de_la_pagina(base):
    assert ritmo.fin_descanso(base, AHORA) is None  # 11:00 en Utah
    fin = ritmo.fin_descanso(base, UTAH + timedelta(hours=1))
    assert fin is not None and fin.astimezone(UTC) == AHORA.replace(hour=13)
    config.guardar(base, "descanso", "")
    assert ritmo.fin_descanso(base, UTAH) is None


def test_en_el_descanso_no_sale_nada_y_a_las_6_sigue(base, falso):
    meter_comentario(base, "c1", "Ana")
    mensaje(base, "psid-tel", "mi número es 801 555 1234", cuando=UTAH)
    t = trabajador.Trabajador(base, graph_factory=falso.graph, rng=rng())
    t.vuelta(UTAH + timedelta(minutes=30))
    assert falso.llamadas == []
    assert fila(base, "c1")["estado"] == "pendiente"
    assert base.execute("SELECT confirmacion FROM leads").fetchone()[0] == "pendiente"  # el lead sí se registra
    t.vuelta(AHORA.replace(hour=13))  # 06:00
    assert fila(base, "c1")["estado"] == "completado"
    assert falso.de("mensaje")  # la confirmación del número sale al acabar


@pytest.mark.parametrize("valor", ["25:00-06:00", "02:00", "02:00-02:00"])
def test_descanso_no_valido(valor):
    with pytest.raises(config.ErrorConfig):
        config.validar("descanso", valor)


# ---------------------------------------------------------------- panel


@pytest.fixture
def panel(base):
    from fastapi.testclient import TestClient

    from panel import app as panel_app

    config.guardar_secretos({"PANEL_CONTRASENA": "segura123"})
    c = TestClient(panel_app.crear_app(), base_url="http://127.0.0.1")
    c.post("/entrar", data={"contrasena": "segura123"})
    return c


def test_config_por_defecto_trae_el_descanso_de_noche():
    assert config.DEFAULTS["descanso"] == "02:00-06:00" and config.DEFAULTS["palabras_clave"] == ["ACADEMIA"]


def test_ajustes_guarda_palabras_clave_y_descanso(panel, base):
    r = panel.post("/ajustes", data={"tope_diario_dm": "1000", "tope_diario_desborde": "1000",
                                     "palabras_clave": "Salvaje\ncurso gratis", "descanso_desde": "01:00",
                                     "descanso_hasta": "05:30"})
    assert r.status_code == 200
    assert config.leer(base, "palabras_clave") == ["Salvaje", "curso gratis"]
    assert config.leer(base, "descanso") == "01:00-05:30"
    pagina = panel.get("/ajustes").text
    assert 'name="palabras_clave"' in pagina and "curso gratis" in pagina and 'name="descanso_desde"' in pagina


def test_ajustes_rechaza_sin_palabra_clave(panel, base):
    r = panel.post("/ajustes", data={"tope_diario_dm": "1000", "tope_diario_desborde": "1000", "palabras_clave": ""})
    assert r.status_code == 400 and config.leer(base, "palabras_clave") == ["ACADEMIA"]


def test_ajustes_sin_descanso_deja_la_pagina_sin_descanso(panel, base):
    panel.post("/ajustes", data={"tope_diario_dm": "1000", "tope_diario_desborde": "1000", "palabras_clave": "ACADEMIA",
                                 "descanso_desde": "", "descanso_hasta": ""})
    assert config.leer(base, "descanso") == ""


def test_textos_ensena_la_respuesta_de_error(panel):
    assert "respuesta_error" in panel.get("/textos").text


def test_inicio_ensena_descansando_en_el_descanso_de_la_pagina(panel, base, monkeypatch):
    from graph_falso import TOKEN

    from panel import app as panel_app

    monkeypatch.setattr(alertas, "correo_configurado", lambda: True)  # todo lo obligatorio listo
    config.guardar_secretos({"META_PAGE_ID": PAGINA, "META_PAGE_TOKEN": TOKEN})
    monkeypatch.setattr(panel_app, "ahora", lambda: UTAH + timedelta(hours=1))
    with base:
        base.execute("UPDATE estado_bot SET ultimo_latido = ? WHERE id = 1", (iso(UTAH + timedelta(hours=1)),))
    assert "Descansando" in panel.get("/").text
    monkeypatch.setattr(panel_app, "ahora", lambda: AHORA)
    with base:
        base.execute("UPDATE estado_bot SET ultimo_latido = ? WHERE id = 1", (iso(AHORA),))
    assert "Descansando" not in panel.get("/").text


def test_registro_conoce_el_estado_completado_error(panel, base):
    meter_comentario(base, "c1", "Ana", estado="completado_error")
    assert panel.get("/registro").status_code == 200

