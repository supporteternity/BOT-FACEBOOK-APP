"""`PerfilRemoto`: el adaptador que `procesar.py` usa con el canal perfil (DISENO-PERFIL.md §2.2 y §2.7; CONTRATOS.md
§9.3). Tiene los métodos de `Graph` y `dm_ya_enviado`.

Cada método encarga un trabajo en `trabajos_perfil` y espera su resultado (lo trae el agente por la API). Para
`procesar` es una llamada normal que tarda un poco. No abre Chrome ni sale a internet: solo lee y escribe la base.

Al vencer el plazo sin resultado:
- el trabajo seguía `pendiente` → `cancelado` → `ErrorRed(quiza_enviado=False)`: el agente nunca lo tuvo;
- ya estaba `entregado` → `caducado` → `ErrorRed(quiza_enviado=True)`: incierto. La marca de la fila se queda y la
  próxima vez se mira en Facebook (`dm_ya_enviado`, `ya_respondido`). Nunca se repite a ciegas.
"""

from __future__ import annotations

import json
import logging
import random
import re
import sqlite3
import time
from collections.abc import Callable
from datetime import datetime, timedelta

from bot.canal import CODIGO_CERRADO_TRAS_PULSAR, ErrorPerfil, ParadaCanal
from bot.graph import ErrorRed
from bot.perfil import computadora, trabajos

log = logging.getLogger("bot.perfil.remoto")

RE_COMENTARIO = re.compile(r"perfil:(\d{1,30})_(\d{1,30})")
RE_PERSONA = re.compile(r"perfil:(\d{1,30})")
RE_ALIAS = re.compile(r"perfil:u:([A-Za-z0-9.\-_]{1,100})")
ESPERA_TRAS_DM = (5.0, 20.0)  # segundos entre el DM y la respuesta pública del mismo comentario (§3.4)
SONDEO_S = 0.5


def marca(post: str) -> str:
    """Lo que identifica en el chat el DM de esa publicación: el `utm_content` de su enlace (`textos.landing_con_utm`,
    PROTOCOLO.md del agente §3). Sin marca, el agente no manda el DM."""
    return f"utm_content=perfil-{post}"


class PerfilRemoto:
    def __init__(self, conn: sqlite3.Connection, cuenta_id: str, reloj: Callable[[], datetime] = trabajos.ahora,
                 dormir: Callable[[float], None] = time.sleep, rng: random.Random | None = None,
                 sondeo_s: float = SONDEO_S):
        self.conn = conn
        self.cuenta_id = cuenta_id
        self.page_id = f"perfil:{cuenta_id}"  # así `reglas.es_propio` sigue funcionando
        self.reloj = reloj
        self.dormir = dormir
        self.rng = rng or random.Random()
        self.sondeo_s = sondeo_s
        self._dm_en: dict[str, datetime] = {}
        self.ultimo: tuple[int, str, str | None] | None = None  # (id, tipo, comentario) del último trabajo
        self.salidas = 0  # escrituras que pudieron sacar algo en Facebook (CONTRATOS §22)

    # ------------------------------------------------------------ encargar y esperar

    def encargar(self, tipo: str, datos: dict, plazo: timedelta, comentario_id: str | None = None) -> dict:
        """Crea el trabajo y espera su resultado. Devuelve los datos de un `ok`; si no, lanza la excepción de §9.3."""
        momento = self.reloj()
        tid = trabajos.crear(self.conn, tipo, {**datos, "cuenta_id": self.cuenta_id}, momento, plazo, comentario_id)
        self.ultimo = (tid, tipo, comentario_id)
        vence = momento + plazo
        while True:
            t = trabajos.leer(self.conn, tid)
            if t["estado"] == "hecho":
                resultado = json.loads(t["resultado"])
                if tipo in trabajos.ESCRITURA and pudo_salir(resultado):
                    self.salidas += 1
                return interpretar(tipo, resultado)
            if t["estado"] in ("pendiente", "entregado") and self.reloj() < vence:
                if tipo not in trabajos.ESCRITURA and computadora.estado(self.conn, self.reloj()) == "desconectada":
                    # §36: con lecturas seguidas casi siempre hay una en curso; si la computadora deja de dar
                    # señales, no se esperan sus 5 min (una lectura no escribe nada: dejarla es seguro).
                    estado = trabajos.vencer(self.conn, tid, self.reloj())
                    if estado != "hecho":
                        raise ErrorRed(f"trabajo {tipo}: la computadora del perfil dejó de dar señales",
                                       quiza_enviado=False)
                    continue
                self.dormir(self.sondeo_s)
                continue
            estado = t["estado"]
            if estado in ("pendiente", "entregado"):
                estado = trabajos.vencer(self.conn, tid, self.reloj())
                if estado == "hecho":
                    continue  # el resultado llegó justo a tiempo: vale
            if estado == "cancelado":
                log.warning("Trabajo %s (%s) sin entregar a la computadora: no se hizo", tid, tipo)
                e = ErrorRed(f"trabajo {tipo} sin entregar a la computadora del perfil", quiza_enviado=False)
                e.no_empezado = True  # §15.2: no llegó a la computadora, no tocó Facebook: no gasta intento
                raise e
            log.warning("Trabajo %s (%s) entregado y sin resultado: no se sabe si se hizo", tid, tipo)
            if tipo in trabajos.ESCRITURA:
                self.salidas += 1
            raise ErrorRed(f"trabajo {tipo} sin resultado de la computadora del perfil", quiza_enviado=True)

    # ------------------------------------------------------------ datos de la base

    def _comentario(self, cid: str) -> tuple[str, str, sqlite3.Row]:
        m = RE_COMENTARIO.fullmatch(cid or "")
        fila = self.conn.execute("SELECT c.*, p.enlace FROM comentarios c LEFT JOIN publicaciones p "
                                 "ON p.id = c.post_id WHERE c.id = ?", (cid,)).fetchone()
        if not m or fila is None:
            raise ErrorRed(f"comentario del perfil no válido: {cid!r}", quiza_enviado=False)
        return m.group(1), m.group(2), fila

    @staticmethod
    def _destino(*personas: str | None) -> dict:
        """A quién va el DM. CONTRATOS §41: el número Y el alias cuando se conocen los dos (`perfil:<número>`,
        `perfil:u:<alias>`; vale el primero de cada clase). Con los dos, el agente confirma su chat también por una
        cabecera que enlaza al alias. Con solo el alias, el agente busca el número; con solo el número, el agente
        aprende el alias de su perfil si la cabecera del chat solo enlaza al alias (chat.py)."""
        destino: dict = {}
        for persona in personas:
            if m := RE_PERSONA.fullmatch(persona or ""):
                destino.setdefault("numero", m.group(1))
            elif m := RE_ALIAS.fullmatch(persona or ""):
                destino.setdefault("alias", m.group(1))
        if not destino:
            raise ErrorRed(f"persona del perfil no válida: {personas[0] if personas else None!r}",
                           quiza_enviado=False)
        return destino

    @staticmethod
    def _url(enlace: str | None) -> dict:
        ok = isinstance(enlace, str) and re.match(r"https://(www\.|m\.)?facebook\.com/", enlace)
        return {"url": enlace} if ok else {}

    # ------------------------------------------------------------ la interfaz de Graph

    def enviar_dm_comentario(self, comment_id: str, texto: str) -> dict:
        post, numero_c, c = self._comentario(comment_id)
        datos = {**self._destino(c["user_id"]), "texto": texto, "marca": marca(post), "comentario_id": numero_c}
        r = self.encargar("enviar_dm", datos, trabajos.PLAZO_DM, comment_id)
        self._dm_en[comment_id] = self.reloj()
        quien = r.get("recipient_id")
        salida = {"message_id": str(r.get("message_id") or "")[:200]}
        if isinstance(quien, str) and RE_PERSONA.fullmatch(quien):
            salida["recipient_id"] = quien
        return salida

    def dm_ya_enviado(self, comment_id: str) -> bool | None:
        post, _numero_c, c = self._comentario(comment_id)
        r = self.encargar("dm_ya_enviado", {**self._destino(c["user_id"]), "marca": marca(post)},
                          trabajos.PLAZO_DM, comment_id)
        enviado = r.get("enviado")
        return enviado if isinstance(enviado, bool) else None  # sin saberlo: None (nada público)

    def responder_comentario(self, comment_id: str, texto: str, nombre: str = "") -> dict:
        """Plan 2.0 (contracts/agente-vps.md): manda `nombre` (para la @mención, D7) y devuelve `via` y `existe`
        (`existe = False`: el comentario ya no está y el VPS no manda el DM). Sin `existe` (agente anterior): True."""
        post, numero_c, c = self._comentario(comment_id)
        self._esperar_tras_dm(comment_id)
        datos = {"comentario_id": numero_c, "post_id": post, "texto": texto, **self._url(c["enlace"])}
        if nombre := (nombre or c["nombre"] or "").strip()[:200]:
            datos["nombre"] = nombre
        r = self.encargar("responder", datos, trabajos.PLAZO_RESPUESTA, comment_id)
        via = r.get("via") if r.get("via") in ("respuesta", "mencion") else None
        return {"id": str(r.get("respuesta_id") or "")[:200], "via": via, "existe": r.get("existe") is not False}

    def pagina_ya_respondio(self, comment_id: str) -> bool:
        post, numero_c, c = self._comentario(comment_id)
        r = self.encargar("ya_respondido", {"comentario_id": numero_c, "post_id": post, **self._url(c["enlace"])},
                          trabajos.PLAZO_LECTURA, comment_id)
        respondido = r.get("respondido")
        if not isinstance(respondido, bool):
            # Sin saberlo nunca se publica a ciegas: se reintenta más tarde.
            raise ErrorRed("no se pudo saber si ya se respondió", quiza_enviado=False)
        return respondido

    def comentario_en_publicacion(self, comment_id: str) -> bool:
        """CONTRATOS §44.5 b: ¿el comentario está en su publicación? Se mira antes del DM con el mismo trabajo que
        `pagina_ya_respondio` (`ya_respondido`, que abre el comentario): una carga de página más por DM.
        - `existe` true/false (agente de §44.5 b) manda;
        - sin `existe` (agente anterior): si pudo mirar las respuestas (`respondido` true/false), el comentario se
          abrió, así que está;
        - si no se sabe, ErrorRed (fallo temporal): nunca vale como permiso para mandar el DM."""
        post, numero_c, c = self._comentario(comment_id)
        r = self.encargar("ya_respondido", {"comentario_id": numero_c, "post_id": post, **self._url(c["enlace"])},
                          trabajos.PLAZO_LECTURA, comment_id)
        existe = r.get("existe")
        if isinstance(existe, bool):
            return existe
        if "existe" not in r and isinstance(r.get("respondido"), bool):
            return True
        raise ErrorRed("no se pudo comprobar que el comentario está en su publicación", quiza_enviado=False)

    def enviar_mensaje(self, persona: str, texto: str) -> dict:
        r = self.encargar("enviar_mensaje", {**self._destino(persona), "texto": texto, "marca": ""},
                          trabajos.PLAZO_DM)
        return {"recipient_id": persona, "message_id": str(r.get("message_id") or "")[:200]}

    def me_gusta(self, comment_id: str) -> None:  # el perfil no da «me gusta» (canal.FIJOS)
        return None

    def nombre_de(self, persona: str) -> str | None:  # el nombre llega con la bandeja; sin trabajo aparte
        return None

    def comentario_existe(self, comment_id: str) -> bool:  # solo para 100/33, que el perfil nunca da
        return True

    def comprobar_token(self) -> dict:
        r = self.encargar("comprobar_sesion", {}, trabajos.PLAZO_LECTURA)
        return {"id": r.get("cuenta_id"), "sesion": r.get("sesion")}

    # ------------------------------------------------------------ ritmo

    def _esperar_tras_dm(self, comment_id: str) -> None:
        """Entre el DM y la respuesta pública del mismo comentario, 5–20 s al azar (§3.4)."""
        inicio = self._dm_en.pop(comment_id, None)
        if inicio is None:
            return
        falta = self.rng.uniform(*ESPERA_TRAS_DM) - (self.reloj() - inicio).total_seconds()
        if falta > 0:
            self.dormir(falta)


NO_SALIO = ("antes_de_enviar", "no_empezado", "cerrado", "no_disponible")


def pudo_salir(resultado) -> bool:
    """¿Este resultado de una escritura pudo sacar algo en Facebook? Ante la duda, sí (CONTRATOS §22)."""
    r = trabajos.validar_resultado(resultado)
    if r is None or r.get("ok") is True:
        return True
    if r["error"] == "parada":
        return not r["sin_enviar"]
    if r["error"] == "cerrado" and r.get("detalle") == trabajos.CERRADO_TRAS_PULSAR:
        return True  # §29: se pulsó Intro (el aviso salió después)
    return r["error"] not in NO_SALIO


def interpretar(tipo: str, resultado) -> dict:
    """Resultado del agente → datos de un `ok` o la excepción que entiende `procesar` (§2.7 regla 8)."""
    r = trabajos.validar_resultado(resultado)
    escribe = tipo in trabajos.ESCRITURA
    if r is None:
        raise ErrorRed(f"resultado no válido del trabajo {tipo}", quiza_enviado=escribe)
    if r.get("ok") is True:
        return {k: v for k, v in r.items() if k != "ok"}
    error, detalle = r["error"], r.get("detalle", "")
    if error in ("antes_de_enviar", "no_empezado"):
        e = ErrorRed(f"{tipo}: {error} {detalle}".strip(), quiza_enviado=False)
        e.no_empezado = error == "no_empezado"  # §15.2: solo este no gasta intento (antes_de_enviar, sí)
        raise e
    if error in ("tras_enviar", "ya_empezado"):
        raise ErrorRed(f"{tipo}: {error} {detalle}".strip(), quiza_enviado=escribe)
    if error == "cerrado" and detalle == trabajos.CERRADO_TRAS_PULSAR:
        raise ErrorPerfil("destinatario_restringido", CODIGO_CERRADO_TRAS_PULSAR, detalle)  # §29: ya se le escribió
    if error in ("cerrado", "chat_sin_confirmar"):
        raise ErrorPerfil("destinatario_restringido", f"perfil/{error}", detalle)
    if error == "sin_caja":  # Plan 2.0 (D7): reintento y @mención hechos en el agente; nada publicado
        e = ErrorRed(f"{tipo}: sin_caja {detalle}".strip(), quiza_enviado=False)
        e.sin_caja = True
        raise e
    if error == "no_disponible":
        raise ErrorPerfil("no_respondible", "perfil/no_disponible", detalle)
    raise ParadaCanal(r["clase"], r["sin_enviar"], detalle)
