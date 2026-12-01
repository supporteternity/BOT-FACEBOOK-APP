"""Fase P5-B: página «Computadora del perfil», sus botones (trabajos de control), Actualizar (solo Soporte) y
«Avisos de Facebook (perfil)» en Administración (DISENO-PERFIL.md §2.6 y §6.6). Sin internet ni Chrome."""

import hashlib
import io
import json
import re
import zipfile
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from agente_falso import montar
from fastapi.testclient import TestClient

from bot import config, usuarios
from bot.perfil import api, computadora, trabajos
from bot.ritmo import iso
from panel import admin
from panel import app as panel_app

INICIO = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)
CLAVES = {"dueno": "ClaveDueno9", "soporte": "ClaveSofi99", "equipo": "ClaveBeto99"}


@pytest.fixture
def vps(conn, monkeypatch):
    """API + agente falso vinculado, y el panel con el mismo reloj."""
    cliente, agente, reloj = montar(conn, monkeypatch, INICIO)
    monkeypatch.setattr(panel_app, "ahora", reloj)
    return cliente, agente, reloj


@pytest.fixture
def entrar(conn, vps):
    """entrar(rol) → TestClient con sesión de un usuario de ese rol."""
    app = panel_app.crear_app()
    reloj = vps[2]

    def _entrar(rol: str) -> TestClient:
        nombre = {"dueno": "Dani", "soporte": "Sofi", "equipo": "Beto"}[rol]
        if not any(u["nombre"] == nombre for u in usuarios.todos(conn)):
            usuarios.crear(conn, nombre, rol, CLAVES[rol], reloj())
        c = TestClient(app, base_url="http://127.0.0.1")
        r = c.post("/entrar", data={"usuario": nombre, "contrasena": CLAVES[rol]}, follow_redirects=False)
        assert r.status_code == 303, r.text
        return c

    return _entrar


def _zip(archivos: dict[str, bytes] | None = None) -> bytes:
    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w") as z:
        for nombre, datos in (archivos or {"BOT-FACEBOOK-APP/pyproject.toml": b"[project]\nversion = '0.2.0'\n"}).items():
            z.writestr(nombre, datos)
    return salida.getvalue()


def _subir(c: TestClient, datos: bytes, nombre: str = "bot-perfil-0.2.0.zip"):
    return c.post("/admin/perfil/actualizacion", files={"zip": (nombre, datos, "application/zip")},
                  follow_redirects=False)


def _de_tipo(conn, tipo: str) -> list:
    return conn.execute("SELECT * FROM trabajos_perfil WHERE tipo = ? ORDER BY id", (tipo,)).fetchall()


def _dato(html: str, titulo: str) -> str:
    m = re.search(rf"<dt>{re.escape(titulo)}</dt><dd[^>]*>(.*?)</dd>", html, re.DOTALL)
    assert m, titulo
    return re.sub(r"<[^>]+>", "", m.group(1)).strip()


# ---------------------------------------------------------------- permisos


def test_equipo_no_ve_ni_abre_nada_de_la_computadora(conn, vps, entrar):
    c = entrar("equipo")
    assert "/admin/perfil" not in c.get("/").text
    for ruta in ("/admin/perfil", "/admin/perfil/avisos", "/admin/perfil/captura/1"):
        assert c.get(ruta, follow_redirects=False).status_code == 403, ruta
    for ruta in ("/admin/perfil/abrir-sesion", "/admin/perfil/ya-entre", "/admin/perfil/vincular",
                 "/admin/perfil/desvincular", "/admin/perfil/actualizar"):
        assert c.post(ruta, follow_redirects=False).status_code == 403, ruta
    assert _subir(c, _zip()).status_code == 403
    assert conn.execute("SELECT COUNT(*) FROM trabajos_perfil").fetchone()[0] == 0
    assert not api.ruta_zip().exists()


def test_dueno_ve_la_pagina_y_el_enlace_pero_no_actualizar(conn, vps, entrar):
    c = entrar("dueno")
    assert 'href="/admin/perfil"' in c.get("/admin").text
    html = c.get("/admin/perfil").text
    assert "Abrir ventana de inicio de sesión" in html and "Ya entré" in html and "Desvincular" in html
    assert "/admin/perfil/actualizacion" not in html and "Actualizar la computadora" not in html
    assert c.post("/admin/perfil/actualizar", follow_redirects=False).status_code == 403
    assert _subir(c, _zip()).status_code == 403
    assert not api.ruta_zip().exists() and not _de_tipo(conn, "actualizar")


def test_soporte_ve_actualizar(conn, vps, entrar):
    html = entrar("soporte").get("/admin/perfil").text
    assert "Actualizar (solo Soporte)" in html and 'enctype="multipart/form-data"' in html


def test_los_botones_piden_que_el_formulario_venga_del_panel(conn, vps, entrar):
    c = entrar("dueno")
    r = c.post("/admin/perfil/abrir-sesion", headers={"Origin": "https://otra.web"}, follow_redirects=False)
    assert r.status_code == 403
    assert not _de_tipo(conn, "abrir_sesion")


# ---------------------------------------------------------------- trabajos de control


def test_abrir_sesion_crea_un_trabajo_una_vez_y_se_entrega_una_vez(conn, vps, entrar):
    _, agente, _ = vps
    c = entrar("dueno")
    r = c.post("/admin/perfil/abrir-sesion", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("hecho=abrir")
    r = c.post("/admin/perfil/abrir-sesion", follow_redirects=False)  # doble clic
    assert r.headers["location"].endswith("hecho=abrir_ya")
    assert len(_de_tipo(conn, "abrir_sesion")) == 1
    t = agente.pedir()
    assert t["tipo"] == "abrir_sesion" and t["datos"] == {}
    assert agente.pedir() is None  # se entrega una sola vez
    assert c.post("/admin/perfil/abrir-sesion", follow_redirects=False).headers["location"].endswith("abrir_ya")
    assert agente.devolver(t["id"], {"ok": True, "ventana": True}) == 200
    assert "hecho" in c.get("/admin/perfil").text
    assert c.post("/admin/perfil/abrir-sesion", follow_redirects=False).headers["location"].endswith("hecho=abrir")
    assert len(_de_tipo(conn, "abrir_sesion")) == 2


def test_un_encargo_que_no_llega_vence_y_se_puede_pedir_otro(conn, vps, entrar):
    _, agente, reloj = vps
    c = entrar("dueno")
    c.post("/admin/perfil/ya-entre")
    reloj.avanzar(trabajos.PLAZO_LECTURA.total_seconds() + 1)
    assert agente.pedir() is None  # vencido: ya no se entrega
    assert "no llegó a la computadora" in c.get("/admin/perfil").text
    assert c.post("/admin/perfil/ya-entre", follow_redirects=False).headers["location"].endswith("hecho=entre")
    assert [t["estado"] for t in _de_tipo(conn, "cerrar_sesion")] == ["cancelado", "pendiente"]


def test_un_encargo_entregado_y_sin_respuesta_queda_caducado(conn, vps, entrar):
    _, agente, reloj = vps
    c = entrar("dueno")
    c.post("/admin/perfil/abrir-sesion")
    assert agente.pedir()["tipo"] == "abrir_sesion"
    reloj.avanzar(trabajos.PLAZO_LECTURA.total_seconds() + 1)
    c.get("/admin/perfil")
    assert _de_tipo(conn, "abrir_sesion")[0]["estado"] == "caducado"


def test_sin_computadora_vinculada_no_se_encarga_nada(conn, vps, entrar):
    c = entrar("dueno")
    assert c.post("/admin/perfil/desvincular", follow_redirects=False).status_code == 303
    r = c.post("/admin/perfil/abrir-sesion", follow_redirects=False)
    assert r.headers["location"].endswith("hecho=sin_vincular")
    assert not _de_tipo(conn, "abrir_sesion")


def test_ya_entre_crea_cerrar_sesion(conn, vps, entrar):
    _, agente, _ = vps
    entrar("soporte").post("/admin/perfil/ya-entre")
    assert agente.pedir()["tipo"] == "cerrar_sesion"


def test_encargar_del_panel_solo_tipos_de_control(conn, vps):
    with pytest.raises(ValueError):
        trabajos.encargar_del_panel(conn, "enviar_dm", {}, INICIO)


# ---------------------------------------------------------------- actualizar


def test_subir_zip_guarda_en_datos_con_su_sha256_y_actualizar_lo_encarga(conn, vps, entrar):
    cliente, agente, _ = vps
    c = entrar("soporte")
    datos = _zip()
    r = _subir(c, datos, "../../raro nombre.zip")
    assert r.status_code == 303 and r.headers["location"].endswith("hecho=zip_subido")
    ruta = api.ruta_zip()
    assert ruta.read_bytes() == datos
    assert config.carpeta_datos() in ruta.parents  # en la carpeta de datos, nunca en el código
    sha = hashlib.sha256(datos).hexdigest()
    html = c.get("/admin/perfil").text
    assert sha in html and "raro_nombre.zip" in html and ".." not in _dato(html, "Versión preparada")
    r = c.post("/admin/perfil/actualizar", follow_redirects=False)
    assert r.headers["location"].endswith("hecho=actualizar")
    assert c.post("/admin/perfil/actualizar", follow_redirects=False).headers["location"].endswith("actualizar_ya")
    assert len(_de_tipo(conn, "actualizar")) == 1
    t = agente.pedir()
    assert t["tipo"] == "actualizar" and t["datos"] == {"url": api.URL_ACTUALIZACION, "sha256": sha}
    descarga = cliente.get(t["datos"]["url"], headers=agente._cabeceras())
    assert descarga.status_code == 200 and hashlib.sha256(descarga.content).hexdigest() == sha


def test_actualizar_sin_zip_lo_dice(conn, vps, entrar):
    r = entrar("soporte").post("/admin/perfil/actualizar", follow_redirects=False)
    assert r.headers["location"].endswith("hecho=sin_zip")
    assert not _de_tipo(conn, "actualizar")


@pytest.mark.parametrize("nombre, datos, texto", [
    ("agente.exe", None, "Solo se admite un archivo .zip"),
    ("agente.zip", b"esto no es un zip", "no es un .zip válido"),
    ("agente.zip", "traversal", "rutas no permitidas"),
    ("agente.zip", "absoluta", "rutas no permitidas"),
])
def test_zip_no_valido_se_rechaza_y_no_toca_el_anterior(conn, vps, entrar, nombre, datos, texto):
    c = entrar("soporte")
    bueno = _zip()
    assert _subir(c, bueno).status_code == 303
    if datos is None:
        datos = _zip()
    elif datos == "traversal":
        datos = _zip({"../../fuera.py": b"x"})
    elif datos == "absoluta":
        datos = _zip({"/etc/cron.d/x": b"x"})
    r = _subir(c, datos, nombre)
    assert r.status_code == 400 and texto in r.text
    assert api.ruta_zip().read_bytes() == bueno
    assert not list(api.ruta_zip().parent.glob(".subiendo-*"))


def test_zip_demasiado_grande_se_rechaza(conn, vps, entrar, monkeypatch):
    c = entrar("soporte")
    monkeypatch.setattr(api, "MAX_ZIP", 2000)
    grande = _zip({"a.bin": bytes(range(256)) * 40})  # sin comprimir: más de 2000 bytes
    assert len(grande) > 2000
    r = _subir(c, grande)
    assert r.status_code == 400 and "pasa de" in r.text
    assert not api.ruta_zip().exists()
    # Si ya la cabecera dice que es enorme, ni se lee.
    monkeypatch.setattr(api, "MAX_ZIP", 10)
    r = _subir(c, b"0" * (1024 * 1024 + 100), "x.zip")
    assert r.status_code == 303 and r.headers["location"].endswith("hecho=zip_grande")


def test_no_se_cambia_el_zip_con_una_actualizacion_en_curso(conn, vps, entrar):
    c = entrar("soporte")
    primero = _zip()
    _subir(c, primero)
    c.post("/admin/perfil/actualizar")
    r = _subir(c, _zip({"otro.txt": b"y"}))
    assert r.headers["location"].endswith("hecho=actualizar_ya")
    assert api.ruta_zip().read_bytes() == primero


def test_nombre_saneado():
    assert api.nombre_saneado("../../x y.zip") == "x_y.zip"
    assert api.nombre_saneado("C:\\Users\\a\\b.zip") == "b.zip"
    assert api.nombre_saneado("..") == "agente.zip"
    assert len(api.nombre_saneado("a" * 500 + ".zip")) <= 80


# ---------------------------------------------------------------- datos del latido


def test_datos_que_faltan_salen_como_raya(conn, vps, entrar):
    cliente, agente, _ = vps
    cliente.post("/api/perfil/latido", headers=agente._cabeceras(), json={"protocolo": 1, "version": "0.1.0"})
    html = entrar("dueno").get("/admin/perfil").text
    for titulo in ("Sistema", "Versión de Chrome", "Espacio libre", "Cuenta con sesión", "Internet"):
        assert _dato(html, titulo) == "—", titulo
    assert _dato(html, "Versión del agente") == "0.1.0"
    assert "Hay que actualizar la computadora del perfil" not in html


def test_sin_ningun_latido_todo_raya(conn, vps, entrar):
    html = entrar("dueno").get("/admin/perfil").text
    assert _dato(html, "Último latido") == "—" and _dato(html, "Versión del agente") == "—"
    assert "Sin computadora (no da señales)" in html


def test_latido_completo_se_ve(conn, vps, entrar):
    cliente, agente, _ = vps
    cliente.post("/api/perfil/latido", headers=agente._cabeceras(), json={
        "protocolo": 1, "version": "0.1.0", "sistema": "Windows 11", "chrome": "131.0.6778.33",
        "disco_libre_gb": 42.5, "cuenta": "100200300", "cuenta_alias": "ana.lopez", "internet": True})
    html = entrar("dueno").get("/admin/perfil").text
    assert _dato(html, "Sistema") == "Windows 11"
    assert _dato(html, "Versión de Chrome") == "131.0.6778.33"
    assert _dato(html, "Espacio libre") == "42,5 GB libres"
    assert _dato(html, "Cuenta con sesión") == "ana.lopez · 100200300"
    assert "Computadora conectada" in html


def test_el_latido_es_dato_no_fiable():
    limpio = computadora.limpiar_latido({"chrome": "131\x1b[31m", "cuenta_alias": "<script>", "sistema": "x" * 500})
    assert limpio["chrome"] is None and limpio["cuenta_alias"] is None and len(limpio["sistema"]) == 80
    assert computadora.limpiar_latido({"chrome": "1" * 100})["chrome"] == "1" * 40
    assert computadora.limpiar_latido({"cuenta_alias": "a" * 101})["cuenta_alias"] is None
    assert computadora.limpiar_latido({"cuenta_alias": "ana.lopez"})["cuenta_alias"] == "ana.lopez"


def test_otra_cuenta_en_el_chrome_del_bot_se_avisa(conn, vps, entrar):
    cliente, agente, _ = vps
    config.guardar(conn, "perfil_cuenta_id", "999")
    cliente.post("/api/perfil/latido", headers=agente._cabeceras(),
                 json={"protocolo": 1, "version": "0.1.0", "cuenta": "100200300"})
    assert "hay otra cuenta de Facebook" in entrar("dueno").get("/admin/perfil").text


def test_version_vieja_avisa_que_hay_que_actualizar(conn, vps, entrar):
    cliente, agente, _ = vps
    config.guardar(conn, "perfil_version_minima_agente", "9.0.0")
    cliente.post("/api/perfil/latido", headers=agente._cabeceras(), json={"protocolo": 1, "version": "0.1.0"})
    html = entrar("dueno").get("/admin/perfil").text
    assert "Hay que actualizar la computadora del perfil" in html and "9.0.0" in html


# ---------------------------------------------------------------- avisos y capturas


def _captura_del_agente(conn, vps) -> int:
    cliente, agente, reloj = vps
    tid = trabajos.crear(conn, "enviar_dm", {}, reloj(), trabajos.PLAZO_DM)
    cab = {**agente._cabeceras(), "Content-Type": "image/png"}
    assert cliente.post(f"/api/perfil/trabajo/{tid}/captura", headers=cab, content=api.PNG + b"borrosa").status_code \
        == 200
    return conn.execute("SELECT id FROM eventos WHERE tipo = 'perfil_captura'").fetchone()[0]


def test_avisos_del_perfil_con_su_captura_solo_para_admin(conn, vps, entrar):
    eid = _captura_del_agente(conn, vps)
    with conn:
        conn.execute("INSERT INTO eventos (tipo, detalle, creado_en, plataforma) VALUES ('perfil_sesion', "
                     "'sesion_cerrada: login', ?, 'facebook_perfil')", (iso(vps[2]()),))
        conn.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('meta_token', 'de la Página', ?)",
                     (iso(vps[2]()),))
    c = entrar("dueno")
    html = c.get("/admin/perfil/avisos").text
    assert "Avisos de Facebook (perfil)" in html and "Perfil: Facebook cerró la sesión" in html
    assert f'/admin/perfil/captura/{eid}' in html and "de la Página" not in html
    r = c.get(f"/admin/perfil/captura/{eid}")
    assert r.status_code == 200 and r.content == api.PNG + b"borrosa" and r.headers["content-type"] == "image/png"
    assert "no-store" in r.headers["cache-control"]
    assert entrar("soporte").get(f"/admin/perfil/captura/{eid}").status_code == 200
    assert entrar("equipo").get(f"/admin/perfil/captura/{eid}").status_code == 403


def test_captura_sin_traversal(conn, vps, entrar, tmp_path):
    fuera = tmp_path / "secreto.png"
    fuera.write_bytes(api.PNG + b"secreto")
    dentro = config.carpeta_datos(crear=True) / "capturas" / "perfil"
    dentro.mkdir(parents=True, exist_ok=True)
    (dentro / "buena.png").write_bytes(api.PNG + b"buena")
    rutas = {"fuera": str(fuera), "subida": str(dentro / ".." / ".." / ".env"),
             "relativa": str(dentro / ".." / "perfil" / ".." / ".." / "bot.db"), "no_png": str(dentro / "x.txt"),
             "otra_plataforma": str(dentro / "buena.png")}
    (dentro / "x.txt").write_text("hola")
    ids = {}
    with conn:
        for clave, ruta in rutas.items():
            plataforma = "facebook" if clave == "otra_plataforma" else "facebook_perfil"
            ids[clave] = conn.execute("INSERT INTO eventos (tipo, detalle, captura, creado_en, plataforma) VALUES "
                                      "('perfil_captura', 'x', ?, ?, ?)", (ruta, iso(vps[2]()), plataforma)).lastrowid
    c = entrar("dueno")
    for clave, eid in ids.items():
        r = c.get(f"/admin/perfil/captura/{eid}")
        assert r.status_code == 404 and b"secreto" not in r.content, clave
    assert c.get("/admin/perfil/captura/99999").status_code == 404
    assert c.get("/admin/perfil/captura/..%2F..%2F.env").status_code in (404, 422)


def test_salud_trae_el_perfil_sin_romper_la_pagina(conn, vps, entrar):
    s = admin.salud(conn, vps[2]())
    assert s["modo"] == conn.execute("SELECT modo FROM estado_bot WHERE id = 1").fetchone()[0]
    assert s["perfil"]["modo"] == conn.execute("SELECT modo FROM estado_bot WHERE id = 2").fetchone()[0]
    html = entrar("dueno").get("/admin?ver=salud").text
    assert "Salud de la instalación" in html and "Perfil personal" in html


def test_alerta_pendiente_del_perfil_ensena_su_asunto(conn, vps):
    with conn:
        conn.execute("INSERT INTO eventos (tipo, detalle, creado_en, plataforma) VALUES ('alerta_pendiente', ?, ?, "
                     "'facebook_perfil')", (json.dumps({"clave": "k", "asunto": "Hay que volver a entrar",
                                                        "cuerpo": "..."}), iso(vps[2]())))
    avisos = admin.avisos_perfil(conn, vps[2]())
    assert avisos[0]["detalle"] == "Hay que volver a entrar" and avisos[0]["nivel"] == "critico"


# ---------------------------------------------------------------- el agente manda la versión de Chrome


def test_el_latido_del_agente_lleva_la_version_de_chrome(tmp_path):
    from bot.agente import bucle, ejecutor

    nav = SimpleNamespace(version_chrome=lambda: "131.0.6778.33")
    pantallas = SimpleNamespace(nav=nav, c_user=lambda: "100200300")
    ej = ejecutor.Ejecutor(abrir_pantallas=lambda: pantallas, carpeta=tmp_path)
    agente = SimpleNamespace(ejecutor=ej, en_curso=None, sin_internet=False)
    assert bucle.datos_latido(agente, tmp_path)["chrome"] is None  # sin abrir Chrome aún no se sabe
    ej.pantallas = pantallas
    ej.tras_trabajo()
    datos = bucle.datos_latido(agente, tmp_path)
    assert datos["chrome"] == "131.0.6778.33" and datos["cuenta"] == "100200300"
    assert computadora.limpiar_latido(datos)["chrome"] == "131.0.6778.33"


def test_navegador_lee_la_version_por_cdp():
    from bot.agente.navegador import Navegador

    nav = Navegador()
    nav._sesion_cdp = lambda: SimpleNamespace(send=lambda orden: {"product": "HeadlessChrome/131.0.6778.33"})
    assert nav.version_chrome() == "131.0.6778.33"
    nav._sesion_cdp = lambda: SimpleNamespace(send=lambda orden: {"product": "Chrome/<raro>"})
    assert nav.version_chrome() is None

    def falla():
        raise RuntimeError("sin navegador")

    nav._sesion_cdp = falla
    assert nav.version_chrome() is None
