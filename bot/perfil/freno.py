"""Freno del perfil (DISENO-PERFIL.md §4; CONTRATOS.md §9.5 y §12.5).

«Que el bot no se frene» (decisión del usuario, 1 dic, CONTRATOS §12.5): las paradas que antes esperaban a una persona
(`sesion_cerrada`, `parado_revision`) se reintentan solas cada 15 min (la vuelta siguiente comprueba la sesión antes de
escribir a nadie); el correo sale al pararse y, si sigue, uno al día. El freno de Facebook se respeta siempre: el 3.º
en 7 días espera 48 h en vez de parar. «Reanudar» sigue valiendo.

Recibe las `ParadaCanal` que devuelve el agente y decide el modo de la fila 2 de `estado_bot`:

| Clase                                   | Modo              | Quién lo quita                                   |
|-----------------------------------------|-------------------|--------------------------------------------------|
| `sesion_cerrada`                        | `sesion_cerrada`  | una persona: INICIAR-SESION y «Reanudar»          |
| `demasiado_rapido`, `restringido`       | `frenado` 24 h → 48 h; el 3.º en 7 días `parado_revision` | solo, al acabar la espera |
| `verificacion`, `captcha`, `desconocido` | `parado_revision` (se prueba otra vez solo cada 15 min) | solo o una persona |
| `contenido`, `suspendida` (§15, punto 9) | `parado_revision` sin reintento solo | una persona («Reanudar» / «Ya entré») |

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
REPROBAR = timedelta(minutes=15)  # §12.5: las paradas se prueban otra vez solas
SIN_REINTENTO = ("contenido", "suspendida")  # §15, punto 9: estas no; solo «Reanudar» o «Ya entré»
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


def _alertar_parada(conn: sqlite3.Connection, alerta: Alerta, ahora: datetime) -> None:
    """Correo de una parada que se reintenta sola: al pararse y, si sigue igual, como mucho uno al día (§12.5)."""
    from bot import procesar

    if not procesar._toca_correo_parada(conn, ahora, PERFIL):
        return
    alertar(conn, alerta, ahora)
    with db.junto(conn):
        conn.execute("INSERT INTO eventos (tipo, detalle, creado_en, plataforma) VALUES ('correo_parada', ?, ?, ?)",
                     (alerta.asunto[:200], iso(ahora), PERFIL.plataforma))


def aplicar(conn: sqlite3.Connection, p: ParadaCanal, ahora: datetime, que: str = "",
            desborde: bool = False, trabajo_id: int | None = None) -> str:
    """Para el perfil según la clase de la parada. Devuelve el modo en que queda."""
    clase = p.clase_parada
    reprobar = ahora + REPROBAR
    solo = " El bot lo vuelve a intentar solo cada 15 minutos y sigue en cuanto Facebook lo deje."
    freno = Freno(conn, PERFIL)
    detalle = f"{QUE_DESBORDE + ': ' if desborde else ''}{que + ': ' if que else ''}{clase}: {p.mensaje}"[:500]
    captura = _captura(conn, trabajo_id)
    if clase == "sesion_cerrada":
        freno.poner("sesion_cerrada", ahora, "Facebook cerró la sesión del perfil (se prueba otra vez cada 15 min)",
                    "perfil_sesion", detalle, reprobar)
        _alertar_parada(conn, Alerta("necesita_persona", redaccion.asunto(
            redaccion.TE_NECESITA, "Hay que volver a entrar en Facebook (perfil)"),
            "La sesión de Facebook del perfil se cerró (o hay otra cuenta dentro). El perfil no escribe a nadie." + solo
            + " La Página sigue.\n\nQué hay que hacer: en la computadora del bot, abre «Iniciar sesión de Facebook "
            "del bot» y entra con la cuenta del perfil (o pulsa «Reanudar» en el panel para que siga al momento)."
            + redaccion.tecnico(detalle), captura), ahora)
        return "sesion_cerrada"
    if clase in CLASES_FRENO:
        previos = conn.execute("SELECT COUNT(*) FROM eventos WHERE tipo = ? AND plataforma = ? AND creado_en > ?",
                               (PERFIL.ev_limite, PERFIL.plataforma, iso(ahora - VENTANA_FRENOS))).fetchone()[0]
        # §12.5: el 3.º freno en 7 días ya no para: espera 48 h (la más larga) y sigue solo.
        espera = ESPERAS[min(previos, len(ESPERAS) - 1)]
        horas = int(espera.total_seconds() // 3600)
        with db.junto(conn):
            freno.poner(PERFIL.modo_freno, ahora, f"Facebook frenó al perfil: pausa de {horas} h",
                        PERFIL.ev_limite, detalle, ahora + espera)
            conn.execute("UPDATE estado_bot SET nivel_ritmo = ? WHERE id = ?", (previos + 1, PERFIL.fila_estado))
        consejo = ("\n\nFacebook ya frenó al perfil varias veces esta semana: lo más prudente es bajar el tope "
                   "diario del perfil en Ajustes." if previos >= len(ESPERAS) else "")
        alertar(conn, Alerta("frenado", redaccion.asunto(redaccion.SOLO_AVISO,
                                                          f"Facebook frenó al perfil: pausa de {horas} h"),
                              f"Facebook pidió al perfil que vaya más despacio. El perfil no manda mensajes "
                              f"privados durante {horas} h y después sigue solo. Mientras tanto responde en público "
                              "con el texto de desborde (si Facebook frena también eso, espera). La Página sigue."
                              + consejo + redaccion.tecnico(detalle), captura), ahora)
        return PERFIL.modo_freno
    explicacion = EXPLICACION.get(clase, EXPLICACION["desconocido"])
    critico = clase == "suspendida"
    if clase in SIN_REINTENTO:
        # §15, punto 9: probar solo otra vez sería repetir lo que Facebook bloqueó: espera a una persona.
        freno.poner("parado_revision", ahora, f"Parado: {explicacion} (espera a una persona)", "perfil_revision",
                    detalle)
        solo = " No lo vuelve a intentar solo: sigue cuando una persona pulse «Reanudar» (o «Ya entré»)."
    else:
        freno.poner("parado_revision", ahora, f"Parado: {explicacion} (se prueba otra vez cada 15 min)",
                    "perfil_revision", detalle, reprobar)
    que_hacer = ("avisa a soporte cuanto antes." if critico else
                 "revisa el texto del mensaje privado (el enlace) en Textos y pulsa «Reanudar» en el panel (Inicio "
                 "del perfil)." if clase == "contenido" else QUE_HACER_VENTANA)
    _alertar_parada(conn, Alerta("necesita_persona", redaccion.asunto(
        redaccion.TE_NECESITA, "La cuenta del perfil está suspendida" if critico else "El perfil necesita a una persona"),
        f"{explicacion}. El perfil no escribe a nadie.{solo} La Página sigue.\n\nQué hay que hacer: "
        + que_hacer + redaccion.tecnico(detalle), captura), ahora)
    return "parado_revision"


def revisar(conn: sqlite3.Connection, ahora: datetime) -> str:
    """Modo actual del perfil. `frenado` vuelve solo a `activo` al acabar la espera; las paradas de §12.5
    (`sesion_cerrada`, `parado_revision`), al pasar su `frenado_hasta` (15 min), para probar otra vez."""
    e = conn.execute("SELECT modo, frenado_hasta FROM estado_bot WHERE id = ?", (PERFIL.fila_estado,)).fetchone()
    if e["modo"] in MODOS_PERSONA and e["frenado_hasta"] and ahora >= _fecha(e["frenado_hasta"]):
        Freno(conn, PERFIL).poner("activo", ahora, "Activo", "reintento_meta",
                                  f"se prueba otra vez solo ({e['modo']})")
        return "activo"
    if e["modo"] == PERFIL.modo_freno and (not e["frenado_hasta"] or ahora >= _fecha(e["frenado_hasta"])):
        Freno(conn, PERFIL).poner("activo", ahora, "Activo", "reanudar", "fin de la espera del freno del perfil")
        return "activo"
    return e["modo"]


def reanudar(conn: sqlite3.Connection, ahora: datetime) -> None:
    """«Reanudar» del panel (fase P5): una persona resolvió lo que paró al perfil."""
    Freno(conn, PERFIL).reanudar_manual(ahora)
