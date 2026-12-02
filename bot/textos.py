"""Textos (copiado del bot de TikTok; tipos y textos de fábrica de PLAN.md y CONTRATOS.md §6).

- Elige una variante al azar entre las activas de un tipo, sin repetir la última usada (si hay más de una).
- Rellena {nombre} (nombre de pila; si no hay, quita el saludo con nombre limpiamente), {landing}
  (enlace de Ajustes + UTM con `utm_source=facebook` y el ID de la publicación en `utm_content`) y {palabra} (la
  primera palabra clave de Ajustes, CONTRATOS §12).
- Un texto público nunca lleva algo que parezca un número de teléfono (`numero_en_publico`).
- Los textos de fábrica vienen ya cargados (`sembrar`), solo en los tipos vacíos: 3 variantes por tipo para no
  repetir el mismo mensaje (Meta restringe la mensajería con mensajes idénticos).
"""

from __future__ import annotations

import random
import re
import sqlite3
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from bot import config
from bot.conversacion import extraer_telefono

# Privados (Messenger) y públicos (comentarios). El orden es el del panel.
TIPOS = ("dm", "respuesta", "respuesta_alt", "respuesta_desborde", "respuesta_error", "confirmar_numero")
PUBLICOS = ("respuesta", "respuesta_alt", "respuesta_desborde", "respuesta_error")
PRIVADOS = ("dm", "confirmar_numero")
# Respuestas dentro de la conversación de Messenger: cuentan como acción «chat».
DE_CONVERSACION = ("confirmar_numero",)
# Tipo de texto → tipo de acción en la tabla `acciones`.
ACCION_DE_TIPO = {"dm": "dm", "respuesta": "respuesta", "respuesta_alt": "respuesta_alt",
                  "respuesta_desborde": "respuesta_desborde", "respuesta_error": "respuesta_error",
                  "confirmar_numero": "chat"}

LANDING_DE_FABRICA = "https://academiasalvaje.com/vendedorsalvaje"
UTM_SOURCE = "facebook"
TEXTOS_DE_FABRICA: dict[str, tuple[str, ...]] = {
    "dm": (
        ("¡Hola {nombre}! 👋 Gracias por tu comentario. Aquí tienes la información: {landing} — Si tienes dudas, "
         "respóndeme por aquí."),
        ("¡Qué tal {nombre}! Vi tu comentario 🙌 Te dejo toda la información aquí: {landing} — Cualquier duda, "
         "escríbeme por este chat."),
        ("{nombre}, gracias por comentar 🔥 Esta es la información que pediste: {landing} — Si quieres saber más, "
         "contéstame por aquí."),
    ),
    "respuesta": (
        ("¡Listo {nombre}! Te lo mandé por mensaje privado 📩 Revisa tus mensajes (y la carpeta «Solicitudes de "
         "mensajes»)."),
        "¡Hecho {nombre}! Ya tienes la información en tus mensajes 📩 Si no la ves, mira en «Solicitudes de mensajes».",
        "{nombre}, te escribí por Messenger 📩 Revisa tus mensajes y también «Solicitudes de mensajes».",
    ),
    "respuesta_alt": (
        "{nombre}, no pudimos enviarte el mensaje privado 🙏 Escríbenos por Messenger y te pasamos la información.",
        "{nombre}, Facebook no nos dejó escribirte por privado 🙏 Mándanos un mensaje y te damos toda la información.",
        "{nombre}, no logramos mandarte el mensaje 🙏 Escríbenos por Messenger y te respondemos con la información.",
    ),
    # Modo desborde: no había hueco para el mensaje privado. Pide escribir la palabra clave por Messenger (el bot
    # contesta con la información). Nunca dice «revisa tus mensajes» ni lleva enlace: Facebook esconde los comentarios
    # con enlaces.
    "respuesta_desborde": (
        ("¡Hola {nombre}! 🙌 Nos está escribiendo muchísima gente. Mándanos «{palabra}» por Messenger y te pasamos "
         "toda la información al momento."),
        "{nombre}, ¡gracias por comentar! 🔥 Escríbenos «{palabra}» por Messenger y te mandamos todo enseguida.",
        ("¡Qué tal {nombre}! 📩 Para darte la información, mándanos «{palabra}» por mensaje privado y te respondemos "
         "al momento."),
    ),
    # El mensaje privado no se pudo enviar (error de Meta o Meta sin responder; CONTRATOS §12). Mismas reglas.
    "respuesta_error": (
        "{nombre}, ¡gracias por comentar! 🙏 Escríbenos «{palabra}» por Messenger y te pasamos toda la información.",
        ("¡Hola {nombre}! 🙌 Para mandarte la información, escríbenos «{palabra}» por mensaje privado y te "
         "respondemos enseguida."),
        "¡Qué tal {nombre}! 📩 Mándanos «{palabra}» por Messenger y te damos todos los detalles al momento.",
    ),
    "confirmar_numero": (
        "Ya tenemos tu número salvaje, en un minuto mi equipo se comunica por WhatsApp.",
        "¡Gracias! Ya tenemos tu número; alguien de mi equipo te escribe por WhatsApp en un momento.",
        "Perfecto, ya guardamos tu número. Mi equipo se comunica contigo por WhatsApp muy pronto.",
    ),
}


# Textos de fábrica que ya no se usan: si siguen tal cual en la base, `sembrar` los cambia por los nuevos (nunca toca
# lo que escribió el cliente). «INFO» fijo pasó a ser {palabra} (CONTRATOS §12.1).
TEXTOS_DE_FABRICA_VIEJOS: dict[str, tuple[str, ...]] = {
    "respuesta_desborde": (
        ("¡Hola {nombre}! 🙌 Nos está escribiendo muchísima gente. Mándanos «INFO» por Messenger y te pasamos toda "
         "la información al momento."),
        "{nombre}, ¡gracias por comentar! 🔥 Escríbenos «INFO» por Messenger y te mandamos todo enseguida.",
        "¡Qué tal {nombre}! 📩 Para darte la información, mándanos «INFO» por mensaje privado y te respondemos al momento.",
    ),
}
PALABRA_DE_FABRICA = "ACADEMIA"


class SinTextos(RuntimeError):
    """No hay ninguna variante activa de ese tipo (hay que escribirlas en el panel)."""


class SinLanding(RuntimeError):
    """El texto lleva {landing} pero no hay enlace configurado."""


class NumeroEnPublico(RuntimeError):
    """Un texto público parece llevar un número de teléfono."""


# ---------------------------------------------------------------- nombre


def nombre_de_pila(visible: str | None) -> str:
    """Primer nombre "humano" del nombre visible: 'Juan Pérez' → 'Juan'. Vacío si no parece un nombre."""
    if not visible:
        return ""
    for trozo in re.split(r"[\s_.\-|]+", visible.strip()):
        letras = re.sub(r"[^\w]", "", trozo)
        if letras and letras.isalpha() and len(letras) >= 2:
            return letras[:1].upper() + letras[1:].lower()
        if letras:
            return ""  # primer trozo con números u otros símbolos: parece un @usuario, mejor sin nombre
    return ""


def _sin_nombre(plantilla: str) -> str:
    # "¡{nombre}! Te dejo..." → "Te dejo..."; en medio de una frase deja un punto: "...comentar ¡{nombre}! Mira" → "...comentar. Mira"
    texto = re.sub(r"^\s*¡\s*\{nombre\}\s*!\s*", "{nombre}, ", plantilla)
    texto = re.sub(r"\s*¡\s*\{nombre\}\s*!\s*", ". ", texto)
    texto = re.sub(r"^\s*\{nombre\}\s*[,:]?\s*", "", texto)  # "{nombre}, te escribo" → "te escribo"
    if texto != plantilla:
        texto = texto[:1].upper() + texto[1:]
    texto = re.sub(r"[ \t]+\{nombre\}", "", texto)  # "Hola {nombre}," → "Hola,"
    texto = texto.replace("{nombre}", "")
    return re.sub(r"[ \t]{2,}", " ", texto).strip()


def rellenar(plantilla: str, nombre: str | None, landing: str | None, palabra: str | None = None) -> str:
    texto = plantilla.replace("{nombre}", nombre) if nombre else _sin_nombre(plantilla)
    texto = texto.replace("{palabra}", palabra or PALABRA_DE_FABRICA)
    if "{landing}" in texto:
        if not landing:
            raise SinLanding("El texto lleva {landing} pero no hay landing configurada en Ajustes.")
        texto = texto.replace("{landing}", landing)
    return texto


def numero_en_publico(tipo: str, texto: str) -> bool:
    """¿Es un texto público que parece llevar un teléfono?"""
    return tipo in PUBLICOS and extraer_telefono(texto) is not None


# ---------------------------------------------------------------- landing


PREFIJO_PERFIL = "perfil:"


def landing_con_utm(url: str, utm: dict[str, str], post_id: str, medio: str) -> str:
    """Añade los UTM a la URL: `utm_source=facebook` (salvo que Ajustes diga otro), `utm_medium` = medio
    (dm | comentario) y `utm_content` = ID de la publicación. En el perfil (`perfil:<id>`), `perfil-<id>`: así el
    agente reconoce en el chat el DM de esa publicación (DISENO-PERFIL.md §3.3)."""
    partes = urlsplit(url)
    query = dict(parse_qsl(partes.query, keep_blank_values=True))
    query.update(utm)
    query["utm_source"] = utm.get("utm_source") or UTM_SOURCE
    query["utm_medium"] = medio
    query["utm_content"] = ("perfil-" + post_id.removeprefix(PREFIJO_PERFIL) if post_id.startswith(PREFIJO_PERFIL)
                            else post_id)
    return urlunsplit(partes._replace(query=urlencode(query)))


# ---------------------------------------------------------------- variantes


def elegir(conn: sqlite3.Connection, tipo: str, rng: random.Random) -> sqlite3.Row:
    activos = conn.execute("SELECT * FROM textos WHERE tipo = ? AND activo = 1 ORDER BY id", (tipo,)).fetchall()
    if not activos:
        raise SinTextos(f"No hay textos activos de tipo '{tipo}'.")
    ultima = conn.execute(
        "SELECT a.texto_id FROM acciones a JOIN textos t ON t.id = a.texto_id WHERE t.tipo = ? ORDER BY a.id DESC LIMIT 1",
        (tipo,),
    ).fetchone()
    if ultima and len(activos) > 1:
        activos = [t for t in activos if t["id"] != ultima[0]]
    return rng.choice(activos)


def preparar(
    conn: sqlite3.Connection, tipo: str, nombre_visible: str | None, post_id: str | None,
    rng: random.Random | None = None,
) -> tuple[int, str]:
    """Elige variante y la rellena. Devuelve (texto_id, texto final)."""
    rng = rng or random.Random()
    variante = elegir(conn, tipo, rng)
    cfg = config.leer_todo(conn)
    landing = None
    if cfg["landing"]:
        medio = "comentario" if tipo in PUBLICOS else "dm"
        landing = landing_con_utm(cfg["landing"], cfg["utm"], post_id or "chat", medio=medio)
    palabras = cfg.get("palabras_clave") or [PALABRA_DE_FABRICA]
    texto = rellenar(variante["contenido"], nombre_de_pila(nombre_visible), landing, palabras[0].strip())
    if numero_en_publico(tipo, texto):
        raise NumeroEnPublico(f"Un texto público ({tipo}) parece llevar un número de teléfono: no se publica.")
    return variante["id"], texto


def marcar_usado(conn: sqlite3.Connection, texto_id: int) -> None:
    with conn:
        conn.execute("UPDATE textos SET veces_usado = veces_usado + 1 WHERE id = ?", (texto_id,))


# ---------------------------------------------------------------- textos de fábrica


def sembrar(conn: sqlite3.Connection) -> int:
    """Carga los textos de fábrica en los tipos que aún no tienen ninguno, y el enlace de la academia si no hay
    enlace. Nunca pisa lo que el cliente ya escribió. Devuelve cuántos textos añadió."""
    from bot import db

    # Comprobar y escribir en la misma transacción (BEGIN IMMEDIATE): con el bot y el panel arrancando a la vez, los
    # dos veían los tipos vacíos y los textos se sembraban dos veces (auditoría del bot de TikTok, 29 nov #22).
    with db.junto(conn, inmediata=True):
        for tipo, viejos in TEXTOS_DE_FABRICA_VIEJOS.items():
            for viejo, nuevo in zip(viejos, TEXTOS_DE_FABRICA[tipo]):
                conn.execute("UPDATE textos SET contenido = ? WHERE tipo = ? AND contenido = ?", (nuevo, tipo, viejo))
        hay = {t for (t,) in conn.execute("SELECT DISTINCT tipo FROM textos")}
        nuevos = [(tipo, contenido) for tipo, lista in TEXTOS_DE_FABRICA.items() if tipo not in hay
                  for contenido in lista]
        conn.executemany("INSERT INTO textos (tipo, contenido) VALUES (?, ?)", nuevos)
    if not config.leer(conn, "landing"):  # escribirlo dos veces no hace daño: fuera del grupo
        config.guardar(conn, "landing", LANDING_DE_FABRICA)
    return len(nuevos)
