"""Esta instalación informa al servidor central de soporte (copiado del bot de TikTok; PLAN-PANEL-ADMIN A4).

Lo llama el hilo vigilante del panel cada minuto (el panel sigue vivo aunque el bot esté parado). En vez de una cola
aparte, se lleva un cursor por tabla en `telemetria` (último `eventos.id` y `auditoria.id` enviados): sin internet
el cursor no avanza y se reenvía después; el servidor descarta los repetidos (instalación + origen + id_local).

Qué sale: los eventos del bot, la auditoría del panel, un latido cada 5 minutos y el resumen diario. Antes de salir,
todo el texto pasa por `Anonimizador` (fase 5):
- los nombres de Facebook («Nombre Apellido», con espacios) y los identificadores (PSID, from.id, comment_id, post_id)
  que el bot conoce pasan a un código estable `@#` + 8 caracteres (HMAC con una sal propia de la instalación, que
  nunca sale: el central puede contar sin saber quién es, ni probar nombres o teléfonos para adivinarlo);
- cualquier otro número largo (6 cifras o más: ids que el bot aún no conocía) también pasa a código;
- los comentarios y los mensajes que el bot tiene guardados se cambian por «[texto]»;
- los teléfonos, por «[número]», y los @usuario, por su código.
Los códigos de error de Meta (code=…, subcode=…, «(100/33)») se dejan a la vista: hacen falta para el diagnóstico.
Nunca salen mensajes, comentarios, nombres, ids de Facebook, teléfonos, contraseñas ni cookies.

Perfil personal (DISENO-PERFIL §2.6 y §6.5): si el perfil se usa, el latido lleva `datos.perfil` = {modo, cola,
dm_24h, pc_conectada} (solo cifras y estados) y las cifras de arriba (`cola`, `dm_24h`) son solo de la Página. Si no
se usa, el latido es el de siempre. Los eventos `perfil_*` salen como los demás, con `datos.plataforma`.

Se activa desde Administración › Salud con la dirección del servidor y un código de alta de un solo uso. La clave que
devuelve el servidor se guarda en el `.env` (nunca en la base ni en git). Interruptor `telemetria` en la config.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets
import sqlite3
import urllib.error
import urllib.request
import uuid
from datetime import datetime, time, timedelta
from urllib.parse import urlsplit

import bot
from bot import alertas, config, db
from bot.canal import PAGINA, PERFIL
from bot.ritmo import ZONA, iso
from panel import admin

log = logging.getLogger("bot.telemetria")

LOTE = 200  # eventos por tabla en cada envío
CADA_LATIDO = timedelta(minutes=5)
HORA_RESUMEN = time(9, 0)  # como el correo de resumen (hora de Utah)
TIEMPO = 15  # segundos de espera por petición
PRODUCTO = "facebook"  # para distinguir en el central las instalaciones de Facebook de las de TikTok
_USUARIO = re.compile(r"@([\w.]+)")
# Modos del latido (CONTRATOS §5). Lo que no sea uno de estos se traduce (TikTok, «apagado» del panel…).
MODOS = ("activo", "pausado", "parado_revision", "token_invalido", "limite_meta")
_MODO_EQUIVALENTE = {"apagado": "pausado", "frenado": "limite_meta", "sesion_cerrada": "token_invalido"}
# Modos del perfil (fila 2 de `estado_bot`) con los nombres que el central ya entiende del bot de TikTok.
MODOS_PERFIL = ("activo", "descansando", "pausado", "frenado", "parado_revision", "sesion_cerrada", "apagado",
                "sin_internet", "sin_senal", "falta_configurar")
_MODO_PERFIL_EQUIVALENTE = {"sin_computadora": "falta_configurar", "computadora_desconectada": "sin_senal",
                            "sin_internet_pc": "sin_internet", "actualizar_computadora": "parado_revision",
                            "computadora_con_problemas": "parado_revision", "ventana_sesion_abierta": "pausado"}
# Nivel de los eventos del perfil que el panel aún no conoce (`admin.EVENTOS` manda si los conoce).
NIVEL_PERFIL = {"perfil_caida": "aviso", "perfil_frenado": "aviso", "perfil_autoprueba": "aviso",
                "perfil_sin_id": "aviso", "perfil_sesion": "critico", "perfil_revision": "critico"}
# Códigos de error de Meta que se dejan a la vista (si no, el subcódigo de 7 cifras parecería un teléfono).
_CODIGOS_META = re.compile(r"\b(?:status|code|subcode)=\d+|\(\d{1,6}/\d{1,8}\)")
# Palabras de un nombre: letras, números, guion, apóstrofo y puntos internos («J.R.», «ana.lopez»).
_PALABRA = re.compile(r"[\w'’-]+(?:\.[\w'’-]+)*")
# Identificadores de Facebook: 6 cifras o más, o «123_456» (post_id, comment_id).
_ID = re.compile(r"(?<![\w])\d+_\d+(?:_\d+)*(?![\w])|(?<![\w#])\d{6,}(?![\w])")
MAX_PALABRAS_NOMBRE = 5
MIN_TEXTO = 6  # comentarios y mensajes más cortos no se buscan (serían palabras sueltas como «info»)
DIAS_TEXTOS = 30  # comentarios y mensajes que se buscan en lo que sale (los eventos que salen son de estos días)


class ErrorCentral(RuntimeError):
    """Algo falló al hablar con el servidor central; el texto es para quien lo ve en el panel."""


# ---------------------------------------------------------------- estado (tabla telemetria)


def _leer(conn: sqlite3.Connection, clave: str, defecto: str | None = None) -> str | None:
    fila = conn.execute("SELECT valor FROM telemetria WHERE clave = ?", (clave,)).fetchone()
    return fila[0] if fila else defecto


def _guardar(conn: sqlite3.Connection, valores: dict[str, str | None]) -> None:
    with db.junto(conn):
        for clave, valor in valores.items():
            if valor is None:
                conn.execute("DELETE FROM telemetria WHERE clave = ?", (clave,))
            else:
                conn.execute("INSERT INTO telemetria (clave, valor) VALUES (?, ?) "
                             "ON CONFLICT(clave) DO UPDATE SET valor = excluded.valor", (clave, str(valor)))


def _datos_conexion() -> tuple[str, str, str] | None:
    s = config.cargar_secretos()
    url, clave, instalacion = s.get("CENTRAL_URL"), s.get("CENTRAL_CLAVE"), s.get("INSTALACION_ID")
    return (url.rstrip("/"), clave, instalacion) if url and clave and instalacion else None


def estado(conn: sqlite3.Connection) -> dict:
    """Para Administración › Salud."""
    datos = _datos_conexion()
    pendientes = 0
    if datos:
        pendientes = (conn.execute("SELECT COUNT(*) FROM eventos WHERE id > ?", (int(_leer(conn, "eventos", "0")),))
                      .fetchone()[0]
                      + conn.execute("SELECT COUNT(*) FROM auditoria WHERE id > ?",
                                     (int(_leer(conn, "auditoria", "0")),)).fetchone()[0])
    return {"conectada": datos is not None, "activa": bool(config.leer(conn, "telemetria")),
            "url": datos[0] if datos else None, "instalacion": datos[2] if datos else None,
            "ultimo_ok": _leer(conn, "ultimo_ok"), "ultimo_error": _leer(conn, "ultimo_error"),
            "ultimo_rechazo": _leer(conn, "ultimo_rechazo"), "pendientes": pendientes}


# ---------------------------------------------------------------- HTTP


def motivo_url(url: str) -> str | None:
    """Solo https:// (los datos salen del ordenador). http:// únicamente para un servidor en este mismo ordenador."""
    try:
        partes = urlsplit(url.strip())
    except ValueError:
        partes = None
    if not partes or not partes.hostname:
        return "la dirección del servidor de soporte tiene que empezar por https://"
    if partes.scheme == "https":
        return None
    if partes.scheme == "http" and partes.hostname in ("127.0.0.1", "localhost", "::1"):
        return None
    return "la dirección del servidor de soporte tiene que empezar por https://"


def _post(url: str, cuerpo: dict, cabeceras: dict[str, str] | None = None) -> tuple[int, dict]:
    datos = json.dumps(cuerpo, ensure_ascii=False).encode()
    peticion = urllib.request.Request(url, data=datos, method="POST", headers={
        "Content-Type": "application/json", "User-Agent": f"bot-facebook/{bot.__version__}", **(cabeceras or {})})
    try:
        with urllib.request.urlopen(peticion, timeout=TIEMPO) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ErrorCentral(f"no se pudo conectar con el servidor de soporte ({getattr(e, 'reason', e)})") from e


def conectar(conn: sqlite3.Connection, url: str, codigo: str, ahora: datetime) -> None:
    """Da de alta esta instalación con el código de un solo uso del panel central. Guarda la clave en el `.env`."""
    url = url.strip().rstrip("/")
    if motivo := motivo_url(url):
        raise ErrorCentral(motivo)
    instalacion = config.cargar_secretos().get("INSTALACION_ID") or str(uuid.uuid4())
    pagina = config.cargar_secretos().get("META_PAGE_ID")
    import platform

    codigo_http, respuesta = _post(f"{url}/api/v1/registro", {
        "codigo": codigo.strip(), "instalacion_id": instalacion,
        "nombre": f"Página {pagina}" if pagina else "sin Página", "producto": PRODUCTO,
        "version": bot.__version__, "sistema": f"{platform.system()} {platform.release()}"})
    if codigo_http != 200 or not respuesta.get("clave"):
        raise ErrorCentral("el servidor de soporte no aceptó el código de alta (¿está mal escrito, caducado o ya "
                           f"usado?). Respuesta: {codigo_http}")
    config.guardar_secretos({"CENTRAL_URL": url, "CENTRAL_CLAVE": respuesta["clave"], "INSTALACION_ID": instalacion})
    _guardar(conn, {"conectada_en": iso(ahora), "ultimo_error": None})
    log.info("Instalación conectada al servidor de soporte (%s)", url)


def desconectar(conn: sqlite3.Connection) -> None:
    config.guardar_secretos({"CENTRAL_URL": "", "CENTRAL_CLAVE": ""})
    _guardar(conn, {"ultimo_error": None})


# ---------------------------------------------------------------- qué se envía


def _normal(nombre: str) -> str:
    """«  Ana  López » → «ana lópez» (las mismas palabras que se buscan en el texto)."""
    return " ".join(_PALABRA.findall(str(nombre).lstrip("@"))).lower()


class Anonimizador:
    """Quita de un texto lo que identifica a una persona (ver la cabecera del módulo). `nombres`: nombres de Facebook e
    identificadores que el bot conoce; `textos`: comentarios y mensajes guardados; `sal`: secreta de la instalación."""

    def __init__(self, sal: str = "", nombres=(), textos=()):
        self.sal = sal.encode()
        self.nombres = {n for n in (_normal(x) for x in nombres if x) if len(n) >= 3}
        self.textos = sorted({t.strip() for t in textos if t and len(t.strip()) >= MIN_TEXTO}, key=len, reverse=True)

    def codigo(self, valor: str) -> str:
        valor = valor.lower()
        if self.sal:
            return "@#" + hmac.new(self.sal, valor.encode(), hashlib.sha256).hexdigest()[:8]
        return "@#" + hashlib.sha256(valor.encode()).hexdigest()[:8]

    def _sin_textos(self, texto: str) -> str:
        for t in self.textos:
            if t in texto:
                texto = texto.replace(t, "[texto]")
                continue
            if len(t) > 30 and (pos := texto.find(t[:30])) >= 0:  # el comentario recortado: hasta donde coincida
                fin = pos + 30
                while fin < len(texto) and fin - pos < len(t) and texto[fin] == t[fin - pos]:
                    fin += 1
                texto = texto[:pos] + "[texto]" + texto[fin:]
        return texto

    def _sin_nombres(self, texto: str) -> str:
        if not self.nombres:
            return texto
        fichas = list(_PALABRA.finditer(texto))
        trozos, ultimo, i = [], 0, 0
        while i < len(fichas):
            for n in range(min(MAX_PALABRAS_NOMBRE, len(fichas) - i), 0, -1):
                candidato = " ".join(f.group(0) for f in fichas[i:i + n]).lower()
                if candidato in self.nombres:
                    trozos += [texto[ultimo:fichas[i].start()], self.codigo(candidato)]
                    ultimo, i = fichas[i + n - 1].end(), i + n
                    break
            else:
                i += 1
        return "".join(trozos) + texto[ultimo:]

    def __call__(self, texto: str | None, cuenta: str = "") -> str:
        texto = texto or ""
        guardados: list[str] = []

        def apartar(m: re.Match) -> str:
            guardados.append(m.group(0))
            return f"\x00{len(guardados) - 1}\x00"

        texto = _CODIGOS_META.sub(apartar, texto)
        texto = self._sin_textos(texto)
        texto = self._sin_nombres(texto)
        texto = _ID.sub(lambda m: self.codigo(m.group(0)), texto)
        texto = alertas.sin_telefonos(texto)
        propia = cuenta.strip().lstrip("@").lower()

        def cambiar(m: re.Match) -> str:
            nombre = m.group(1).rstrip(".").lower()
            if nombre == propia or m.group(0).startswith("@#"):
                return m.group(0)
            return self.codigo(nombre)
        texto = _USUARIO.sub(cambiar, texto)
        return re.sub("\x00(\\d+)\x00", lambda m: guardados[int(m.group(1))], texto)

    def datos(self, valor):
        if isinstance(valor, str):
            return self(valor)
        if isinstance(valor, list):
            return [self.datos(v) for v in valor]
        if isinstance(valor, dict):
            return {k: self.datos(v) for k, v in valor.items()}
        return valor


def _sal(conn: sqlite3.Connection) -> str:
    """Sal secreta de esta instalación para los códigos (se crea una vez; nunca sale de aquí)."""
    sal = _leer(conn, "sal")
    if not sal:
        sal = secrets.token_hex(16)
        _guardar(conn, {"sal": sal})
    return sal


def anonimizador(conn: sqlite3.Connection, ahora: datetime | None = None) -> Anonimizador:
    """Con lo que el bot sabe de las personas: nombres e ids (contactos, comentarios, leads, mensajes, usuarios de
    prueba y cuentas del equipo) y los comentarios y mensajes de los últimos DIAS_TEXTOS días."""
    nombres: set[str] = set()
    consultas = ("SELECT user_id, usuario, nombre FROM contactos",
                 "SELECT id, user_id, nombre FROM comentarios",
                 "SELECT user_id, usuario, nombre FROM leads",
                 "SELECT DISTINCT user_id, NULL, NULL FROM mensajes",
                 "SELECT id, NULL, NULL FROM publicaciones")
    for sql in consultas:
        for fila in conn.execute(sql):
            nombres.update(str(v) for v in fila if v)
    for clave in ("usuarios_prueba", "perfil_usuarios_prueba", "cuentas_equipo"):
        nombres.update(str(v) for v in (config.leer(conn, clave) or []))
    # Ids del perfil («perfil:123», «perfil:u:ana.lopez»): también el número o el alias sueltos.
    nombres.update(n.removeprefix("perfil:").removeprefix("u:") for n in list(nombres) if n.startswith("perfil:"))
    desde = iso((ahora or datetime.now(ZONA)) - timedelta(days=DIAS_TEXTOS))
    textos = [f[0] for f in conn.execute("SELECT texto FROM comentarios WHERE recibido_en >= ?", (desde,))]
    textos += [f[0] for f in conn.execute("SELECT texto FROM mensajes WHERE creado_en >= ?", (desde,))]
    textos += [f[0] for f in conn.execute("SELECT telefono FROM leads WHERE telefono IS NOT NULL")]
    return Anonimizador(_sal(conn), nombres, textos)


_POR_DEFECTO = Anonimizador()


def anonimo(texto: str | None, cuenta: str, an: Anonimizador | None = None) -> str:
    """Sin teléfonos ni números largos, y con los @usuario (y, con `an`, los nombres e ids conocidos) cambiados por un
    código estable (la cuenta propia se ve)."""
    return (an or _POR_DEFECTO)(texto, cuenta)


def _anon_datos(valor, cuenta: str, an: Anonimizador | None = None):
    return (an or _POR_DEFECTO).datos(valor)


def modo_latido(modo: str | None, apagado: bool = False) -> str:
    """El modo que entiende el central (CONTRATOS §5): activo, pausado, parado_revision, token_invalido o limite_meta.
    Uno desconocido sale como parado_revision (mejor que alguien lo mire que darlo por bueno)."""
    if apagado:
        return "pausado"
    modo = _MODO_EQUIVALENTE.get(modo or "", modo or "")
    return modo if modo in MODOS else "parado_revision"


def modo_perfil(modo: str | None, apagado: bool = False) -> str:
    """El modo del perfil con un nombre que el central ya entiende (los de TikTok). Uno desconocido sale como
    parado_revision."""
    if apagado:
        return "apagado"
    modo = _MODO_PERFIL_EQUIVALENTE.get(modo or "", modo or "")
    return modo if modo in MODOS_PERFIL else "parado_revision"


def _nivel(tipo: str) -> str:
    if tipo.startswith("perfil_") and tipo not in admin.EVENTOS:
        return NIVEL_PERFIL.get(tipo, "info")
    return admin.nivel_evento(tipo)


def _datos_evento(e: sqlite3.Row) -> dict:
    datos = {"nombre": admin.nombre_evento(e["tipo"]), "con_captura": bool(e["captura"])}
    if e["plataforma"] == PERFIL.plataforma:
        datos["plataforma"] = PERFIL.plataforma  # el de la Página sigue igual que antes
    return datos


def _del_bot(conn: sqlite3.Connection, desde: int, cuenta: str, an: Anonimizador | None = None) -> list[dict]:
    return [{"origen": "bot", "id_local": e["id"], "tipo": e["tipo"], "nivel": _nivel(e["tipo"]),
             "detalle": anonimo(e["detalle"], cuenta, an)[:1000], "creado_en": e["creado_en"], "datos": _datos_evento(e)}
            for e in conn.execute("SELECT * FROM eventos WHERE id > ? ORDER BY id LIMIT ?", (desde, LOTE))]


def _del_panel(conn: sqlite3.Connection, desde: int, cuenta: str, an: Anonimizador | None = None) -> list[dict]:
    filas = []
    # Auditoría 1 dic (B4): al fallar la contraseña, «usuario» es lo que se escribió en la casilla (a veces la propia
    # contraseña). Sale tal cual solo si es un usuario del panel o una marca como «(desconocido)»; si no, su código.
    del_panel = {str(f[0]).casefold() for f in conn.execute("SELECT nombre FROM usuarios")}
    for a in conn.execute("SELECT * FROM auditoria WHERE id > ? ORDER BY id LIMIT ?", (desde, LOTE)):
        usuario = a["usuario"] or ""
        if (a["usuario_id"] is None and usuario.casefold() not in del_panel
                and not (usuario.startswith("(") and usuario.endswith(")"))):
            usuario = (an or _POR_DEFECTO).codigo(usuario)
        try:
            cambios = json.loads(a["cambios"]) if a["cambios"] else {}
        except ValueError:
            cambios = {}
        filas.append({
            "origen": "panel", "id_local": a["id"], "tipo": a["accion"],
            "nivel": "aviso" if admin._PANEL_AVISO.match(a["accion"]) else "info",
            "detalle": anonimo(admin._datos_legibles(a["datos"]), cuenta, an)[:1000], "creado_en": a["creado_en"],
            "datos": {"usuario": usuario, "rol": a["rol"], "ruta": anonimo(a["ruta"], cuenta, an),
                      "objeto": anonimo(a["objeto"], cuenta, an) if a["objeto"] else None,
                      "cambios": _anon_datos(cambios, cuenta, an)}})
    return filas


def _cuentas(conn: sqlite3.Connection, plataforma: str, ahora: datetime) -> tuple[int, int]:
    """Cola y DMs de las últimas 24 h de un canal."""
    cola = conn.execute("SELECT COUNT(*) FROM comentarios WHERE estado IN ('pendiente', 'reintentar') "
                        "AND plataforma = ?", (plataforma,)).fetchone()[0]
    dm = conn.execute("SELECT COUNT(*) FROM acciones WHERE tipo = 'dm' AND resultado = 'ok' AND hecho_en >= ? "
                      "AND plataforma = ?", (iso(ahora - timedelta(hours=24)), plataforma)).fetchone()[0]
    return cola, dm


def datos_perfil(conn: sqlite3.Connection, ahora: datetime) -> dict | None:
    """`datos.perfil` del latido: solo cifras y estados (sin nombres, ids, teléfonos ni textos). None si el perfil
    no se usa (ni computadora vinculada ni filas del perfil)."""
    if not alertas.perfil_en_uso(conn):
        return None
    from bot.perfil import computadora

    fila = conn.execute("SELECT modo FROM estado_bot WHERE id = ?", (PERFIL.fila_estado,)).fetchone()
    cola, dm = _cuentas(conn, PERFIL.plataforma, ahora)
    return {"modo": modo_perfil(fila["modo"] if fila else None, bool(config.leer(conn, "perfil_apagado"))),
            "cola": cola, "dm_24h": dm, "pc_conectada": computadora.estado(conn, ahora) == "conectada"}


def _latido(conn: sqlite3.Connection, ahora: datetime, an: Anonimizador | None = None) -> dict:
    s = admin.salud(conn, ahora)
    mensaje = anonimo(s["mensaje"], "", an)[:300]
    apagado = bool(config.leer(conn, "apagado"))
    perfil = datos_perfil(conn, ahora)
    if perfil is not None:  # con perfil, las cifras de arriba son solo de la Página (sin él, salen iguales)
        s = {**s}
        s["cola"], s["dm_24h"] = _cuentas(conn, PAGINA.plataforma, ahora)
    return {"origen": "latido", "id_local": int(ahora.timestamp() // 60), "tipo": "latido", "nivel": "info",
            "detalle": mensaje, "creado_en": iso(ahora),
            "datos": {"modo": modo_latido(s["modo"], apagado), "apagado": apagado,
                      "pausa_pedida": bool(config.leer(conn, "orden_pausa")),
                      "mensaje": mensaje, "ultimo_latido_bot": s["latido"],
                      "sin_latido_bot": s["sin_latido"], "frenado_hasta": s["frenado_hasta"],
                      "nivel_ritmo": s["nivel_ritmo"], "cola": s["cola"], "dm_24h": s["dm_24h"],
                      "acciones_24h": s["acciones_24h"], "errores_24h": s["errores_24h"],
                      "modo_prueba": bool(config.leer(conn, "modo_prueba")), "version": s["version"],
                      "esquema": s["esquema"], "sistema": s["sistema"], "disco": s["disco"],
                      "poco_disco": s["poco_disco"], **({"perfil": perfil} if perfil is not None else {})}}


def _resumen(conn: sqlite3.Connection, ahora: datetime, cuenta: str, an: Anonimizador | None = None) -> dict | None:
    local = ahora.astimezone(ZONA)
    dia = local.date().isoformat()
    if local.time() < HORA_RESUMEN or _leer(conn, "resumen_dia") == dia:
        return None
    asunto, cuerpo = alertas.texto_resumen(conn, ahora)
    return {"origen": "resumen", "id_local": int(local.date().strftime("%Y%m%d")), "tipo": "resumen", "nivel": "info",
            "detalle": anonimo(asunto, cuenta, an), "creado_en": iso(ahora), "datos": {"texto": anonimo(cuerpo, cuenta, an)}}


# ---------------------------------------------------------------- envío


def enviar_si_toca(conn: sqlite3.Connection, ahora: datetime) -> dict | None:
    """Manda lo nuevo. None si no hay nada que mandar (sin conectar, apagado o nada nuevo); si no, {ok, error}."""
    datos = _datos_conexion()
    if not datos or not config.leer(conn, "telemetria"):
        return None
    url, clave, instalacion = datos
    cuenta = ""  # en Facebook no hay @cuenta propia que dejar a la vista
    cur_eventos, cur_auditoria = int(_leer(conn, "eventos", "0")), int(_leer(conn, "auditoria", "0"))
    an = anonimizador(conn, ahora)  # fase 5: nombres e ids de Facebook, comentarios y mensajes fuera
    lote = _del_bot(conn, cur_eventos, cuenta, an) + _del_panel(conn, cur_auditoria, cuenta, an)
    ultimo_latido = _leer(conn, "ultimo_latido")
    if not ultimo_latido or ahora - datetime.fromisoformat(ultimo_latido) >= CADA_LATIDO:
        lote.append(_latido(conn, ahora, an))
    resumen = _resumen(conn, ahora, cuenta, an)
    if resumen:
        lote.append(resumen)
    if not lote:
        return None
    try:
        codigo, respuesta = _post(f"{url}/api/v1/eventos", {"enviado_en": iso(ahora), "eventos": lote},
                                  {"Authorization": f"Bearer {clave}", "X-Instalacion": instalacion})
        if codigo == 401:
            raise ErrorCentral("el servidor de soporte no acepta la clave de esta instalación: hay que volver a "
                               "conectarla con un código de alta nuevo")
        if codigo != 200:
            raise ErrorCentral(f"el servidor de soporte respondió {codigo}")
    except ErrorCentral as e:
        _guardar(conn, {"ultimo_error": f"{iso(ahora)} {e}"[:500]})
        log.warning("No se pudo informar al servidor de soporte: %s", e)
        return {"ok": False, "error": str(e)}
    nuevos: dict[str, str | None] = {"ultimo_ok": iso(ahora), "ultimo_error": None}
    # El servidor puede no aceptar algunos eventos del lote (`rechazados`): el envío sigue siendo bueno y el cursor
    # avanza (reenviarlos daría lo mismo). Se apunta «fecha n» para verlo en Salud; un envío limpio no lo borra.
    try:
        rechazados = int(respuesta.get("rechazados") or 0) if isinstance(respuesta, dict) else 0
    except (TypeError, ValueError):
        rechazados = 0
    if rechazados > 0:
        nuevos["ultimo_rechazo"] = f"{iso(ahora)} {rechazados}"
        log.warning("El servidor de soporte no aceptó %s eventos del lote", rechazados)
    for e in lote:
        if e["origen"] == "bot":
            nuevos["eventos"] = str(max(int(nuevos.get("eventos") or 0), e["id_local"]))
        elif e["origen"] == "panel":
            nuevos["auditoria"] = str(max(int(nuevos.get("auditoria") or 0), e["id_local"]))
        elif e["origen"] == "latido":
            nuevos["ultimo_latido"] = iso(ahora)
        elif e["origen"] == "resumen":
            nuevos["resumen_dia"] = ahora.astimezone(ZONA).date().isoformat()
    _guardar(conn, nuevos)
    return {"ok": True, "error": None, "enviados": len(lote), "respuesta": respuesta}
