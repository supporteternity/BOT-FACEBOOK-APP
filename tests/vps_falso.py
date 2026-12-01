"""API falsa del VPS (`/api/perfil/*`, DISENO-PERFIL.md §2.7) para probar el agente sin VPS ni internet.

Va por `httpx.MockTransport`: nada sale de la computadora. Imita lo importante:
- token (`Authorization: Bearer`) → 401 si no vale; `desvincular()` lo invalida al momento;
- sondeo largo: entrega el siguiente trabajo una sola vez o 204 (sin esperar de verdad);
- resultados idempotentes: el primero manda; los repetidos se apuntan pero no cambian nada;
- VPS caído (`caido = True` → error de conexión) y respuestas 5xx (`fallar_con`).
"""

from __future__ import annotations

import json
from collections import deque
from dataclasses import dataclass, field

import httpx

TOKEN = "t" * 43
URL = "https://panel.ejemplo.test"


@dataclass
class VpsFalso:
    token: str | None = TOKEN
    codigo: str = "123456"
    pendientes: deque = field(default_factory=deque)
    resultados: dict[int, dict] = field(default_factory=dict)  # el primero de cada id (el que cuenta)
    repetidos: list[tuple[int, dict]] = field(default_factory=list)
    capturas: dict[int, bytes] = field(default_factory=dict)
    latidos: list[dict] = field(default_factory=list)
    peticiones: list[httpx.Request] = field(default_factory=list)
    respuesta_latido: dict = field(default_factory=lambda: {"version_minima": "0.1.0", "actualizar": False})
    caido: bool = False
    fallar_con: int | None = None  # p. ej. 502 en todas las llamadas
    fallar_resultados: bool = False  # solo POST de resultados → error de conexión

    def encargar(self, tid: int, tipo: str, datos: dict | None = None, quedan_s: float | None = 175.0) -> None:
        crudo = {"id": tid, "tipo": tipo, "datos": datos or {}}
        if quedan_s is not None:
            crudo["quedan_s"] = quedan_s
        self.pendientes.append(crudo)

    def desvincular(self) -> None:
        self.token = None

    def transporte(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._atender)

    def cliente(self, **kw):
        from bot.agente.cliente import Cliente

        return Cliente(URL, kw.pop("token", TOKEN), transport=self.transporte(), **kw)

    # ------------------------------------------------------------ servidor

    def _atender(self, peticion: httpx.Request) -> httpx.Response:
        self.peticiones.append(peticion)
        if self.caido:
            raise httpx.ConnectError("VPS caído", request=peticion)
        if self.fallar_con:
            return httpx.Response(self.fallar_con)
        ruta = peticion.url.path
        if ruta == "/api/perfil/alta" and peticion.method == "POST":
            datos = json.loads(peticion.content or b"{}")
            if datos.get("codigo") != self.codigo:
                return httpx.Response(403)
            self.token = TOKEN
            return httpx.Response(200, json={"token": TOKEN})
        if self.token is None or peticion.headers.get("authorization") != f"Bearer {self.token}":
            return httpx.Response(401)
        if ruta == "/api/perfil/latido" and peticion.method == "POST":
            self.latidos.append(json.loads(peticion.content))
            return httpx.Response(200, json=self.respuesta_latido)
        if ruta == "/api/perfil/trabajo" and peticion.method == "GET":
            if not self.pendientes:
                return httpx.Response(204)
            return httpx.Response(200, json=self.pendientes.popleft())
        partes = ruta.split("/")
        if len(partes) >= 5 and partes[3] == "trabajo" and peticion.method == "POST":
            tid = int(partes[4])
            if len(partes) == 6 and partes[5] == "captura":
                self.capturas[tid] = peticion.content
                return httpx.Response(204)
            if self.fallar_resultados:
                raise httpx.ConnectError("corte al mandar el resultado", request=peticion)
            resultado = json.loads(peticion.content)["resultado"]
            if tid in self.resultados:
                self.repetidos.append((tid, resultado))
            else:
                self.resultados[tid] = resultado
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)
