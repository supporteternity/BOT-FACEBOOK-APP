# Desplegar el bot de Facebook

Pasos para un VPS Ubuntu 24.04 pequeño (1 vCPU y 1 GB bastan). Al final quedan:

- el panel y el webhook de Meta en `https://bot.tudominio.com` (Caddy → `127.0.0.1:8766`);
- dos servicios: `bot-fb-web` (panel + webhook) y `bot-fb` (cola: DMs y respuestas);
- una copia diaria de `bot.db`.

Archivos de esta carpeta:

| Archivo | Va en el servidor en |
|---|---|
| `Caddyfile` | `/etc/caddy/Caddyfile` |
| `bot-fb-web.service` | `/etc/systemd/system/bot-fb-web.service` |
| `bot-fb.service` | `/etc/systemd/system/bot-fb.service` |
| `bot-fb-perfil.service` | `/etc/systemd/system/bot-fb-perfil.service` (solo con el perfil personal; ver abajo) |
| `bot-fb-copia.service` y `bot-fb-copia.timer` | `/etc/systemd/system/` |
| `copia-seguridad.sh` | se queda aquí; lo lanza el timer |

Rutas que suponen todos los archivos:

| Qué | Dónde |
|---|---|
| Código | `/opt/bot-facebook` |
| Datos (`bot.db`, `logs/`, `.env`, caché de uv) | `/var/lib/bot-facebook` (`BOT_FB_DATOS`) |
| Copias | `/var/lib/bot-facebook/copias` |
| Usuario | `botfb`, sin privilegios ni shell |

Si cambias alguna, cámbiala también en los `.service`. Ningún archivo lleva claves: van solo en el `.env`.

## 1. Dominio y DNS

1. Elige un subdominio, por ejemplo `bot.tudominio.com`.
2. Crea un registro **A** con la IP del VPS (y **AAAA** si tiene IPv6).
3. Comprueba: `dig +short bot.tudominio.com` debe devolver la IP. Caddy no saca el certificado sin esto.

¿Aún no hay dominio? Haz todo menos el paso 7 y sigue la «Variante sin dominio» del final.

## 2. Servidor y usuario

```sh
sudo apt update && sudo apt upgrade -y
sudo apt install -y curl git sqlite3 ufw
sudo ufw allow OpenSSH && sudo ufw allow 80,443/tcp && sudo ufw enable   # el 8766 NO se abre
sudo adduser --system --group --home /var/lib/bot-facebook botfb
sudo chmod 700 /var/lib/bot-facebook
```

## 3. uv

```sh
curl -LsSf https://astral.sh/uv/install.sh | sudo env UV_INSTALL_DIR=/usr/local/bin sh
uv --version
```

Los `.service` llaman a `/usr/local/bin/uv`. Si queda en otro sitio, cambia esa ruta.

## 4. Copiar el código

Clona el repositorio o copia la carpeta desde tu ordenador, sin `.venv/` ni datos:

```sh
# desde tu ordenador
rsync -a --exclude .venv --exclude .git --exclude __pycache__ --exclude .pytest_cache \
  "BOT-FACEBOOK-APP/" usuario@IP-del-VPS:/tmp/bot-facebook/
# en el VPS
sudo mkdir -p /opt/bot-facebook
sudo rsync -a --delete --exclude .venv --exclude .python /tmp/bot-facebook/ /opt/bot-facebook/
sudo chown -R botfb:botfb /opt/bot-facebook
```

O con git (si el repo existe y el VPS tiene acceso):

```sh
sudo -u botfb git clone <url-del-repo> /opt/bot-facebook   # la carpeta debe estar vacía y ser de botfb
```

Instala las dependencias como `botfb`. Python se guarda dentro de `/opt/bot-facebook/.python` y la caché
de uv en los datos: los servicios usan esas mismas rutas.

```sh
cd /opt/bot-facebook
sudo -u botfb env HOME=/var/lib/bot-facebook \
  UV_PYTHON_INSTALL_DIR=/opt/bot-facebook/.python \
  UV_CACHE_DIR=/var/lib/bot-facebook/.cache/uv \
  uv sync --frozen --no-dev
sudo chmod 755 /opt/bot-facebook/despliegue/copia-seguridad.sh
```

## 5. El `.env`

Va en la carpeta de datos, no junto al código:

```sh
sudo -u botfb touch /var/lib/bot-facebook/.env
sudo chmod 600 /var/lib/bot-facebook/.env
sudo -u botfb nano /var/lib/bot-facebook/.env
```

Como mínimo (las claves META_* salen de `GUIA-META.md`):

```
META_APP_SECRET=
META_VERIFY_TOKEN=
META_PAGE_ID=
META_PAGE_TOKEN=
GRAPH_VERSION=v27.0
PANEL_DOMINIO=bot.tudominio.com
PANEL_HTTPS=1
PANEL_HOST=127.0.0.1
PANEL_PUERTO=8766
PANEL_SESION=          # openssl rand -hex 32
PANEL_CONTRASENA=      # OBLIGATORIA: al menos 8 caracteres (ver la nota de abajo)
CONTACTO_EMAIL=
NOMBRE_LEGAL=
SMTP_...               # para las alertas y los avisos de leads
CENTRAL_...            # si se conecta al servidor central
```

- `PANEL_DOMINIO` tiene que ser exactamente el dominio de Caddy (sin `https://`). El panel rechaza otro Host.
- **La primera contraseña del panel no se puede crear desde internet.** Hay dos formas:
  - poner `PANEL_CONTRASENA` aquí, en claro (al menos 8 caracteres), y entrar con ella; después se cambia en el panel;
  - o abrir el panel por un túnel SSH (`ssh -L 8766:127.0.0.1:8766 usuario@servidor` y después http://127.0.0.1:8766) y crearla ahí.
- `PANEL_HOST` se queda en `127.0.0.1`: solo Caddy entra desde fuera.
- El panel reescribe este `.env` cuando guardas el token en **Conexión**. Comprueba que sigue en 600:
  `sudo stat -c '%a %U' /var/lib/bot-facebook/.env` → `600 botfb`.

## 6. Servicios (systemd)

```sh
sudo cp /opt/bot-facebook/despliegue/bot-fb-web.service /opt/bot-facebook/despliegue/bot-fb.service \
        /opt/bot-facebook/despliegue/bot-fb-copia.service /opt/bot-facebook/despliegue/bot-fb-copia.timer \
        /etc/systemd/system/
sudo systemd-analyze verify /etc/systemd/system/bot-fb*.service /etc/systemd/system/bot-fb-copia.timer
sudo systemctl daemon-reload
sudo systemctl enable --now bot-fb-web bot-fb
systemctl status bot-fb-web bot-fb          # los dos «active (running)»
curl -s http://127.0.0.1:8766/salud         # JSON con "ok"
```

- `bot-fb-web` hace `python -m bot migrar` antes de arrancar (prepara la base).

### Perfil personal (fase P2, solo si el cliente lo usa)

- Un servicio más: `bot-fb-perfil` (`python -m bot perfil`). No abre Chrome: el navegador está en la computadora del cliente, que habla con `https://bot.tudominio.com/api/perfil/*` (lo atiende `bot-fb-web`, detrás del mismo Caddy).
- Se instala igual que los otros: `sudo cp /opt/bot-facebook/despliegue/bot-fb-perfil.service /etc/systemd/system/`, `daemon-reload` y `sudo systemctl enable --now bot-fb-perfil`.
- Log: `/var/lib/bot-facebook/logs/perfil.log`. Candado: `perfil.lock` (un solo proceso).
- Hace falta el dominio definitivo antes de vincular la computadora (Panel → `/admin/perfil` → Vincular).
- Los servicios usan `uv run --frozen --no-dev`. `--no-dev` hace falta porque el entorno se instaló sin
  pytest; sin él, uv intentaría instalarlo al arrancar.
- Endurecimiento: el sistema es de solo lectura para el bot, salvo `/var/lib/bot-facebook` y el `.venv`.

## 7. Caddy (HTTPS)

```sh
sudo apt install -y debian-keyring debian-archive-keyring apt-transport-https
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | sudo gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' | sudo tee /etc/apt/sources.list.d/caddy-stable.list
sudo apt update && sudo apt install -y caddy
sudo cp /opt/bot-facebook/despliegue/Caddyfile /etc/caddy/Caddyfile
sudo nano /etc/caddy/Caddyfile          # cambia bot.tudominio.com por tu dominio
sudo caddy validate --config /etc/caddy/Caddyfile
sudo systemctl reload caddy
curl -s https://bot.tudominio.com/salud
```

Si el navegador avisa del certificado, espera un minuto (Caddy lo está sacando) y mira `journalctl -u caddy`.

Después, en la app de Meta (ver `GUIA-META.md`):

- Callback URL: `https://bot.tudominio.com/webhook` y el mismo `META_VERIFY_TOKEN`.
- En App settings › Basic: `/privacidad`, `/terminos` y `/borrado-datos` con el dominio nuevo.
- En el panel, **Conexión** › suscribir la Página (campos `feed` y `messages`).

## 8. Copia de seguridad diaria

```sh
sudo systemctl enable --now bot-fb-copia.timer
systemctl list-timers bot-fb-copia            # próxima ejecución, cada día a las 3:15
sudo systemctl start bot-fb-copia             # pruébala una vez a mano
journalctl -u bot-fb-copia -n 20
sudo ls -l /var/lib/bot-facebook/copias
```

- Cada copia es `copias/bot-AAAA-MM-DD_HHMMSS.db.gz`. Las de más de 14 días se borran solas.
- `copias/env.ultimo` es la última copia del `.env`. **Lleva el token de la Página**: trátala como una contraseña.
- Lleva de vez en cuando una copia fuera del VPS (por ejemplo, `rsync` a tu ordenador).

## 9. Registros

```sh
journalctl -u bot-fb-web -f                 # panel y webhook, en directo
journalctl -u bot-fb -n 100                 # cola: DMs, respuestas, errores de Meta
journalctl -u bot-fb-web --since "1 hour ago"
sudo ls /var/lib/bot-facebook/logs/         # bot.log (proceso trabajar) y web.log (panel y webhook)
sudo tail -f /var/log/caddy/bot-facebook.log
```

## 10. Actualizar

```sh
# copia el código nuevo como en el paso 4 (rsync a /tmp y luego a /opt, o `sudo -u botfb git -C /opt/bot-facebook pull`)
sudo systemctl start bot-fb-copia                    # copia antes de tocar nada
sudo chown -R botfb:botfb /opt/bot-facebook
cd /opt/bot-facebook && sudo -u botfb env HOME=/var/lib/bot-facebook \
  UV_PYTHON_INSTALL_DIR=/opt/bot-facebook/.python UV_CACHE_DIR=/var/lib/bot-facebook/.cache/uv \
  uv sync --frozen --no-dev
sudo systemctl restart bot-fb-web bot-fb             # web migra la base al arrancar
curl -s http://127.0.0.1:8766/salud
```

Si cambió algún archivo de `despliegue/`, cópialo otra vez a `/etc/...` y haz `sudo systemctl daemon-reload`
(o `sudo systemctl reload caddy` si fue el Caddyfile).

## 11. Restaurar una copia

```sh
sudo systemctl stop bot-fb bot-fb-web
cd /var/lib/bot-facebook
sudo -u botfb mv bot.db "bot.db.antes-$(date +%Y%m%d%H%M%S)"
sudo rm -f bot.db-wal bot.db-shm
sudo -u botfb sh -c 'gunzip -c copias/bot-AAAA-MM-DD_HHMMSS.db.gz > bot.db'
sudo -u botfb sqlite3 bot.db "PRAGMA integrity_check;"      # debe decir ok
sudo chmod 600 bot.db
sudo systemctl start bot-fb-web bot-fb
```

Si también se perdió el `.env`: `sudo -u botfb install -m 600 copias/env.ultimo .env`.

Ojo: lo que pasó entre la copia y ahora se pierde. Los comentarios de esas horas pueden volver a recibir DM
si Meta reenvía el aviso. Arranca con el bot en pausa o en modo de prueba y revisa el Registro.

## Sin VPS: todo en la computadora del cliente

Decisión del usuario (1 dic): la Página y el perfil corren en la computadora del cliente, siempre encendida. El
instalador deja los servicios arrancando solos y descarga `cloudflared` en `<datos>/bin/`. No hacen falta Caddy, VPS
ni este documento salvo esta sección.

- **El panel solo se abre en esa computadora**: `http://127.0.0.1:8766`. Nunca pasa por el túnel.
- **`python -m bot tunel`** abre la puerta pública en `127.0.0.1:8767` (`PUBLICO_PUERTO`). Solo tiene `/webhook`,
  `/privacidad`, `/terminos`, `/borrado-datos` y `/salud`; todo lo demás da 404. Después lanza `cloudflared` hacia
  ella. Log: `logs/tunel.log`.
- `cloudflared` se busca en `BOT_FB_CLOUDFLARED`, luego en `<datos>/bin/cloudflared` (`.exe` en Windows) y luego en el
  PATH. Si no está, o la Página no está conectada, el servicio espera y vuelve a mirar cada 3 minutos.

### Túnel rápido (por defecto, sin cuenta)

- `cloudflared tunnel --no-autoupdate --url http://127.0.0.1:8767` da una dirección `https://<algo>.trycloudflare.com`.
- **Cambia cada vez que se reinicia** la computadora o cloudflared. El bot se la dice solo a Meta
  (`POST /{app-id}/subscriptions`) y vuelve a suscribir la Página. Para eso necesita en **Conexión**: App ID,
  App Secret y verify token (`META_APP_ID`, `META_APP_SECRET`, `META_VERIFY_TOKEN`).
- Las páginas de privacidad, términos y borrado también cambian de dirección: Conexión enseña las de ahora.
- Cloudflare no da garantía de servicio para los túneles rápidos.

### Túnel fijo (con dominio en una cuenta de Cloudflare)

1. En Cloudflare Zero Trust › Networks › Tunnels, crea un túnel y añade un «Public hostname»
   (`bot.tudominio.com` → `http://127.0.0.1:8767`).
2. Copia el token del túnel y ponlo en el `.env` como `CLOUDFLARE_TUNEL_TOKEN`, y el nombre como
   `PUBLICO_DOMINIO=bot.tudominio.com`.
3. Reinicia el servicio del túnel. Lanza `cloudflared tunnel --no-autoupdate run` con el token en la variable
   `TUNNEL_TOKEN` (nunca en la línea de órdenes ni en los logs).

La dirección ya no cambia: `https://bot.tudominio.com/webhook`.

### Qué hace el bot solo

- Si cloudflared se cae, lo vuelve a lanzar (esperas de 5 s a 5 min).
- Cada vez que cambia la dirección, espera a que la puerta responda, avisa a Meta y reintenta si Meta dice que no.
- Si con la Página conectada el túnel lleva más de 15 min sin señales, sin dirección o sin que Meta tenga la nueva,
  manda el correo «La Página no recibe comentarios: el túnel no funciona» (como mucho uno por hora).
- Comprobar: `curl -s http://127.0.0.1:8767/salud` en la computadora, y Conexión en el panel.

## Variante sin dominio: túnel de Cloudflare (con VPS)

Se salta el paso 7 (Caddy) y el puerto 443 no hace falta abrirlo. `cloudflared` pone el HTTPS.

Instalar `cloudflared` (repositorio oficial de Cloudflare):

```sh
sudo mkdir -p --mode=0755 /usr/share/keyrings
curl -fsSL https://pkg.cloudflare.com/cloudflare-main.gpg | sudo tee /usr/share/keyrings/cloudflare-main.gpg >/dev/null
echo 'deb [signed-by=/usr/share/keyrings/cloudflare-main.gpg] https://pkg.cloudflare.com/cloudflared any main' \
  | sudo tee /etc/apt/sources.list.d/cloudflared.list
sudo apt update && sudo apt install -y cloudflared
```

### A. Túnel rápido (solo pruebas, sin cuenta)

```sh
cloudflared tunnel --url http://127.0.0.1:8766
```

- Imprime `https://algo-al-azar.trycloudflare.com`. Pon ese host en `PANEL_DOMINIO` (con `PANEL_HTTPS=1`),
  reinicia `bot-fb-web` y cambia la Callback URL en Meta.
- **La dirección cambia cada vez que se reinicia.** Sin garantía de servicio. No sirve para el cliente.
- Si Meta no puede entregar avisos durante 1 hora, desactiva el webhook y quita la suscripción de la Página:
  al volver, suscríbela otra vez desde **Conexión**.

### B. Túnel con nombre (estable; necesita un dominio en una cuenta de Cloudflare)

```sh
cloudflared tunnel login
cloudflared tunnel create bot-facebook
cloudflared tunnel route dns bot-facebook bot.tudominio.com
```

`/etc/cloudflared/config.yml`:

```yaml
tunnel: <ID-del-túnel>
credentials-file: /etc/cloudflared/<ID-del-túnel>.json
ingress:
  - hostname: bot.tudominio.com
    service: http://127.0.0.1:8766
  - service: http_status:404
```

```sh
sudo cp ~/.cloudflared/<ID-del-túnel>.json /etc/cloudflared/
sudo cloudflared service install
sudo systemctl status cloudflared
curl -s https://bot.tudominio.com/salud
```

Con el túnel, la petición llega al bot desde `127.0.0.1` (el propio `cloudflared`), igual que con Caddy.
No pongas `httpHostHeader` en `config.yml`: el panel distingue por el Host una visita de internet de un túnel SSH (la primera contraseña solo se crea por SSH).
Comprueba que el límite de intentos por IP del panel ve la IP real del visitante. Si no, avisa.
