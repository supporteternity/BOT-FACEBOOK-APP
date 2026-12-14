"""Agente del perfil sin navegador (DISENO-PERFIL.md §2.7 y §7.2): un trabajo a la vez, margen, diario, VPS caído,
sin internet, y las reglas que protegen I1 e I2 en el lado de la computadora. Nada sale a internet (vps_falso)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from vps_falso import TOKEN, VpsFalso

from bot.agente import bucle, trabajos
from bot.agente import cliente as cliente_mod
from bot.agente.bucle import Agente
from bot.agente.diario import Diario, ErrorDiario
from bot.agente.ejecutor import NoEmpezado
from bot.agente.pantallas import (
    AvisoFacebook,
    ChatSinConfirmar,
    ErrorPantalla,
    NavegadorCerrado,
    NoDisponible,
)


class Reloj:
    def __init__(self):
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class EjecutorFalso:
    """Hace lo que diga `guion[tipo]`: una función (t, pulsar) → dict. `pulsar()` = pulsar Intro de verdad:
    llama a antes_de_pulsar y, si no lanza, apunta la pulsación."""

    def __init__(self, guion=None, reloj=None):
        self.guion = guion or {}
        self.llamadas: list[int] = []
        self.pulsaciones: list[int] = []
        self.cerrado = 0
        self.en_blanco_n = 0
        self.ultima_cuenta = "100"
        self.cuenta_id = ""
        self.sesion_abierta = False
        self.activos = 0
        self.reloj = reloj
        self.capturas: list[str] = []
        self.captura_png: str | None = None  # lo que devuelve `capturar` (None = sin navegador)

    def hacer(self, t, antes_de_pulsar):
        self.activos += 1
        assert self.activos == 1, "dos trabajos a la vez"
        self.llamadas.append(t.id)
        try:
            def pulsar():
                antes_de_pulsar()
                self.pulsaciones.append(t.id)

            accion = self.guion.get(t.tipo, lambda t, pulsar: trabajos.ok())
            return accion(t, pulsar)
        finally:
            self.activos -= 1

    def cerrar(self):
        self.cerrado += 1

    def en_blanco(self):
        self.en_blanco_n += 1

    def tras_trabajo(self):
        pass

    def capturar(self, nombre):
        self.capturas.append(nombre)
        return self.captura_png


def dm_ok(t, pulsar):
    pulsar()
    return trabajos.ok(recipient_id="perfil:111", message_id="f" * 32, ya_estaba=False)


@pytest.fixture
def carpeta(tmp_path, monkeypatch):
    monkeypatch.setenv("BOT_FB_AGENTE_DATOS", str(tmp_path / "agente"))
    return tmp_path / "agente"


@pytest.fixture
def vps():
    return VpsFalso()


def hacer_agente(vps, carpeta, guion=None, internet=True, reloj=None):
    reloj = reloj or Reloj()
    ej = EjecutorFalso(guion, reloj)
    ag = Agente(vps.cliente(), ej, Diario(carpeta), reloj=reloj, hay_internet=lambda: internet)
    return ag, ej


DM = {"numero": "111", "texto": "Hola Ana, mira https://x.test/?utm_content=perfil-5", "marca": "utm_content=perfil-5"}


# ---------------------------------------------------------------- lo normal


def test_un_dm_ok_se_entrega_y_queda_en_el_diario(vps, carpeta):
    ag, ej = hacer_agente(vps, carpeta, {"enviar_dm": dm_ok})
    vps.encargar(1, "enviar_dm", DM)
    assert ag.vuelta() == "ok"
    assert vps.resultados[1]["ok"] is True and vps.resultados[1]["recipient_id"] == "perfil:111"
    assert ej.pulsaciones == [1]
    d = Diario(carpeta)
    assert d.ya_empezado(1) and d.trabajos[1]["entregado"] and d.trabajos[1]["pulsado"]


def test_sin_trabajo_no_hace_nada(vps, carpeta):
    ag, ej = hacer_agente(vps, carpeta)
    assert ag.vuelta() == "sin_trabajo"
    assert ej.llamadas == [] and ag.espera() == 0


def test_un_trabajo_a_la_vez_en_orden(vps, carpeta):
    ag, ej = hacer_agente(vps, carpeta, {"enviar_dm": dm_ok})
    vps.encargar(1, "enviar_dm", DM)
    vps.encargar(2, "leer_bandeja", {})
    assert ag.vuelta() == "ok"
    assert ej.llamadas == [1]  # el segundo espera a la siguiente vuelta
    assert ag.vuelta() == "ok"
    assert ej.llamadas == [1, 2]


def test_cada_peticion_lleva_token_protocolo_y_version(vps, carpeta):
    ag, _ = hacer_agente(vps, carpeta, {"enviar_dm": dm_ok})
    vps.encargar(1, "enviar_dm", DM)
    ag.vuelta()
    for p in vps.peticiones:
        assert p.headers["authorization"] == f"Bearer {TOKEN}"
        assert p.headers["x-perfil-protocolo"] == "1" and p.headers["x-perfil-version"]
    cuerpo = json.loads(vps.peticiones[-1].content)
    assert cuerpo["protocolo"] == 1 and cuerpo["version"]


# ---------------------------------------------------------------- regla 3: margen


@pytest.mark.parametrize("quedan", [19.9, 5, 0, -3, None])
def test_poco_margen_no_empieza(vps, carpeta, quedan):
    ag, ej = hacer_agente(vps, carpeta, {"enviar_dm": dm_ok})
    vps.encargar(1, "enviar_dm", DM, quedan_s=quedan)
    assert ag.vuelta() == "no_empezado"
    assert ej.llamadas == [] and ej.pulsaciones == []
    assert vps.resultados[1]["error"] == "no_empezado"


def test_tipo_desconocido_no_empieza(vps, carpeta):
    ag, ej = hacer_agente(vps, carpeta)
    vps.encargar(1, "borrar_todo", {})
    assert ag.vuelta() == "no_empezado"
    assert ej.llamadas == []


def test_no_pulsa_si_el_plazo_vence_mientras_escribe(vps, carpeta):
    reloj = Reloj()

    def lento(t, pulsar):
        reloj.t += 30  # teclear tardó: quedan 85 − 30 = 55 s, menos que el margen de un DM (60 s, CONTRATOS §15.11)
        pulsar()
        return trabajos.ok()

    ag, ej = hacer_agente(vps, carpeta, {"enviar_dm": lento}, reloj=reloj)
    vps.encargar(1, "enviar_dm", DM, quedan_s=85)
    assert ag.vuelta() == "antes_de_enviar"
    assert ej.pulsaciones == []
    assert not Diario(carpeta).fue_pulsado(1)


# ---------------------------------------------------------------- regla 6: nunca se repite


def test_id_repetido_es_ya_empezado_sin_tocar_facebook(vps, carpeta):
    ag, ej = hacer_agente(vps, carpeta, {"enviar_dm": dm_ok})
    vps.encargar(1, "enviar_dm", DM)
    ag.vuelta()
    vps.encargar(1, "enviar_dm", DM)
    assert ag.vuelta() == "ya_empezado"
    assert ej.llamadas == [1] and ej.pulsaciones == [1]
    assert vps.repetidos == [(1, {"error": "ya_empezado"})]


def test_id_repetido_tras_reiniciar_el_agente(vps, carpeta):
    ag, _ = hacer_agente(vps, carpeta, {"enviar_dm": dm_ok})
    vps.encargar(7, "enviar_dm", DM)
    ag.vuelta()
    ag2, ej2 = hacer_agente(vps, carpeta, {"enviar_dm": dm_ok})  # otro proceso, mismo diario
    vps.encargar(7, "enviar_dm", DM)
    assert ag2.vuelta() == "ya_empezado"
    assert ej2.llamadas == []


def test_tras_enviar_nunca_se_reintenta(vps, carpeta):
    def corte(t, pulsar):
        pulsar()
        raise ErrorPantalla("se cayó la página tras pulsar Intro")

    ag, ej = hacer_agente(vps, carpeta, {"enviar_dm": corte})
    vps.encargar(3, "enviar_dm", DM)
    assert ag.vuelta() == "tras_enviar"
    vps.encargar(3, "enviar_dm", DM)  # el VPS (por error) lo manda otra vez
    assert ag.vuelta() == "ya_empezado"
    assert ej.pulsaciones == [3]


def test_si_el_diario_no_se_puede_escribir_no_se_empieza(vps, carpeta, monkeypatch):
    ag, ej = hacer_agente(vps, carpeta, {"enviar_dm": dm_ok})
    monkeypatch.setattr(ag.diario, "empezar", lambda *_: (_ for _ in ()).throw(ErrorDiario("disco lleno")))
    vps.encargar(1, "enviar_dm", DM)
    assert ag.vuelta() == "no_empezado"
    assert ej.llamadas == []


def test_si_no_se_puede_apuntar_pulsado_no_se_pulsa(vps, carpeta, monkeypatch):
    ag, ej = hacer_agente(vps, carpeta, {"enviar_dm": dm_ok})
    monkeypatch.setattr(ag.diario, "pulsado", lambda *_: (_ for _ in ()).throw(ErrorDiario("disco lleno")))
    vps.encargar(1, "enviar_dm", DM)
    assert ag.vuelta() == "antes_de_enviar"
    assert ej.pulsaciones == []


def test_una_lectura_nunca_puede_pulsar_intro(vps, carpeta):
    ag, ej = hacer_agente(vps, carpeta, {"leer_bandeja": dm_ok})
    vps.encargar(1, "leer_bandeja", {})
    assert ag.vuelta() == "antes_de_enviar"
    assert ej.pulsaciones == []


# ---------------------------------------------------------------- resultados según si se pulsó Intro


@pytest.mark.parametrize("excepcion, sin_pulsar", [
    (ErrorPantalla("no carga"), "antes_de_enviar"),
    (ChatSinConfirmar("chat de otra persona"), "chat_sin_confirmar"),
    (NoDisponible("comentario borrado"), "no_disponible"),
    (RuntimeError("Playwright: Timeout"), "antes_de_enviar"),
    (NoEmpezado("ventana de sesión abierta"), "no_empezado"),
])
def test_fallo_antes_de_pulsar(vps, carpeta, excepcion, sin_pulsar):
    def falla(t, pulsar):
        raise excepcion

    ag, _ = hacer_agente(vps, carpeta, {"enviar_dm": falla})
    vps.encargar(1, "enviar_dm", DM)
    assert ag.vuelta() == sin_pulsar
    assert vps.resultados[1]["error"] == sin_pulsar


@pytest.mark.parametrize("excepcion", [ErrorPantalla("x"), ChatSinConfirmar("x"), NoDisponible("x"),
                                       RuntimeError("x")])
def test_cualquier_fallo_tras_pulsar_es_tras_enviar(vps, carpeta, excepcion):
    def falla(t, pulsar):
        pulsar()
        raise excepcion

    ag, _ = hacer_agente(vps, carpeta, {"responder": falla})
    vps.encargar(1, "responder", {})
    assert ag.vuelta() == "tras_enviar"


# ---------------------------------------------------------------- captura de un fallo cualquiera (CONTRATOS §26)

TIMEOUT_REAL = ('Locator.click: Timeout 30000ms exceeded.\nCall log:\n - waiting for locator("[role=\\"article\\"]")'
                '.first.locator("[role=\\"button\\"]")\n - element detached from DOM, retrying\n')


@pytest.fixture
def capturas(tmp_path):
    png = tmp_path / "fallo.png"
    png.write_bytes(b"nitida")
    (tmp_path / "fallo-correo.png").write_bytes(b"borrosa")
    return str(png)


@pytest.mark.parametrize("tipo, datos, pulsa, resultado", [
    ("enviar_dm", DM, False, "antes_de_enviar"),
    ("responder", {}, False, "antes_de_enviar"),
    ("responder", {}, True, "tras_enviar"),
])
def test_un_fallo_de_playwright_en_una_escritura_deja_captura(vps, carpeta, capturas, tipo, datos, pulsa, resultado):
    """13 dic: 92 escrituras fallaron con «Locator.click: Timeout» y ninguna dejó captura (solo la dejaban los errores
    que la pantalla reconoce). Sin captura, la causa solo se pudo deducir."""
    def falla(t, pulsar):
        if pulsa:
            pulsar()
        raise RuntimeError(TIMEOUT_REAL)

    ag, ej = hacer_agente(vps, carpeta, {tipo: falla})
    ej.captura_png = capturas
    vps.encargar(1, tipo, datos)
    assert ag.vuelta() == resultado
    assert ej.capturas == [f"fallo-{tipo}-RuntimeError"]
    assert vps.capturas[1] == b"borrosa"  # al VPS, solo la borrosa


def test_un_fallo_que_ya_trae_captura_no_hace_otra(vps, carpeta, capturas):
    def falla(t, pulsar):
        raise ErrorPantalla("No aparece «Responder» en el comentario 9", capturas)

    ag, ej = hacer_agente(vps, carpeta, {"responder": falla})
    vps.encargar(1, "responder", {})
    assert ag.vuelta() == "antes_de_enviar"
    assert ej.capturas == [] and vps.capturas[1] == b"borrosa"


@pytest.mark.parametrize("tipo, excepcion", [
    ("leer_bandeja", RuntimeError(TIMEOUT_REAL)),  # lectura: cada 10 min; con captura llenaría el disco
    ("enviar_dm", NoEmpezado("ventana de sesión abierta")),  # no tocó Facebook
])
def test_sin_captura_si_no_es_una_escritura_en_facebook(vps, carpeta, capturas, tipo, excepcion):
    def falla(t, pulsar):
        raise excepcion

    ag, ej = hacer_agente(vps, carpeta, {tipo: falla})
    ej.captura_png = capturas
    vps.encargar(1, tipo, DM)
    ag.vuelta()
    assert ej.capturas == [] and vps.capturas == {}


def test_sin_captura_si_el_plazo_no_deja_pulsar(vps, carpeta, capturas):
    from bot.agente.pantallas import AntesDeEnviar

    def falla(t, pulsar):
        raise AntesDeEnviar("El plazo del VPS está a punto de vencer: no se pulsa Intro")

    ag, ej = hacer_agente(vps, carpeta, {"enviar_dm": falla})
    ej.captura_png = capturas
    vps.encargar(1, "enviar_dm", DM)
    assert ag.vuelta() == "antes_de_enviar"
    assert ej.capturas == []


def test_sin_captura_si_no_hay_internet(vps, carpeta, capturas):
    def falla(t, pulsar):
        raise RuntimeError("Page.goto: net::ERR_NAME_NOT_RESOLVED at https://www.facebook.com/messages/t/111/")

    ag, ej = hacer_agente(vps, carpeta, {"enviar_dm": falla}, internet=False)
    ej.captura_png = capturas
    vps.encargar(1, "enviar_dm", DM)
    assert ag.vuelta() == "sin_internet"
    assert vps.resultados[1]["error"] == "no_empezado"
    assert ej.capturas == []


def test_error_devuelto_tras_pulsar_pasa_a_tras_enviar(vps, carpeta):
    def raro(t, pulsar):
        pulsar()
        return {"error": "antes_de_enviar"}  # una pantalla equivocada no puede borrar la incertidumbre

    ag, _ = hacer_agente(vps, carpeta, {"enviar_dm": raro})
    vps.encargar(1, "enviar_dm", DM)
    assert ag.vuelta() == "tras_enviar"


def test_cerrado_tras_pulsar_se_respeta(vps, carpeta):
    def cerrado(t, pulsar):
        pulsar()
        return {"error": "cerrado"}  # aviso «no puede recibir» bajo el mensaje: no le llegó

    ag, _ = hacer_agente(vps, carpeta, {"enviar_dm": cerrado})
    vps.encargar(1, "enviar_dm", DM)
    assert ag.vuelta() == "cerrado"
    assert vps.resultados[1]["detalle"] == "tras_pulsar"  # §29: el VPS sabe que ya se le escribió


def test_cerrado_sin_pulsar_no_dice_tras_pulsar(vps, carpeta):
    ag, _ = hacer_agente(vps, carpeta, {"enviar_dm": lambda t, pulsar: {"error": "cerrado"}})
    vps.encargar(1, "enviar_dm", DM)
    assert ag.vuelta() == "cerrado"
    assert "detalle" not in vps.resultados[1]


def test_navegador_cerrado(vps, carpeta):
    def antes(t, pulsar):
        raise NavegadorCerrado()

    def despues(t, pulsar):
        pulsar()
        raise NavegadorCerrado()

    ag, ej = hacer_agente(vps, carpeta, {"enviar_dm": antes, "enviar_mensaje": despues})
    vps.encargar(1, "enviar_dm", DM)
    vps.encargar(2, "enviar_mensaje", DM)
    assert ag.vuelta() == "antes_de_enviar"
    assert ag.vuelta() == "tras_enviar"
    assert ej.cerrado == 2


# ---------------------------------------------------------------- paradas (§4)


def test_parada_antes_de_enviar(vps, carpeta, tmp_path):
    png = tmp_path / "aviso.png"
    png.write_bytes(b"nitida")
    (tmp_path / "aviso-correo.png").write_bytes(b"borrosa")

    def checkpoint(t, pulsar):
        raise AvisoFacebook("verificacion", "Confirma tu identidad", str(png))

    ag, ej = hacer_agente(vps, carpeta, {"enviar_dm": checkpoint})
    vps.encargar(1, "enviar_dm", DM)
    assert ag.vuelta() == "parada"
    assert vps.resultados[1] == {"error": "parada", "clase": "verificacion", "sin_enviar": True,
                                 "detalle": "Confirma tu identidad"}
    assert vps.capturas[1] == b"borrosa"  # nunca la nítida
    assert ej.en_blanco_n == 0  # con verificación, la página se deja tal cual


def test_parada_tras_enviar_y_frenado_va_a_en_blanco(vps, carpeta):
    def rapido(t, pulsar):
        pulsar()
        raise AvisoFacebook("demasiado_rapido", "Vas demasiado rápido")

    ag, ej = hacer_agente(vps, carpeta, {"enviar_dm": rapido})
    vps.encargar(1, "enviar_dm", DM)
    ag.vuelta()
    assert vps.resultados[1]["sin_enviar"] is False and vps.resultados[1]["clase"] == "demasiado_rapido"
    assert ej.en_blanco_n == 1
    assert vps.capturas == {}  # sin captura borrosa no se sube nada


def test_parada_con_clase_rara_es_desconocido():
    assert trabajos.parada("otra_cosa", True)["clase"] == "desconocido"


# ---------------------------------------------------------------- cortes del agente (diario)


@pytest.mark.parametrize("pulsado, esperado", [(True, "tras_enviar"), (False, "antes_de_enviar")])
def test_agente_muerto_a_mitad(vps, carpeta, pulsado, esperado):
    d = Diario(carpeta)
    d.empezar(9, "enviar_dm")
    if pulsado:
        d.pulsado(9)
    # ... aquí el agente murió. Al volver:
    ag, ej = hacer_agente(vps, carpeta)
    assert ag.vuelta() == "sin_trabajo"
    assert vps.resultados[9]["error"] == esperado
    assert ej.llamadas == []
    vps.encargar(9, "enviar_dm", DM)
    assert ag.vuelta() == "ya_empezado"


def test_diario_ignora_una_linea_cortada(carpeta):
    d = Diario(carpeta)
    d.empezar(1, "leer_bandeja")
    with open(d.ruta, "a", encoding="utf-8") as f:
        f.write('{"ev": "resul')  # apagón a mitad de escribir
    d2 = Diario(carpeta)
    assert d2.ya_empezado(1)


def test_diario_poda_y_recuerda_el_umbral(carpeta):
    d = Diario(carpeta, max_terminados=3)
    for i in range(1, 6):
        d.empezar(i, "leer_bandeja")
        d.resultado(i, trabajos.ok())
        d.entregado(i)
    d.empezar(6, "enviar_dm")  # sin entregar: se queda
    d2 = Diario(carpeta, max_terminados=3)
    assert d2.umbral == 5 and list(d2.trabajos) == [6]
    assert all(d2.ya_empezado(i) for i in range(1, 7)) and not d2.ya_empezado(7)
    assert len(d2.ruta.read_text().splitlines()) == 2


def test_diario_no_guarda_textos(vps, carpeta):
    ag, _ = hacer_agente(vps, carpeta, {"enviar_dm": dm_ok})
    vps.encargar(1, "enviar_dm", DM)
    ag.vuelta()
    assert "Hola Ana" not in Diario(carpeta).ruta.read_text()


# ---------------------------------------------------------------- VPS caído, sin internet, token


def test_resultado_sin_entregar_se_manda_antes_de_pedir_otro(vps, carpeta):
    ag, ej = hacer_agente(vps, carpeta, {"enviar_dm": dm_ok})
    vps.encargar(1, "enviar_dm", DM)
    vps.fallar_resultados = True
    ag.vuelta()
    assert 1 not in vps.resultados
    vps.fallar_resultados = False
    vps.encargar(2, "enviar_dm", DM)
    vps.caido = True
    assert ag.vuelta() == "vps_caido"
    vps.caido = False
    assert ag.vuelta() == "ok"
    assert vps.resultados[1]["ok"] and vps.resultados[2]["ok"]
    assert ej.llamadas == [1, 2] and ej.pulsaciones == [1, 2]


def test_vps_caido_espera_creciente_hasta_5_min(vps, carpeta):
    ag, ej = hacer_agente(vps, carpeta)
    vps.caido = True
    esperas = []
    for _ in range(9):
        assert ag.vuelta() == "vps_caido"
        esperas.append(ag.espera())
    assert esperas[:4] == [5, 10, 20, 40] and esperas[-1] == 300 and max(esperas) == 300
    assert ej.llamadas == []
    vps.caido = False
    assert ag.vuelta() == "sin_trabajo" and ag.fallos_vps == 0


def test_vps_con_502_cuenta_como_caido(vps, carpeta):
    ag, _ = hacer_agente(vps, carpeta)
    vps.fallar_con = 502
    assert ag.vuelta() == "vps_caido"


def test_sin_internet_espera_un_minuto_y_no_toca_facebook(vps, carpeta):
    ag, ej = hacer_agente(vps, carpeta, internet=False)
    vps.caido = True
    assert ag.vuelta() == "sin_internet"
    assert ag.espera() == 60 and ag.sin_internet
    assert ej.llamadas == []


def test_token_desvinculado(vps, carpeta):
    ag, ej = hacer_agente(vps, carpeta)
    vps.desvincular()
    assert ag.vuelta() == "sin_autorizacion"
    assert ag.espera() == 300 and ej.llamadas == []


def test_trabajo_sin_id_no_se_hace(vps, carpeta):
    ag, ej = hacer_agente(vps, carpeta)
    vps.pendientes.append({"tipo": "enviar_dm", "datos": DM, "quedan_s": 100})
    assert ag.vuelta() == "trabajo_invalido"
    assert ej.llamadas == []


# ---------------------------------------------------------------- cliente


def test_cliente_no_deja_ver_el_token(vps):
    c = vps.cliente()
    assert TOKEN not in repr(c)
    vps.caido = True
    with pytest.raises(cliente_mod.VpsCaido) as e:
        c.pedir_trabajo()
    assert TOKEN not in str(e.value)


def test_cliente_solo_https():
    with pytest.raises(ValueError):
        cliente_mod.Cliente("http://panel.ejemplo.test", TOKEN)


def test_alta_con_codigo(vps):
    vps.token = None
    c = vps.cliente(token="")
    with pytest.raises(cliente_mod.SinAutorizacion):
        c.alta("000000")
    assert c.alta("123456") == TOKEN
    assert "authorization" not in {k.lower() for k in vps.peticiones[-1].headers}


def test_resultado_que_el_vps_ya_no_quiere_cuenta_como_entregado():
    import httpx

    c = cliente_mod.Cliente("https://x.test", TOKEN, transport=httpx.MockTransport(lambda r: httpx.Response(404)))
    assert c.entregar(5, trabajos.ok()) is True


def test_captura_demasiado_grande_no_se_sube(vps):
    c = vps.cliente()
    assert c.subir_captura(1, b"x" * (cliente_mod.MAX_CAPTURA + 1)) is False
    assert vps.capturas == {}


# ---------------------------------------------------------------- latido


def test_latido_lleva_lo_justo_y_adopta_la_cuenta(vps, carpeta):
    ag, ej = hacer_agente(vps, carpeta)
    vps.respuesta_latido = {"version_minima": "0.1.0", "cuenta_id": "100"}
    assert bucle.latir(vps.cliente(), ag, carpeta) is not None
    datos = vps.latidos[-1]
    assert datos["protocolo"] == 1 and datos["cuenta"] == "100" and datos["internet"] is True
    assert {"version", "sistema", "disco_libre_gb", "trabajo_en_curso", "cuelgues_24h"} <= set(datos)
    assert ej.cuenta_id == "100"


def test_latido_con_vps_caido_no_falla(vps, carpeta):
    ag, _ = hacer_agente(vps, carpeta)
    vps.caido = True
    assert bucle.latir(vps.cliente(), ag, carpeta) is None


# ---------------------------------------------------------------- arranque


def test_python_m_bot_agente_sin_vincular(carpeta):
    from bot import registro
    from bot.__main__ import main

    try:
        assert main(["agente"]) == 2
    finally:
        registro.limpiar(("bot",))


def test_ajustes_del_agente_solo_para_su_usuario(carpeta):
    import os
    import sys

    from bot import agente

    archivo = agente.guardar_ajustes({agente.CLAVE_URL: "https://x.test", agente.CLAVE_TOKEN: TOKEN})
    assert agente.leer_ajustes()[agente.CLAVE_TOKEN] == TOKEN
    if sys.platform != "win32":
        assert os.stat(archivo).st_mode & 0o077 == 0
    assert str(carpeta) in str(archivo) and Path(__file__).parent.parent not in archivo.parents


def test_candado_un_solo_agente(carpeta):
    carpeta.mkdir(parents=True, exist_ok=True)
    primero = bucle.candado(carpeta)
    assert primero is not None
    try:
        assert bucle.candado(carpeta) is None
    finally:
        primero.close()
