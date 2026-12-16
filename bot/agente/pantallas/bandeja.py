"""Bandeja de Messenger: Chats y Solicitudes (adaptado de `bandeja.py` de TikTok; DISENO-PERFIL.md §2.7 y §3.5).

No se fía de «no leído»: abrir un chat lo marca como leído y, si el resultado se perdiera, el mensaje no volvería a
salir como nuevo. Por eso:
- El VPS manda, por cada persona, la firma del último mensaje que YA guardó (`ultimo_visto`).
- El agente abre el chat, firma cada mensaje (chat.firmas) y devuelve todo lo que va DESPUÉS de esa firma (todo, si
  no la encuentra). El VPS guarda cada uno con `mid = perfil:<firma>`: repetirlo no duplica nada.
- Para no abrir todos los chats cada vez, el agente recuerda (archivo local, solo resúmenes) cómo era la vista
  previa de cada chat y qué firma tenía el último mensaje al abrirlo. Si la vista no cambió Y el VPS ya tiene esa
  firma, no hay nada nuevo y no se abre. Si el resultado se perdió, la firma del VPS no coincide y se abre otra vez.
- Chats que no se pueden confirmar como de UNA persona (grupos) no se leen: se devuelven en `saltados`.
- Calibración del 11 dic: en un chat cifrado la dirección (/messages/e2ee/t/<n>) lleva el número del CHAT, no el de la
  persona. Se abre el chat por esa dirección y el número de la persona se lee en el chat (cabecera y mensajes). El
  recuerdo local guarda qué persona es cada chat, para mirar la firma del VPS sin abrirlo.
- Las solicitudes nunca se aceptan al leer.
"""

from __future__ import annotations

import hashlib
import logging
import re
from urllib.parse import urlparse

from bot.agente.pantallas import AvisoFacebook, ChatSinConfirmar, ErrorPantalla, chat
from bot.agente.pantallas.comun import Contexto, normalizar
from bot.agente.selectores import RE_RUTA_CHAT, URL_MENSAJES, URL_SOLICITUDES, sel

log = logging.getLogger("bot.agente.pantallas.bandeja")

MAX_CHATS = 15  # chats que se abren como mucho en una lectura (el resto, en la siguiente)
MAX_MENSAJES = 50  # mensajes nuevos por chat que se devuelven como mucho (los más recientes)
ESPERA_LISTA_MS = 5_000

_LEER_LISTA = """(s) => Array.from(document.querySelectorAll(s)).map(a => ({href: a.href,
  nombre: a.getAttribute('aria-label') || '', texto: a.innerText || a.textContent || ''}))"""


def resumen(texto: str) -> str:
    return hashlib.sha256(normalizar(texto).encode("utf-8")).hexdigest()[:24]


def leer_lista(ctx: Contexto, url: str) -> list[dict]:
    """[{numero, nombre, vista}] de una lista (Chats o Solicitudes), sin abrir ningún chat."""
    ctx.ir(url)
    ctx.aparece(ctx.loc(sel("bandeja_chat")), ESPERA_LISTA_MS)
    ctx.revisar()
    vistos, salida = set(), []
    for item in ctx.pagina.evaluate(_LEER_LISTA, sel("bandeja_chat").css):
        m = RE_RUTA_CHAT.search(urlparse(item.get("href") or "").path)
        if not m or m.group(1) in vistos:
            continue
        vistos.add(m.group(1))
        salida.append({"numero": m.group(1), "nombre": normalizar(item.get("nombre") or "")[:200],
                       "vista": resumen(item.get("texto") or ""), "href": item.get("href") or ""})
    return salida


def _nuevos(firmas_chat: list[str], ultimo_visto: str | None) -> tuple[int, bool]:
    """(desde qué índice son nuevos, si se encontró la firma). Se busca la PRIMERA aparición: si la firma se repite
    (mensajes iguales seguidos), devolver de más no duplica nada (el VPS guarda por `mid`), y devolver de menos
    perdería lo de en medio, por ejemplo un teléfono (revisión final, D2)."""
    if ultimo_visto:
        for i, firma in enumerate(firmas_chat):
            if firma == ultimo_visto:
                return i + 1, True
    return 0, False


def leer(ctx: Contexto, firmas_vps: dict[str, str], recuerdo: dict[str, dict], max_chats: int = MAX_CHATS,
         solicitudes: bool = True) -> dict:
    """Lectura completa. `firmas_vps`: número → `ultimo_visto` del VPS. `recuerdo`: el archivo local (se actualiza
    aquí). Devuelve los datos del resultado `ok` de `leer_bandeja`."""
    listas = [(URL_MENSAJES, False)] + ([(URL_SOLICITUDES, True)] if solicitudes else [])
    candidatos: list[dict] = []
    vistos: set[str] = set()
    for url, es_solicitud in listas:
        for item in leer_lista(ctx, url):
            if item["numero"] in vistos:
                continue
            vistos.add(item["numero"])
            candidatos.append({**item, "solicitud": es_solicitud})

    chats, saltados, pendientes = [], [], 0
    for item in candidatos:
        hilo = item["numero"]  # número de la dirección del chat (en un chat cifrado, NO es el de la persona)
        antes = recuerdo.get(hilo) or {}
        fv = firmas_vps.get(antes.get("numero") or hilo)
        if fv and antes.get("vista") == item["vista"] and antes.get("firma") == fv:
            continue  # nada nuevo: misma vista previa y el VPS ya tiene el último mensaje
        if antes.get("saltado") and antes.get("vista") == item["vista"]:
            continue  # un grupo (o un chat que no es de una persona) sin novedades: no se vuelve a abrir
        if len(chats) + len(saltados) >= max_chats:
            pendientes += 1
            continue
        try:
            numero, _estado = chat.abrir_hilo(ctx, hilo)
        except AvisoFacebook:
            raise
        except ChatSinConfirmar:
            saltados.append({"numero": hilo, "motivo": "sin_confirmar"})  # grupos, chats raros: no se leen
            recuerdo[hilo] = {"vista": item["vista"], "saltado": True}
            continue
        except ErrorPantalla as e:
            saltados.append({"numero": hilo, "motivo": "no_abre"})
            log.warning("No se pudo abrir el chat %s de la bandeja: %s", hilo, e.detalle)
            continue
        # §43: su chat cifrado, ya confirmado como suyo, sirve después para el DM (si «Continue» no lleva a él).
        # Vale la dirección abierta si es la del chat cifrado; si no, el enlace de la lista (el mismo hilo abierto).
        abierta = ctx.pagina.url
        chat.recordar_de_bandeja(numero, abierta if chat._es_chat_cifrado(abierta) else item.get("href") or "")
        ctx.aparece(ctx.loc(sel("chat_mensaje")), chat.ESPERA_LISTA_MS)
        mensajes = chat.leer_mensajes(ctx)
        ctx.revisar()
        fs = chat.firmas(numero, mensajes)
        desde, encontrada = _nuevos(fs, fv)
        nuevos = [{"firma": f, "propio": m.propio, "texto": m.texto[:2000], "aviso": bool(m.aviso)}
                  for f, m in zip(fs[desde:], mensajes[desde:], strict=True)][-MAX_MENSAJES:]
        ultima = fs[-1] if fs else None
        chats.append({"numero": numero, "nombre": item["nombre"], "solicitud": item["solicitud"],
                      "mensajes": nuevos, "firma_ultima": ultima, "firma_encontrada": encontrada})
        recuerdo[hilo] = {"vista": item["vista"], "firma": ultima, "numero": numero}
    return {"chats": chats, "saltados": saltados, "pendientes": pendientes}


def es_numero(valor) -> bool:
    return isinstance(valor, str) and bool(re.fullmatch(r"\d{1,20}", valor))
