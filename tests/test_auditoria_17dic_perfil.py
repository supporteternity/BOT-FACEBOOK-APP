"""Auditoría 17 dic (perfil): reinicio con una actualización en marcha, API del perfil sin bloquear el bucle de
eventos y puerta pública vigilada por el túnel."""

import asyncio
import sqlite3
import threading
import time
from datetime import UTC, datetime

import httpx
from agente_falso import app_api, montar

from bot import db
from bot.perfil import api, trabajos

INICIO = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)


# S1: el agente responde «hecho» al momento y baja el zip DESPUÉS; un reinicio de «perfil» no le quita el zip.
def test_reiniciar_perfil_no_corta_la_descarga_del_zip(conn, monkeypatch):
    cliente, agente, reloj = montar(conn, monkeypatch, INICIO)
    zip_ = api.ruta_zip()
    zip_.parent.mkdir(parents=True)
    zip_.write_bytes(b"PK\x03\x04 version nueva")
    tid = api.encargar_actualizacion(conn, reloj())
    assert agente.pedir()["id"] == tid
    assert agente.devolver(tid, {"ok": True, "lanzada": True}) == 200
    trabajos.recuperar_al_arrancar(conn, reloj())
    assert trabajos.leer(conn, tid)["estado"] == "hecho"
    assert cliente.get("/api/perfil/actualizacion", headers=agente._cabeceras()).status_code == 200


# S2: con la base bloqueada, una llamada de la computadora no puede congelar el bucle de eventos (ni el panel).
def test_api_perfil_no_bloquea_el_bucle_de_eventos_con_la_base_ocupada(conn, monkeypatch):
    _, agente, _ = montar(conn, monkeypatch, INICIO)
    cabeceras = agente._cabeceras()
    otra = sqlite3.connect(db.ruta_db(), check_same_thread=False)
    otra.execute("BEGIN IMMEDIATE")  # otro proceso escribiendo: el latido tendrá que esperar

    async def probar():
        transporte = httpx.ASGITransport(app=app_api())
        async with httpx.AsyncClient(transport=transporte, base_url="http://test") as c:
            inicio = time.monotonic()
            peticion = asyncio.create_task(c.post("/api/perfil/latido", json={"version": "1.0"}, headers=cabeceras))
            await asyncio.sleep(0.05)  # con el bucle libre vuelve enseguida, aunque el latido siga esperando
            libre = time.monotonic() - inicio
            return libre, (await peticion).status_code

    soltar = threading.Timer(1.0, otra.rollback)  # suelta la base al segundo
    soltar.start()
    try:
        libre, codigo = asyncio.run(probar())
    finally:
        soltar.cancel()
        otra.close()
    assert codigo == 200
    assert libre < 0.5


# S3: si muere el hilo de la puerta pública, el túnel lo nota y sale (el supervisor lo vuelve a abrir).
def test_el_tunel_sale_si_muere_la_puerta(conn):
    from bot import tunel

    puerta = tunel.Puerta(0)
    puerta.abrir()
    puerta.cerrar()  # el hilo de uvicorn ya no está
    t = tunel.Tunel(puerta, lanzar=lambda *a, **k: None)
    parar = threading.Event()
    resultado = []
    hilo = threading.Thread(target=lambda: resultado.append(t.bucle(parar)), daemon=True)
    hilo.start()
    hilo.join(3)
    parar.set()
    hilo.join(3)
    assert resultado == [False]
