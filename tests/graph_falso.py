"""Graph falso para los tests: httpx.MockTransport que apunta cada llamada y contesta lo que se le pida. Nada sale a
internet."""

from __future__ import annotations

import json

import httpx
from conftest import PAGINA

from bot.graph import Graph

TOKEN = "EAAtokendeprueba123"


def error(code=None, subcode=None, status=400, mensaje="Meta dice que no"):
    e = {"message": mensaje, "type": "OAuthException"}
    if code is not None:
        e["code"] = code
    if subcode is not None:
        e["error_subcode"] = subcode
    return (status, {"error": e})


OK_DM = (200, {"recipient_id": "psid-1", "message_id": "m_1"})
OK = (200, {"id": "respuesta_1"})


class GraphFalso:
    """`poner(clave, r1, r2, …)`: respuestas en orden (la última se repite). Claves: dm, mensaje, respuesta, like,
    me, suscribir, suscribir_app, cuentas (/me/accounts), oauth (/oauth/access_token). Una respuesta es (status, json), (status, "texto crudo") o una excepción de httpx."""

    def __init__(self):
        self.llamadas: list[dict] = []
        self.respuestas: dict[str, list] = {}

    def poner(self, clave: str, *respuestas) -> GraphFalso:
        self.respuestas[clave] = list(respuestas)
        return self

    @staticmethod
    def _clave(request: httpx.Request, cuerpo: dict) -> str:
        ruta = request.url.path
        if ruta.endswith("/messages"):
            return "dm" if "comment_id" in (cuerpo.get("recipient") or {}) else "mensaje"
        if ruta.endswith("/comments"):
            return "comprobar" if request.method == "GET" else "respuesta"
        if ruta.endswith("/likes"):
            return "like"
        if ruta.endswith("/me/accounts"):
            return "cuentas"
        if ruta.endswith("/oauth/access_token"):
            return "oauth"
        if ruta.endswith("/me"):
            return "me"
        if ruta.endswith("/subscribed_apps"):
            return "suscribir"
        if ruta.endswith("/subscriptions"):
            return "suscribir_app"
        if request.method == "GET" and ruta.count("/") == 2:
            return "existe" if request.url.params.get("fields") == "id" else "perfil"
        return "?"

    def manejar(self, request: httpx.Request) -> httpx.Response:
        cuerpo = json.loads(request.content) if request.content else {}
        clave = self._clave(request, cuerpo)
        self.llamadas.append({"clave": clave, "metodo": request.method, "url": str(request.url), "cuerpo": cuerpo,
                              "cabeceras": dict(request.headers)})
        por_defecto = {"dm": OK_DM, "mensaje": OK_DM, "comprobar": (200, {"data": []}), "perfil": (200, {}),
                       "existe": (200, {"id": "x"}),
                       "suscribir_app": (200, {"success": True})}
        cola = self.respuestas.get(clave) or [por_defecto.get(clave, OK)]
        r = cola.pop(0) if len(cola) > 1 else cola[0]
        if isinstance(r, type) and issubclass(r, Exception):
            raise r("fallo simulado", request=request)
        if isinstance(r, Exception):
            raise r
        status, datos = r
        if isinstance(datos, str):
            return httpx.Response(status, text=datos)
        return httpx.Response(status, json=datos)

    def graph(self, page_id: str = PAGINA) -> Graph:
        return Graph(page_id, TOKEN, transport=httpx.MockTransport(self.manejar))

    def de(self, clave: str) -> list[dict]:
        return [ll for ll in self.llamadas if ll["clave"] == clave]
