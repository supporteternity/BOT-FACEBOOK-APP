"""Ejecutor del agente sin navegador: lo que manda el VPS se trata como dato no fiable (§2.7) y nunca llega a
Facebook si no tiene el formato esperado. También: protocolo de trabajos, red, vigilante y sesión."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from bot.agente import red, sesion, trabajos, vigilante
from bot.agente.ejecutor import DatosNoValidos, Ejecutor, NoEmpezado, SesionAbierta
from bot.agente.pantallas import SinCaja
from bot.agente.pantallas.comentarios import OtraPublicacion
from bot.agente.pantallas.chat import Envio


class PantallasFalsas:
    def __init__(self):
        self.llamadas: list[tuple] = []
        self.cuenta_id = ""
        self.envio = Envio("enviado", "f" * 32)
        self.nav = self

    def cerrar(self):
        self.llamadas.append(("cerrar",))

    def c_user(self):
        return "100"

    def numero_de(self, alias):
        self.llamadas.append(("numero_de", alias))
        return "111"

    def enviar(self, numero, texto, marca, antes, alias="", chat_url=None):
        self.llamadas.append(("enviar", numero, marca, alias))
        self.chat_url = chat_url
        return self.envio

    def responder(self, url, cid, texto, antes, alias="", nombre=""):
        self.llamadas.append(("responder", url, cid))
        if nombre == "sin caja":
            raise SinCaja("No apareció la caja del comentario ni la de la publicación")
        if nombre == "otra publicacion":
            raise OtraPublicacion("La página abierta no es la publicación pedida")
        return {"respuesta_id": "77", "via": "respuesta", "existe": True}

    def estado_comentario(self, url, cid, alias=""):
        self.llamadas.append(("estado_comentario", url, cid))
        return None, False

    def leer_bandeja(self, firmas, recuerdo, max_chats):
        self.llamadas.append(("leer_bandeja", firmas, max_chats))
        recuerdo["111"] = {"vista": "v", "firma": "f"}
        return {"chats": [], "saltados": [], "pendientes": 0}

    def leer_comentarios(self, url, conocidos, completo):
        self.llamadas.append(("leer_comentarios", url, conocidos, completo))
        return {"comentarios": [], "filtro": True, "fin": True, "conocido": False, "origen": "json"}


@pytest.fixture
def pf():
    return PantallasFalsas()


@pytest.fixture
def ej(pf, tmp_path):
    return Ejecutor(abrir_pantallas=lambda: pf, carpeta=tmp_path)


def T(tipo, **datos):
    return trabajos.Trabajo(1, tipo, datos, 100)


def nada():
    return None


DM = {"numero": "111", "texto": "Hola", "marca": "utm_content=perfil-5"}


# ---------------------------------------------------------------- datos no válidos → no se toca Facebook


@pytest.mark.parametrize("datos", [
    {**DM, "numero": "111; DROP"}, {**DM, "numero": ""}, {**DM, "texto": ""}, {**DM, "texto": "x" * 5001},
    {"numero": "111", "texto": "Hola"},  # un DM de comentario sin marca no se manda (no se podría comprobar)
    {**DM, "numero": None, "alias": "../../etc"},
])
def test_dm_con_datos_malos_no_llega_a_facebook(ej, pf, datos):
    with pytest.raises(DatosNoValidos):
        ej.hacer(T("enviar_dm", **datos), nada)
    assert [c for c in pf.llamadas if c[0] == "enviar"] == []


@pytest.mark.parametrize("url", ["https://evil.test/5", "http://www.facebook.com/5", "javascript:alert(1)",
                                 "https://www.facebook.com.evil.test/5"])
def test_solo_se_abren_direcciones_de_facebook(ej, pf, url):
    with pytest.raises(DatosNoValidos):
        ej.hacer(T("responder", post_id="5", comentario_id="9", texto="x", url=url), nada)
    assert pf.llamadas == []


def test_tipo_desconocido(ej):
    with pytest.raises(DatosNoValidos):
        ej.hacer(T("borrar_cuenta"), nada)


# ---------------------------------------------------------------- lo normal


def test_dm_quita_el_prefijo_perfil_y_devuelve_el_formato(ej, pf):
    r = ej.hacer(T("enviar_dm", **{**DM, "numero": "perfil:111"}), nada)
    assert r == {"ok": True, "recipient_id": "perfil:111", "message_id": "f" * 32}
    assert pf.llamadas[-1] == ("enviar", "111", "utm_content=perfil-5", "")


def test_dm_por_alias_lee_antes_el_numero(ej, pf):
    r = ej.hacer(T("enviar_dm", texto="Hola", marca="m", alias="ana.lopez"), nada)
    assert r["recipient_id"] == "perfil:111" and pf.llamadas[0] == ("numero_de", "ana.lopez")


# contracts/agente-vps.md (`enviar_dm`): `chat` opcional de entrada y `chat` de vuelta para que el VPS lo recuerde.


@pytest.mark.parametrize("tipo", ["enviar_dm", "enviar_mensaje"])
def test_dm_con_chat_lo_pasa_a_la_pantalla_y_lo_devuelve(ej, pf, tipo):
    pf.envio = Envio("enviado", "f" * 32, chat_url="/messages/t/999")
    r = ej.hacer(T(tipo, **DM, chat="/messages/t/999"), nada)
    assert pf.chat_url == "/messages/t/999"
    assert r == {"ok": True, "recipient_id": "perfil:111", "message_id": "f" * 32,
                 "chat": "/messages/t/999"}


def test_dm_sin_chat_no_lo_pasa_y_devuelve_el_que_se_abrio(ej, pf):
    pf.envio = Envio("enviado", "f" * 32, chat_url="/messages/e2ee/t/555")
    r = ej.hacer(T("enviar_dm", **DM), nada)
    assert pf.chat_url is None and r["chat"] == "/messages/e2ee/t/555"


def test_dm_sin_chat_conocido_no_devuelve_chat(ej, pf):
    assert "chat" not in ej.hacer(T("enviar_dm", **DM), nada)


@pytest.mark.parametrize("chat", ["https://evil.example/messages/t/1", "/messages/t/abc", "/groups/1", 12,
                                  "/messages/t/1?x=../", "/messages/t/" + "1" * 400])
def test_dm_con_chat_raro_lo_ignora_y_va_por_el_perfil(ej, pf, chat):
    assert ej.hacer(T("enviar_dm", **DM, chat=chat), nada)["ok"] is True
    assert pf.chat_url is None


@pytest.mark.parametrize("estado, esperado", [("cerrado", {"error": "cerrado"}),
                                              ("no_confirmado", "tras_enviar")])
def test_resultados_del_envio(ej, pf, estado, esperado):
    pf.envio = Envio(estado, None)
    r = ej.hacer(T("enviar_dm", **DM), nada)
    if isinstance(esperado, dict):
        assert r == esperado
    else:
        assert r["error"] == esperado


def test_responder_y_cuenta_del_vps(ej, pf):
    r = ej.hacer(T("responder", post_id="5", comentario_id="9", texto="Ya te lo mandé", cuenta_id="100"), nada)
    assert r == {"ok": True, "respuesta_id": "77", "via": "respuesta", "existe": True}
    assert pf.llamadas[-1] == ("responder", "https://www.facebook.com/5", "9")
    assert ej.cuenta_id == "100" and pf.cuenta_id == "100"


def test_responder_sin_caja_devuelve_el_error_sin_caja(ej, pf):
    """Plan 2.0 (contracts/agente-vps.md): sin caja tras el reintento ni @mención posible → `sin_caja`."""
    r = ej.hacer(T("responder", post_id="5", comentario_id="9", texto="x", nombre="sin caja"), nada)
    assert r["error"] == "sin_caja"


def test_responder_en_otra_publicacion_devuelve_otra_publicacion(ej, pf):
    """CONTRATOS §45: la página abierta no era la publicación pedida → `otra_publicacion` (el VPS no manda el DM)."""
    r = ej.hacer(T("responder", post_id="5", comentario_id="9", texto="x", nombre="otra publicacion"), nada)
    assert r["error"] == "otra_publicacion"


def test_leer_comentarios_conocidos_sin_prefijo(ej, pf):
    ej.hacer(T("leer_comentarios", post_id="5", conocidos=["perfil:5_9001", "9002"]), nada)
    assert pf.llamadas[-1][2] == {"9001", "9002"}


def test_leer_bandeja_guarda_el_recuerdo_local(ej, pf, tmp_path):
    r = ej.hacer(T("leer_bandeja", firmas={"perfil:111": "abc", "malo": "x", "222": 5}, max_chats=999), nada)
    assert r["ok"] is True
    assert pf.llamadas[-1] == ("leer_bandeja", {"111": "abc"}, 15)
    assert '"111"' in (tmp_path / "bandeja.json").read_text()


# ---------------------------------------------------------------- sesión y actualizar


def test_con_la_ventana_de_sesion_abierta_no_se_empieza(ej, pf, monkeypatch):
    monkeypatch.setattr(sesion, "abrir_ventana", lambda: 4242)
    monkeypatch.setattr(sesion, "ventana_abierta", lambda: True)
    ej.pantallas = pf
    assert ej.hacer(T("abrir_sesion"), nada) == {"ok": True, "ventana": True}
    assert ("cerrar",) in pf.llamadas and ej.pantallas is None
    with pytest.raises(SesionAbierta):
        ej.hacer(T("enviar_dm", **DM), nada)
    monkeypatch.setattr(sesion, "cerrar_ventana", lambda: True)
    assert ej.hacer(T("cerrar_sesion"), nada) == {"ok": True, "cerrada": True}
    assert ej.hacer(T("enviar_dm", **DM), nada)["ok"] is True


def test_actualizar_sin_el_modulo_de_p4_no_empieza(ej, monkeypatch):
    import sys

    import bot.agente

    monkeypatch.setitem(sys.modules, "bot.agente.actualizar", None)
    # Si otro test ya lo importó, el paquete lo guarda como atributo y `from bot.agente import actualizar` lo
    # encuentra sin mirar sys.modules: el resultado dependía del orden de los tests.
    monkeypatch.delattr(bot.agente, "actualizar", raising=False)
    with pytest.raises(NoEmpezado):
        ej.hacer(T("actualizar"), nada)


# ---------------------------------------------------------------- protocolo de trabajos


@pytest.mark.parametrize("crudo", [None, [], {"tipo": "x"}, {"id": "5", "tipo": "x"}, {"id": 0, "tipo": "x"},
                                   {"id": True, "tipo": "x"}, {"id": 5, "tipo": "x", "datos": []}])
def test_trabajo_invalido(crudo):
    with pytest.raises(trabajos.TrabajoInvalido):
        trabajos.Trabajo.desde_json(crudo)


def test_trabajo_sin_plazo_cuenta_como_vencido():
    assert trabajos.Trabajo.desde_json({"id": 5, "tipo": "leer_bandeja", "quedan_s": True}).quedan_s == 0
    assert trabajos.Trabajo.desde_json({"id": 5, "tipo": "leer_bandeja"}).quedan_s == 0


def test_resultados_validos():
    assert trabajos.es_valido(trabajos.ok(x=1))
    assert trabajos.es_valido(trabajos.error("tras_enviar"))
    assert trabajos.es_valido(trabajos.parada("captcha", True))
    assert not trabajos.es_valido({"ok": True, "error": "x"})
    assert not trabajos.es_valido({"error": "inventado"})
    assert not trabajos.es_valido("ok")


# ---------------------------------------------------------------- red, vigilante


def test_hay_internet_con_el_primer_destino_que_responda():
    vistos = []

    class Conexion:
        def close(self):
            pass

    def conectar(destino, timeout):
        vistos.append(destino[0])
        if destino[0] == "1.1.1.1":
            raise OSError("sin ruta")
        return Conexion()

    assert red.hay_internet(conectar=conectar) is True
    assert vistos == ["1.1.1.1", "8.8.8.8"]
    assert red.DESTINOS[-1] == ("www.facebook.com", 443)


def test_sin_internet():
    def conectar(destino, timeout):
        raise OSError("sin red")

    assert red.hay_internet(conectar=conectar) is False


def test_vigilante_cuenta_cuelgues_de_24h(tmp_path):
    ahora = datetime(2026, 12, 1, 12, tzinfo=UTC)
    vigilante.apuntar_cuelgue(tmp_path, 11, "pila", ahora - timedelta(hours=30))
    vigilante.apuntar_cuelgue(tmp_path, 12, "pila", ahora - timedelta(hours=2))
    vigilante.apuntar_cuelgue(tmp_path, 13, "pila", ahora)
    assert vigilante.cuelgues_24h(tmp_path, ahora) == 2
    assert vigilante.cuelgues_24h(tmp_path / "no_existe", ahora) == 0


def test_vigilante_detecta_cuelgue():
    t = [0.0]
    v = vigilante.Vigilante(limite=600, reloj=lambda: t[0])
    t[0] = 599
    assert not v.colgado()
    t[0] = 601
    assert v.colgado()
    v.latido()
    assert not v.colgado()


def test_agente_que_arranca_con_la_ventana_de_sesion_abierta_no_abre_su_chrome(pf, tmp_path, monkeypatch):
    """CONTRATOS §16: en Windows la tarea del agente se relanza sola cada minuto aunque INICIAR-SESION tenga abierta la
    ventana de inicio de sesión. El agente nuevo la da por abierta (sesion_chrome.pid) y no abre su Chrome."""
    (tmp_path / "sesion_chrome.pid").write_text("4242", encoding="utf-8")
    abierta = [True]
    monkeypatch.setattr(sesion, "ventana_abierta", lambda: abierta[0])
    monkeypatch.setattr(sesion, "cerrar_si_sin_pestanas", lambda: False)
    abiertas = []
    ej = Ejecutor(abrir_pantallas=lambda: abiertas.append(1) or pf, carpeta=tmp_path)
    assert ej.sesion_abierta is True
    with pytest.raises(SesionAbierta):
        ej.hacer(T("enviar_dm", **DM), nada)
    assert abiertas == []
    abierta[0] = False  # la persona cerró la ventana: sigue solo
    assert ej.hacer(T("enviar_dm", **DM), nada)["ok"] is True and abiertas == [1]


def test_agente_sin_ventana_de_sesion_no_la_da_por_abierta(pf, tmp_path):
    assert Ejecutor(abrir_pantallas=lambda: pf, carpeta=tmp_path).sesion_abierta is False


# ---------------------------------------------------------------- captura de un fallo cualquiera (CONTRATOS §26)


def test_capturar_sin_navegador_abierto_no_lo_abre(tmp_path):
    abiertas = []
    ej = Ejecutor(abrir_pantallas=lambda: abiertas.append(1), carpeta=tmp_path)
    assert ej.capturar("fallo-enviar_dm") is None
    assert abiertas == []


def test_capturar_con_navegador_abierto_devuelve_el_png(ej, pf, tmp_path):
    ej.hacer(T("enviar_dm", **DM), nada)  # abre las pantallas
    pf.captura = lambda nombre: (tmp_path / f"{nombre}.png", tmp_path / f"{nombre}.html")
    assert ej.capturar("fallo-enviar_dm") == str(tmp_path / "fallo-enviar_dm.png")


def test_capturar_nunca_lanza(ej, pf):
    ej.hacer(T("enviar_dm", **DM), nada)

    def rota(nombre):
        raise RuntimeError("Target page, context or browser has been closed")

    pf.captura = rota
    assert ej.capturar("fallo-enviar_dm") is None
