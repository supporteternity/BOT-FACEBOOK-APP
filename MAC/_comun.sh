# Se incluye (source) desde los botones de esta carpeta. Lo común del bot del perfil para Mac.
# Adaptado de los scripts del bot de TikTok (_lugar_seguro_mac.sh, instalar_mac.command).
APP="$(cd "$(dirname "$0")/.." && pwd)"
SEGURO="$HOME/Applications/Bot Facebook Perfil"
export PATH="$HOME/.local/bin:$PATH"

esperar_tecla() {
  echo
  read -n 1 -s -r -p "Pulsa cualquier tecla para cerrar esta ventana..."
  echo
}

# Si algo falla, la ventana no se cierra sola: se explica y se espera, para poder enviar la captura.
fallo() {
  echo
  [ -n "$1" ] && echo "$1"
  echo "Algo ha fallado. Haz una captura de esta ventana y envíala al soporte."
  esperar_tecla
  exit 1
}

# El bot trabaja siempre desde la carpeta segura, una carpeta por versión: macOS no deja que lo que arranca solo
# lea Documentos, Escritorio, Descargas ni iCloud. Si esta carpeta no está ahí, se copia y se sigue desde la copia.
# La carpeta original no se toca.
lugar_seguro() {
  case "$APP/" in
    "$SEGURO/"*) ;;
    *)
      DESTINO="$SEGURO/BOT-FACEBOOK-APP-$(date +%Y%m%d-%H%M%S)"
      echo "Copio el bot a una carpeta segura: $DESTINO"
      mkdir -p "$DESTINO" || fallo "No se pudo crear la carpeta segura."
      rsync -a --exclude ".venv" --exclude "__pycache__" --exclude ".git" --exclude ".pytest_cache" \
        "$APP/" "$DESTINO/" || fallo "No se pudo copiar el bot a la carpeta segura."
      # Con /bin/bash: funciona aunque al descomprimir se haya perdido el permiso de ejecución.
      exec /bin/bash "$DESTINO/MAC/$(basename "$0")" "$@"
      ;;
  esac
  cd "$APP" || fallo
  # La persona ya aceptó abrir este botón: se quita la marca de «descargado de internet» para que los demás
  # botones se abran sin el mismo aviso.
  xattr -dr com.apple.quarantine "$APP" 2>/dev/null || true
}

asegurar_uv() {
  if ! command -v uv >/dev/null 2>&1; then
    echo "Instalando uv (el programa que prepara Python para el bot)…"
    curl -LsSf https://astral.sh/uv/install.sh | sh \
      || fallo "No se pudo descargar uv. Comprueba la conexión a internet y vuelve a abrir este botón."
    export PATH="$HOME/.local/bin:$PATH"
    command -v uv >/dev/null 2>&1 \
      || fallo "uv no quedó instalado. Comprueba la conexión a internet y vuelve a abrir este botón."
  fi
}

# Python y lo que necesita el agente (Playwright), en la carpeta .venv de esta versión.
preparar() {
  echo "Instalando lo que necesita el bot (la primera vez tarda unos minutos)…"
  uv sync --frozen --no-dev --extra perfil \
    || fallo "No se pudo instalar lo que necesita el bot. Comprueba la conexión a internet y vuelve a abrir este botón."
}

# Python de esta carpeta si está instalada; si no (carpeta original, ya copiada a la segura), el de uv.
ejecutar_python() {
  if [ -x "$APP/.venv/bin/python" ]; then
    "$APP/.venv/bin/python" "$@"
  elif command -v uv >/dev/null 2>&1; then
    uv run --no-project --python 3.12 python "$@"
  else
    echo "El bot aún no está instalado en esta computadora: abre primero MAC/INSTALAR."
    return 1
  fi
}
