"""Trabajos que el VPS encarga al agente y resultados que devuelve (DISENO-PERFIL.md §2.7). Sin Playwright.

Un trabajo llega así (lo que se lee de `GET /api/perfil/trabajo`):

    {"id": 41, "tipo": "enviar_dm", "datos": {...}, "quedan_s": 175.0}

`quedan_s` = segundos que le quedan según el reloj del VPS (`vence_en` − ahora). Sin ese dato no se empieza.

Resultados (uno de, regla 8 de §2.7): `ok(...)`, `error("antes_de_enviar" | "tras_enviar" | "cerrado" |
"chat_sin_confirmar" | "no_disponible" | "no_empezado" | "ya_empezado")` y `parada(clase, sin_enviar)`.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

# Trabajos que escriben en Facebook: solo en estos puede haber un «tras_enviar».
ESCRITURA = frozenset({"enviar_dm", "enviar_mensaje", "responder"})
LECTURA = frozenset({"dm_ya_enviado", "ya_respondido", "leer_publicaciones", "leer_comentarios",
                     "leer_notificaciones", "leer_bandeja", "comprobar_sesion", "autoprueba"})
CONTROL = frozenset({"abrir_sesion", "cerrar_sesion", "actualizar"})
TIPOS = ESCRITURA | LECTURA | CONTROL

# Regla 3 de §2.7: con menos de esto no se empieza (se devuelve `no_empezado`).
MARGEN_MINIMO_S = 20.0
# Justo antes de pulsar Intro se mira otra vez el plazo: si ya casi venció, NO se pulsa (`antes_de_enviar`).
# Así, lo que el VPS da por caducado (incierto) nunca se envía después a sus espaldas.
MARGEN_ANTES_DE_PULSAR_S = 3.0

ERRORES = frozenset({"antes_de_enviar", "tras_enviar", "cerrado", "chat_sin_confirmar", "no_disponible",
                     "no_empezado", "ya_empezado", "parada"})
CLASES_PARADA = frozenset({"sesion_cerrada", "verificacion", "captcha", "demasiado_rapido", "restringido",
                           "suspendida", "contenido", "desconocido"})

MAX_TEXTO = 5_000  # caracteres de un texto a escribir (los del bot son de ~200)


class TrabajoInvalido(ValueError):
    """El VPS mandó algo que no es un trabajo válido. No se toca Facebook."""


@dataclass(frozen=True)
class Trabajo:
    id: int
    tipo: str
    datos: dict = field(default_factory=dict)
    quedan_s: float = 0.0

    @classmethod
    def desde_json(cls, crudo: Any) -> Trabajo:
        if not isinstance(crudo, dict):
            raise TrabajoInvalido("el trabajo no es un objeto JSON")
        tid = crudo.get("id")
        if not isinstance(tid, int) or isinstance(tid, bool) or tid <= 0:
            raise TrabajoInvalido("el trabajo no trae un id entero positivo")
        tipo = crudo.get("tipo")
        datos = crudo.get("datos")
        datos = {} if datos is None else datos
        if not isinstance(datos, dict):
            raise TrabajoInvalido(f"trabajo {tid}: «datos» no es un objeto")
        quedan = crudo.get("quedan_s")
        if isinstance(quedan, bool) or not isinstance(quedan, int | float):
            quedan = 0.0  # sin plazo conocido: se trata como vencido (no se empieza)
        return cls(tid, str(tipo or ""), datos, float(quedan))


class Plazo:
    """Hasta cuándo espera el VPS el resultado, contado con el reloj de esta computadora desde que llegó."""

    def __init__(self, quedan_s: float, reloj: Callable[[], float] = time.monotonic):
        self.reloj = reloj
        self.fin = reloj() + quedan_s

    def quedan(self) -> float:
        return self.fin - self.reloj()

    def vencido(self, margen: float = 0.0) -> bool:
        return self.quedan() <= margen


# ---------------------------------------------------------------- resultados


def ok(**datos: Any) -> dict:
    return {"ok": True, **datos}


def error(nombre: str, detalle: str | None = None) -> dict:
    assert nombre in ERRORES and nombre != "parada", nombre
    r: dict[str, Any] = {"error": nombre}
    if detalle:
        r["detalle"] = detalle[:500]
    return r


def parada(clase: str, sin_enviar: bool, detalle: str = "") -> dict:
    if clase not in CLASES_PARADA:
        clase = "desconocido"
    return {"error": "parada", "clase": clase, "sin_enviar": bool(sin_enviar), "detalle": (detalle or "")[:500]}


def es_valido(resultado: Any) -> bool:
    if not isinstance(resultado, dict):
        return False
    if resultado.get("ok") is True:
        return "error" not in resultado
    return resultado.get("error") in ERRORES
