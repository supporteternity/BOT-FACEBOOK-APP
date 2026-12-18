# Bot de Facebook: comentario → mensaje privado → respuesta pública

Este programa trabaja para tu **Página de Facebook**. Cada vez que alguien comenta una publicación o un reel:

1. Le **responde en el comentario** («te mando la info por privado», con variantes) y le manda **un mensaje privado por Messenger** con la información y el enlace a tu landing. **El orden se sortea en cada comentario**: unas veces primero la respuesta y otras primero el mensaje privado, con **5 a 20 segundos al azar** entre los dos.
2. Si va primero la respuesta y el comentario ya no existe, no le escribe por privado.
3. Si uno de los dos no sale, el otro sale igual. Si el mensaje privado no sale, se reintenta **una vez a los 5 minutos**. Si **3 mensajes privados seguidos** fallan, los mensajes privados se paran hasta pulsar «Reanudar» (la respuesta pública sigue) y te avisa en el panel y por correo.
4. Entre un comentario y el siguiente espera **de 30 a 60 segundos, al azar** (no se cambia en el panel). Si Facebook avisa de que llegaste al **límite de solicitudes de mensaje**, los mensajes privados esperan en la cola 24 horas y salen solos después; la respuesta pública sigue y te avisa en el panel y por correo. Como mucho **1000 mensajes privados al día**: lo que llega después espera en la cola, en orden, al día siguiente.
5. **Sin descansos.** Trabaja día y noche. Solo se para si lo apagas en el panel, si Meta o Facebook piden ir más despacio (espera y sigue solo) o si hace falta una persona (te avisa por correo).

Reglas que el bot cumple siempre:

- **Un solo mensaje por persona y publicación**, aunque comente varias veces. En otra publicación sí recibe otro.
- Se atiende **por orden de llegada**.
- **Nunca manda dos veces el mismo mensaje**. Si no sabe si un mensaje llegó (por ejemplo, Facebook tardó demasiado en contestar), lo da por enviado y no lo repite.
- No contesta a los comentarios de la propia Página ni a las respuestas dentro de otro comentario (salvo que lo actives en Ajustes).
- Facebook solo deja escribir por privado **una vez por comentario** y **en los 7 días siguientes**. Pasado ese plazo, el comentario se marca como caducado.

**Leads.** Si la persona contesta por Messenger con su **número de teléfono**, el bot:

- lo guarda en **Leads**;
- te avisa por email (y a tu GoHighLevel, si lo configuras);
- le confirma que tienes su número.

El resto de la conversación la lleva tu equipo desde Meta Business Suite. Sin número, el bot solo contesta una vez, con la información, a quien le escribe por Messenger y aún no la tenía.

Funciona con la **API oficial de Meta** (webhooks y respuestas privadas). No usa navegador, ni cookies, ni perfiles personales.

---

## 1. Cómo está montado

El bot vive en un servidor (VPS) con HTTPS. Son dos procesos:

- **web** (`python -m bot web`): el panel y el webhook. Meta avisa aquí de cada comentario y cada mensaje. Solo guarda el aviso y contesta enseguida.
- **trabajar** (`python -m bot trabajar`): atiende la cola. Manda los mensajes, publica las respuestas y registra los leads. Solo puede haber **uno** en marcha.

Todo se guarda en una base SQLite. Si el servidor se reinicia, no se pierde nada: el bot sigue donde estaba.

Los datos (base, registros y `.env` con los secretos) viven en la **carpeta de datos**: variable `BOT_FB_DATOS`, por defecto `~/.bot-facebook`. Nunca dentro del código ni en git. Ver [.env.ejemplo](.env.ejemplo).

La instalación en el servidor está en [despliegue/DESPLEGAR.md](despliegue/DESPLEGAR.md).

## 2. Antes de empezar (lo hace la agencia)

- Una **app de Meta** (tipo Business) con Messenger y Webhooks.
- Acceso de administrador a la Página del cliente.
- Permisos: `pages_messaging`, `pages_manage_metadata`, `pages_read_engagement`, `pages_manage_engagement` y `pages_show_list`.
- En la app de Meta, la URL del webhook es `https://TU-DOMINIO/webhook`, con el mismo *verify token* que pongas en el `.env`.
- Las páginas legales que Meta pide ya están en el panel: `/privacidad`, `/terminos` y `/borrado-datos`.

## 3. El panel

Se abre en `https://TU-DOMINIO` con usuario y contraseña. Hay tres roles: **Dueño**, **Soporte** y **Equipo**.

- **Inicio**: si el bot está trabajando, cuántas personas esperan, los mensajes de hoy y los avisos. Botones para pausar y reanudar.
- **Conexión**: la Página conectada, el token y los últimos avisos de Meta. Aquí se pega el token y se suscribe la Página.
- **Publicaciones**: las publicaciones vistas, con sus comentarios. Cada una se puede apagar.
- **Textos**: el mensaje privado, la respuesta pública y la confirmación del número. Cada uno con variantes y las etiquetas `{nombre}` y `{landing}`. El mensaje privado y la respuesta pública necesitan al menos una versión activa.
- **Registro**: qué hizo el bot con cada comentario. Botón «Reintentar» para los fallidos y exportar a CSV.
- **Leads**: las personas que dejaron su número.
- **Ajustes**: landing y UTM, palabra clave, tope diario de mensajes, cada cuánto escribe, «me gusta» y **modo de prueba**.
- **Correo**, **Usuarios** y **Administración**: alertas por email, usuarios del panel, salud y avisos de Meta.

**Modo de prueba.** Viene encendido. El bot solo escribe a los **usuarios de prueba** (por su id de Facebook). Con el resto apunta en el Registro lo que habría hecho, sin escribir a nadie. Se apaga en Ajustes cuando todo está comprobado.

## 4. Cuando Meta da un error

- **La persona no acepta mensajes**, o el comentario ya no admite respuesta privada: el comentario queda atendido (ya tiene su respuesta pública) y se pasa al siguiente.
- **Límite de envíos de Meta**: el bot espera 1 h, luego 4 h y luego 24 h para los mensajes privados. Después vuelve solo. Mientras, los comentarios esperan en la cola, en orden.
- **Meta caída o sin conexión**: cada comentario se reintenta una vez a los 5 minutos. Si fallan 5 comentarios seguidos, te avisa por correo; el bot no se para.
- **Permisos o token mal**: el bot **se para** y avisa por email. Lo reanuda una persona desde el panel («Reanudar» en Inicio, o guardando un token nuevo en Conexión).

## 5. Riesgos (Meta no los publica)

- No hay un número oficial de mensajes al día. Con muchos mensajes iguales, Meta puede limitar la mensajería unas horas. Lo mitigan las variantes de texto, el tope diario y las esperas.
- El mensaje puede caer en «Solicitudes de mensajes». Por eso la respuesta pública lo menciona.
- Puede hacer falta la revisión de Meta (Advanced Access) para escribir a quien no tiene rol en la app.

---

## Para desarrollo

Requisitos: [uv](https://docs.astral.sh/uv/).

```bash
uv sync                                 # Python 3.12 y dependencias exactas (uv.lock)
uv run pytest -q                        # tests, sin internet: usan un Graph falso (tests/graph_falso.py)
uv run python -m bot --help             # órdenes: web, trabajar, migrar, clave-soporte
BOT_FB_DATOS=/tmp/prueba uv run python -m bot web   # panel en http://127.0.0.1:8766 con datos aparte
```

- `bot/`: núcleo. `graph.py` (cliente de la Graph API y clasificación de errores), `webhook.py` (firma y avisos), `procesar.py` (el flujo de cada comentario y los leads) y `trabajador.py` (la cola).
- `panel/`: FastAPI + Jinja2 con la marca SALVAJE.
- `despliegue/`: Caddy, servicios systemd y copia de seguridad diaria.

### Créditos

La clasificación de los errores de Meta (y, en la primera versión, el orden «primero el privado») se inspira en [lakpriya1s/hushreply](https://github.com/lakpriya1s/hushreply), con licencia AGPL-3.0. Se usó **solo como referencia**: este código está escrito desde cero en Python y no copia sus archivos.
