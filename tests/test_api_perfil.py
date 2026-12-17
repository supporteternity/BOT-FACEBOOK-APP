"""API `/api/perfil/*` (CONTRATOS §9.1–9.3): token, código de vinculación, idempotencia, tamaños, 204, latido."""

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from agente_falso import montar
from fastapi.testclient import TestClient

from bot import config, usuarios
from bot.perfil import api, computadora, trabajos, vinculo
from bot.ritmo import iso
from panel.app import crear_app

INICIO = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)


@pytest.fixture
def vps(conn, monkeypatch):
    return montar(conn, monkeypatch, INICIO)


def _cab(token):
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------- alta y token


def test_alta_da_un_token_y_en_el_vps_solo_queda_su_resumen(conn, vps):
    _, agente, _ = vps
    assert len(agente.token) >= 32
    env = (config.carpeta_datos() / ".env").read_text(encoding="utf-8")
    assert agente.token not in env
    assert vinculo.resumen_token(agente.token) in env
    assert config.cargar_secretos().get("PERFIL_AGENTE_TOKEN").startswith("sha256$")


def test_el_codigo_sirve_una_sola_vez(conn, monkeypatch):
    _, agente, reloj = montar(conn, monkeypatch, INICIO, vincular=False)
    codigo = vinculo.nuevo_codigo(conn, reloj())
    assert agente.alta(codigo) == 200
    assert agente.alta(codigo) == 401


def test_el_codigo_caduca_a_los_30_minutos(conn, monkeypatch):
    _, agente, reloj = montar(conn, monkeypatch, INICIO, vincular=False)
    codigo = vinculo.nuevo_codigo(conn, reloj())
    reloj.avanzar(30 * 60 + 1)
    assert agente.alta(codigo) == 401
    assert agente.token is None


def test_codigo_con_guiones_espacios_o_minusculas_vale(conn, monkeypatch):
    _, agente, reloj = montar(conn, monkeypatch, INICIO, vincular=False)
    codigo = vinculo.nuevo_codigo(conn, reloj())
    assert agente.alta(" " + codigo.lower().replace("-", " ") + " ") == 200


def test_pedir_otro_codigo_anula_el_anterior(conn, monkeypatch):
    _, agente, reloj = montar(conn, monkeypatch, INICIO, vincular=False)
    viejo = vinculo.nuevo_codigo(conn, reloj())
    nuevo = vinculo.nuevo_codigo(conn, reloj())
    assert agente.alta(viejo) == 401
    assert agente.alta(nuevo) == 200


def test_alta_sin_codigo_o_con_otro_protocolo_es_400(conn, vps):
    cliente, _, _ = vps
    assert cliente.post("/api/perfil/alta", json={"protocolo": 1}).status_code == 400
    assert cliente.post("/api/perfil/alta", json={"codigo": "ABCDEFGHJKLM", "protocolo": 2}).status_code == 400
    assert cliente.post("/api/perfil/alta", content=b"no es json").status_code == 400
    assert cliente.post("/api/perfil/alta", json=["lista"]).status_code == 400


def test_alta_con_codigo_inventado_es_401_y_tiene_limite_por_ip(conn, monkeypatch):
    cliente, _, _ = montar(conn, monkeypatch, INICIO, vincular=False)
    codigos = [cliente.post("/api/perfil/alta", json={"codigo": f"ZZZZ{i:08d}", "protocolo": 1}).status_code
               for i in range(api.LIMITE_ALTA[0] + 2)]
    assert codigos[:api.LIMITE_ALTA[0]] == [401] * api.LIMITE_ALTA[0]
    assert codigos[-1] == 429


@pytest.mark.parametrize("metodo,ruta", [("POST", "/api/perfil/latido"), ("GET", "/api/perfil/trabajo"),
                                         ("POST", "/api/perfil/trabajo/1"), ("POST", "/api/perfil/trabajo/1/captura"),
                                         ("GET", "/api/perfil/actualizacion")])
def test_sin_token_o_con_token_malo_es_401(conn, vps, metodo, ruta):
    cliente, _, _ = vps
    for cabeceras in ({}, _cab("otro-token-que-no-es-" + "y" * 30), {"Authorization": "Basic abc"}):
        r = cliente.request(metodo, ruta, headers=cabeceras, json={"protocolo": 1, "resultado": {"ok": True}})
        assert r.status_code == 401, (ruta, cabeceras)
        assert r.json() == {"error": "token"}


def test_desvincular_invalida_el_token_al_momento(conn, vps):
    cliente, agente, reloj = vps
    assert agente.latido() is not None
    vinculo.desvincular(conn, reloj())
    assert cliente.post("/api/perfil/latido", headers=_cab(agente.token), json={"version": "0.1.0"}).status_code == 401
    assert computadora.estado(conn, reloj()) == "sin_vincular"


def test_un_alta_nueva_deja_sin_valor_el_token_anterior(conn, vps):
    cliente, agente, reloj = vps
    viejo = agente.token
    assert agente.alta(vinculo.nuevo_codigo(conn, reloj())) == 200
    assert agente.token != viejo
    assert cliente.get("/api/perfil/trabajo", headers=_cab(viejo)).status_code == 401
    assert cliente.get("/api/perfil/trabajo", headers=_cab(agente.token)).status_code == 204


def test_otro_protocolo_en_la_cabecera_es_400(conn, vps):
    cliente, agente, _ = vps
    r = cliente.get("/api/perfil/trabajo", headers={**_cab(agente.token), "X-Perfil-Protocolo": "2"})
    assert r.status_code == 400 and r.json() == {"error": "protocolo"}


def test_el_token_no_sale_en_los_logs(conn, monkeypatch, caplog):
    caplog.set_level("DEBUG")
    _, agente, reloj = montar(conn, monkeypatch, INICIO, vincular=False)
    agente.alta(vinculo.nuevo_codigo(conn, reloj()))
    agente.latido()
    assert agente.token not in caplog.text


# ---------------------------------------------------------------- trabajos


def test_sin_trabajo_es_204(conn, vps):
    cliente, agente, _ = vps
    assert cliente.get("/api/perfil/trabajo", params={"espera": 0}, headers=agente._cabeceras()).status_code == 204


def test_un_trabajo_se_entrega_una_sola_vez(conn, vps):
    _, agente, reloj = vps
    tid = trabajos.crear(conn, "leer_bandeja", {"firmas": {}}, reloj(), trabajos.PLAZO_LECTURA)
    t = agente.pedir()
    assert t["id"] == tid and t["tipo"] == "leer_bandeja" and t["datos"] == {"firmas": {}}
    assert t["quedan_s"] == pytest.approx(300)
    assert agente.pedir() is None
    assert trabajos.leer(conn, tid)["estado"] == "entregado"


def test_un_trabajo_con_poco_margen_no_se_entrega(conn, vps):
    _, agente, reloj = vps
    tid = trabajos.crear(conn, "responder", {}, reloj(), timedelta(seconds=40))
    reloj.avanzar(20)  # le quedan 20 s: menos de 25
    assert agente.pedir() is None
    assert trabajos.leer(conn, tid)["estado"] == "pendiente"


def test_resultado_idempotente(conn, vps):
    _, agente, reloj = vps
    tid = trabajos.crear(conn, "enviar_dm", {"numero": "1"}, reloj(), trabajos.PLAZO_DM)
    agente.pedir()
    assert agente.devolver(tid, {"ok": True, "message_id": "a"}) == 200
    antes = dict(trabajos.leer(conn, tid))
    r = agente.cliente.post(f"/api/perfil/trabajo/{tid}", headers=agente._cabeceras(),
                            json={"resultado": {"ok": True, "message_id": "a"}})
    assert r.status_code == 200 and r.json() == {"estado": "repetido"}
    assert dict(trabajos.leer(conn, tid)) == antes
    # Otro resultado distinto para un trabajo ya terminado: no cambia nada.
    assert agente.devolver(tid, {"error": "tras_enviar"}) == 409
    assert dict(trabajos.leer(conn, tid)) == antes


def test_resultado_tardio_se_guarda_y_no_cambia_nada(conn, vps):
    _, agente, reloj = vps
    tid = trabajos.crear(conn, "enviar_dm", {}, reloj(), trabajos.PLAZO_DM)
    agente.pedir()
    reloj.avanzar(181)
    assert trabajos.vencer(conn, tid, reloj()) == "caducado"
    r = agente.cliente.post(f"/api/perfil/trabajo/{tid}", headers=agente._cabeceras(),
                            json={"resultado": {"ok": True, "message_id": "tarde"}})
    assert r.status_code == 200 and r.json() == {"estado": "tarde"}
    t = trabajos.leer(conn, tid)
    assert t["estado"] == "caducado" and t["tarde"] == 1 and json.loads(t["resultado"])["message_id"] == "tarde"
    # Repetido: tampoco cambia nada.
    assert agente.devolver(tid, {"ok": True, "message_id": "tarde"}) == 200
    assert trabajos.leer(conn, tid)["estado"] == "caducado"


def test_resultado_de_un_trabajo_nunca_entregado_o_que_no_existe(conn, vps):
    _, agente, reloj = vps
    tid = trabajos.crear(conn, "enviar_dm", {}, reloj(), trabajos.PLAZO_DM)
    assert agente.devolver(tid, {"ok": True}) == 409
    assert trabajos.leer(conn, tid)["estado"] == "pendiente"
    trabajos.vencer(conn, tid, reloj())
    assert agente.devolver(tid, {"ok": True}) == 409
    assert agente.devolver(9999, {"ok": True}) == 404


@pytest.mark.parametrize("resultado", [None, "ok", {"ok": "si"}, {"error": "inventado"}, {"ok": True, "error": "x"},
                                       [1, 2]])
def test_resultado_con_forma_rara_es_400_y_no_cambia_nada(conn, vps, resultado):
    _, agente, reloj = vps
    tid = trabajos.crear(conn, "enviar_dm", {}, reloj(), trabajos.PLAZO_DM)
    agente.pedir()
    assert agente.devolver(tid, resultado) == 400
    assert trabajos.leer(conn, tid)["estado"] == "entregado"


def test_parada_sin_sin_enviar_se_guarda_como_quiza_enviada(conn, vps):
    _, agente, reloj = vps
    tid = trabajos.crear(conn, "enviar_dm", {}, reloj(), trabajos.PLAZO_DM)
    agente.pedir()
    assert agente.devolver(tid, {"error": "parada", "clase": "rarisima", "detalle": "z" * 2000}) == 200
    r = json.loads(trabajos.leer(conn, tid)["resultado"])
    assert r == {"error": "parada", "clase": "desconocido", "sin_enviar": False, "detalle": "z" * 500}


def test_cuerpo_de_mas_de_2_mb_es_413(conn, vps):
    cliente, agente, reloj = vps
    tid = trabajos.crear(conn, "leer_bandeja", {}, reloj(), trabajos.PLAZO_LECTURA)
    agente.pedir()
    grande = json.dumps({"resultado": {"ok": True, "relleno": "a" * (api.MAX_CUERPO + 10)}}).encode()
    r = cliente.post(f"/api/perfil/trabajo/{tid}", headers={**agente._cabeceras(), "Content-Type": "application/json"},
                     content=grande)
    assert r.status_code == 413
    assert trabajos.leer(conn, tid)["estado"] == "entregado"
    # Sin Content-Length (por trozos) también se corta.
    r = cliente.post(f"/api/perfil/trabajo/{tid}", headers=agente._cabeceras(), content=iter([grande]))
    assert r.status_code == 413


def test_limite_de_peticiones_por_ip(conn, vps, monkeypatch):
    cliente, agente, _ = vps
    monkeypatch.setattr(api.limite_api, "maximo", 3)
    codigos = [cliente.get("/api/perfil/trabajo", headers=agente._cabeceras()).status_code for _ in range(4)]
    assert codigos == [204, 204, 204, 429]


# ---------------------------------------------------------------- latido, versiones y captura


def test_latido_se_guarda_y_contesta_lo_que_espera_el_agente(conn, vps):
    _, agente, reloj = vps
    config.guardar(conn, "perfil_cuenta_id", "100200300")
    r = agente.latido()
    assert r["version_minima"] == "2.0.0" and r["actualizar"] is False and r["cuenta_id"] == "100200300"  # Plan 2.0
    lat = computadora.ultimo_latido(conn)
    assert lat["version"] == "2.0.0" and lat["internet"] is True and lat["recibido_en"] == iso(reloj())
    assert conn.execute("SELECT ultimo_latido FROM estado_bot WHERE id = 2").fetchone()[0] == iso(reloj())
    assert conn.execute("SELECT modo FROM estado_bot WHERE id = 2").fetchone()[0] == "sin_computadora"  # no lo toca


def test_latido_con_datos_raros_no_rompe_nada(conn, vps):
    cliente, agente, _ = vps
    r = cliente.post("/api/perfil/latido", headers=agente._cabeceras(),
                     json={"version": "x" * 500, "sistema": ["no"], "disco_libre_gb": "mucho", "cuenta": "abc",
                           "trabajo_en_curso": True, "internet": "si"})
    assert r.status_code == 200
    lat = computadora.ultimo_latido(conn)
    assert len(lat["version"]) == 30 and lat["sistema"] is None and lat["disco_libre_gb"] is None
    assert lat["cuenta"] is None and lat["trabajo_en_curso"] is None and lat["internet"] is None


def test_agente_viejo_solo_recibe_el_trabajo_de_actualizarse(conn, vps):
    _, agente, reloj = vps
    config.guardar(conn, "perfil_version_minima_agente", "0.2.0")
    agente.version = "0.1.0"
    assert agente.latido()["actualizar"] is True
    trabajos.crear(conn, "enviar_dm", {}, reloj(), trabajos.PLAZO_DM)
    assert agente.pedir() is None
    tid = trabajos.crear(conn, "actualizar", {"url": "/api/perfil/actualizacion", "sha256": "0" * 64}, reloj(),
                         trabajos.PLAZO_LECTURA)
    assert agente.pedir()["id"] == tid
    assert computadora.estado(conn, reloj()) == "actualizar"


def test_actualizacion_solo_con_un_trabajo_en_curso(conn, vps):
    cliente, agente, reloj = vps
    assert cliente.get("/api/perfil/actualizacion", headers=agente._cabeceras()).status_code == 404
    zip_ = api.ruta_zip()
    zip_.parent.mkdir(parents=True)
    zip_.write_bytes(b"PK\x03\x04 version nueva")
    tid = api.encargar_actualizacion(conn, reloj())
    datos = json.loads(trabajos.leer(conn, tid)["datos"])
    assert datos["url"] == "/api/perfil/actualizacion" and datos["sha256"] == api.sha256_de(zip_)
    r = cliente.get("/api/perfil/actualizacion", headers=agente._cabeceras())
    assert r.status_code == 200 and r.content == zip_.read_bytes() and r.headers["X-SHA256"] == datos["sha256"]


def test_captura_borrosa_se_guarda_solo_si_es_png(conn, vps):
    cliente, agente, reloj = vps
    tid = trabajos.crear(conn, "enviar_dm", {}, reloj(), trabajos.PLAZO_DM)
    cab = {**agente._cabeceras(), "Content-Type": "image/png"}
    assert cliente.post(f"/api/perfil/trabajo/{tid}/captura", headers=cab, content=b"GIF89a").status_code == 400
    assert cliente.post("/api/perfil/trabajo/999/captura", headers=cab, content=api.PNG + b"x").status_code == 404
    assert cliente.post(f"/api/perfil/trabajo/{tid}/captura", headers=cab, content=api.PNG + b"datos").status_code == 200
    ruta = conn.execute("SELECT captura FROM eventos WHERE tipo = 'perfil_captura'").fetchone()[0]
    assert Path(ruta).read_bytes() == api.PNG + b"datos"
    assert os.stat(ruta).st_mode & 0o077 == 0


# ---------------------------------------------------------------- dentro del panel


@pytest.fixture
def panel(conn):
    (config.carpeta_datos() / ".env").write_text("PANEL_CONTRASENA=clave-panel\n", encoding="utf-8")
    c = TestClient(crear_app(), base_url="http://127.0.0.1")
    assert c.post("/entrar", data={"contrasena": "clave-panel", "usuario": ""}, follow_redirects=False).status_code == 303
    return c


def test_la_api_no_pide_login_del_panel_ni_origin(conn):
    api.limite_api.vaciar()
    c = TestClient(crear_app(), base_url="http://127.0.0.1")
    r = c.post("/api/perfil/latido", json={"version": "0.1.0"}, headers={"Origin": "https://otra.web"},
               follow_redirects=False)
    assert r.status_code == 401  # su propio token, no la redirección al login (303) ni el rechazo de Origin (403)


def test_la_api_respeta_la_direccion_del_panel(conn):
    c = TestClient(crear_app(), base_url="http://203.0.113.9")
    assert c.post("/api/perfil/latido", json={}).status_code == 400


def test_vincular_desde_el_panel_da_un_codigo_que_vale(conn, panel, monkeypatch):
    api.limite_api.vaciar()
    api.limite_alta.vaciar()
    r = panel.post("/admin/perfil/vincular")
    assert r.status_code == 200
    import re

    codigo = re.search(r"[A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4}", r.text).group(0)
    alta = panel.post("/api/perfil/alta", json={"codigo": codigo, "protocolo": 1, "version": "0.1.0"})
    assert alta.status_code == 200
    assert "Sin computadora (no da señales)" in panel.get("/admin/perfil").text
    assert panel.post("/admin/perfil/desvincular", follow_redirects=False).status_code == 303
    assert not vinculo.vinculada()


def test_equipo_no_puede_vincular(conn, panel):
    usuarios.crear(conn, "Beto", "equipo", "ClaveBeto9", datetime.now(UTC))
    c = TestClient(crear_app(), base_url="http://127.0.0.1")
    assert c.post("/entrar", data={"contrasena": "ClaveBeto9", "usuario": "Beto"}, follow_redirects=False).status_code \
        == 303
    assert c.post("/admin/perfil/vincular").status_code == 403
    assert c.get("/admin/perfil").status_code == 403
    assert not vinculo.codigo_vigente(conn, datetime.now(UTC))
