# Bot de Facebook: comentario → mensaje privado → respuesta pública

Este programa trabaja para tu **Página de Facebook**. Cada vez que alguien comenta una publicación o un reel:

1. Le manda **un mensaje privado por Messenger** con la información y el enlace a tu landing.
2. **Solo si ese mensaje llegó**, le responde en el comentario: «te lo mandé, revisa tus mensajes».
3. Si el mensaje no se pudo entregar (la persona no acepta mensajes, o Facebook no deja responder a ese comentario), le responde en público con **otro texto**, que le invita a escribir. **Nunca** le dice «revisa tus mensajes» si el mensaje no llegó.
4. **Modo desborde.** Si no hay hueco para el mensaje privado (se llegó al máximo del día, Meta limitó los envíos o Meta no responde), no deja a nadie esperando: le responde en el comentario que escriba **la palabra clave por Messenger** (ACADEMIA de fábrica; se cambia en Ajustes). Cuando escribe, el bot le manda la información. Sale como mucho una respuesta de desborde cada 20 segundos, con su propio máximo al día. Se apaga en Ajustes.
5. **El bot no se frena.** Si Meta no responde, reintenta cada minuto (3 veces) y, si el mensaje privado no pudo salir, contesta en el comentario que escriba la palabra clave. Si Meta rechaza el mensaje con un error raro, lo mismo. Si el token o los permisos fallan, avisa por correo y lo vuelve a intentar solo cada 15 minutos. Si no se sabe si un mensaje privado llegó, no publica nada y te manda un correo para que alguien atienda a esa persona. Solo se para si lo apagas en el panel o en su **descanso de noche** (02:00–06:00, se cambia en Ajustes).

Reglas que el bot cumple siempre:

- **Un solo mensaje por persona y publicación**, aunque comente varias veces. En otra publicación sí recibe otro.
- Se atiende **por orden de llegada**.
- **Nunca manda dos veces el mismo mensaje**. Si no sabe si un mensaje llegó (por ejemplo, Facebook tardó demasiado en contestar), lo da por enviado y no lo repite.
- No contesta a los comentarios de la propia Página ni de las **cuentas del equipo**, ni a los comentarios **ofensivos**.
- Facebook solo deja escribir por privado **una vez por comentario** y **en los 7 días siguientes**. Pasado ese plazo, el comentario se marca como caducado.

**Leads.** Si la persona contesta por Messenger con su **número de teléfono**, el bot:

- lo guarda en **Leads**;
- te avisa por email (y a tu GoHighLevel, si lo configuras);
- le confirma que tienes su número.

El resto de la conversación la lleva tu equipo desde Meta Business Suite. Sin número, el bot solo contesta una vez, con la información, a quien escribe la palabra clave o recibió una respuesta pública sin mensaje privado (alternativa, desborde o error), y solo si aún no la tenía.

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
- **Textos**: el mensaje privado, la respuesta pública, la respuesta alternativa y la confirmación del número. Cada uno con variantes y las etiquetas `{nombre}` y `{landing}`. Un texto público no puede llevar un teléfono.
- **Registro**: qué hizo el bot con cada comentario. Botón «Reintentar» para los fallidos y exportar a CSV.
- **Leads**: las personas que dejaron su número.
- **Ajustes**: landing y UTM, tope diario de mensajes, palabras ofensivas, cuentas del equipo, «me gusta» y **modo de prueba**.
- **Correo**, **Usuarios** y **Administración**: alertas por email, usuarios del panel, salud y avisos de Meta.

**Modo de prueba.** Viene encendido. El bot solo escribe a los **usuarios de prueba** (por su id de Facebook). Con el resto apunta en el Registro lo que habría hecho, sin escribir a nadie. Se apaga en Ajustes cuando todo está comprobado.

## 4. Cuando Meta da un error

- **La persona no acepta mensajes**, o el comentario ya no admite respuesta privada: respuesta pública alternativa.
- **Límite de envíos de Meta**: el bot espera 1 h, luego 4 h y luego 24 h para los mensajes privados. Después vuelve solo. Mientras, los comentarios nuevos van por el modo desborde (si el desborde también provoca el límite, espera a que acabe la pausa).
- **Meta caída o sin conexión**: reintenta a 1, 2, 5, 15 y 30 minutos. Si fallan 5 comentarios seguidos, para 30 minutos y avisa. Mientras, prueba el modo desborde; al primer fallo, espera también.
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

La lógica del flujo (primero el mensaje privado y solo después la respuesta pública, y la clasificación de los errores de Meta) se inspira en [lakpriya1s/hushreply](https://github.com/lakpriya1s/hushreply), con licencia AGPL-3.0. Se usó **solo como referencia**: este código está escrito desde cero en Python y no copia sus archivos.
