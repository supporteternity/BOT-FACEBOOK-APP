"""Arranque: python -m bot <orden> (CONTRATOS.md §1).

- `web`: el panel y el webhook (FastAPI) en PANEL_HOST:PANEL_PUERTO (por defecto 127.0.0.1:8766).
- `trabajar`: el proceso de la cola (bot.trabajador.bucle).
- `perfil`: el cerebro del perfil personal (bot.perfil.bucle; CONTRATOS §9). Candado `perfil.lock`, log `perfil.log`.
- `migrar`: prepara la carpeta de datos y la base, y sale.
- `clave-soporte`: crea o cambia la clave de soporte.
- `agente`: el agente del perfil, en la computadora del cliente (bot.agente.bucle; DISENO-PERFIL.md §2.7).
- `tunel`: sin VPS, la puerta pública (webhook y páginas legales) en 127.0.0.1:8767 y el túnel de Cloudflare hacia
  ella; avisa solo a Meta de la dirección nueva (bot.tunel). Log `tunel.log`.
"""

from __future__ import annotations

import argparse
import os
import sys

from bot import __version__, config, db


def direccion_web() -> tuple[str, int]:
    """(host, puerto) del panel: PANEL_HOST / PANEL_PUERTO del entorno o del `.env`, o 127.0.0.1:8766."""
    import os

    secretos = config.cargar_secretos()
    host = os.environ.get("PANEL_HOST") or secretos.get("PANEL_HOST") or config.PANEL_HOST_POR_DEFECTO
    puerto = os.environ.get("PANEL_PUERTO") or secretos.get("PANEL_PUERTO") or str(config.PANEL_PUERTO_POR_DEFECTO)
    return host, config.sin_puerto_de_tiktok(int(puerto), config.PANEL_PUERTO_POR_DEFECTO)


def asegurar_salida(orden: str) -> bool:
    """Windows: el Programador de tareas arranca el bot con pythonw.exe, que NO tiene consola: `sys.stdout` y
    `sys.stderr` son None. uvicorn (el panel) llama a `sys.stdout.isatty()` al configurar sus logs y se caía justo
    al arrancar, sin dejar ni un error (8 dic, instalación en Windows: el panel no respondía bajo la tarea y sí a
    mano). Sin consola, la salida y los errores van a `<datos>/logs/<orden>.errores.log`. Devuelve True si cambió."""
    if sys.stdout is not None and sys.stderr is not None and sys.stdin is not None:
        return False
    if orden == "agente":
        from bot.agente import carpeta_datos as carpeta
    else:
        carpeta = config.carpeta_datos
    try:
        logs = carpeta(crear=True) / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        archivo = open(logs / f"{orden}.errores.log", "a", encoding="utf-8", errors="replace", buffering=1)  # noqa: SIM115
    except OSError:
        archivo = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115 — al menos que nada falle por no tener salida
    if sys.stdout is None:
        sys.stdout = archivo
    if sys.stderr is None:
        sys.stderr = archivo
    if sys.stdin is None:
        sys.stdin = open(os.devnull, encoding="utf-8")  # noqa: SIM115
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m bot",
                                     description="Bot de Facebook: comentario → mensaje privado → respuesta pública")
    parser.add_argument("--version", action="version", version=f"bot-facebook {__version__}")
    sub = parser.add_subparsers(dest="orden", required=True)
    sub.add_parser("web", help="Arranca el panel y el webhook (por defecto en http://127.0.0.1:8766)")
    sub.add_parser("trabajar", help="Arranca el proceso que atiende la cola de comentarios y mensajes")
    sub.add_parser("perfil", help="Arranca el cerebro del perfil personal (encarga el trabajo a su computadora)")
    sub.add_parser("migrar", help="Crea la carpeta de datos y la base (o la pone al día) y sale")
    sub.add_parser("clave-soporte", help="Crea o cambia la clave de soporte")
    sub.add_parser("agente", help="Arranca el agente del perfil (en la computadora del cliente, con Chrome)")
    sub.add_parser("tunel", help="Abre la puerta pública (http://127.0.0.1:8767) y el túnel de Cloudflare hacia ella")
    args = parser.parse_args(argv)
    asegurar_salida(args.orden)

    if args.orden == "agente":
        from bot.agente.bucle import main as agente

        return agente()

    if args.orden == "tunel":
        from bot import tunel

        return tunel.main()

    if args.orden == "clave-soporte":
        return crear_clave_soporte()
    if args.orden == "migrar":
        conn = db.preparar()
        conn.close()
        print(f"Base de datos lista: {db.ruta_db()}")
        return 0
    if args.orden == "web":
        from bot import registro
        from panel.app import arrancar

        # Su propio archivo: bot.log es de «trabajar» (dos procesos no pueden rotar el mismo archivo).
        registro.configurar(config.carpeta_datos(crear=True) / "logs", nombre="web.log", origenes=("bot", "panel"))
        host, puerto = direccion_web()
        arrancar(host, puerto)
        return 0
    if args.orden == "perfil":
        return perfil()
    return trabajar()


def crear_clave_soporte() -> int:
    """Solo soporte: la pide el panel para lo delicado. Se guarda solo su resumen."""
    import getpass

    while True:
        clave = getpass.getpass("Nueva clave de soporte (al menos 6 caracteres): ")
        if len(clave) < 6:
            print("La clave tiene que tener al menos 6 caracteres.")
            continue
        if getpass.getpass("Repítela: ") != clave:
            print("Las dos claves no coinciden. Escríbela otra vez.")
            continue
        config.guardar_secretos({"SOPORTE_CLAVE": config.resumen_clave(clave)})
        print("Clave de soporte guardada. Guárdala tú: el cliente no la necesita.")
        return 0


def trabajar() -> int:  # pragma: no cover — el bucle lo prueban tests/test_trabajador.py
    """El proceso de la cola. SIGTERM (systemd) o Ctrl+C = parada limpia: termina la llamada en curso y sale."""
    import logging
    import signal
    import threading

    from bot import registro, trabajador

    registro.configurar(config.carpeta_datos(crear=True) / "logs")
    candado = trabajador.candado()  # primero el candado: un segundo proceso no llega ni a tocar la base
    if candado is None:
        print(f"Ya hay otro proceso «trabajar» con la carpeta de datos {config.carpeta_datos()}: este no arranca.",
              file=sys.stderr)
        logging.getLogger("bot").error("Ya hay otro proceso «trabajar»: este no arranca")
        return 3
    try:
        db.preparar().close()
    except BaseException:
        candado.close()
        raise
    parar = threading.Event()

    def senal(numero, _marco):
        logging.getLogger("bot").info("Señal %s: parando", numero)
        parar.set()

    signal.signal(signal.SIGTERM, senal)
    signal.signal(signal.SIGINT, senal)
    try:
        trabajador.bucle(parar)
    except KeyboardInterrupt:
        logging.getLogger("bot").info("Bot parado a mano")
    finally:
        candado.close()
    return 0


def perfil() -> int:  # pragma: no cover — el cerebro lo prueban tests/test_bucle_perfil.py
    """El cerebro del perfil (fase P2). Su propio candado y su propio log. SIGTERM o Ctrl+C = parada limpia."""
    import logging
    import signal
    import threading

    from bot import registro
    from bot.perfil import bucle

    registro.configurar(config.carpeta_datos(crear=True) / "logs", nombre="perfil.log")
    candado = bucle.candado()
    if candado is None:
        print(f"Ya hay otro proceso «perfil» con la carpeta de datos {config.carpeta_datos()}: este no arranca.",
              file=sys.stderr)
        logging.getLogger("bot").error("Ya hay otro proceso «perfil»: este no arranca")
        return 3
    try:
        db.preparar().close()
    except BaseException:
        candado.close()
        raise
    parar = threading.Event()

    def senal(numero, _marco):
        logging.getLogger("bot").info("Señal %s: parando el perfil", numero)
        parar.set()

    signal.signal(signal.SIGTERM, senal)
    signal.signal(signal.SIGINT, senal)
    try:
        bucle.bucle(parar)
    except KeyboardInterrupt:
        logging.getLogger("bot").info("Perfil parado a mano")
    finally:
        candado.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
