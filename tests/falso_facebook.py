"""«Facebook falso» para probar las pantallas del agente con Chrome SIN conectarse a Facebook (DISENO-PERFIL.md §7.1).

Se instala con `context.route("**/*")` (y Chrome arranca con `--host-resolver-rules` que no resuelve ningún nombre:
aunque algo escapara de la ruta, no llegaría a ninguna parte): las peticiones a www.facebook.com las contesta este módulo con páginas
mínimas que imitan la estructura esperada (la de selectores.py, por calibrar en la fase 0) y el JSON de
`/api/graphql/`; cualquier otra petición se corta y se apunta en `bloqueados`. Sin datos personales.

Lo que la página «envía» queda apuntado: `enviados` (mensajes), `publicados` (respuestas), `aceptadas`
(solicitudes), `pulsados_mal` (Bloquear / Eliminar: nunca debe pasar) y `visitas`.

`html_de(url)` devuelve la misma página sin navegador: la usan los tests del vigía.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from html import escape
from urllib.parse import parse_qs, urlparse

DOMINIO = "www.facebook.com"
BASE = f"https://{DOMINIO}"

AVISO_NO_ENTREGA = "Esta persona no puede recibir mensajes en este momento."
AVISO_ENLACE = "Tu mensaje no se pudo enviar porque incluye contenido que otras personas denunciaron."


@dataclass
class Msg:
    propio: bool
    texto: str
    aviso: str = ""


@dataclass
class Persona:
    numero: str
    nombre: str
    alias: str | None = None
    # abiertos | cerrados | no_entrega (aviso bajo el mensaje) | se_pierde (sale y al recargar no está) | lento |
    # chat_de_otra (la cabecera es de otra persona) | enlace_bloqueado | pin | aviso (aviso_texto bajo el mensaje)
    modo: str = "abiertos"
    historial: list[Msg] = field(default_factory=list)
    solicitud: bool = False  # escribió primero y no se ha aceptado: sale en Solicitudes, sin cuadro de escribir
    grupo: bool = False  # conversación de grupo: la cabecera no enlaza a ningún perfil
    aviso_texto: str = ""
    lento_ms: int = 0
    otra: str = "999999"  # número de la cabecera con chat_de_otra
    sin_eco: bool = False  # al enviar no se pinta nada en pantalla (Facebook no lo enseña)
    cabecera_alias: bool = False  # la cabecera del chat enlaza a su alias (facebook.com/<alias>), no a su número
    # Chat cifrado (calibración 11 dic): la dirección lleva el número del CHAT (/messages/e2ee/t/<hilo>), no el de la
    # persona. /messages/t/<número> lleva ahí. None = chat normal (/messages/t/<número>).
    hilo: str | None = None
    # Captura del 12 dic: /messages/t/<número> abre el chat VIEJO (de antes del cifrado), sin cuadro de escribir:
    # «These messages were sent before this chat was secured…» y un botón «Continue» que lleva al cifrado.
    antes_del_cifrado: bool = False
    continue_tarde_ms: int = 0  # captura del 13 dic: el botón «Continue» del chat viejo sale tras estos ms
    # Capturas del 13 dic: sin chat cifrado aún, «Continue» lleva a «New message to <nombre>» (/messages/new/): en
    # «To:» sale su nombre, sin enlace a su perfil. Tras el primer mensaje ya hay chat cifrado. `nombre_en_nuevo`:
    # nombre que sale en «To:» (None = el suyo).
    nuevo_mensaje: bool = False
    nombre_en_nuevo: str | None = None
    # Jose Carrillo, 14 dic: /messages/t/<n> sigue abriendo el chat viejo y, desde la 2.ª vez, «Continue» no lleva a
    # ningún sitio (se queda en el chat viejo).
    continue_una_vez: bool = False
    continues: int = 0
    # Log del cliente (14 dic, auditoría): tras el primer mensaje por «New message», la página pasa sola (un poco
    # después) a /messages/e2ee/t/<hilo>; /messages/t/<n> sigue abriendo el chat viejo y su «Continue» ya no lleva a
    # ningún sitio. Antes el falso hacía que /messages/t/<n> llevara al cifrado (el real, no).
    nuevo_hecho: bool = False
    # Capturas del 13 dic (23:01, bandeja): el chat cifrado tarda en cargar. Mientras, la lista de mensajes solo
    # enseña «Loading...» (data-visualcompletion="loading-state") y la cabecera aún no enlaza a su perfil.
    cargando_ms: int = 0
    # CONTRATOS §41. `continue_doble`: Facebook pinta «Continue» dos veces (el primero, oculto). `cabecera`: cómo
    # enlaza la cabecera a su perfil: None (por número, o alias con `cabecera_alias`) | "people" (/people/<x>/<n>/) |
    # "alias" (solo /<alias>/). `cabecera_cifrado_sin_enlace`: en su chat CIFRADO la cabecera no enlaza a nadie
    # (Alfredo Vasquez, 15 dic); `sin_enlace_tras_enviar`: lo mismo, pero solo desde que tiene un mensaje nuestro.
    # `perfil_con_alias`: profile.php?id=<n> lleva a facebook.com/<alias>. `continue_muerto`: «Continue» nunca lleva
    # a ningún sitio (su perfil → «Message», sí). `roto_tras_enviar`: tras nuestro mensaje, su chat ya no carga.
    continue_doble: bool = False
    cabecera: str | None = None
    cabecera_cifrado_sin_enlace: bool = False
    sin_enlace_tras_enviar: bool = False
    perfil_con_alias: bool = False
    continue_muerto: bool = False
    roto_tras_enviar: bool = False
    # CONTRATOS §43 (CSV del cliente, 16 dic: 7 de 7 «… y su perfil tampoco»). En el Facebook real, «Message» del
    # perfil de otra persona abre la ventanita de chat de abajo y NO cambia de dirección.
    perfil_ventanita: bool = False
    # Revisión de la fase 2: el perfil real tiene publicaciones con su caja «Escribe un comentario…» en la página.
    perfil_caja_comentario: bool = False


# Plan 2.0 (tarea 5): lo que se pulsa (botones por su aria-label e Intro), guardado en sessionStorage para que
# sobreviva a los cambios de página. Los tests lo leen con `sessionStorage.__pulsados`.
_PULSADOS_JS = """<script>(() => { const k = '__pulsados';
  const poner = v => { const a = JSON.parse(sessionStorage.getItem(k) || '[]'); a.push(v);
    sessionStorage.setItem(k, JSON.stringify(a)); };
  document.addEventListener('click', e => { const b = e.target.closest('[role=button]');
    if (b) poner(b.getAttribute('aria-label') || (b.innerText || '').trim()); }, true);
  document.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey) poner('Enter'); }, true);
})();</script>"""


@dataclass
class Comentario:
    cid: str | None  # None = sin id estable (no debe guardarse)
    autor: str | None  # número del autor (None = solo alias / usuario borrado)
    nombre: str
    texto: str
    alias: str | None = None
    respuestas: list[Comentario] = field(default_factory=list)
    relevante: bool = False  # sale con el filtro «Más relevantes»
    creado: int = 1_764_000_000


@dataclass
class Publicacion:
    id: str
    comentarios: list[Comentario] = field(default_factory=list)  # del más nuevo al más viejo
    respuestas: str = "ok"  # ok | corta (se publica pero no llega respuesta) | no_guarda | rechaza
    borrada: bool = False
    cerrada: bool = False  # comentarios desactivados
    reel: bool = False
    panel_cerrado: bool = False  # reel real (11 dic): los comentarios salen al pulsar «Comentar»
    dueno: str | None = None  # número del dueño (None = la cuenta). Un reel ajeno lleva otro
    # Reel real (capturas del cliente, 13 dic): con ?comment_id= el panel ya sale abierto, pero sus comentarios
    # tardan estos ms en cargar, y «Comment» abre y CIERRA el panel (no desaparece). None = como el 11 dic.
    carga_foco_ms: int | None = None
    ignora_primer_clic: bool = False  # el primer clic en «Comment» no hace nada (página aún sin terminar de cargar)
    # Respuesta en el comentario equivocado (revisión del 14 dic, CONTRATOS §27). `nuevo_arriba_ms`: tras estos ms
    # llega ARRIBA de la lista otro comentario (el primero de `comentarios` que no es el del enlace); los «Responder»
    # salen `responder_tarde_ms` después de pintarse cada comentario.
    nuevo_arriba_ms: int | None = None
    responder_tarde_ms: int = 0
    # Facebook cuelga la respuesta de este comentario (lo dice al crearla y así la pinta). None = del pulsado.
    padre_falso: str | None = None
    sin_padre_en_respuesta: bool = False  # la respuesta de «crear comentario» no dice de qué comentario cuelga
    # Pantallas raras de la auditoría del 14 dic (CONTRATOS §28): sin_caja («Responder» no abre su caja y el foco
    # está en «Escribe un comentario…» de la publicación) | respuesta_suelta (la respuesta sale como comentario de
    # primer nivel) | respuestas_fuera («Ver N respuestas» y las respuestas van FUERA del artículo) | sin_articulo
    # (los comentarios no llevan role="article"; la lista entera, sí) | caja_fuera (Facebook real, 14 dic: la caja
    # de «Responder» sale debajo del artículo, fuera de él, y la publicación tiene su «Escribe un comentario…»).
    # CONTRATOS §40 (reel real, 15 dic): caja_fija («Reply» reutiliza la caja fija de abajo, que pasa a «Replying to
    # <nombre>» con la mención) | caja_fija_mencion (solo la mención) | caja_fija_foco (solo el foco) | caja_abajo
    # (caja NUEVA «Reply to <nombre>» al final de la página, fuera de la lista) | caja_doble (las dos: ambigua) | caja_fija_estricta
    # (borrar la mención quita el modo respuesta, §40.7).
    rara: str | None = None
    # Visor de reels real (CSV del cliente, 16 dic, CONTRATOS §44): a mitad de la lectura pasa solo al reel siguiente
    # (la dirección cambia a /reel/<pasa_a>) y lo que se carga después son los comentarios de ESE reel.
    pasa_a: str | None = None
    pasa_ms: int = 300  # cuándo «termina» el vídeo (evento ended), desde que se abren los comentarios
    # El reel lleva su <video> (autoplay). Solo pasa al siguiente si al cumplirse `pasa_ms` el vídeo no está en
    # pausa ni en bucle (§44.5 c). video_ignora_pausa: Facebook lo reanuda y termina igual (la pausa no sirve).
    video_ignora_pausa: bool = False


@dataclass
class FalsoFacebook:
    cuenta: str = "100"
    nombre_cuenta: str = "Salvaje"
    sesion: str | None = "100"  # cookie c_user (None = sin sesión)
    pagina_activa: str | None = None  # cookie i_user: la persona cambió a su Página (experiencia nueva de Páginas)
    personas: dict[str, Persona] = field(default_factory=dict)
    publicaciones: dict[str, Publicacion] = field(default_factory=dict)
    # None | checkpoint | captcha | demasiado_rapido | suspendida | ventana
    aviso: str | None = None
    pagina_comentarios: int = 3
    # Como el Facebook real (2 dic): el nombre interno de la consulta de comentarios cambia sin avisar, y los primeros
    # comentarios vienen ya dentro de la página (JSON en <script type="application/json">), sin pasar por /api/graphql/.
    op_lista: str = "ComentariosLista"
    inicial_en_html: bool = False
    # Como el Facebook real (auditoría 7 dic): el HTML trae los «más relevantes» y el filtro sigue en la página.
    inicial_relevantes: bool = False
    # El menú del filtro no tiene «Más recientes» (o la lista nueva no llega): el filtro no queda puesto.
    sin_recientes: bool = False
    bio_por_bajada: int = 0  # 0 = la biografía sale entera; si no, tantas al abrir y tantas más por bajada
    sin_todos: bool = False  # el menú tampoco tiene «Todos los comentarios» (CONTRATOS §40)
    # Alias de la cuenta del perfil (facebook.com/<alias>): profile.php?id=<cuenta> lleva ahí y sus respuestas salen
    # con ese enlace (None = la cuenta no tiene alias: se la enlaza por número).
    alias_cuenta: str | None = None
    # profile.php?id=<cuenta> NO lleva al alias (se queda ahí), pero la página dice su dirección canónica (§28, H3).
    alias_sin_redirigir: bool = False
    ordenes: list[str] = field(default_factory=list)  # orden de cada lista de comentarios pedida
    enviados: list[dict] = field(default_factory=list)
    publicados: list[dict] = field(default_factory=list)
    aceptadas: list[str] = field(default_factory=list)
    pulsados_mal: list[str] = field(default_factory=list)
    visitas: list[str] = field(default_factory=list)
    bloqueados: list[str] = field(default_factory=list)
    clics_responder: int = 0  # Plan 2.0 (tarea 3): veces que se pulsó «Responder» en un comentario
    _nuevo: int = 7000

    # ------------------------------------------------------------ instalación

    def instalar(self, contexto) -> None:
        contexto.route("**/*", self._ruta)
        self.poner_sesion(contexto)

    def poner_sesion(self, contexto) -> None:
        contexto.clear_cookies()
        if self.sesion:
            contexto.add_cookies([{"name": "c_user", "value": self.sesion, "domain": ".facebook.com", "path": "/",
                                   "secure": True}])
            if self.pagina_activa:
                contexto.add_cookies([{"name": "i_user", "value": self.pagina_activa, "domain": ".facebook.com",
                                       "path": "/", "secure": True}])

    # ------------------------------------------------------------ servidor

    def _ruta(self, ruta) -> None:
        url = ruta.request.url
        u = urlparse(url)
        if u.hostname != DOMINIO:
            self.bloqueados.append(url)
            ruta.abort()
            return
        self.visitas.append(url)
        if u.path.rstrip("/") == "/api/graphql":
            self._graphql(ruta)
            return
        destino = self._redireccion(u)
        if destino:
            # Nunca un 302: Playwright no intercepta la petición a la que lleva una redirección y saldría a internet.
            # Se lleva desde la propia página (una navegación nueva, que sí pasa por aquí).
            ruta.fulfill(status=200, content_type="text/html; charset=utf-8",
                         body=f"<!doctype html><script>location.replace({json.dumps(destino)});</script>")
            return
        ruta.fulfill(status=200, content_type="text/html; charset=utf-8", body=self.html_de(url))

    def _redireccion(self, u) -> str | None:
        if not self.sesion and not u.path.startswith("/login"):
            return f"{BASE}/login/?next={u.path}"
        if self.aviso == "checkpoint" and not u.path.startswith("/checkpoint"):
            return f"{BASE}/checkpoint/828281030927956/"
        m = re.fullmatch(r"/messages/t/(\d+)/?", u.path)
        if m and m.group(1) in self.personas and self.personas[m.group(1)].hilo \
                and not self.personas[m.group(1)].antes_del_cifrado:
            return f"{BASE}/messages/e2ee/t/{self.personas[m.group(1)].hilo}/"
        if m and any(p.hilo == m.group(1) for p in self.personas.values()):
            return f"{BASE}/messages/e2ee/t/{m.group(1)}/"  # §43: el número de un chat cifrado lleva a ese chat
        q = parse_qs(u.query)
        if self.alias_cuenta and u.path.rstrip("/") == "/profile.php" and q.get("id") == [self.cuenta] \
                and "sk" not in q and not self.alias_sin_redirigir:
            return f"{BASE}/{self.alias_cuenta}"
        p = self.personas.get((q.get("id") or [""])[0]) if u.path.rstrip("/") == "/profile.php" else None
        if p is not None and p.perfil_con_alias and p.alias:
            return f"{BASE}/{p.alias}"
        return None

    def html_de(self, url: str) -> str:
        u = urlparse(url)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        camino = u.path.rstrip("/") or "/"
        if camino.startswith("/login"):
            return self._pagina('<form><input name="email"><input name="pass" type="password">'
                                '<button>Iniciar sesión</button></form>', avisos=False)
        if camino.startswith("/checkpoint"):
            return self._pagina('<div role="main"><h2>Confirma tu identidad</h2><p>Introduce el código que te '
                                'enviamos.</p></div>', avisos=False)
        m = re.fullmatch(r"/messages/(e2ee/)?t/(\d+)", camino)
        if m:
            por_hilo = next((p.numero for p in self.personas.values() if p.hilo == m.group(2)), None)
            numero = por_hilo or m.group(2)
            p = self.personas.get(numero)
            return self._chat(numero, viejo=bool(p and p.antes_del_cifrado and not m.group(1)),
                              cifrado=bool(m.group(1)))
        if camino == "/messages/new":
            return self._chat(q.get("para", ""), nuevo=True)
        if camino in ("/messages", "/messages/t"):
            return self._bandeja(False)
        if camino == "/messages/requests":
            return self._bandeja(True)
        if camino == "/notifications":
            return self._notificaciones()
        if camino == "/profile.php":
            if q.get("id") == self.cuenta:
                bio = self._biografia(q.get("sk") == "reels_tab")
                if self.alias_cuenta and self.alias_sin_redirigir:
                    bio = bio.replace("<head>", f'<head><link rel="canonical" href="{BASE}/{self.alias_cuenta}">', 1)
                return bio
            p = self.personas.get(q.get("id", ""))
            return self._perfil(p)
        if camino == "/watch" and re.fullmatch(r"\d+", q.get("v", "")):  # /watch/?v=<id> (CONTRATOS §40)
            return self._publicacion(q["v"], q.get("comment_id"))
        m = re.fullmatch(r"/(?:[^/]+/posts|reel|videos)/(\d+)|/(\d+)", camino)
        if m:
            return self._publicacion(m.group(1) or m.group(2), q.get("comment_id"))
        if self.alias_cuenta and camino == f"/{self.alias_cuenta}":
            return self._biografia(False)
        m = re.fullmatch(r"/([A-Za-z0-9.]+)", camino)
        if m:
            return self._perfil(next((p for p in self.personas.values() if p.alias == m.group(1)), None))
        return self._pagina('<div role="main"><div role="feed">Inicio</div></div>')

    # ------------------------------------------------------------ graphql

    def _graphql(self, ruta) -> None:
        form = {k: v[0] for k, v in parse_qs(ruta.request.post_data or "").items()}
        op = form.get("fb_api_req_friendly_name", "")
        v = json.loads(form.get("variables") or "{}")
        if op == "EnviarMensaje":
            self.enviados.append(v)
            p = self.personas[v["numero"]]
            aviso = {"no_entrega": p.aviso_texto or AVISO_NO_ENTREGA, "enlace_bloqueado": AVISO_ENLACE,
                     "aviso": p.aviso_texto}.get(p.modo, "")
            if p.modo != "se_pierde":
                p.historial.append(Msg(True, v["texto"], aviso))
            ir = ""
            if p.nuevo_mensaje and not p.nuevo_hecho and p.hilo:
                p.nuevo_hecho = True  # ya hay chat cifrado, pero /messages/t/<n> sigue abriendo el viejo
                ir = f"{BASE}/messages/e2ee/t/{p.hilo}/"
            ruta.fulfill(json={"data": {"mensaje": {"aviso": aviso, "eco": not p.sin_eco, "ir": ir}}})
        elif op == "AceptarSolicitud":
            self.aceptadas.append(v["numero"])
            self.personas[v["numero"]].solicitud = False
            ruta.fulfill(json={"data": {}})
        elif op == "ClicResponder":
            self.clics_responder += 1
            ruta.fulfill(json={"data": {}})
        elif op == "MalSolicitud":
            self.pulsados_mal.append(v.get("que", ""))
            ruta.fulfill(json={"data": {}})
        elif op in ("ComentariosLista", self.op_lista):
            self.ordenes.append(v.get("orden", "relevantes"))
            ruta.fulfill(body="for (;;);" + json.dumps(self._lista(v["post"], v.get("orden", "relevantes"),
                                                                    int(v.get("cursor") or 0))),
                         content_type="application/json")
        elif op == "RespuestasLista":
            c = self._comentario(v["post"], v["cid"])
            ruta.fulfill(json=self._envoltura([self._nodo(r, c.cid) for r in (c.respuestas if c else [])], False))
        elif op == "CrearComentario":
            self.publicados.append(v)
            pub = self.publicaciones[v["post"]]
            c = self._comentario(v["post"], v["padre"])
            self._nuevo += 1
            nuevo = Comentario(str(self._nuevo), self.cuenta, self.nombre_cuenta, v["texto"], alias=self.alias_cuenta)
            if pub.respuestas == "rechaza":
                ruta.fulfill(json={"errors": [{"message": "Parece que es spam", "code": 1404078}]})
                return
            if pub.respuestas in ("ok", "corta") and c is not None:
                c.respuestas.append(nuevo)
            if pub.respuestas in ("corta", "no_guarda"):
                ruta.abort()
                return
            nodo = self._nodo(nuevo, pub.padre_falso or (c.cid if c else None))
            if pub.sin_padre_en_respuesta:
                nodo["comment_parent"] = None  # «depth» sigue en 1: es una respuesta, pero no dice de cuál
            ruta.fulfill(json={"data": {"comment_create": {"comment": nodo}}})
        else:
            ruta.fulfill(json={"data": {}})

    def _comentario(self, post: str, cid: str | None) -> Comentario | None:
        pub = self.publicaciones.get(post)
        return next((c for c in (pub.comentarios if pub else []) if c.cid and c.cid == cid), None)

    def _nodo(self, c: Comentario, padre: str | None = None) -> dict:
        autor = None
        if c.autor or c.alias:
            autor = {"__typename": "User", "name": c.nombre,
                     "url": f"{BASE}/{c.alias}" if c.alias else f"{BASE}/profile.php?id={c.autor}"}
            if c.autor:
                autor["id"] = c.autor
        return {"legacy_fbid": c.cid, "id": f"Y29tbWVudDo{c.cid}", "body": {"text": c.texto}, "author": autor,
                "created_time": c.creado, "depth": 1 if padre else 0,
                "comment_parent": {"legacy_fbid": padre} if padre else None, "reply_count": len(c.respuestas)}

    @staticmethod
    def _envoltura(nodos: list[dict], hay_mas: bool, cursor: int = 0) -> dict:
        return {"data": {"node": {"comment_rendering_instance": {"comments": {
            "edges": [{"node": n} for n in nodos], "page_info": {"has_next_page": hay_mas, "end_cursor": str(cursor)}}}}}}

    def _lista(self, post: str, orden: str, cursor: int) -> dict:
        todos = self.publicaciones[post].comentarios
        if orden == "relevantes":
            elegidos = [c for c in todos if c.relevante][:2]
            return self._envoltura([self._nodo(c) for c in elegidos], False)
        trozo = todos[cursor:cursor + self.pagina_comentarios]
        fin = cursor + len(trozo)
        return self._envoltura([self._nodo(c) for c in trozo], fin < len(todos), fin)

    # ------------------------------------------------------------ páginas

    def _avisos(self) -> str:
        return {
            "captcha": '<div role="dialog" aria-modal="true" aria-label="Verificación de seguridad">'
                       '<iframe src="https://www.facebook.com/captcha/tfbimage/"></iframe></div>',
            "demasiado_rapido": '<div role="alert">Estás yendo demasiado rápido. Se ha bloqueado temporalmente el '
                                'uso de esta función.</div>',
            "suspendida": '<div role="dialog" aria-modal="true" aria-label="Cuenta"><span>Hemos suspendido tu '
                          'cuenta</span></div>',
            "ventana": '<div role="dialog" aria-modal="true" aria-label="Novedades en Messenger"><p>¡Nuevo!</p>'
                       '<div role="button">Aceptar</div></div>',
        }.get(self.aviso or "", "")

    def _pagina(self, cuerpo: str, script: str = "", avisos: bool = True) -> str:
        return (f'<!doctype html><html lang="es"><head><meta charset="utf-8"><title>Facebook</title></head><body>'
                f'{_PULSADOS_JS}{self._avisos() if avisos else ""}{cuerpo}{script}</body></html>')

    def _gql_js(self) -> str:
        return """
async function gql(op, vars) {
  const r = await fetch('/api/graphql/', {method: 'POST', headers: {'content-type': 'application/x-www-form-urlencoded'},
    body: new URLSearchParams({fb_api_req_friendly_name: op, variables: JSON.stringify(vars)})});
  let t = await r.text(); if (t.startsWith('for (;;);')) t = t.slice(9);
  return JSON.parse(t);
}"""

    # --- Messenger

    def _fila(self, m: Msg, nombre: str, numero: str, i: int) -> str:
        """Como el real (calibración 11 dic): aria-roledescription=message, aria-label «At <hora>, You: <texto>» (o el
        nombre de la persona), data-message-id «<número de la persona>@msgr.<id>», el texto en div[dir=auto] y un
        span oculto «Enter, Message sent…»."""
        quien = "You" if m.propio else nombre.split()[0]
        nombre_h4 = "" if m.propio else f'<h4 dir="auto"><span>{escape(nombre.split()[0])}</span></h4>'
        aviso = f'<div role="note">{escape(m.aviso)}</div>' if m.aviso else ""
        return (f'<div aria-roledescription="message" data-message-id="{numero}@msgr.{7000 + i}" '
                f'aria-label="At 9:07 AM, {escape(quien)}: {escape(m.texto)}">{nombre_h4}'
                f'<span dir="auto"><div dir="auto">{escape(m.texto)}</div></span>'
                f'<span dir="auto">Enter, Message sent 9:07 AM by {escape(quien)}: {escape(m.texto)}</span>{aviso}</div>')

    def _vista(self, p: Persona) -> str:
        if not p.historial:
            return ""
        m = p.historial[-1]
        return ("Tú: " if m.propio else "") + m.texto[:40]

    def _lista_chats(self, solicitudes: bool) -> str:
        filas = "".join(
            f'<div role="row"><a href="{BASE}/messages/{f"e2ee/t/{p.hilo}" if p.hilo else f"t/{p.numero}"}/" '
            f'aria-label="{escape(p.nombre)}">'
            f'<span>{escape(p.nombre)}</span> <span>{escape(self._vista(p))}</span></a></div>'
            for p in self.personas.values() if p.solicitud == solicitudes and (p.historial or p.grupo))
        return f'<div role="navigation" aria-label="Chats"><div role="grid" aria-label="Lista de chats">{filas}</div></div>'

    def _bandeja(self, solicitudes: bool) -> str:
        return self._pagina(self._lista_chats(solicitudes) + '<div role="main"><p>Selecciona un chat</p></div>')

    def _chat(self, numero: str, viejo: bool = False, nuevo: bool = False, cifrado: bool = False) -> str:
        p = self.personas.get(numero)
        if p is None:
            p = Persona(numero, "Usuario de Facebook", modo="cerrados")
        if p.roto_tras_enviar and any(m.propio for m in p.historial):  # §41: el chat ya no carga
            return self._pagina('<div role="main"><p>Algo salió mal.</p></div>')
        # Como el real (calibración 11 dic): la cabecera va dentro de main (no hay role=banner en el chat) y enlaza
        # al perfil con una dirección relativa «/<número>/»; un grupo no enlaza a nadie.
        if p.grupo:
            cabecera = f'<span>{escape(p.nombre)}</span>'
        else:
            n = p.otra if p.modo == "chat_de_otra" else p.numero
            href = f"/{p.alias}/" if (p.cabecera_alias or p.cabecera == "alias") and p.alias else f"/{n}/"
            if p.cabecera == "people":
                href = f"/people/{p.nombre.replace(' ', '-')}/{n}/"
            cabecera = f'<a href="{href}" role="link">{escape(p.nombre)}</a>'
            if cifrado and (p.cabecera_cifrado_sin_enlace
                            or (p.sin_enlace_tras_enviar and any(m.propio for m in p.historial))):
                cabecera = f'<span>{escape(p.nombre)}</span>'
        if nuevo:  # «New message»: el nombre en «To:», sin enlace a su perfil
            visto = escape(p.nombre_en_nuevo or p.nombre)
            cabecera = (f'<span>To:</span><span aria-label="Selected values" role="list"><div role="listitem">'
                        f'<span><div aria-hidden="true"><span dir="auto">{visto}</span></div>'
                        f'<div aria-label="Remove {visto}" role="button"></div></span></div></span>')
        filas = "" if nuevo else "".join(self._fila(m, p.nombre, p.numero, i) for i, m in enumerate(p.historial))
        if viejo:
            oculto = ' style="display:none" id="continuar"' if p.continue_tarde_ms else ""
            destino = f"{BASE}/messages/new/?para={p.numero}" if p.nuevo_mensaje else f"{BASE}/messages/e2ee/t/{p.hilo}/"
            p.continues += 1
            if (p.continue_una_vez and p.continues > 1) or p.nuevo_hecho or p.continue_muerto:
                destino = f"{BASE}/messages/t/{p.numero}/"
            boton = (f'<div aria-label="Continue" role="button" tabindex="0" onclick="location.href=\'{destino}\'">'
                     f'<span dir="auto"><span>Continue</span></span></div>')
            if p.continue_doble:  # §41: dos «Continue»; el primero, oculto
                boton = f'<div style="display:none">{boton}</div>{boton}'
            abajo = (f'<div><span dir="auto">These messages were sent before this chat was secured with end-to-end '
                     f'encryption. You can\'t reply, react or forward.</span><div{oculto}>{boton}</div></div>')
            if p.continue_tarde_ms:
                abajo += (f"<script>setTimeout(() => {{ document.getElementById('continuar').style.display = ''; }}, "
                          f"{p.continue_tarde_ms});</script>")
        elif p.modo == "cerrados":
            abajo = "<div><span>No puedes enviar mensajes a esta cuenta.</span></div>"
        elif p.solicitud:
            abajo = ('<div id="sol"><p>Si respondes, podrá ver tu información.</p>'
                     '<div role="button" id="bloquear">Bloquear</div><div role="button" id="eliminar">Eliminar</div>'
                     '<div role="button" id="aceptar">Aceptar</div></div>')
        else:
            abajo = (f'<div role="region" aria-label="Thread composer"><div role="textbox" contenteditable="true" style="min-height:20px" '
                     f'aria-label="Write to {escape(p.nombre)}"></div></div>')
        pin = ('<div role="dialog" aria-modal="true" aria-label="Introduce tu PIN para restaurar tus chats">'
               '<input type="password"><div role="button" tabindex="0" '
               'onclick="this.closest(\'[role=dialog]\').remove()">Ahora no</div></div>'
               '<script>window.__teclas = []; document.addEventListener("keydown", e => __teclas.push(e.key), true);'
               '</script>' if p.modo == "pin" else "")
        lento = ""
        if p.lento_ms and filas:
            lento = (f"setTimeout(() => {{ document.querySelector('[role=main] [role=log]').innerHTML = "
                     f"{json.dumps(filas)}; }}, {p.lento_ms});")
            filas = ""
        if p.cargando_ms and not nuevo:  # como el real mientras carga: sin enlace en la cabecera y «Loading...»
            lento += (f"setTimeout(() => {{ document.getElementById('cabecera').innerHTML = {json.dumps(cabecera)}; "
                      f"document.querySelector('[role=main] [role=log]').innerHTML = {json.dumps(filas)}; }}, "
                      f"{p.cargando_ms});")
            cabecera = f"<span>{escape(p.nombre)}</span>"
            filas = ('<div role="none"><div>Loading...</div><div aria-hidden="true" '
                     'data-visualcompletion="loading-state" tabindex="-1"><img alt="" height="24" width="24"></div></div>')
        etiqueta_main = ' aria-label="New message"' if nuevo else ""
        cuerpo = (self._lista_chats(False) +
                  f'<div role="main"{etiqueta_main}><div role="region"><div id="cabecera">{cabecera}</div>'
                  f'<div role="log" style="min-height:40px" aria-label="Messages in conversation with {escape(p.nombre)}">{filas}</div>{abajo}'
                  f'</div></div>{pin}')
        script = """<script>%(gql)s
const NUMERO = %(numero)s;
%(lento)s
function activarEditor() {
  const ed = document.querySelector('[role=main] [role=textbox]');
  if (!ed) return;
  ed.addEventListener('keydown', async (e) => {
    if (e.key !== 'Enter' || e.shiftKey) return;
    e.preventDefault();
    const texto = ed.innerText;
    ed.innerHTML = '';
    const r = await gql('EnviarMensaje', {numero: NUMERO, texto});
    if (!r.data.mensaje.eco) return;
    const fila = document.createElement('div'); fila.setAttribute('aria-roledescription', 'message');
    fila.setAttribute('data-message-id', NUMERO + '@msgr.' + Date.now());
    fila.setAttribute('aria-label', 'At 9:08 AM, You: ' + texto);
    fila.innerHTML = '<span dir="auto"><div dir="auto"></div></span>';
    fila.querySelector('div[dir=auto]').textContent = texto;
    if (r.data.mensaje.aviso) { const n = document.createElement('div'); n.setAttribute('role', 'note');
      n.textContent = r.data.mensaje.aviso; fila.appendChild(n); }
    document.querySelector('[role=main] [role=log]').appendChild(fila);
    if (r.data.mensaje.ir) setTimeout(() => location.replace(r.data.mensaje.ir), 800);  // «New message» → cifrado
  });
}
activarEditor();
const sol = document.getElementById('sol');
if (sol) {
  document.getElementById('bloquear').onclick = () => gql('MalSolicitud', {que: 'bloquear'});
  document.getElementById('eliminar').onclick = () => gql('MalSolicitud', {que: 'eliminar'});
  document.getElementById('aceptar').onclick = async () => {
    await gql('AceptarSolicitud', {numero: NUMERO});
    sol.outerHTML = '<div role="textbox" contenteditable="true" style="min-height:20px" aria-label="Write"></div>';
    activarEditor();
  };
}
</script>""" % {"gql": self._gql_js(), "numero": json.dumps(numero), "lento": lento}  # noqa: UP031
        return self._pagina(cuerpo, script)

    # --- perfiles, biografía, notificaciones

    def _perfil(self, p: Persona | None) -> str:
        if p is None:
            return self._pagina('<div role="main"><h2>Este contenido no está disponible en este momento</h2></div>')
        datos = json.dumps({"props": {"userID": p.numero, "viewerID": self.cuenta}})
        # §41: el botón «Message» del perfil lleva a su chat cifrado (o a «New message» si aún no lo hay).
        if p.hilo and (p.nuevo_hecho or not p.nuevo_mensaje):
            destino = f"{BASE}/messages/e2ee/t/{p.hilo}/"
        elif p.nuevo_mensaje:
            destino = f"{BASE}/messages/new/?para={p.numero}"
        else:
            destino = f"{BASE}/messages/t/{p.numero}/"
        boton = (f'<div role="button" aria-label="Message" tabindex="0" onclick="location.href=\'{destino}\'">'
                 '<span>Message</span></div>')
        if p.perfil_ventanita:  # §43: abre la ventanita de chat de abajo, sin cambiar de dirección
            # Plan 2.0 (tarea 5): en la ventanita también se escribe; Intro manda el mensaje.
            boton = ('<div role="button" aria-label="Message" tabindex="0" onclick="abrirVentanita()">'
                     '<span>Message</span></div>'
                     '<script>function abrirVentanita() { document.body.insertAdjacentHTML("beforeend", '
                     '"<div role=dialog aria-label=Chat><div role=textbox contenteditable=true></div></div>");'
                     ' const ed = document.querySelector("[role=dialog][aria-label=Chat] [role=textbox]");'
                     ' ed.addEventListener("keydown", async (e) => { if (e.key !== "Enter" || e.shiftKey) return;'
                     ' e.preventDefault(); const texto = ed.innerText; ed.innerHTML = "";'
                     ' await fetch("/api/graphql/", {method: "POST", headers: {"content-type":'
                     ' "application/x-www-form-urlencoded"}, body: new URLSearchParams({fb_api_req_friendly_name:'
                     f' "EnviarMensaje", variables: JSON.stringify({{numero: {json.dumps(p.numero)}, texto}})}})}}); }}); }}'
                     '</script>')
        return self._pagina(f'<script type="application/json">{datos}</script><div role="main"><h1>'
                            f'{escape(p.nombre)}</h1><a href="{BASE}/messages/t/{p.numero}">Enviar mensaje</a>{boton}'
                            + ('<div role="textbox" contenteditable="true" aria-label="Escribe un comentario"></div>'
                               if p.perfil_caja_comentario else '')
                            + '</div>')

    def _biografia(self, reels: bool) -> str:
        pubs = [p for p in self.publicaciones.values() if p.reel == reels]
        enlaces = "".join(
            f'<div role="article" aria-label="Publicación"><a href="{BASE}/reel/{p.id}">Reel</a></div>' if reels else
            f'<div role="article" aria-label="Publicación"><a href="{BASE}/{self.cuenta}/posts/{p.id}">hace 1 h</a></div>'
            for p in pubs)
        # Como el real (calibración 11 dic): el panel de Notificaciones va en TODAS las páginas, con enlaces a reels
        # (también de OTRAS cuentas: «X subió un video»). No son publicaciones de la biografía.
        panel = (f'<div role="banner"><div role="dialog" aria-label="Notifications"><a href="{BASE}/reel/777000/'
                 '?s=notification_watch_follower_video&notif_id=3">Otra cuenta subió un video</a></div></div>')
        if not self.bio_por_bajada:
            return self._pagina(f'{panel}<div role="main"><h1>{escape(self.nombre_cuenta)}</h1><div role="feed">'
                                f'{enlaces}</div></div>')
        # Como el real: la biografía carga `bio_por_bajada` publicaciones al abrirla y otras tantas en cada bajada.
        trozos = json.dumps(re.findall(r'<div role="article".*?</div>', enlaces)).replace("</", "<\\/")
        script = (f'<script>const T = {trozos}, N = {self.bio_por_bajada}; let i = 0; const feed = '
                  "document.querySelector('[role=feed]'); const mas = () => { T.slice(i, i + N).forEach(h => "
                  "feed.insertAdjacentHTML('beforeend', h)); i += N; }; mas(); "
                  "window.addEventListener('wheel', mas);</script>")
        return self._pagina(f'{panel}<div role="main"><h1>{escape(self.nombre_cuenta)}</h1><div role="feed"></div>'
                            '</div>', script)

    def _notificaciones(self) -> str:
        items = []
        for p in self.publicaciones.values():
            for c in p.comentarios[:1]:
                destino = f"reel/{p.id}/?" if p.reel else f"{self.cuenta}/posts/{p.id}?comment_id={c.cid}&"
                items.append(f'<div role="listitem"><a href="{BASE}/{destino}notif_id=1&notif_t=feedback_comment">'
                             f'{escape(c.nombre)} y 3 personas más comentaron tu publicación.</a></div>')
        items.append(f'<div role="listitem"><a href="{BASE}/{self.cuenta}/posts/1?notif_id=2&notif_t=like">'
                     'A Ana le gusta tu publicación: «Comenta VENTAS y te mando la info».</a></div>')
        # Como el real (calibración 11 dic): sin role="main"; cada aviso es un enlace con notif_id.
        return self._pagina(f'<div role="list">{"".join(items)}</div>')

    # --- publicación y comentarios

    def _publicacion(self, post: str, foco: str | None) -> str:
        pub = self.publicaciones.get(post)
        if pub is None or pub.borrada:
            return self._pagina('<div role="main"><h2>Este contenido no está disponible en este momento</h2></div>')
        c = self._comentario(post, foco) if foco else None
        if foco and c is None:
            return self._pagina('<div role="main"><div role="article" aria-label="Publicación"><div dir="auto">'
                                f'Publicación {post}</div></div><p>Este comentario se eliminó.</p></div>')
        cerrada = '<p>Los comentarios están desactivados.</p>' if pub.cerrada else ""
        otro = next((self._nodo(x) for x in pub.comentarios if x.cid != foco), None) \
            if pub.nuevo_arriba_ms is not None else None
        panel = pub.panel_cerrado
        cuerpo = (f'<div role="main"><div role="article" aria-label="Publicación de {escape(self.nombre_cuenta)}">'
                  f'<div dir="auto">Publicación {post}</div></div>{cerrada}'
                  + ('<video id="video" autoplay muted playsinline></video>' if pub.reel else '')
                  # Como el real (calibración del 11 dic): «Comment, N comments», y el botón del SIGUIENTE reel ya
                  # cargado más abajo, fuera de la vista (pulsarlo no abre los comentarios de este).
                  + (f'<div role="button" id="abrir" aria-expanded="false" aria-label="Comment, '
                     f'{len(pub.comentarios)} comments" tabindex="0"><span>💬</span></div>'
                     '<div id="zona" style="display:none">' if panel else '')
                  + ('' if foco or (self.inicial_en_html and not self.inicial_relevantes) else
                     '<div role="button" id="filtro" tabindex="0">Más relevantes</div>')
                  + '<div id="lista"></div><div role="button" id="mas" tabindex="0" style="display:none">'
                  'Ver más comentarios</div>' + ('</div>' if panel else '') + '</div>'
                  + ('<div style="position:absolute;top:3000px"><div role="button" id="otro" aria-expanded="false" '
                     'aria-label="Comment, 16 comments" tabindex="0"><span>💬</span></div></div>' if panel else ''))
        script = """<script>%(gql)s
const POST = %(post)s, CERRADA = %(cerrada)s, FOCO = %(foco)s, PASA_A = %(pasa_a)s, PASA_MS = %(pasa_ms)s,
      VIDEO_IGNORA_PAUSA = %(video_ignora_pausa)s;
const RESPONDER_TARDE_MS = %(responder_tarde_ms)s, NUEVO_ARRIBA_MS = %(nuevo_arriba_ms)s, NUEVO_NODO = %(nuevo_nodo)s,
      PADRE_FALSO = %(padre_falso)s, RARA = %(rara)s;
const lista = document.getElementById('lista'), mas = document.getElementById('mas');
let orden = 'relevantes', cursor = 0;
function articulo(n, padre) {
  const a = document.createElement('div'); a.setAttribute('role', 'article');
  const nombre = n.author ? n.author.name : 'Usuario de Facebook';
  a.setAttribute('aria-label', (padre ? 'Respuesta de ' : 'Comentario de ') + nombre);
  const perma = 'https://www.facebook.com/' + POST + '?comment_id=' + (padre || n.legacy_fbid) +
                (padre ? '&reply_comment_id=' + n.legacy_fbid : '');
  a.innerHTML = '<a class="autor"></a> <div dir="auto"></div> <a class="perma">hace 5 min</a>';
  const autor = a.querySelector('.autor'); autor.textContent = nombre;
  if (n.author) autor.href = n.author.url;
  a.querySelector('[dir=auto]').textContent = n.body.text;
  a.querySelector('.perma').href = perma;
  if (!padre) {
    if (!CERRADA) {
      const r = document.createElement('div'); r.setAttribute('role', 'button'); r.textContent = 'Responder';
      r.onclick = () => { gql('ClicResponder', {}); if (RARA !== 'sin_caja') responder(a, n, nombre); };
      a.appendChild(r);
      if (RARA === 'sin_caja') r.onmousedown = e => e.preventDefault();  // el foco se queda donde estaba
      if (RESPONDER_TARDE_MS) { r.style.display = 'none'; setTimeout(() => { r.style.display = ''; }, RESPONDER_TARDE_MS); }
    }
    const resp = document.createElement('div'); resp.className = 'respuestas';
    let v = null;
    if (n.reply_count) {
      v = document.createElement('div'); v.setAttribute('role', 'button');
      v.textContent = n.reply_count === 1 ? 'Ver 1 respuesta' : 'Ver ' + n.reply_count + ' respuestas';
      v.onclick = async () => { const d = await gql('RespuestasLista', {post: POST, cid: n.legacy_fbid});
        d.data.node.comment_rendering_instance.comments.edges.forEach(e => resp.appendChild(articulo(e.node, n.legacy_fbid)));
        v.remove(); };
      if (RARA !== 'respuestas_fuera') a.appendChild(v);
    }
    const caja = document.createElement('div'); caja.className = 'caja';
    a._resp = resp; a._caja = caja;
    if (RARA === 'caja_fuera') {  // Facebook real (14 dic): la caja de respuesta va DEBAJO del artículo, fuera de él
      const fuera = document.createElement('div'); fuera.appendChild(a);
      if (v) { a.appendChild(v); }
      fuera.appendChild(resp); fuera.appendChild(caja);
      return fuera;
    }
    if (RARA === 'respuestas_fuera') {  // el botón y las respuestas, hermanos del artículo (no dentro)
      a.appendChild(caja);
      const fuera = document.createElement('div'); fuera.appendChild(a);
      if (v) fuera.appendChild(v);
      fuera.appendChild(resp);
      return fuera;
    }
    a.appendChild(resp); a.appendChild(caja);
  }
  if (RARA === 'sin_articulo') a.removeAttribute('role');
  return a;
}
let FIJA = null;  // caja fija de abajo del reel («Write a comment…»), como el real (CONTRATOS §40)
function responder(a, n, nombre) {
  if (FIJA) {  // «Reply» no abre caja nueva: reutiliza la fija de abajo (fuera del artículo)
    FIJA._a = a; FIJA._n = n;
    if (['caja_fija', 'caja_doble', 'caja_fija_estricta'].includes(RARA)) FIJA.setAttribute('aria-label', 'Replying to ' + nombre);
    if (RARA !== 'caja_fija_foco') FIJA.innerHTML = '<span>' + nombre + '</span>&nbsp;';
    FIJA.focus();
    if (RARA !== 'caja_doble') return;
  }
  let caja = a._caja || a.querySelector('.caja');
  if (RARA === 'caja_abajo' || RARA === 'caja_doble') {  // caja NUEVA, pero abajo del todo (fuera de la lista)
    caja = document.createElement('div'); document.body.appendChild(caja);
  }
  caja.innerHTML = '<div role="textbox" contenteditable="true"></div>';
  const ed = caja.firstChild;
  ed.setAttribute('aria-label', (RARA === 'caja_abajo' || RARA === 'caja_doble' ? 'Reply to ' : 'Responder a ') + nombre);
  ed.innerHTML = '<span>' + nombre + '</span>&nbsp;';
  ed.focus();
  ed.addEventListener('keydown', async (e) => {
    if (e.key !== 'Enter' || e.shiftKey) return;
    e.preventDefault();
    const texto = ed.innerText;
    let d;
    const suelta = RARA === 'respuesta_suelta';  // Facebook la publica como comentario de primer nivel
    try { d = await gql('CrearComentario', {post: POST, padre: suelta ? null : n.legacy_fbid, texto}); }
    catch (err) { return; }
    if (d.errors) {
      const al = document.createElement('div'); al.setAttribute('role', 'alert');
      al.textContent = 'Parece que es spam. No se pudo publicar tu comentario.'; document.body.appendChild(al); return;
    }
    caja.innerHTML = '';
    if (suelta) { lista.appendChild(articulo(d.data.comment_create.comment, null)); return; }
    a._resp.appendChild(articulo(d.data.comment_create.comment, PADRE_FALSO || n.legacy_fbid));
  });
}
async function cargar(reiniciar) {
  if (reiniciar) { lista.innerHTML = ''; cursor = 0; }
  const d = await gql(OP_LISTA, {post: LISTA_POST, orden, cursor});
  const c = d.data.node.comment_rendering_instance.comments;
  c.edges.forEach(e => lista.appendChild(articulo(e.node, null)));
  cursor = Number(c.page_info.end_cursor || 0);
  mas.style.display = c.page_info.has_next_page ? '' : 'none';
}
let LISTA_POST = POST;
mas.onclick = () => cargar(false);
function pasar() {  // el visor pasa solo al reel siguiente (acaba el vídeo): otra dirección y SUS comentarios
  history.pushState({}, '', '/reel/' + PASA_A); LISTA_POST = PASA_A; cursor = 0; cargar(false);
}
// El <video> del reel: sin fuente, así que su estado «reproduciendo» se simula (el nativo siempre está en pausa).
const VIDEO = document.getElementById('video');
if (VIDEO) { VIDEO._pausa = false; VIDEO.pause = () => { if (!VIDEO_IGNORA_PAUSA) VIDEO._pausa = true; };
             VIDEO.play = () => { VIDEO._pausa = false; return Promise.resolve(); }; }
function fin_video() {  // evento «ended» simulado: solo si el vídeo sigue sonando y no está en bucle
  if (VIDEO_IGNORA_PAUSA || (VIDEO && !VIDEO._pausa && !VIDEO.loop)) pasar();
}
const filtro = document.getElementById('filtro');
if (filtro) filtro.onclick = () => {
  const m = document.createElement('div'); m.setAttribute('role', 'menu');
  // Como el real: cada opción lleva su explicación debajo. «Todos los comentarios» va antes que «Más recientes».
  m.innerHTML = '<div role="menuitem" id="op-relevantes">Más relevantes</div>' +
                (SIN_TODOS ? '' : '<div role="menuitem" id="op-todos">Todos los comentarios<span> Mostrar todos ' +
                'los comentarios, incluido el posible spam. Los más relevantes aparecerán primero.</span></div>') +
                (SIN_RECIENTES ? '' : '<div role="menuitem" id="op-recientes">Más recientes<span> Mostrar todos ' +
                'los comentarios, con los más recientes primero.</span></div>');
  const op = (id, valor, texto) => { const o = m.querySelector('#' + id);
    if (o) o.onclick = () => { orden = valor; filtro.textContent = texto; m.remove(); cargar(true); }; };
  op('op-todos', 'todos', 'Todos los comentarios'); op('op-recientes', 'recientes', 'Más recientes');
  document.body.appendChild(m);
};
const OP_LISTA = %(op_lista)s, INICIAL = %(inicial)s, SIN_RECIENTES = %(sin_recientes)s, SIN_TODOS = %(sin_todos)s;
function iniciar() {
if (PASA_A) setTimeout(fin_video, PASA_MS);
if (RARA === 'sin_articulo') { lista.setAttribute('role', 'article'); lista.setAttribute('aria-label', 'Comentarios'); }
if (['caja_fija', 'caja_fija_mencion', 'caja_fija_foco', 'caja_doble', 'caja_fija_estricta'].includes(RARA)) {
  // Reel real (15 dic): una sola caja fija abajo, «Write a comment…». Tras «Reply», la misma caja responde a ESE
  // comentario (y, según la variante, cambia su aria-label y/o lleva la mención). Sin «Reply», primer nivel.
  FIJA = document.createElement('div'); FIJA.setAttribute('role', 'textbox'); FIJA.setAttribute('contenteditable', 'true');
  FIJA.setAttribute('aria-label', 'Write a comment…'); lista.after(FIJA);
  FIJA.addEventListener('keydown', async (e) => {
    if (e.key !== 'Enter' || e.shiftKey) return;
    e.preventDefault(); const texto = FIJA.innerText, a = FIJA._a;
    // caja_fija_estricta: como puede hacer el real, borrar la mención quita el modo respuesta (sale suelta, §40.7)
    const n = (RARA === 'caja_fija_estricta' && !FIJA.querySelector('span')) ? null : FIJA._n;
    FIJA._a = FIJA._n = null; FIJA.innerHTML = ''; FIJA.setAttribute('aria-label', 'Write a comment…');
    const d = await gql('CrearComentario', {post: POST, padre: n ? n.legacy_fbid : null, texto});
    if (d.errors) return;
    if (n) a._resp.appendChild(articulo(d.data.comment_create.comment, PADRE_FALSO || n.legacy_fbid));
    else lista.appendChild(articulo(d.data.comment_create.comment, null)); });
}
if (RARA === 'sin_caja' || RARA === 'caja_fuera') {  // «Escribe un comentario…» de la publicación: primer nivel
  const ed = document.createElement('div'); ed.setAttribute('role', 'textbox'); ed.setAttribute('contenteditable', 'true');
  ed.setAttribute('aria-label', 'Escribe un comentario…'); lista.after(ed); ed.focus();
  // Plan 2.0 (D7): «@Nom» abre el desplegable de mención con quien comentó; al elegirla queda «@Nombre» marcado.
  ed.addEventListener('input', () => {
    const m = /@([^@\s][^@]*)$/.exec(ed.innerText.replace(/\u00a0/g, ' ')); const viejo = document.getElementById('menciones');
    if (viejo) viejo.remove();
    if (!m || ed.querySelector('[data-mencion]')) return;
    const nombres = Array.from(lista.querySelectorAll('.autor')).map(x => x.textContent)
      .filter(t => t.toLowerCase().startsWith(m[1].trim().toLowerCase()));
    if (!nombres.length) return;
    const lb = document.createElement('ul'); lb.id = 'menciones'; lb.setAttribute('role', 'listbox');
    nombres.slice(0, 5).forEach(t => { const o = document.createElement('li'); o.setAttribute('role', 'option');
      o.textContent = t; o.onmousedown = ev => ev.preventDefault();
      o.onclick = () => { ed.innerHTML = '<span data-mencion="1">@' + t + '</span>&nbsp;'; lb.remove(); ed.focus();
        const r = document.createRange(); r.selectNodeContents(ed); r.collapse(false);
        const sl = window.getSelection(); sl.removeAllRanges(); sl.addRange(r); };
      lb.appendChild(o); });
    ed.after(lb); });
  ed.addEventListener('keydown', async (e) => {
    if (e.key !== 'Enter' || e.shiftKey) return;
    e.preventDefault(); const texto = ed.innerText.replace(/\u00a0/g, ' '); ed.innerHTML = '';
    const d = await gql('CrearComentario', {post: POST, padre: null, texto});
    lista.appendChild(articulo(d.data.comment_create.comment, null)); });
}
if (FOCO) {
  lista.appendChild(articulo(FOCO, null));
  if (NUEVO_NODO) setTimeout(() => lista.prepend(articulo(NUEVO_NODO, null)), NUEVO_ARRIBA_MS);  // llega uno arriba
}
else if (INICIAL) {
  const c = INICIAL.data.node.comment_rendering_instance.comments;
  c.edges.forEach(e => lista.appendChild(articulo(e.node, null)));
  cursor = Number(c.page_info.end_cursor || 0);
  if (!%(inicial_relevantes)s) orden = 'todos';
  mas.style.display = c.page_info.has_next_page ? '' : 'none';
} else cargar(true);
}
const ABRIR = document.getElementById('abrir');
const CARGA_FOCO_MS = %(carga_foco_ms)s, IGNORA_PRIMER_CLIC = %(ignora_primer_clic)s;
if (ABRIR && (CARGA_FOCO_MS !== null || IGNORA_PRIMER_CLIC)) {
  // Como el real (capturas del 13 dic): «Comment» abre y cierra el panel y lo dice en aria-expanded.
  const zona = document.getElementById('zona'); let iniciado = false, ignorado = !IGNORA_PRIMER_CLIC;
  const poner = abierto => { zona.style.display = abierto ? '' : 'none';
    ABRIR.setAttribute('aria-expanded', abierto ? 'true' : 'false');
    if (abierto && !iniciado) { iniciado = true; setTimeout(iniciar, CARGA_FOCO_MS || 0); } };
  if (FOCO && CARGA_FOCO_MS !== null) poner(true);  // con ?comment_id= se abre solo
  ABRIR.onclick = () => { if (!ignorado) { ignorado = true; return; } poner(zona.style.display === 'none'); };
} else if (ABRIR) ABRIR.onclick = () => { document.getElementById('zona').style.display = ''; ABRIR.remove(); iniciar(); };
else iniciar();
</script>""" % {"gql": self._gql_js(), "post": json.dumps(post), "cerrada": json.dumps(pub.cerrada),  # noqa: UP031
                "pasa_a": json.dumps(pub.pasa_a), "pasa_ms": json.dumps(pub.pasa_ms),
                "video_ignora_pausa": json.dumps(pub.video_ignora_pausa),
                "foco": json.dumps(self._nodo(c) if c else None),
                "carga_foco_ms": json.dumps(pub.carga_foco_ms),
                "ignora_primer_clic": json.dumps(pub.ignora_primer_clic), "op_lista": json.dumps(self.op_lista),
                "responder_tarde_ms": json.dumps(pub.responder_tarde_ms),
                "nuevo_arriba_ms": json.dumps(pub.nuevo_arriba_ms), "nuevo_nodo": json.dumps(otro),
                "padre_falso": json.dumps(pub.padre_falso), "rara": json.dumps(pub.rara),
                "sin_recientes": json.dumps(self.sin_recientes), "sin_todos": json.dumps(self.sin_todos),
                "inicial_relevantes": json.dumps(self.inicial_relevantes),
                "inicial": "null" if foco or not self.inicial_en_html else "JSON.parse(document.getElementById("
                "'datos-iniciales').textContent)"}
        if pub.reel:  # como el real (calibración 11 dic): el dueño del reel y, después, el del siguiente ya cargado
            duenos = {"a": {"owner": {"__typename": "User", "id": pub.dueno or self.cuenta}},
                      "b": {"owner": {"__typename": "User", "id": "61500000000000"}}}
            script = f'<script type="application/json" data-sjs>{json.dumps(duenos)}</script>' + script
        if self.inicial_en_html and not foco:
            orden = "relevantes" if self.inicial_relevantes else "todos"
            datos = json.dumps(self._lista(post, orden, 0)).replace("</", "<\\/")
            script = f'<script type="application/json" id="datos-iniciales" data-sjs>{datos}</script>' + script
        return self._pagina(cuerpo, script)
