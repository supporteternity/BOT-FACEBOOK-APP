"""Freno del perfil (DISENO-PERFIL.md §4; CONTRATOS.md §9.5). Ante la duda, parar; nunca resolver nada solo.

Recibe las `ParadaCanal` que devuelve el agente y decide el modo de la fila 2 de `estado_bot`:

| Clase                                   | Modo              | Quién lo quita                                   |
|-----------------------------------------|-------------------|--------------------------------------------------|
| `sesion_cerrada`                        | `sesion_cerrada`  | una persona: INICIAR-SESION y «Reanudar»          |
| `demasiado_rapido`, `restringido`       | `frenado` 24 h → 48 h; el 3.º en 7 días `parado_revision` | solo, al acabar la espera |
| `verificacion`, `captcha`, `suspendida`, `contenido`, `desconocido` | `parado_revision` | una persona |

Cada parada manda un correo. El freno de la Página no se toca. Si la parada vino de una respuesta de desborde, el
evento `perfil_frenado` empieza por «respuesta de desborde»: `procesar.desborde_por_modo` tampoco sigue con el
desborde hasta que pase la espera.
"""

from __future__ import annotations

import inspect
import logging
import sqlite3
from datetime import datetime, timedelta

from bot import alertas, db, redaccion
from bot.canal import PERFIL, ParadaCanal
from bot.freno import Alerta, Freno
from bot.procesar import QUE_DESBORDE
from bot.ritmo import _fecha, iso

log = logging.getLogger("bot.perfil.freno")

ESPERAS = (timedelta(hours=24), timedelta(hours=48))
VENTANA_FRENOS = timedelta(days=7)
CLASES_FRENO = ("demasiado_rapido", "restringido")
MODOS_PERSONA = ("parado_revision", "sesion_cerrada")
QUE_HACER_VENTANA = ("En la computadora del bot, abre la ventana de Chrome del bot, resuelve lo que pide Facebook y "
                     "pulsa «Reanudar» en el panel (Inicio del perfil).")
EXPLICACION = {
    "verificacion": "Facebook pide confirmar la identidad de la cuenta (código, foto o verificación)",
    "captcha": "Facebook pide resolver un captcha",
    "suspendida": "Facebook dice que la cuenta está suspendida o inhabilitada",
    "contenido": "Facebook bloqueó un mensaje por su contenido (el enlace)",
    "desconocido": "Facebook enseñó un aviso o una ventana que el bot no conoce",
}


def alertar(conn: sqlite3.Connection, alerta: Alerta, ahora: datetime) -> bool:
    """Correo del perfil: SMTP de 10 s como mucho y nunca dentro de una transacción. Si `alertas.enviar_alerta` ya
    sabe de canales (revisión de P1 en main), la alerta va con el canal perfil."""
    if conn.in_transaction:
        log.error("Alerta «%s» no enviada: había una transacción abierta", alerta.asunto)
        return False
    try:
        with alertas.tiempo_smtp(10.0):
            if "canal" in inspect.signature(alertas.enviar_alerta).parameters:
                return alertas.enviar_alerta(conn, alerta, ahora, canal=PERFIL)
            return alertas.enviar_alerta(conn, alerta, ahora)
    except Exception:  # el correo nunca tumba al cerebro
        log.exception("No se pudo enviar la alerta «%s»", alerta.asunto)
        return False


def _captura(conn: sqlite3.Connection, trabajo_id: int | None) -> str | None:
    if trabajo_id is None:
        return None
    fila = conn.execute("SELECT captura FROM eventos WHERE tipo = 'perfil_captura' AND detalle LIKE ? "
                        "ORDER BY id DESC LIMIT 1", (f"captura borrosa del trabajo {int(trabajo_id)} %",)).fetchone()
    return fila[0] if fila else None


def aplicar(conn: sqlite3.Connection, p: ParadaCanal, ahora: datetime, que: str = "",
            desborde: bool = False, trabajo_id: int | None = None) -> str:
    """Para el perfil según la clase de la parada. Devuelve el modo en que queda."""
    clase = p.clase_parada
    freno = Freno(conn, PERFIL)
    detalle = f"{QUE_DESBORDE + ': ' if desborde else ''}{que + ': ' if que else ''}{clase}: {p.mensaje}"[:500]
    captura = _captura(conn, trabajo_id)
    if clase == "sesion_cerrada":
        freno.poner("sesion_cerrada", ahora, "Facebook cerró la sesión del perfil", "perfil_sesion", detalle)
        alertar(conn, Alerta("necesita_persona", redaccion.asunto(redaccion.TE_NECESITA,
                                                                   "Hay que volver a entrar en Facebook (perfil)"),
                              "La sesión de Facebook del perfil se cerró (o hay otra cuenta dentro). El perfil se paró "
                              "y no escribe a nadie. La Página sigue.\n\nQué hay que hacer: en la computadora del bot, "
                              "abre «Iniciar sesión de Facebook del bot», entra con la cuenta del perfil y pulsa "
                              "«Reanudar» en el panel." + redaccion.tecnico(detalle), captura), ahora)
        return "sesion_cerrada"
    if clase in CLASES_FRENO:
        previos = conn.execute("SELECT COUNT(*) FROM eventos WHERE tipo = ? AND plataforma = ? AND creado_en > ?",
                               (PERFIL.ev_limite, PERFIL.plataforma, iso(ahora - VENTANA_FRENOS))).fetchone()[0]
        if previos < len(ESPERAS):
            espera = ESPERAS[previos]
            horas = int(espera.total_seconds() // 3600)
            with db.junto(conn):
                freno.poner(PERFIL.modo_freno, ahora, f"Facebook frenó al perfil: pausa de {horas} h",
                            PERFIL.ev_limite, detalle, ahora + espera)
                conn.execute("UPDATE estado_bot SET nivel_ritmo = ? WHERE id = ?", (previos + 1, PERFIL.fila_estado))
            alertar(conn, Alerta("frenado", redaccion.asunto(redaccion.SOLO_AVISO,
                                                              f"Facebook frenó al perfil: pausa de {horas} h"),
                                  f"Facebook pidió al perfil que vaya más despacio. El perfil no manda mensajes "
                                  f"privados durante {horas} h y después sigue solo. Mientras tanto responde en público "
                                  "con el texto de desborde (si Facebook frena también eso, espera). La Página sigue."
                                  + redaccion.tecnico(detalle), captura), ahora)
            return PERFIL.modo_freno
        # 3.º aviso en 7 días: que decida una persona.
        freno.poner("parado_revision", ahora, "Facebook frenó al perfil 3 veces en 7 días", "perfil_revision", detalle)
        alertar(conn, Alerta("necesita_persona", redaccion.asunto(redaccion.TE_NECESITA,
                                                                   "Facebook frenó al perfil 3 veces esta semana"),
                              "Facebook frenó al perfil por tercera vez en 7 días. El perfil se paró y no escribe a "
                              "nadie hasta que una persona decida. Lo más prudente es bajar el tope diario del perfil "
                              "antes de pulsar «Reanudar». La Página sigue." + redaccion.tecnico(detalle), captura),
                 ahora)
        return "parado_revision"
    explicacion = EXPLICACION.get(clase, EXPLICACION["desconocido"])
    freno.poner("parado_revision", ahora, f"Parado: {explicacion}", "perfil_revision", detalle)
    critico = clase == "suspendida"
    alertar(conn, Alerta("necesita_persona", redaccion.asunto(
        redaccion.TE_NECESITA, "La cuenta del perfil está suspendida" if critico else "El perfil necesita a una persona"),
        f"{explicacion}. El perfil se paró y no escribe a nadie. La Página sigue.\n\nQué hay que hacer: "
        + ("avisa a soporte cuanto antes." if critico else QUE_HACER_VENTANA) + redaccion.tecnico(detalle), captura),
        ahora)
    return "parado_revision"


def revisar(conn: sqlite3.Connection, ahora: datetime) -> str:
    """Modo actual del perfil. `frenado` vuelve solo a `activo` al acabar la espera."""
    e = conn.execute("SELECT modo, frenado_hasta FROM estado_bot WHERE id = ?", (PERFIL.fila_estado,)).fetchone()
    if e["modo"] == PERFIL.modo_freno and (not e["frenado_hasta"] or ahora >= _fecha(e["frenado_hasta"])):
        Freno(conn, PERFIL).poner("activo", ahora, "Activo", "reanudar", "fin de la espera del freno del perfil")
        return "activo"
    return e["modo"]


def reanudar(conn: sqlite3.Connection, ahora: datetime) -> None:
    """«Reanudar» del panel (fase P5): una persona resolvió lo que paró al perfil."""
    Freno(conn, PERFIL).reanudar_manual(ahora)
