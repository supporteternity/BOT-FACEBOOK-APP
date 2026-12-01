"""Panel web del bot de Facebook (copiado del panel del bot de TikTok, con la marca SALVAJE). Con contraseña (su
resumen, PANEL_CONTRASENA en .env).

El panel y el bot son procesos separados que solo comparten bot.db: lo que se cambia aquí
(textos, ajustes, pausar/reanudar) lo usa el bot en su siguiente vuelta.

Fase 1 (esqueleto): sigue aceptando solo peticiones locales, como el de TikTok. La seguridad para internet
(dominio, https, límite por IP), el webhook y las páginas legales llegan en la fase 3 (CONTRATOS.md §7).
"""

from __future__ import annotations

import csv
import hashlib
import hmac
import io
import logging
import secrets
import sqlite3
import threading
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

import re

from bot import alertas, config, db, textos, usuarios
from panel import admin, auditoria, telemetria
from bot.freno import MODOS_PARADO, MODOS_PERSONA, Freno
from bot.ritmo import ZONA, _fecha, iso

log = logging.getLogger("panel")

AQUI = Path(__file__).resolve().parent
plantillas = Jinja2Templates(directory=str(AQUI / "plantillas"))
# «?v=…» en los enlaces a estilo.css y panel.js: cambia cuando cambian los archivos, así el navegador
# no se queda con una versión vieja guardada tras una actualización.
plantillas.env.globals["version_estaticos"] = str(max(int(f.stat().st_mtime) for f in (AQUI / "estaticos").rglob("*.*")))
COOKIE = "panel_bot"
HOST, PUERTO = config.PANEL_HOST_POR_DEFECTO, config.PANEL_PUERTO_POR_DEFECTO
# Auditoría 26 nov (hallazgos 10 y 13). El panel solo atiende peticiones dirigidas a este ordenador por su nombre
# local: una web que haga que su dominio apunte a 127.0.0.1 («DNS rebinding») llega con su nombre y se rechaza.
NOMBRES_LOCALES = {"127.0.0.1", "localhost", "::1"}
METODOS_SIN_CAMBIOS = {"GET", "HEAD", "OPTIONS"}
FALLOS_ANTES_DE_ESPERAR = 5  # contraseñas falsas seguidas antes de hacer esperar
ESPERA_FALLOS_SEG, ESPERA_FALLOS_MAX_SEG = 60, 900  # 1 min, y se dobla con cada fallo más (máximo 15 min)
_reloj = monotonic
# Auditoría 26 nov (hallazgo 19): la sesión del navegador caduca; pasado este tiempo el panel vuelve a pedir la contraseña.
DIAS_SESION = 30

# Estados de `comentarios.estado` (CONTRATOS.md §2).
ESTADOS_FINALES = ("completado", "completado_alt", "saltado", "simulado", "fallido")
# Comentarios cuya persona aún no ha recibido su mensaje (Inicio: «N personas esperando su mensaje»).
SIN_MENSAJE = ("pendiente", "reintentar")
PENDIENTES = "pendientes"  # filtro del Registro que muestra justo esa lista
# «Necesitan atención»: a quien el bot no pudo escribir por privado (completado_alt) o no pudo terminar (fallido).
ATENDER = "atender"
ESTADOS_ATENDER = ("completado_alt", "fallido")


def _sql_atender(c: str = "c") -> str:
    return f"{c}.estado IN ('completado_alt', 'fallido')"


SQL_ATENDER = _sql_atender()
# Un renglón por persona: su último comentario de la lista.
SQL_ATENDER_UNO = (f"{SQL_ATENDER} AND c.id = (SELECT c2.id FROM comentarios c2 WHERE c2.user_id IS c.user_id "
                   f"AND {_sql_atender('c2')} ORDER BY c2.recibido_en DESC, c2.id DESC LIMIT 1)")
NOMBRES_MODO = {
    "activo": "Activo", "pausado": "En pausa", "apagado": "Apagado",
    "parado_revision": "Necesita a una persona", "token_invalido": "Hay que reconectar la Página",
    "limite_meta": "En espera: Meta limitó los envíos", "falta_configurar": "Le falta algo para trabajar",
}
TIPOS_TEXTO = {
    "dm": "Mensaje privado con el enlace", "respuesta": "Respuesta pública (el mensaje privado llegó)",
    "respuesta_alt": "Respuesta pública alternativa (el mensaje privado no llegó)",
    "confirmar_numero": "Cuando deja su número",
}
TEXTOS_NECESARIOS = ("dm", "respuesta", "respuesta_alt")


# Rol «equipo» (PLAN-PANEL-ADMIN A1): lo que puede abrir o pulsar. Todo lo demás es para Dueño y Soporte.
RUTAS_EQUIPO = re.compile(r"^/$|^/(pausar|reanudar|salir|leads|leads\.csv|registro|registro\.csv|publicaciones|textos)$"
                          r"|^/(leads|registro|publicaciones|textos)/")
# Solo Dueño y Soporte (también se comprueba en cada ruta).
RUTAS_ADMIN = re.compile(r"^/(usuarios|admin)(/|$)")


def puede(rol: str, ruta: str) -> bool:
    if rol in usuarios.ADMIN:
        return True
    return rol == "equipo" and bool(RUTAS_EQUIPO.match(ruta))


GMAIL = {"SMTP_HOST": "smtp.gmail.com", "SMTP_PUERTO": "587"}
RE_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MIN_CONTRASENA = 6
# El bot apunta su latido al empezar cada vuelta (nunca espera más de 60 s entre vueltas, pero una vuelta
# atendiendo a alguien puede tardar minutos). Más de 10 min sin latido = el bot no está funcionando.
MIN_SIN_SENAL = 10


def ahora() -> datetime:
    return datetime.now(UTC)


def _firma(clave_sesion: str, uid: int, resumen: str, expira: int) -> str:
    # La firma depende también del usuario y del resumen de SU contraseña: si se cambia la contraseña (o se da de baja
    # al usuario), sus sesiones viejas no valen.
    return hmac.new(f"{clave_sesion}|{uid}|{resumen}".encode(), str(expira).encode(), hashlib.sha256).hexdigest()


def _token(clave_sesion: str, uid: int, resumen: str, momento: datetime) -> str:
    """Valor de la cookie de sesión: «usuario.caduca.firma» (caduca en segundos desde 1970, DIAS_SESION días después).
    29 nov (usuarios del panel): las cookies de antes («caduca.firma») ya no valen: hay que entrar una vez."""
    expira = int(momento.timestamp()) + DIAS_SESION * 86400
    return f"{uid}.{expira}.{_firma(clave_sesion, uid, resumen, expira)}"


def _uid_del_token(valor: str) -> int | None:
    uid = valor.split(".", 1)[0]
    return int(uid) if uid.isdigit() and valor.count(".") == 2 else None


def _token_valido(valor: str, clave_sesion: str | None, uid: int, resumen: str | None, momento: datetime) -> bool:
    if not clave_sesion or not resumen:
        return False
    _, expira_texto, firma = (valor.split(".") + ["", ""])[:3]
    if not expira_texto.isdigit() or int(expira_texto) <= momento.timestamp():
        return False
    return _iguales(firma, _firma(clave_sesion, uid, resumen, int(expira_texto)))


def _pasar_a_resumen() -> None:
    """Instalaciones anteriores guardaban la contraseña del panel tal cual en .env: se cambia por su resumen (la
    contraseña sigue siendo la misma). También crea la clave de las sesiones si aún no hay."""
    secretos = config.cargar_secretos()
    cambios = {}
    if not secretos.get("PANEL_SESION"):
        cambios["PANEL_SESION"] = secrets.token_hex(32)
    if cambios:
        config.guardar_secretos(cambios)


# Excel (y Google Sheets) toman como fórmula una celda que empieza por = + - @ (o tabulador / salto de línea).
_FORMULA = ("=", "+", "-", "@", "\t", "\r", "\n")
# Lo que sí puede empezar así y no es una fórmula: un teléfono (+1 801…) o un @usuario (letras, números, punto y
# guion bajo: sin paréntesis no se puede montar ninguna fórmula).
_SEGURO = re.compile(r"[+-]?[\d\s().-]+|@[\w.]+")
# Auditoría 29 nov (#31): un Excel en español (es-ES, es-MX) separa las celdas por «;», y un tabulador o un salto de
# línea también pueden empezar celda nueva. Lo que va justo después también se trata como el principio de una celda.
_TRAS_SEPARADOR = re.compile(r"(?<=[;\t\r\n])[=+\-@][^;\t\r\n]*")


def _celda(valor):
    """Celda del CSV que se abre en Excel. Auditoría 26 nov (hallazgo 12): un comentario o nombre que
    empiece por «=» se ejecutaba como fórmula (p. ej. un enlace trampa en el Excel de los leads, con teléfonos).
    Se le pone ' delante, que Excel entiende como «esto es texto». También a lo que va después de cada «;»,
    tabulador o salto de línea («Ana;=HYPERLINK(…)»)."""
    if not isinstance(valor, str):
        return valor
    texto = _TRAS_SEPARADOR.sub(lambda m: m[0] if _SEGURO.fullmatch(m[0]) else "'" + m[0], valor)
    if valor.startswith(_FORMULA) and not _SEGURO.fullmatch(valor):
        return "'" + texto
    return texto


def _host_local(host: str) -> bool:
    """¿La cabecera Host nombra a este ordenador? («127.0.0.1:8766», «localhost», «[::1]:8766»…)"""
    try:
        nombre = urlsplit(f"//{host}").hostname
    except ValueError:
        return False
    return nombre in NOMBRES_LOCALES


def _origen_valido(request: Request) -> bool:
    """Un formulario (POST) solo vale si lo envía el propio panel. El navegador dice desde qué página sale
    (Origin, o si no Referer): tiene que ser esta misma dirección y puerto. Así otra web, o el panel de prueba de
    otro puerto (para el navegador, «el mismo sitio»), no pueden pulsar botones con la sesión del cliente.
    Sin ninguna de las dos no es un navegador engañado (los navegadores las mandan en los POST): se deja pasar."""
    origen = request.headers.get("origin") or request.headers.get("referer")
    if not origen:
        return True
    try:
        partes = urlsplit(origen)
    except ValueError:
        return False
    return partes.scheme == "http" and partes.netloc.lower() == request.headers.get("host", "").lower()


def _iguales(a: str, b: str) -> bool:
    """Comparación en tiempo constante que acepta ñ y tildes (con texto, compare_digest solo admite ASCII y daba
    error 500: el cliente se quedaba fuera del panel; auditoría 26 nov)."""
    return hmac.compare_digest(a.encode("utf-8", "surrogatepass"), b.encode("utf-8", "surrogatepass"))


def _lineas(texto: str) -> list[str]:
    return [x.strip().lstrip("@") for x in texto.replace(",", "\n").splitlines() if x.strip()]


def _hace(iso_texto: str | None, momento: datetime) -> str:
    if not iso_texto:
        return "—"
    s = (momento - _fecha(iso_texto)).total_seconds()
    if s < 3600:
        return f"{int(s // 60)} min"
    if s < 86400:
        return f"{s / 3600:.1f} h".replace(".", ",")
    return f"{s / 86400:.1f} días".replace(".", ",")


def _local(iso_texto: str | None) -> str:
    return _fecha(iso_texto).astimezone(ZONA).strftime("%d/%m %H:%M") if iso_texto else "—"


def crear_app() -> FastAPI:
    app = FastAPI(title="Panel Bot Facebook", docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/estaticos", StaticFiles(directory=str(AQUI / "estaticos")), name="estaticos")
    plantillas.env.filters["local"] = _local

    def conexion():
        conn = db.conectar(hilos=True)
        try:
            yield conn
        finally:
            conn.close()

    _pasar_a_resumen()
    _arranque = db.conectar(hilos=True)
    try:
        usuarios.desde_contrasena_antigua(_arranque)  # la contraseña de antes (o una escrita a mano) → usuario Dueño
        auditoria.limpiar(_arranque, ahora())
    finally:
        _arranque.close()

    def hay_usuarios() -> bool:
        """¿Ya hay alguien que pueda entrar? (si no, el panel pide crear la contraseña). La contraseña de antes
        (PANEL_CONTRASENA) se convierte sola en el usuario «Dueño»."""
        conn = db.conectar(hilos=True)
        try:
            return usuarios.hay(conn)
        finally:
            conn.close()

    def clave_sesion() -> str:
        clave = config.cargar_secretos().get("PANEL_SESION")
        if not clave:
            clave = secrets.token_hex(32)
            config.guardar_secretos({"PANEL_SESION": clave})
        return clave

    def abrir_sesion(respuesta: Response, u: usuarios.Usuario) -> Response:
        respuesta.set_cookie(COOKIE, _token(clave_sesion(), u.id, u.clave, ahora()), max_age=DIAS_SESION * 86400,
                             httponly=True, samesite="strict")
        return respuesta

    def usuario_de(request: Request, conn: sqlite3.Connection) -> usuarios.Usuario | None:
        """El usuario de la cookie, si la sesión vale."""
        valor = request.cookies.get(COOKIE, "")
        uid = _uid_del_token(valor)
        u = usuarios.por_id(conn, uid) if uid is not None else None
        if u and _token_valido(valor, config.cargar_secretos().get("PANEL_SESION"), u.id, u.clave, ahora()):
            return u
        return None

    def _ip(request: Request) -> str | None:
        return request.client.host if request.client else None

    def pagina(request: Request, nombre: str, conn: sqlite3.Connection, codigo: int = 200, **datos) -> HTMLResponse:
        modo_prueba = config.leer(conn, "modo_prueba")
        fila = conn.execute("SELECT modo, ultimo_latido FROM estado_bot WHERE id = 1").fetchone()
        sin_senal = bool(fila) and (not fila[1] or (ahora() - _fecha(fila[1])).total_seconds() > MIN_SIN_SENAL * 60)
        cabecera = {"modo_bot": ("apagado" if config.leer(conn, "apagado") else fila[0]) if fila else None, "pausado_bot": config.leer(conn, "orden_pausa"),
                    "sin_senal_bot": sin_senal, "usuario": getattr(request.state, "usuario", None)}
        return plantillas.TemplateResponse(
            request, nombre, {"modo_prueba": modo_prueba, "seccion": nombre.split(".")[0], **cabecera, **datos},
            status_code=codigo,
        )

    def apuntar_rechazo(request: Request, codigo: int, motivo: str, cabecera: str) -> None:
        """Auditoría 29 nov (#20): un formulario (POST…) rechazado por dirección u origen también queda en el registro,
        con su código y la cabecera que lo delató. Las visitas (GET) rechazadas no: no cambian nada."""
        if request.method in METODOS_SIN_CAMBIOS:
            return
        ruta = request.url.path
        try:
            conn = db.conectar(hilos=True)
            try:
                u = usuario_de(request, conn)
                auditoria.registrar(conn, ahora(), usuario=u.nombre if u else "(desconocido)",
                                    usuario_id=u.id if u else None, rol=u.rol if u else None,
                                    accion_=f"Rechazado ({motivo}): " + auditoria.accion(ruta)[0], ruta=ruta,
                                    datos={"resultado": str(codigo),
                                           cabecera: (request.headers.get(cabecera) or "")[:auditoria.MAX_VALOR]},
                                    ip=_ip(request))
            finally:
                conn.close()
        except sqlite3.Error:
            log.exception("No se pudo apuntar en la auditoría: %s %s", request.method, ruta)

    @app.middleware("http")
    async def exigir_login(request: Request, siguiente):
        # Antes que nada (también en /entrar y /entrar/crear): dirección local y formularios del propio panel.
        if not _host_local(request.headers.get("host", "")):
            apuntar_rechazo(request, 400, "dirección no permitida", "host")
            return Response(f"Dirección no permitida: abre el panel en http://{HOST}:{PUERTO}", status_code=400,
                            media_type="text/plain; charset=utf-8")
        if request.method not in METODOS_SIN_CAMBIOS and not _origen_valido(request):
            apuntar_rechazo(request, 403, "formulario de otra web",
                            "origin" if request.headers.get("origin") else "referer")
            return Response("Este formulario no viene del panel del bot: no se ha hecho nada.", status_code=403,
                            media_type="text/plain; charset=utf-8")
        ruta = request.url.path
        if ruta.startswith(("/entrar", "/estaticos")):
            return await siguiente(request)
        conn = db.conectar(hilos=True)
        try:
            u = usuario_de(request, conn)
            if not u:
                return RedirectResponse("/entrar", status_code=303)
            request.state.usuario = u
            if not puede(u.rol, ruta):
                auditoria.registrar(conn, ahora(), usuario=u.nombre, usuario_id=u.id, rol=u.rol,
                                    accion_="Sin permiso: " + auditoria.accion(ruta)[0], ruta=ruta, ip=_ip(request))
                return Response("Tu usuario no tiene permiso para esta parte del panel. Pídeselo al dueño de la cuenta.",
                                status_code=403, media_type="text/plain; charset=utf-8")
            # PLAN-PANEL-ADMIN A2: todo lo que cambia algo (y las descargas con datos) queda en «auditoria».
            if request.method in METODOS_SIN_CAMBIOS and not auditoria.GET_AUDITADOS.match(ruta):
                return await siguiente(request)
            cuerpo = await request.body() if request.method not in METODOS_SIN_CAMBIOS else b""
            antes = auditoria.instantanea(conn)
            # Auditoría 29 nov (#20): si la acción falla con un error inesperado, también se apunta (resultado 500)
            # y el error sigue saliendo igual que antes.
            codigo = 500
            try:
                respuesta = await siguiente(request)
                codigo = respuesta.status_code
                return respuesta
            finally:
                nombre, objeto = auditoria.accion(ruta)
                datos = auditoria.datos_formulario(cuerpo, request.headers.get("content-type", ""))  # #12
                datos["resultado"] = str(codigo)
                try:
                    auditoria.registrar(conn, ahora(), usuario=u.nombre, usuario_id=u.id, rol=u.rol, accion_=nombre,
                                        ruta=ruta, objeto=objeto, datos=datos,
                                        cambios=auditoria.diferencias(antes, auditoria.instantanea(conn)),
                                        ip=_ip(request))
                except sqlite3.Error:
                    log.exception("No se pudo apuntar en la auditoría: %s %s", request.method, ruta)
        finally:
            conn.close()

    # ------------------------------------------------------------ login

    # Contraseñas falsas seguidas (en memoria: el panel es uno y solo escucha en este ordenador). Auditoría 29 nov
    # (#21): se cuentan por usuario (así los fallos de otro, o de un nombre inventado, no dejan fuera a la dueña) y
    # con cerrojo, porque /entrar corre en varios hilos a la vez. Por dirección IP no: todo llega desde 127.0.0.1.
    intentos: dict[str, dict[str, float]] = {}
    cerrojo_intentos = threading.Lock()
    MAX_CONTADORES = 500  # nombres distintos que se recuerdan (los inventados no pueden llenar la memoria)

    def clave_intentos(conn: sqlite3.Connection, usuario: str) -> str:
        """De quién son los intentos: el nombre escrito (sin mayúsculas ni espacios de más). Sin nombre y con un
        solo usuario, es ese usuario (entrar sin nombre o con su nombre cuenta igual)."""
        nombre = " ".join((usuario or "").split())
        if not nombre:
            filas = usuarios.activos(conn)
            nombre = filas[0]["nombre"] if len(filas) == 1 else ""
        return nombre.casefold()

    def reservar_intento(clave: str, momento: float) -> float:
        """Apunta el intento ANTES de comprobar la contraseña (como si fuera a fallar), así varios a la vez no se
        cuelan mientras se comprueba. Devuelve los segundos que quedan de espera (0 = se puede comprobar)."""
        with cerrojo_intentos:
            if clave not in intentos and len(intentos) >= MAX_CONTADORES:
                for k in [k for k, v in intentos.items() if v["hasta"] <= momento]:
                    del intentos[k]
            cuenta_ = intentos.setdefault(clave, {"fallos": 0, "hasta": 0.0})
            if momento < cuenta_["hasta"]:  # mientras dura la espera no se comprueba ninguna, ni la buena
                return cuenta_["hasta"] - momento
            cuenta_["fallos"] += 1
            if cuenta_["fallos"] >= FALLOS_ANTES_DE_ESPERAR:
                extra = cuenta_["fallos"] - FALLOS_ANTES_DE_ESPERAR
                cuenta_["hasta"] = momento + min(ESPERA_FALLOS_SEG * 2 ** min(extra, 10), ESPERA_FALLOS_MAX_SEG)
            return 0.0

    @app.get("/entrar", response_class=HTMLResponse)
    def entrar_form(request: Request):
        return plantillas.TemplateResponse(request, "entrar.html", {"error": None, "crear": not hay_usuarios(),
                                                                    "con_usuario": varios_usuarios()})

    def varios_usuarios() -> bool:
        conn = db.conectar(hilos=True)
        try:
            return len(usuarios.activos(conn)) > 1
        finally:
            conn.close()

    @app.post("/entrar")
    def entrar(request: Request, contrasena_form: str = Form(alias="contrasena"), usuario: str = Form(""),
               conn=Depends(conexion)):
        crear = not hay_usuarios()
        clave = clave_intentos(conn, usuario)
        espera = reservar_intento(clave, _reloj())
        if espera:
            segundos = int(espera) + 1
            return plantillas.TemplateResponse(
                request, "entrar.html", {"error": f"Demasiados intentos seguidos. Espera {segundos} segundos y vuelve "
                                                  "a escribir la contraseña.", "crear": crear,
                                         "con_usuario": varios_usuarios()}, status_code=429)
        u, motivo = usuarios.comprobar(conn, usuario, contrasena_form)
        if not u:
            if not crear:
                auditoria.registrar(conn, ahora(), usuario=usuario.strip()[:40] or "(sin usuario)",
                                    accion_="Contraseña incorrecta al entrar", ruta="/entrar", ip=_ip(request))
            return plantillas.TemplateResponse(request, "entrar.html", {"error": motivo, "crear": crear,
                                                                        "con_usuario": varios_usuarios()},
                                               status_code=401)
        with cerrojo_intentos:  # entró: su contador vuelve a cero
            intentos.pop(clave, None)
        usuarios.apuntar_acceso(conn, u.id, ahora())
        auditoria.registrar(conn, ahora(), usuario=u.nombre, usuario_id=u.id, rol=u.rol, accion_="Entrar al panel",
                            ruta="/entrar", ip=_ip(request))
        return abrir_sesion(RedirectResponse("/", status_code=303), u)

    @app.post("/salir")
    def salir():
        """Botón «Salir»: cierra la sesión en este navegador (borra su cookie). Auditoría 29 nov (#19): antes cambiaba
        la clave de las sesiones, que es una para todos, y echaba del panel a todos los usuarios. Para cerrarlo en
        todos los navegadores está «Cerrar todas las sesiones» en Usuarios (solo el dueño)."""
        r = RedirectResponse("/entrar", status_code=303)
        r.delete_cookie(COOKIE, httponly=True, samesite="strict")
        return r

    @app.post("/entrar/crear")
    def crear_contrasena(request: Request, nueva: str = Form(...), repetida: str = Form(...), conn=Depends(conexion)):
        """Primera vez: el panel pide crear la contraseña (solo si aún no hay ninguna). Queda como usuario «Dueño»."""
        if hay_usuarios():
            return RedirectResponse("/entrar", status_code=303)
        error = None
        if len(nueva) < MIN_CONTRASENA:
            error = f"La contraseña tiene que tener al menos {MIN_CONTRASENA} caracteres."
        elif nueva != repetida:
            error = "Las dos contraseñas no coinciden. Escríbelas otra vez."
        if error:
            return plantillas.TemplateResponse(request, "entrar.html", {"error": error, "crear": True}, status_code=400)
        u = usuarios.crear(conn, usuarios.NOMBRE_DUENO, "dueno", nueva, ahora())
        # También en .env, como antes: si algún día se vuelve a una versión sin usuarios, la contraseña sigue valiendo.
        config.guardar_secretos({"PANEL_CONTRASENA": u.clave})
        auditoria.registrar(conn, ahora(), usuario=u.nombre, usuario_id=u.id, rol=u.rol,
                            accion_="Crear la contraseña del panel", ruta="/entrar/crear", ip=_ip(request))
        # Inicio: la lista de lo que falta (cuenta, correo, landing, textos)
        return abrir_sesion(RedirectResponse("/", status_code=303), u)

    # ------------------------------------------------------------ inicio

    def resumen(conn: sqlite3.Connection, momento: datetime) -> dict:
        cfg = config.leer_todo(conn)
        estado = dict(conn.execute("SELECT * FROM estado_bot WHERE id = 1").fetchone())
        if cfg["apagado"]:  # apagado manda en lo que se ve; la parada de debajo sigue al encender
            estado["modo"] = "apagado"
        # Quien aún no ha recibido su mensaje: en cola o esperando un reintento.
        cola = conn.execute(f"SELECT COUNT(*) FROM comentarios WHERE estado IN {SIN_MENSAJE}").fetchone()[0]
        mas_viejo = conn.execute(f"SELECT MIN(recibido_en) FROM comentarios WHERE estado IN {SIN_MENSAJE}").fetchone()[0]
        medianoche = datetime.combine(momento.astimezone(ZONA).date(), time(0), tzinfo=ZONA).astimezone(UTC).isoformat()

        def contar(sql: str) -> int:
            return conn.execute(sql, (medianoche,)).fetchone()[0]

        return {
            "estado": estado, "nombre_modo": NOMBRES_MODO.get(estado["modo"], estado["modo"]),
            "pausado": cfg["orden_pausa"], "cola": cola, "mas_viejo": _hace(mas_viejo, momento),
            "enviados": contar("SELECT COUNT(*) FROM acciones WHERE tipo='dm' AND resultado IN ('ok','simulado') AND hecho_en >= ?"),
            "publicas": contar("SELECT COUNT(*) FROM acciones WHERE tipo IN ('respuesta','respuesta_alt') AND resultado IN ('ok','simulado') AND hecho_en >= ?"),
            "errores": contar("SELECT COUNT(*) FROM eventos WHERE tipo='error' AND creado_en >= ?"),
            "leads_hoy": contar("SELECT COUNT(*) FROM leads WHERE creado_en >= ?"),
            "leads_sin_hablar": conn.execute("SELECT COUNT(*) FROM leads WHERE hablado_en IS NULL").fetchone()[0],
            "tope_diario_dm": cfg["tope_diario_dm"],
            "latido": _hace(estado["ultimo_latido"], momento),
            "atender": conn.execute(f"SELECT COUNT(DISTINCT +c.user_id) FROM comentarios c WHERE {SQL_ATENDER} "
                                    f"AND c.recibido_en >= ?",
                                    ((momento - timedelta(days=7)).isoformat(timespec="seconds"),)).fetchone()[0],
            "correo_fallo": correo_fallido(conn),
        }

    def correo_fallido(conn: sqlite3.Connection) -> str | None:
        """Motivo del último correo de alertas que no salió, si después no salió ninguno ni se arregló el correo.
        Sin esto, con el correo mal puesto, el cliente no se enteraba de que no le llegaban los avisos."""
        fallo = conn.execute("SELECT detalle, creado_en FROM eventos WHERE tipo = 'alerta_fallida' "
                             "ORDER BY id DESC LIMIT 1").fetchone()
        if not fallo:
            return None
        despues = conn.execute("SELECT 1 FROM eventos WHERE tipo IN ('alerta_email', 'resumen', 'correo_guardado') "
                               "AND creado_en >= ? LIMIT 1", (fallo[1],)).fetchone()
        if despues:
            return None
        motivo = fallo[0] or ""
        return motivo.split("): ", 1)[1] if "): " in motivo else motivo  # «email no enviado (asunto): motivo»

    def pagina_conectada() -> bool:
        secretos = config.cargar_secretos()
        return bool(secretos.get("META_PAGE_ID") and secretos.get("META_PAGE_TOKEN"))

    def primeros_pasos(conn: sqlite3.Connection) -> list[dict]:
        """Lo que hace falta para que el bot pueda trabajar. Cada paso: hecho, texto, enlace y si es opcional."""
        cfg = config.leer_todo(conn)
        activos = {t: n for t, n in conn.execute("SELECT tipo, COUNT(*) FROM textos WHERE activo = 1 GROUP BY tipo")}
        correo = alertas.correo_configurado()
        conectada = pagina_conectada()
        pasos = [{"hecho": conectada,
                  "texto": "Página de Facebook conectada" if conectada else "Conecta la Página de Facebook",
                  "enlace": "/conexion", "boton": "Ir a Conexión", "opcional": False},
                 {"hecho": correo, "texto": "Correo de alertas configurado" if correo else
                  "Falta configurar el correo de alertas",
                  "enlace": "/correo", "boton": "Configurar el correo", "opcional": False}]
        hay = bool(cfg["landing"])
        pasos.append({"hecho": hay, "texto": "Enlace de tu página (landing): listo" if hay else "Escribe el enlace de tu página (landing)",
                      "enlace": "/ajustes#landing", "boton": "Ir a Ajustes", "opcional": False})
        for tipo in TEXTOS_NECESARIOS:
            hay = activos.get(tipo, 0) > 0
            pasos.append({"hecho": hay, "texto": f"{TIPOS_TEXTO[tipo]}: {'listo' if hay else 'escribe al menos una versión'}",
                          "enlace": f"/textos#grupo-{tipo}", "boton": "Escribir", "opcional": False})
        return pasos

    @app.get("/", response_class=HTMLResponse)
    def inicio(request: Request, conn=Depends(conexion)):
        pasos = primeros_pasos(conn)
        return pagina(request, "inicio.html", conn, falta_correo=not alertas.correo_configurado(), pasos=pasos,
                      pasos_pendientes=[p for p in pasos if not p["hecho"] and not p["opcional"]], **resumen(conn, ahora()))

    @app.post("/pausar")
    def pausar(conn=Depends(conexion)):
        config.guardar(conn, "orden_pausa", True)
        return RedirectResponse("/", status_code=303)

    @app.post("/apagar")
    def apagar(conn=Depends(conexion)):
        """Apaga el bot del todo: no escribe a nadie y sigue apagado al reiniciar."""
        config.guardar(conn, "apagado", True)
        with conn:
            conn.execute(f"UPDATE estado_bot SET modo = 'apagado', mensaje = 'Apagado desde el panel' WHERE id = 1 "
                         f"AND modo NOT IN {MODOS_PARADO}")  # un freno o una parada siguen ahí al encender
            conn.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('apagado', 'apagado desde el panel', ?)",
                         (iso(ahora()),))
        return RedirectResponse("/", status_code=303)

    @app.post("/encender")
    def encender(conn=Depends(conexion)):
        config.guardar(conn, "apagado", False)
        config.guardar(conn, "orden_pausa", False)
        with conn:
            conn.execute("UPDATE estado_bot SET ultimo_latido = ? WHERE id = 1", (iso(ahora()),))
            conn.execute(f"UPDATE estado_bot SET modo = 'activo', mensaje = 'Encendiendo' WHERE id = 1 "
                         f"AND modo NOT IN {MODOS_PARADO}")
            conn.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('encendido', 'encendido desde el panel', ?)",
                         (iso(ahora()),))
        return RedirectResponse("/", status_code=303)

    @app.post("/reanudar")
    def reanudar(conn=Depends(conexion)):
        config.guardar(conn, "orden_pausa", False)
        modo = conn.execute("SELECT modo FROM estado_bot WHERE id = 1").fetchone()[0]
        if modo in MODOS_PERSONA:
            Freno(conn).reanudar_manual(ahora())
        return RedirectResponse("/", status_code=303)

    # ------------------------------------------------------------ conexión con la Página (la rehace la fase 3)

    @app.get("/conexion", response_class=HTMLResponse)
    def ver_conexion(request: Request, conn=Depends(conexion)):
        secretos = config.cargar_secretos()
        avisos = conn.execute("SELECT * FROM avisos_meta ORDER BY id DESC LIMIT 20").fetchall()
        return pagina(request, "conexion.html", conn, conectada=pagina_conectada(),
                      page_id=secretos.get("META_PAGE_ID") or "", avisos=avisos)

    # ------------------------------------------------------------ textos

    @app.get("/textos", response_class=HTMLResponse)
    def ver_textos(request: Request, error: str = "", conn=Depends(conexion)):
        landing = config.leer(conn, "landing") or "https://tu-landing.com"
        utm = config.leer(conn, "utm")
        grupos = {}
        for tipo, titulo in TIPOS_TEXTO.items():
            filas = []
            for t in conn.execute("SELECT * FROM textos WHERE tipo = ? ORDER BY id", (tipo,)):
                medio = "comentario" if tipo in textos.PUBLICOS else "dm"
                url = textos.landing_con_utm(landing, utm, post_id="123456789_987654321", medio=medio)
                try:
                    vista = textos.rellenar(t["contenido"], nombre="María", landing=url)
                except textos.SinLanding:
                    vista = "(falta el enlace de tu página en Ajustes)"
                aviso = "Este mensaje privado no lleva {landing}." if tipo == "dm" and "{landing}" not in t["contenido"] else None
                if textos.numero_en_publico(tipo, t["contenido"]):
                    aviso = "Parece llevar un número de teléfono: el bot nunca lo publicará en un comentario."
                filas.append({"t": t, "vista": vista, "aviso": aviso,
                              "vista_sin_nombre": textos.rellenar(t["contenido"], "", url)})
            grupos[tipo] = {"titulo": titulo, "filas": filas, "activos": sum(f["t"]["activo"] for f in filas),
                            "necesario": tipo in TEXTOS_NECESARIOS, "privado": tipo not in textos.PUBLICOS}
        return pagina(request, "textos.html", conn, grupos=grupos, error=error)

    def _numero_en_publico(tipo: str, contenido: str) -> bool:
        return textos.numero_en_publico(tipo, contenido)

    def _sin_cr(contenido: str) -> str:
        """El navegador manda cada salto de línea como CR+LF: se guarda solo LF (un CR tecleado sería Intro)."""
        return contenido.replace("\r\n", "\n").replace("\r", "\n").strip()

    @app.post("/textos/nuevo")
    def nuevo_texto(tipo: str = Form(...), contenido: str = Form(...), conn=Depends(conexion)):
        if tipo in TIPOS_TEXTO and contenido.strip():
            if _numero_en_publico(tipo, contenido):  # D44
                return RedirectResponse(f"/textos?error=numero#grupo-{tipo}", status_code=303)
            with conn:
                conn.execute("INSERT INTO textos (tipo, contenido) VALUES (?, ?)", (tipo, _sin_cr(contenido)))
        return RedirectResponse(f"/textos#grupo-{tipo}", status_code=303)

    @app.post("/textos/{texto_id}")
    def editar_texto(texto_id: int, contenido: str = Form(...), activo: str = Form("0"), conn=Depends(conexion)):
        fila = conn.execute("SELECT tipo FROM textos WHERE id = ?", (texto_id,)).fetchone()
        tipo = fila["tipo"] if fila else ""
        if contenido.strip():
            if _numero_en_publico(tipo, contenido):  # D44
                return RedirectResponse(f"/textos?error=numero#grupo-{tipo}", status_code=303)
            with conn:
                conn.execute("UPDATE textos SET contenido = ?, activo = ? WHERE id = ?",
                             (_sin_cr(contenido), 1 if activo == "1" else 0, texto_id))
        return RedirectResponse(f"/textos#grupo-{tipo}" if tipo else "/textos", status_code=303)

    # ------------------------------------------------------------ ajustes

    @app.get("/ajustes", response_class=HTMLResponse)
    def ver_ajustes(request: Request, conn=Depends(conexion)):
        return pagina(request, "ajustes.html", conn, cfg=config.leer_todo(conn), error=None, guardado=False)

    @app.post("/ajustes", response_class=HTMLResponse)
    async def guardar_ajustes(request: Request, conn=Depends(conexion)):
        form = await request.form()
        cfg = config.leer_todo(conn)
        # Lo que escribió la persona, tal cual: si algo no vale, se le vuelve a enseñar sin perder sus cambios.
        escrito = {
            "landing": form.get("landing", cfg["landing"]).strip(),
            "tope_diario_dm": form.get("tope_diario_dm", str(cfg["tope_diario_dm"])).strip(),
            "palabras_ofensivas": _lineas(form.get("palabras_ofensivas", "\n".join(cfg["palabras_ofensivas"]))),
            "cuentas_equipo": _lineas(form.get("cuentas_equipo", "\n".join(cfg["cuentas_equipo"]))),
            "emails_alerta": _lineas(form.get("emails_alerta", "\n".join(cfg["emails_alerta"]))),
            "modo_prueba": form.get("modo_prueba") == "1",
            "usuarios_prueba": _lineas(form.get("usuarios_prueba", "\n".join(cfg["usuarios_prueba"]))),
            "me_gusta": form.get("me_gusta") == "1",
            "responder_respuestas": form.get("responder_respuestas") == "1",
            "emails_leads": _lineas(form.get("emails_leads", "\n".join(cfg["emails_leads"]))),
            "webhook_leads": form.get("webhook_leads", cfg["webhook_leads"]).strip(),
        }
        try:
            def numero(clave: str, que: str, nota: str = "") -> int:
                """Número entre el mínimo y el máximo de config.RANGOS (auditoría 26 nov: sin máximo, un número
                absurdo dejaba al bot sin atender)."""
                minimo, maximo = config.RANGOS[clave]
                try:
                    valor = int(escrito[clave] or 0)
                except ValueError:
                    raise ValueError(f"{que} tiene que ser un número{nota}.")
                if not minimo <= valor <= maximo:
                    raise ValueError(f"{que} tiene que estar entre {minimo} y {maximo}{nota}.")
                return valor

            nuevos = {**escrito,
                      "tope_diario_dm": numero("tope_diario_dm", "«Máximo de mensajes privados al día»")}
            for correo in nuevos["emails_leads"]:
                if not RE_EMAIL.match(correo):
                    raise ValueError(f"«{correo}» no parece un correo válido (correos para los leads).")
            for clave, valor in nuevos.items():
                config.validar(clave, valor)
        except (ValueError, config.ErrorConfig) as e:
            return pagina(request, "ajustes.html", conn, codigo=400, cfg={**cfg, **escrito}, error=str(e), guardado=False)
        for clave, valor in nuevos.items():
            config.guardar(conn, clave, valor)
        if cfg["modo_prueba"] != nuevos["modo_prueba"]:
            # Qué pasa con lo simulado al quitar el modo de prueba lo decide la fase 2 (estado `simulado`, final).
            with conn:
                conn.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('modo_prueba', ?, ?)",
                             ("modo de prueba " + ("puesto" if nuevos["modo_prueba"] else "quitado"), iso(ahora())))
        return pagina(request, "ajustes.html", conn, cfg=config.leer_todo(conn), error=None, guardado=True)

    # ------------------------------------------------------------ correo de alertas

    def datos_correo(conn: sqlite3.Connection) -> dict:
        d = alertas.datos_smtp()
        otro = bool(d["SMTP_HOST"]) and d["SMTP_HOST"] != GMAIL["SMTP_HOST"]
        return {"correo": d["SMTP_USUARIO"] or "", "proveedor": "otro" if otro else "gmail",
                "servidor": d["SMTP_HOST"] if otro else "", "puerto": d["SMTP_PUERTO"] or "587",
                "clave_guardada": bool(d["SMTP_CONTRASENA"]), "configurado": alertas.correo_configurado(),
                "avisar_a": "\n".join(config.leer(conn, "emails_alerta"))}

    @app.get("/correo", response_class=HTMLResponse)
    def ver_correo(request: Request, conn=Depends(conexion)):
        return pagina(request, "correo.html", conn, f=datos_correo(conn), error=None, listo=None)

    @app.post("/correo", response_class=HTMLResponse)
    async def guardar_correo(request: Request, conn=Depends(conexion)):
        form = await request.form()
        f = {**datos_correo(conn), "correo": form.get("correo", "").strip(), "proveedor": form.get("proveedor", "gmail"),
             "servidor": form.get("servidor", "").strip(), "puerto": form.get("puerto", "587").strip(),
             "avisar_a": form.get("avisar_a", "")}
        clave = form.get("clave", "")
        actuales = alertas.datos_smtp()

        def fallo(texto: str) -> HTMLResponse:
            return pagina(request, "correo.html", conn, codigo=400, f=f, error=texto, listo=None, cambiar=True)

        # 27 nov (decisión del usuario, deshace D30): el cliente configura y cambia el correo él mismo, sin clave.
        if not RE_EMAIL.match(f["correo"]):
            return fallo("Escribe el correo completo, por ejemplo alertas.academia@gmail.com.")
        if f["proveedor"] == "gmail":
            clave = re.sub(r"\s+", "", clave)  # Google la enseña en grupos de 4 con espacios
            if clave and len(clave) != 16:
                return fallo("La contraseña de aplicación de Gmail tiene 16 letras. Cópiala otra vez desde Google.")
            servidor = GMAIL
        else:
            if not f["servidor"]:
                return fallo("Escribe el servidor de correo (te lo da tu proveedor, por ejemplo smtp.tuempresa.com).")
            if not f["puerto"].isdigit():
                return fallo("El puerto es un número (normalmente 587 o 465).")
            servidor = {"SMTP_HOST": f["servidor"], "SMTP_PUERTO": f["puerto"]}
        if not clave:
            if f["clave_guardada"] and f["correo"] == actuales["SMTP_USUARIO"]:
                clave = actuales["SMTP_CONTRASENA"]
            else:
                return fallo("Escribe la contraseña del correo.")
        avisar_a = _lineas(f["avisar_a"]) or [f["correo"]]
        malos = [x for x in avisar_a if not RE_EMAIL.match(x)]
        if malos:
            return fallo(f"Este correo para avisar no está bien escrito: {malos[0]}")

        datos = {**servidor, "SMTP_USUARIO": f["correo"], "SMTP_CONTRASENA": clave, "SMTP_REMITENTE": f["correo"]}
        problema = alertas.probar_correo(datos, avisar_a)
        if problema:
            return fallo(problema)  # no se guarda nada que no funcione
        config.guardar_secretos(datos)
        config.guardar(conn, "emails_alerta", avisar_a)
        alertas.correo_arreglado(conn, ahora())  # correo nuevo y probado: los avisos no esperan por fallos de antes
        return pagina(request, "correo.html", conn, f=datos_correo(conn), error=None, listo=", ".join(avisar_a))

    @app.post("/correo/probar", response_class=HTMLResponse)
    def probar_correo_guardado(request: Request, conn=Depends(conexion)):
        """Vuelve a mandar el correo de prueba con lo ya guardado (sin escribir la contraseña otra vez)."""
        f = datos_correo(conn)
        if not alertas.correo_configurado():
            return pagina(request, "correo.html", conn, codigo=400, f=f, error="Primero configura el correo.", listo=None)
        avisar_a = config.leer(conn, "emails_alerta") or [f["correo"]]
        problema = alertas.probar_correo(alertas.datos_smtp(), avisar_a)
        if problema:
            return pagina(request, "correo.html", conn, codigo=400, f=f, error=problema, listo=None, cambiar=True)
        return pagina(request, "correo.html", conn, f=f, error=None, listo=", ".join(avisar_a))

    # ------------------------------------------------------------ registro

    COLUMNAS_REGISTRO = ("id", "post_id", "nombre", "texto", "estado", "motivo", "intentos", "codigo_error",
                         "ultimo_error", "recibido_en", "actualizado_en")

    def filas_registro(conn: sqlite3.Connection, estado: str | None, limite: int | None = 500) -> list:
        """Filas del Registro (comentarios), lo más reciente arriba."""
        sql = f"SELECT {', '.join('c.' + k for k in COLUMNAS_REGISTRO)}, c.user_id FROM comentarios c"
        params: list = []
        if estado == PENDIENTES:  # quien aún no ha recibido su mensaje, en el orden en que llegó
            sql += f" WHERE c.estado IN {SIN_MENSAJE} ORDER BY c.recibido_en ASC"
        elif estado == ATENDER:  # a quien el bot no pudo escribir: lo más reciente arriba
            # Los mismos 7 días que cuenta Inicio («N personas necesitan atención (últimos 7 días)»).
            sql += f" WHERE {SQL_ATENDER_UNO} AND c.recibido_en >= ? ORDER BY c.recibido_en DESC"
            params.append((ahora() - timedelta(days=7)).isoformat(timespec="seconds"))
        else:
            if estado:
                sql += " WHERE c.estado = ?"
                params.append(estado)
            sql += " ORDER BY c.recibido_en DESC"
        if limite:
            sql += f" LIMIT {int(limite)}"
        return conn.execute(sql, params).fetchall()

    @app.get("/registro", response_class=HTMLResponse)
    def registro(request: Request, estado: str | None = None, conn=Depends(conexion)):
        estados = [f[0] for f in conn.execute("SELECT DISTINCT estado FROM comentarios ORDER BY estado")]
        cfg = config.leer_todo(conn)
        modo = (conn.execute("SELECT modo FROM estado_bot WHERE id = 1").fetchone() or [""])[0]
        espera = ("El bot está en pausa: seguirá cuando pulses «Reanudar»." if cfg["orden_pausa"] or modo == "pausado" else
                  "El bot está apagado: seguirá cuando lo enciendas." if cfg["apagado"] else
                  "El bot está parado o esperando: seguirá cuando vuelva a trabajar." if modo in MODOS_PARADO else "")
        return pagina(request, "registro.html", conn, filas=filas_registro(conn, estado or None), estados=estados,
                      filtro=estado or "", espera_bot=espera)

    @app.get("/registro.csv")
    def registro_csv(estado: str | None = None, conn=Depends(conexion)):
        salida = io.StringIO()
        w = csv.writer(salida, quoting=csv.QUOTE_ALL)  # #31: el «;» no parte celdas
        w.writerow(COLUMNAS_REGISTRO)
        for f in filas_registro(conn, estado or None, limite=None):
            w.writerow([_celda(f[k]) for k in COLUMNAS_REGISTRO])
        return Response("\ufeff" + salida.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="registro-bot.csv"'})

    # ------------------------------------------------------------ leads (§17, D38–D39)

    def filas_leads(conn: sqlite3.Connection, filtro: str, limite: int | None = 1000) -> list[sqlite3.Row]:
        """`limite`: la página enseña los 1000 últimos; el archivo para Excel los lleva todos (limite=None)."""
        donde = {"sin_hablar": " WHERE l.hablado_en IS NULL", "hablados": " WHERE l.hablado_en IS NOT NULL"}.get(filtro, "")
        return conn.execute(
            "SELECT l.*, COALESCE(p.enlace, CASE WHEN l.post_id IS NOT NULL THEN 'https://www.facebook.com/' || l.post_id "
            "END) AS publicacion_url FROM leads l LEFT JOIN publicaciones p ON p.id = l.post_id" + donde +
            " ORDER BY l.creado_en DESC" + (f" LIMIT {int(limite)}" if limite else "")).fetchall()

    @app.get("/leads", response_class=HTMLResponse)
    def ver_leads(request: Request, filtro: str = "", conn=Depends(conexion)):
        from bot import conversacion, leads

        cuentas = {k: conn.execute(sql).fetchone()[0] for k, sql in (
            ("todos", "SELECT COUNT(*) FROM leads"),
            ("sin_hablar", "SELECT COUNT(*) FROM leads WHERE hablado_en IS NULL"),
            ("hablados", "SELECT COUNT(*) FROM leads WHERE hablado_en IS NOT NULL"))}
        personas = conn.execute(
            "SELECT k.*, (SELECT MAX(m.creado_en) FROM mensajes m WHERE m.user_id = k.user_id AND m.de = 'persona') "
            "AS ultimo_mensaje FROM contactos k WHERE k.humano = 1 AND k.telefono IS NULL ORDER BY ultimo_mensaje DESC"
        ).fetchall()
        etapas = {e: n for e, n in conn.execute("SELECT etapa, COUNT(*) FROM contactos GROUP BY etapa")}
        return pagina(request, "leads.html", conn, filas=filas_leads(conn, filtro), filtro=filtro, cuentas=cuentas,
                      personas=personas, etapas=etapas, NOMBRES_ETAPA=conversacion.ETAPAS,
                      legible=leads.telefono_legible, webhook=bool(config.leer(conn, "webhook_leads")))

    @app.post("/leads/{lead_id}/hablado")
    def lead_hablado(lead_id: int, vendedor: str = Form(""), conn=Depends(conexion)):
        from bot import leads

        leads.marcar_hablado(conn, lead_id, vendedor, ahora())
        return RedirectResponse("/leads?hecho=hablado", status_code=303)

    @app.post("/leads/persona/{user_id}/devolver")
    def devolver_al_bot(user_id: str, conn=Depends(conexion)):
        """La persona que pasó a manos del equipo vuelve a recibir respuestas automáticas."""
        with conn:
            conn.execute("UPDATE contactos SET humano = 0, humano_motivo = NULL, respuestas_auto = 0 WHERE user_id = ?",
                         (user_id,))
        return RedirectResponse("/leads", status_code=303)

    @app.post("/leads/persona/{user_id}/atendida")
    def persona_atendida(user_id: str, conn=Depends(conexion)):
        """El equipo ya le contestó: sale de la lista (el bot sigue sin contestarle)."""
        with conn:
            conn.execute("UPDATE contactos SET humano_motivo = NULL, humano = 2 WHERE user_id = ?", (user_id,))
        return RedirectResponse("/leads", status_code=303)

    @app.get("/leads.csv")
    def leads_csv(filtro: str = "", conn=Depends(conexion)):
        salida = io.StringIO()
        w = csv.writer(salida, quoting=csv.QUOTE_ALL)  # #31: el «;» no parte celdas
        campos = ("creado_en", "usuario", "user_id", "telefono", "publicacion_url", "hablado_en", "vendedor")
        w.writerow(["fecha", "nombre_facebook", "id_facebook", "telefono", "publicacion", "ya_hablado", "vendedor"])
        for f in filas_leads(conn, filtro, limite=None):
            w.writerow([_celda(f[k]) for k in campos])
        return Response("\ufeff" + salida.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="leads-bot.csv"'})

    # ------------------------------------------------------------ publicaciones (la rehace la fase 3)

    @app.get("/publicaciones", response_class=HTMLResponse)
    def publicaciones(request: Request, conn=Depends(conexion)):
        filas = conn.execute(
            "SELECT p.*, (SELECT COUNT(*) FROM comentarios c WHERE c.post_id = p.id) AS comentarios "
            "FROM publicaciones p ORDER BY p.primera_vez DESC, p.id DESC LIMIT 500"
        ).fetchall()
        return pagina(request, "publicaciones.html", conn, filas=filas)

    # ------------------------------------------------------------ usuarios (PLAN-PANEL-ADMIN A1)

    def solo_admin(request: Request) -> usuarios.Usuario:
        u = request.state.usuario  # el middleware ya comprobó que es Dueño o Soporte (RUTAS_ADMIN)
        assert u.es_admin
        return u

    def ver_usuarios_(request: Request, conn: sqlite3.Connection, codigo: int = 200, **datos) -> HTMLResponse:
        return pagina(request, "usuarios.html", conn, codigo=codigo, lista=usuarios.todos(conn), roles=usuarios.ROLES,
                      yo=request.state.usuario, min_clave=usuarios.MIN_CLAVE,
                      **{"error": None, "hecho": request.query_params.get("hecho", ""), **datos})

    @app.get("/usuarios", response_class=HTMLResponse)
    def ver_usuarios(request: Request, conn=Depends(conexion)):
        solo_admin(request)
        return ver_usuarios_(request, conn)

    @app.post("/usuarios/nuevo", response_class=HTMLResponse)
    def usuario_nuevo(request: Request, nombre: str = Form(""), rol: str = Form(""), clave: str = Form(""),
                      conn=Depends(conexion)):
        solo_admin(request)
        try:
            u = usuarios.crear(conn, nombre, rol, clave, ahora())
        except usuarios.ErrorUsuario as e:
            return ver_usuarios_(request, conn, codigo=400, error=str(e), escrito={"nombre": nombre, "rol": rol})
        return RedirectResponse(f"/usuarios?hecho=creado-{u.id}", status_code=303)

    # Antes que /usuarios/{uid}, que si no se quedaría con esta ruta.
    @app.post("/usuarios/cerrar-sesiones")
    def cerrar_sesiones(request: Request):
        """Solo el dueño: cambia la clave de las sesiones (PANEL_SESION), así se cierra el panel en todos los
        navegadores, de todos los usuarios (p. ej. si se pierde un portátil con el panel abierto). Las contraseñas no
        cambian. El dueño sigue dentro en este navegador: se le da una sesión nueva."""
        yo = solo_admin(request)
        if yo.rol != "dueno":
            return Response("Solo el dueño de la cuenta puede cerrar todas las sesiones.", status_code=403,
                            media_type="text/plain; charset=utf-8")
        config.guardar_secretos({"PANEL_SESION": secrets.token_hex(32)})
        return abrir_sesion(RedirectResponse("/usuarios?hecho=sesiones", status_code=303), yo)

    @app.post("/usuarios/{uid}", response_class=HTMLResponse)
    def usuario_cambiar(request: Request, uid: int, rol: str = Form(""), clave: str = Form(""), conn=Depends(conexion)):
        solo_admin(request)
        try:
            usuarios.cambiar(conn, uid, rol=rol or None, clave=clave or None)
        except usuarios.ErrorUsuario as e:
            return ver_usuarios_(request, conn, codigo=400, error=str(e))
        return RedirectResponse(f"/usuarios?hecho=cambiado-{uid}", status_code=303)

    @app.post("/usuarios/{uid}/baja", response_class=HTMLResponse)
    def usuario_baja(request: Request, uid: int, conn=Depends(conexion)):
        yo = solo_admin(request)
        try:
            usuarios.dar_de_baja(conn, uid, yo.id)
        except usuarios.ErrorUsuario as e:
            return ver_usuarios_(request, conn, codigo=400, error=str(e))
        return RedirectResponse(f"/usuarios?hecho=baja-{uid}", status_code=303)

    # ------------------------------------------------------------ administración (PLAN-PANEL-ADMIN A3)

    def _filtros(request: Request) -> dict:
        q = request.query_params
        try:
            dias = min(max(int(q.get("dias", "7")), 1), 180)
        except ValueError:
            dias = 7
        return {"origen": q.get("origen", "") if q.get("origen", "") in ("", "panel", "bot") else "",
                "nivel": q.get("nivel", "") if q.get("nivel", "") in admin.NIVELES else "",
                "quien": q.get("quien", "")[:40], "buscar": q.get("buscar", "")[:100], "dias": dias}

    @app.get("/admin", response_class=HTMLResponse)
    def ver_admin(request: Request, ver: str = "linea", conn=Depends(conexion)):
        solo_admin(request)
        ver = ver if ver in admin.PESTANAS else "linea"
        momento, f = ahora(), _filtros(request)
        datos: dict = {"ver": ver, "pestanas": admin.PESTANAS, "f": f, "niveles": admin.NIVELES,
                       "tono_nivel": admin.TONO_NIVEL, "salud": admin.salud(conn, momento), "nombres_rol": usuarios.ROLES}
        if ver == "linea":
            datos.update(filas=admin.linea(conn, momento, **f), quienes=admin.quienes(conn))
        elif ver == "errores":
            datos.update(de_eventos=admin.errores_de_eventos(conn, momento, f["dias"]),
                         de_logs=admin.errores_de_logs(admin.carpeta_logs(), momento, f["dias"]),
                         finales=admin.finales_de_errores(admin.carpeta_logs()))
        elif ver == "meta":
            datos.update(avisos=admin.avisos_meta(conn, momento, max(f["dias"], 30)))
        elif ver == "accesos":
            datos.update(accesos=admin.accesos(conn, momento, max(f["dias"], 30)), lista=usuarios.todos(conn),
                         roles=usuarios.ROLES)
        elif ver == "salud":
            datos.update(central=telemetria.estado(conn), central_error=None, central_hecho=request.query_params.get("central"))
        return pagina(request, "admin.html", conn, **datos)

    # ------------------------------------------------------------ servidor central de soporte (A4)

    def _salud_con(request: Request, conn: sqlite3.Connection, codigo: int = 200, **extra) -> HTMLResponse:
        momento = ahora()
        datos = {"ver": "salud", "pestanas": admin.PESTANAS, "f": _filtros(request), "niveles": admin.NIVELES,
                 "tono_nivel": admin.TONO_NIVEL, "salud": admin.salud(conn, momento), "nombres_rol": usuarios.ROLES,
                 "central": telemetria.estado(conn), "central_error": None, "central_hecho": None, **extra}
        return pagina(request, "admin.html", conn, codigo=codigo, **datos)

    @app.post("/admin/central/conectar", response_class=HTMLResponse)
    def central_conectar(request: Request, url: str = Form(""), codigo: str = Form(""), clave_soporte: str = Form(""),
                         conn=Depends(conexion)):
        """Solo soporte (pide su clave): da de alta esta instalación en el servidor central con un código de un solo
        uso. Desde entonces el panel le manda los eventos, la auditoría, un latido y el resumen diario."""
        solo_admin(request)
        if not config.clave_soporte_correcta(clave_soporte):
            return RedirectResponse("/admin?ver=salud&central=clave", status_code=303)
        try:
            telemetria.conectar(conn, url, codigo, ahora())
        except telemetria.ErrorCentral as e:
            return _salud_con(request, conn, codigo=400, central_error=str(e))
        telemetria.enviar_si_toca(conn, ahora())  # el primer latido ya, para verla en el panel central
        return _salud_con(request, conn, central_hecho="conectada")

    @app.post("/admin/central/desconectar")
    def central_desconectar(request: Request, clave_soporte: str = Form(""), conn=Depends(conexion)):
        solo_admin(request)
        if not config.clave_soporte_correcta(clave_soporte):
            return RedirectResponse("/admin?ver=salud&central=clave", status_code=303)
        telemetria.desconectar(conn)
        return RedirectResponse("/admin?ver=salud&central=desconectada", status_code=303)

    @app.post("/admin/central/interruptor")
    def central_interruptor(request: Request, activar: str = Form("1"), clave_soporte: str = Form(""),
                            conn=Depends(conexion)):
        solo_admin(request)
        if not config.clave_soporte_correcta(clave_soporte):
            return RedirectResponse("/admin?ver=salud&central=clave", status_code=303)
        config.guardar(conn, "telemetria", activar == "1")
        return RedirectResponse("/admin?ver=salud&central=" + ("encendido" if activar == "1" else "apagado"),
                                status_code=303)

    @app.get("/admin/linea.csv")
    def admin_csv(request: Request, conn=Depends(conexion)):
        solo_admin(request)
        salida = io.StringIO()
        w = csv.writer(salida, quoting=csv.QUOTE_ALL)  # #31: el «;» no parte celdas
        w.writerow(["cuando", "origen", "quien", "rol", "que", "nivel", "detalle", "cambios", "ip"])
        for r in admin.linea(conn, ahora(), **_filtros(request)):
            w.writerow([_celda(x) for x in (r["cuando"], r["origen"], r["quien"], r["rol"], r["que"], r["nivel"],
                                            r["detalle"], " | ".join(f"{k}: {a} → {b}" for k, a, b in r["cambios"]),
                                            r["ip"])])
        return Response("\ufeff" + salida.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="administracion.csv"'})

    return app


def _informar_a_soporte(conn) -> None:
    """A4: lo nuevo, al servidor central (si la instalación está conectada). Nunca para el vigilante."""
    try:
        telemetria.enviar_si_toca(conn, ahora())
    except Exception:  # noqa: BLE001
        log.exception("Fallo al informar al servidor de soporte")


def _vigilante() -> None:
    """Hilo del panel: cada minuto revisa latido del bot, cola grande y resumen diario (§8)."""
    import threading

    from bot import alertas

    def bucle():
        while True:
            try:  # nada puede parar este hilo: sin él no sale ningún correo de aviso (y nadie lo notaría)
                conn = db.conectar()
                try:
                    alertas.vigilar_una_vez(conn, ahora())
                    _informar_a_soporte(conn)
                finally:
                    conn.close()
            except Exception:  # noqa: BLE001 — p. ej. «database is locked» o disco lleno: se reintenta en 1 min
                log.exception("Fallo en el vigilante de alertas del panel")
            threading.Event().wait(60)

    threading.Thread(target=bucle, name="vigilante", daemon=True).start()


def arrancar(host: str = HOST, puerto: int = PUERTO) -> None:
    import uvicorn

    db.preparar().close()
    _vigilante()
    uvicorn.run(crear_app(), host=host, port=puerto, log_level="warning")
