# Protocolo computadora ↔ VPS (lado del agente)

Versión del protocolo: **1**. Plan 2.0: los trabajos cambian (ver §3) y el VPS pide un agente 2.0.0 o más nuevo (`VERSION_MINIMA_AGENTE`). Base: DISENO-PERFIL.md §2.7 y §3.
Aquí está lo que el agente hace **de verdad** y cómo se leyó lo que §2.7 deja abierto.
La fase P2 (API y `PerfilRemoto` en el VPS) tiene que cumplir esto, o cambiarlo aquí primero.

Regla para leer lo dudoso: ante dos lecturas, la que más protege I1 (nunca dos DMs) e I2 (nunca «revisa tus mensajes» sin DM confirmado).

## 1. Conexión

- Dirección y token en `agente.env` de la carpeta de datos del agente: `PERFIL_VPS_URL` y `PERFIL_AGENTE_TOKEN`.
- Carpeta de datos: `~/Library/Application Support/Bot Facebook Perfil` (Mac), `%LOCALAPPDATA%\Bot Facebook Perfil` (Windows). La variable `BOT_FB_AGENTE_DATOS` manda sobre todo.
- Solo `https://`. `http://` solo para `127.0.0.1` / `localhost` (pruebas).
- Todas las llamadas llevan:
  - `Authorization: Bearer <token>` (menos `alta`);
  - cabeceras `X-Perfil-Protocolo: 1` y `X-Perfil-Version: <versión>`;
  - en los cuerpos JSON, también `"protocolo": 1` y `"version": "<versión>"`.
- El token nunca sale en un log ni en un error.

## 2. Llamadas

| Llamada | Cuerpo que manda el agente | Qué espera |
|---|---|---|
| `POST /api/perfil/alta` | `{"codigo": "...", ...}` | 200 `{"token": "<≥32 caracteres>"}` |
| `POST /api/perfil/latido` | ver §5 | 200 JSON (o 204) |
| `GET /api/perfil/trabajo?espera=25` | — | 200 con un trabajo, o 204 |
| `POST /api/perfil/trabajo/{id}` | `{"resultado": {...}}` | 200/201/204 |
| `POST /api/perfil/trabajo/{id}/captura` | PNG (`image/png`), ≤ 2 MB | 200/201/204 |

Códigos:

- 401 / 403 → token no válido. El agente no toca Facebook y vuelve a probar cada 5 min.
- 5xx, 429, sin conexión o tiempo agotado → «VPS caído». Espera 5 s, 10 s, 20 s… hasta 5 min. Si además no hay internet (1.1.1.1, 8.8.8.8 y www.facebook.com fallan), espera 1 min. Nunca toca Facebook por su cuenta.
- Resultado con 404 / 409 / 410 → el VPS ya no lo quiere: se da por entregado.

## 3. Trabajo (lo que entrega el VPS)

```json
{"id": 41, "tipo": "enviar_dm", "datos": {...}, "quedan_s": 175.0}
```

- `id`: entero > 0. Sin id válido, el agente no hace nada (no puede ni contestar).
- **`base_id`** (CONTRATOS §15.4): id aleatorio y fijo de la base del VPS (`telemetria.base_id`), arriba del todo
  (`{"id", "tipo", "datos", "quedan_s", "base_id"}`; también se acepta dentro de `datos`). El diario del agente va
  ligado a él: con otra base, el diario viejo se guarda aparte (`diario-<fecha>.jsonl`) y se empieza uno nuevo, así
  no se responde `ya_empezado` a ids de otra base ni se le mandan sus resultados. Sin `base_id` (VPS viejo): como
  antes. Un diario de antes (sin base) adopta la primera que llega sin borrar nada.
- **`quedan_s`** (decisión): segundos que le quedan al trabajo según el reloj del VPS (`vence_en − ahora`). §2.7 dice «los segundos que le quedan» sin nombre. Se cuenta desde que llega, con el reloj de la computadora. **Sin `quedan_s` (o no numérico) = 0 → `no_empezado`.**
- `datos.cuenta_id` (opcional, en cualquier trabajo): número de la cuenta del perfil (`perfil_cuenta_id`). El vigía para si la cookie `c_user` es otra. También vale en la respuesta del latido.
- Los ids de personas y comentarios pueden venir con o sin `perfil:` delante. El agente lo quita.
- Todo `datos` se valida como dato no fiable. Si algo no cuadra → `antes_de_enviar` y no se toca Facebook. Solo se abren URL `https://www.facebook.com/...`.

### Tipos y sus datos

| Tipo | `datos` | `ok` devuelve |
|---|---|---|
| `enviar_dm` | `numero` (o `alias`), `texto`, **`marca`** (obligatoria), `alias` opcional, `chat` opcional (`/messages/t/<id>` o `/messages/e2ee/t/<id>`, si el VPS lo conoce: se va directo a ese chat; otra forma se ignora) | `recipient_id: "perfil:<n>"`, `message_id: <firma>`, `chat` (el chat donde se escribió, si se sabe: el VPS lo recuerda y lo manda la vez siguiente) |
| `enviar_mensaje` | `numero`, `texto`, `marca` opcional, `chat` opcional | igual que `enviar_dm` |
| `responder` | `post_id`, `comentario_id`, `texto`, `url` opcional, `cuenta_alias` opcional, `nombre` opcional (Plan 2.0, para la @mención) | `respuesta_id: str \| null`, `via: "respuesta" \| "mencion" \| null`, `existe: bool` (`false`: el comentario ya no está y el VPS no manda el DM) |
| `leer_comentarios` | `post_id`, `url` opcional, `conocidos: [ids]`, `completo: bool` | `post_id`, `comentarios: [...]`, `filtro`, `fin`, `conocido`, `origen: "directo" \| "chrome"` (Plan 2.0, C9: primero sin abrir la página) |
| `leer_publicaciones` | `cuenta_id` opcional, `reels: bool` | `publicaciones: [{id, url, tipo}]` |
| `leer_notificaciones` | — | Plan 2.0: `avisos: [{post_id, url, comentario_id \| null, agrupado}]` (antes `publicaciones`) |
| `leer_bandeja` | `firmas: {numero: ultimo_visto}`, `max_chats` (1–50, por defecto 15) | ver §6 |
| `comprobar_sesion` | — | `cuenta_id: str \| null`, `sesion: bool` |
| `autoprueba` | — | `correcta: bool`, `fallos: [str]` |
| `abrir_sesion` | — | `ventana: true` |
| `cerrar_sesion` | — | `cerrada: bool` |
| `actualizar` | lo que defina la fase P4 | lo que devuelva `bot.agente.actualizar.desde_trabajo(datos)` (`{"ok": true, "lanzada": true}`: la actualización sigue en un proceso aparte); sin esa función → `no_empezado`. En Windows, si no se puede `CREATE_BREAKAWAY_FROM_JOB`, se lanza como tarea propia `BotFacebookPerfil-actualizar` (CONTRATOS §47); si tampoco se puede, error y no se para nada |

- **`marca`** (decisión): el trozo de texto que identifica el DM de **esa** publicación, p. ej. `utm_content=perfil-<post>`. Lo manda el VPS. El agente no lo inventa. Plan 2.0 (C1): el agente ya no la busca en el chat; el VPS la sigue mandando.
- `url` de la publicación: si no viene, `https://www.facebook.com/<post_id>`. El enlace al comentario es esa URL con `comment_id=<id>`.
- Comentario devuelto: `{"id", "autor_id", "autor_nombre", "autor_alias", "texto", "fecha", "respuesta_a"}`. Ids sin prefijo: el VPS pone `perfil:<post>_<id>`. Sin `legacy_fbid` no se devuelve. `autor_id` null = solo alias o «Usuario de Facebook». `respuesta_a` = id del comentario padre (o `"desconocido"`).
- `conocidos` puede llevar `perfil:<post>_<id>` o solo `<id>`.

## 4. Resultado (regla 8)

Uno de:

- `{"ok": true, ...}`
- `{"error": "antes_de_enviar", "detalle"?}` — seguro que no se pulsó Intro.
- `{"error": "tras_enviar", "detalle"?}` — se pulsó Intro y no se pudo confirmar. **Nunca se reintenta.**
- `{"error": "cerrado"}`, `{"error": "chat_sin_confirmar"}`, `{"error": "no_disponible"}`. `chat_sin_confirmar` en `enviar_dm`/`enviar_mensaje` (CONTRATOS §46): antes de escribir, la cabecera dice claramente que el chat abierto es de OTRA persona; no se escribe nada, el agente olvida ese chat y el VPS lo reintenta a los 5 min (al 2.º, `fallido`). Si no se puede saber de quién es el chat, se escribe igual (C1).
- `{"error": "parada", "clase": "...", "sin_enviar": bool, "detalle": "..."}`. Clases: `sesion_cerrada`, `verificacion`, `captcha`, `demasiado_rapido`, `restringido`, `suspendida`, `contenido`, `desconocido`, `limite_solicitudes`. Esta última (18 dic): Facebook enseña «límite de solicitudes de mensaje» en el chat o la ventanita, antes de escribir (`sin_enviar: true`); el VPS solo frena los DM 24 h, no el perfil entero.
- `{"error": "no_empezado", "detalle"?}`, `{"error": "ya_empezado"}`
- Solo `responder`: `{"error": "sin_caja", "detalle"?}` (nada publicado; el VPS manda el DM igual) y `{"error": "otra_publicacion", "detalle"?}` (CONTRATOS §45: la página abierta no era la publicación pedida; nada escrito, sin DM, el VPS lo reintenta más tarde). Un número suelto (`/<n>`, `/videos/<n>`) y un reel (`/reel/<n>`, `/watch?v=<n>`) con el mismo número son la misma publicación; un error de Playwright al abrir el comentario cuenta como intento fallido y también pasa por esa comprobación (§46.3).

Decisiones:

- **Cualquier fallo después de pulsar Intro es `tras_enviar`**, aunque la pantalla dijera otra cosa (`no_disponible`, `chat_sin_confirmar`, `antes_de_enviar`). Excepciones: `cerrado` (Facebook puso «no puede recibir» bajo nuestro mensaje: no le llegó; tras pulsar Intro va con `"detalle": "tras_pulsar"`, y el VPS cuenta a esa persona como ya atendida en esa publicación, CONTRATOS §29) y `parada` con `sin_enviar: false`.
- `contenido` (enlace denunciado) es una clase de parada nueva: §3.3 la manda a `parado_revision`. El VPS la trata como `desconocido` si no la conoce.
- `no_empezado` también sale si: el tipo es desconocido, el diario no se puede escribir, la ventana de inicio de sesión está abierta o `actualizar` no existe aún.
- **`detalle` puede llevar el número de la persona** (para soporte). Nunca textos de mensajes.
- **Sin internet** (CONTRATOS §15.2): si un trabajo falla al navegar (`net::ERR_…`, navegación que no termina) antes
  de pulsar Intro, el agente mira si hay internet. Sin internet → `no_empezado` con `detalle: "sin internet en la
  computadora"`, el latido dice `internet: false` y el agente espera 1 min antes de pedir otro. Con Intro pulsado
  sigue siendo `tras_enviar`.

## 5. Latido (cada 60 s, en un hilo aparte)

```json
{"protocolo": 1, "version": "0.1.0", "sistema": "Darwin 25.0", "python": "3.12.x", "disco_libre_gb": 120.5,
 "chrome": "131.0.6778.33", "cuenta": "<c_user o null>", "trabajo_en_curso": 41, "internet": true, "ventana_sesion": false, "cuelgues_24h": 0}
```

- `internet`: se mira en cada latido (abrir una conexión con 1.1.1.1 / 8.8.8.8 / Facebook). El panel suele estar en
  esta misma computadora: que conteste no dice nada de internet (CONTRATOS §15.2).
- `ventana_sesion`: la ventana de inicio de sesión está abierta **y le queda alguna pestaña**. En Mac el botón rojo
  cierra la ventana pero no Chrome: sin pestañas cuenta como cerrada y ese Chrome se cierra para liberar el perfil
  (CONTRATOS §15.3). Las pestañas se cuentan por el puerto de depuración local con el que se abre esa ventana
  (`--remote-debugging-port=0`, `DevToolsActivePort`, `/json/list`); si no se puede, manda el proceso.
- El hilo del latido no se para por un error raro: lo apunta en el log y sigue.
- Respuesta: si trae `cuenta_id` (número), el agente la usa para el vigía. El resto (`version_minima`, `actualizar`) es del VPS: el agente no deja de pedir trabajo por ello (el VPS no le dará).
- `chrome`: la versión de Chrome, leída por CDP tras el primer trabajo con el navegador abierto (null hasta entonces).
- `cuenta_alias` (opcional, texto `[A-Za-z0-9._-]{1,100}`): el VPS lo acepta y lo enseña, pero este agente aún no lo
  manda (no sabe el alias de la cuenta sin abrir su perfil).

## 6. Bandeja (`leer_bandeja`)

- Firma de un mensaje: SHA-256 (32 hex) de `número`, quién lo escribió y su texto **más los dos mensajes anteriores**. La misma cada vez que se lee el mismo chat.
- El agente devuelve, por cada chat abierto:
  `{"numero", "nombre", "solicitud": bool, "mensajes": [{"firma", "propio", "texto", "aviso"}], "firma_ultima", "firma_encontrada"}`.
  `mensajes` = todo lo que va **después** de la firma del VPS (todo, si no la encuentra), 50 como mucho.
- Además: `saltados: [{"numero", "motivo"}]` (grupos y chats que no son de una persona: no se leen) y `pendientes` (chats que no cupieron en `max_chats`).
- **El VPS debe guardar `ultimo_visto = firma_ultima`** después de guardar los mensajes (también si el último es nuestro). Si no, el agente volverá a abrir ese chat cada vez.
- Para no abrir todos los chats, el agente guarda en `bandeja.json` (local, solo resúmenes): por número, el resumen de la vista previa y la `firma_ultima` que devolvió. No abre un chat si la vista no cambió **y** la firma del VPS es esa. Si el resultado se perdió, la firma del VPS no coincide y el chat se vuelve a leer: el teléfono no se pierde.
- Las solicitudes nunca se aceptan al leer. Se leen todos los chats de personas (también amigos), como pidió el dueño. Los grupos no.
- Límite conocido: dos mensajes idénticos seguidos más de tres veces tienen la misma firma. Repetir «info» no pierde nada útil.

## 7. Garantías del lado de la computadora (I1 / I2)

1. **Diario** (`diario.jsonl`, con `fsync`): `empezado` antes de tocar Facebook; `pulsado` justo antes de Intro; `resultado`; `entregado`.
2. **Un id ya visto → `ya_empezado`**, sin tocar Facebook. También tras reiniciar el agente. Si el VPS reusara ids (base restaurada de una copia), el agente se negaría: es lo conservador. Nunca se reenvía el resultado viejo de ese id (podría ser de otro trabajo).
3. **Margen**: con menos de 20 s → `no_empezado`. Justo antes de Intro se mira otra vez: con el margen o menos, **no se pulsa** → `antes_de_enviar`. Margen (CONTRATOS §15.11): **60 s** en `enviar_dm` y `enviar_mensaje`, **45 s** en `responder`, 3 s en lo demás. Un trabajo que escribe no empieza si no le quedan su margen + 20 s (80 s un DM, 65 s una respuesta). Lo que el VPS da por caducado nunca se envía a sus espaldas.
4. Si no se puede apuntar `pulsado` en el diario, no se pulsa.
5. Un trabajo de lectura no puede pulsar Intro (se corta antes).
6. **Corte del agente a mitad**: al volver, el trabajo sin resultado se devuelve como `tras_enviar` si consta `pulsado`, o `antes_de_enviar` si no. Nunca se repite.
7. Resultados sin entregar se mandan antes de pedir otro trabajo. Repetirlos no hace nada en el VPS.
8. **DM enviado (Plan 2.0, C1)**: Intro pulsado, ~2,5 s y vigía. Sin recargar el chat. Un aviso de Facebook debajo de
   nuestro mensaje se respeta («no se entregó» → `cerrado`; «vas demasiado rápido» y otros → parar).
9. **Chat de la persona (Plan 2.0)**: el chat conocido (el que manda el VPS o uno donde ya se le escribió) o el que
   abre «Message» desde su perfil. La bandeja sigue confirmando la cabecera (`abrir_hilo`).
10. Paradas: la página se deja tal cual con verificación, captcha o sesión. Con `demasiado_rapido` / `restringido`, a una pestaña en blanco.
11. Capturas: solo sube la copia **borrosa** (`-correo.png`). La nítida y el HTML se quedan en la computadora 30 días.

## 8. Dudas abiertas (para P2 o para el dueño)

- Grupos: el dueño dijo «todos los chats». El agente **no** lee grupos (no son de una persona y `confirmar_numero` en un grupo sería raro). ¿Se confirma?
- Plan 2.0 (tarea 10, C1): el DM va por un solo camino (chat conocido o su perfil → «Message») y no confirma la cabecera del chat ni recarga después; no hay `dm_ya_enviado`.
- Plan 2.0 (tareas 8 y 9): ya no hay trabajo `ya_respondido` ni se busca la respuesta recargando la página. La
  respuesta se confirma por la respuesta del servidor; si no llega, se da por publicada sin id y nunca se repite.
- Lectura de comentarios (Plan 2.0, C9): primero la lectura directa sin abrir la página; si falla, Chrome lee la
  primera página que trae la publicación, sin cambiar el orden ni cargar más.
- Todos los selectores y textos están `POR_CALIBRAR` (fase 0). Los nombres de operación de `/api/graphql/` también.
- El VPS debe entender `quedan_s`, `marca` y `contenido` como aquí. Si P2 elige otros nombres, se cambia aquí primero.
