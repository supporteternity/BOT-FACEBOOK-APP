"""Usuarios del panel, registro de quién hizo qué y página de Administración (PLAN-PANEL-ADMIN A1–A3, 29 nov)."""

import json
import re
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from bot import config, usuarios
from bot.ritmo import iso
from panel import auditoria
from panel.app import crear_app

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


def registros(conn, accion=None):
    sql = "SELECT * FROM auditoria" + (" WHERE accion = ?" if accion else "") + " ORDER BY id"
    return conn.execute(sql, (accion,) if accion else ()).fetchall()


def crear_equipo(dueno, nombre="Carla", clave="equipo-123", rol="equipo"):
    r = dueno.post("/usuarios/nuevo", data={"nombre": nombre, "rol": rol, "clave": clave}, follow_redirects=False)
    assert r.status_code == 303, r.text
    c = nuevo_cliente()
    assert entrar(c, clave, nombre).status_code == 303
    return c


# ---------------------------------------------------------------- A1 · usuarios


def test_la_contrasena_de_antes_pasa_a_ser_el_usuario_dueno(conn, dueno):
    filas = usuarios.activos(conn)
    assert [(f["nombre"], f["rol"]) for f in filas] == [("Dueño", "dueno")]
    assert dueno.get("/", follow_redirects=False).status_code == 200
    e = registros(conn, "Entrar al panel")
    assert len(e) == 1 and e[0]["usuario"] == "Dueño" and e[0]["rol"] == "dueno"


def test_primera_vez_la_contrasena_creada_es_el_usuario_dueno(conn):
    c = nuevo_cliente()
    r = c.post("/entrar/crear", data={"nueva": "segura123", "repetida": "segura123"}, follow_redirects=False)
    assert r.status_code == 303
    assert [f["nombre"] for f in usuarios.activos(conn)] == ["Dueño"]
    assert registros(conn, "Crear la contraseña del panel")
    # Los datos del formulario nunca guardan la contraseña.
    assert "segura123" not in json.dumps([dict(f) for f in registros(conn)])


def test_con_varios_usuarios_se_pide_el_usuario_y_cada_uno_entra_con_el_suyo(conn, dueno):
    assert 'name="usuario"' not in nuevo_cliente().get("/entrar").text  # con uno solo, como siempre
    crear_equipo(dueno)
    assert 'name="usuario"' in nuevo_cliente().get("/entrar").text
    c = nuevo_cliente()
    r = entrar(c, "equipo-123", "carla")  # el nombre no distingue mayúsculas
    assert r.status_code == 303
    assert entrar(nuevo_cliente(), "equipo-123", "Dueño").status_code == 401  # contraseña de otro usuario
    assert entrar(nuevo_cliente(), CLAVE).status_code == 303  # sin usuario vale si la contraseña es de uno solo
    fallos = registros(conn, "Contraseña incorrecta al entrar")
    assert len(fallos) == 1 and fallos[0]["usuario"] == "Dueño"


def test_el_equipo_no_entra_en_ajustes_correo_conexion_ni_administracion(conn, dueno):
    eq = crear_equipo(dueno)
    for ruta in ("/ajustes", "/correo", "/conexion", "/admin", "/usuarios", "/admin?ver=salud"):
        assert eq.get(ruta, follow_redirects=False).status_code == 403, ruta
    assert eq.post("/apagar", follow_redirects=False).status_code == 403
    assert config.leer(conn, "apagado") is False  # no se hizo nada
    for ruta in ("/", "/leads", "/textos", "/registro", "/publicaciones"):
        assert eq.get(ruta, follow_redirects=False).status_code == 200, ruta
    assert eq.post("/pausar", follow_redirects=False).status_code == 303
    assert config.leer(conn, "orden_pausa") is True
    sin_permiso = [f for f in registros(conn) if f["accion"].startswith("Sin permiso")]
    assert sin_permiso and all(f["usuario"] == "Carla" for f in sin_permiso)
    pausa = registros(conn, "Pausar el bot")
    assert pausa[-1]["usuario"] == "Carla" and pausa[-1]["rol"] == "equipo"
    # El menú del equipo no enseña lo que no puede abrir.
    inicio = eq.get("/").text
    assert 'href="/ajustes"' not in inicio and 'href="/admin"' not in inicio
    assert 'href="/admin"' in dueno.get("/").text


def test_no_se_puede_quitar_el_ultimo_dueno_ni_darse_de_baja_a_si_mismo(conn, dueno):
    yo = usuarios.activos(conn)[0]["id"]
    assert dueno.post(f"/usuarios/{yo}/baja").status_code == 400
    assert dueno.post(f"/usuarios/{yo}", data={"rol": "equipo"}).status_code == 400
    assert usuarios.por_id(conn, yo).rol == "dueno"
    crear_equipo(dueno, "Soporte", "soporte-123", "soporte")
    sop = conn.execute("SELECT id FROM usuarios WHERE nombre = 'Soporte'").fetchone()[0]
    assert dueno.post(f"/usuarios/{sop}/baja", follow_redirects=False).status_code == 303
    assert entrar(nuevo_cliente(), "soporte-123", "Soporte").status_code == 401


def test_cambiar_la_contrasena_cierra_las_sesiones_de_ese_usuario(conn, dueno):
    eq = crear_equipo(dueno)
    uid = conn.execute("SELECT id FROM usuarios WHERE nombre = 'Carla'").fetchone()[0]
    assert dueno.post(f"/usuarios/{uid}", data={"rol": "equipo", "clave": "otra-clave-1"},
                      follow_redirects=False).status_code == 303
    assert eq.get("/", follow_redirects=False).status_code == 303  # su sesión ya no vale
    assert dueno.get("/", follow_redirects=False).status_code == 200  # la del dueño sí
    assert entrar(nuevo_cliente(), "otra-clave-1", "Carla").status_code == 303
    cambio = registros(conn, "Cambiar un usuario")[-1]
    assert "otra-clave-1" not in (cambio["datos"] or "") and auditoria.OCULTO in cambio["datos"]


def test_soporte_recupera_el_acceso_escribiendo_una_contrasena_en_el_env(conn, dueno):
    config.guardar_secretos({"PANEL_CONTRASENA": "rescate-77"})
    assert entrar(nuevo_cliente(), "rescate-77").status_code == 303
    assert entrar(nuevo_cliente(), CLAVE).status_code == 401
    assert "rescate-77" not in (config.carpeta_datos() / ".env").read_text(encoding="utf-8")


def test_cookie_de_antes_de_los_usuarios_pide_entrar_otra_vez(conn, dueno):
    c = nuevo_cliente()
    c.cookies.set("panel_bot_fb", "9999999999.abc")
    assert c.get("/", follow_redirects=False).headers["location"] == "/entrar"



def test_si_alguien_del_equipo_sale_el_dueno_sigue_dentro(conn, dueno):
    """Auditoría 29 nov (#19): «Salir» cerraba la sesión de todos los usuarios."""
    eq = crear_equipo(dueno)
    assert eq.post("/salir", follow_redirects=False).status_code == 303
    assert eq.get("/", follow_redirects=False).status_code == 303
    assert dueno.get("/", follow_redirects=False).status_code == 200
    assert registros(conn, "Salir del panel")[-1]["usuario"] == "Carla"


def test_el_dueno_puede_cerrar_todas_las_sesiones(conn, dueno):
    """Si se pierde un portátil o alguien vio la sesión abierta: el dueño cierra el panel en todos los navegadores
    (los de todos los usuarios). Él sigue dentro en el suyo. Las contraseñas no cambian."""
    eq = crear_equipo(dueno)
    sop = crear_equipo(dueno, "Soporte", "soporte-123", "soporte")
    assert 'action="/usuarios/cerrar-sesiones"' in dueno.get("/usuarios").text
    assert 'action="/usuarios/cerrar-sesiones"' not in sop.get("/usuarios").text
    assert sop.post("/usuarios/cerrar-sesiones", follow_redirects=False).status_code == 403  # solo el dueño
    assert eq.post("/usuarios/cerrar-sesiones", follow_redirects=False).status_code == 403
    assert eq.get("/", follow_redirects=False).status_code == 200
    r = dueno.post("/usuarios/cerrar-sesiones", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/usuarios?hecho=sesiones"
    assert eq.get("/", follow_redirects=False).status_code == 303
    assert sop.get("/", follow_redirects=False).status_code == 303
    assert dueno.get("/", follow_redirects=False).status_code == 200
    assert "Se ha cerrado el panel en todos los navegadores" in dueno.get("/usuarios?hecho=sesiones").text
    assert entrar(nuevo_cliente(), "equipo-123", "Carla").status_code == 303
    a = registros(conn, "Cerrar todas las sesiones del panel")
    assert a and a[-1]["usuario"] == "Dueño"


def test_los_fallos_de_otro_usuario_no_bloquean_al_dueno(conn, dueno):
    """Auditoría 29 nov (#21): el contador de contraseñas falsas era uno para todos: 5 fallos de cualquiera (o de
    un nombre inventado) dejaban fuera a la dueña con su contraseña buena. Ahora se cuenta por usuario."""
    crear_equipo(dueno)
    c = nuevo_cliente()  # el mismo panel para todos los intentos (el contador vive en el panel)
    for _ in range(5):
        assert entrar(c, "mala-123", "Carla").status_code == 401
        assert entrar(c, "mala-123", "Pepe").status_code == 401  # no existe
    assert entrar(c, CLAVE, "Dueño").status_code == 303
    c.cookies.clear()
    r = entrar(c, "equipo-123", " carla ")  # Carla sí espera, aunque escriba su nombre de otra forma
    assert r.status_code == 429 and "Espera" in r.text


def test_muchos_intentos_a_la_vez_solo_comprueban_cinco_contrasenas(conn, dueno, monkeypatch):
    """Auditoría 29 nov (#21): /entrar corre en varios hilos y el contador no tenía cerrojo: 40 intentos a la vez
    llegaban a comprobar 15 contraseñas en vez de 5."""
    from concurrent.futures import ThreadPoolExecutor

    comprobadas = []
    original = config.resumen_clave
    monkeypatch.setattr(config, "resumen_clave", lambda *a, **k: comprobadas.append(1) or original(*a, **k))
    c = nuevo_cliente()
    with c, ThreadPoolExecutor(40) as hilos:
        codigos = list(hilos.map(lambda i: entrar(c, f"mala-{i}", "Dueño").status_code, range(40)))
    assert codigos.count(401) == 5 and codigos.count(429) == 35
    assert len(comprobadas) == 5


def test_un_usuario_que_no_existe_cuesta_lo_mismo_de_comprobar(conn, dueno, monkeypatch):
    """Auditoría 29 nov (#21): con un nombre que no existe se contestaba enseguida (sin calcular el resumen de la
    contraseña), y por el tiempo de respuesta se sabía qué usuarios existen."""
    crear_equipo(dueno)
    comprobadas = []
    original = config.resumen_clave
    monkeypatch.setattr(config, "resumen_clave", lambda *a, **k: comprobadas.append(1) or original(*a, **k))
    assert entrar(nuevo_cliente(), "mala-123", "Carla").status_code == 401
    existe = len(comprobadas)
    assert entrar(nuevo_cliente(), "mala-123", "Pepe").status_code == 401
    assert existe == 1 and len(comprobadas) - existe == 1

# ---------------------------------------------------------------- A2 · registro de quién hizo qué


def test_guardar_ajustes_apunta_quien_y_que_cambio_antes_y_despues(conn, dueno):
    datos = {"modo_publica": "solo_cerrados", "landing": "https://nueva-landing.com", "caducidad_dias": "0",
             "palabras_ofensivas": "", "cuentas_equipo": "", "emails_alerta": "", "descanso_desde": "03:00",
             "descanso_hasta": "05:00", "orden_cola": "llegada", "recordatorio_cada_dias": "1",
             "max_respuestas_auto": "3", "palabras_humano": "", "palabras_interes": "", "emails_leads": "",
             "webhook_leads": "", "seguimiento_espera_h": "24", "enlace_youtube": ""}
    assert dueno.post("/ajustes", data=datos).status_code == 200
    a = registros(conn, "Guardar Ajustes")[-1]
    assert a["usuario"] == "Dueño" and a["ruta"] == "/ajustes"
    cambios = json.loads(a["cambios"])
    assert cambios["ajuste:landing"][1] == json.dumps("https://nueva-landing.com")
    assert json.loads(a["datos"])["resultado"] == "200"


def test_editar_un_texto_guarda_el_texto_de_antes_y_el_nuevo(conn, dueno):
    with conn:
        tid = conn.execute("INSERT INTO textos (tipo, contenido) VALUES ('dm', 'Hola {nombre}')").lastrowid
    dueno.post(f"/textos/{tid}", data={"contenido": "Qué tal {nombre}, mira {landing}", "activo": "1"})
    a = registros(conn, "Editar un texto")[-1]
    assert a["objeto"] == str(tid)
    (clave, (antes, despues)), = json.loads(a["cambios"]).items()
    assert clave == f"texto:{tid}:dm" and antes == "Hola {nombre}" and despues.startswith("Qué tal")


def test_descargar_los_leads_queda_apuntado(conn, dueno):
    assert dueno.get("/leads.csv").status_code == 200
    assert registros(conn, "Descargar los Leads (CSV)")


def test_todas_las_rutas_que_cambian_algo_tienen_nombre_en_el_registro(conn):
    """Si alguien añade un botón nuevo al panel, tiene que darle nombre en auditoria.ACCIONES (si no, en
    Administración saldría la ruta tal cual). Igual se apunta: el middleware registra todo lo que no es GET."""
    app = crear_app()
    sin_nombre = []
    for ruta in app.routes:
        metodos = getattr(ruta, "methods", set()) or set()
        if "POST" not in metodos or ruta.path == "/entrar":
            continue
        ejemplo = re.sub(r"\{[^}]+\}", "1", ruta.path)
        if auditoria.accion(ejemplo)[0] == ejemplo:
            sin_nombre.append(ruta.path)
    assert sin_nombre == []


def test_las_contrasenas_del_formulario_se_enmascaran():
    d = auditoria.datos_formulario(b"correo=a%40b.com&contrasena=secreta&clave_soporte=x&nombre=Ana")
    assert d == {"correo": "a@b.com", "contrasena": auditoria.OCULTO, "clave_soporte": auditoria.OCULTO, "nombre": "Ana"}


def test_un_formulario_multipart_no_deja_la_contrasena_en_la_auditoria(conn, dueno):
    """Auditoría 29 nov #12: con `multipart/form-data` (curl -F, fetch con FormData) el cuerpo se guardaba entero,
    sin enmascarar: la contraseña del usuario nuevo quedaba en claro en «auditoria» y en su CSV."""
    r = dueno.post("/usuarios/nuevo", files={"nombre": (None, "Beto"), "rol": (None, "equipo"),
                                             "clave": (None, "SecretoBeto9")}, follow_redirects=False)
    assert r.status_code == 303
    a = registros(conn, "Crear un usuario")[-1]
    assert "SecretoBeto9" not in (a["datos"] or "")
    datos = json.loads(a["datos"])
    assert datos["clave"] == auditoria.OCULTO and datos["nombre"] == "Beto" and datos["resultado"] == "303"
    assert "SecretoBeto9" not in dueno.get("/admin/linea.csv").text


def test_el_token_del_webhook_no_queda_en_el_registro_ni_en_el_csv(conn, dueno):
    """Auditoría 29 nov (#18): la URL del webhook de leads suele llevar un token; ni el formulario ni el «antes /
    después» de Ajustes lo guardan, y tampoco sale en el CSV de Administración."""
    datos = {"modo_publica": "solo_cerrados", "landing": "https://nueva-landing.com", "caducidad_dias": "0",
             "palabras_ofensivas": "", "cuentas_equipo": "", "emails_alerta": "", "descanso_desde": "03:00",
             "descanso_hasta": "05:00", "orden_cola": "llegada", "recordatorio_cada_dias": "1",
             "max_respuestas_auto": "3", "palabras_humano": "", "palabras_interes": "", "emails_leads": "",
             "webhook_leads": "https://services.leadconnectorhq.com/hooks/LOC/webhook-trigger/TOKEN-SECRETO-123",
             "seguimiento_espera_h": "24", "enlace_youtube": ""}
    assert dueno.post("/ajustes", data=datos).status_code == 200
    assert "TOKEN-SECRETO-123" in config.leer(conn, "webhook_leads")  # se guarda en Ajustes, como siempre
    a = registros(conn, "Guardar Ajustes")[-1]
    assert json.loads(a["datos"])["webhook_leads"] == auditoria.OCULTO
    assert "TOKEN-SECRETO-123" not in json.dumps([dict(f) for f in registros(conn)], ensure_ascii=False)
    assert "TOKEN-SECRETO-123" not in dueno.get("/admin/linea.csv").text


def test_una_accion_que_falla_tambien_queda_apuntada_con_resultado_500(conn, dueno):
    """Auditoría 29 nov (#20): si la acción daba un error inesperado, no quedaba nada en el registro."""
    with conn:
        conn.execute("DELETE FROM estado_bot")  # así «Reanudar» falla por dentro
    with pytest.raises(Exception):  # el error sigue saliendo igual que antes (el panel lo enseña como error 500)
        dueno.post("/reanudar", follow_redirects=False)
    a = registros(conn, "Reanudar el bot")
    assert len(a) == 1 and a[0]["usuario"] == "Dueño" and json.loads(a[0]["datos"])["resultado"] == "500"


def test_los_formularios_rechazados_por_direccion_u_origen_quedan_apuntados(conn, dueno):
    """Auditoría 29 nov (#20): un POST desde otra web (Origin) o con otro nombre (Host, «DNS rebinding») se rechaza
    sin hacer nada, y ahora además queda en el registro con su código."""
    assert dueno.post("/pausar", headers={"origin": "https://web-mala.example"},
                      follow_redirects=False).status_code == 403
    assert dueno.post("/pausar", headers={"host": "web-mala.example"}, follow_redirects=False).status_code == 400
    assert config.leer(conn, "orden_pausa") is False  # no se hizo nada
    rechazos = [f for f in registros(conn) if f["accion"].startswith("Rechazado")]
    assert [json.loads(f["datos"])["resultado"] for f in rechazos] == ["403", "400"]
    assert all(f["ruta"] == "/pausar" and "Pausar el bot" in f["accion"] for f in rechazos)
    assert "web-mala.example" in rechazos[0]["datos"] and "web-mala.example" in rechazos[1]["datos"]
    assert dueno.get("/", headers={"host": "web-mala.example"}).status_code == 400
    assert len([f for f in registros(conn) if f["accion"].startswith("Rechazado")]) == 2  # las visitas (GET) no

# ---------------------------------------------------------------- A3 · página de Administración


def test_administracion_ensena_panel_y_bot_juntos_con_filtros(conn, dueno):
    ahora = iso(datetime.now(UTC))
    with conn:
        conn.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('meta_permisos', 'code=10 sin permiso', ?)", (ahora,))
        conn.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('meta_limite', "
                     "'Aviso 2: límite de envíos. Pausa de 4 h', ?)", (ahora,))
    dueno.post("/pausar")
    html = dueno.get("/admin").text
    assert "Meta: falta permiso" in html and "Pausar el bot" in html and "Pausa de 4 h" in html
    solo_bot = dueno.get("/admin?origen=bot").text
    assert "Pausar el bot" not in solo_bot and "code=10 sin permiso" in solo_bot
    criticos = dueno.get("/admin?nivel=critico").text
    assert "code=10 sin permiso" in criticos and "Pausa de 4 h" not in criticos
    assert "Pausar el bot" in dueno.get("/admin?quien=Dueño").text
    meta = dueno.get("/admin?ver=meta").text
    assert "code=10 sin permiso" in meta and "Pausa de 4 h" in meta
    csv = dueno.get("/admin/linea.csv").text
    assert "Pausar el bot" in csv and "permiso" in csv.lower()


def test_errores_agrupa_los_del_bot_y_los_de_los_logs(conn, dueno):
    logs = config.carpeta_datos() / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    momento = iso(datetime.now(UTC))
    lineas = [json.dumps({"momento": momento, "nivel": "ERROR", "origen": "bot.ejecutor",
                          "mensaje": f"No aparece el botón Mensaje de @persona{i}"}) for i in range(3)]
    lineas.append(json.dumps({"momento": momento, "nivel": "INFO", "origen": "bot", "mensaje": "todo bien"}))
    (logs / "bot.log").write_text("\n".join(lineas) + "\nlínea rota\n", encoding="utf-8")
    (logs / "bot.errores.log").write_text("Traceback (most recent call last):\n  ValueError: algo\n", encoding="utf-8")
    with conn:
        for _ in range(2):
            conn.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('error', 'timeout 30000 ms', ?)", (momento,))
    html = dueno.get("/admin?ver=errores").text
    assert "No aparece el botón Mensaje" in html and "todo bien" not in html
    assert re.search(r">3<", html)  # tres veces, una sola fila
    assert "Error del bot" in html and "ValueError: algo" in html


def test_salud_y_accesos(conn, dueno):
    html = dueno.get("/admin?ver=salud").text
    assert "Salud de la instalación" in html and "Versión" in html
    entrar(nuevo_cliente(), "mala")
    html = dueno.get("/admin?ver=accesos").text
    assert "Contraseña incorrecta al entrar" in html and "Entrar al panel" in html
