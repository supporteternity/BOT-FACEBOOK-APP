#!/bin/bash
# Bot de Facebook para Mac: INSTALAR. Doble clic aquí.
# Copia el bot a una carpeta segura, instala uv, Python, el navegador del bot y el arranque automático.
# Pregunta el modo: 1) todo en esta computadora (panel, Página y perfil; sin VPS) o 2) solo el navegador del perfil.
BOT="$(cd "$(dirname "$0")/.." && pwd)"
if [ ! -f "$BOT/MAC/_comun.sh" ] || [ ! -f "$BOT/pyproject.toml" ] || [ ! -f "$BOT/bot/agente/instalador.py" ]; then
  echo "No encuentro el resto del bot junto a esta carpeta."
  echo "Descomprime el .zip entero (doble clic sobre él) y abre la carpeta MAC que sale dentro."
  read -n 1 -s -r -p "Pulsa cualquier tecla para cerrar esta ventana..."
  exit 1
fi
source "$BOT/MAC/_comun.sh"
lugar_seguro "$@"
asegurar_uv
preparar
"$APP/.venv/bin/python" "$APP/bot/agente/instalador.py" instalar || fallo
esperar_tecla
