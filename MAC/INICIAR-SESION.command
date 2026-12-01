#!/bin/bash
# Bot del perfil de Facebook para Mac: INICIAR-SESION. Doble clic aquí.
# Abre Chrome con el perfil del bot para entrar en Facebook a mano. El bot se para mientras tanto.
BOT="$(cd "$(dirname "$0")/.." && pwd)"
if [ ! -f "$BOT/MAC/_comun.sh" ] || [ ! -f "$BOT/pyproject.toml" ] || [ ! -f "$BOT/bot/agente/instalador.py" ]; then
  echo "No encuentro el resto del bot junto a esta carpeta."
  echo "Descomprime el .zip entero (doble clic sobre él) y abre la carpeta MAC que sale dentro."
  read -n 1 -s -r -p "Pulsa cualquier tecla para cerrar esta ventana..."
  exit 1
fi
source "$BOT/MAC/_comun.sh"
codigo=0
ejecutar_python "$APP/bot/agente/instalador.py" iniciar-sesion || codigo=$?
[ "$codigo" -ne 0 ] && echo "Algo ha fallado. Haz una captura de esta ventana y envíala al soporte."
esperar_tecla
exit "$codigo"
