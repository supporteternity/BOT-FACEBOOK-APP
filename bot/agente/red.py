"""¿Hay internet? (copiado del bot de TikTok, D68). Sirve para no confundir «se cayó el wifi» con «Facebook cambió algo».

Solo se pregunta cuando algo ya falló: se intenta abrir una conexión (sin enviar nada) con dos direcciones públicas
muy estables y, si las dos fallan, con Facebook. Si alguna responde, hay internet y el fallo cuenta como un error normal.
Las dos primeras van en número (sin buscar el nombre); la de Facebook sí lo busca, con un límite de tiempo propio: así
la comprobación nunca se queda esperando al DNS cuando no hay red.
"""

from __future__ import annotations

import socket
import threading

# Cloudflare y Google (solo se abre la conexión; no se manda ningún dato). Facebook al final: si una red bloquea
# las dos primeras pero Facebook funciona, no se dice «sin internet» por error.
DESTINOS = (("1.1.1.1", 443), ("8.8.8.8", 53), ("www.facebook.com", 443))
ESPERA_S = 3


def hay_internet(destinos=DESTINOS, espera_s: float = ESPERA_S, conectar=socket.create_connection) -> bool:
    for destino in destinos:
        try:
            if not _con_limite(lambda d=destino: conectar(d, timeout=espera_s).close(), espera_s * 2):
                continue  # buscar el nombre (DNS) no respeta `timeout`: sin red podía quedarse esperando mucho
            return True
        except OSError:
            continue
    return False


def _con_limite(hacer, segundos: float) -> bool:
    """Hace `hacer()` en un hilo aparte y espera como mucho `segundos`. True si terminó bien; sus errores se relanzan."""
    resultado: list = []

    def tarea() -> None:
        try:
            hacer()
            resultado.append(None)
        except BaseException as e:  # noqa: BLE001
            resultado.append(e)

    hilo = threading.Thread(target=tarea, name="comprobar-internet", daemon=True)
    hilo.start()
    hilo.join(segundos)
    if not resultado:
        return False  # sigue esperando al DNS: se da por fallida (el hilo termina solo, sin molestar)
    if isinstance(resultado[0], BaseException):
        raise resultado[0]
    return True
