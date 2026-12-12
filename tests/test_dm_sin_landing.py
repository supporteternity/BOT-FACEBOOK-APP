"""CONTRATOS §17 (12 dic): un «Mensaje privado» sin {landing} frena al perfil. Que se vea en Inicio, que el editor no lo
deje guardar con la computadora vinculada y que el Registro no se llene del mismo aviso. Sin internet."""

import random
from datetime import timedelta

from canal_falso import CanalFalso, meter_perfil, perfil_activo
from conftest import AHORA
from test_panel_perfil import dueno, perfil, vincular  # noqa: F401 (fixture)

from bot import config, procesar, textos
from bot.canal import PERFIL

SIN = "Hola {nombre}, te escribo por tu comentario"
CON = "Hola {nombre}, aquí tienes la información: {landing}"
PASO = "Mensaje privado: añade {landing}"


def poner_dm(conn, *contenidos, activo=1):
    with conn:
        conn.execute("DELETE FROM textos WHERE tipo = 'dm'")
        for c in contenidos:
            conn.execute("INSERT INTO textos (tipo, contenido, activo) VALUES ('dm', ?, ?)", (c, activo))


def ids_dm(conn):
    return [f[0] for f in conn.execute("SELECT id FROM textos WHERE tipo = 'dm' ORDER BY id")]


# ---------------------------------------------------------------- 1. Inicio


def test_inicio_del_perfil_no_dice_trabajando_si_un_dm_no_lleva_landing(dueno, conn):  # noqa: F811
    poner_dm(conn, CON, SIN)
    html = perfil(dueno).get("/").text
    assert PASO in html and 'href="/textos#grupo-dm"' in html


def test_con_landing_en_todas_no_sale_el_paso(dueno, conn):  # noqa: F811
    poner_dm(conn, CON)
    assert PASO not in perfil(dueno).get("/").text


def test_una_version_desactivada_sin_landing_no_cuenta(dueno, conn):  # noqa: F811
    poner_dm(conn, CON)
    with conn:
        conn.execute("INSERT INTO textos (tipo, contenido, activo) VALUES ('dm', ?, 0)", (SIN,))
    assert PASO not in perfil(dueno).get("/").text


def test_la_pagina_no_pide_landing_en_el_dm(dueno, conn):  # noqa: F811
    poner_dm(conn, SIN)
    assert PASO not in dueno.get("/").text


# ---------------------------------------------------------------- 2. Editor


def test_vinculada_no_se_guarda_un_dm_activo_sin_landing(dueno, conn):  # noqa: F811
    vincular()
    poner_dm(conn, CON)
    tid = ids_dm(conn)[0]
    r = dueno.post(f"/textos/{tid}", data={"contenido": SIN, "activo": "1"}, follow_redirects=False)
    assert "error=landing" in r.headers["location"]
    assert conn.execute("SELECT contenido FROM textos WHERE id = ?", (tid,)).fetchone()[0] == CON
    assert "{landing}" in dueno.get("/textos?error=landing").text


def test_vinculada_no_se_crea_un_dm_sin_landing(dueno, conn):  # noqa: F811
    vincular()
    poner_dm(conn, CON)
    r = dueno.post("/textos/nuevo", data={"tipo": "dm", "contenido": SIN}, follow_redirects=False)
    assert "error=landing" in r.headers["location"]
    assert len(ids_dm(conn)) == 1


def test_vinculada_si_se_puede_desactivar_un_dm_sin_landing(dueno, conn):  # noqa: F811
    vincular()
    poner_dm(conn, SIN)
    tid = ids_dm(conn)[0]
    r = dueno.post(f"/textos/{tid}", data={"contenido": SIN, "activo": "0"}, follow_redirects=False)
    assert "error" not in r.headers["location"]
    assert conn.execute("SELECT activo FROM textos WHERE id = ?", (tid,)).fetchone()[0] == 0


def test_vinculada_con_landing_se_guarda(dueno, conn):  # noqa: F811
    vincular()
    poner_dm(conn, CON)
    tid = ids_dm(conn)[0]
    nuevo = CON + " ¡Gracias!"
    r = dueno.post(f"/textos/{tid}", data={"contenido": nuevo, "activo": "1"}, follow_redirects=False)
    assert "hecho=guardado" in r.headers["location"]
    assert conn.execute("SELECT contenido FROM textos WHERE id = ?", (tid,)).fetchone()[0] == nuevo


def test_sin_computadora_vinculada_se_guarda_como_antes(dueno, conn):  # noqa: F811
    poner_dm(conn, CON)
    tid = ids_dm(conn)[0]
    r = dueno.post(f"/textos/{tid}", data={"contenido": SIN, "activo": "1"}, follow_redirects=False)
    assert "hecho=guardado" in r.headers["location"]


# ---------------------------------------------------------------- 3. Registro


def falta_texto(conn):
    return conn.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'falta_texto' AND plataforma = ?",
                        (PERFIL.plataforma,)).fetchone()[0]


def test_el_aviso_falta_texto_sale_como_mucho_una_vez_al_dia(conn):
    textos.sembrar(conn)
    config.guardar(conn, "landing", "https://salvaje.com/clase")
    config.guardar(conn, "perfil_modo_prueba", False)
    perfil_activo(conn)
    poner_dm(conn, SIN)
    canal = CanalFalso()
    for i, minutos in enumerate((0, 15, 30, 60 * 23)):
        cid = meter_perfil(conn, i + 1)
        procesar.procesar_comentario(conn, canal, cid, AHORA + timedelta(minutes=minutos), random.Random(1),
                                     canal=PERFIL)
    assert falta_texto(conn) == 1
    cid = meter_perfil(conn, 9)
    procesar.procesar_comentario(conn, canal, cid, AHORA + timedelta(hours=24, minutes=1), random.Random(1),
                                 canal=PERFIL)
    assert falta_texto(conn) == 2
    assert canal.de("enviar_dm_comentario") == []


# ---------------------------------------------------------------- CONTRATOS §18, punto 2: desborde apagado


def test_inicio_avisa_si_el_desborde_del_perfil_esta_apagado(dueno, conn):  # noqa: F811
    config.guardar(conn, "perfil_desborde", False)
    html = perfil(dueno).get("/").text
    assert "Messenger: el perfil no manda la información" in html
    assert 'href="/ajustes?vista=perfil#desborde-perfil"' in html
    assert 'id="desborde-perfil"' in perfil(dueno).get("/ajustes?vista=perfil").text


def test_con_el_desborde_encendido_no_hay_aviso(dueno, conn):  # noqa: F811
    config.guardar(conn, "perfil_desborde", True)
    assert "Messenger: el perfil no manda la información" not in perfil(dueno).get("/").text


def test_el_aviso_es_solo_del_perfil(dueno, conn):  # noqa: F811
    config.guardar(conn, "desborde", False)
    assert "Messenger: el perfil no manda la información" not in dueno.get("/").text


# ---------------------------------------------------------------- CONTRATOS §19: ajustes compartidos en el perfil

COMPARTIDOS = {"landing": "https://salvaje.example/clase", "utm_campaign": "reels", "utm_source": "facebook",
               "palabras_clave": "ACADEMIA\nINFO", "palabras_ofensivas": "feo", "cuentas_equipo": "@ana.lopez",
               "emails_leads": "ventas@salvaje.example", "webhook_leads": "https://hooks.example/x"}
PERFIL_BASE = {"perfil_tope_diario_dm": "500", "perfil_desborde": "1", "perfil_tope_diario_desborde": "300",
               "perfil_modo_prueba": "1", "perfil_usuarios_prueba": "", "descanso_desde": "02:00",
               "descanso_hasta": "06:00", "perfil_zona": "America/Denver"}


def test_ajustes_del_perfil_ensenan_los_compartidos(dueno, conn):  # noqa: F811
    html = perfil(dueno).get("/ajustes?vista=perfil").text
    for campo in COMPARTIDOS:
        assert f'name="{campo}"' in html, campo
    assert 'id="landing"' in html


def test_guardar_desde_el_perfil_cambia_los_compartidos(dueno, conn):  # noqa: F811
    r = perfil(dueno).post("/ajustes/perfil", data={**PERFIL_BASE, **COMPARTIDOS})
    assert r.status_code == 200 and "Guardado" in r.text
    cfg = config.leer_todo(conn)
    assert cfg["landing"] == "https://salvaje.example/clase" and cfg["utm"]["utm_campaign"] == "reels"
    assert cfg["palabras_clave"] == ["ACADEMIA", "INFO"] and cfg["cuentas_equipo"] == ["ana.lopez"]
    assert cfg["emails_leads"] == ["ventas@salvaje.example"] and cfg["webhook_leads"] == "https://hooks.example/x"
    assert cfg["palabras_ofensivas"] == ["feo"]
    assert 'value="https://salvaje.example/clase"' in dueno.get("/ajustes?vista=pagina").text  # la Página lo ve


def test_landing_mala_desde_el_perfil_no_guarda_nada(dueno, conn):  # noqa: F811
    antes = config.leer(conn, "landing")
    r = perfil(dueno).post("/ajustes/perfil", data={**PERFIL_BASE, **COMPARTIDOS, "landing": "salvaje",
                                                    "perfil_modo_prueba": ""})
    assert r.status_code == 400 and "enlace de tu página tiene que ser completo" in r.text
    assert config.leer(conn, "landing") == antes and config.leer(conn, "perfil_modo_prueba") is True


def test_acortador_desde_el_perfil_avisa(dueno, conn):  # noqa: F811
    r = perfil(dueno).post("/ajustes/perfil", data={**PERFIL_BASE, **COMPARTIDOS, "landing": "https://bit.ly/abc"})
    assert r.status_code == 200 and "Ojo con el enlace" in r.text


def test_guardar_el_perfil_sin_los_campos_compartidos_no_los_borra(dueno, conn):  # noqa: F811
    config.guardar(conn, "landing", "https://salvaje.example/ya")
    config.guardar(conn, "palabras_clave", ["ACADEMIA"])
    r = perfil(dueno).post("/ajustes/perfil", data=PERFIL_BASE)
    assert r.status_code == 200
    assert config.leer(conn, "landing") == "https://salvaje.example/ya"
    assert config.leer(conn, "palabras_clave") == ["ACADEMIA"]


# ---------------------------------------------------------------- CONTRATOS §19: mensajes con palabras ofensivas

from bot.perfil import bandeja  # noqa: E402


def mensaje_perfil(conn, texto, numero="999"):
    bandeja.guardar(conn, {"chats": [{"numero": numero, "nombre": "X", "solicitud": True,
                                      "mensajes": [{"firma": "m1", "propio": False, "texto": texto}],
                                      "firma_ultima": "m1"}]}, AHORA)


def test_mensaje_ofensivo_no_recibe_informacion_ni_hace_lead(conn):
    config.guardar(conn, "palabras_ofensivas", ["idiota"])
    mensaje_perfil(conn, "Idiota, pásame lo de la academia, mi número es 801 555 1234")
    procesar.procesar_mensajes(conn, None, AHORA, canal=PERFIL)
    assert conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 0
    assert conn.execute("SELECT resultado FROM contactos WHERE user_id = 'perfil:999'").fetchone()[0] != \
        "info_pendiente"
    assert conn.execute("SELECT procesado FROM mensajes").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'mensaje_ofensivo'").fetchone()[0] == 1


def test_mensaje_sin_palabras_ofensivas_sigue_igual(conn):
    config.guardar(conn, "palabras_ofensivas", ["idiota"])
    mensaje_perfil(conn, "Hola, pásame lo de la academia")
    procesar.procesar_mensajes(conn, None, AHORA, canal=PERFIL)
    assert conn.execute("SELECT resultado FROM contactos WHERE user_id = 'perfil:999'").fetchone()[0] == \
        "info_pendiente"
