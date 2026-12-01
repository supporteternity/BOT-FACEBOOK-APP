#!/usr/bin/env bash
# Copia de la base del bot de Facebook con la API de copia de SQLite (segura aunque el bot esté
# escribiendo: la base va en modo WAL), comprobada con integrity_check, comprimida, y borra las de
# más de 14 días. Guarda también la última copia del .env (lleva el token de la Página: permisos 600).
#
# Uso:   copia-seguridad.sh [carpeta de datos] [carpeta de copias]
# Por defecto: datos = $BOT_FB_DATOS (o ~/.bot-facebook); copias = <datos>/copias.
# Lo lanza el timer de systemd bot-fb-copia.timer (ver DESPLEGAR.md). Con cron, usuario botfb:
#   15 3 * * * "/opt/bot-facebook/despliegue/copia-seguridad.sh" /var/lib/bot-facebook >> /var/lib/bot-facebook/copias/copia.log 2>&1
set -euo pipefail

DATOS="${1:-${BOT_FB_DATOS:-"$HOME/.bot-facebook"}}"
COPIAS="${2:-"$DATOS/copias"}"
DIAS=14

ahora() { date "+%Y-%m-%d %H:%M:%S"; }

BASE="$DATOS/bot.db"
if [[ ! -f "$BASE" ]]; then
	echo "$(ahora) No existe la base: $BASE" >&2
	exit 1
fi

umask 077
mkdir -p "$COPIAS"
DESTINO="$COPIAS/bot-$(date +%Y-%m-%d_%H%M%S).db"
# Si algo falla a medias (base dañada, disco lleno, integrity_check malo), no queda una copia a medias en copias/
# que pueda confundirse con una buena al restaurar.
trap 'rm -f "$DESTINO" "$DESTINO.gz" "$DESTINO-journal" "$DESTINO-wal" "$DESTINO-shm"' ERR

# Python del sistema (Ubuntu lo trae con el módulo sqlite3). Con la CLI sería:
#   sqlite3 "$BASE" ".backup '$DESTINO'"
python3 - "$BASE" "$DESTINO" <<'PY'
import sqlite3, sys
origen, destino = sys.argv[1], sys.argv[2]
o = sqlite3.connect(origen, timeout=30)
d = sqlite3.connect(destino)
try:
    o.backup(d)
    estado = d.execute("PRAGMA integrity_check").fetchone()[0]
finally:
    d.close()
    o.close()
if estado != "ok":
    sys.exit(f"La copia no pasa integrity_check: {estado}")
PY

gzip -f "$DESTINO"
trap - ERR

# El .env: solo la última versión, con permisos 600. Sin él hay que volver a pegar el token.
if [[ -f "$DATOS/.env" ]]; then
	install -m 600 "$DATOS/.env" "$COPIAS/env.ultimo"
fi

find "$COPIAS" -maxdepth 1 -name 'bot-*.db.gz' -type f -mtime +$((DIAS - 1)) -delete
echo "$(ahora) Copia hecha: $DESTINO.gz"
