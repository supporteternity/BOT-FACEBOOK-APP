"""Auditoría del perfil, lado del agente (CONTRATOS §15, decisiones del usuario del 7 dic).

1. Respuestas propias con alias (la parte sin navegador: qué enlace de autor es de la cuenta y la caché del alias).
2. Sin internet en la computadora: el latido lo dice y el trabajo vuelve como `no_empezado`.
3. La ventana de inicio de sesión se da por cerrada cuando no le queda ninguna pestaña; el hilo del latido no muere.
4. `base_id`: el diario va ligado a la base del VPS.
11. Margen antes de pulsar Intro: 60 s en DM y mensaje, 45 s en respuesta.
Nada sale a internet (vps_falso, transportes falsos).
"""

from __future__ import annotations

import json
import os
import threading

import pytest
from vps_falso import VpsFalso

from bot.agente import bucle, sesion, trabajos
from bot.agente.bucle import Agente
from bot.agente.diario import Diario
from bot.agente.pantallas import ErrorPantalla
from bot.agente.pantallas import comentarios as com

from test_agente import DM, EjecutorFalso, Reloj, dm_ok


@pytest.fixture
def carpeta(tmp_path, monkeypatch):
    monkeypatch.setenv("BOT_FB_AGENTE_DATOS", str(tmp_path / "agente"))
    return tmp_path / "agente"


@pytest.fixture
def vps():
    return VpsFalso()


class Internet:
    def __init__(self, hay: bool = True):
        self.hay, self.veces = hay, 0

    def __call__(self) -> bool:
        self.veces += 1
        return self.hay


def hacer_agente(vps, carpeta, guion=None, internet=None, reloj=None):
    reloj = reloj or Reloj()
    ej = EjecutorFalso(guion, reloj)
    ag = Agente(vps.cliente(), ej, Diario(carpeta), reloj=reloj, hay_internet=internet or Internet())
    return ag, ej


# ---------------------------------------------------------------- 1. alias (sin navegador)

B = "https://www.facebook.com"
PERMA = f"{B}/5?comment_id=9200&reply_comment_id=9201"


@pytest.mark.parametrize("enlaces, alias, esperado", [
    ([f"{B}/profile.php?id=100", PERMA], None, True),  # por número: siempre se sabe
    ([f"{B}/profile.php?id=111", PERMA], None, False),  # otra persona, por número
    ([f"{B}/salvaje.oficial", PERMA], "salvaje.oficial", True),
    ([f"{B}/Salvaje.Oficial/?comment_id=Y29tbWVudDo5MjAx&__cft__[0]=x", PERMA], "salvaje.oficial", True),
    ([f"{B}/ana.lopez", PERMA], "salvaje.oficial", False),  # alias de otra persona
    ([f"{B}/ana.lopez", PERMA], "", False),  # la cuenta no tiene alias: un alias nunca es ella
    ([f"{B}/ana.lopez", PERMA], None, None),  # alias de la cuenta desconocido: no se sabe
    ([f"{B}/salvaje.oficial", PERMA], None, None),
    ([PERMA], None, False),  # el enlace permanente de la respuesta no es un autor
    ([f"{B}/people/Ana-Lopez/111/", PERMA], None, False),
    ([f"{B}/people/Salvaje/100/", PERMA], None, True),
])
def test_quien_es_el_autor_de_una_respuesta(enlaces, alias, esperado):
    assert com._es_de_cuenta(enlaces, "100", alias) is esperado


def _art(autor: str, rid: str, texto: str = "Ya te lo mandé, revisa tus mensajes") -> dict:
    return {"i": 0, "enlaces": [autor, f"{B}/5?comment_id=9200&reply_comment_id={rid}"],
            "perma": [f"{B}/5?comment_id=9200&reply_comment_id={rid}"], "texto": texto, "dentro": True}


class CtxFalso:
    """Lo justo para `_buscar_propia` sin navegador: los artículos que hay bajo el comentario."""

    cuenta_id = "100"

    def __init__(self, arts):
        self.arts = arts
        self.pagina = self

    def wait_for_timeout(self, _ms):
        pass


@pytest.fixture
def respuestas(monkeypatch):
    def poner(arts):
        ctx = CtxFalso([{"i": 0, "enlaces": [f"{B}/5?comment_id=9200"], "perma": [f"{B}/5?comment_id=9200"],
                         "texto": "info", "dentro": False}] + arts)
        monkeypatch.setattr(com, "_abrir_comentario", lambda *a: None)
        monkeypatch.setattr(com, "_desplegar", lambda *a: True)
        monkeypatch.setattr(com, "articulos", lambda c: c.arts)
        monkeypatch.setattr(com, "ESPERA_CARGA_MS", 0)
        return ctx
    return poner


def test_ya_respondido_con_alias_conocido_desconocido_y_sin_respuestas(respuestas, monkeypatch):
    monkeypatch.setattr(com, "_articulo_de", lambda ctx, cid: None)
    ctx = respuestas([_art(f"{B}/salvaje.oficial", "9201")])
    assert com.ya_respondido(ctx, f"{B}/5", "9200", "salvaje.oficial") is True
    assert com.ya_respondido(ctx, f"{B}/5", "9200", None) is None  # sin saber el alias, nunca False
    assert com.ya_respondido(ctx, f"{B}/5", "9200", "") is False
    ctx = respuestas([_art(f"{B}/profile.php?id=111", "9201")])
    assert com.ya_respondido(ctx, f"{B}/5", "9200", None) is False  # solo respuestas con número: se sabe
    ctx = respuestas([])
    assert com.ya_respondido(ctx, f"{B}/5", "9200", None) is False


def test_responder_plan_b_no_confirma_con_alias_desconocido(respuestas, monkeypatch):
    monkeypatch.setattr(com, "_articulo_de", lambda ctx, cid: None)
    ctx = respuestas([_art(f"{B}/salvaje.oficial", "9201", "Ya te lo mandé")])
    assert com._buscar_propia(ctx, f"{B}/5", "9200", None, "Ya te lo mandé") == (None, True)
    assert com._buscar_propia(ctx, f"{B}/5", "9200", "salvaje.oficial", "Ya te lo mandé") == ("9201", False)


def test_alias_de_la_url_final_del_perfil():
    from bot.agente.pantallas import perfil

    assert perfil.alias_de_url(f"{B}/salvaje.oficial", "100") == "salvaje.oficial"
    assert perfil.alias_de_url(f"{B}/salvaje.oficial/", "100") == "salvaje.oficial"
    assert perfil.alias_de_url(f"{B}/profile.php?id=100", "100") == ""  # sin alias
    assert perfil.alias_de_url(f"{B}/login/?next=x", "100") is None  # no se sabe
    assert perfil.alias_de_url(f"{B}/checkpoint/1/", "100") is None
    assert perfil.alias_de_url(f"{B}/profile.php?id=999", "100") is None
    assert perfil.alias_de_url("https://otro.test/salvaje", "100") is None


class NavFalso:
    def __init__(self):
        self.pagina = None

    def cookie(self, nombre, url=""):
        return "100" if nombre == "c_user" else None


def test_alias_propio_se_guarda_en_la_carpeta_del_agente(tmp_path, monkeypatch):
    pytest.importorskip("playwright.sync_api")
    from bot.agente.pantallas import facebook, perfil

    resoluciones = []

    def resolver(ctx, numero):
        resoluciones.append(numero)
        return "salvaje.oficial"

    monkeypatch.setattr(perfil, "alias_de_cuenta", resolver)
    monkeypatch.setattr(facebook.PantallasFacebook, "contexto", lambda self, *a: object())
    p = facebook.PantallasFacebook(NavFalso(), carpeta=tmp_path)
    p.cuenta_id = "100"
    assert p.alias_propio() == "salvaje.oficial"
    assert p.alias_propio() == "salvaje.oficial"
    assert resoluciones == ["100"]  # una sola vez
    guardado = json.loads((tmp_path / facebook.ARCHIVO_ALIAS).read_text(encoding="utf-8"))
    assert guardado["cuenta"] == "100" and guardado["alias"] == "salvaje.oficial"
    # Otro proceso (reinicio del agente): lo lee del archivo, no vuelve a abrir el perfil.
    p2 = facebook.PantallasFacebook(NavFalso(), carpeta=tmp_path)
    p2.cuenta_id = "100"
    assert p2.alias_propio() == "salvaje.oficial" and resoluciones == ["100"]
    # Otra cuenta: se vuelve a averiguar.
    p2.cuenta_id = "200"
    assert p2.alias_propio() == "salvaje.oficial" and resoluciones == ["100", "200"]


def test_alias_propio_que_no_se_pudo_averiguar_no_se_guarda(tmp_path, monkeypatch):
    pytest.importorskip("playwright.sync_api")
    from bot.agente.pantallas import facebook, perfil

    monkeypatch.setattr(perfil, "alias_de_cuenta", lambda ctx, numero: None)
    monkeypatch.setattr(facebook.PantallasFacebook, "contexto", lambda self, *a: object())
    p = facebook.PantallasFacebook(NavFalso(), carpeta=tmp_path)
    p.cuenta_id = "100"
    assert p.alias_propio() is None
    assert not (tmp_path / facebook.ARCHIVO_ALIAS).exists()


def test_el_alias_que_manda_el_vps_manda(tmp_path, monkeypatch):
    pytest.importorskip("playwright.sync_api")
    from bot.agente.pantallas import facebook, perfil

    monkeypatch.setattr(perfil, "alias_de_cuenta", lambda ctx, numero: pytest.fail("no hace falta averiguarlo"))
    llamadas = []
    monkeypatch.setattr(facebook.comentarios, "ya_respondido",
                        lambda ctx, url, cid, alias: llamadas.append(alias) or True)
    monkeypatch.setattr(facebook.PantallasFacebook, "contexto", lambda self, *a: object())
    p = facebook.PantallasFacebook(NavFalso(), carpeta=tmp_path)
    assert p.ya_respondido(f"{B}/5", "9200", "Salvaje.Oficial") is True
    assert llamadas == ["Salvaje.Oficial"]


# ---------------------------------------------------------------- 2. sin internet


@pytest.mark.parametrize("mensaje", [
    "Page.goto: net::ERR_INTERNET_DISCONNECTED at https://www.facebook.com/5",
    "Page.goto: net::ERR_NAME_NOT_RESOLVED at https://www.facebook.com/messages/t/111",
    "Page.goto: Timeout 20000ms exceeded.\nCall log:\n  - navigating to \"https://www.facebook.com/5\"",
])
def test_sin_internet_al_navegar_el_trabajo_es_no_empezado(vps, carpeta, mensaje):
    internet = Internet(False)

    def sin_red(t, pulsar):
        raise RuntimeError(mensaje)

    ag, _ = hacer_agente(vps, carpeta, {"enviar_dm": sin_red}, internet=internet)
    vps.encargar(1, "enviar_dm", DM)
    assert ag.vuelta() == "sin_internet"
    assert vps.resultados[1]["error"] == "no_empezado"
    assert internet.veces == 1 and ag.sin_internet is True
    assert ag.espera() == bucle.ESPERA_SIN_INTERNET_S
    assert bucle.datos_latido(ag, carpeta)["internet"] is False


def test_fallo_de_red_con_internet_sigue_siendo_antes_de_enviar(vps, carpeta):
    def sin_red(t, pulsar):
        raise RuntimeError("Page.goto: net::ERR_CONNECTION_RESET at https://www.facebook.com/5")

    ag, _ = hacer_agente(vps, carpeta, {"enviar_dm": sin_red}, internet=Internet(True))
    vps.encargar(1, "enviar_dm", DM)
    assert ag.vuelta() == "antes_de_enviar"
    assert ag.sin_internet is False


def test_sin_internet_tras_pulsar_sigue_siendo_tras_enviar(vps, carpeta):
    def corte(t, pulsar):
        pulsar()
        raise RuntimeError("net::ERR_INTERNET_DISCONNECTED")

    ag, _ = hacer_agente(vps, carpeta, {"enviar_dm": corte}, internet=Internet(False))
    vps.encargar(1, "enviar_dm", DM)
    ag.vuelta()
    assert vps.resultados[1]["error"] == "tras_enviar"  # pudo salir: nunca se dice otra cosa
    assert ag.sin_internet is True


def test_un_error_de_pantalla_que_no_es_de_red_no_mira_internet(vps, carpeta):
    internet = Internet(False)

    def falla(t, pulsar):
        raise ErrorPantalla("No aparece «Responder»")

    ag, _ = hacer_agente(vps, carpeta, {"responder": falla}, internet=internet)
    vps.encargar(1, "responder", {})
    assert ag.vuelta() == "antes_de_enviar" and internet.veces == 0


def test_el_panel_local_contesta_pero_no_hay_internet_y_el_latido_lo_dice(vps, carpeta):
    """El panel está en 127.0.0.1: que conteste no dice nada de internet. El latido lo mira cada vez."""
    internet = Internet(False)
    ag, _ = hacer_agente(vps, carpeta, internet=internet)
    assert ag.vuelta() == "sin_trabajo"
    bucle.latir(vps.cliente(), ag, carpeta)
    assert vps.latidos[-1]["internet"] is False
    internet.hay = True
    bucle.latir(vps.cliente(), ag, carpeta)
    assert vps.latidos[-1]["internet"] is True


def test_un_trabajo_ok_quita_el_sin_internet(vps, carpeta):
    ag, _ = hacer_agente(vps, carpeta, {"enviar_dm": dm_ok})
    ag.sin_internet = True
    vps.encargar(1, "enviar_dm", DM)
    assert ag.vuelta() == "ok" and ag.sin_internet is False


# ---------------------------------------------------------------- 3. ventana de inicio de sesión y latidos


@pytest.fixture
def perfil(tmp_path, monkeypatch):
    from bot.agente import navegador

    p = tmp_path / "perfil"
    p.mkdir()
    monkeypatch.setenv("BOT_FB_AGENTE_DATOS", str(tmp_path / "datos"))
    monkeypatch.setattr(navegador, "carpeta_perfil", lambda: p)
    sesion.archivo_pid().write_text(str(os.getpid()), encoding="utf-8")  # un proceso vivo
    return p


def _puerto(perfil, puerto=9333):
    (perfil / "DevToolsActivePort").write_text(f"{puerto}\n/devtools/browser/abc\n", encoding="utf-8")


def test_ventana_sin_pestanas_cuenta_como_cerrada(perfil):
    _puerto(perfil)
    assert sesion.ventana_abierta(lista=lambda puerto: [{"type": "service_worker"}]) is False
    assert sesion.ventana_abierta(lista=lambda puerto: []) is False
    assert sesion.ventana_abierta(lista=lambda puerto: [{"type": "page", "url": URL_LOGIN}]) is True


URL_LOGIN = "https://www.facebook.com/login"


def test_ventana_sin_poder_contar_pestanas_sigue_por_el_proceso(perfil):
    assert sesion.ventana_abierta(lista=lambda puerto: pytest.fail("sin puerto no se pregunta")) is True
    _puerto(perfil)

    def caido(puerto):
        raise OSError("no contesta")

    assert sesion.ventana_abierta(lista=caido) is True  # no se sabe: se respeta la ventana
    sesion.archivo_pid().write_text("999999999", encoding="utf-8")  # proceso muerto
    assert sesion.ventana_abierta(lista=lambda puerto: [{"type": "page"}]) is False


def test_solo_se_cierra_el_chrome_de_sesion_si_dijo_que_no_tiene_pestanas(perfil, monkeypatch):
    cerradas = []
    monkeypatch.setattr(sesion, "cerrar_ventana", lambda espera_s=20: cerradas.append(True) or True)
    assert sesion.cerrar_si_sin_pestanas(lista=lambda p: []) is False  # sin puerto: no se sabe si es él
    _puerto(perfil)
    assert sesion.cerrar_si_sin_pestanas(lista=lambda p: [{"type": "page"}]) is False
    assert cerradas == []
    assert sesion.cerrar_si_sin_pestanas(lista=lambda p: []) is True and cerradas == [True]


def test_la_ventana_de_sesion_se_abre_con_puerto_de_depuracion_local(perfil, monkeypatch, tmp_path):
    import subprocess

    from bot.agente import navegador

    monkeypatch.setattr(sesion, "_traer_al_frente", lambda: None)
    monkeypatch.setattr(navegador, "ruta_chrome", lambda: tmp_path / "chrome")
    sesion.archivo_pid().unlink()
    _puerto(perfil)  # uno viejo de otra vez: se borra antes de abrir
    ordenes = []

    class Proc:
        pid = 777

    def popen(orden, **_):
        ordenes.append(orden)
        return Proc()

    sesion.abrir_ventana(popen=popen, run=lambda *a, **k: subprocess.CompletedProcess(a, 0, "", ""), mac=False)
    assert "--remote-debugging-port=0" in ordenes[0]
    assert not (perfil / "DevToolsActivePort").exists()


def test_el_ejecutor_cierra_el_chrome_de_sesion_sin_pestanas_y_sigue(monkeypatch, tmp_path):
    from bot.agente.ejecutor import Ejecutor

    cerradas = []
    monkeypatch.setattr(sesion, "ventana_abierta", lambda: False)
    monkeypatch.setattr(sesion, "cerrar_si_sin_pestanas", lambda: cerradas.append(True) or True)

    class P:
        cuenta_id = ""

    ej = Ejecutor(abrir_pantallas=P, carpeta=tmp_path)
    ej.sesion_abierta = True
    assert isinstance(ej._p(), P)
    assert cerradas == [True] and ej.sesion_abierta is False


def test_el_latido_dice_ventana_cerrada_cuando_ya_no_tiene_pestanas(vps, carpeta, monkeypatch):
    ag, ej = hacer_agente(vps, carpeta)
    ej.sesion_abierta = True
    monkeypatch.setattr(sesion, "ventana_abierta", lambda: False)
    assert bucle.datos_latido(ag, carpeta)["ventana_sesion"] is False
    monkeypatch.setattr(sesion, "ventana_abierta", lambda: True)
    assert bucle.datos_latido(ag, carpeta)["ventana_sesion"] is True


def test_el_hilo_del_latido_sobrevive_a_un_error(vps, carpeta, monkeypatch):
    ag, _ = hacer_agente(vps, carpeta)
    veces = []
    parar = threading.Event()

    def latir(cliente, agente, carpeta_):
        veces.append(1)
        if len(veces) == 1:
            raise RuntimeError("algo raro")
        parar.set()

    monkeypatch.setattr(bucle, "latir", latir)
    hilo = bucle.empezar_latidos(vps.cliente, ag, carpeta, parar, cada=0.01)
    hilo.join(5)
    assert not hilo.is_alive() and len(veces) == 2


# ---------------------------------------------------------------- 4. base_id


def _con_base(base, tid=1, tipo="enviar_dm", datos=None):
    return {"id": tid, "tipo": tipo, "datos": datos or DM, "quedan_s": 175.0, "base_id": base}


def test_otra_base_empieza_un_diario_nuevo(vps, carpeta):
    ag, ej = hacer_agente(vps, carpeta, {"enviar_dm": dm_ok})
    vps.pendientes.append(_con_base("base-aaaaaaaa"))
    assert ag.vuelta() == "ok"
    vps.pendientes.append(_con_base("base-aaaaaaaa"))  # misma base, mismo id: nunca se repite
    assert ag.vuelta() == "ya_empezado"
    vps.pendientes.append(_con_base("base-bbbbbbbb"))  # base restaurada o nueva: el id 1 es otro trabajo
    assert ag.vuelta() == "ok"
    assert ej.llamadas == [1, 1] and ej.pulsaciones == [1, 1]
    # Y tras reiniciar el agente sigue ligado a la base nueva.
    d = Diario(carpeta)
    assert d.base == "base-bbbbbbbb" and d.ya_empezado(1)


def test_el_diario_viejo_se_guarda_aparte(vps, carpeta):
    ag, _ = hacer_agente(vps, carpeta, {"enviar_dm": dm_ok})
    vps.pendientes.append(_con_base("base-aaaaaaaa"))
    ag.vuelta()
    vps.pendientes.append(_con_base("base-bbbbbbbb", tid=2))
    ag.vuelta()
    viejos = [p for p in carpeta.iterdir() if p.name.startswith("diario-") and p.suffix == ".jsonl"]
    assert len(viejos) == 1 and '"id": 1' in viejos[0].read_text(encoding="utf-8")
    assert not Diario(carpeta).ya_empezado(1)


def test_los_resultados_de_otra_base_no_se_mandan(vps, carpeta, monkeypatch):
    ag, _ = hacer_agente(vps, carpeta, {"enviar_dm": dm_ok})
    vps.pendientes.append(_con_base("base-aaaaaaaa"))
    vps.fallar_resultados = True
    ag.vuelta()  # el resultado del 1 se queda sin entregar
    vps.fallar_resultados = False
    ag.diario.nueva_base("base-bbbbbbbb")
    assert ag.diario.sin_entregar() == []


def test_trabajo_sin_base_id_se_porta_como_antes(vps, carpeta):
    ag, ej = hacer_agente(vps, carpeta, {"enviar_dm": dm_ok})
    vps.pendientes.append(_con_base("base-aaaaaaaa"))
    ag.vuelta()
    vps.encargar(1, "enviar_dm", DM)  # sin base_id (VPS viejo)
    assert ag.vuelta() == "ya_empezado"
    assert Diario(carpeta).base == "base-aaaaaaaa"


def test_diario_viejo_sin_base_adopta_la_primera_sin_borrar_nada(vps, carpeta):
    ag, ej = hacer_agente(vps, carpeta, {"enviar_dm": dm_ok})
    vps.encargar(1, "enviar_dm", DM)  # diario de antes, sin base
    ag.vuelta()
    vps.pendientes.append(_con_base("base-aaaaaaaa"))  # no se sabe si es la misma: lo conservador
    assert ag.vuelta() == "ya_empezado"
    assert Diario(carpeta).base == "base-aaaaaaaa"


def test_la_base_tambien_vale_dentro_de_datos(vps, carpeta):
    ag, ej = hacer_agente(vps, carpeta, {"enviar_dm": dm_ok})
    vps.pendientes.append(_con_base("base-aaaaaaaa"))
    ag.vuelta()
    vps.encargar(1, "enviar_dm", {**DM, "base_id": "base-bbbbbbbb"})
    assert ag.vuelta() == "ok"


@pytest.mark.parametrize("base", [5, "", "a b", "x" * 200, None, True])
def test_base_id_rara_se_ignora(base):
    assert trabajos.Trabajo.desde_json(_con_base(base)).base_id is None


def test_la_poda_del_diario_guarda_la_base(carpeta):
    d = Diario(carpeta, max_terminados=1)
    d.nueva_base("base-aaaaaaaa")
    for tid in (1, 2, 3):
        d.empezar(tid, "leer_bandeja")
        d.resultado(tid, trabajos.ok())
        d.entregado(tid)
    d2 = Diario(carpeta, max_terminados=1)  # poda al cargar
    assert d2.base == "base-aaaaaaaa" and d2.ya_empezado(2)


def test_el_vps_manda_la_base_id_en_cada_trabajo(conn, monkeypatch):
    from datetime import UTC, datetime

    from agente_falso import montar

    from bot.perfil import api, trabajos as tvps

    _, agente, reloj = montar(conn, monkeypatch, datetime(2026, 12, 7, 18, 0, tzinfo=UTC))
    tvps.crear(conn, "leer_bandeja", {"firmas": {}}, reloj(), tvps.PLAZO_LECTURA)
    tvps.crear(conn, "leer_bandeja", {"firmas": {}}, reloj(), tvps.PLAZO_LECTURA)
    t1, t2 = agente.pedir(), agente.pedir()
    assert t1["base_id"] and t1["base_id"] == t2["base_id"]
    assert t1["datos"] == {"firmas": {}}  # los datos del trabajo no cambian
    assert trabajos.Trabajo.desde_json(t1).base_id == t1["base_id"]
    fila = conn.execute("SELECT valor FROM telemetria WHERE clave = ?", (api.CLAVE_BASE_ID,)).fetchone()
    assert fila[0] == t1["base_id"]


# ---------------------------------------------------------------- 11. margen antes de pulsar Intro


@pytest.mark.parametrize("tipo, margen", [("enviar_dm", 60), ("enviar_mensaje", 60), ("responder", 45),
                                          ("leer_bandeja", trabajos.MARGEN_ANTES_DE_PULSAR_S)])
def test_margen_antes_de_pulsar_por_tipo(tipo, margen):
    assert trabajos.margen_antes_de_pulsar(tipo) == margen


@pytest.mark.parametrize("tipo, margen", [("enviar_dm", 60), ("enviar_mensaje", 60), ("responder", 45)])
def test_no_pulsa_intro_dentro_del_margen(vps, carpeta, tipo, margen):
    reloj = Reloj()

    def lento(t, pulsar):
        reloj.t += 100 - margen  # al ir a pulsar quedan justo `margen` segundos
        pulsar()
        return trabajos.ok()

    ag, ej = hacer_agente(vps, carpeta, {tipo: lento}, reloj=reloj)
    vps.encargar(1, tipo, DM, quedan_s=100)
    assert ag.vuelta() == "antes_de_enviar"
    assert ej.pulsaciones == []


@pytest.mark.parametrize("tipo, margen", [("enviar_dm", 60), ("responder", 45)])
def test_pulsa_con_un_poco_mas_del_margen(vps, carpeta, tipo, margen):
    reloj = Reloj()

    def lento(t, pulsar):
        reloj.t += 100 - margen - 1
        pulsar()
        return trabajos.ok()

    ag, ej = hacer_agente(vps, carpeta, {tipo: lento}, reloj=reloj)
    vps.encargar(1, tipo, DM, quedan_s=100)
    assert ag.vuelta() == "ok" and ej.pulsaciones == [1]


@pytest.mark.parametrize("tipo, quedan", [("enviar_dm", 79), ("responder", 64), ("leer_bandeja", 19)])
def test_sin_tiempo_para_llegar_al_margen_no_empieza(vps, carpeta, tipo, quedan):
    ag, ej = hacer_agente(vps, carpeta, reloj=Reloj())
    vps.encargar(1, tipo, DM, quedan_s=quedan)
    assert ag.vuelta() == "no_empezado" and ej.llamadas == []

