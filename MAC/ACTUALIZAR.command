#!/bin/bash
# Bot del perfil de Facebook para Mac: ACTUALIZAR. Doble clic aquí.
# Lo usa soporte. Desde la carpeta de la versión NUEVA. Para volver a la anterior: ACTUALIZAR --restaurar
BOT="$(cd "$(dirname "$0")/.." && pwd)"
if [ ! -f "$BOT/MAC/_comun.sh" ] || [ ! -f "$BOT/pyproject.toml" ] || [ ! -f "$BOT/bot/agente/instalador.py" ]; then
  echo "No encuentro el resto del bot junto a esta carpeta."
  echo "Descomprime el .zip entero (doble clic sobre él) y abre la carpeta MAC que sale dentro."
  read -n 1 -s -r -p "Pulsa cualquier tecla para cerrar esta ventana..."
  exit 1
fi
source "$BOT/MAC/_comun.sh"
if [ "$1" = "--restaurar" ]; then
  ejecutar_python "$APP/bot/agente/actualizar.py" restaurar || fallo
  esperar_tecla
  exit 0
fi
lugar_seguro "$@"
asegurar_uv
preparar
"$APP/.venv/bin/python" "$APP/bot/agente/actualizar.py" cambiar || fallo
esperar_tecla
