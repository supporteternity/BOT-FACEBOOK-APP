"""`AgenteFalso`: un agente del perfil en el mismo proceso que habla con la API de verdad (`TestClient`) y contesta
según un guion (DISENO-PERFIL.md §7.1). Sirve para probar el VPS sin navegador: entregas, vencimientos, resultados
tardíos, cortes. No sale a internet.

Lleva dentro un Facebook falso en memoria:
- `chats[numero]`: lista de mensajes `{"propio", "texto", "firma"}` (lo que el perfil y la persona se escribieron);
- `respuestas[comentario]`: textos de nuestras respuestas públicas a ese comentario;
- `posts[post]`: comentarios en el formato del agente; `publicaciones`: lo que sale en la biografía;
- `cerrados`: personas que no aceptan mensajes.

Guion (`cortar`, `parar_en`): en el trabajo n.º k de un tipo, cortar la red DESPUÉS de hacerlo en Facebook (el
resultado no llega) o devolver una parada sin hacer nada. A propósito, el agente falso NO mira si ya mandó el DM
(`ya_estaba`): así un DM repetido por el VPS se vería como dos mensajes en el chat.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

CUENTA = "100200300"
TOKEN_FALSO = "x" * 43


class Reloj:
    def __init__(self, inicio: datetime):
        self.t = inicio

    def __call__(self) -> datetime:
        return self.t

    def avanzar(self, segundos: float) -> None:
        self.t += timedelta(seconds=segundos)


class AgenteFalso:
    def __init__(self, cliente, reloj: Reloj, token: str | None = None, version: str = "0.1.0"):
        self.cliente = cliente
        self.reloj = reloj
        self.token = token
        self.version = version
        self.cuenta = CUENTA
        self.sesion = True
        self.internet = True
        self.conectado = True  # False: ni latidos ni trabajos (computadora apagada)
        self.ventana_sesion = False  # True: la ventana de inicio de sesión está abierta (latido)
        self.no_disponibles: set[str] = set()  # publicaciones que el agente ya no puede abrir
        self.errores: dict[str, dict] = {}  # tipo → resultado de error que devuelve siempre (sin hacer nada)
        self.chats: dict[str, list[dict]] = {}
        self.respuestas: dict[str, list[str]] = {}
        self.posts: dict[str, list[dict]] = {}
        self.publicaciones: list[dict] = []
        self.notificaciones: list[dict] = []  # avisos «comentó tu publicación» (CONTRATOS §30)
        self.cerrados: set[str] = set()
        # CONTRATOS §44.5 b: comentarios que la lectura devuelve pero que NO están en su publicación al abrirlos (los
        # de otro reel que se colaron en la lectura). `viejo`: agente que aún no devuelve `existe` en `ya_respondido`.
        self.ajenos: set[str] = set()
        self.viejo = False
        self.empezados: set[int] = set()  # el diario: un id ya visto → ya_empezado
        self.hechos: list[tuple[int, str, dict]] = []  # (id, tipo, resultado) de lo que devolvió
        self.perdidos: list[tuple[int, str]] = []  # trabajos hechos cuyo resultado no llegó
        self._cortes: dict[str, set[int]] = {}
        self._paradas: dict[str, dict[int, tuple[str, bool]]] = {}
        self._vistos_por_tipo: dict[str, int] = {}
        self.ultimo_latido: datetime | None = None
        self.duracion = 5.0  # segundos que tarda un trabajo

    # ------------------------------------------------------------ guion

    def cortar(self, tipo: str, *veces: int) -> AgenteFalso:
        """En el trabajo n.º `vez` (1, 2…) de ese tipo, se hace en Facebook y el resultado no llega al VPS."""
        self._cortes.setdefault(tipo, set()).update(veces)
        return self

    def parar_en(self, tipo: str, vez: int, clase: str, sin_enviar: bool = True) -> AgenteFalso:
        self._paradas.setdefault(tipo, {})[vez] = (clase, sin_enviar)
        return self

    # ------------------------------------------------------------ red

    def _cabeceras(self) -> dict:
        h = {"X-Perfil-Protocolo": "1", "X-Perfil-Version": self.version}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        return h

    def alta(self, codigo: str) -> int:
        r = self.cliente.post("/api/perfil/alta", json={"codigo": codigo, "protocolo": 1, "version": self.version,
                                                         "sistema": "darwin"})
        if r.status_code == 200:
            self.token = r.json()["token"]
        return r.status_code

    def latido(self) -> dict | None:
        if not self.conectado:
            return None
        r = self.cliente.post("/api/perfil/latido", headers=self._cabeceras(),
                              json={"protocolo": 1, "version": self.version, "sistema": "Darwin 25", "cuenta":
                                    self.cuenta if self.sesion else None, "internet": self.internet,
                                    "ventana_sesion": self.ventana_sesion,
                                    "trabajo_en_curso": None, "disco_libre_gb": 100.5})
        self.ultimo_latido = self.reloj()
        return r.json() if r.status_code == 200 else None

    def latir_si_toca(self) -> None:
        if self.ultimo_latido is None or (self.reloj() - self.ultimo_latido).total_seconds() >= 60:
            self.latido()

    def pedir(self):
        r = self.cliente.get("/api/perfil/trabajo", params={"espera": 0}, headers=self._cabeceras())
        return r.json() if r.status_code == 200 else None

    def devolver(self, tid: int, resultado: dict) -> int:
        return self.cliente.post(f"/api/perfil/trabajo/{tid}", headers=self._cabeceras(),
                                 json={"protocolo": 1, "version": self.version, "resultado": resultado}).status_code

    # ------------------------------------------------------------ un trabajo

    def paso(self) -> bool:
        """Pide un trabajo y lo hace. True si había uno."""
        if not self.conectado:
            return False
        self.latir_si_toca()
        t = self.pedir()
        if t is None:
            return False
        tid, tipo, datos = t["id"], t["tipo"], t["datos"]
        if tid in self.empezados:
            self.devolver(tid, {"error": "ya_empezado"})
            return True
        if t["quedan_s"] < 20:
            self.devolver(tid, {"error": "no_empezado"})
            return True
        if tipo in self.errores:
            self.devolver(tid, dict(self.errores[tipo]))
            return True
        self.empezados.add(tid)
        vez = self._vistos_por_tipo[tipo] = self._vistos_por_tipo.get(tipo, 0) + 1
        parada = self._paradas.get(tipo, {}).get(vez)
        if parada:
            resultado = {"error": "parada", "clase": parada[0], "sin_enviar": parada[1], "detalle": "guion"}
        else:
            resultado = getattr(self, "_" + tipo)(datos)
        self.reloj.avanzar(self.duracion)
        if vez in self._cortes.get(tipo, set()):
            self.perdidos.append((tid, tipo))
            return True  # hecho en Facebook; el resultado se pierde por el camino
        self.hechos.append((tid, tipo, resultado))
        self.devolver(tid, resultado)
        return True

    # ------------------------------------------------------------ Facebook falso

    def _escribir(self, numero: str, texto: str, propio: bool = True) -> str:
        chat = self.chats.setdefault(numero, [])
        firma = f"f{numero}x{len(chat)}"
        chat.append({"propio": propio, "texto": texto, "firma": firma})
        return firma

    def escribe_la_persona(self, numero: str, texto: str) -> None:
        self._escribir(numero, texto, propio=False)

    def mensajes_con(self, numero: str, marca: str) -> int:
        return sum(1 for m in self.chats.get(numero, []) if m["propio"] and marca in m["texto"])

    def _enviar_dm(self, d: dict) -> dict:
        numero = d.get("numero")
        if not d.get("marca") or not numero:
            return {"error": "antes_de_enviar"}
        if numero in self.cerrados:
            return {"error": "cerrado"}
        firma = self._escribir(numero, d["texto"])
        return {"ok": True, "recipient_id": f"perfil:{numero}", "message_id": firma, "ya_estaba": False}

    def _enviar_mensaje(self, d: dict) -> dict:
        numero = d["numero"]
        if numero in self.cerrados:
            return {"error": "cerrado"}
        return {"ok": True, "recipient_id": f"perfil:{numero}", "message_id": self._escribir(numero, d["texto"])}

    def _dm_ya_enviado(self, d: dict) -> dict:
        if not d.get("marca"):
            return {"ok": True, "enviado": None}
        return {"ok": True, "enviado": self.mensajes_con(d["numero"], d["marca"]) > 0}

    def _esta(self, d: dict) -> bool:
        cid = d["comentario_id"]
        return cid not in self.ajenos and any(c["id"] == cid for c in self.posts.get(d["post_id"], []))

    def _responder(self, d: dict) -> dict:
        cid = d["comentario_id"]
        if not self._esta(d):
            return {"error": "no_disponible"}
        self.respuestas.setdefault(cid, []).append(d["texto"])
        return {"ok": True, "respuesta_id": f"r{cid}"}

    def _ya_respondido(self, d: dict) -> dict:
        if not self._esta(d):  # el agente de verdad no puede mirar sus respuestas: no sabe
            return {"ok": True, "respondido": None} if self.viejo else {"ok": True, "respondido": None, "existe": False}
        r = {"ok": True, "respondido": bool(self.respuestas.get(d["comentario_id"]))}
        return r if self.viejo else {**r, "existe": True}

    def _leer_publicaciones(self, d: dict) -> dict:
        return {"ok": True, "publicaciones": list(self.publicaciones)}

    def _leer_notificaciones(self, d: dict) -> dict:
        return {"ok": True, "publicaciones": [dict(n) for n in self.notificaciones]}

    def _leer_comentarios(self, d: dict) -> dict:
        if d["post_id"] in self.no_disponibles:  # borrada / «Este contenido no está disponible»
            return {"error": "no_disponible", "detalle": "Este contenido no está disponible"}
        return {"ok": True, "post_id": d["post_id"], "comentarios": list(self.posts.get(d["post_id"], [])),
                "filtro": "todos", "fin": True, "conocido": False, "origen": "json"}

    def _leer_bandeja(self, d: dict) -> dict:
        firmas = d.get("firmas") or {}
        chats = []
        for numero, mensajes in self.chats.items():
            if not mensajes:
                continue
            vista = firmas.get(numero)
            desde = 0
            for i, m in enumerate(mensajes):
                if m["firma"] == vista:
                    desde = i + 1
            nuevos = mensajes[desde:]
            if not nuevos:
                continue
            chats.append({"numero": numero, "nombre": f"Persona {numero}", "solicitud": False,
                          "mensajes": [dict(m, aviso=False) for m in nuevos], "firma_ultima": mensajes[-1]["firma"],
                          "firma_encontrada": vista is not None})
        return {"ok": True, "chats": chats, "saltados": [], "pendientes": 0}

    def _comprobar_sesion(self, d: dict) -> dict:
        return {"ok": True, "cuenta_id": self.cuenta if self.sesion else None, "sesion": self.sesion}

    def _autoprueba(self, d: dict) -> dict:
        return {"ok": True, "correcta": True, "fallos": []}

    def _actualizar(self, d: dict) -> dict:
        return {"ok": True}


def comentario(cid: str, autor: str, momento: datetime, texto: str = "info", respuesta_a: str | None = None) -> dict:
    """Un comentario en el formato que devuelve el agente (PROTOCOLO.md §3)."""
    return {"id": cid, "autor_id": autor, "autor_nombre": f"Persona {autor}", "autor_alias": None, "texto": texto,
            "fecha": int(momento.astimezone(UTC).timestamp()), "respuesta_a": respuesta_a}


# ---------------------------------------------------------------- montaje para los tests


def app_api():
    from fastapi import FastAPI

    from bot.perfil import api

    app = FastAPI()
    app.include_router(api.router)
    return app


def montar(conn, monkeypatch, inicio: datetime, vincular: bool = True):
    """API de verdad en un TestClient, reloj falso para todo el VPS y un AgenteFalso (vinculado si se pide)."""
    from fastapi.testclient import TestClient

    from bot.perfil import api, trabajos, vinculo

    reloj = Reloj(inicio)
    monkeypatch.setattr(trabajos, "ahora", reloj)
    api.limite_api.vaciar()
    api.limite_alta.vaciar()
    # Las simulaciones hacen miles de peticiones en segundos de verdad: el límite por IP se prueba aparte.
    monkeypatch.setattr(api.limite_api, "maximo", 10**9)
    cliente = TestClient(app_api())
    agente = AgenteFalso(cliente, reloj)
    if vincular:
        assert agente.alta(vinculo.nuevo_codigo(conn, reloj())) == 200
    return cliente, agente, reloj
