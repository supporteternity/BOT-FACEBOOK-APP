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

Chats antiguos (CONTRATOS §15.12, 12 dic): la primera lectura del chat de alguien que el bot no conoce (y que no es
una solicitud) es solo el punto de partida: se guarda con `procesado = 1` (sin leads, confirmación ni información).
Lo que escriba después sí cuenta. Desde §18 (12 dic), eso solo vale en la primera lectura de toda la bandeja. Después,
en un chat nuevo de un desconocido sí cuenta lo último que escribió la persona: lo que va tras el último mensaje que no
es suyo, como mucho los 5 últimos.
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
MAX_CHATS = 5  # §35: cada chat cifrado tarda 20–40 s en el Facebook real; 15 pasaban siempre el plazo de 300 s
MAX_MENSAJES = 200
MAX_TEXTO = 2000
ULTIMOS_NUEVOS = 5  # CONTRATOS §18: de un chat desconocido, como mucho estos últimos mensajes cuentan como nuevos
BANDEJA_LEIDA = "bandeja_leida_entera"  # clave en `telemetria`: una lectura ya volvió sin `pendientes` (§18)


def datos_trabajo(conn: sqlite3.Connection) -> dict:
    """`firmas`: número → `ultimo_visto` de cada persona del perfil que ya tiene uno."""
    firmas = {f[0].removeprefix("perfil:"): f[1] for f in conn.execute(
        "SELECT user_id, ultimo_visto FROM contactos WHERE plataforma = ? AND ultimo_visto IS NOT NULL "
        "AND user_id LIKE 'perfil:%' ORDER BY contactado_en DESC LIMIT 2000", (PERFIL.plataforma,)).fetchall()
        if RE_NUMERO.fullmatch(f[0].removeprefix("perfil:"))}
    return {"firmas": firmas, "max_chats": MAX_CHATS}


def _desde_nuevos(lista: list) -> int:
    """CONTRATOS §18: en la primera lectura del chat de un desconocido (con la bandeja ya leída antes), lo nuevo es lo
    que la persona escribió después del último mensaje que no es suyo (nuestro o sin saber de quién), como mucho los
    `ULTIMOS_NUEVOS` últimos. Devuelve el índice desde el que cuenta."""
    limite = -1
    for i, m in enumerate(lista):
        if not isinstance(m, dict) or m.get("propio") is not False:
            limite = i
    return max(limite + 1, len(lista) - ULTIMOS_NUEVOS)


def guardar(conn: sqlite3.Connection, resultado: dict, ahora: datetime) -> int:
    """Guarda lo leído. Devuelve cuántos mensajes nuevos de personas quedaron por revisar."""
    chats = resultado.get("chats") if isinstance(resultado, dict) else None
    if not isinstance(chats, list):
        return 0
    todos = config.leer(conn, "perfil_bandeja") == "todos"
    nuevos = 0
    with db.junto(conn, inmediata=True):
        # CONTRATOS §18: ¿la bandeja ya se leyó entera alguna vez? La primera lectura va por tandas de 15 chats: hasta
        # que una vuelve sin `pendientes`, todo chat desconocido es historial. Se mira antes de esta lectura.
        ya_leida = conn.execute("SELECT 1 FROM telemetria WHERE clave = ?", (BANDEJA_LEIDA,)).fetchone() is not None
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
            # Historial de alguien que el bot no conocía (CONTRATOS §15.12 y §18): desde `desde`, lo nuevo.
            lista = mensajes[:MAX_MENSAJES]
            desde = 0
            if not conocido and chat.get("solicitud") is not True:
                desde = _desde_nuevos(lista) if ya_leida else len(lista)
            for i, m in enumerate(lista):
                de_antes = 1 if i < desde else 0
                if not isinstance(m, dict) or m.get("propio") is not False:
                    continue  # propio o sin saberlo: no es un mensaje de la persona
                firma, texto = m.get("firma"), m.get("texto")
                if not (isinstance(firma, str) and RE_FIRMA.fullmatch(firma)) or not isinstance(texto, str):
                    continue
                guardado = conn.execute(
                    "INSERT OR IGNORE INTO mensajes (user_id, de, texto, creado_en, procesado, mid, plataforma) "
                    "VALUES (?, 'persona', ?, ?, ?, ?, ?)", (user_id, texto[:MAX_TEXTO], iso(ahora), de_antes,
                                                             f"perfil:{firma}", PERFIL.plataforma)).rowcount
                nuevos += 0 if de_antes else guardado
            ultima = chat.get("firma_ultima")
            if isinstance(ultima, str) and RE_FIRMA.fullmatch(ultima):
                # En la misma transacción que los mensajes: si algo falla, ni lo uno ni lo otro.
                conn.execute("UPDATE contactos SET ultimo_visto = ? WHERE user_id = ?", (ultima, user_id))
        pendientes = resultado.get("pendientes")
        if not ya_leida and type(pendientes) is int and pendientes == 0:
            conn.execute("INSERT OR IGNORE INTO telemetria (clave, valor) VALUES (?, ?)", (BANDEJA_LEIDA, iso(ahora)))
            log.info("Bandeja del perfil leída entera: desde ahora, los chats nuevos cuentan")
    if nuevos:
        log.info("Bandeja del perfil: %s mensaje(s) nuevo(s)", nuevos)
    return nuevos


ARREGLO_CHATS_ANTIGUOS = "arreglo_chats_antiguos"  # clave en `telemetria`: el arreglo único ya se hizo


def arreglo_chats_antiguos(conn: sqlite3.Connection, ahora: datetime) -> bool:
    """Una sola vez (CONTRATOS §15.12, 12 dic): la primera lectura de la bandeja tomó chats antiguos como nuevos. Las
    confirmaciones e información del perfil que seguían pendientes no se mandan. Solo datos, sin tocar el esquema.
    True si lo hizo ahora."""
    with db.junto(conn, inmediata=True):
        if conn.execute("SELECT 1 FROM telemetria WHERE clave = ?", (ARREGLO_CHATS_ANTIGUOS,)).fetchone():
            return False
        leads = conn.execute("UPDATE leads SET confirmacion = 'fuera_de_plazo', confirmacion_en = ? "
                             "WHERE plataforma = ? AND confirmacion = 'pendiente'",
                             (iso(ahora), PERFIL.plataforma)).rowcount
        info = conn.execute("UPDATE contactos SET resultado = 'info_omitida' WHERE plataforma = ? "
                            "AND resultado = 'info_pendiente'", (PERFIL.plataforma,)).rowcount
        conn.execute("INSERT INTO telemetria (clave, valor) VALUES (?, ?)", (ARREGLO_CHATS_ANTIGUOS, iso(ahora)))
    if leads or info:
        log.info("Chats antiguos: %s confirmación(es) y %s información(es) pendientes que no se mandan", leads, info)
    return True
