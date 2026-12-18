"""Bucle del agente (`python -m bot agente`; DISENO-PERFIL.md §2.7 y §6.3).

Cada vuelta:
1. Manda al VPS los resultados que aún no tiene (diario). Repetirlos no hace nada en el VPS.
2. Pide un trabajo (sondeo largo de 25 s).
3. Si el id ya está en el diario → `ya_empezado`, sin tocar Facebook (regla 6). Si quedan menos de 20 s →
   `no_empezado` (regla 3). Si no, apunta «empezado» en el diario (fsync) y lo hace. UN trabajo a la vez.
4. Convierte lo que pasó en el resultado (regla 8) y lo manda.

Cómo se protegen I1 e I2 en este lado:
- Nunca se repite un trabajo: diario con fsync antes de tocar Facebook; un id repetido → `ya_empezado`.
- Antes de pulsar Intro: se mira el plazo (con poco margen, no se pulsa → `antes_de_enviar`) y se apunta «pulsado»
  en el diario (fsync). Si eso falla, no se pulsa.
- Después de pulsar Intro, cualquier fallo es `tras_enviar` (o `parada` con `sin_enviar: false`). Nunca se reintenta.
- Un trabajo de lectura nunca puede pulsar Intro (si lo intentara, se corta antes).
- Si el agente muere a mitad, al volver el diario dice si se pulsó Intro: `tras_enviar` o `antes_de_enviar`.
- `ok` en un DM sale de la pantalla tras pulsar Intro, esperar ~2,5 s y pasar el vigía, sin recargar el chat (Plan 2.0,
  C1; chat.py). Lo que impide un DM doble es el diario.
- Si el VPS no está, el agente espera (5 s → 5 min) y no toca Facebook. Sin internet: mira cada minuto.
- El panel suele estar en esta misma computadora (127.0.0.1): que conteste no dice nada de internet. Por eso el latido
  mira internet cada vez y, si un trabajo falla al navegar, se mira también: sin internet → `no_empezado` (§15.2).
- `base_id` (§15.4): el diario va ligado a la base del VPS; con otra base, diario nuevo.
"""

from __future__ import annotations

import logging
import platform
import re
import shutil
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from bot.agente import PROTOCOLO, VERSION, carpeta_datos, red, vigilante
from bot.agente.cliente import RespuestaRara, SinAutorizacion, VpsCaido
from bot.agente.diario import Diario
from bot.agente.pantallas import (
    AntesDeEnviar,
    AvisoFacebook,
    ChatSinConfirmar,
    NavegadorCerrado,
    NoDisponible,
    navegador_caido,
)
from bot.agente.trabajos import (
    CERRADO_TRAS_PULSAR,
    ESCRITURA,
    TIPOS,
    Plazo,
    Trabajo,
    TrabajoInvalido,
    error,
    es_valido,
    margen_antes_de_pulsar,
    margen_para_empezar,
    parada,
)

log = logging.getLogger("bot.agente.bucle")

ESPERA_MAX_S = 300  # «hasta 5 min» si el VPS no contesta
ESPERA_SIN_INTERNET_S = 60
ESPERA_SIN_AUTORIZACION_S = 300
CADA_LATIDO_S = 60
CLASES_EN_BLANCO = ("demasiado_rapido", "restringido")  # con estas, el navegador se va a una pestaña en blanco (§4)
SIN_INTERNET = "sin internet en la computadora"
# Fallos de Playwright que pueden ser «no hay internet» (CONTRATOS §15.2): errores de red de Chrome y navegaciones que
# no terminan. Con ellos se mira si hay internet antes de decidir el resultado.
RE_FALLO_DE_RED = re.compile(r"net::ERR_|Timeout \d+ ?ms exceeded|navigating to|ERR_INTERNET|ERR_NAME_NOT_RESOLVED",
                             re.IGNORECASE)


def parece_fallo_de_red(e: BaseException) -> bool:
    return type(e).__name__ == "TimeoutError" or bool(RE_FALLO_DE_RED.search(str(e)))


class Agente:
    def __init__(self, cliente, ejecutor, diario: Diario, *, reloj: Callable[[], float] = time.monotonic,
                 hay_internet: Callable[[], bool] = red.hay_internet):
        self.cliente, self.ejecutor, self.diario = cliente, ejecutor, diario
        self.reloj, self.hay_internet = reloj, hay_internet
        self.en_curso: int | None = None
        self.sin_internet = False
        self.fallos_vps = 0
        self.ultimo = ""  # qué pasó en la última vuelta (para el log y los tests)

    # ------------------------------------------------------------ vuelta

    def vuelta(self) -> str:
        try:
            if not self._entregar_pendientes():
                return self._vps_mal()
            trabajo = self.cliente.pedir_trabajo()
        except SinAutorizacion as e:
            log.error("%s", e)
            self.ultimo = "sin_autorizacion"
            return self.ultimo
        except (VpsCaido, RespuestaRara) as e:
            log.warning("VPS: %s", e)
            return self._vps_mal()
        except TrabajoInvalido as e:
            log.error("El VPS mandó un trabajo no válido (no se hace nada): %s", e)
            self.ultimo = "trabajo_invalido"
            return self.ultimo
        # Ojo: el panel puede estar en esta misma computadora; que conteste no quiere decir que haya internet. El
        # `sin_internet` lo pone al día el latido (cada minuto) y un trabajo que llega a Facebook.
        self.fallos_vps = 0
        if trabajo is None:
            self.ultimo = "sin_trabajo"
            return self.ultimo
        self.ultimo = self.atender(trabajo)
        return self.ultimo

    def _vps_mal(self) -> str:
        self.fallos_vps += 1
        self.sin_internet = not self.hay_internet()
        self.ultimo = "sin_internet" if self.sin_internet else "vps_caido"
        return self.ultimo

    def espera(self, que: str | None = None) -> float:
        """Segundos hasta la siguiente vuelta según lo que pasó."""
        que = que or self.ultimo
        if que == "sin_internet":
            return ESPERA_SIN_INTERNET_S
        if que == "vps_caido":
            return float(min(ESPERA_MAX_S, 5 * 2 ** max(0, self.fallos_vps - 1)))
        if que == "sin_autorizacion":
            return ESPERA_SIN_AUTORIZACION_S
        if que == "trabajo_invalido":
            return 5.0
        return 0.0

    # ------------------------------------------------------------ resultados

    def _entregar_pendientes(self) -> bool:
        """Manda lo que el VPS aún no tiene. False si el VPS no contesta (se intenta en la siguiente vuelta)."""
        for tid, resultado in self.diario.sin_entregar():
            if not self.cliente.entregar(tid, resultado):  # lanza SinAutorizacion / VpsCaido / RespuestaRara
                return False
            self.diario.entregado(tid)
        return True

    def _entregar(self, tid: int, resultado: dict, en_diario: bool = True) -> bool:
        try:
            if self.cliente.entregar(tid, resultado):
                if en_diario:
                    self.diario.entregado(tid)
                return True
        except (SinAutorizacion, VpsCaido, RespuestaRara) as e:
            log.warning("No se pudo mandar el resultado del trabajo %s (se reintenta): %s", tid, e)
        return False

    def _subir_captura(self, tid: int, captura: str | None) -> None:
        """Solo la copia borrosa («-correo.png»). La nítida se queda en la computadora."""
        if not captura:
            return
        png = Path(captura)
        borrosa = png.with_name(png.stem + "-correo" + png.suffix)
        if not borrosa.is_file():
            return
        try:
            self.cliente.subir_captura(tid, borrosa.read_bytes())
        except Exception as e:  # noqa: BLE001 — la captura ayuda, pero no es imprescindible
            log.warning("No se pudo subir la captura del trabajo %s: %s", tid, e)

    # ------------------------------------------------------------ un trabajo

    def atender(self, t: Trabajo) -> str:
        if t.base_id and t.base_id != self.diario.base:
            try:
                self.diario.nueva_base(t.base_id)
            except OSError as e:
                log.error("No se pudo ligar el diario a la base %s: no se empieza (%s)", t.base_id, e)
                self._entregar(t.id, error("no_empezado", "diario no disponible"), en_diario=False)
                return "no_empezado"
        if self.diario.ya_empezado(t.id):
            log.warning("El VPS mandó otra vez el trabajo %s: ya_empezado (no se toca Facebook)", t.id)
            self._entregar(t.id, error("ya_empezado"), en_diario=False)
            return "ya_empezado"
        plazo = Plazo(t.quedan_s, self.reloj)
        previo = None
        if t.tipo not in TIPOS:
            previo = error("no_empezado", f"tipo de trabajo desconocido: {t.tipo[:40]}")
        elif plazo.quedan() < (minimo := margen_para_empezar(t.tipo)):
            previo = error("no_empezado", f"quedan {max(0.0, plazo.quedan()):.0f} s (menos de {minimo:.0f})")
        try:
            self.diario.empezar(t.id, t.tipo)
        except OSError as e:
            log.error("No se pudo apuntar el trabajo %s en el diario: no se empieza (%s)", t.id, e)
            self._entregar(t.id, error("no_empezado", "diario no disponible"), en_diario=False)
            return "no_empezado"
        captura = None
        if previo is not None:
            resultado = previo
        else:
            resultado, captura = self._ejecutar(t, plazo)
        try:
            self.diario.resultado(t.id, resultado)
            en_diario = True
        except Exception as e:  # noqa: BLE001 — disco lleno o archivo bloqueado: el resultado conocido se entrega igual
            log.error("No se pudo apuntar el resultado del trabajo %s en el diario (se entrega igual): %s", t.id, e)
            en_diario = False
        self._entregar(t.id, resultado, en_diario=en_diario)
        self._subir_captura(t.id, captura)
        nombre = "ok" if resultado.get("ok") else resultado.get("error", "?")
        log.info("Trabajo %s (%s): %s", t.id, t.tipo, nombre)
        if resultado.get("ok"):
            self.sin_internet = False  # llegó a Facebook
        elif nombre == "no_empezado" and resultado.get("detalle") == SIN_INTERNET:
            return "sin_internet"  # se espera un minuto antes de pedir otro (el latido ya lo dice)
        return nombre

    def _ejecutar(self, t: Trabajo, plazo: Plazo) -> tuple[dict, str | None]:
        pulsado = False

        def antes_de_pulsar() -> None:
            nonlocal pulsado
            if t.tipo not in ESCRITURA:
                raise AntesDeEnviar(f"Un trabajo «{t.tipo}» no puede publicar nada")
            if plazo.vencido(margen_antes_de_pulsar(t.tipo)):
                raise AntesDeEnviar("El plazo del VPS está a punto de vencer: no se pulsa Intro")
            self.diario.pulsado(t.id)  # fsync. Si falla, lanza y NO se pulsa.
            pulsado = True

        def fallo(detalle: str, sin_pulsar: dict) -> dict:
            return error("tras_enviar", detalle) if pulsado else sin_pulsar

        self.en_curso = t.id
        captura = None
        try:
            resultado = self.ejecutor.hacer(t, antes_de_pulsar)
            if not es_valido(resultado):
                log.error("Resultado no válido de la pantalla para el trabajo %s: %r", t.id, resultado)
                resultado = fallo("resultado no válido", error("antes_de_enviar", "resultado no válido"))
            elif resultado.get("ok") is not True and resultado.get("error") not in ("cerrado", "tras_enviar") \
                    and pulsado:
                resultado = error("tras_enviar", resultado.get("detalle") or resultado.get("error"))
            elif resultado.get("error") == "cerrado" and pulsado:
                # CONTRATOS §29: se escribió y se pulsó Intro; el aviso de «no puede recibir» salió después. El VPS
                # cuenta a esa persona como atendida en esa publicación (nunca un segundo DM).
                resultado = error("cerrado", CERRADO_TRAS_PULSAR)
        except AvisoFacebook as e:
            captura = e.captura
            resultado = parada(e.clase, sin_enviar=not pulsado, detalle=e.detalle)
            log.warning("Parada en el trabajo %s: %s", t.id, e)
            if e.clase in CLASES_EN_BLANCO:
                self.ejecutor.en_blanco()
            # verificación, captcha, sesión…: la página se deja tal cual para que la persona lo resuelva (§4)
        except NavegadorCerrado:
            log.warning("El navegador se cerró durante el trabajo %s: se volverá a abrir", t.id)
            self.ejecutor.cerrar()
            resultado = fallo("se cerró el navegador", error("antes_de_enviar", "se cerró el navegador"))
        except ChatSinConfirmar as e:
            captura = e.captura
            resultado = fallo(e.detalle, error("chat_sin_confirmar", e.detalle))
        except NoDisponible as e:
            resultado = fallo(e.detalle, error("no_disponible", e.detalle))
        except Exception as e:  # noqa: BLE001 — Playwright, diario, NoEmpezado, ErrorPantalla…
            from bot.agente.ejecutor import NoEmpezado

            if isinstance(e, NoEmpezado) and not pulsado:
                resultado = error("no_empezado", str(e))
            elif parece_fallo_de_red(e) and self._sin_internet_ahora():
                log.warning("Trabajo %s: sin internet en la computadora (%s)", t.id, str(e)[:200])
                resultado = fallo("sin internet", error("no_empezado", SIN_INTERNET))
            else:
                captura = getattr(e, "captura", None)
                log.warning("Trabajo %s: %s", t.id, e)
                if navegador_caido(e):  # «Target closed», «Page crashed»: el siguiente trabajo abre Chrome de nuevo
                    self.ejecutor.cerrar()
                if captura is None and t.tipo in ESCRITURA and not isinstance(e, AntesDeEnviar):
                    # CONTRATOS §26: un fallo de Playwright («Locator.click: Timeout»…) no trae captura.
                    captura = self.ejecutor.capturar(f"fallo-{t.tipo}-{type(e).__name__}")
                resultado = fallo(str(e)[:300], error("antes_de_enviar", str(e)[:300]))
        finally:
            self.en_curso = None
            try:
                self.ejecutor.tras_trabajo()
            except Exception as e:  # noqa: BLE001 — solo es apuntar la cuenta para el latido
                log.debug("tras_trabajo: %s", e)
        return resultado, captura

    def _sin_internet_ahora(self) -> bool:
        try:
            self.sin_internet = not self.hay_internet()
        except Exception as e:  # noqa: BLE001 — si ni eso se puede saber, se sigue como un fallo normal
            log.debug("No se pudo mirar si hay internet: %s", e)
            return False
        return self.sin_internet

    # ------------------------------------------------------------ bucle

    def bucle(self, parar: threading.Event) -> None:  # pragma: no cover — lo prueban las vueltas sueltas
        while not parar.is_set():
            vigilante.latido()
            try:
                self.vuelta()
            except Exception:
                log.exception("Error en la vuelta del agente")
                self.ultimo = "vps_caido"
            espera = self.espera()
            fin = time.monotonic() + espera
            while not parar.is_set() and time.monotonic() < fin:
                vigilante.latido()
                parar.wait(min(30.0, max(0.0, fin - time.monotonic())))


# ---------------------------------------------------------------- latido


def _ventana_sesion(ejecutor) -> bool:
    """¿Sigue abierta la ventana de inicio de sesión? Sin pestañas cuenta como cerrada (CONTRATOS §15.3)."""
    if not getattr(ejecutor, "sesion_abierta", False):
        return False
    from bot.agente import sesion

    try:
        return bool(sesion.ventana_abierta())
    except Exception as e:  # noqa: BLE001 — solo es para el latido: se dice lo último que se sabía
        log.debug("No se pudo mirar la ventana de inicio de sesión: %s", e)
        return True


def datos_latido(agente: Agente, carpeta: Path) -> dict:
    try:
        libre = round(shutil.disk_usage(carpeta).free / 1024 ** 3, 1)
    except OSError:
        libre = None
    return {
        "protocolo": PROTOCOLO, "version": VERSION,
        "sistema": f"{platform.system()} {platform.release()}", "python": platform.python_version(),
        "disco_libre_gb": libre,
        "chrome": getattr(agente.ejecutor, "version_chrome", None),  # versión de Chrome (se sabe al abrirlo)
        "cuenta": getattr(agente.ejecutor, "ultima_cuenta", None),  # c_user visto (número, sin más datos)
        "trabajo_en_curso": agente.en_curso,
        "internet": not agente.sin_internet,
        "ventana_sesion": _ventana_sesion(agente.ejecutor),
        "cuelgues_24h": vigilante.cuelgues_24h(carpeta),
    }


def latir(cliente, agente: Agente, carpeta: Path) -> dict | None:
    """Un latido. La respuesta puede traer `cuenta_id` (la cuenta del perfil que espera el VPS).
    Antes mira si hay internet (unos milisegundos con red): el panel local contesta igual sin ella (§15.2)."""
    agente._sin_internet_ahora()
    try:
        respuesta = cliente.latido(datos_latido(agente, carpeta))
    except (SinAutorizacion, VpsCaido, RespuestaRara) as e:
        log.info("Latido sin respuesta: %s", e)
        return None
    cuenta = respuesta.get("cuenta_id")
    if isinstance(cuenta, str) and cuenta.isdigit():
        agente.ejecutor.cuenta_id = cuenta
    return respuesta


def empezar_latidos(crear_cliente, agente: Agente, carpeta: Path, parar: threading.Event,
                    cada: float = CADA_LATIDO_S) -> threading.Thread:
    def latidos() -> None:
        cliente = crear_cliente()  # su propia conexión: el hilo principal puede estar en un sondeo largo
        try:
            while not parar.is_set():
                try:
                    latir(cliente, agente, carpeta)
                except Exception:  # noqa: BLE001 — un error raro no puede dejar al agente sin latido para siempre
                    log.exception("Error en el latido (se sigue)")
                parar.wait(cada)
        finally:
            try:
                cliente.cerrar()
            except Exception as e:  # noqa: BLE001
                log.debug("No se pudo cerrar el cliente del latido: %s", e)

    hilo = threading.Thread(target=latidos, name="latido-agente", daemon=True)
    hilo.start()
    return hilo


# ---------------------------------------------------------------- arranque


def candado(carpeta: Path):
    """Un solo agente por computadora. Devuelve el archivo abierto (mantenerlo abierto) o None si ya hay otro."""
    from bot import candado as candados

    return candados.tomar(carpeta / "agente.lock", pid=False)


def main() -> int:  # pragma: no cover — arranca el agente de verdad
    import signal

    from bot import registro
    from bot.agente import CLAVE_TOKEN, CLAVE_URL, leer_ajustes
    from bot.agente.cliente import Cliente
    from bot.agente.despierto import Despierto
    from bot.agente.ejecutor import Ejecutor

    carpeta = carpeta_datos(crear=True)
    registro.configurar(carpeta / "logs", nombre="agente.log", origenes=("bot",))
    ajustes = leer_ajustes()
    url, token = ajustes.get(CLAVE_URL, ""), ajustes.get(CLAVE_TOKEN, "")
    if not url or not token:
        print("Esta computadora aún no está vinculada al panel. Ejecuta el instalador y pon el código de "
              "vinculación (Panel → Computadora del perfil → Vincular).", file=sys.stderr)
        return 2
    archivo_candado = candado(carpeta)
    if archivo_candado is None:
        print("Ya hay otro agente corriendo en esta computadora: este no arranca.", file=sys.stderr)
        return 3
    try:
        from bot.agente.navegador import limpiar_capturas

        limpiar_capturas()
    except Exception as e:  # noqa: BLE001
        log.warning("No se pudieron limpiar las capturas viejas: %s", e)

    parar = threading.Event()

    def senal(numero, _marco):
        log.info("Señal %s: parando el agente", numero)
        parar.set()

    signal.signal(signal.SIGTERM, senal)
    signal.signal(signal.SIGINT, senal)

    ejecutor = Ejecutor()
    agente = Agente(Cliente(url, token), ejecutor, Diario(carpeta))
    log.info("Agente %s arrancado (protocolo %s)", VERSION, PROTOCOLO)
    try:
        with Despierto():
            vigilante.VIGILANTE.empezar(vigilante.reiniciar_por_cuelgue(carpeta))
            empezar_latidos(lambda: Cliente(url, token), agente, carpeta, parar)
            agente.bucle(parar)
    finally:
        ejecutor.cerrar()
        archivo_candado.close()
    return 0
