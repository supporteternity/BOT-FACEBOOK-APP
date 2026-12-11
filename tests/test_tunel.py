"""`python -m bot tunel` (bot/tunel.py): la Página sin VPS. cloudflared es un programa falso (imprime una dirección) y
Meta es el Graph falso: nada sale a internet."""

import logging
import os
import sys
from datetime import timedelta
from typing import ClassVar

import httpx
import pytest
from conftest import AHORA, PAGINA
from fastapi.testclient import TestClient
from graph_falso import GraphFalso, error

from bot import alertas, config, graph, tunel
from bot.ritmo import iso

APP_ID = "987654321"
APP_SECRET = "secretodelaapp-abc123"
VERIFICAR = "verificacion-buena-123"
TOKEN_PAGINA = "EAAtokendelapagina456"
TOKEN_TUNEL = "eyJ0b2tlbi1kZWwtdHVuZWwtZmlqbyJ9"
URL1 = "https://uno-dos-tres.trycloudflare.com"
URL2 = "https://cuatro-cinco.trycloudflare.com"


# ---------------------------------------------------------------- piezas falsas


class Reloj:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def avanzar(self, s):
        self.t += s


class PuertaFalsa:
    def __init__(self, responde=True):
        self.puerto = 8767
        self.ok = responde

    def responde(self):
        return self.ok


class CfFalso:
    """Un cloudflared en marcha, controlado por el test."""

    def __init__(self, orden_, env, secreto, url=None, conectado=True):
        self.orden, self.env, self.secreto = orden_, env, secreto
        self.url, self.conectado = url, conectado
        self.ultimas = ["INF arrancando"]
        self.reconexiones = 0
        self.muerto = False
        self.parado = False

    def vivo(self):
        return not self.muerto

    def codigo(self):
        return 1 if self.muerto else None

    def parar(self, espera=10.0):
        self.parado, self.muerto = True, True


class Lanzador:
    """Cada llamada crea un CfFalso con la siguiente dirección de la lista."""

    def __init__(self, *urls, conectado=True):
        self.urls = list(urls)
        self.conectado = conectado
        self.lanzados: list[CfFalso] = []

    def __call__(self, orden_, env, secreto):
        url = self.urls.pop(0) if len(self.urls) > 1 else (self.urls[0] if self.urls else None)
        cf = CfFalso(orden_, env, secreto, url, self.conectado)
        self.lanzados.append(cf)
        return cf


@pytest.fixture
def datos(conn, monkeypatch, tmp_path):
    for var in ("BOT_FB_CLOUDFLARED", "CLOUDFLARE_TUNEL_TOKEN", "PUBLICO_DOMINIO", "TUNNEL_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "vacio"))
    binario = tmp_path / "cloudflared"
    binario.write_text("#!/bin/sh\n", encoding="utf-8")
    binario.chmod(0o755)
    monkeypatch.setenv("BOT_FB_CLOUDFLARED", str(binario))
    config.guardar_secretos({"META_PAGE_ID": PAGINA, "META_PAGE_TOKEN": TOKEN_PAGINA, "META_APP_ID": APP_ID,
                             "META_APP_SECRET": APP_SECRET, "META_VERIFY_TOKEN": VERIFICAR})
    return conn


@pytest.fixture
def meta():
    return GraphFalso()


def nuevo(meta, lanzador, puerta=None, reloj=None):
    reloj = reloj or Reloj()
    t = tunel.Tunel(puerta or PuertaFalsa(), lanzar=lanzador, transport=httpx.MockTransport(meta.manejar),
                    reloj=reloj)
    return t, reloj


def estado(conn):
    return tunel.leer_estado(conn)


# ---------------------------------------------------------------- dónde está cloudflared


def test_ruta_cloudflared_en_orden(conn, monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path / "vacio"))
    monkeypatch.delenv("BOT_FB_CLOUDFLARED", raising=False)
    assert tunel.ruta_cloudflared() is None
    en_path = tmp_path / "path" / "cloudflared"
    en_path.parent.mkdir()
    en_path.write_text("#!/bin/sh\n")
    en_path.chmod(0o755)
    monkeypatch.setenv("PATH", str(en_path.parent))
    assert tunel.ruta_cloudflared() == en_path
    descargado = config.carpeta_datos() / "bin" / ("cloudflared.exe" if os.name == "nt" else "cloudflared")
    descargado.parent.mkdir(parents=True)
    descargado.write_text("#!/bin/sh\n")
    descargado.chmod(0o755)
    assert tunel.ruta_cloudflared() == descargado
    propio = tmp_path / "otro-cloudflared"
    propio.write_text("#!/bin/sh\n")
    propio.chmod(0o755)
    monkeypatch.setenv("BOT_FB_CLOUDFLARED", str(propio))
    assert tunel.ruta_cloudflared() == propio
    monkeypatch.setenv("BOT_FB_CLOUDFLARED", str(tmp_path / "no-existe"))  # mal puesto: se sigue buscando
    assert tunel.ruta_cloudflared() == descargado
    descargado.chmod(0o644)  # sin permiso de ejecución: no vale
    assert tunel.ruta_cloudflared() == en_path


def test_orden_sin_token_y_token_por_entorno(monkeypatch):
    monkeypatch.setenv("TUNNEL_TOKEN", "heredado")
    rapido = tunel.orden(tunel.Path("/x/cloudflared"), 8767, fijo=False)
    assert rapido == ["/x/cloudflared", "tunnel", "--no-autoupdate", "--url", "http://127.0.0.1:8767"]
    fijo = tunel.orden(tunel.Path("/x/cloudflared"), 8767, fijo=True)
    assert fijo == ["/x/cloudflared", "tunnel", "--no-autoupdate", "run"]
    assert "TUNNEL_TOKEN" not in tunel.entorno(None)
    assert tunel.entorno(TOKEN_TUNEL)["TUNNEL_TOKEN"] == TOKEN_TUNEL


# ---------------------------------------------------------------- cloudflared de verdad (un programa falso)


def _programa(tmp_path, texto: str):
    """Un «cloudflared» falso: apunta sus argumentos y TUNNEL_TOKEN, imprime `texto` y espera."""
    ruta = tmp_path / "cf_falso.py"
    ruta.write_text(
        "import os, sys, time\n"
        f"open({str(tmp_path / 'args.txt')!r}, 'w').write(repr(sys.argv[1:]) + '|' + os.environ.get('TUNNEL_TOKEN', ''))\n"
        f"sys.stderr.write({texto!r}); sys.stderr.flush()\n"
        "time.sleep(60)\n", encoding="utf-8")
    return [sys.executable, str(ruta)]


def _esperar(condicion, segundos=10.0):
    import time

    limite = time.monotonic() + segundos
    while not condicion() and time.monotonic() < limite:
        time.sleep(0.02)
    return condicion()


def test_cloudflared_lee_la_direccion(tmp_path):
    salida = ("INF Requesting new quick Tunnel on trycloudflare.com...\n"
              "ERR algo con https://api.trycloudflare.com/tunnel\n"
              "INF |  https://uno-dos-tres.trycloudflare.com                    |\n"
              "INF Registered tunnel connection connIndex=0\n")
    cf = tunel.Cloudflared(_programa(tmp_path, salida), tunel.entorno(None))
    try:
        assert _esperar(lambda: cf.conectado)
        assert cf.url == URL1 and cf.vivo()
    finally:
        cf.parar(espera=5)
    assert not cf.vivo()


def test_cloudflared_el_token_no_sale_en_sus_lineas(tmp_path):
    cf = tunel.Cloudflared(_programa(tmp_path, f"INF token {TOKEN_TUNEL}\nINF Registered tunnel connection\n"),
                           tunel.entorno(TOKEN_TUNEL), TOKEN_TUNEL)
    try:
        assert _esperar(lambda: cf.conectado)
        assert all(TOKEN_TUNEL not in linea for linea in cf.ultimas) and any("***" in x for x in cf.ultimas)
        assert _esperar(lambda: (tmp_path / "args.txt").is_file() and "|" in (tmp_path / "args.txt").read_text())
        args, token = (tmp_path / "args.txt").read_text().split("|")
        assert token == TOKEN_TUNEL and TOKEN_TUNEL not in args
    finally:
        cf.parar(espera=5)


# ---------------------------------------------------------------- el bucle, paso a paso


def test_sin_pagina_no_abre_el_tunel_y_no_falla(datos, meta):
    (config.carpeta_datos() / ".env").write_text("", encoding="utf-8")
    lanzar = Lanzador(URL1)
    t, reloj = nuevo(meta, lanzar)
    for _ in range(3):
        t.paso()
        reloj.avanzar(10)
    assert lanzar.lanzados == [] and meta.llamadas == []
    e = estado(datos)
    assert "La Página no está conectada" in e[tunel.AVISO] and tunel.URL not in e and tunel.LATIDO in e
    config.guardar_secretos({"META_PAGE_ID": PAGINA, "META_PAGE_TOKEN": TOKEN_PAGINA})
    t.paso()
    assert lanzar.lanzados == []  # vuelve a mirar pasados unos minutos, no en cada vuelta
    reloj.avanzar(tunel.ESPERA_SIN_NADA)
    t.paso()
    assert len(lanzar.lanzados) == 1 and tunel.AVISO not in estado(datos)


def test_sin_cloudflared_espera_y_vuelve_a_mirar(datos, meta, monkeypatch, caplog):
    monkeypatch.setenv("BOT_FB_CLOUDFLARED", "/no/existe")
    lanzar = Lanzador(URL1)
    t, _ = nuevo(meta, lanzar)
    with caplog.at_level(logging.INFO, logger="bot.tunel"):
        t.paso()
        t.paso()
    assert lanzar.lanzados == []
    assert sum("No se encuentra cloudflared" in r.getMessage() for r in caplog.records) == 1  # una vez, no cada vuelta
    assert "No se encuentra cloudflared" in estado(datos)[tunel.AVISO]


def test_tunel_rapido_avisa_a_meta(datos, meta):
    lanzar = Lanzador(URL1)
    t, _ = nuevo(meta, lanzar)
    t.paso()
    cf = lanzar.lanzados[0]
    assert cf.orden[1:] == ["tunnel", "--no-autoupdate", "--url", "http://127.0.0.1:8767"]
    assert cf.secreto is None and "TUNNEL_TOKEN" not in cf.env
    e = estado(datos)
    assert e[tunel.URL] == URL1 and e[tunel.MODO] == "rapido" and e[tunel.META_URL] == URL1
    assert tunel.SIN_URL_DESDE not in e and tunel.META_ERROR not in e
    [app] = meta.de("suscribir_app")
    assert app["url"].endswith(f"/{APP_ID}/subscriptions") and app["metodo"] == "POST"
    assert app["cuerpo"] == {"object": "page", "callback_url": f"{URL1}/webhook", "verify_token": VERIFICAR,
                             "fields": "feed,messages"}
    assert app["cabeceras"]["authorization"] == f"Bearer {APP_ID}|{APP_SECRET}"
    assert APP_SECRET not in app["url"]
    [pagina] = meta.de("suscribir")  # y la Página otra vez (Meta la quita tras 1 h de avisos fallidos)
    assert pagina["cuerpo"] == {"subscribed_fields": "feed,messages"}
    assert pagina["cabeceras"]["authorization"] == f"Bearer {TOKEN_PAGINA}"
    t.paso()
    assert len(meta.de("suscribir_app")) == 1  # misma dirección: no se repite
    assert datos.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'webhook_suscrito'").fetchone()[0] == 1


def test_espera_a_que_la_puerta_responda_antes_de_avisar(datos, meta):
    puerta = PuertaFalsa(responde=False)
    t, reloj = nuevo(meta, Lanzador(URL1), puerta)
    t.paso()
    assert meta.de("suscribir_app") == [] and "no responde" in estado(datos)[tunel.META_ERROR]
    puerta.ok = True
    t.paso()
    assert meta.de("suscribir_app") == []  # espera su turno
    reloj.avanzar(tunel.ESPERAS_META[0])
    t.paso()
    assert len(meta.de("suscribir_app")) == 1 and estado(datos)[tunel.META_URL] == URL1


def test_si_meta_dice_que_no_reintenta_con_esperas_crecientes(datos, meta):
    meta.poner("suscribir_app", error(2200, mensaje="Callback verification failed"),
               error(2200, mensaje="Callback verification failed"), (200, {"success": True}))
    t, reloj = nuevo(meta, Lanzador(URL1))
    t.paso()
    e = estado(datos)
    assert "Callback verification failed" in e[tunel.META_ERROR] and tunel.META_URL not in e
    reloj.avanzar(tunel.ESPERAS_META[0] - 1)
    t.paso()
    assert len(meta.de("suscribir_app")) == 1
    reloj.avanzar(1)
    t.paso()
    assert len(meta.de("suscribir_app")) == 2
    reloj.avanzar(tunel.ESPERAS_META[0])
    t.paso()
    assert len(meta.de("suscribir_app")) == 2  # la segunda espera es más larga
    reloj.avanzar(tunel.ESPERAS_META[1])
    t.paso()
    assert len(meta.de("suscribir_app")) == 3 and estado(datos)[tunel.META_URL] == URL1
    assert tunel.META_ERROR not in estado(datos)


def test_un_200_sin_success_no_cuenta(datos, meta):
    meta.poner("suscribir_app", (200, {"success": False}))
    t, _ = nuevo(meta, Lanzador(URL1))
    t.paso()
    assert tunel.META_URL not in estado(datos) and "no confirmó" in estado(datos)[tunel.META_ERROR]


def test_si_falla_la_pagina_la_direccion_ya_esta(datos, meta):
    meta.poner("suscribir", error(200, mensaje="Falta pages_manage_metadata"))
    t, _ = nuevo(meta, Lanzador(URL1))
    t.paso()
    assert estado(datos)[tunel.META_URL] == URL1
    detalle = datos.execute("SELECT detalle FROM eventos WHERE tipo = 'webhook_error'").fetchone()[0]
    assert "pages_manage_metadata" in detalle


def test_sin_app_id_no_llama_a_meta(datos, meta, caplog):
    (config.carpeta_datos() / ".env").write_text(
        f"META_PAGE_ID={PAGINA}\nMETA_PAGE_TOKEN={TOKEN_PAGINA}\nMETA_APP_SECRET={APP_SECRET}\n", encoding="utf-8")
    t, reloj = nuevo(meta, Lanzador(URL1))
    with caplog.at_level(logging.INFO, logger="bot.tunel"):
        t.paso()
        reloj.avanzar(tunel.ESPERA_SIN_NADA)
        t.paso()
    assert meta.llamadas == [] and estado(datos)[tunel.URL] == URL1
    assert sum("Falta META_APP_ID" in r.getMessage() for r in caplog.records) == 1


def test_si_cloudflared_muere_se_relanza_y_avisa_la_direccion_nueva(datos, meta):
    lanzar = Lanzador(URL1, URL2)
    t, reloj = nuevo(meta, lanzar)
    t.paso()
    lanzar.lanzados[0].muerto = True
    t.paso()
    e = estado(datos)
    assert tunel.URL not in e and tunel.SIN_URL_DESDE in e and len(lanzar.lanzados) == 1
    reloj.avanzar(tunel.ESPERAS_REINICIO[0])
    t.paso()
    assert len(lanzar.lanzados) == 2 and estado(datos)[tunel.URL] == URL2
    assert [c["cuerpo"]["callback_url"] for c in meta.de("suscribir_app")] == [f"{URL1}/webhook", f"{URL2}/webhook"]


def test_las_esperas_crecen_hasta_5_minutos(datos, meta):
    lanzar = Lanzador(URL1)
    t, reloj = nuevo(meta, lanzar)
    esperas = []
    for _ in range(len(tunel.ESPERAS_REINICIO) + 2):
        t.paso()
        lanzar.lanzados[-1].muerto = True
        antes = reloj()
        t.paso()
        n = len(lanzar.lanzados)
        while len(lanzar.lanzados) == n:
            reloj.avanzar(1)
            t.paso()
        esperas.append(reloj() - antes)
    assert esperas[:3] == [5, 15, 30] and max(esperas) == 300 and esperas[-1] == 300


def test_sin_direccion_a_tiempo_se_relanza(datos, meta):
    lanzar = Lanzador(None)
    t, reloj = nuevo(meta, lanzar)
    t.paso()
    reloj.avanzar(tunel.ESPERA_URL)
    t.paso()
    assert lanzar.lanzados[0].parado and tunel.URL not in estado(datos)
    reloj.avanzar(tunel.ESPERAS_REINICIO[0])
    lanzar.urls = [URL2]
    t.paso()
    assert len(lanzar.lanzados) == 2 and estado(datos)[tunel.URL] == URL2


def test_espera_a_estar_conectado(datos, meta):
    lanzar = Lanzador(URL1, conectado=False)
    t, _ = nuevo(meta, lanzar)
    t.paso()
    assert tunel.URL not in estado(datos) and meta.llamadas == []
    lanzar.lanzados[0].conectado = True
    t.paso()
    assert estado(datos)[tunel.URL] == URL1


def test_tunel_fijo_con_token_por_entorno(datos, meta, caplog):
    config.guardar_secretos({"CLOUDFLARE_TUNEL_TOKEN": TOKEN_TUNEL, "PUBLICO_DOMINIO": "bot.salvaje-ejemplo.com"})
    lanzar = Lanzador(None)
    t, _ = nuevo(meta, lanzar)
    with caplog.at_level(logging.DEBUG):
        t.paso()
    cf = lanzar.lanzados[0]
    assert cf.orden[1:] == ["tunnel", "--no-autoupdate", "run"] and TOKEN_TUNEL not in " ".join(cf.orden)
    assert cf.env["TUNNEL_TOKEN"] == TOKEN_TUNEL and cf.secreto == TOKEN_TUNEL
    e = estado(datos)
    assert e[tunel.URL] == "https://bot.salvaje-ejemplo.com" and e[tunel.MODO] == "fijo"
    assert meta.de("suscribir_app")[0]["cuerpo"]["callback_url"] == "https://bot.salvaje-ejemplo.com/webhook"
    assert TOKEN_TUNEL not in caplog.text and APP_SECRET not in caplog.text


def test_tunel_fijo_sin_dominio_lo_dice(datos, meta):
    config.guardar_secretos({"CLOUDFLARE_TUNEL_TOKEN": TOKEN_TUNEL})
    lanzar = Lanzador(None)
    t, _ = nuevo(meta, lanzar)
    t.paso()
    assert lanzar.lanzados == [] and "PUBLICO_DOMINIO" in estado(datos)[tunel.AVISO]


def test_ningun_secreto_en_los_logs(datos, meta, caplog):
    meta.poner("suscribir_app", error(190, status=400, mensaje=f"token {APP_ID}|{APP_SECRET} no vale ({APP_SECRET})"))
    t, _ = nuevo(meta, Lanzador(URL1))
    with caplog.at_level(logging.DEBUG):
        t.paso()
    assert caplog.text and APP_SECRET not in caplog.text and TOKEN_PAGINA not in caplog.text
    assert APP_SECRET not in estado(datos)[tunel.META_ERROR]


def test_cerrar_para_cloudflared_y_borra_la_direccion(datos, meta):
    lanzar = Lanzador(URL1)
    t, _ = nuevo(meta, lanzar)
    t.paso()
    t.cerrar()
    assert lanzar.lanzados[0].parado and tunel.URL not in estado(datos)


def test_bucle_para_con_la_senal(datos, meta):
    import threading

    parar = threading.Event()
    t, _ = nuevo(meta, Lanzador(URL1))
    pasos = []

    def paso():
        pasos.append(1)
        if len(pasos) == 3:
            parar.set()
        return 0.01

    t.paso = paso
    t.bucle(parar)
    assert len(pasos) == 3


# ---------------------------------------------------------------- la puerta de verdad (solo 127.0.0.1)


def test_la_puerta_abre_responde_y_cierra(datos):
    puerta = tunel.Puerta(0)
    puerta.abrir()
    try:
        assert puerta.puerto > 0 and puerta.responde()
        r = httpx.get(f"http://127.0.0.1:{puerta.puerto}/entrar")
        assert r.status_code == 404
        otra = tunel.Puerta(puerta.puerto)  # el puerto ocupado hace de candado: un segundo «tunel» no arranca
        with pytest.raises(OSError):
            otra.abrir()
    finally:
        puerta.cerrar()
    assert not puerta.responde()


def test_orden_tunel_en_la_linea_de_ordenes(monkeypatch):
    from bot import __main__ as principal

    monkeypatch.setattr(tunel, "main", lambda: 7)
    assert principal.main(["tunel"]) == 7


# ---------------------------------------------------------------- graph.suscribir_app


def test_suscribir_app_valida_y_no_deja_ver_el_secreto(meta):
    transporte = httpx.MockTransport(meta.manejar)
    with pytest.raises(graph.SinSecretos):
        graph.suscribir_app("abc", APP_SECRET, f"{URL1}/webhook", VERIFICAR, transport=transporte)
    with pytest.raises(graph.SinSecretos):
        graph.suscribir_app(APP_ID, "", f"{URL1}/webhook", VERIFICAR, transport=transporte)
    with pytest.raises(ValueError):
        graph.suscribir_app(APP_ID, APP_SECRET, "http://sin-https/webhook", VERIFICAR, transport=transporte)
    meta.poner("suscribir_app", error(100, mensaje=f"mal: {APP_SECRET}"))
    with pytest.raises(graph.GraphError) as e:
        graph.suscribir_app(APP_ID, APP_SECRET, f"{URL1}/webhook", VERIFICAR, transport=transporte)
    assert APP_SECRET not in str(e.value) and APP_SECRET not in e.value.detalle


# ---------------------------------------------------------------- alerta


class SMTPFalso:
    enviados: ClassVar[list] = []

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def starttls(self, context=None):
        pass

    def login(self, *a):
        pass

    def send_message(self, msg):
        SMTPFalso.enviados.append(msg)


@pytest.fixture
def correo(datos, monkeypatch):
    SMTPFalso.enviados = []
    monkeypatch.setattr(alertas.smtplib, "SMTP", SMTPFalso)
    config.guardar_secretos({"SMTP_HOST": "smtp.ejemplo.com", "SMTP_PUERTO": "587", "SMTP_USUARIO": "bot@ejemplo.com",
                             "SMTP_CONTRASENA": "x"})
    config.guardar(datos, "emails_alerta", ["dueno@ejemplo.com"])
    return SMTPFalso.enviados


def _telemetria(conn, **valores):
    with conn:
        for clave, valor in valores.items():
            conn.execute("INSERT INTO telemetria (clave, valor) VALUES (?, ?) ON CONFLICT(clave) DO UPDATE SET "
                         "valor = excluded.valor", (clave, valor))


ASUNTO = "La Página no recibe comentarios: el túnel no funciona"


def test_alerta_nunca_sin_servicio_de_tunel(datos, correo):
    """En un VPS con Caddy no hay `tunel_latido`: nunca salta."""
    assert not alertas.revisar_tunel(datos, AHORA) and correo == []


def test_alerta_sin_latido(datos, correo):
    _telemetria(datos, tunel_latido=iso(AHORA - timedelta(minutes=16)), tunel_url=URL1, tunel_meta_url=URL1)
    assert alertas.revisar_tunel(datos, AHORA)
    assert ASUNTO in correo[0]["Subject"] and "sin dar señales" in correo[0].get_content()
    assert not alertas.revisar_tunel(datos, AHORA + timedelta(minutes=30))
    assert not alertas.revisar_tunel(datos, AHORA + timedelta(hours=5))  # uno por caída (11 dic)
    _telemetria(datos, tunel_latido=iso(AHORA + timedelta(hours=6)))  # vuelve y se cae otra vez: otro correo
    assert alertas.revisar_tunel(datos, AHORA + timedelta(hours=6, minutes=16)) and len(correo) == 2


def test_alerta_sin_direccion(datos, correo):
    _telemetria(datos, tunel_latido=iso(AHORA), tunel_sin_url_desde=iso(AHORA - timedelta(minutes=10)),
                tunel_aviso="No se encuentra cloudflared")
    assert not alertas.revisar_tunel(datos, AHORA)
    _telemetria(datos, tunel_latido=iso(AHORA + timedelta(minutes=6)))  # sigue vivo, pero 16 min sin dirección
    assert alertas.revisar_tunel(datos, AHORA + timedelta(minutes=6))
    assert "No se encuentra cloudflared" in correo[0].get_content()


def test_alerta_meta_sin_la_direccion_nueva(datos, correo):
    _telemetria(datos, tunel_latido=iso(AHORA), tunel_url=URL2, tunel_url_desde=iso(AHORA - timedelta(minutes=20)),
                tunel_meta_desde=iso(AHORA - timedelta(minutes=20)), tunel_meta_url=URL1,
                tunel_meta_error="Meta dijo que no")
    assert alertas.revisar_tunel(datos, AHORA)
    assert "Meta todavía no tiene" in correo[0].get_content() and "Meta dijo que no" in correo[0].get_content()


def test_alerta_todo_bien_o_sin_pagina(datos, correo):
    _telemetria(datos, tunel_latido=iso(AHORA), tunel_url=URL1, tunel_url_desde=iso(AHORA - timedelta(hours=3)),
                tunel_meta_url=URL1)
    assert not alertas.revisar_tunel(datos, AHORA)
    _telemetria(datos, tunel_latido=iso(AHORA - timedelta(hours=2)))
    (config.carpeta_datos() / ".env").write_text("SMTP_HOST=smtp.ejemplo.com\n", encoding="utf-8")
    assert not alertas.revisar_tunel(datos, AHORA) and correo == []


# ---------------------------------------------------------------- panel › Conexión


@pytest.fixture
def panel(datos, monkeypatch):
    from panel.app import crear_app

    monkeypatch.delenv("PANEL_DOMINIO", raising=False)
    config.guardar_secretos({"PANEL_CONTRASENA": "clave-panel"})
    c = TestClient(crear_app(), base_url="http://127.0.0.1")
    assert c.post("/entrar", data={"contrasena": "clave-panel"}, follow_redirects=False).status_code == 303
    return c


def test_conexion_sin_tunel_listo(panel):
    html = panel.get("/conexion").text
    assert "El túnel aún no está listo" in html and "PANEL_DOMINIO" not in html
    assert "cambia al reiniciar la computadora" in html


def test_conexion_con_tunel(panel, datos):
    from datetime import UTC, datetime

    ahora = datetime.now(UTC)
    _telemetria(datos, tunel_latido=iso(ahora), tunel_url=URL1, tunel_meta_url=URL1, tunel_meta_en=iso(ahora))
    html = panel.get("/conexion").text
    assert f"{URL1}/webhook" in html and f"{URL1}/privacidad" in html and f"{URL1}/borrado-datos" in html
    assert "el bot avisa solo a Meta" in html and "Sí · desde" in html
    _telemetria(datos, tunel_url=URL2, tunel_meta_error="Meta dijo que no")
    html = panel.get("/conexion").text
    assert f"{URL2}/webhook" in html and "Todavía no" in html and "Meta dijo que no" in html


def test_conexion_con_dominio_como_siempre(panel, datos):
    from datetime import UTC, datetime

    config.guardar_secretos({"PANEL_DOMINIO": "panel.salvaje-ejemplo.com"})
    _telemetria(datos, tunel_latido=iso(datetime.now(UTC)), tunel_url=URL1)
    html = panel.get("/conexion").text
    assert "https://panel.salvaje-ejemplo.com/webhook" in html and URL1 not in html
    assert "cambia al reiniciar" not in html


def test_conexion_guarda_el_app_id(panel):
    r = panel.post("/conexion", data={"app_id": "12ab"})
    assert r.status_code == 400 and "App ID" in r.text
    assert config.cargar_secretos().get("META_APP_ID") == APP_ID
    r = panel.post("/conexion", data={"app_id": " 555666777 "})
    assert r.status_code == 200 and config.cargar_secretos().get("META_APP_ID") == "555666777"
    assert 'value="555666777"' in panel.get("/conexion").text



# ---------------------------------------------------------------- revisión independiente (D2, D3, D6)


def test_cloudflared_cuenta_las_reconexiones(tmp_path):
    """D2: las 4 conexiones del arranque no cuentan; volver a conectar tras perder la conexión, sí."""
    salida = ("INF |  https://uno-dos-tres.trycloudflare.com  |\n"
              + "".join(f"INF Registered tunnel connection connIndex={i}\n" for i in range(4))
              + "ERR Serve tunnel error error=\"timeout: no recent network activity\" connIndex=0\n"
              "INF Retrying connection in up to 1s connIndex=0\n"
              "INF Registered tunnel connection connIndex=0\n")
    cf = tunel.Cloudflared(_programa(tmp_path, salida), tunel.entorno(None))
    try:
        assert _esperar(lambda: cf.reconexiones == 1)
        assert cf.conectado
    finally:
        cf.parar(espera=5)


def test_tras_una_reconexion_vuelve_a_suscribir_sin_bucle(datos, meta):
    """D2: Meta quita la suscripción de la Página tras 1 h de avisos fallidos. Si cloudflared perdió la conexión y
    vuelve, se suscribe otra vez (app y Página) aunque la dirección sea la misma; como mucho una vez cada pocos min."""
    lanzar = Lanzador(URL1)
    t, reloj = nuevo(meta, lanzar)
    t.paso()
    assert len(meta.de("suscribir_app")) == 1 and len(meta.de("suscribir")) == 1
    cf = lanzar.lanzados[0]
    cf.reconexiones = 1
    reloj.avanzar(10)
    t.paso()
    assert len(meta.de("suscribir_app")) == 1  # recién suscrita: espera un poco
    reloj.avanzar(tunel.MIN_RESUSCRIBIR)
    t.paso()
    assert len(meta.de("suscribir_app")) == 2 and len(meta.de("suscribir")) == 2
    assert meta.de("suscribir_app")[1]["cuerpo"]["callback_url"] == f"{URL1}/webhook"
    for _ in range(5):  # sin reconexiones nuevas, nada más
        reloj.avanzar(tunel.MIN_RESUSCRIBIR)
        t.paso()
    assert len(meta.de("suscribir_app")) == 2
    cf.reconexiones = 3  # varias de golpe: una sola suscripción
    reloj.avanzar(tunel.MIN_RESUSCRIBIR)
    t.paso()
    t.paso()
    assert len(meta.de("suscribir_app")) == 3


def test_cada_6_horas_vuelve_a_suscribir(datos, meta):
    t, reloj = nuevo(meta, Lanzador(URL1))
    t.paso()
    reloj.avanzar(tunel.CADA_RESUSCRIBIR - 10)
    t.paso()
    assert len(meta.de("suscribir_app")) == 1
    reloj.avanzar(10)
    t.paso()
    t.paso()
    assert len(meta.de("suscribir_app")) == 2 and len(meta.de("suscribir")) == 2
    reloj.avanzar(tunel.CADA_RESUSCRIBIR)
    t.paso()
    assert len(meta.de("suscribir_app")) == 3


def test_si_falla_al_volver_a_suscribir_respeta_las_esperas(datos, meta):
    t, reloj = nuevo(meta, Lanzador(URL1))
    t.paso()
    meta.poner("suscribir_app", error(2, status=500, mensaje="Meta caída"), error(2, status=500, mensaje="Meta caída"))
    reloj.avanzar(tunel.CADA_RESUSCRIBIR)
    t.paso()
    assert len(meta.de("suscribir_app")) == 2
    t.paso()
    reloj.avanzar(tunel.ESPERAS_META[0] - 1)
    t.paso()
    assert len(meta.de("suscribir_app")) == 2  # no en bucle
    reloj.avanzar(1)
    t.paso()
    assert len(meta.de("suscribir_app")) == 3


def test_tunel_fijo_tras_caerse_vuelve_a_suscribir_la_misma_direccion(datos, meta):
    config.guardar_secretos({"CLOUDFLARE_TUNEL_TOKEN": TOKEN_TUNEL, "PUBLICO_DOMINIO": "bot.salvaje-ejemplo.com"})
    lanzar = Lanzador(None)
    t, reloj = nuevo(meta, lanzar)
    t.paso()
    assert len(meta.de("suscribir_app")) == 1
    lanzar.lanzados[0].muerto = True
    t.paso()
    reloj.avanzar(tunel.MIN_RESUSCRIBIR)
    t.paso()
    assert len(lanzar.lanzados) == 2
    assert len(meta.de("suscribir_app")) == 2 and len(meta.de("suscribir")) == 2


def test_la_puerta_no_usa_el_proxy_del_sistema(datos, monkeypatch):
    """D3: con un proxy puesto en el sistema, el tráfico a 127.0.0.1 no tiene que pasar por él."""
    for var in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(var, raising=False)
    for var in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(var, "http://127.0.0.1:9")  # nadie escucha: si se usara, fallaría
    puerta = tunel.Puerta(0)
    puerta.abrir()
    try:
        assert puerta.responde()
    finally:
        puerta.cerrar()


def test_sin_pagina_se_refresca_sin_url_desde(datos, meta, correo):
    """D6: mientras la Página no está conectada, `tunel_sin_url_desde` se refresca; al conectarla no salta una
    alerta falsa por un «sin dirección» de hace horas."""
    (config.carpeta_datos() / ".env").write_text(
        "SMTP_HOST=smtp.ejemplo.com\nSMTP_PUERTO=587\nSMTP_USUARIO=bot@ejemplo.com\nSMTP_CONTRASENA=x\n",
        encoding="utf-8")
    t, reloj = nuevo(meta, Lanzador(URL1))
    t.paso()
    viejo = iso(AHORA - timedelta(hours=5))
    _telemetria(datos, tunel_sin_url_desde=viejo)
    reloj.avanzar(tunel.ESPERA_SIN_NADA)
    t.paso()
    assert estado(datos)[tunel.SIN_URL_DESDE] > viejo
    config.guardar_secretos({"META_PAGE_ID": PAGINA, "META_PAGE_TOKEN": TOKEN_PAGINA})
    _telemetria(datos, tunel_latido=iso(AHORA), tunel_sin_url_desde=iso(AHORA - timedelta(minutes=2)))
    assert not alertas.revisar_tunel(datos, AHORA) and correo == []


def test_plazo_de_meta_cuenta_desde_que_hay_app_id(datos, meta):
    """D6: el plazo de «Meta aún no tiene la dirección» empieza con el primer intento (hay META_APP_ID), no cuando
    se abrió el túnel."""
    (config.carpeta_datos() / ".env").write_text(
        f"META_PAGE_ID={PAGINA}\nMETA_PAGE_TOKEN={TOKEN_PAGINA}\n", encoding="utf-8")
    meta.poner("suscribir_app", error(2200, mensaje="Callback verification failed"),
               error(2200, mensaje="Callback verification failed"), (200, {"success": True}))
    t, reloj = nuevo(meta, Lanzador(URL1))
    t.paso()
    assert tunel.META_DESDE not in estado(datos)  # sin App ID no hay plazo
    config.guardar_secretos({"META_APP_ID": APP_ID, "META_APP_SECRET": APP_SECRET, "META_VERIFY_TOKEN": VERIFICAR})
    reloj.avanzar(tunel.ESPERA_SIN_NADA)
    t.paso()
    desde = estado(datos)[tunel.META_DESDE]
    assert len(meta.de("suscribir_app")) == 1
    reloj.avanzar(tunel.ESPERAS_META[0])
    t.paso()  # el segundo intento no mueve el plazo
    assert len(meta.de("suscribir_app")) == 2 and estado(datos)[tunel.META_DESDE] == desde
    reloj.avanzar(tunel.ESPERAS_META[1])
    t.paso()
    e = estado(datos)
    assert e[tunel.META_URL] == URL1 and tunel.META_DESDE not in e  # ya la tiene: sin plazo


def test_alerta_meta_no_salta_si_el_app_id_es_nuevo(datos, correo):
    _telemetria(datos, tunel_latido=iso(AHORA), tunel_url=URL1, tunel_url_desde=iso(AHORA - timedelta(hours=3)))
    assert not alertas.revisar_tunel(datos, AHORA) and correo == []  # aún no se intentó con el App ID
    _telemetria(datos, tunel_meta_desde=iso(AHORA - timedelta(minutes=5)))
    assert not alertas.revisar_tunel(datos, AHORA)
    _telemetria(datos, tunel_meta_desde=iso(AHORA - timedelta(minutes=16)))
    assert alertas.revisar_tunel(datos, AHORA) and "Meta todavía no tiene" in correo[0].get_content()
