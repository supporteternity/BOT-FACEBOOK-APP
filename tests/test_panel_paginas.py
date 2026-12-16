"""Fase 3: páginas del panel (CONTRATOS.md §7) por rol, Conexión, Registro («Reintentar»), Publicaciones, Inicio,
Ajustes, Administración y las páginas públicas. El núcleo (graph, procesar) se simula con monkeypatch."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from bot import config, graph, procesar
from bot.ritmo import iso
from conftest import PAGINA, meter_comentario
from panel.app import crear_app

CLAVE = "clave-panel"
TOKEN = "EAAGtokenSecretoDeLaPaginaABCDEFG7319"

PAGINAS_EQUIPO = ["/", "/registro", "/leads", "/publicaciones", "/textos"]
PAGINAS_ADMIN = ["/conexion", "/ajustes", "/correo", "/usuarios", "/admin", "/admin?ver=meta", "/admin?ver=salud",
                 "/admin?ver=errores", "/admin?ver=accesos"]


def nuevo_cliente():
    return TestClient(crear_app(), base_url="http://127.0.0.1")


def entrar(c, usuario="", clave=CLAVE):
    r = c.post("/entrar", data={"contrasena": clave, "usuario": usuario}, follow_redirects=False)
    assert r.status_code == 303, r.text
    return c


@pytest.fixture
def clientes(conn):
    """Un cliente con sesión por rol: dueño, soporte y equipo."""
    (config.carpeta_datos() / ".env").write_text(f"PANEL_CONTRASENA={CLAVE}\n", encoding="utf-8")
    dueno = entrar(nuevo_cliente())
    for nombre, rol in (("Sofía", "soporte"), ("Carla", "equipo")):
        r = dueno.post("/usuarios/nuevo", data={"nombre": nombre, "rol": rol, "clave": f"{rol}-clave-1"},
                       follow_redirects=False)
        assert r.status_code == 303
    return {"dueno": dueno, "soporte": entrar(nuevo_cliente(), "Sofía", "soporte-clave-1"),
            "equipo": entrar(nuevo_cliente(), "Carla", "equipo-clave-1")}


class GraphFalso:
    def __init__(self, yo=None, error=None, suscribir=None):
        self.yo, self.error, self.suscrito = yo, error, suscribir
        self.llamadas = []

    def comprobar_token(self):
        self.llamadas.append("comprobar_token")
        if self.error:
            raise self.error
        return self.yo

    def suscribir_pagina(self, campos=("feed", "messages")):
        self.llamadas.append(("suscribir_pagina", campos))
        if self.error:
            raise self.error
        return self.suscrito or {"success": True}


@pytest.fixture
def graph_falso(monkeypatch):
    falso = GraphFalso(yo={"id": PAGINA, "name": "Academia SALVAJE"})
    monkeypatch.setattr(graph, "desde_entorno", lambda transport=None: falso)
    return falso


# ---------------------------------------------------------------- roles


@pytest.mark.parametrize("rol", ["dueno", "soporte", "equipo"])
@pytest.mark.parametrize("ruta", PAGINAS_EQUIPO)
def test_paginas_del_equipo_para_todos(clientes, rol, ruta):
    r = clientes[rol].get(ruta, follow_redirects=False)
    assert r.status_code == 200
    assert "TikTok" not in r.text and "/estaticos/marca/salvaje-nombre.png" in r.text


@pytest.mark.parametrize("rol", ["dueno", "soporte"])
@pytest.mark.parametrize("ruta", PAGINAS_ADMIN)
def test_paginas_de_dueno_y_soporte(clientes, rol, ruta):
    r = clientes[rol].get(ruta, follow_redirects=False)
    assert r.status_code == 200 and "TikTok" not in r.text


@pytest.mark.parametrize("ruta", PAGINAS_ADMIN)
def test_equipo_no_entra_en_lo_demas(clientes, ruta):
    assert clientes["equipo"].get(ruta, follow_redirects=False).status_code == 403


@pytest.mark.parametrize("ruta", ["/conexion", "/conexion/comprobar", "/conexion/suscribir", "/apagar", "/encender",
                                  "/ajustes", "/correo"])
def test_equipo_no_puede_tocar_la_conexion_ni_apagar(clientes, conn, graph_falso, ruta):
    assert clientes["equipo"].post(ruta, follow_redirects=False).status_code == 403
    assert graph_falso.llamadas == []


@pytest.mark.parametrize("ruta", PAGINAS_EQUIPO + PAGINAS_ADMIN)
def test_sin_sesion_redirige_a_entrar(clientes, ruta):
    r = nuevo_cliente().get(ruta, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/entrar"


def test_menu_del_equipo(clientes):
    html = clientes["equipo"].get("/").text
    for enlace in ('href="/"', 'href="/registro"', 'href="/leads"', 'href="/publicaciones"', 'href="/textos"'):
        assert enlace in html
    for enlace in ('href="/conexion"', 'href="/ajustes"', 'href="/correo"', 'href="/admin"', 'href="/usuarios"',
                   'action="/apagar"'):
        assert enlace not in html, enlace
    assert 'action="/pausar"' in html


def test_equipo_pausa_y_reanuda(clientes, conn):
    assert clientes["equipo"].post("/pausar", follow_redirects=False).status_code == 303
    assert config.leer(conn, "orden_pausa") is True
    with conn:
        conn.execute("UPDATE estado_bot SET modo = 'parado_revision'")
    assert clientes["equipo"].post("/reanudar", follow_redirects=False).status_code == 303
    assert config.leer(conn, "orden_pausa") is False
    assert conn.execute("SELECT modo FROM estado_bot").fetchone()[0] == "activo"


# ---------------------------------------------------------------- Inicio


def test_inicio_estado_cola_dms_y_fallidos_de_hoy(clientes, conn):
    ahora = datetime.now(UTC)
    config.guardar(conn, "tope_diario_dm", 40)
    meter_comentario(conn, "p1", "ana")
    meter_comentario(conn, "r1", "bea", estado="reintentar")
    meter_comentario(conn, "d1", "cris", estado="dm_enviado")
    meter_comentario(conn, "f1", "dani", estado="fallido")
    with conn:
        conn.execute("UPDATE comentarios SET actualizado_en = ? WHERE id = 'f1'", (iso(ahora),))
        conn.execute("INSERT INTO acciones (tipo, resultado, hecho_en) VALUES ('dm', 'ok', ?)", (iso(ahora),))
        conn.execute("INSERT INTO avisos_meta (recibido_en, campo, resumen, firma_ok) VALUES (?, 'feed', 'x', 1)",
                     (iso(ahora - timedelta(minutes=3)),))
    html = clientes["dueno"].get("/").text
    assert '>1</strong> de 40 mensajes privados en las últimas 24 h' in html
    assert 'data-cifra="enviados">1<' in html
    assert 'data-cifra="fallidos_hoy">1<' in html and 'href="/registro?estado=fallido"' in html
    assert 'data-cifra="pendiente">1<' in html and 'data-cifra="reintentar">1<' in html
    assert 'data-cifra="dm_enviado">1<' in html
    assert "Último aviso de Meta" in html and "un comentario" in html and "Hace 3 min" in html
    assert "Todavía sin comprobar" in html


@pytest.mark.parametrize("modo,texto,que_hacer", [
    ("activo", "Trabajando", None),
    ("pausado", "En pausa", "Reanudar"),
    ("parado_revision", "Necesita a una persona", "Lee el correo de alertas"),
    ("token_invalido", "Hay que reconectar la Página", "vuelva a conectar la Página"),
    ("limite_meta", "En espera por Meta", None),
])
def test_inicio_explica_cada_estado(clientes, conn, monkeypatch, modo, texto, que_hacer):
    """Determinista: reloj del panel fijo, latido en ese mismo instante y todo lo obligatorio configurado (si no,
    «activo» diría «Le falta algo para trabajar»), sin depender de la hora real ni de lo que dejen otros tests."""
    import panel.app as panel_app
    from bot import alertas

    momento = datetime(2026, 11, 30, 18, 0, tzinfo=UTC)
    monkeypatch.setattr(panel_app, "ahora", lambda: momento)
    monkeypatch.setattr(alertas, "correo_configurado", lambda: True)
    config.guardar(conn, "landing", "https://academia.com")
    config.guardar(conn, "apagado", False)
    config.guardar(conn, "orden_pausa", modo == "pausado")
    config.guardar_secretos({"META_PAGE_ID": PAGINA, "META_PAGE_TOKEN": TOKEN})
    with conn:
        for tipo in ("dm", "respuesta", "respuesta_alt", "respuesta_error"):
            conn.execute("INSERT INTO textos (tipo, contenido, activo) VALUES (?, 'Hola {nombre} {landing}', 1)", (tipo,))
        conn.execute("UPDATE estado_bot SET modo = ?, ultimo_latido = ?, frenado_hasta = ?, mensaje = NULL",
                     (modo, iso(momento), iso(momento + timedelta(hours=1))))
    html = clientes["dueno"].get("/").text
    assert texto in html
    if que_hacer:
        assert que_hacer in html


def test_inicio_paso_quitar_modo_de_prueba(clientes, conn):
    config.guardar(conn, "landing", "")
    html = clientes["dueno"].get("/").text
    assert "Quitar el modo de prueba" in html and "cuando las pruebas salgan bien" in html
    assert "de 7 pasos necesarios hechos" in html  # sigue siendo opcional: no cuenta como necesario
    # el equipo ve los pasos, pero sin botones a páginas que no puede abrir
    html = clientes["equipo"].get("/").text
    assert "Conecta la Página de Facebook" in html and 'href="/conexion"' not in html


def test_inicio_token_comprobado(clientes, conn, graph_falso):
    config.guardar_secretos({"META_PAGE_ID": PAGINA, "META_PAGE_TOKEN": TOKEN})
    clientes["dueno"].post("/conexion/comprobar")
    html = clientes["dueno"].get("/").text
    assert "Funciona (comprobado hace" in html
    with conn:  # después el bot dice que el token no vale
        conn.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('meta_token', 'code=190', ?)",
                     (iso(datetime.now(UTC)),))
    assert "No funciona" in clientes["dueno"].get("/").text


# ---------------------------------------------------------------- Conexión


def test_conexion_nunca_ensena_el_token_entero(clientes, conn, graph_falso):
    r = clientes["dueno"].post("/conexion", data={"page_id": PAGINA, "page_token": TOKEN,
                                                  "app_secret": "secretoDeLaApp0123456789"})
    assert r.status_code == 200 and TOKEN not in r.text and "secretoDeLaApp" not in r.text
    s = config.cargar_secretos()
    assert s.get("META_PAGE_TOKEN") == TOKEN and s.get("META_PAGE_ID") == PAGINA
    assert s.get("META_APP_SECRET") == "secretoDeLaApp0123456789"
    assert len(s.get("META_VERIFY_TOKEN") or "") >= 20  # se crea uno al azar si no había
    for rol in ("dueno", "soporte"):
        html = clientes[rol].get("/conexion").text
        assert TOKEN not in html and TOKEN[:-4] not in html and "…7319" in html
        assert "secretoDeLaApp" not in html and "…6789" in html
        assert s.get("META_VERIFY_TOKEN") in html  # el verify token sí: hay que copiarlo en Meta
    # ni en la auditoría
    todo = json.dumps([dict(f) for f in conn.execute("SELECT * FROM auditoria")], ensure_ascii=False)
    assert TOKEN not in todo and "secretoDeLaApp" not in todo and "Guardar la conexión con la Página" in todo
    # ni en los eventos
    todo = json.dumps([dict(f) for f in conn.execute("SELECT * FROM eventos")], ensure_ascii=False)
    assert TOKEN not in todo


def test_conexion_campos_vacios_no_borran_lo_guardado(clientes, graph_falso):
    config.guardar_secretos({"META_PAGE_ID": PAGINA, "META_PAGE_TOKEN": TOKEN, "META_APP_SECRET": "a" * 32,
                             "META_VERIFY_TOKEN": "verificar-1234"})
    r = clientes["dueno"].post("/conexion", data={"page_id": PAGINA, "page_token": "", "app_secret": ""})
    assert r.status_code == 200 and "nada nuevo" in r.text
    s = config.cargar_secretos()
    assert s.get("META_PAGE_TOKEN") == TOKEN and s.get("META_APP_SECRET") == "a" * 32
    assert s.get("META_VERIFY_TOKEN") == "verificar-1234"


@pytest.mark.parametrize("datos,error", [({"page_id": "abc123"}, "solo números"),
                                         ({"verify_token": "con espacios no"}, "verify token")])
def test_conexion_valida_lo_escrito(clientes, datos, error):
    r = clientes["dueno"].post("/conexion", data=datos)
    assert r.status_code == 400 and error in r.text
    assert not config.cargar_secretos().get("META_PAGE_ID")


def test_callback_y_verify_token_para_copiar(clientes):
    config.guardar_secretos({"PANEL_DOMINIO": "panel.salvaje-ejemplo.com", "META_VERIFY_TOKEN": "verifica-esto-99"})
    html = clientes["dueno"].get("/conexion").text
    assert "https://panel.salvaje-ejemplo.com/webhook" in html and "verifica-esto-99" in html


def test_comprobar_token_con_exito(clientes, conn, graph_falso):
    config.guardar_secretos({"META_PAGE_ID": PAGINA, "META_PAGE_TOKEN": TOKEN})
    r = clientes["soporte"].post("/conexion/comprobar")
    assert r.status_code == 200 and "Token correcto" in r.text and "Academia SALVAJE" in r.text
    assert graph_falso.llamadas == ["comprobar_token"]
    assert conn.execute("SELECT detalle FROM eventos WHERE tipo = 'token_ok'").fetchone()[0].startswith("Token correcto")


def ErrorDeMeta():  # noqa: N802 — un GraphError de verdad del núcleo (code 190 = token inválido)
    return graph.GraphError("Error validating access token", 400, 190, 460)


@pytest.fixture
def meta_falsa(monkeypatch):
    """El cliente Graph de verdad (bot/graph.py) hablando con el Graph falso de los tests (httpx.MockTransport)."""
    import httpx

    from graph_falso import GraphFalso as Meta

    meta = Meta()
    real = graph.desde_entorno
    monkeypatch.setattr(graph, "desde_entorno",
                        lambda transport=None: real(transport=httpx.MockTransport(meta.manejar)))
    return meta


def test_comprobar_token_con_el_graph_de_verdad(clientes, conn, meta_falsa):
    from graph_falso import error

    config.guardar_secretos({"META_PAGE_ID": PAGINA, "META_PAGE_TOKEN": TOKEN})
    meta_falsa.poner("me", (200, {"id": PAGINA, "name": "Academia SALVAJE"}))
    r = clientes["dueno"].post("/conexion/comprobar")
    assert r.status_code == 200 and "Academia SALVAJE" in r.text
    llamada = meta_falsa.de("me")[0]
    assert llamada["cabeceras"]["authorization"] == f"Bearer {TOKEN}" and TOKEN not in llamada["url"]
    meta_falsa.poner("me", error(190, 460, status=400, mensaje="Error validating access token"))
    r = clientes["dueno"].post("/conexion/comprobar")
    assert r.status_code == 400 and "code=190" in r.text and "el token no vale o caducó" in r.text
    assert TOKEN not in r.text
    meta_falsa.poner("suscribir", (200, {"success": True}))
    r = clientes["dueno"].post("/conexion/suscribir")
    assert r.status_code == 200 and "Página suscrita" in r.text
    assert meta_falsa.de("suscribir")[0]["metodo"] == "POST"


def test_comprobar_token_con_error_ensena_el_detalle(clientes, conn, graph_falso):
    config.guardar_secretos({"META_PAGE_ID": PAGINA, "META_PAGE_TOKEN": TOKEN})
    graph_falso.error = ErrorDeMeta()
    r = clientes["dueno"].post("/conexion/comprobar")
    assert r.status_code == 400
    assert "status=400 code=190 subcode=460" in r.text and "el token no vale o caducó" in r.text
    assert conn.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'token_error'").fetchone()[0] == 1


def test_comprobar_token_sin_red(clientes, graph_falso):
    config.guardar_secretos({"META_PAGE_ID": PAGINA, "META_PAGE_TOKEN": TOKEN})
    graph_falso.error = graph.ErrorRed("timeout")
    r = clientes["dueno"].post("/conexion/comprobar")
    assert r.status_code == 400 and "No se pudo hablar con Meta" in r.text


def test_comprobar_token_sin_datos_de_la_pagina(clientes):
    r = clientes["dueno"].post("/conexion/comprobar")  # graph de verdad: faltan los secretos
    assert r.status_code == 400 and "Faltan datos de la Página" in r.text


def test_token_de_otra_pagina_no_vale(clientes, graph_falso):
    config.guardar_secretos({"META_PAGE_ID": PAGINA, "META_PAGE_TOKEN": TOKEN})
    graph_falso.yo = {"id": "999", "name": "Mi usuario"}
    r = clientes["dueno"].post("/conexion/comprobar")
    assert r.status_code == 400 and "no de la Página" in r.text


def test_guardar_token_bueno_con_el_bot_en_token_invalido_lo_reanuda(clientes, conn, graph_falso):
    config.guardar_secretos({"META_PAGE_ID": PAGINA, "META_PAGE_TOKEN": "viejo-token-caducado-1"})
    with conn:
        conn.execute("UPDATE estado_bot SET modo = 'token_invalido'")
    assert "Meta dice que el token no vale" in clientes["dueno"].get("/conexion").text
    r = clientes["dueno"].post("/conexion", data={"page_token": TOKEN})
    assert r.status_code == 200 and "ya sigue trabajando" in r.text
    assert conn.execute("SELECT modo FROM estado_bot").fetchone()[0] == "activo"
    assert conn.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'reanudar'").fetchone()[0] == 1


def test_guardar_token_malo_no_reanuda(clientes, conn, graph_falso):
    config.guardar_secretos({"META_PAGE_ID": PAGINA})
    graph_falso.error = ErrorDeMeta()
    with conn:
        conn.execute("UPDATE estado_bot SET modo = 'token_invalido'")
    r = clientes["dueno"].post("/conexion", data={"page_token": TOKEN})
    assert r.status_code == 400 and "el token no funciona" in r.text
    assert conn.execute("SELECT modo FROM estado_bot").fetchone()[0] == "token_invalido"
    assert config.cargar_secretos().get("META_PAGE_TOKEN") == TOKEN  # guardado igualmente (se puede reintentar)


def test_guardar_token_no_saca_de_parado_revision(clientes, conn, graph_falso):
    """CONTRATOS §5: «Guardar token» solo saca de token_invalido; parado_revision (permisos) lo quita «Reanudar»."""
    config.guardar_secretos({"META_PAGE_ID": PAGINA})
    with conn:
        conn.execute("UPDATE estado_bot SET modo = 'parado_revision'")
    clientes["dueno"].post("/conexion", data={"page_token": TOKEN})
    assert conn.execute("SELECT modo FROM estado_bot").fetchone()[0] == "parado_revision"


def test_suscribir_la_pagina(clientes, conn, graph_falso):
    config.guardar_secretos({"META_PAGE_ID": PAGINA, "META_PAGE_TOKEN": TOKEN})
    r = clientes["dueno"].post("/conexion/suscribir")
    assert r.status_code == 200 and "Página suscrita" in r.text
    assert graph_falso.llamadas == [("suscribir_pagina", ("feed", "messages"))]
    graph_falso.suscrito = {"success": False}
    r = clientes["dueno"].post("/conexion/suscribir")
    assert r.status_code == 400 and "no confirmó" in r.text
    graph_falso.error = ErrorDeMeta()
    r = clientes["dueno"].post("/conexion/suscribir")
    assert r.status_code == 400 and "code=190" in r.text
    acciones = [f[0] for f in conn.execute("SELECT accion FROM auditoria WHERE ruta = '/conexion/suscribir'")]
    assert acciones == ["Suscribir la Página al webhook"] * 3


def test_conexion_ultimos_20_avisos(clientes, conn):
    with conn:
        for i in reversed(range(25)):  # como el webhook: el más viejo primero
            conn.execute("INSERT INTO avisos_meta (recibido_en, campo, resumen, firma_ok) VALUES (?, 'feed', ?, ?)",
                         (iso(datetime.now(UTC) - timedelta(minutes=i)), f"aviso-numero-{i:02d}", i % 2))
    html = clientes["dueno"].get("/conexion").text
    assert "aviso-numero-00" in html and "aviso-numero-19" in html and "aviso-numero-20" not in html
    assert "tono-rojo\">Mal" in html and "tono-verde\">Bien" in html


# ---------------------------------------------------------------- Registro


def test_reintentar_llama_a_procesar_reintentar_solo_en_fallido(clientes, conn, monkeypatch):
    llamadas = []

    def reintentar(c, comment_id, ahora):
        llamadas.append(comment_id)
        return True

    monkeypatch.setattr(procesar, "reintentar", reintentar, raising=False)
    meter_comentario(conn, "f1", "luis", estado="fallido")
    meter_comentario(conn, "ok1", "ana", estado="completado")
    html = clientes["equipo"].get("/registro").text
    assert html.count('action="/registro/') == 1 and 'action="/registro/f1/reintentar"' in html
    r = clientes["equipo"].post("/registro/f1/reintentar", follow_redirects=False)
    assert r.status_code == 303 and "hecho=reintentar" in r.headers["location"]
    assert llamadas == ["f1"]
    r = clientes["equipo"].post("/registro/ok1/reintentar", follow_redirects=False)
    assert "fallo=no-fallido" in r.headers["location"] and llamadas == ["f1"]
    assert clientes["equipo"].post("/registro/no-existe/reintentar").status_code == 404
    fila = conn.execute("SELECT * FROM auditoria WHERE accion = 'Reintentar un comentario fallido'").fetchone()
    assert fila["objeto"] == "f1" and fila["usuario"] == "Carla"



def test_reintentar_suelta_un_lote_sospechoso_desde_el_registro(clientes, conn):
    """§44.5 a: un comentario en cuarentena (`saltado/lote_sospechoso`) tiene «Reintentar» y vuelve a la cola."""
    meter_comentario(conn, "s1", "luis", estado="saltado")
    meter_comentario(conn, "s2", "ana", estado="saltado")
    with conn:
        conn.execute("UPDATE comentarios SET motivo = 'lote_sospechoso' WHERE id = 's1'")
        conn.execute("UPDATE comentarios SET motivo = 'anterior' WHERE id = 's2'")
    html = clientes["dueno"].get("/registro").text
    assert 'action="/registro/s1/reintentar"' in html and 'action="/registro/s2/reintentar"' not in html
    assert "otra publicación" in html  # el motivo, legible
    r = clientes["dueno"].post("/registro/s1/reintentar", follow_redirects=False)
    assert r.status_code == 303 and "hecho=reintentar" in r.headers["location"]
    assert conn.execute("SELECT estado FROM comentarios WHERE id = 's1'").fetchone()[0] == "pendiente"
    r = clientes["dueno"].post("/registro/s2/reintentar", follow_redirects=False)
    assert "fallo=no-fallido" in r.headers["location"]
    assert conn.execute("SELECT estado FROM comentarios WHERE id = 's2'").fetchone()[0] == "saltado"

def test_reintentar_que_no_se_puede(clientes, conn, monkeypatch):
    monkeypatch.setattr(procesar, "reintentar", lambda c, i, a: False, raising=False)
    meter_comentario(conn, "f1", "luis", estado="fallido")
    r = clientes["dueno"].post("/registro/f1/reintentar")
    assert r.status_code == 200 and "ya no se puede reintentar" in r.text


def test_reintentar_de_verdad_con_el_nucleo(clientes, conn):
    """Con procesar.reintentar del núcleo: sin DM previo vuelve a «pendiente»; con DM, solo la pública."""
    meter_comentario(conn, "f1", "luis", estado="fallido")
    meter_comentario(conn, "f2", "marta", estado="fallido", post=f"{PAGINA}_2")
    with conn:
        conn.execute("UPDATE comentarios SET dm_en = ? WHERE id = 'f2'", (iso(datetime.now(UTC)),))
    assert "Reintentar la respuesta pública" in clientes["dueno"].get("/registro?estado=fallido").text
    clientes["dueno"].post("/registro/f1/reintentar")
    clientes["dueno"].post("/registro/f2/reintentar")
    estados = dict(conn.execute("SELECT id, estado FROM comentarios WHERE id IN ('f1', 'f2')").fetchall())
    assert estados == {"f1": "pendiente", "f2": "dm_enviado"}


def test_registro_filtros_con_todos_los_estados_en_espanol(clientes, conn):
    html = clientes["dueno"].get("/registro").text
    for nombre in ("En cola", "Error: se reintentará", "Mensaje enviado: falta responder en público", "Hecho",
                   "Hecho: no se le pudo escribir, se le contestó en público", "Saltado",
                   "Modo de prueba: no se envió", "Fallido: revisar"):
        assert nombre in html, nombre
    for estado in ("pendiente", "reintentar", "dm_enviado", "completado", "completado_alt", "saltado", "simulado",
                   "fallido"):
        assert f'href="/registro?estado={estado}"' in html


def test_registro_busqueda_y_motivos(clientes, conn):
    meter_comentario(conn, "c1", "Ana López", texto="quiero info del 100%")
    meter_comentario(conn, "c2", "Luis", texto="precio", estado="saltado")
    with conn:
        conn.execute("UPDATE comentarios SET motivo = 'ya_atendido' WHERE id = 'c2'")
    html = clientes["equipo"].get("/registro?buscar=lópez").text
    assert "Ana López" in html and ">Luis<" not in html
    html = clientes["equipo"].get("/registro?buscar=100%25").text  # el % se busca como texto
    assert "Ana López" in html and ">Luis<" not in html
    html = clientes["equipo"].get("/registro?estado=saltado").text
    assert "Ya recibió el mensaje por esta publicación" in html
    assert "Ningún comentario coincide" in clientes["equipo"].get("/registro?buscar=nadie-asi").text
    csv = clientes["equipo"].get("/registro.csv?buscar=Ana").text
    assert "Ana López" in csv and "Luis" not in csv


# ---------------------------------------------------------------- Publicaciones


def test_publicaciones_cuentas_e_interruptor(clientes, conn):
    meter_comentario(conn, "a", "ana", estado="completado")
    meter_comentario(conn, "b", "bea", estado="completado_alt")
    meter_comentario(conn, "c", "cris", estado="fallido")
    meter_comentario(conn, "d", "dani", estado="pendiente")
    with conn:
        conn.execute("UPDATE publicaciones SET enlace = 'https://www.facebook.com/reel/42', tipo = 'reel'")
    html = clientes["equipo"].get("/publicaciones").text
    assert "<strong>4</strong>" in html and "1 hecho" in html and "1 sin privado" in html and "1 fallido" in html
    assert "1 en curso" in html and "https://www.facebook.com/reel/42" in html and "Reel …" in html
    r = clientes["equipo"].post(f"/publicaciones/{PAGINA}_1/activa", data={"activa": "0"}, follow_redirects=False)
    assert r.status_code == 303
    assert conn.execute("SELECT activa FROM publicaciones").fetchone()[0] == 0
    assert "El bot no la atiende" in clientes["equipo"].get("/publicaciones").text
    clientes["equipo"].post(f"/publicaciones/{PAGINA}_1/activa", data={"activa": "1"})
    assert conn.execute("SELECT activa FROM publicaciones").fetchone()[0] == 1
    assert clientes["equipo"].post("/publicaciones/no-existe/activa", data={"activa": "0"}).status_code == 404
    fila = conn.execute("SELECT * FROM auditoria WHERE accion = 'Activar o desactivar una publicación' "
                        "ORDER BY id LIMIT 1").fetchone()
    assert fila["objeto"] == f"{PAGINA}_1" and '"activa": "0"' in fila["datos"]


# ---------------------------------------------------------------- Ajustes


def test_ajustes_utm_landing_y_acortadores(clientes, conn):
    r = clientes["dueno"].post("/ajustes", data={"landing": "https://bit.ly/abc", "utm_campaign": "navidad-2026",
                                                 "utm_source": "facebook"})
    assert r.status_code == 200 and "acortador" in r.text
    assert config.leer(conn, "utm")["utm_campaign"] == "navidad-2026"
    assert "utm_campaign=navidad-2026" in r.text
    r = clientes["dueno"].post("/ajustes", data={"landing": "academia.com"})
    assert r.status_code == 400 and "completo" in r.text
    r = clientes["dueno"].post("/ajustes", data={"landing": "https://academia.com", "utm_campaign": "con espacio"})
    assert r.status_code == 400 and config.leer(conn, "utm")["utm_campaign"] == "navidad-2026"


def test_ajustes_tiene_todo_lo_del_contrato(clientes):
    html = clientes["dueno"].get("/ajustes").text
    for campo in ("landing", "utm_campaign", "palabras_ofensivas", "cuentas_equipo", "me_gusta",
                  "responder_respuestas", "tope_diario_dm", "modo_prueba", "usuarios_prueba"):
        assert f'name="{campo}"' in html, campo


# ---------------------------------------------------------------- Administración


def test_avisos_de_meta_en_administracion(clientes, conn):
    ahora = iso(datetime.now(UTC))
    with conn:
        for tipo in ("meta_permisos", "meta_token", "meta_limite", "meta_caida", "meta_algo_nuevo", "error"):
            conn.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES (?, ?, ?)", (tipo, f"det-{tipo}", ahora))
    html = clientes["dueno"].get("/admin?ver=meta").text
    for tipo in ("meta_permisos", "meta_token", "meta_limite", "meta_caida", "meta_algo_nuevo"):
        assert f"det-{tipo}" in html, tipo
    assert "det-error" not in html
    assert "Meta no responde" in html and "Ver captura" not in html and "TikTok" not in html


# ---------------------------------------------------------------- páginas públicas


def test_paginas_legales_con_la_marca_y_los_datos_de_contacto(conn):
    config.guardar_secretos({"NOMBRE_LEGAL": "Academia Salvaje LLC", "CONTACTO_EMAIL": "privacidad@salvaje-ejemplo.com"})
    c = nuevo_cliente()
    for ruta in ("/privacidad", "/terminos", "/borrado-datos"):
        html = c.get(ruta).text
        assert "/estaticos/marca/salvaje-nombre.png" in html and "· SALVAJE</title>" in html
        assert "Academia Salvaje LLC" in html and "privacidad@salvaje-ejemplo.com" in html
        assert "TikTok" not in html and "agencia" not in html.lower()
        assert 'href="/privacidad"' in html and 'href="/borrado-datos"' in html
    html = c.get("/privacidad").text
    for dato in ("nombre de Facebook", "identificador", "texto del comentario", "mensajes", "teléfono", "180 días"):
        assert dato in html, dato
    html = c.get("/borrado-datos").text
    assert "Borrar mis datos" in html and "30 días" in html


def test_paginas_legales_sin_correo_de_contacto(conn):
    html = nuevo_cliente().get("/borrado-datos").text
    assert "Messenger" in html and "mailto:" not in html and "SALVAJE" in html


def test_salud_sin_datos_personales(conn):
    meter_comentario(conn, "c1", "Ana López", texto="quiero info", user_id="24512345678901234")
    with conn:
        conn.execute("UPDATE estado_bot SET modo = 'limite_meta', ultimo_latido = '2026-11-30T10:00:00+00:00', "
                     "mensaje = 'Ana López: límite'")
        conn.execute("INSERT INTO avisos_meta (recibido_en, campo, resumen, firma_ok) VALUES "
                     "('2026-11-30T09:00:00+00:00', 'feed', 'Ana López comentó', 1), "
                     "('2026-11-30T09:30:00+00:00', 'feed', 'firma mala', 0)")
    r = nuevo_cliente().get("/salud")
    assert r.status_code == 200
    assert r.json() == {"ok": True, "modo": "limite_meta", "ultimo_latido": "2026-11-30T10:00:00+00:00",
                        "ultimo_aviso": "2026-11-30T09:00:00+00:00"}
    assert "Ana" not in r.text and "2451234" not in r.text and "info" not in r.text
    config.guardar(conn, "apagado", True)
    assert nuevo_cliente().get("/salud").json()["modo"] == "apagado"


def test_hoy_y_tope_cuentan_igual_en_el_cambio_de_dia_de_utah(clientes, conn, monkeypatch):
    """Coordinador: «Hoy» (tarjeta) y la barra del tope salían de consultas distintas. Ahora:
    - «Hoy» = desde la medianoche de Utah, para mensajes, en público, números y fallidos;
    - la barra = la misma cuenta que usa el bot para el tope (ritmo.dm_24h: últimas 24 h)."""
    from zoneinfo import ZoneInfo

    import panel.app as panel_app

    utah = ZoneInfo("America/Denver")
    momento = datetime(2026, 12, 1, 1, 0, tzinfo=utah)  # 01:00 en Utah
    ayer_noche = iso(datetime(2026, 11, 30, 23, 30, tzinfo=utah))
    hoy_temprano = iso(datetime(2026, 12, 1, 0, 30, tzinfo=utah))
    monkeypatch.setattr(panel_app, "ahora", lambda: momento.astimezone(UTC))
    meter_comentario(conn, "f-ayer", "ana", estado="fallido")
    meter_comentario(conn, "f-hoy", "bea", estado="fallido")
    with conn:
        for t in (ayer_noche, hoy_temprano):
            conn.execute("INSERT INTO acciones (tipo, resultado, hecho_en) VALUES ('dm', 'ok', ?)", (t,))
            conn.execute("INSERT INTO acciones (tipo, resultado, hecho_en) VALUES ('respuesta', 'ok', ?)", (t,))
            conn.execute("INSERT INTO leads (user_id, usuario, telefono, creado_en) VALUES ('x', 'x', '+18015550000', ?)",
                         (t,))
        conn.execute("INSERT INTO acciones (tipo, resultado, hecho_en) VALUES ('dm', 'simulado', ?)", (hoy_temprano,))
        conn.execute("UPDATE comentarios SET actualizado_en = ? WHERE id = 'f-ayer'", (ayer_noche,))
        conn.execute("UPDATE comentarios SET actualizado_en = ? WHERE id = 'f-hoy'", (hoy_temprano,))
    html = clientes["dueno"].get("/").text
    assert 'data-cifra="enviados">1<' in html       # solo el de las 00:30 es de hoy
    assert 'data-cifra="publicas">1<' in html
    assert 'data-cifra="leads_hoy">1<' in html
    assert 'data-cifra="fallidos_hoy">1<' in html
    assert 'data-cifra="dms_24h">2<' in html        # el tope cuenta las últimas 24 h, como el bot
    assert "1 mensaje simulado" in html             # el modo de prueba, aparte: no cuenta para el tope
    from bot import ritmo
    assert ritmo.dm_24h(conn, momento) == 2  # la misma cuenta que usa el bot


def test_con_pasos_obligatorios_pendientes_no_dice_trabajando(clientes, conn):
    with conn:
        conn.execute("UPDATE estado_bot SET modo = 'activo', ultimo_latido = ?", (iso(datetime.now(UTC)),))
    html = clientes["dueno"].get("/").text  # falta conectar la Página y el correo
    assert "Le falta algo para trabajar" in html and "Trabajando" not in html
    assert "Falta configurar" in clientes["dueno"].get("/textos").text  # también la píldora de la cabecera


def test_registro_marcas_internas_con_texto_amable(clientes, conn):
    for i, marca in enumerate(("dm_incierto", "pendiente_alt", "publica_incierta", "alt_incierta")):
        meter_comentario(conn, f"m{i}", f"persona{i}", estado="reintentar", post=f"{PAGINA}_{i}")
        with conn:
            conn.execute("UPDATE comentarios SET motivo = ? WHERE id = ?", (marca, f"m{i}"))
    html = clientes["equipo"].get("/registro").text
    for texto in ("No sabemos si el mensaje privado llegó", "falta publicar la respuesta alternativa",
                  "La respuesta pública quedó sin confirmar", "La respuesta alternativa quedó sin confirmar"):
        assert texto in html, texto
    assert ">dm_incierto<" not in html


def test_leads_ensenan_la_confirmacion(clientes, conn):
    with conn:
        for i, estado in enumerate(("pendiente", "enviada", "fuera_de_plazo", "error", None)):
            conn.execute("INSERT INTO leads (user_id, usuario, telefono, creado_en, confirmacion, confirmacion_en) "
                         "VALUES (?, ?, '+18015551234', ?, ?, ?)",
                         (f"u{i}", f"persona{i}", iso(datetime.now(UTC)), estado,
                          iso(datetime.now(UTC)) if estado == "enviada" else None))
    html = clientes["equipo"].get("/leads").text
    for texto in ("Confirmación pendiente", "Confirmación enviada", "pasaron las 24 h de Messenger",
                  "No se le pudo confirmar"):
        assert texto in html, texto


def test_administracion_nombra_los_eventos_nuevos_del_nucleo(clientes, conn):
    ahora = iso(datetime.now(UTC))
    with conn:
        for tipo in ("sin_secretos", "confirmar_fuera_de_plazo", "reintentar", "pausa", "simulado", "meta_caida"):
            conn.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES (?, 'x', ?)", (tipo, ahora))
    html = clientes["dueno"].get("/admin").text
    for nombre in ("Faltan los datos de la Página", "Lead sin confirmar", "Reintento pedido desde el panel",
                   "En pausa", "Modo de prueba: lo habría hecho", "Meta no responde"):
        assert nombre in html, nombre


def test_limite_meta_ensena_el_escalon(clientes, conn):
    with conn:
        conn.execute("UPDATE estado_bot SET modo = 'limite_meta', nivel_ritmo = 3, ultimo_latido = ?, frenado_hasta = ?",
                     (iso(datetime.now(UTC)), iso(datetime.now(UTC) + timedelta(hours=20))))
    assert "tercera espera seguida" in clientes["dueno"].get("/").text


def test_modo_prueba_pide_el_id_de_facebook_y_el_registro_lo_ensena(clientes, conn):
    html = clientes["dueno"].get("/ajustes").text
    zona = html.split('id="usuarios-prueba"')[1].split("</p>")[0]
    assert "id de Facebook" in zona and "Registro" in zona and "Nombre Apellido" not in zona
    meter_comentario(conn, "c1", "Ana López", user_id="7712345678901234")
    html = clientes["equipo"].get("/registro").text
    assert 'id de Facebook: <code class="id-facebook">7712345678901234</code>' in html


def test_motivos_nuevos_con_texto_amable(clientes, conn):
    meter_comentario(conn, "b1", "ana", estado="saltado")
    meter_comentario(conn, "r1", "luis", estado="fallido", post=f"{PAGINA}_2")
    with conn:
        conn.execute("UPDATE comentarios SET motivo = 'comentario_borrado' WHERE id = 'b1'")
        conn.execute("UPDATE comentarios SET motivo = 'dm_rechazado' WHERE id = 'r1'")
    html = clientes["equipo"].get("/registro").text
    assert "El comentario se borró en Facebook" in html and "Meta rechazó el mensaje privado" in html
    assert ">comentario_borrado" not in html and ">dm_rechazado" not in html
