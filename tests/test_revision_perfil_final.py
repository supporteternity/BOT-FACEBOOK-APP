"""Revisión adversaria final del canal perfil (VPS + agente). D1–D3 son defectos que encontró y ya están corregidos
(estos tests evitan que vuelvan); los demás comprueban que algo que se intentó romper aguanta. Sin internet."""

from __future__ import annotations

import random
from datetime import UTC, datetime
from typing import ClassVar

from agente_falso import CUENTA, AgenteFalso, montar

from bot import config, procesar, textos
from bot.agente.pantallas import bandeja as bandeja_agente
from bot.agente.pantallas import chat
from bot.canal import PERFIL
from bot.perfil import trabajos
from bot.perfil.remoto import PerfilRemoto
from bot.ritmo import iso

INICIO = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)
POST = "500"


# ---------------------------------------------------------------- D1: alias y número de la misma persona


class AgenteConAlias(AgenteFalso):
    """Como el agente real: si el VPS solo sabe el alias, el agente abre el perfil y saca el número."""

    alias: ClassVar[dict[str, str]] = {"ana.lopez": "777"}

    def _numero(self, d):
        return d.get("numero") or self.alias.get(d.get("alias") or "")

    def _enviar_dm(self, d):
        return super()._enviar_dm({**d, "numero": self._numero(d)})

    def _dm_ya_enviado(self, d):
        return super()._dm_ya_enviado({**d, "numero": self._numero(d)})


def _comentario(conn, numero, user_id):
    cid = f"perfil:{POST}_{numero}"
    with conn:
        conn.execute("INSERT OR IGNORE INTO publicaciones (id, primera_vez, activa, plataforma) VALUES (?, ?, 1, ?)",
                     (f"perfil:{POST}", iso(INICIO), PERFIL.plataforma))
        conn.execute("INSERT INTO comentarios (id, post_id, user_id, nombre, texto, plataforma, comentado_en, "
                     "recibido_en, estado, actualizado_en) VALUES (?, ?, ?, 'Ana López', 'info', ?, ?, ?, 'pendiente', "
                     "?)", (cid, f"perfil:{POST}", user_id, PERFIL.plataforma, iso(INICIO), iso(INICIO), iso(INICIO)))
    return cid


# Defecto de la revisión final del perfil (corregido): este test evita que vuelva.
def test_d1_alias_y_numero_de_la_misma_persona_no_reciben_dos_dm(conn, monkeypatch):
    cliente, _, reloj = montar(conn, monkeypatch, INICIO)
    agente = AgenteConAlias(cliente, reloj)
    from bot.perfil import vinculo
    assert agente.alta(vinculo.nuevo_codigo(conn, reloj())) == 200
    agente.latido()
    textos.sembrar(conn)
    config.guardar(conn, "landing", "https://salvaje.example/info")
    config.guardar(conn, "perfil_modo_prueba", False)
    with conn:
        conn.execute("UPDATE estado_bot SET modo = 'activo' WHERE id = 2")
    agente.posts[POST] = [{"id": "1"}, {"id": "2"}]

    def dormir(s):
        reloj.avanzar(s)
        agente.paso()

    r = PerfilRemoto(conn, CUENTA, reloj=reloj, dormir=dormir, rng=random.Random(1), sondeo_s=2)
    a = _comentario(conn, "1", "perfil:u:ana.lopez")  # el JSON solo traía el alias
    b = _comentario(conn, "2", "perfil:777")  # su segundo comentario sí trae el número
    assert procesar.procesar_comentario(conn, r, a, reloj(), random.Random(1), PERFIL) == "completado"
    procesar.procesar_comentario(conn, r, b, reloj(), random.Random(2), PERFIL)

    dms = conn.execute("SELECT COUNT(*) FROM trabajos_perfil WHERE tipo = 'enviar_dm'").fetchone()[0]
    assert dms == 1, "el VPS encargó otro DM a la misma persona en la misma publicación"
    assert conn.execute("SELECT estado FROM comentarios WHERE id = ?", (b,)).fetchone()[0] == "saltado"


# ---------------------------------------------------------------- D2: firma de la bandeja


# Defecto de la revisión final del perfil (corregido): este test evita que vuelva.
def test_d2_bandeja_no_pierde_un_telefono_entre_mensajes_repetidos():
    P = chat.Mensaje
    leido = [P(False, "Hola"), P(False, "Hola"), P(False, "Hola")]  # persona impaciente; el VPS lo guarda
    ultimo_visto = chat.firmas("777", leido)[-1]
    ahora = leido + [P(False, "Mi número es 801 555 1234"), P(False, "Hola"), P(False, "Hola"), P(False, "Hola")]
    fs = chat.firmas("777", ahora)
    desde, encontrada = bandeja_agente._nuevos(fs, ultimo_visto)
    assert encontrada
    assert any("801 555 1234" in m.texto for m in ahora[desde:]), "el teléfono no se devuelve al VPS"


# ---------------------------------------------------------------- D3: un resultado que el VPS rechaza bloquea al agente


# Defecto de la revisión final del perfil (corregido): este test evita que vuelva.
def test_d3_resultado_rechazado_no_bloquea_al_agente_para_siempre(conn, monkeypatch, tmp_path):
    from agente_falso import app_api
    from fastapi.testclient import TestClient

    from bot.agente.bucle import Agente
    from bot.agente.cliente import Cliente
    from bot.agente.diario import Diario
    from bot.agente.trabajos import ok

    _, falso, reloj = montar(conn, monkeypatch, INICIO)
    transporte = TestClient(app_api())._transport

    class Ejecutor:
        cuenta_id, ultima_cuenta, sesion_abierta = "", None, False

        def hacer(self, t, _pulsar):
            if t.tipo == "leer_comentarios":  # 500 comentarios de 5000 caracteres (lo que el agente permite)
                return ok(post_id="1", comentarios=[{"id": str(i), "texto": "x" * 5000} for i in range(500)])
            return ok(cuenta_id=CUENTA, sesion=True)

        def tras_trabajo(self):
            pass

        def cerrar(self):
            pass

    ag = Agente(Cliente("http://localhost", falso.token, transport=transporte, espera_sondeo_s=0),
                Ejecutor(), Diario(tmp_path / "diario"), hay_internet=lambda: True)
    trabajos.crear(conn, "leer_comentarios", {"post_id": "1"}, reloj(), trabajos.PLAZO_LECTURA)
    ag.vuelta()
    # El VPS no lo aceptó (413): el agente no lo repite para siempre, lo da por entregado y sigue.
    assert ag.diario.sin_entregar() == []
    t2 = trabajos.crear(conn, "comprobar_sesion", {}, reloj(), trabajos.PLAZO_LECTURA)
    for _ in range(5):
        ag.vuelta()
    assert trabajos.leer(conn, t2)["estado"] == "hecho", f"el agente se quedó en «{ag.ultimo}»"


# ---------------------------------------------------------------- lo que aguanta


def test_resultado_para_otro_trabajo_o_repetido_no_cambia_nada(conn, monkeypatch):
    _, agente, reloj = montar(conn, monkeypatch, INICIO)
    t1 = trabajos.crear(conn, "enviar_dm", {"numero": "1"}, reloj(), trabajos.PLAZO_DM)
    t2 = trabajos.crear(conn, "enviar_dm", {"numero": "2"}, reloj(), trabajos.PLAZO_DM)
    assert agente.pedir()["id"] == t1
    assert agente.devolver(t2, {"ok": True}) == 409  # t2 nunca se entregó
    assert agente.devolver(t1, {"ok": True, "message_id": "a"}) == 200
    assert agente.devolver(t1, {"ok": True, "message_id": "b"}) == 409  # otro distinto: conflicto
    assert agente.devolver(t1, {"ok": True, "message_id": "a"}) == 200  # el mismo: repetido
    assert trabajos.leer(conn, t2)["estado"] == "pendiente"


def test_api_sin_token_o_con_token_viejo_da_401(conn, monkeypatch):
    cliente, agente, _ = montar(conn, monkeypatch, INICIO)
    for metodo, ruta in (("get", "/api/perfil/trabajo"), ("post", "/api/perfil/latido"),
                         ("post", "/api/perfil/trabajo/1"), ("post", "/api/perfil/trabajo/1/captura"),
                         ("get", "/api/perfil/actualizacion")):
        assert getattr(cliente, metodo)(ruta).status_code == 401
        assert getattr(cliente, metodo)(ruta, headers={"Authorization": "Bearer " + "y" * 43}).status_code == 401
    from bot.perfil import vinculo
    viejo = agente.token
    vinculo.desvincular(conn, INICIO)
    assert cliente.get("/api/perfil/trabajo", headers={"Authorization": f"Bearer {viejo}"}).status_code == 401


def test_codigo_de_vinculacion_un_solo_uso(conn, monkeypatch):
    cliente, _, reloj = montar(conn, monkeypatch, INICIO, vincular=False)
    from bot.perfil import vinculo
    codigo = vinculo.nuevo_codigo(conn, reloj())
    assert cliente.post("/api/perfil/alta", json={"codigo": codigo}).status_code == 200
    assert cliente.post("/api/perfil/alta", json={"codigo": codigo}).status_code == 401
    assert "sha256$" in (config.cargar_secretos().get(vinculo.CLAVE_TOKEN) or "")
