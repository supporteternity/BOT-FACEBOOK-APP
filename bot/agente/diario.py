"""Diario de trabajos del agente (regla 6 de §2.7): el agente nunca repite un trabajo.

Un archivo de texto, una línea JSON por evento, escrito con `fsync` ANTES de seguir:

    {"ev": "empezado", "id": 41, "tipo": "enviar_dm", "t": "..."}   antes de tocar Facebook
    {"ev": "pulsado",  "id": 41}                                     justo ANTES de pulsar Intro
    {"ev": "resultado", "id": 41, "resultado": {...}}                al terminar
    {"ev": "entregado", "id": 41}                                    el VPS ya tiene el resultado

- Un id que ya está en el diario (o por debajo del umbral de lo podado) → `ya_empezado` sin tocar Facebook.
- Si el agente muere a mitad de un trabajo, al volver ese trabajo tiene «empezado» y no «resultado». Se devuelve:
  con «pulsado» → `tras_enviar` (pudo salir); sin «pulsado» → `antes_de_enviar` (Intro nunca se pulsó: la marca
  se escribe y se sincroniza en disco antes). Nunca se vuelve a hacer.
- Un resultado sin «entregado» se vuelve a mandar al VPS (el VPS ignora un id repetido: es idempotente).
- Si escribir en el diario falla, el trabajo no empieza (o no se pulsa Intro): sin diario no hay garantía.

Base del VPS (CONTRATOS §15.4): cada trabajo trae el `base_id` de la base que lo encarga. El diario va ligado a esa
base (evento `{"ev": "base", "id": 0, "base": "..."}`). Si llega otra base (restaurada de una copia o nueva), los ids
ya no significan lo mismo: el diario se guarda aparte (`diario-<fecha>.jsonl`) y se empieza uno nuevo. Un diario sin
base (de antes) adopta la primera que llega sin borrar nada; un trabajo sin `base_id` se trata como siempre.

No guarda textos ni datos de personas: solo ids, tipos y el resultado (que el VPS ya tiene o va a tener).
"""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import UTC, datetime
from pathlib import Path

from bot.agente import trabajos

log = logging.getLogger("bot.agente.diario")

ARCHIVO = "diario.jsonl"
MAX_TERMINADOS = 2_000  # al pasar de aquí, se poda al arrancar: se guarda el id más alto como umbral


class ErrorDiario(OSError):
    """No se pudo escribir en el diario."""


class Diario:
    def __init__(self, carpeta: Path, max_terminados: int = MAX_TERMINADOS):
        self.ruta = Path(carpeta) / ARCHIVO
        self.max_terminados = max_terminados
        self._candado = threading.Lock()
        self.umbral = 0  # ids <= umbral se dan por ya empezados (podados del diario)
        self.trabajos: dict[int, dict] = {}  # id → {"tipo", "pulsado", "resultado", "entregado"}
        self.base: str | None = None  # `base_id` de la base del VPS a la que pertenecen estos ids
        self._cargar()

    # ------------------------------------------------------------ lectura

    def _cargar(self) -> None:
        if not self.ruta.exists():
            return
        with open(self.ruta, encoding="utf-8") as f:
            for linea in f:
                try:
                    e = json.loads(linea)
                    self._aplicar(e)
                except (ValueError, TypeError, KeyError):
                    # Una línea cortada (apagón a mitad de escribir): la última. Lo anterior vale.
                    log.warning("Línea del diario ilegible (se ignora): %r", linea[:80])
        if sum(1 for t in self.trabajos.values() if t.get("entregado")) > self.max_terminados:
            self._podar()

    def _aplicar(self, e: dict) -> None:
        ev, tid = e["ev"], int(e["id"])
        if ev == "base":
            self.base = str(e["base"])
            return
        if ev == "umbral":
            self.umbral = max(self.umbral, tid)
            return
        t = self.trabajos.setdefault(tid, {"tipo": e.get("tipo", ""), "pulsado": False, "resultado": None,
                                           "entregado": False})
        if ev == "empezado":
            t["tipo"] = e.get("tipo", t["tipo"])
        elif ev == "pulsado":
            t["pulsado"] = True
        elif ev == "resultado":
            t["resultado"] = e["resultado"]
        elif ev == "entregado":
            t["entregado"] = True

    def _podar(self) -> None:
        """Deja solo los trabajos sin entregar; el id más alto de lo quitado pasa a ser el umbral."""
        quitar = [tid for tid, t in self.trabajos.items() if t.get("entregado")]
        self.umbral = max([self.umbral, *quitar])
        for tid in quitar:
            del self.trabajos[tid]
        tmp = self.ruta.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            if self.base:
                f.write(json.dumps({"ev": "base", "id": 0, "base": self.base}) + "\n")
            f.write(json.dumps({"ev": "umbral", "id": self.umbral}) + "\n")
            for tid, t in sorted(self.trabajos.items()):
                f.write(json.dumps({"ev": "empezado", "id": tid, "tipo": t["tipo"]}) + "\n")
                if t["pulsado"]:
                    f.write(json.dumps({"ev": "pulsado", "id": tid}) + "\n")
                if t["resultado"] is not None:
                    f.write(json.dumps({"ev": "resultado", "id": tid, "resultado": t["resultado"]}) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.ruta)
        log.info("Diario podado: umbral %s, %s trabajos sin entregar", self.umbral, len(self.trabajos))

    # ------------------------------------------------------------ escritura (siempre con fsync)

    def _escribir(self, evento: dict) -> None:
        with self._candado:
            try:
                self.ruta.parent.mkdir(parents=True, exist_ok=True)
                with open(self.ruta, "a", encoding="utf-8") as f:
                    f.write(json.dumps(evento, ensure_ascii=False) + "\n")
                    f.flush()
                    os.fsync(f.fileno())
            except OSError as e:
                raise ErrorDiario(f"No se pudo escribir en el diario: {e}") from e
            self._aplicar(evento)

    # ------------------------------------------------------------ API

    def nueva_base(self, base: str) -> None:
        """Liga el diario a `base`. Si ya era de otra base, guarda el viejo aparte y empieza uno vacío: sus ids (y sus
        resultados sin entregar) son de otra base y no se mezclan con los de esta."""
        if base == self.base:
            return
        with self._candado:
            if self.base is not None:
                self._guardar_aparte(base)
                self.trabajos, self.umbral = {}, 0
            else:
                log.info("Diario ligado a la base %s", base)
        self._escribir({"ev": "base", "id": 0, "base": base})

    def _guardar_aparte(self, base: str) -> None:
        if not self.ruta.exists():
            return
        marca = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        viejo = self.ruta.with_name(f"diario-{marca}.jsonl")
        n = 1
        while viejo.exists():
            n += 1
            viejo = self.ruta.with_name(f"diario-{marca}-{n}.jsonl")
        try:
            os.replace(self.ruta, viejo)
        except OSError as e:
            raise ErrorDiario(f"No se pudo guardar aparte el diario de la otra base: {e}") from e
        log.warning("La base del VPS cambió (%s → %s): diario nuevo; el anterior queda en %s",
                    self.base, base, viejo.name)

    def ya_empezado(self, tid: int) -> bool:
        return tid <= self.umbral or tid in self.trabajos

    def empezar(self, tid: int, tipo: str) -> None:
        if self.ya_empezado(tid):
            raise ErrorDiario(f"El trabajo {tid} ya estaba en el diario")
        self._escribir({"ev": "empezado", "id": tid, "tipo": tipo,
                        "t": datetime.now(UTC).isoformat(timespec="seconds")})

    def pulsado(self, tid: int) -> None:
        self._escribir({"ev": "pulsado", "id": tid})

    def fue_pulsado(self, tid: int) -> bool:
        return bool(self.trabajos.get(tid, {}).get("pulsado"))

    def resultado(self, tid: int, resultado: dict) -> None:
        self._escribir({"ev": "resultado", "id": tid, "resultado": resultado})

    def entregado(self, tid: int) -> None:
        self._escribir({"ev": "entregado", "id": tid})

    def sin_entregar(self) -> list[tuple[int, dict]]:
        """Resultados que el VPS aún no tiene, del más viejo al más nuevo. Los trabajos cortados (empezados sin
        resultado: el agente murió a mitad) reciben aquí su resultado, según conste si se pulsó Intro."""
        pendientes = []
        for tid in sorted(self.trabajos):
            t = self.trabajos[tid]
            if t["entregado"]:
                continue
            if t["resultado"] is None:
                if t["pulsado"]:
                    r = trabajos.error("tras_enviar", "el agente se cortó después de pulsar Intro")
                else:
                    r = trabajos.error("antes_de_enviar", "el agente se cortó antes de pulsar Intro")
                self.resultado(tid, r)
            pendientes.append((tid, t["resultado"]))
        return pendientes
