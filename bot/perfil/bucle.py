"""Proceso `perfil` (python -m bot perfil): el cerebro del perfil en el VPS (DISENO-PERFIL.md §2.1 y §5; CONTRATOS.md
§9.5). No abre Chrome: encarga cada acción al agente con `PerfilRemoto` y usa la máquina de estados de `procesar`.

Orden de cada vuelta:
1. Latido del proceso (`telemetria.perfil_latido`) y, cada minuto, las confirmaciones colgadas.
2. Computadora: estado y correo si no da señales (`computadora`).
3. Modo (`_modo`): freno (`frenado` vuelve solo), paradas de persona, apagado, pausa, computadora,
   ventana de inicio de sesión abierta y computadora con problemas (§15, punto 3).
4. Leads: `procesar_mensajes` siempre (sin computadora o sin poder escribir, solo se registran).
5. Con el perfil `activo` o `frenado`, la computadora conectada, sin «Pausa» y sin la ventana de inicio de sesión
   abierta: sesión → notificaciones (cada 30–60 s, §30 y §31) → una lectura de comentarios (primero la que pidió un
   aviso nuevo) → un paso de la cola (un comentario) → bandeja → mensajes (como mucho uno por paso). Con `frenado`,
   nada de la cola (Plan 2.0, P6: sin desborde). §31: el DM va antes que la bandeja (leerla puede tardar minutos y lo retrasaba).
6. Una `ParadaCanal` en cualquier punto → `freno.aplicar` y la vuelta se corta.

§42 (decisión del usuario, 15 dic): con `perfil_publicaciones = 'todas'`, la ventana de `perfil_dias_publicaciones`
cuenta desde la última actividad de cada publicación (último comentario guardado, última vez en la biografía o en un
aviso, o `primera_vez`). Un aviso de una caducada la vuelve a leer ya; el de una propia desconocida la da de alta con
la dirección del aviso. Lo antiguo (§38) no retrasa lo nuevo: con un comentario
nuevo en la cola, el paso siguiente va a los 30 s del antiguo.
"""

from __future__ import annotations

import logging
import random
import sqlite3
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from bot import alertas, config, db, procesar, redaccion
from bot.canal import PERFIL, ErrorPerfil, ParadaCanal
from bot.freno import Alerta, Freno
from bot.graph import ErrorRed
from bot.perfil import antiguos, bandeja, computadora, detector, trabajos
from bot.perfil import freno as freno_perfil
from bot.perfil import ritmo as ritmo_perfil
from bot.perfil.remoto import PerfilRemoto
from bot.ritmo import ENTRE_PASOS_MAX, _fecha, iso

log = logging.getLogger("bot.perfil.bucle")


def _correo_listo() -> bool:
    """CONTRATOS §13: sin correo de alertas el perfil no encarga nada a la computadora (nadie se enteraría)."""
    return alertas.correo_configurado()

ARCHIVO_CANDADO = "perfil.lock"
CADA_SESION = timedelta(minutes=30)
CADA_PUBLICACIONES = timedelta(minutes=5)  # §36: los reels nuevos entran antes (antes 20 min; §15.7: antes, 3 h)
REPASO_COMPLETO = timedelta(hours=12)
MOVIMIENTO_POST = timedelta(hours=3)
MOVIMIENTO_COMENTARIO = timedelta(minutes=30)
TRAS_FALLO_LECTURA = timedelta(minutes=10)
AVISO_REEL_SALTADO = timedelta(hours=6)  # P11 (18 dic): un aviso por reel sin leer cada 6 h
TRAS_FALLO_NOTIFICACIONES = timedelta(minutes=3)
# §30: leer las notificaciones tarda segundos. Con un plazo corto, una computadora que se apaga se nota igual de rápido
# que antes (el bucle espera el resultado de cada trabajo).
PLAZO_NOTIFICACIONES = timedelta(seconds=90)
NO_DISPONIBLE_PAUSA = timedelta(hours=12)  # §33: una publicación que el agente ya no puede abrir
PUBLICACIONES_POR_AVISO = timedelta(minutes=5)  # §30: una publicación propia que aún no conocemos, como mucho así
MAX_AVISOS = 50
# §42: el último momento de actividad de una publicación (ISO UTC, se comparan como texto).
ACTIVIDAD = ("MAX(p.primera_vez, COALESCE(p.vista_en, ''), COALESCE((SELECT MAX(c.recibido_en) FROM comentarios c "
             "WHERE c.post_id = p.id), ''))")
CADA_COLGADAS = timedelta(minutes=1)
# §15, punto 3: si `comprobar_sesion` no da una respuesta válida 15 min seguidos, `computadora_con_problemas`; mientras
# falle, se prueba otra vez como mucho una vez por minuto y el correo sale como mucho una vez al día.
PROBLEMAS_TRAS = timedelta(minutes=15)
REPROBAR_SESION = timedelta(minutes=1)
CORREO_PROBLEMAS = timedelta(days=1)
EV_CORREO_PROBLEMAS = "perfil_problemas_correo"
ESPERA_CORTA = 1.0
ESPERA_LARGA = 10.0
# Modos de la fila 2 que el bucle pone y quita solo. Los demás (`frenado`, `parado_revision`, `sesion_cerrada`) los
# deciden el freno o una persona.
TRANSITORIOS = ("activo", "pausado", "descansando", "sin_computadora", "computadora_desconectada",
                "sin_internet_pc", "actualizar_computadora", "computadora_con_problemas", "ventana_sesion_abierta")
MENSAJES = {"activo": "Activo", "pausado": "En pausa desde el panel", "descansando": "Activo",
            "sin_computadora": "Falta vincular la computadora del perfil",
            "computadora_desconectada": "La computadora del perfil no da señales",
            "sin_internet_pc": "La computadora del perfil no tiene internet",
            "actualizar_computadora": "Hay que actualizar la computadora del perfil",
            "computadora_con_problemas": "La computadora del perfil no puede trabajar (Chrome no responde)",
            "ventana_sesion_abierta": "La ventana de inicio de sesión de Facebook está abierta en la computadora"}


class Cerebro:
    """Lo que vive entre vueltas (todo lo importante está en la base: esto solo reparte el trabajo en el tiempo)."""

    def __init__(self, conn: sqlite3.Connection, reloj: Callable[[], datetime] = trabajos.ahora,
                 dormir: Callable[[float], None] = time.sleep, rng: random.Random | None = None,
                 sondeo_s: float = 0.5):
        self.conn = conn
        self.sondeo_s = sondeo_s
        self.reloj = reloj
        self.dormir = dormir
        self.rng = rng or random.Random()
        self.proximo_paso: datetime | None = None
        self.proxima_bandeja: datetime | None = None
        self.proximas_publicaciones: datetime | None = None
        self.proxima_lectura: dict[str, datetime] = {}
        # Avisos con comentario_id ya leídos: un comentario que no aparece (borrado, otro id, respuesta) no se relee sin fin.
        self.avisos_leidos: set[tuple[str, str]] = set()
        self.completo_en: dict[str, datetime] = {}
        # §30: firma de cada aviso «comentó tu publicación» ya visto (None hasta la primera lectura) y publicaciones
        # que un aviso nuevo pide leer ya, por orden de llegada.
        self.proximas_notificaciones: datetime | None = None
        self.firmas: dict[str, str] | None = None
        self.urgentes: list[str] = []
        self.publicaciones_por_aviso: datetime | None = None
        # §33: un aviso de una publicación propia que aún no conocemos pide la biografía con el cupo de los avisos;
        # cuando entra, se lee ya.
        self.biografia_urgente = False
        self.por_dar_de_alta: set[str] = set()
        # §42: publicaciones dadas de alta por un aviso de comentario nuevo, hasta su primera lectura buena.
        self.por_aviso: set[str] = set()
        # §42: hora del último mensaje antiguo que salió; con un comentario nuevo en la cola, el paso siguiente puede
        # ir a los 30 s (pausa mínima) aunque la pausa de «Cada cuánto escribe» no haya acabado.
        self.antiguo_en: datetime | None = None
        self.sesion_en: datetime | None = None
        self.sesion_falla_desde: datetime | None = None  # primera comprobación de sesión fallida seguida (§15.3)
        self.proxima_sesion: datetime | None = None  # mientras falla, no antes de esto
        self.pc_antes: str | None = None
        self.colgadas_en: datetime | None = None
        self.autoprueba_dia = None
        self._remoto: PerfilRemoto | None = None

    # ------------------------------------------------------------ piezas

    def remoto(self) -> PerfilRemoto:
        cuenta = config.leer(self.conn, "perfil_cuenta_id")
        if self._remoto is None or self._remoto.cuenta_id != cuenta:
            self._remoto = PerfilRemoto(self.conn, cuenta, reloj=self.reloj, dormir=self.dormir, rng=self.rng,
                                        sondeo_s=self.sondeo_s)
        return self._remoto

    def _latido(self, ahora: datetime) -> None:
        with db.junto(self.conn):
            self.conn.execute("INSERT INTO telemetria (clave, valor) VALUES ('perfil_latido', ?) "
                              "ON CONFLICT(clave) DO UPDATE SET valor = excluded.valor", (iso(ahora),))
        if self.colgadas_en is None or ahora - self.colgadas_en >= CADA_COLGADAS:
            self.colgadas_en = ahora
            procesar.confirmaciones_colgadas(self.conn, ahora, PERFIL)
            try:  # §12.5: «el bot volvió a funcionar solo» y personas que necesitan atención
                procesar.revisar_recuperacion(self.conn, ahora, PERFIL)
                procesar.avisar_atencion(self.conn, ahora, PERFIL)
            except Exception:
                log.exception("Fallo al revisar los avisos del perfil")

    def _modo(self, ahora: datetime, pc: str) -> str:
        """El modo de la fila 2 tras aplicar el freno, el panel y la computadora (Plan 2.0, D3: sin descanso)."""
        if config.leer(self.conn, "perfil_apagado"):
            return "apagado"
        modo = freno_perfil.revisar(self.conn, ahora)
        if modo not in TRANSITORIOS:
            return modo  # frenado, parado_revision, sesion_cerrada…: los decide el freno o una persona
        if pc != "conectada":
            nuevo = computadora.MODO_DE[pc]
        elif config.leer(self.conn, "perfil_orden_pausa"):
            nuevo = "pausado"
        elif self._ventana():
            nuevo = "ventana_sesion_abierta"
        elif self._con_problemas(ahora):
            nuevo = "computadora_con_problemas"
        else:
            nuevo = "activo"
        if nuevo != modo:
            Freno(self.conn, PERFIL).poner(nuevo, ahora, MENSAJES[nuevo], "perfil_estado", f"{modo} → {nuevo}")
            log.info("Perfil: %s → %s", modo, nuevo)
        if nuevo == "computadora_con_problemas":
            self._alertar_problemas(ahora)
        return nuevo

    def _ventana(self) -> bool:
        """§15, punto 3: con la ventana de inicio de sesión abierta (latido) no se encargan trabajos de Facebook."""
        return bool((computadora.ultimo_latido(self.conn) or {}).get("ventana_sesion"))

    def _con_problemas(self, ahora: datetime) -> bool:
        return self.sesion_falla_desde is not None and ahora - self.sesion_falla_desde >= PROBLEMAS_TRAS

    def _alertar_problemas(self, ahora: datetime) -> None:
        """Correo «necesita a una persona», como mucho uno al día mientras siga."""
        if self.conn.execute("SELECT 1 FROM eventos WHERE tipo = ? AND plataforma = ? AND creado_en > ? LIMIT 1",
                             (EV_CORREO_PROBLEMAS, PERFIL.plataforma, iso(ahora - CORREO_PROBLEMAS))).fetchone():
            return
        hace = int((ahora - (self.sesion_falla_desde or ahora)).total_seconds() // 60)
        with db.junto(self.conn):
            self.conn.execute("INSERT INTO eventos (tipo, detalle, creado_en, plataforma) VALUES (?, ?, ?, ?)",
                              (EV_CORREO_PROBLEMAS, f"la computadora no puede comprobar la sesión desde hace {hace} min",
                               iso(ahora), PERFIL.plataforma))
        freno_perfil.alertar(self.conn, Alerta("necesita_persona", redaccion.asunto(
            redaccion.TE_NECESITA, "La computadora del perfil necesita a una persona"),
            f"La computadora del perfil está encendida, pero desde hace {hace} min no consigue comprobar la sesión "
            "de Facebook (Chrome no abre, se quedó colgado o hay una ventana abierta). El perfil no escribe a nadie "
            "ni lee comentarios. La Página sigue.\n\nQué hay que hacer: en la computadora del bot, cierra Chrome "
            "del bot y, si sigue igual, reinicia la computadora. El bot lo prueba solo cada minuto y sigue en cuanto "
            "funcione."), ahora)

    def _mensajes(self, ahora: datetime, puede: bool) -> int:
        """Leads siempre. Con la computadora y la sesión, también confirmaciones e información (solo en `activo`).
        §15, punto 5: como mucho un mensaje por paso, con la misma pausa que los DM (`proximo_paso`)."""
        try:
            if not puede:
                return procesar.procesar_mensajes(self.conn, None, ahora, canal=PERFIL)
            listo = self.proximo_paso is None or ahora >= self.proximo_paso
            desde = procesar._ultima_accion(self.conn)
            salidas = self.remoto().salidas
            hechos = procesar.procesar_mensajes(self.conn, self.remoto(), ahora, canal=PERFIL,
                                                salidas=1 if listo else 0)
            if procesar._salidas_desde(self.conn, desde, PERFIL):
                self._tras_acciones(salidas)
            return hechos
        except ParadaCanal:
            raise
        except Exception:
            log.exception("Fallo al revisar los mensajes del perfil")
            if self.conn.in_transaction:
                self.conn.rollback()
            return 0

    def _sesion(self, ahora: datetime) -> bool:
        """`comprobar_sesion` al empezar, al volver la computadora y cada 30 min. `c_user` distinto de
        `perfil_cuenta_id` → sesión cerrada. Devuelve True si se sabe la cuenta y hay sesión."""
        cuenta = config.leer(self.conn, "perfil_cuenta_id")
        lat = computadora.ultimo_latido(self.conn) or {}
        if cuenta and lat.get("cuenta") and lat["cuenta"] != cuenta:
            self.sesion_en = None  # la computadora ve otra cuenta: se comprueba ya
        if cuenta and self.sesion_en and ahora - self.sesion_en < CADA_SESION:
            return True
        if self.proxima_sesion is not None and ahora < self.proxima_sesion:
            return False  # §15.3: mientras falla, como mucho una prueba por minuto
        try:
            r = self.remoto().encargar("comprobar_sesion", {}, trabajos.PLAZO_LECTURA)
        except ErrorRed as e:
            if isinstance(e, ParadaCanal):
                raise
            log.warning("No se pudo comprobar la sesión del perfil: %s", e)
            if self.sesion_falla_desde is None:
                self.sesion_falla_desde = ahora
            self.proxima_sesion = ahora + REPROBAR_SESION
            return False
        self.sesion_falla_desde = self.proxima_sesion = None
        vista = r.get("cuenta_id")
        if r.get("sesion") is not True or not (isinstance(vista, str) and vista.isdigit() and len(vista) <= 30):
            raise ParadaCanal("sesion_cerrada", True, "la computadora no tiene la sesión de Facebook abierta")
        if cuenta and vista != cuenta:
            raise ParadaCanal("sesion_cerrada", True, "hay otra cuenta de Facebook abierta en la computadora")
        if not cuenta:
            config.guardar(self.conn, "perfil_cuenta_id", vista)
            log.info("Cuenta del perfil apuntada")
        self._apuntar_sesion_recuperada(ahora)
        self.sesion_en = ahora
        return True

    def _apuntar_sesion_recuperada(self, ahora: datetime) -> None:
        """Tras un «Facebook cerró la sesión», la primera comprobación buena lo deja en el registro (auditoría 7 dic:
        el registro solo enseñaba las paradas y no cuándo volvió la sesión)."""
        ultimo = self.conn.execute(
            "SELECT tipo FROM eventos WHERE plataforma = ? AND tipo IN ('perfil_sesion', 'perfil_sesion_ok') "
            "ORDER BY id DESC LIMIT 1", (PERFIL.plataforma,)).fetchone()
        if ultimo is None or ultimo[0] != "perfil_sesion":
            return
        with db.junto(self.conn):
            self.conn.execute("INSERT INTO eventos (tipo, detalle, creado_en, plataforma) VALUES "
                              "('perfil_sesion_ok', 'la computadora vuelve a tener la sesión de Facebook abierta', ?, ?)",
                              (iso(ahora), PERFIL.plataforma))
        log.info("Perfil: sesión de Facebook recuperada")

    def _posts(self, ahora: datetime) -> list[sqlite3.Row]:
        """Las publicaciones que se leen. Con «todas», solo las que tuvieron actividad en los últimos
        `perfil_dias_publicaciones` días (§42: antes contaba `primera_vez`, cuándo las descubrió el bot, y a la semana
        de instalarlo dejaba de leerlas todas)."""
        sql = "SELECT p.* FROM publicaciones p WHERE p.plataforma = ? AND p.activa = 1"
        args: tuple = (PERFIL.plataforma,)
        if config.leer(self.conn, "perfil_publicaciones") == "todas":
            sql += f" AND {ACTIVIDAD} > ?"
            args += (iso(ahora - timedelta(days=config.leer(self.conn, "perfil_dias_publicaciones"))),)
        return self.conn.execute(sql + " ORDER BY p.primera_vez DESC", args).fetchall()

    def _con_movimiento(self, post: sqlite3.Row, ahora: datetime) -> bool:
        if ahora - _fecha(post["primera_vez"]) < MOVIMIENTO_POST:
            return True
        return self.conn.execute("SELECT 1 FROM comentarios WHERE post_id = ? AND recibido_en > ? LIMIT 1",
                                 (post["id"], iso(ahora - MOVIMIENTO_COMENTARIO))).fetchone() is not None

    def _notificaciones(self, ahora: datetime) -> bool:
        """§30: cada 1–2 min, los avisos «X comentó tu publicación». True si leyó algo."""
        if self.proximas_notificaciones is not None and ahora < self.proximas_notificaciones:
            return False
        if not ritmo_perfil.cupo_notificaciones(self.conn, ahora):
            return False
        try:
            leido = self.remoto().encargar("leer_notificaciones", {}, PLAZO_NOTIFICACIONES)
        except ParadaCanal:
            raise
        except ErrorRed as e:
            log.warning("No se pudieron leer las notificaciones del perfil: %s", e)
            self.proximas_notificaciones = ahora + TRAS_FALLO_NOTIFICACIONES
            return True
        self._avisos(leido.get("avisos"), ahora)  # Plan 2.0: antes «publicaciones»
        self.proximas_notificaciones = ahora + ritmo_perfil.cada_notificaciones(self.rng)
        return True

    def _avisos(self, lista, ahora: datetime) -> None:
        """Un aviso cuya firma cambió desde la última lectura = comentario nuevo en esa publicación: se lee la
        primera. En la primera lectura solo se apuntan (lo de antes lo trae la vuelta lenta). Solo publicaciones
        activas. §42: una conocida que quedó fuera de la ventana vuelve a entrar (`vista_en`) y se lee ya; una propia
        que no conocemos se da de alta con la dirección del aviso y se lee ya (y se vuelve a leer la biografía, como
        mucho cada 5 min). Nunca se guarda un comentario de un aviso: solo dice qué leer."""
        if not isinstance(lista, list):
            return
        primera = self.firmas is None
        vistas = self.firmas or {}
        activas = {p["id"] for p in self._posts(ahora)}
        desconocida = False
        leidas: set[str] = set()
        for a in lista[:MAX_AVISOS]:
            if isinstance(a, dict) and "id" not in a:
                a = {**a, "id": a.get("post_id")}
            if not isinstance(a, dict) or not detector.RE_ID.fullmatch(str(a.get("id") or "")):
                continue
            if self._aviso_de_comentario(a, activas, leidas, ahora):
                continue
            firma = str(a.get("firma") or "")[:40]
            if not firma:
                continue
            pid = f"perfil:{a['id']}"
            antes = vistas.get(pid)
            vistas[pid] = firma
            if primera or antes == firma:
                continue
            fila = None if pid in activas else self.conn.execute(
                "SELECT activa FROM publicaciones WHERE id = ?", (pid,)).fetchone()
            if pid in activas or (fila is not None and fila["activa"] == 1):
                if pid not in activas:  # §42: conocida pero fuera de la ventana: el aviso la vuelve a meter
                    detector.marcar_vista(self.conn, pid, ahora)
                    log.info("Aviso nuevo en %s (fuera de la ventana): vuelve a entrar", pid)
                self._urgente(pid)
            elif fila is None and a.get("tuya") is True:
                desconocida = True
                # §42: el reel puede ser más antiguo que los 30 primeros de la biografía: se da de alta con el aviso.
                detector.alta_por_aviso(self.conn, a, ahora)
                if self.conn.execute("SELECT 1 FROM publicaciones WHERE id = ? AND activa = 1",
                                     (pid,)).fetchone():
                    self.por_aviso.add(pid)
                    self._urgente(pid)
                else:
                    self.por_dar_de_alta.add(pid)
        self.firmas = vistas
        if desconocida and (self.publicaciones_por_aviso is None
                            or ahora - self.publicaciones_por_aviso >= PUBLICACIONES_POR_AVISO):
            self.publicaciones_por_aviso = ahora
            self.proximas_publicaciones = ahora
            self.biografia_urgente = True

    def _aviso_de_comentario(self, a: dict, activas: set[str], leidas: set[str], ahora: datetime) -> bool:
        """Plan 2.0 (tarea 2): un aviso que trae su `comentario_id` (y no es agrupado) lleva el comentario directo a la
        cola: se lee ya esa publicación (con sus `conocidos`), una vez por publicación. Si el comentario ya está
        guardado, nada. True si el aviso queda atendido; False → sigue por la firma, como antes (agrupados y
        publicaciones que aún no son activas)."""
        cid = str(a.get("comentario_id") or "")
        if a.get("agrupado") or not detector.RE_ID.fullmatch(cid):
            return False
        pid = f"perfil:{a['id']}"
        if pid not in activas:
            return False
        if pid in leidas or (pid, cid) in self.avisos_leidos or self.conn.execute(
                "SELECT 1 FROM comentarios WHERE id = ?", (f"{pid}_{cid}",)).fetchone():
            return True
        post = next((p for p in self._posts(ahora) if p["id"] == pid), None)
        if post is None:  # la desactivaron a mitad de la vuelta
            return True
        leidas.add(pid)
        self.avisos_leidos.add((pid, cid))
        log.info("Aviso del comentario %s en %s: se lee ya", cid, pid)
        self._leer_post(post, ahora)
        return True

    def _urgente(self, pid: str) -> None:
        if pid not in self.urgentes:
            self.urgentes.append(pid)
            log.info("Aviso nuevo en %s: se lee ya", pid)

    def _lectura_urgente(self, ahora: datetime) -> bool:
        """Como mucho una lectura que pidió un aviso nuevo (§30, §33): su publicación o la biografía. True si leyó
        algo. Plan 2.0 (tarea 14): va antes que la cola."""
        while self.urgentes:
            pid = self.urgentes.pop(0)
            post = next((p for p in self._posts(ahora) if p["id"] == pid), None)
            if post is not None:
                return self._leer_post(post, ahora)
        if self.biografia_urgente:
            return self._leer_biografia(ahora)
        return False

    def _repaso(self, ahora: datetime) -> bool:
        """Como mucho una lectura de repaso: la biografía cada 5 min o la publicación a la que le toca. True si leyó
        algo. Plan 2.0 (C9): sin tope de lecturas por hora ni lectura lenta; cada publicación tiene su turno. Plan 2.0
        (tarea 14): va después de la cola (la biografía periódica no la pide ningún aviso: también es repaso)."""
        if self.proximas_publicaciones is None or ahora >= self.proximas_publicaciones:
            return self._leer_biografia(ahora)
        posts = [p for p in self._posts(ahora) if self.proxima_lectura.get(p["id"], ahora) <= ahora]
        if not posts:
            return False
        post = min(posts, key=lambda p: self.proxima_lectura.get(p["id"], datetime.min.replace(tzinfo=ahora.tzinfo)))
        return self._leer_post(post, ahora)

    def _leer_biografia(self, ahora: datetime) -> bool:
        """Publicaciones y reels de la biografía. Las que un aviso esperaba (§33) se leen en cuanto entran."""
        self.biografia_urgente = False
        try:
            datos = self.remoto().encargar("leer_publicaciones", {"reels": True}, trabajos.PLAZO_LECTURA)
            detector.guardar_publicaciones(self.conn, datos.get("publicaciones"), self.reloj())
            self.proximas_publicaciones = ahora + CADA_PUBLICACIONES
        except ParadaCanal:
            raise
        except (ErrorRed, ErrorPerfil) as e:  # §33: nunca se corta la vuelta (el DM va después)
            log.warning("No se pudieron leer las publicaciones del perfil: %s", e)
            self.proximas_publicaciones = ahora + TRAS_FALLO_LECTURA
            return True
        if self.por_dar_de_alta:
            activas = {p["id"] for p in self._posts(ahora)}
            for pid in sorted(self.por_dar_de_alta & activas):
                self.por_dar_de_alta.discard(pid)
                if pid not in self.urgentes:
                    self.urgentes.append(pid)
                    log.info("Publicación nueva avisada %s: se lee ya", pid)
        return True

    def _leer_post(self, post: sqlite3.Row, ahora: datetime) -> bool:
        r = self.remoto()
        pid = post["id"]
        completo = pid not in self.completo_en or ahora - self.completo_en[pid] >= REPASO_COMPLETO
        datos = {"post_id": pid.removeprefix("perfil:"), "conocidos": detector.conocidos(self.conn, pid),
                 "completo": completo, **r._url(post["enlace"])}
        try:
            leido = r.encargar("leer_comentarios", datos, trabajos.PLAZO_LECTURA)
        except ParadaCanal:
            raise
        except ErrorRed as e:
            log.warning("No se pudieron leer los comentarios de %s: %s", pid, e)
            self.proxima_lectura[pid] = ahora + TRAS_FALLO_LECTURA
            return True
        except ErrorPerfil as e:  # §33: borrada / no disponible. Antes cortaba la vuelta (sin DM) en cada vuelta
            log.warning("La publicación %s no se puede abrir (%s): no se vuelve a leer en 12 h", pid, e)
            self.proxima_lectura[pid] = ahora + NO_DISPONIBLE_PAUSA
            return True
        if leido.get("origen") == "reel_saltado":  # P11 (18 dic): el agente no abrió el visor del reel
            self._aviso_reel_saltado(pid, ahora)
            self.proxima_lectura[pid] = ahora + TRAS_FALLO_LECTURA
            return True
        # §42: la primera lectura de una publicación dada de alta por un aviso: el comentario del aviso (el primero
        # sin fecha de una lista del más nuevo al más viejo) no es `anterior`.
        aviso_nuevo = pid in self.por_aviso and leido.get("filtro") in (True, "recientes")
        detector.guardar_comentarios(self.conn, pid, leido.get("comentarios"), self.reloj(), aviso_nuevo=aviso_nuevo)
        self.por_aviso.discard(pid)
        if completo:
            self.completo_en[pid] = ahora
        self.proxima_lectura[pid] = ahora + ritmo_perfil.cada_comentarios(self._con_movimiento(post, ahora), self.rng)
        return True

    def _aviso_reel_saltado(self, pid: str, ahora: datetime) -> None:
        """Evento en el panel: los comentarios de ese reel no se pueden leer hasta que funcione la lectura directa.
        Como mucho uno por reel cada 6 h, para no llenar el registro."""
        if self.conn.execute("SELECT 1 FROM eventos WHERE tipo = 'reel_sin_leer' AND detalle LIKE ? AND creado_en > ? "
                             "LIMIT 1", (f"{pid}:%", iso(ahora - AVISO_REEL_SALTADO))).fetchone():
            return
        with self.conn:
            self.conn.execute(
                "INSERT INTO eventos (tipo, detalle, creado_en, plataforma) VALUES ('reel_sin_leer', ?, ?, ?)",
                (f"{pid}: no se pudieron leer sus comentarios sin abrir el visor; el bot no lo abre (evita leer los "
                 "de otro reel). Hace falta arreglar la lectura directa.", iso(ahora), PERFIL.plataforma))
        log.warning("Reel %s sin leer: la lectura directa falló y no se abre el visor (P11)", pid)

    def _bandeja(self, ahora: datetime) -> bool:
        if self.proxima_bandeja is not None and ahora < self.proxima_bandeja:
            return False
        if not ritmo_perfil.cupo_bandeja(self.conn, ahora):
            return False
        try:
            leido = self.remoto().encargar("leer_bandeja", bandeja.datos_trabajo(self.conn), trabajos.PLAZO_LECTURA)
        except ParadaCanal:
            raise
        except ErrorRed as e:
            log.warning("No se pudo leer la bandeja del perfil: %s", e)
            self.proxima_bandeja = ahora + TRAS_FALLO_LECTURA
            return True
        bandeja.guardar(self.conn, leido, self.reloj())
        self.proxima_bandeja = ahora + ritmo_perfil.cada_bandeja(self.rng)
        return True

    def _acciones(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM acciones WHERE plataforma = ?", (PERFIL.plataforma,)
                                 ).fetchone()[0]

    def _paso(self, ahora: datetime, modo: str) -> bool:
        """Un comentario de la cola, respetando el ritmo. True si hizo algo. §42: tras un mensaje antiguo, un
        comentario nuevo no espera la pausa entera (`_adelantar`)."""
        adelantado = False
        if self.proximo_paso is not None and ahora < self.proximo_paso:
            if not self._adelantar(ahora):
                return False
            adelantado = True
        if modo != "activo" or procesar.circuito_abierto(self.conn, ahora, PERFIL) is not None:
            return False  # Plan 2.0 (P6): frenado o con el cortacircuitos abierto, la cola espera
        antes, salidas = self._acciones(), self.remoto().salidas
        atendidos = procesar.procesar_lote(self.conn, self.remoto(), ahora, self.rng, maximo=1, reloj=self.reloj,
                                           canal=PERFIL)
        antiguo = False
        if not adelantado and not atendidos and self._acciones() == antes:
            # §38: sin nada nuevo, un mensaje antiguo con palabra clave (si está encendido y queda cupo).
            try:
                antiguos.atender(self.conn, self.remoto(), self.reloj(), self.rng)
            except ParadaCanal:
                raise
            except Exception:  # un fallo de lo antiguo nunca corta la vuelta (bandeja y mensajes van después)
                log.exception("Fallo al atender lo antiguo del perfil")
                if self.conn.in_transaction:
                    self.conn.rollback()
            antiguo = self._acciones() != antes
        if self._acciones() == antes:
            return bool(atendidos)  # reglas (saltado, simulado…): sin pausa
        self._tras_acciones(salidas, antiguo=antiguo)
        return True

    def _adelantar(self, ahora: datetime) -> bool:
        """§42: la pausa en curso es la de un mensaje antiguo, ya pasó la mínima (30 s) y hay un comentario nuevo
        listo en la cola: el paso va ya. Lo antiguo nunca retrasa lo nuevo."""
        if self.antiguo_en is None or ahora < self.antiguo_en + ritmo_perfil.PAUSA_MINIMA:
            return False
        marcas = ",".join("?" * len(procesar.EN_COLA))
        return self.conn.execute(
            f"SELECT 1 FROM comentarios WHERE plataforma = ? AND estado IN ({marcas}) "
            "AND (listo_desde IS NULL OR listo_desde <= ?) LIMIT 1",
            (PERFIL.plataforma, *procesar.EN_COLA, iso(ahora))).fetchone() is not None

    def _tras_acciones(self, salidas_antes: int, antiguo: bool = False) -> None:
        """Si algo pudo salir en Facebook, la pausa de siempre. Si no (p. ej. la pública no encontró el comentario),
        30–60 s: un intento fallido no gasta el turno de los DMs de detrás (CONTRATOS §22). `antiguo` (§42): lo que
        salió es un mensaje antiguo (§38)."""
        segundo = self._segundo_paso() if self.remoto().salidas != salidas_antes else None
        if segundo is not None:
            # Salió el primer paso (pública o DM, al azar) y el segundo espera sus 5-20 s, no la pausa entera. Tras el
            # segundo paso siempre va la pausa entera (lo último ya no es un primer paso pendiente).
            self.proximo_paso = segundo
        elif self.remoto().salidas != salidas_antes:
            self._pausar(antiguo)
        else:
            self.proximo_paso = self.reloj() + ritmo_perfil.pausa_sin_salida(self.rng)
        self.antiguo_en = self.reloj() if antiguo else None

    def _segundo_paso(self) -> datetime | None:
        """¿Lo último que hizo el perfil fue el primer paso de un comentario (la pública o el DM) que sigue esperando
        el otro, y toca en los próximos 20 s? Entonces, cuándo. Solo ese comentario: otros que esperan su segundo paso
        (p. ej. «Reintentar» del panel, o un DM que se reintenta más tarde) no adelantan nada ni cortan la vuelta."""
        f = self.conn.execute(
            "SELECT c.estado, c.listo_desde, a.tipo FROM acciones a JOIN comentarios c ON c.id = a.comentario_id "
            "WHERE a.id = (SELECT MAX(id) FROM acciones WHERE plataforma = ?) AND a.tipo IN ('respuesta', 'dm')",
            (PERFIL.plataforma,)).fetchone()
        if f is None or (f["tipo"], f["estado"]) not in (("respuesta", procesar.PUBLICA_ENVIADA),
                                                          ("dm", procesar.DM_ENVIADO)):
            return None
        ahora = self.reloj()
        if f["listo_desde"] is None:
            return ahora
        cuando = _fecha(f["listo_desde"])
        return max(ahora, cuando) if cuando <= ahora + ENTRE_PASOS_MAX else None

    def _pausar(self, antiguo: bool = False) -> None:
        """La pausa tras una acción que sale (DM, respuesta o mensaje por Messenger): 45-75 s (Plan 2.0, D2), sin
        descansos largos (D3). §42: lo antiguo lleva la misma pausa (los antiguos siguen espaciados)."""
        momento = self.reloj()
        self.proximo_paso = momento + ritmo_perfil.pausa(self.conn, momento, self.rng)

    def _con_cola(self) -> bool:
        marcas = ",".join("?" * len(procesar.EN_COLA))
        return self.conn.execute(f"SELECT 1 FROM comentarios WHERE plataforma = ? AND estado IN ({marcas}) LIMIT 1",
                                 (PERFIL.plataforma, *procesar.EN_COLA)).fetchone() is not None

    def _autoprueba(self, ahora: datetime) -> None:
        """Una vez al día, con la cola vacía: el agente abre cada pantalla sin actuar y mira los selectores."""
        dia = ahora.astimezone(ZoneInfo(config.leer(self.conn, "perfil_zona"))).date()
        if self.autoprueba_dia == dia or not config.leer(self.conn, "perfil_cuenta_id"):
            return
        self.autoprueba_dia = dia
        try:
            r = self.remoto().encargar("autoprueba", {}, trabajos.PLAZO_LECTURA)
        except ErrorRed as e:
            if isinstance(e, ParadaCanal):
                raise
            log.warning("Autoprueba del perfil sin resultado: %s", e)
            return
        if r.get("correcta") is False:
            fallos = r.get("fallos") if isinstance(r.get("fallos"), list) else []
            detalle = ", ".join(str(f)[:60] for f in fallos[:10]) or "sin detalle"
            with db.junto(self.conn):
                self.conn.execute("INSERT INTO eventos (tipo, detalle, creado_en, plataforma) VALUES "
                                  "('perfil_autoprueba', ?, ?, ?)", (f"Facebook cambió algo: {detalle}"[:500],
                                                                     iso(ahora), PERFIL.plataforma))
            freno_perfil.alertar(self.conn, Alerta("perfil_autoprueba", "🟠 Facebook cambió algo en el perfil",
                                                    "La prueba diaria del perfil encontró pantallas que no reconoce: "
                                                    f"{detalle}.\n\nReenvía este correo a soporte."), ahora)

    def _parada(self, p: ParadaCanal, ahora: datetime) -> None:
        tid, tipo, cid = (self._remoto.ultimo if self._remoto and self._remoto.ultimo else (None, "", None))
        modo = freno_perfil.aplicar(self.conn, p, ahora, f"trabajo {tipo}" if tipo else "", trabajo_id=tid)
        log.warning("Parada del perfil (%s) en el trabajo %s: %s", p.clase_parada, tipo or "—", modo)
        self.proximo_paso = None
        self.sesion_en = None  # §12.5: al reintentar solo, lo primero es comprobar la sesión

    # ------------------------------------------------------------ una vuelta

    def vuelta(self) -> float:
        """Una vuelta. Devuelve cuántos segundos esperar antes de la siguiente."""
        ahora = self.reloj()
        self._latido(ahora)
        pc = computadora.estado(self.conn, ahora)
        computadora.vigilar(self.conn, ahora)
        if pc != self.pc_antes:
            self.sesion_en = None  # la computadora volvió (o cambió): se comprueba la sesión otra vez
            self.sesion_falla_desde = self.proxima_sesion = None
            self.pc_antes = pc
        modo = self._modo(ahora, pc)
        hizo = False
        try:
            if not _correo_listo():
                alertas.apuntar_sin_correo(self.conn, ahora, PERFIL)
                self._mensajes(ahora, puede=False)
                return ESPERA_LARGA
            if pc == "conectada" and modo == "activo" and not self._ventana() and not self._con_cola():
                self._autoprueba(ahora)  # Plan 2.0 (D3): sin descanso, una vez al día con la cola vacía
            # §15, punto 10: con «Pausa» puesta no se lee nada, aunque el perfil esté frenado. §15, punto 3: con la
            # ventana de inicio de sesión abierta, tampoco se encarga nada de Facebook.
            if pc != "conectada" or modo not in ("activo", PERFIL.modo_freno, "computadora_con_problemas") \
                    or config.leer(self.conn, "perfil_orden_pausa") or self._ventana():
                self._mensajes(ahora, puede=False)
                return ESPERA_LARGA
            if not self._sesion(ahora):
                self._mensajes(ahora, puede=False)
                return ESPERA_LARGA
            if modo == "computadora_con_problemas":
                modo = self._modo(ahora, pc)  # la sesión respondió: vuelve a `activo`
            # §30: si la computadora deja de dar señales a mitad de vuelta, no se encarga nada más (cada trabajo sin
            # entregar hacía esperar su plazo entero: con las notificaciones, hasta 13 min sin ver que se apagó).
            # §31: el paso de la cola (el DM) va justo después de leer los comentarios, antes que la bandeja.
            # Plan 2.0 (tarea 14, §8.2): notificaciones > lo que pidió un aviso > cola > repaso > bandeja. Un comentario
            # recién avisado ya no espera detrás de la lectura de repaso.
            cola = lambda t: self._paso(t, freno_perfil.revisar(self.conn, t))  # noqa: E731
            pasos = (self._notificaciones, self._lectura_urgente, cola, self._repaso, self._bandeja,
                     lambda t: bool(self._mensajes(t, puede=True)))
            if self._segundo_paso() is not None:
                # Entre el primer y el segundo paso de un comentario, solo sus 5-20 s; nada de lecturas en medio.
                falta = (self.proximo_paso - self.reloj()).total_seconds() if self.proximo_paso else 0.0
                if falta > 0:
                    return max(ESPERA_CORTA, falta)
                pasos = (cola, *pasos[:2], *pasos[3:])
            for paso in pasos:
                if computadora.estado(self.conn, self.reloj()) != "conectada":
                    return ESPERA_CORTA
                hizo |= paso(self.reloj())
                if paso is cola and pasos[0] is not cola and self._segundo_paso() is not None:
                    break  # acaba de salir el primer paso; el segundo a los 5-20 s, sin repaso en medio
        except ParadaCanal as p:
            if self.conn.in_transaction:
                self.conn.rollback()
            self._parada(p, self.reloj())
            return ESPERA_CORTA
        return ESPERA_CORTA if hizo else ESPERA_LARGA


# ---------------------------------------------------------------- proceso


def candado(carpeta: Path | None = None):
    """Un solo proceso `perfil` por carpeta de datos (candado sobre `perfil.lock`, también en Windows). Devuelve el
    archivo abierto o None si ya hay otro."""
    from bot import candado as candados

    return candados.tomar((carpeta or config.carpeta_datos(crear=True)) / ARCHIVO_CANDADO)


def arrancar(conn: sqlite3.Connection, ahora: datetime) -> tuple[int, int]:
    """Al arrancar (regla 7): trabajos a medias cerrados y confirmaciones colgadas revisadas."""
    bandeja.arreglo_chats_antiguos(conn, ahora)  # CONTRATOS §15.12, una sola vez
    cancelados, caducados = trabajos.recuperar_al_arrancar(conn, ahora)
    if cancelados or caducados:
        with db.junto(conn):
            detalle = (f"al arrancar: {cancelados} trabajo(s) sin entregar cancelados y {caducados} entregado(s) "
                       "sin resultado caducados (inciertos: no se repiten)")
            conn.execute("INSERT INTO eventos (tipo, detalle, creado_en, plataforma) VALUES ('perfil_arranque', ?, ?, ?)",
                         (detalle, iso(ahora), PERFIL.plataforma))
    procesar.confirmaciones_colgadas(conn, ahora, PERFIL)
    return cancelados, caducados


def bucle(parar: threading.Event, conn: sqlite3.Connection | None = None) -> None:
    """Trabaja hasta que `parar` se active. Un fallo inesperado en una vuelta se apunta y se sigue."""
    propia = conn is None
    conn = conn or db.conectar()
    try:
        arrancar(conn, trabajos.ahora())
        cerebro = Cerebro(conn)
        log.info("Proceso «perfil» arrancado")
        while not parar.is_set():
            try:
                espera = cerebro.vuelta()
            except Exception as e:  # el bucle no muere
                log.exception("Fallo en una vuelta del perfil")
                if conn.in_transaction:
                    conn.rollback()
                try:
                    with db.junto(conn):
                        conn.execute("INSERT INTO eventos (tipo, detalle, creado_en, plataforma) VALUES "
                                     "('error', ?, ?, ?)", (f"perfil: {type(e).__name__}: {e}"[:500],
                                                           iso(trabajos.ahora()), PERFIL.plataforma))
                except Exception as e2:  # noqa: BLE001
                    log.debug("No se pudo apuntar el fallo: %s", e2)
                espera = ESPERA_LARGA
            parar.wait(espera)
    finally:
        if propia:
            conn.close()
        log.info("Proceso «perfil» parado")
