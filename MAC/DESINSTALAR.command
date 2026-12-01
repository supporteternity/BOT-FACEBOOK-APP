#!/bin/bash
# Bot del perfil de Facebook para Mac: DESINSTALAR. Doble clic aquí.
# Quita el arranque automático, los accesos directos y el programa. Pregunta antes de borrar la sesión y, en el
# modo «todo en esta computadora», antes de borrar la base y los leads (por defecto se quedan).
BOT="$(cd "$(dirname "$0")/.." && pwd)"
if [ ! -f "$BOT/MAC/_comun.sh" ] || [ ! -f "$BOT/pyproject.toml" ] || [ ! -f "$BOT/bot/agente/instalador.py" ]; then
  echo "No encuentro el resto del bot junto a esta carpeta."
  echo "Descomprime el .zip entero (doble clic sobre él) y abre la carpeta MAC que sale dentro."
  read -n 1 -s -r -p "Pulsa cualquier tecla para cerrar esta ventana..."
  exit 1
fi
source "$BOT/MAC/_comun.sh"
ejecutar_python "$APP/bot/agente/instalador.py" desinstalar || fallo
esperar_tecla
