"""Configuración y secretos (copiado del bot de TikTok; ajustes y secretos de CONTRATOS.md §1 y §5).

- Los valores viven en la tabla `config` de bot.db (clave → JSON). El panel los edita y el bot los
  lee en cada vuelta.
- `config.toml` (carpeta de datos) solo da valores INICIALES: se aplica a las claves que aún no
  existen en la base; después manda lo que se cambie desde el panel.
- Los secretos (SMTP, contraseña del panel, Meta) solo están en `.env` (carpeta de datos). Nunca se
  guardan en la base ni salen en los logs.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import tomllib
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

# Permite usar otra carpeta de datos (VPS, tests, pruebas). Nunca apunta dentro del código.
VAR_CARPETA_DATOS = "BOT_FB_DATOS"
CARPETA_POR_DEFECTO = Path.home() / ".bot-facebook"
ZONA_HORARIA = "America/Denver"  # Utah, como el bot de TikTok (el cliente es el mismo)

DEFAULTS: dict[str, Any] = {
    # Topes y pausas (CONTRATOS §5). Meta no publica un límite de DMs: el tope diario y la escalera de pausas
    # (reglas.PAUSAS_LIMITE) lo mitigan.
    "tope_diario_dm": 1000,  # máximo de mensajes privados al día
    # Modo desborde (decisión del usuario, 1 dic): sin hueco para el DM (tope, límite de Meta o Meta caído), respuesta
    # pública que pide escribir por Messenger; a quien escribe se le manda la información.
    "desborde": True,
    "tope_diario_desborde": 1000,  # máximo de respuestas de desborde al día
    "cada_dm": 0,  # segundos entre DM y DM de la Página; 0 = en cuanto comentan (CONTRATOS §14.1)
    # «Que el bot no se frene» (CONTRATOS §12, 1 dic). Palabra(s) que la persona escribe por Messenger para recibir la
    # información (sin distinguir mayúsculas ni acentos); la primera va en los textos con {palabra}.
    "palabras_clave": ["ACADEMIA"],
    "descanso": "02:00-06:00",  # descanso de noche de la Página, en la zona `perfil_zona`; "" = sin descanso
    "me_gusta": False,  # «me gusta» al comentario además del DM y la respuesta
    "responder_respuestas": False,  # atender también las respuestas a otros comentarios (no solo los de primer nivel)
    "modo_prueba": True,  # solo se actúa con `usuarios_prueba`; al resto se le apunta «lo habría enviado»
    "usuarios_prueba": [],  # PSID o nombre de quien sí recibe mensajes en modo de prueba
    "cola_alerta": 1000,
    "landing": "",
    "utm": {"utm_source": "facebook", "utm_medium": "dm", "utm_campaign": "bot"},
    "palabras_ofensivas": ["pendejo", "idiota", "imbécil", "estúpido", "cabrón", "puta", "mierda", "fuck", "bitch"],
    "cuentas_equipo": [],  # nombres o ids de Facebook del equipo: sus comentarios se saltan
    "emails_alerta": [],
    # A4 (29 nov): informar al servidor central de soporte. Solo hace algo si la instalación está conectada (código de
    # alta en Administración › Salud). Interruptor solo para soporte.
    "telemetria": True,
    "orden_pausa": False,
    "apagado": False,  # «Apagar el bot» en el panel: no escribe a nadie; sigue así tras reiniciar
    "inicio_desde": "",  # se rellena con la fecha de instalación (UTC) al crear la base
    # Leads básicos por Messenger
    "emails_leads": [],  # vacío = a los correos de alertas
    "webhook_leads": "",  # enlace para mandar cada lead a GoHighLevel u otro sistema
    # GoHighLevel por su API (CONTRATOS §20): el «Location ID» de la subcuenta; la clave va en el .env (GHL_TOKEN).
    "ghl_location_id": "",
    # Canal «perfil» (DISENO-PERFIL.md §2.5 y respuestas del dueño, 1 dic; CONTRATOS §8.5). Los ajustes de
    # `canal.CLAVES_DE_CANAL` llevan el prefijo `perfil_`; los demás (landing, utm, textos…) son compartidos.
    "perfil_cuenta_id": "",  # número de la cuenta del perfil (lo pone el VPS al ver la sesión)
    "perfil_tope_diario_dm": 1000,  # Plan 2.0 (P2), antes 500. Botones de TOPES_DIA; calentamiento en `ritmo.tope_dm`
    "perfil_desborde": True,
    "perfil_tope_diario_desborde": 300,
    "perfil_cada_dm": 60,  # «Cada cuánto escribe» (CADAS; CONTRATOS §14.1). Plan 2.0 (D2): 60 ±15 s; antes 150
    "perfil_modo_prueba": True,
    "perfil_usuarios_prueba": [],  # números o alias de Facebook (con o sin «perfil:»)
    "perfil_orden_pausa": False,
    "perfil_apagado": False,
    # 2 dic (usuario: «que solo entre con su cuenta y el bot empiece»): todas las de los últimos
    # `perfil_dias_publicaciones` días. Lo comentado antes de vincular se salta igual (`anterior`).
    "perfil_publicaciones": "todas",
    "perfil_bandeja": "todos",  # el bot lee todos los chats del perfil (respuesta del dueño)
    "perfil_dias_publicaciones": 7,
    "perfil_descanso": "02:00-06:00",  # 4 h cada noche, hora del cliente
    "perfil_zona": ZONA_HORARIA,
    # Lo antiguo con palabra clave (CONTRATOS §38, decisión del usuario, 15 dic): comentarios `saltado/anterior` y
    # chats sin contestar que llevan una de estas palabras reciben la información, solo con la cola nueva vacía.
    "perfil_antiguos": False,
    "perfil_antiguos_dia": 50,  # mensajes antiguos (comentarios + chats) en 24 h
    "perfil_palabras_antiguos": ["ventas", "venta", "info", "información"],
    # Fase P2 (CONTRATOS §9.2): versión mínima del agente de la computadora. Vacío = la que pide el código del VPS.
    "perfil_version_minima_agente": "",
}


class ErrorConfig(ValueError):
    pass


# ---------------------------------------------------------------- rutas


def carpeta_datos(crear: bool = False) -> Path:
    """Carpeta de datos: `BOT_FB_DATOS` o, si no está, ~/.bot-facebook. Ahí van bot.db, logs/, config.toml y .env."""
    propia = os.environ.get(VAR_CARPETA_DATOS)
    ruta = Path(propia) if propia else CARPETA_POR_DEFECTO
    if crear:
        # Auditoría 1 dic (C3): solo para el usuario (bot.db lleva teléfonos; .env, el token). No cambia una ya creada.
        ruta.mkdir(mode=0o700, parents=True, exist_ok=True)
    return ruta


# ---------------------------------------------------------------- validación


# Auditoría 29 nov #17: el enlace de los leads solo puede ser https:// a una dirección de internet. Los tests con un
# servidor de prueba en 127.0.0.1 lo apagan.
WEBHOOK_SOLO_PUBLICO = True


def _ip(texto: str):
    """La dirección IP que es `texto` (también formas como «2130706433» o «0x7f.1»), o None si es un nombre."""
    import ipaddress
    import socket

    try:
        return ipaddress.ip_address(texto.strip("[]"))
    except ValueError:
        pass
    try:
        return ipaddress.IPv4Address(socket.inet_aton(texto))
    except (OSError, ValueError):
        return None


def motivo_webhook(url: str, resolver: bool = False) -> str | None:
    """Por qué no vale `url` para mandar los leads (None si vale). Con `resolver`, además mira a qué direcciones apunta
    el nombre (justo antes de enviar: puede cambiar después de guardarlo)."""
    from urllib.parse import urlsplit

    if not WEBHOOK_SOLO_PUBLICO:
        return None if url.startswith(("https://", "http://")) else (
            "el enlace para mandar los leads tiene que empezar por https://")
    try:
        partes = urlsplit(url)
        host = partes.hostname
    except ValueError:
        host = None
    if partes.scheme != "https" or not host:
        return "el enlace para mandar los leads tiene que empezar por https:// (los teléfonos no pueden viajar sin cifrar)"
    interna = ("el enlace para mandar los leads apunta a una dirección interna de la computadora o de la red: "
               "pon el enlace de internet de tu sistema (GoHighLevel…)")
    if host.lower() == "localhost" or host.lower().endswith((".localhost", ".local")):
        return interna
    ip = _ip(host)
    direcciones = [ip] if ip else []
    if ip is None and resolver:
        import socket

        try:
            direcciones = [_ip(d[4][0]) for d in socket.getaddrinfo(host, partes.port or 443, proto=socket.IPPROTO_TCP)]
        except OSError:
            return None  # sin internet o nombre que no existe: el envío dirá «no se pudo conectar»
    if any(d is None or not d.is_global for d in direcciones):
        return interna
    return None


def validar(clave: str, valor: Any) -> Any:
    if clave not in DEFAULTS:
        raise ErrorConfig(f"Clave de configuración desconocida: {clave!r}")
    defecto = DEFAULTS[clave]
    if isinstance(defecto, bool):
        ok = isinstance(valor, bool)
    elif isinstance(defecto, float):
        ok = isinstance(valor, (int, float)) and not isinstance(valor, bool)
    elif isinstance(defecto, int):
        ok = isinstance(valor, int) and not isinstance(valor, bool)
    else:
        ok = isinstance(valor, type(defecto))
    if not ok:
        raise ErrorConfig(f"{clave!r}: se esperaba {type(defecto).__name__}, llegó {valor!r}")
    if clave == "webhook_leads" and valor and (motivo := motivo_webhook(valor)):
        raise ErrorConfig(motivo)
    if clave == "ghl_location_id" and valor and not re.fullmatch(r"[A-Za-z0-9]{10,40}", valor):
        raise ErrorConfig("El Location ID de GoHighLevel son solo letras y números (lo ves en GoHighLevel → "
                          "Settings → Business Profile).")
    if clave in RANGOS and not RANGOS[clave][0] <= valor <= RANGOS[clave][1]:
        minimo, maximo = RANGOS[clave]
        raise ErrorConfig(f"{clave!r} tiene que estar entre {minimo} y {maximo}, llegó {valor!r}")
    if clave in OPCIONES and valor not in OPCIONES[clave]:
        raise ErrorConfig(f"{clave!r} solo admite {', '.join(map(str, OPCIONES[clave]))}, llegó {valor!r}")
    if clave == "descanso" and valor and not _franja_valida(valor):
        raise ErrorConfig(f"{clave!r} tiene que ser «HH:MM-HH:MM» (o vacío: sin descanso), llegó {valor!r}")
    if clave in ("palabras_clave", "perfil_palabras_antiguos") and (motivo := _motivo_palabras(valor)):
        raise ErrorConfig(motivo)
    if clave == "perfil_descanso" and not _franja_valida(valor):
        raise ErrorConfig(f"{clave!r} tiene que ser «HH:MM-HH:MM», llegó {valor!r}")
    if clave == "perfil_zona" and not _zona_valida(valor):
        raise ErrorConfig(f"{clave!r} no es una zona horaria conocida: {valor!r}")
    if clave == "perfil_version_minima_agente" and valor and not re.fullmatch(r"\d{1,6}(\.\d{1,6}){0,3}", valor):
        raise ErrorConfig(f"{clave!r} tiene que ser una versión como «1.2.3», llegó {valor!r}")
    return valor


MAX_PALABRAS = 10


def _motivo_palabras(valor: list) -> str | None:
    """Palabras clave (CONTRATOS §12.2): 1–10, de 2 a 40 caracteres, sin llaves ni teléfonos (van en textos públicos)."""
    from bot.conversacion import extraer_telefono

    if not valor:
        return "Hace falta al menos una palabra clave."
    if len(valor) > MAX_PALABRAS:
        return f"Como mucho {MAX_PALABRAS} palabras clave."
    for p in valor:
        if not isinstance(p, str) or not 2 <= len(p.strip()) <= 40:
            return f"«{p}»: cada palabra clave tiene que tener entre 2 y 40 caracteres."
        if any(ch in p for ch in "{}") or extraer_telefono(p):
            return f"«{p}» no vale como palabra clave (sin llaves ni números de teléfono)."
    return None


def _franja_valida(valor: str) -> bool:
    import re

    m = re.fullmatch(r"(\d{2}):(\d{2})-(\d{2}):(\d{2})", valor)
    if not m:
        return False
    h1, m1, h2, m2 = map(int, m.groups())
    return h1 < 24 and h2 < 24 and m1 < 60 and m2 < 60 and (h1, m1) != (h2, m2)


def _zona_valida(valor: str) -> bool:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        ZoneInfo(valor)
    except (ZoneInfoNotFoundError, ValueError):
        return False
    return True


# Auditoría 26 nov (hallazgo 14): números que el cliente escribe en Ajustes. Sin máximo, un número absurdo se
# guardaba y el bot dejaba de atender (fecha fuera de rango en cada vuelta). Mínimo y máximo razonables:
RANGOS: dict[str, tuple[int, int]] = {
    "tope_diario_dm": (0, 5000),          # 0 = no se manda ningún mensaje privado
    "tope_diario_desborde": (0, 5000),    # 0 = ninguna respuesta de desborde
    "cola_alerta": (1, 1_000_000),
    "perfil_tope_diario_desborde": (0, 1000),
    "perfil_dias_publicaciones": (1, 30),
    "perfil_antiguos_dia": (1, 200),
}
# Máximo de mensajes privados al día que se elige con botones, como en el bot de TikTok (CONTRATOS §14, 7 dic):
# clave → (opciones, recomendada). Las de más de la recomendada van en rojo y piden «Entiendo el riesgo».
TOPES_DIA: dict[str, tuple[tuple[int, ...], int]] = {
    "perfil_tope_diario_dm": ((100, 200, 300, 500, 750, 1000), 500),
    "tope_diario_dm": ((250, 500, 1000, 1300, 1500), 1000),
}
# «Velocidad de respuesta» completa (CONTRATOS §14.1, 11 dic). Cada cuánto escribe, en segundos:
# clave → (opciones, recomendada, rojas). Las rojas piden «Entiendo el riesgo».
CADAS: dict[str, tuple[tuple[int, ...], int, tuple[int, ...]]] = {
    "perfil_cada_dm": ((450, 240, 150, 90, 60, 40), 150, (40,)),  # Plan 2.0 (D2): 60 ya no va en rojo
    "cada_dm": ((0, 30, 60, 150, 240), 0, ()),
}
# Extra cuando se llena el máximo (el desborde): clave del tope → (opciones, recomendada). 0 = apagado. Las de más
# de la recomendada, en rojo.
EXTRAS: dict[str, tuple[tuple[int, ...], int]] = {
    "perfil_tope_diario_desborde": ((0, 100, 300, 500), 300),
    "tope_diario_desborde": ((0, 250, 500, 1000, 1500), 1000),
}
# Ajustes que solo admiten unos valores (los botones del panel).
OPCIONES: dict[str, tuple] = {
    "perfil_tope_diario_dm": TOPES_DIA["perfil_tope_diario_dm"][0],
    "perfil_publicaciones": ("todas", "activadas"),
    "perfil_bandeja": ("conocidos", "todos"),
}


def leer_toml(ruta: Path) -> dict[str, Any]:
    if not ruta.is_file():
        return {}
    with ruta.open("rb") as f:
        valores = tomllib.load(f)
    for clave, valor in valores.items():
        validar(clave, valor)
    return valores


# ---------------------------------------------------------------- tabla config


def _ahora() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def inicializar(conn: sqlite3.Connection, carpeta: Path) -> None:
    """Inserta los valores que falten: config.toml > defaults. No pisa lo ya guardado."""
    iniciales = dict(DEFAULTS)
    iniciales["inicio_desde"] = _ahora()
    iniciales.update(leer_toml(carpeta / "config.toml"))
    ahora = _ahora()
    with conn:
        conn.executemany(
            "INSERT OR IGNORE INTO config (clave, valor, actualizado_en) VALUES (?, ?, ?)",
            [(c, json.dumps(v, ensure_ascii=False), ahora) for c, v in iniciales.items()],
        )


def leer(conn: sqlite3.Connection, clave: str) -> Any:
    fila = conn.execute("SELECT valor FROM config WHERE clave = ?", (clave,)).fetchone()
    if fila is None:
        if clave in DEFAULTS:
            return DEFAULTS[clave]
        raise ErrorConfig(f"Clave de configuración desconocida: {clave!r}")
    return json.loads(fila[0])


def leer_todo(conn: sqlite3.Connection) -> dict[str, Any]:
    valores = dict(DEFAULTS)
    valores.update({f[0]: json.loads(f[1]) for f in conn.execute("SELECT clave, valor FROM config")})
    return valores


def guardar(conn: sqlite3.Connection, clave: str, valor: Any) -> None:
    validar(clave, valor)
    with conn:
        conn.execute(
            "INSERT INTO config (clave, valor, actualizado_en) VALUES (?, ?, ?) "
            "ON CONFLICT(clave) DO UPDATE SET valor = excluded.valor, actualizado_en = excluded.actualizado_en",
            (clave, json.dumps(valor, ensure_ascii=False), _ahora()),
        )


# ---------------------------------------------------------------- secretos


class Secretos:
    """Valores de `.env`. Se imprimen enmascarados para que nunca acaben en un log."""

    def __init__(self, valores: dict[str, str]):
        self._valores = {k: v for k, v in valores.items() if v}

    def get(self, clave: str, defecto: str | None = None) -> str | None:
        return self._valores.get(clave, defecto)

    def __contains__(self, clave: str) -> bool:
        return clave in self._valores

    def __repr__(self) -> str:
        return "Secretos(" + ", ".join(f"{k}=***" for k in sorted(self._valores)) + ")"

    __str__ = __repr__


def cargar_secretos() -> Secretos:
    ruta = carpeta_datos() / ".env"
    if not ruta.is_file():
        return Secretos({})
    return Secretos({k: v for k, v in dotenv_values(ruta, interpolate=False).items() if v is not None})


CLAVES_SECRETAS = ("SMTP_HOST", "SMTP_PUERTO", "SMTP_USUARIO", "SMTP_CONTRASENA", "SMTP_REMITENTE", "PANEL_CONTRASENA",
                   "SOPORTE_CLAVE", "PANEL_SESION", "CENTRAL_URL", "CENTRAL_CLAVE", "INSTALACION_ID",
                   # Meta y la web pública (CONTRATOS §1). El token de Página lo pega soporte en «Conexión».
                   "META_APP_SECRET", "META_VERIFY_TOKEN", "META_PAGE_ID", "META_PAGE_TOKEN", "GRAPH_VERSION",
                   "PANEL_DOMINIO", "PANEL_HTTPS", "PANEL_HOST", "PANEL_PUERTO", "CONTACTO_EMAIL", "NOMBRE_LEGAL",
                   # Perfil (CONTRATOS §9.1): solo el resumen del token de la computadora («sha256$…»).
                   "PERFIL_AGENTE_TOKEN",
                   # Sin VPS (decisión del usuario, 1 dic): la puerta pública y el túnel de Cloudflare (bot.tunel).
                   # META_APP_ID: para avisar a Meta de la dirección nueva del túnel. CLOUDFLARE_TUNEL_TOKEN: solo con
                   # un túnel fijo (dominio en Cloudflare); PUBLICO_DOMINIO es su nombre. PUBLICO_PUERTO: 8767.
                   "META_APP_ID", "CLOUDFLARE_TUNEL_TOKEN", "PUBLICO_DOMINIO", "PUBLICO_PUERTO",
                   # GoHighLevel por su API (CONTRATOS §20): la clave de «Private Integration» (vacía = sin conectar).
                   "GHL_TOKEN")
GRAPH_VERSION_POR_DEFECTO = "v27.0"
PANEL_HOST_POR_DEFECTO, PANEL_PUERTO_POR_DEFECTO = "127.0.0.1", 8766
PUBLICO_PUERTO_POR_DEFECTO = 8767  # la puerta pública (webhook y páginas legales), solo para el túnel
# 11 dic: el panel del bot de TikTok, en la misma computadora (BOT-TIKTOK-APP, fijo). En Windows dos programas pueden
# escuchar en el mismo puerto sin error y las visitas se reparten entre los dos paneles: aquí nunca se usa.
PUERTOS_TIKTOK = frozenset({8765})


def sin_puerto_de_tiktok(puerto: int, por_defecto: int) -> int:
    """`puerto`, salvo que sea uno del bot de TikTok: entonces `por_defecto` (y queda en el log)."""
    if puerto in PUERTOS_TIKTOK:
        import logging

        logging.getLogger("bot").warning("El puerto %d es del bot de TikTok: se usa el %d", puerto, por_defecto)
        return por_defecto
    return puerto
# CENTRAL_URL / CENTRAL_CLAVE / INSTALACION_ID (29 nov, PLAN-PANEL-ADMIN A4): servidor central de soporte, la clave que
# dio al conectar esta instalación y el identificador de la instalación. Los pone el panel (Administración › Salud).
# PANEL_CONTRASENA y SOPORTE_CLAVE: solo el resumen (pbkdf2), nunca la clave (auditoría 26 nov, hallazgo 19; una
# PANEL_CONTRASENA antigua en claro se convierte al arrancar el panel). PANEL_SESION: clave al azar con la que el panel
# firma la sesión del navegador; se cambia al pulsar «Salir», y así se cierran todas las sesiones abiertas.


def resumen_clave(clave: str, sal: str | None = None) -> str:
    """«pbkdf2$sal$resumen» de una clave (la de soporte o la del panel): quien abra el .env no puede leer la clave."""
    import hashlib
    import secrets

    sal = sal or secrets.token_hex(16)
    return "pbkdf2$" + sal + "$" + hashlib.pbkdf2_hmac("sha256", clave.encode(), sal.encode(), 200_000).hex()


def es_resumen(valor: str | None) -> bool:
    partes = (valor or "").split("$")
    return len(partes) == 3 and partes[0] == "pbkdf2"


def clave_coincide(clave: str, guardada: str | None) -> bool:
    """¿`clave` es la que dio el resumen `guardada`? Acepta ñ y tildes (se compara en bytes)."""
    import hmac

    if not clave or not es_resumen(guardada):
        return False
    return hmac.compare_digest(resumen_clave(clave, guardada.split("$")[1]).encode(), guardada.encode())


def clave_soporte_correcta(clave: str) -> bool:
    return clave_coincide(clave, cargar_secretos().get("SOPORTE_CLAVE"))


def _valor_env(valor: str) -> str:
    """Entre comillas dobles y escapado: así una contraseña con #, espacios o comillas se lee igual."""
    return '"' + valor.replace("\\", "\\\\").replace('"', '\\"') + '"'


def guardar_secretos(cambios: dict[str, str]) -> None:
    """Escribe claves en `.env` (lo usa el panel: el cliente nunca edita el archivo a mano).
    Conserva comentarios y el resto de líneas; escritura atómica; en Mac/Linux, solo legible por el usuario."""
    desconocidas = set(cambios) - set(CLAVES_SECRETAS)
    if desconocidas:
        raise ValueError(f"Claves de .env desconocidas: {sorted(desconocidas)}")
    for clave, valor in cambios.items():
        # Auditoría 1 dic (C1): también los separadores que `splitlines()` corta (\x0b, \x85, \u2028…): al releer el
        # .env, el valor quedaba partido en dos líneas.
        if valor.splitlines() not in ([], [valor]) or "\n" in valor or "\r" in valor:
            raise ValueError(f"{clave}: el valor no puede tener saltos de línea")
    ruta = carpeta_datos(crear=True) / ".env"
    with _candado_env(ruta):
        _escribir_env(ruta, cambios)


@contextmanager
def _candado_env(ruta: Path):
    """Auditoría 1 dic (C4): leer, cambiar y escribir el .env de uno en uno (hilos del panel y otros procesos); si no,
    dos guardados a la vez se pisaban y uno de los dos cambios se perdía. También en Windows (msvcrt)."""
    from bot import candado

    with candado.exclusivo(ruta.with_name(".env.candado")):
        yield


def _escribir_env(ruta: Path, cambios: dict[str, str]) -> None:
    lineas = ruta.read_text(encoding="utf-8").splitlines() if ruta.is_file() else []
    pendientes = dict(cambios)
    salida = []
    for linea in lineas:
        clave = linea.split("=", 1)[0].strip()
        if not linea.lstrip().startswith("#") and "=" in linea and clave in pendientes:
            salida.append(f"{clave}={_valor_env(pendientes.pop(clave))}")
        else:
            salida.append(linea)
    salida += [f"{k}={_valor_env(v)}" for k, v in pendientes.items()]
    temporal = ruta.with_name(".env.nuevo")
    # Auditoría 1 dic (C2): nace ya con 0600 (antes, con la umask del proceso y chmod después).
    temporal.unlink(missing_ok=True)
    with os.fdopen(os.open(temporal, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
        f.write("\n".join(salida) + "\n")
    if os.name != "nt":
        temporal.chmod(0o600)
    os.replace(temporal, ruta)
