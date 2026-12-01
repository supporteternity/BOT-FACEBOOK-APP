"""(Copiado del bot de TikTok; PLAN-PANEL-ADMIN A4.) Cada instalación informa al servidor central de soporte. Aquí el servidor central es
un servidor HTTP local que apunta lo que recibe (contrato de la API v1 del plan)."""

import json
import threading
import uuid
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from bot import config
from bot.ritmo import iso
from conftest import AHORA, meter_comentario
from panel import auditoria, telemetria


class Central:
    """Servidor central falso: `respuesta` decide el código; `rechazados`, cuántos eventos dice no aceptar (en un 200);
    `recibido` guarda (ruta, cabeceras, cuerpo)."""

    def __init__(self):
        self.recibido, self.respuesta, self.rechazados = [], 200, 0
        central = self

        class Manejador(BaseHTTPRequestHandler):
            def do_POST(self):
                cuerpo = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                central.recibido.append((self.path, dict(self.headers), cuerpo))
                codigo = central.respuesta
                if self.path.endswith("/registro"):
                    datos = {"clave": "clave-secreta-de-la-instalacion"} if codigo == 200 else {"error": "código usado"}
                else:
                    eventos = cuerpo.get("eventos", [])
                    datos = {"recibidos": len(eventos) - central.rechazados, "repetidos": 0}
                    if central.rechazados:
                        datos["rechazados"] = central.rechazados
                salida = json.dumps(datos).encode()
                self.send_response(codigo)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(salida)))
                self.end_headers()
                self.wfile.write(salida)

            def log_message(self, *a):
                pass

        self.srv = HTTPServer(("127.0.0.1", 0), Manejador)
        self.url = f"http://127.0.0.1:{self.srv.server_port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def lotes(self):
        return [c for r, _, c in self.recibido if r == "/api/v1/eventos"]

    def eventos(self):
        return [e for lote in self.lotes() for e in lote["eventos"]]


@pytest.fixture
def central():
    c = Central()
    yield c
    c.srv.shutdown()
    c.srv.server_close()


@pytest.fixture
def conectada(conn, central):
    config.guardar_secretos({"SOPORTE_CLAVE": config.resumen_clave("soporte123")})
    telemetria.conectar(conn, central.url, "CODIGO-1", AHORA)
    central.recibido.clear()
    return central


def test_sin_conectar_no_se_envia_nada(conn, central):
    with conn:
        conn.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('error', 'x', ?)", (iso(AHORA),))
    assert telemetria.enviar_si_toca(conn, AHORA) is None
    assert central.recibido == []
    assert telemetria.estado(conn)["conectada"] is False


def test_conectar_da_de_alta_la_instalacion_y_guarda_la_clave_en_el_env(conn, central):
    config.guardar_secretos({"META_PAGE_ID": "111222333"})
    telemetria.conectar(conn, central.url, " CODIGO-1 ", AHORA)
    ruta, _, cuerpo = central.recibido[0]
    assert ruta == "/api/v1/registro" and cuerpo["codigo"] == "CODIGO-1"
    assert uuid.UUID(cuerpo["instalacion_id"]) and cuerpo["nombre"] == "Página 111222333" and cuerpo["version"]
    assert cuerpo["producto"] == "facebook"  # CONTRATOS §5: el central distingue las instalaciones de Facebook
    s = config.cargar_secretos()
    assert s.get("CENTRAL_URL") == central.url and s.get("CENTRAL_CLAVE") == "clave-secreta-de-la-instalacion"
    assert s.get("INSTALACION_ID") == cuerpo["instalacion_id"]
    assert "clave-secreta" not in json.dumps([dict(f) for f in conn.execute("SELECT * FROM config")])  # nunca en la base
    assert telemetria.estado(conn)["conectada"] is True


def test_un_codigo_malo_explica_el_motivo_y_no_guarda_nada(conn, central):
    central.respuesta = 409
    with pytest.raises(telemetria.ErrorCentral, match="código"):
        telemetria.conectar(conn, central.url, "USADO", AHORA)
    assert config.cargar_secretos().get("CENTRAL_CLAVE") is None


@pytest.mark.parametrize("url", ["http://soporte.ejemplo.com", "ftp://x", "https://", "soporte.com"])
def test_la_direccion_del_servidor_tiene_que_ser_https(conn, url):
    """Solo se acepta http:// para un servidor en este mismo ordenador (pruebas en local)."""
    with pytest.raises(telemetria.ErrorCentral, match="https"):
        telemetria.conectar(conn, url, "C", AHORA)


def test_envia_eventos_del_bot_y_del_panel_con_su_clave(conn, conectada):
    meter_comentario(conn, "c1", "ana")
    with conn:
        conn.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('meta_token', 'meta_token: code=190', ?)",
                     (iso(AHORA),))
    auditoria.registrar(conn, AHORA, usuario="Dueño", usuario_id=1, rol="dueno", accion_="Guardar Ajustes",
                        ruta="/ajustes", datos={"landing": "https://a.com", "resultado": "200"}, ip="127.0.0.1")
    r = telemetria.enviar_si_toca(conn, AHORA)
    assert r["ok"] is True
    _, cabeceras, lote = conectada.recibido[0]
    assert cabeceras["Authorization"] == "Bearer clave-secreta-de-la-instalacion"
    assert cabeceras["X-Instalacion"] == config.cargar_secretos().get("INSTALACION_ID")
    por_origen = {}
    for e in lote["eventos"]:
        por_origen.setdefault(e["origen"], []).append(e)
    bot = [e for e in por_origen["bot"] if e["tipo"] == "meta_token"][0]
    assert bot["nivel"] == "critico" and bot["detalle"].startswith("meta_token") and bot["id_local"] > 0
    panel = por_origen["panel"][-1]
    assert panel["tipo"] == "Guardar Ajustes" and panel["datos"]["usuario"] == "Dueño"
    assert por_origen["latido"][0]["datos"]["modo"] and "version" in por_origen["latido"][0]["datos"]
    # La segunda vez no repite nada (y el latido espera 5 minutos).
    assert telemetria.enviar_si_toca(conn, AHORA + timedelta(minutes=1)) is None
    assert len(conectada.lotes()) == 1
    telemetria.enviar_si_toca(conn, AHORA + timedelta(minutes=6))
    assert [e["origen"] for e in conectada.lotes()[-1]["eventos"]] == ["latido"]


def test_no_salen_telefonos_ni_los_usuarios_de_quien_comenta(conn, conectada):
    with conn:
        conn.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('pasado_a_persona', ?, ?)",
                     ("@ana.lopez: dio su número 801 555 1234", iso(AHORA)))
    telemetria.enviar_si_toca(conn, AHORA)
    texto = json.dumps(conectada.eventos(), ensure_ascii=False)
    assert "ana.lopez" not in texto and "1234" not in texto
    e = [x for x in conectada.eventos() if x["tipo"] == "pasado_a_persona"][0]
    assert e["detalle"].startswith("@#")
    # el mismo @usuario da siempre el mismo código: se puede contar sin saber quién es
    assert telemetria.anonimo("@Ana.Lopez", "academia") == telemetria.anonimo("@ana.lopez", "academia")


def test_sin_internet_no_se_pierde_nada(conn, conectada):
    with conn:
        conn.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('error', 'uno', ?)", (iso(AHORA),))
    conectada.srv.shutdown()
    conectada.srv.server_close()
    r = telemetria.enviar_si_toca(conn, AHORA)
    assert r["ok"] is False and "conectar" in r["error"]
    assert telemetria.estado(conn)["ultimo_error"]
    otra = Central()  # vuelve el servidor (en otra dirección: se cambia en el .env)
    try:
        config.guardar_secretos({"CENTRAL_URL": otra.url})
        telemetria.enviar_si_toca(conn, AHORA + timedelta(minutes=2))
        assert [e["detalle"] for e in otra.eventos() if e["origen"] == "bot"] == ["uno"]
        assert telemetria.estado(conn)["ultimo_error"] is None
    finally:
        otra.srv.shutdown()
        otra.srv.server_close()


def test_clave_rechazada_se_explica(conn, conectada):
    conectada.respuesta = 401
    r = telemetria.enviar_si_toca(conn, AHORA)
    assert r["ok"] is False and "clave" in r["error"]


def test_muchos_eventos_salen_en_varios_lotes(conn, conectada):
    with conn:
        conn.executemany("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('error', ?, ?)",
                         [(f"e{i}", iso(AHORA)) for i in range(telemetria.LOTE + 50)])
    telemetria.enviar_si_toca(conn, AHORA)
    telemetria.enviar_si_toca(conn, AHORA + timedelta(seconds=61))
    detalles = [e["detalle"] for e in conectada.eventos() if e["origen"] == "bot" and e["tipo"] == "error"]
    assert len(detalles) == telemetria.LOTE + 50 and len(set(detalles)) == len(detalles)
    assert all(len(lote["eventos"]) <= telemetria.LOTE + 2 for lote in conectada.lotes())


def test_el_interruptor_lo_apaga(conn, conectada):
    config.guardar(conn, "telemetria", False)
    assert telemetria.enviar_si_toca(conn, AHORA) is None and conectada.recibido == []
    assert telemetria.estado(conn)["activa"] is False


def test_el_resumen_diario_sale_una_vez_al_dia_despues_de_las_9_de_utah(conn, conectada):
    temprano = AHORA.replace(hour=14)  # 7:00 en Utah
    telemetria.enviar_si_toca(conn, temprano)
    assert not [e for e in conectada.eventos() if e["origen"] == "resumen"]
    tarde = AHORA.replace(hour=17)  # 10:00 en Utah
    telemetria.enviar_si_toca(conn, tarde)
    telemetria.enviar_si_toca(conn, tarde + timedelta(hours=2))
    resumenes = [e for e in conectada.eventos() if e["origen"] == "resumen"]
    assert len(resumenes) == 1 and resumenes[0]["detalle"]


# ---------------------------------------------------------------- panel: Administración › Salud


@pytest.fixture
def dueno(conn):
    from fastapi.testclient import TestClient

    from panel.app import crear_app

    (config.carpeta_datos() / ".env").write_text("PANEL_CONTRASENA=clave-panel\n", encoding="utf-8")
    config.guardar_secretos({"SOPORTE_CLAVE": config.resumen_clave("soporte123")})
    c = TestClient(crear_app(), base_url="http://127.0.0.1")
    assert c.post("/entrar", data={"contrasena": "clave-panel", "usuario": ""}, follow_redirects=False).status_code == 303
    return c


def test_soporte_conecta_la_instalacion_desde_salud(conn, central, dueno):
    assert "No conectada" in dueno.get("/admin?ver=salud").text
    r = dueno.post("/admin/central/conectar", data={"url": central.url, "codigo": "C-1", "clave_soporte": "mala"},
                   follow_redirects=False)
    assert r.status_code == 303 and central.recibido == []  # sin la clave de soporte no se toca nada
    assert "clave de soporte" in dueno.get(r.headers["location"]).text
    r = dueno.post("/admin/central/conectar", data={"url": central.url, "codigo": "C-1", "clave_soporte": "soporte123"})
    assert r.status_code == 200 and "Conectada" in r.text and central.url in r.text
    assert "clave-secreta" not in r.text  # la clave de la instalación nunca se enseña
    # en el registro de Administración consta, sin la clave de soporte
    fila = conn.execute("SELECT datos FROM auditoria WHERE accion = 'Conectar con el servidor de soporte'").fetchone()
    assert fila and "soporte123" not in fila[0]


def test_un_codigo_rechazado_se_explica_en_salud(conn, central, dueno):
    central.respuesta = 409
    r = dueno.post("/admin/central/conectar", data={"url": central.url, "codigo": "USADO", "clave_soporte": "soporte123"})
    assert "no aceptó el código" in r.text and "No conectada" in r.text


def test_soporte_apaga_y_enciende_el_envio(conn, central, dueno):
    dueno.post("/admin/central/conectar", data={"url": central.url, "codigo": "C-1", "clave_soporte": "soporte123"})
    dueno.post("/admin/central/interruptor", data={"activar": "0", "clave_soporte": "soporte123"})
    assert config.leer(conn, "telemetria") is False and "Apagado" in dueno.get("/admin?ver=salud").text
    dueno.post("/admin/central/interruptor", data={"activar": "1", "clave_soporte": "soporte123"})
    assert config.leer(conn, "telemetria") is True
    dueno.post("/admin/central/desconectar", data={"clave_soporte": "soporte123"})
    assert telemetria.estado(conn)["conectada"] is False


def test_el_vigilante_del_panel_informa_al_servidor(conn, conectada):
    from panel import app as panel

    with conn:
        conn.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('error', 'x', ?)", (iso(AHORA),))
    panel._informar_a_soporte(conn)
    assert [e["detalle"] for e in conectada.eventos() if e["origen"] == "bot"][-1:] == ["x"]


def test_eventos_rechazados_por_el_servidor_se_apuntan_sin_parar_el_envio(conn, conectada):
    """Un 200 con `rechazados` sigue siendo un envío bueno (el cursor avanza); el rechazo queda a la vista en Salud y
    no se borra con el siguiente envío limpio: es información, no un error."""
    with conn:
        conn.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('error', 'uno', ?)", (iso(AHORA),))
    conectada.rechazados = 2
    r = telemetria.enviar_si_toca(conn, AHORA)
    assert r["ok"] is True
    e = telemetria.estado(conn)
    assert e["ultimo_error"] is None and e["pendientes"] == 0 and e["ultimo_ok"] == iso(AHORA)
    assert e["ultimo_rechazo"] == f"{iso(AHORA)} 2"
    conectada.rechazados = 0
    with conn:
        conn.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('error', 'dos', ?)", (iso(AHORA),))
    telemetria.enviar_si_toca(conn, AHORA + timedelta(minutes=1))
    assert [x["detalle"] for x in conectada.eventos() if x["origen"] == "bot"] == ["uno", "dos"]
    assert telemetria.estado(conn)["ultimo_rechazo"] == f"{iso(AHORA)} 2"


def test_el_codigo_de_alta_no_queda_en_la_auditoria(conn, central, dueno):
    """Integración 29 nov: el código de alta se guardaba entero en la auditoría (y llegaba al central). Si el intento
    fallaba, el código seguía valiendo y quedaba a la vista."""
    dueno.post("/admin/central/conectar", data={"url": central.url, "codigo": "ALTA-SECRETO-1234",
                                                "clave_soporte": "mala"})
    dueno.post("/admin/central/conectar", data={"url": central.url, "codigo": "ALTA-SECRETO-1234",
                                                "clave_soporte": "soporte123"})
    todo = json.dumps([dict(f) for f in conn.execute("SELECT * FROM auditoria")], ensure_ascii=False)
    assert "ALTA-SECRETO" not in todo


def test_la_tarjeta_de_soporte_se_lee_en_modo_claro_y_ensena_los_rechazos(conn, central, dueno):
    """Integración 29 nov: la tarjeta reutilizaba `.quitar-freno` (texto claro, pensado para el bloque oscuro de Inicio)
    y en modo claro casi no se leía. Y `estado()` ya da `ultimo_rechazo`, pero no se veía."""
    from pathlib import Path

    dueno.post("/admin/central/conectar", data={"url": central.url, "codigo": "C-1", "clave_soporte": "soporte123"})
    telemetria._guardar(conn, {"ultimo_rechazo": f"{iso(AHORA)} 3"})
    html = dueno.get("/admin?ver=salud").text
    assert 'class="quitar-freno en-tarjeta"' in html and "Rechazados por el servidor" in html
    css = (Path(__file__).resolve().parents[1] / "panel" / "estaticos" / "estilo.css").read_text(encoding="utf-8")
    assert ".quitar-freno.en-tarjeta" in css


# ---------------------------------------------------------------- fase 5: nombres e ids de Facebook fuera


PSID = "24512345678901234"
NOMBRE = "Ana María López"
COMENTARIO = "Hola, quiero la info del curso de closers por favor"
MENSAJE = "Mi número es el ocho cero uno, llámame mañana"


def _persona(conn):
    meter_comentario(conn, "123456789_987654321", NOMBRE, texto=COMENTARIO, user_id=PSID)
    with conn:
        conn.execute("UPDATE comentarios SET recibido_en = ?", (iso(AHORA),))
        conn.execute("INSERT INTO mensajes (user_id, de, texto, creado_en) VALUES (?, 'persona', ?, ?)",
                     (PSID, MENSAJE, iso(AHORA)))
        conn.execute("INSERT INTO leads (user_id, usuario, nombre, telefono, creado_en) VALUES (?, ?, ?, ?, ?)",
                     (PSID, NOMBRE, NOMBRE, "+18015551234", iso(AHORA)))


def test_no_sale_ningun_nombre_id_telefono_comentario_ni_mensaje(conn, conectada):
    _persona(conn)
    config.guardar(conn, "usuarios_prueba", ["Pedro Gómez Ruiz"])
    config.guardar(conn, "cuentas_equipo", ["Setter Uno"])
    detalles = [
        f"meta_permisos: DM a {NOMBRE} ({PSID}) en el comentario 123456789_987654321: status=403 code=200 subcode=2534025",
        f"pasado_a_persona: {NOMBRE.lower()} escribió «{MENSAJE}» y dio su número 801 555 1234",
        f"comentario de {PSID}: {COMENTARIO[:40]}…",
        f"error: Pedro Gómez Ruiz y Setter Uno; otro id 9876543210123 (100/33)",
    ]
    with conn:
        estado = f"Necesita a una persona: {NOMBRE} (100/33)"
        conn.execute("UPDATE estado_bot SET mensaje = ?", (estado,))
        for d in detalles:
            conn.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('error', ?, ?)", (d, iso(AHORA)))
    auditoria.registrar(conn, AHORA, usuario="Dueño", usuario_id=1, rol="dueno", accion_="Guardar Ajustes",
                        ruta="/ajustes", datos={"usuarios_prueba": f"{NOMBRE}\n{PSID}", "resultado": "200"},
                        cambios={"ajuste:usuarios_prueba": ["[]", json.dumps([NOMBRE, PSID], ensure_ascii=False)]})
    auditoria.registrar(conn, AHORA, usuario="Carla", usuario_id=2, rol="equipo", accion_="Lead: que la atienda el bot",
                        ruta=f"/leads/persona/{PSID}/devolver", objeto=PSID)
    telemetria.enviar_si_toca(conn, AHORA.replace(hour=17))  # con resumen diario
    texto = json.dumps(conectada.lotes(), ensure_ascii=False)
    for prohibido in (NOMBRE, NOMBRE.lower(), "Ana María", "López", PSID, "987654321", "123456789", "9876543210123",
                      "Pedro Gómez", "Setter Uno", "8015551234", "801 555 1234", "5551234", COMENTARIO[:25],
                      "info del curso", MENSAJE[:20], "ocho cero uno"):
        assert prohibido not in texto, prohibido
    # los códigos de error de Meta sí salen (hacen falta para el diagnóstico)
    assert "code=200 subcode=2534025" in texto and "(100/33)" in texto
    # la misma persona da siempre el mismo código (se puede contar sin saber quién es)
    eventos = [e for e in conectada.eventos() if e["origen"] == "bot"]
    codigo_nombre = eventos[0]["detalle"].split("DM a ", 1)[1].split(" ", 1)[0]
    assert codigo_nombre.startswith("@#") and codigo_nombre in eventos[1]["detalle"]
    assert "[texto]" in eventos[1]["detalle"] and "[texto]" in eventos[2]["detalle"]
    # y la ruta del panel con el PSID tampoco lo lleva
    panel = [e for e in conectada.eventos() if e["origen"] == "panel"]
    assert all(PSID not in json.dumps(e) for e in panel)
    assert "Dueño" in texto and "Carla" in texto  # los usuarios del panel (el equipo del cliente) sí


def test_los_codigos_llevan_sal_de_la_instalacion(conn, conectada):
    """Sin la sal (que nunca sale) no se puede adivinar un teléfono o un nombre probando: el código no es un simple
    sha256 del valor."""
    import hashlib

    _persona(conn)
    with conn:
        conn.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('error', ?, ?)", (f"x {PSID}", iso(AHORA)))
    telemetria.enviar_si_toca(conn, AHORA)
    texto = json.dumps(conectada.lotes())
    assert hashlib.sha256(PSID.encode()).hexdigest()[:8] not in texto
    sal = conn.execute("SELECT valor FROM telemetria WHERE clave = 'sal'").fetchone()[0]
    assert sal not in texto and len(sal) >= 32


@pytest.mark.parametrize("modo,apagado,esperado", [
    ("activo", False, "activo"), ("pausado", False, "pausado"), ("parado_revision", False, "parado_revision"),
    ("token_invalido", False, "token_invalido"), ("limite_meta", False, "limite_meta"),
    ("apagado", True, "pausado"), ("activo", True, "pausado"), ("frenado", False, "limite_meta"),
    ("sesion_cerrada", False, "token_invalido"), ("algo_raro", False, "parado_revision"),
])
def test_el_latido_manda_los_modos_de_facebook(conn, conectada, modo, apagado, esperado):
    config.guardar(conn, "apagado", apagado)
    with conn:
        conn.execute("UPDATE estado_bot SET modo = ?", (modo,))
    telemetria.enviar_si_toca(conn, AHORA)
    latido = [e for e in conectada.eventos() if e["origen"] == "latido"][0]
    assert latido["datos"]["modo"] == esperado and latido["datos"]["modo"] in telemetria.MODOS
    assert latido["datos"]["apagado"] is apagado


def test_anonimizador_nombres_con_espacios_ids_y_textos():
    an = telemetria.Anonimizador("sal-de-prueba", ["José  Pérez", PSID, "psid-ana", "J. R. Smith"],
                                 [COMENTARIO, MENSAJE])
    salida = an(f"José Pérez ({PSID}) y psid-ana y j. r. smith: {COMENTARIO} / 123_456 / 2026-11-30 code=190")
    assert "José" not in salida and "Pérez" not in salida and PSID not in salida and "psid-ana" not in salida
    assert "smith" not in salida.lower() and "closers" not in salida and "123_456" not in salida
    assert "2026-11-30" in salida and "code=190" in salida
    assert an("José Pérez") == an("JOSÉ   PÉREZ")  # el mismo código
    assert an("José Pérez") != telemetria.Anonimizador("otra-sal", ["José Pérez"])("José Pérez")
    # palabras sueltas que no son nombres se quedan
    assert an("El bot pausado desde el panel") == "El bot pausado desde el panel"
