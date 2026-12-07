"""Proceso «trabajar» (CONTRATOS.md §5): la cola de trabajo.

Cada vuelta:
1. Latido en `estado_bot` (aunque esté parado: así el panel sabe que el proceso vive).
2. Modo: `apagado` (panel) → nada. `limite_meta` → espera a `frenado_hasta` y vuelve solo a `activo` (`Freno.estado`).
   `parado_revision` / `token_invalido` → nada; a los 15 min vuelve solo a `activo` para probar otra vez (CONTRATOS
   §12), o antes si una persona pulsa «Reanudar». «Pausar» del panel (`orden_pausa`) → modo `pausado`; al quitarlo,
   vuelve a `activo`.
3. Descanso de noche (`descanso`, por defecto 02:00–06:00 en la zona del cliente): no sale nada; solo se registran los
   leads. La Página ya no tiene la pausa de 30 min del cortacircuitos (§12).
4. Graph: se crea con los secretos del `.env` y se rehace si el `.env` cambia (token nuevo guardado en Conexión). Si
   faltan secretos META_*, no peta: evento (como mucho uno por hora) y espera.
5. `procesar_mensajes` SIEMPRE (los leads se registran aunque el bot esté parado; la confirmación espera a que esté
   activo) y, si está activo, `procesar_lote`; `leads.reintentar` cada minuto; limpieza una vez al día.
6. Espera: corta (1–3 s) si hubo trabajo, larga (10 s) si no. `parar.set()` corta la espera y sale limpio.

Las alertas de latido, cola grande y resumen las revisa el vigilante del panel (`alertas.vigilar_una_vez`): si las
revisaran los dos procesos, podrían salir correos repetidos.

Este proceso trabaja SOLO con el canal de la Página (`CANAL = PAGINA`): su cola, sus mensajes, su fila de `estado_bot`
y sus ajustes. Nunca toca filas del perfil (CONTRATOS §8).
"""

from __future__ import annotations

import logging
import random
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

from bot import alertas, config, db, graph, leads, limpieza, procesar, ritmo
from bot.canal import PAGINA
from bot.freno import Freno
from bot.ritmo import _fecha, iso

log = logging.getLogger("bot.trabajador")

ESPERA_CORTA = (1.0, 3.0)
ESPERA_LARGA = 10.0
ESPERA_SIN_SECRETOS = 30.0
CADA_LEADS = timedelta(minutes=1)
CADA_LIMPIEZA = timedelta(days=1)
# Con la Página sin conectar (p. ej. el cliente solo usa el perfil) basta un aviso al día (auditoría 7 dic: uno cada hora
# llenaba el registro). Se mira el último de la base, así que un reinicio no lo adelanta.
AVISO_SIN_SECRETOS = timedelta(days=1)


CANAL = PAGINA


def _correo_listo() -> bool:
    """CONTRATOS §13: sin correo de alertas el bot no escribe a nadie (nadie se enteraría de una parada)."""
    return alertas.correo_configurado()


def _ahora() -> datetime:
    return datetime.now(UTC)


class Trabajador:
    """El estado que vive entre vueltas (todo lo importante está en la base; esto solo evita repetir trabajo)."""

    def __init__(self, conn, graph_factory=graph.desde_entorno, rng: random.Random | None = None,
                 espera_corta: tuple[float, float] = ESPERA_CORTA, espera_larga: float = ESPERA_LARGA,
                 espera_sin_secretos: float = ESPERA_SIN_SECRETOS):
        self.conn = conn
        self.espera_sin_secretos = espera_sin_secretos
        self.graph_factory = graph_factory
        self.rng = rng or random.Random()
        self.espera_corta = espera_corta
        self.espera_larga = espera_larga
        self.graph = None
        self._huella_env = None
        self._ultimo_aviso_secretos: datetime | None = None
        self._ultimos_leads: datetime | None = None
        self._ultima_limpieza: datetime | None = None

    # ------------------------------------------------------------ graph

    @staticmethod
    def _huella() -> tuple | None:
        ruta = config.carpeta_datos() / ".env"
        try:
            st = ruta.stat()
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    def _graph(self, ahora: datetime):
        huella = self._huella()
        if self.graph is not None and huella == self._huella_env:
            return self.graph
        try:
            nuevo = self.graph_factory()
        except graph.SinSecretos as e:
            self._cerrar_graph()
            if self._ultimo_aviso_secretos is None:
                ultimo = self.conn.execute("SELECT MAX(creado_en) FROM eventos WHERE tipo = 'sin_secretos'").fetchone()[0]
                self._ultimo_aviso_secretos = _fecha(ultimo) if ultimo else None
            if self._ultimo_aviso_secretos is None or ahora - self._ultimo_aviso_secretos >= AVISO_SIN_SECRETOS:
                self._ultimo_aviso_secretos = ahora
                log.warning("Sin conexión con la Página: %s", e)
                with db.junto(self.conn):
                    self.conn.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('sin_secretos', ?, ?)",
                                      (f"Falta conectar la Página de Facebook: {e}"[:500], iso(ahora)))
            return None
        self._cerrar_graph()
        self.graph, self._huella_env = nuevo, huella
        return nuevo

    def _cerrar_graph(self) -> None:
        if self.graph is not None and hasattr(self.graph, "cerrar"):
            try:
                self.graph.cerrar()
            except Exception as e:  # noqa: BLE001 — cerrar nunca tumba la vuelta
                log.debug("No se pudo cerrar el cliente de Graph: %s", e)
        self.graph = None

    # ------------------------------------------------------------ una vuelta

    def _latido(self, ahora: datetime) -> None:
        with db.junto(self.conn):
            self.conn.execute("UPDATE estado_bot SET ultimo_latido = ? WHERE id = ?", (iso(ahora), CANAL.fila_estado))

    def _modo(self, ahora: datetime) -> str:
        """Modo después de aplicar la vuelta sola de `limite_meta` y la pausa del panel."""
        cfg = config.leer_todo(self.conn)
        if cfg["apagado"]:
            return "apagado"
        modo = Freno(self.conn, CANAL).estado(ahora).modo
        if cfg["orden_pausa"] and modo == "activo":
            Freno(self.conn, CANAL).poner("pausado", ahora, "En pausa desde el panel", "pausa", "pausado desde el panel")
            return "pausado"
        if not cfg["orden_pausa"] and modo in ("pausado", "apagado"):
            Freno(self.conn, CANAL).poner("activo", ahora, "Activo", "reanudar", "fin de la pausa del panel")
            return "activo"
        return modo

    def vuelta(self, ahora: datetime | None = None) -> float:
        """Una vuelta. Devuelve cuántos segundos esperar antes de la siguiente. Sin `ahora` (el bucle de verdad), la
        hora se recalcula para cada comentario del lote."""
        reloj = None if ahora else _ahora
        ahora = ahora or _ahora()
        self._latido(ahora)
        self._tareas(ahora)
        modo = self._modo(ahora)
        if ritmo.fin_descanso(self.conn, ahora):
            # Descanso de noche (§12, punto 7): no sale nada. Los leads se registran y avisan igual (sin Graph, la
            # confirmación y la información por Messenger esperan a las 06:00).
            self._mensajes(None, ahora)
            return self.espera_larga
        if not _correo_listo():
            # CONTRATOS §13: sin correo de alertas no sale nada; los leads se registran igual (sin Graph).
            alertas.apuntar_sin_correo(self.conn, ahora, CANAL)
            self._mensajes(None, ahora)
            return self.espera_larga
        g = self._graph(ahora)
        # Los leads se registran siempre, esté como esté el bot (decisión del usuario); la confirmación por
        # Messenger solo sale con el bot activo (lo decide `procesar.confirmar_pendientes`).
        revisados = self._mensajes(g, ahora)
        if modo != "activo" or procesar.circuito_abierto(self.conn, ahora, CANAL):
            # Sin DMs (límite de Meta o Meta caído): si toca, sigue el desborde (CONTRATOS §5, modo desborde).
            if g is None or procesar.desborde_por_modo(self.conn, ahora, CANAL) is None:
                return self.espera_larga
            atendidos = procesar.procesar_lote(self.conn, g, ahora, self.rng, reloj=reloj, solo_desborde=True,
                                               canal=CANAL)
            return self.rng.uniform(*self.espera_corta) if atendidos or revisados else self.espera_larga
        if g is None:
            return self.espera_sin_secretos
        atendidos = procesar.procesar_lote(self.conn, g, ahora, self.rng, reloj=reloj, canal=CANAL)
        if atendidos or revisados:
            return self.rng.uniform(*self.espera_corta)
        return self.espera_larga

    def _mensajes(self, g, ahora: datetime) -> int:
        try:
            return procesar.procesar_mensajes(self.conn, g, ahora, canal=CANAL)
        except Exception:
            log.exception("Fallo al revisar los mensajes")
            if self.conn.in_transaction:
                self.conn.rollback()
            return 0

    def _tareas(self, ahora: datetime) -> None:
        """Lo que no depende de Meta: reintentos de leads y limpieza diaria. Nunca tumba la vuelta."""
        if self._ultimos_leads is None or ahora - self._ultimos_leads >= CADA_LEADS:
            self._ultimos_leads = ahora
            try:
                with alertas.tiempo_smtp(procesar.TIEMPO_SMTP_TRABAJADOR):  # un correo lento no para la cola
                    leads.reintentar(self.conn, ahora)
                procesar.confirmaciones_colgadas(self.conn, ahora, CANAL)
            except Exception:
                log.exception("Fallo al reintentar los leads")
            try:  # §12: «el bot volvió a funcionar solo» y personas que necesitan atención (correos agrupados)
                procesar.revisar_recuperacion(self.conn, ahora, CANAL)
                procesar.avisar_atencion(self.conn, ahora, CANAL)
            except Exception:
                log.exception("Fallo al revisar los avisos de la Página")
        if self._ultima_limpieza is None or ahora - self._ultima_limpieza >= CADA_LIMPIEZA:
            self._ultima_limpieza = ahora
            try:
                limpieza.podar_base(self.conn, ahora)
                limpieza.podar_carpetas(ahora)
            except Exception:
                log.exception("Fallo en la limpieza diaria")

    def cerrar(self) -> None:
        self._cerrar_graph()


ARCHIVO_CANDADO = "trabajar.lock"


def candado(carpeta: Path | None = None):
    """Un solo proceso «trabajar» por carpeta de datos (candado sobre `trabajar.lock`, también en Windows). Devuelve
    el archivo abierto (mantenerlo abierto = mantener el candado) o None si ya hay otro proceso trabajando."""
    from bot import candado as candados

    return candados.tomar((carpeta or config.carpeta_datos(crear=True)) / ARCHIVO_CANDADO)


def bucle(parar: threading.Event, graph_factory=graph.desde_entorno, conn=None,
          espera_corta: tuple[float, float] = ESPERA_CORTA, espera_larga: float = ESPERA_LARGA,
          espera_sin_secretos: float = ESPERA_SIN_SECRETOS) -> None:
    """Trabaja hasta que `parar` se active. Un fallo inesperado en una vuelta se apunta y se sigue (con espera)."""
    propia = conn is None
    conn = conn or db.conectar()
    try:
        procesar.confirmaciones_colgadas(conn, _ahora(), CANAL)
    except Exception:
        log.exception("No se pudieron revisar las confirmaciones a medias")
    t = Trabajador(conn, graph_factory, espera_corta=espera_corta, espera_larga=espera_larga,
                   espera_sin_secretos=espera_sin_secretos)
    log.info("Proceso «trabajar» arrancado")
    try:
        while not parar.is_set():
            try:
                espera = t.vuelta()
            except Exception as e:  # el bucle no muere: lo apunta y espera
                log.exception("Fallo en una vuelta del bucle")
                if conn.in_transaction:
                    conn.rollback()
                try:
                    with db.junto(conn):
                        conn.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('error', ?, ?)",
                                     (f"bucle: {type(e).__name__}: {e}"[:500], iso(_ahora())))
                except Exception as e2:  # noqa: BLE001 — p. ej. disco lleno: ya está en el log
                    log.debug("No se pudo apuntar el fallo en eventos: %s", e2)
                espera = espera_larga
            parar.wait(espera)
    finally:
        t.cerrar()
        if propia:
            conn.close()
        log.info("Proceso «trabajar» parado")
