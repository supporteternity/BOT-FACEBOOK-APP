"""Los chats del perfil (DISENO-PERFIL.md §2.7 «Lecturas» y §3.5; CONTRATOS.md §9.5).

No se fía de «no leído»: abrir un chat lo marca como leído y, si el resultado se perdiera, el mensaje no volvería a
salir como nuevo. El trabajo `leer_bandeja` lleva, por cada persona conocida, la firma `ultimo_visto`; el agente
devuelve todo lo posterior. Aquí, en UNA transacción, se guarda cada mensaje de la persona con
`mid = perfil:<firma>` (`INSERT OR IGNORE`) y solo entonces se mueve `ultimo_visto`. Un teléfono nunca se pierde: si
el resultado no llega, la siguiente lectura lo trae otra vez y el `mid` evita el duplicado. Después,
`procesar.procesar_mensajes` del canal perfil hace los leads, la confirmación y la información.

Qué chats (respuesta del dueño, 1 dic): **todos** (`perfil_bandeja = 'todos'`). Un amigo que escriba un teléfono o
«info» también cuenta. Con `conocidos`, solo personas que el bot ya conoce y solicitudes de desconocidos.
Los mensajes propios (los del bot o los que el dueño escribe a mano) no se guardan como mensajes de la persona.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from datetime import datetime

from bot import config, db
from bot.canal import PERFIL
from bot.ritmo import iso

log = logging.getLogger("bot.perfil.bandeja")

RE_NUMERO = re.compile(r"\d{1,30}")
RE_FIRMA = re.compile(r"[A-Za-z0-9_\-:.]{1,200}")
MAX_CHATS = 15
MAX_MENSAJES = 200
MAX_TEXTO = 2000


def datos_trabajo(conn: sqlite3.Connection) -> dict:
    """`firmas`: número → `ultimo_visto` de cada persona del perfil que ya tiene uno."""
    firmas = {f[0].removeprefix("perfil:"): f[1] for f in conn.execute(
        "SELECT user_id, ultimo_visto FROM contactos WHERE plataforma = ? AND ultimo_visto IS NOT NULL "
        "AND user_id LIKE 'perfil:%' ORDER BY contactado_en DESC LIMIT 2000", (PERFIL.plataforma,)).fetchall()
        if RE_NUMERO.fullmatch(f[0].removeprefix("perfil:"))}
    return {"firmas": firmas, "max_chats": MAX_CHATS}


def guardar(conn: sqlite3.Connection, resultado: dict, ahora: datetime) -> int:
    """Guarda lo leído. Devuelve cuántos mensajes nuevos de personas quedaron por revisar."""
    chats = resultado.get("chats") if isinstance(resultado, dict) else None
    if not isinstance(chats, list):
        return 0
    todos = config.leer(conn, "perfil_bandeja") == "todos"
    nuevos = 0
    with db.junto(conn, inmediata=True):
        for chat in chats[:100]:
            if not isinstance(chat, dict) or not RE_NUMERO.fullmatch(str(chat.get("numero") or "")):
                continue
            user_id = f"perfil:{chat['numero']}"
            conocido = conn.execute("SELECT 1 FROM contactos WHERE user_id = ?", (user_id,)).fetchone() is not None
            if not (todos or conocido or chat.get("solicitud") is True):
                continue
            mensajes = chat.get("mensajes") if isinstance(chat.get("mensajes"), list) else []
            nombre = chat.get("nombre")
            nombre = nombre[:200] if isinstance(nombre, str) else ""
            conn.execute("INSERT OR IGNORE INTO contactos (user_id, usuario, origen, plataforma) VALUES (?, ?, "
                         "'mensaje', ?)", (user_id, nombre, PERFIL.plataforma))
            if nombre:
                conn.execute("UPDATE contactos SET usuario = ? WHERE user_id = ? AND usuario = ''", (nombre, user_id))
            for m in mensajes[:MAX_MENSAJES]:
                if not isinstance(m, dict) or m.get("propio") is not False:
                    continue  # propio o sin saberlo: no es un mensaje de la persona
                firma, texto = m.get("firma"), m.get("texto")
                if not (isinstance(firma, str) and RE_FIRMA.fullmatch(firma)) or not isinstance(texto, str):
                    continue
                nuevos += conn.execute(
                    "INSERT OR IGNORE INTO mensajes (user_id, de, texto, creado_en, procesado, mid, plataforma) "
                    "VALUES (?, 'persona', ?, ?, 0, ?, ?)", (user_id, texto[:MAX_TEXTO], iso(ahora),
                                                             f"perfil:{firma}", PERFIL.plataforma)).rowcount
            ultima = chat.get("firma_ultima")
            if isinstance(ultima, str) and RE_FIRMA.fullmatch(ultima):
                # En la misma transacción que los mensajes: si algo falla, ni lo uno ni lo otro.
                conn.execute("UPDATE contactos SET ultimo_visto = ? WHERE user_id = ?", (ultima, user_id))
    if nuevos:
        log.info("Bandeja del perfil: %s mensaje(s) nuevo(s)", nuevos)
    return nuevos
