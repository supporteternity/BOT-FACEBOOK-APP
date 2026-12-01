"""Revisión independiente de P5 (1 dic): un test por defecto.

- D1: los botones de la Página («Apagar el bot», «Pausar»…) actuaban sobre el perfil si otra pestaña había elegido
  «Perfil» (la cookie es de todo el navegador). Sin `vista` en el formulario, ahora es la Página, como antes de P5.
- D2: Caddy cortaba a 2 MB el zip de la versión nueva del agente (la app admite 50 MB).
- D3: Salud (y el latido al central) mezclaba los dos canales; con el perfil apagado enseñaba su modo viejo.
- D4: `es_equipo` saltaba a un desconocido del perfil cuyo alias coincidía con un nombre del equipo.
- D5: un zip subido mientras se pedía actualizar cambiaba el archivo que el agente iba a bajar.
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from bot import config, reglas
from bot.perfil import api
from bot.ritmo import iso
from panel import admin
from tests.test_panel_computadora import _subir, _zip, entrar, vps  # noqa: F401 — fixtures
from tests.test_panel_perfil import dueno, perfil  # noqa: F401 — fixture

# ---------------------------------------------------------------- D1


@pytest.mark.parametrize("ruta, clave", [("/apagar", "apagado"), ("/pausar", "orden_pausa")])
def test_boton_de_la_pagina_con_la_cookie_en_perfil_toca_la_pagina(conn, dueno, ruta, clave):  # noqa: F811
    perfil(dueno)  # otra pestaña eligió «Perfil»
    dueno.post(ruta, data={}, follow_redirects=False)
    assert config.leer(conn, clave) is True
    assert config.leer(conn, f"perfil_{clave}") is False


def test_los_botones_de_inicio_de_la_pagina_dicen_su_canal(conn, dueno):  # noqa: F811
    html = dueno.get("/").text
    assert html.count('name="vista" value="pagina"') >= 2  # pausar/reanudar + apagar (y el selector)


# ---------------------------------------------------------------- D2


def test_caddy_deja_pasar_el_zip_del_agente_y_nada_mas_grande():
    texto = (Path(__file__).parents[1] / "despliegue" / "Caddyfile").read_text(encoding="utf-8")
    assert "@zip_agente path /admin/perfil/actualizacion" in texto
    assert "max_size 51MB" in texto and "max_size 2MB" in texto
    assert api.MAX_ZIP < 51 * 1024 * 1024


# ---------------------------------------------------------------- D3


def test_salud_cuenta_solo_la_pagina_y_respeta_el_perfil_apagado(conn):
    ahora = datetime.now(UTC)
    with conn:
        conn.execute("INSERT INTO publicaciones (id, primera_vez, plataforma) VALUES ('perfil:1', ?, 'facebook_perfil')",
                     (iso(ahora),))
        conn.execute("INSERT INTO comentarios (id, post_id, user_id, plataforma, recibido_en, actualizado_en, estado) "
                     "VALUES ('perfil:c1', 'perfil:1', 'perfil:5', 'facebook_perfil', ?, ?, 'pendiente')",
                     (iso(ahora), iso(ahora)))
        conn.execute("INSERT INTO acciones (tipo, resultado, hecho_en, plataforma) VALUES ('dm', 'ok', ?, "
                     "'facebook_perfil')", (iso(ahora - timedelta(minutes=5)),))
        conn.execute("UPDATE estado_bot SET modo = 'activo' WHERE id = 2")
    config.guardar(conn, "perfil_apagado", True)
    s = admin.salud(conn, ahora)
    assert (s["cola"], s["dm_24h"], s["acciones_24h"]) == (0, 0, 0)
    assert s["perfil"]["modo"] == "apagado"


# ---------------------------------------------------------------- D4


def test_un_nombre_del_equipo_no_salta_a_un_alias_del_perfil_igual():
    assert not reglas.es_equipo("perfil:u:salvaje", "Pepe Pérez", ["Salvaje"])


@pytest.mark.parametrize("entrada", ["@salvaje", "perfil:u:salvaje", "u:salvaje"])
def test_el_alias_con_prefijo_si_es_del_equipo(entrada):
    assert reglas.es_equipo("perfil:u:salvaje", "Pepe Pérez", [entrada])


@pytest.mark.parametrize("uid, entrada", [("perfil:123456", "123456"), ("perfil:123456", "perfil:123456"),
                                          ("perfil:u:ana.lopez", "ana.lopez")])
def test_numeros_y_alias_con_punto_siguen_valiendo(uid, entrada):
    assert reglas.es_equipo(uid, "Otra Persona", [entrada])


def test_el_nombre_visible_sigue_valiendo_en_el_perfil():
    assert reglas.es_equipo("perfil:u:xyz", "Salvaje", ["Salvaje"])


# ---------------------------------------------------------------- D5


def test_si_se_pide_actualizar_mientras_sube_el_zip_no_se_cambia(conn, vps, entrar, monkeypatch):  # noqa: F811
    c = entrar("soporte")
    primero = _zip()
    _subir(c, primero)
    original = api.guardar_zip

    def con_actualizar_a_medias(fuente, nombre, momento, en_uso=None):
        c.post("/admin/perfil/actualizar")  # otra pestaña, mientras se escribe el archivo
        return original(fuente, nombre, momento, en_uso)

    monkeypatch.setattr(api, "guardar_zip", con_actualizar_a_medias)
    r = _subir(c, _zip({"otro.txt": b"y"}))
    assert r.status_code == 400 and "se pidió una actualización" in r.text
    assert api.ruta_zip().read_bytes() == primero


def test_tras_una_actualizacion_hecha_no_se_cambia_el_zip_enseguida(conn, vps, entrar):  # noqa: F811
    c = entrar("soporte")
    primero = _zip()
    _subir(c, primero)
    c.post("/admin/perfil/actualizar")
    conn.execute("UPDATE trabajos_perfil SET estado = 'hecho' WHERE tipo = 'actualizar'")
    conn.commit()
    r = _subir(c, _zip({"otro.txt": b"y"}))
    assert r.headers["location"].endswith("hecho=actualizar_ya")
    assert api.ruta_zip().read_bytes() == primero
