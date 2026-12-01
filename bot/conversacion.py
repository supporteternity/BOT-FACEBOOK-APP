"""Conversación por Messenger (copiado del bot de TikTok). Sin red: solo decide.

- `extraer_telefono`: número de teléfono escrito por la persona (EE. UU., México y resto de América).
- `clasificar`: telefono | humano (precios, quejas, dudas del programa) | duda | interes | otro.
- `decidir`: qué hace el bot con lo nuevo que escribió la persona. En el bot de Facebook (PLAN.md, leads básicos)
  solo actúa si deja un teléfono: lead + `confirmar_numero`. El resto de la conversación la lleva el equipo desde
  Meta Business Suite.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

# Secuencias de cifras con separadores habituales: «801 555 1234», «(801) 555-1234», «+52 1 55 1234 5678».
_RE_NUMERO = re.compile(r"\+?\(?\d[\d\s().\-]{6,}\d")
_RE_URL = re.compile(r"(https?://|www\.)\S+", re.IGNORECASE)
MIN_CIFRAS, MAX_CIFRAS = 10, 15

PREGUNTAS = ("como", "que es", "de que", "en que", "cual", "cuando", "donde", "info", "informacion", "no entiendo",
             "no se", "duda", "explica", "funciona", "se trata")

ETAPAS = {"A": "Nuevo", "B": "Ya tiene la info", "C": "Dio su número", "D": "Ya lo contactó el equipo"}


def normalizar(texto: str | None) -> str:
    """Sin mayúsculas, tildes, emojis ni signos: «¡VENTAS 🔥!» → «ventas»."""
    sin_tildes = unicodedata.normalize("NFKD", texto or "")
    letras = "".join(c for c in sin_tildes if not unicodedata.combining(c)).casefold()
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", letras)).strip()


def contiene(texto: str | None, frase: str) -> bool:
    """¿El texto trae la frase como palabras enteras? (sin mayúsculas, tildes ni emojis)"""
    f = normalizar(frase)
    return bool(f) and re.search(rf"(?<!\w){re.escape(f)}(?!\w)", normalizar(texto)) is not None


# ---------------------------------------------------------------- teléfono


def extraer_telefono(texto: str | None) -> str | None:
    """El primer número de teléfono del texto, solo cifras (con «+» delante si lo traía o si lleva prefijo de
    país). None si no hay. Los enlaces no cuentan (los IDs de video son números largos)."""
    limpio = _RE_URL.sub(" ", texto or "")
    for trozo in _RE_NUMERO.findall(limpio):
        cifras = re.sub(r"\D", "", trozo)
        if not MIN_CIFRAS <= len(cifras) <= MAX_CIFRAS or len(set(cifras)) == 1:
            continue
        if trozo.lstrip("(").startswith("+") or len(cifras) > 10:
            return "+" + cifras
        return cifras
    return None


# ---------------------------------------------------------------- clasificar


def clasificar(texto: str, palabras_humano: list[str], palabras_interes: list[str]) -> str:
    if extraer_telefono(texto):
        return "telefono"
    if any(contiene(texto, p) for p in palabras_humano if p.strip()):
        return "humano"
    limpio = normalizar(texto)
    if "?" in texto or "¿" in texto or any(re.search(rf"(?<!\w){re.escape(p)}(?!\w)", limpio) for p in PREGUNTAS):
        return "duda"
    if any(contiene(texto, p) for p in palabras_interes if p.strip()):
        return "interes"
    return "otro"


# ---------------------------------------------------------------- decidir


@dataclass(frozen=True)
class Decision:
    respuesta: str | None = None  # tipo de texto a enviar (confirmar_numero)
    telefono: str | None = None  # número nuevo que dio la persona
    humano: str | None = None  # motivo para pasarla a una persona (el bot deja de contestarle)
    etapa: str | None = None  # etapa nueva


def decidir(etapa: str, humano: bool, telefono_actual: str | None, mensajes: list[str]) -> Decision:
    """Qué hacer con los mensajes NUEVOS de la persona. Solo un teléfono nuevo hace algo: se apunta, se le confirma
    (si no la lleva ya el equipo) y pasa a manos del equipo. Sin teléfono no se responde nada."""
    telefono = next((extraer_telefono(m) for m in mensajes if extraer_telefono(m)), None)
    if not telefono or telefono == telefono_actual:
        return Decision()
    ya_tenia = etapa in ("C", "D")
    return Decision(respuesta=None if ya_tenia or humano else "confirmar_numero", telefono=telefono,
                    humano="dio su número", etapa=None if etapa == "D" else "C")
