"""CONTRATOS §41 (decisión del usuario, 15 dic): el DM del perfil se confirma en más casos reales y, si no se puede
confirmar, el comentario recibe `respuesta_error` (nunca un segundo DM).

Chrome real SIN ventana contra el «Facebook falso» (tests/falso_facebook.py); nada sale a internet. Los tests de
`procesar` usan el `Ejecutor` y las pantallas de verdad a través de `PerfilRemoto` (solo el encargo por la base se
salta: el trabajo se hace en el momento). Cada test falla sin el arreglo de §41."""

from __future__ import annotations

import json
import os
import random

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright no está instalado (uv sync --group perfil)")

from canal_falso import meter_perfil, perfil_activo
from conftest import AHORA
from falso_facebook import FalsoFacebook, Persona

from bot import alertas, config, procesar, textos
from bot.agente import carpeta_datos, navegador
from bot.agente.ejecutor import Ejecutor
from bot.agente.pantallas import ChatSinConfirmar, chat
from bot.agente.pantallas.facebook import PantallasFacebook
from bot.agente.trabajos import Trabajo
from bot.canal import PERFIL
from bot.graph import ErrorRed
from bot.perfil.remoto import PerfilRemoto, interpretar

SIN_RED = ("--host-resolver-rules=MAP * ~NOTFOUND", "--disable-background-networking", "--disable-component-update",
           "--disable-sync", "--no-pings", "--disable-domain-reliability",
           "--disable-client-side-phishing-detection")
B = "https://www.facebook.com"
MARCA = "utm_content=perfil-500"
TEXTO = "Hola 👋 aquí tienes la info: https://salvaje.test/taller?utm_content=perfil-500"


@pytest.fixture(scope="module")
def nav(tmp_path_factory):
    viejo = os.environ.get("BOT_FB_AGENTE_DATOS")
    os.environ["BOT_FB_AGENTE_DATOS"] = str(tmp_path_factory.mktemp("agente41"))
    n = navegador.Navegador(visible=False, args_extra=SIN_RED)
    try:
        n.abrir()
    except navegador.FaltaNavegador:
        pytest.skip("Falta Google Chrome (el navegador del bot)")
    try:
        yield n
    finally:
        n.cerrar()
        if viejo is None:
            os.environ.pop("BOT_FB_AGENTE_DATOS", None)
        else:
            os.environ["BOT_FB_AGENTE_DATOS"] = viejo


def personas() -> dict[str, Persona]:
    lista = [
        Persona("4101", "Pepe People", cabecera="people"),
        Persona("4102", "Ali Alias", alias="ali.alias", cabecera="alias", perfil_con_alias=True),
        Persona("4103", "Alias Ajeno", alias="no.es.suyo", cabecera="alias"),  # su perfil no lleva a ese alias
        Persona("4104", "Doble Continue", hilo="5554104", antes_del_cifrado=True, continue_doble=True),
        Persona("4105", "Continue Muerto", hilo="5554105", antes_del_cifrado=True, continue_muerto=True),
        Persona("4106", "Se Rompe", roto_tras_enviar=True),
        Persona("4107", "Reinicio", hilo="5554107", antes_del_cifrado=True, nuevo_mensaje=True),
        Persona("4108", "Alfredo Vasquez", hilo="5554108", sin_enlace_tras_enviar=True),
        Persona("4109", "Se Pierde", modo="se_pierde"),
        Persona("4110", "Hilo Ajeno", hilo="5554110", modo="chat_de_otra"),
    ]
    return {p.numero: p for p in lista}


@pytest.fixture(autouse=True)
def _sin_recuerdos(monkeypatch):
    """Cada test empieza sin chats cifrados ni alias recordados (en memoria y en disco)."""
    chat._CIFRADOS.clear()
    getattr(chat, "_ALIAS", {}).clear()
    if hasattr(chat, "_LEIDO"):
        monkeypatch.setattr(chat, "_LEIDO", True)
    archivo = carpeta_datos() / "chats_cifrados.json"
    if archivo.exists():
        archivo.unlink()
    yield
    chat._CIFRADOS.clear()
    getattr(chat, "_ALIAS", {}).clear()


@pytest.fixture
def falso():
    return FalsoFacebook(personas=personas())


@pytest.fixture
def fb(nav, falso):
    nav.contexto.unroute("**/*")
    falso.instalar(nav.contexto)
    p = PantallasFacebook(nav, random.Random(1), tecleo_ms=(1, 3), carga_ms=5_000, elemento_ms=2_000,
                          verificar_ms=2_000, asentar_ms=100)
    p.cuenta_id = "100"
    yield p
    nav.pagina.goto("about:blank")
    assert all("facebook.com" not in u.split("/")[2] for u in falso.bloqueados)


def pulsar():
    return None


# ---------------------------------------------------------------- tarea 1: cabecera con /people/ o con alias


def test_cabecera_con_enlace_people_se_confirma(fb, falso):
    assert fb.enviar("4101", TEXTO, MARCA, pulsar).estado == "enviado"
    assert [e["numero"] for e in falso.enviados] == ["4101"]


def test_cabecera_solo_con_alias_se_confirma_aprendiendo_su_alias(fb, falso):
    """El VPS solo sabe su número y la cabecera solo enlaza a su alias: se mira su perfil (una vez) y se escribe."""
    assert fb.enviar("4102", TEXTO, MARCA, pulsar).estado == "enviado"
    assert [e["numero"] for e in falso.enviados] == ["4102"]
    assert chat._ALIAS["4102"][0] == "ali.alias"
    guardado = json.loads((carpeta_datos() / "chats_cifrados.json").read_text(encoding="utf-8"))
    assert guardado["alias"]["4102"][0] == "ali.alias"
    # Un alias que NO es el suyo (su perfil no lleva ahí) nunca se da por bueno.
    with pytest.raises(ChatSinConfirmar):
        fb.enviar("4103", TEXTO, MARCA, pulsar)
    assert [e["numero"] for e in falso.enviados] == ["4102"]


# ---------------------------------------------------------------- tarea 3: «Continue» doble o muerto


def test_continue_pintado_dos_veces_se_pulsa_el_visible(fb, falso):
    assert fb.enviar("4104", TEXTO, MARCA, pulsar).estado == "enviado"
    assert [e["numero"] for e in falso.enviados] == ["4104"]
    assert any("/messages/e2ee/t/5554104" in v for v in falso.visitas)


def test_continue_que_no_lleva_a_ninguna_parte_va_por_su_perfil(fb, falso):
    assert fb.enviar("4105", TEXTO, MARCA, pulsar).estado == "enviado"
    assert [e["numero"] for e in falso.enviados] == ["4105"]
    assert any("profile.php?id=4105" in v for v in falso.visitas)


# ---------------------------------------------------------------- tarea 2: visto tras Intro


def test_visto_tras_intro_y_reapertura_fallida_es_enviado(fb, falso):
    envio = fb.enviar("4106", TEXTO, MARCA, pulsar)
    assert envio.estado == "enviado" and envio.firma
    assert len(falso.enviados) == 1


def test_chat_cifrado_cuya_cabecera_deja_de_enlazar_se_confirma_y_se_comprueba(fb, falso):
    """Alfredo Vasquez (15 dic): «No se pudo confirmar que el chat cifrado es el de N» al volver a abrirlo."""
    assert fb.enviar("4108", TEXTO, MARCA, pulsar).estado == "enviado"
    assert chat._CIFRADOS["4108"].startswith(f"{B}/messages/e2ee/t/5554108")
    assert fb.dm_ya_enviado("4108", MARCA) is True
    assert len(falso.enviados) == 1
    # Confiar en el chat recordado nunca vale si su cabecera enlaza a OTRA persona.
    chat._CIFRADOS["4110"] = f"{B}/messages/e2ee/t/5554110/"
    with pytest.raises(ChatSinConfirmar):
        fb.enviar("4110", TEXTO, MARCA, pulsar)
    assert len(falso.enviados) == 1


def test_chats_cifrados_sobreviven_a_un_reinicio(fb, falso, monkeypatch):
    """Tras «New message», /messages/t/<n> abre el chat viejo con «Continue» muerto. Tras reiniciar el agente, el
    chat cifrado se sigue sabiendo (archivo en la carpeta de datos): se abre directamente."""
    assert fb.enviar("4107", TEXTO, MARCA, pulsar).estado == "enviado"
    archivo = carpeta_datos() / "chats_cifrados.json"
    assert "4107" in json.loads(archivo.read_text(encoding="utf-8"))["cifrados"]
    # Reinicio: la memoria del proceso se pierde.
    chat._CIFRADOS.clear()
    monkeypatch.setattr(chat, "_LEIDO", False, raising=False)
    desde = len(falso.visitas)
    assert fb.dm_ya_enviado("4107", MARCA) is True
    visitas = falso.visitas[desde:]
    assert visitas[0].startswith(f"{B}/messages/e2ee/t/5554107")
    assert not any("profile.php" in v or "/messages/t/4107" in v for v in visitas)


# ---------------------------------------------------------------- tareas 2 y 4: de punta a punta con procesar


class RemotoDirecto(PerfilRemoto):
    """`PerfilRemoto` de verdad, pero el trabajo lo hace el `Ejecutor` en el momento (sin la base de trabajos). Un
    fallo después de pulsar Intro llega como en el agente real: «tras_enviar» (puede que saliera)."""

    def __init__(self, conn, ejecutor):
        super().__init__(conn, "100", dormir=lambda s: None)
        self.ejecutor = ejecutor
        self.publicadas: list[str] = []
        self.tipos: list[str] = []

    def encargar(self, tipo, datos, plazo, comentario_id=None):
        self.tipos.append(tipo)
        if tipo == "responder":
            self.publicadas.append(datos["texto"])
            return {"respuesta_id": str(len(self.publicadas))}
        if tipo == "ya_respondido":  # §44.5 b, antes del DM: aquí se prueba el chat; el comentario está
            return {"respondido": False, "existe": True}
        pulsado = []
        try:
            resultado = self.ejecutor.hacer(Trabajo(len(self.tipos), tipo, {**datos, "cuenta_id": "100"}),
                                            lambda: pulsado.append(1))
        except ChatSinConfirmar as e:
            resultado = {"error": "chat_sin_confirmar", "detalle": str(e)}
        except Exception as e:  # noqa: BLE001 — como el diario del agente
            if not pulsado:
                raise ErrorRed(f"{tipo}: antes_de_enviar {e}", quiza_enviado=False) from e
            resultado = {"error": "tras_enviar", "detalle": str(e)}
        return interpretar(tipo, resultado)


@pytest.fixture
def base(conn, monkeypatch):
    monkeypatch.setattr(alertas, "_enviar", lambda asunto, cuerpo, dest, adjunto=None: True)
    textos.sembrar(conn)
    config.guardar(conn, "landing", "https://salvaje.test/taller")
    config.guardar(conn, "perfil_modo_prueba", False)
    perfil_activo(conn)
    return conn


def _de_fabrica(tipo):
    return [textos.rellenar(t, "Ana", None) for t in textos.TEXTOS_DE_FABRICA[tipo] if "{landing}" not in t]


def _uno(conn, graph, cid, ahora=AHORA):
    return procesar.procesar_comentario(conn, graph, cid, ahora, random.Random(1), canal=PERFIL)


def test_visto_y_reapertura_fallida_acaba_completado_con_ya_te_lo_mande(base, fb, falso, tmp_path):
    graph = RemotoDirecto(base, Ejecutor(lambda: fb, carpeta=tmp_path))
    cid = meter_perfil(base, 1, persona="4106")
    assert _uno(base, graph, cid) == "completado"
    assert len(falso.enviados) == 1
    assert graph.publicadas and graph.publicadas[0] in _de_fabrica("respuesta")


def test_dm_sin_confirmar_publica_respuesta_de_error_y_nunca_un_segundo_dm(base, fb, falso, tmp_path):
    """«Tiene que enviarse el mensaje sí o sí para darse por enviado; si no se manda, coméntale en la publicación»."""
    graph = RemotoDirecto(base, Ejecutor(lambda: fb, carpeta=tmp_path))
    cid = meter_perfil(base, 1, persona="4109")
    assert _uno(base, graph, cid) == "reintentar"  # pulsó Intro y no lo vio: en el aire
    assert procesar._fila(base, cid)["motivo"] == "dm_incierto"
    luego = AHORA + procesar.REINTENTO_DM * 2
    assert _uno(base, graph, cid, luego) == "completado_error"
    c = procesar._fila(base, cid)
    assert c["dm_en"] is None and c["dm_texto_id"] is not None and c["publica_en"]
    assert graph.publicadas and graph.publicadas[0] in _de_fabrica("respuesta_error")
    assert graph.tipos.count("enviar_dm") == 1 and graph.tipos.count("dm_ya_enviado") == 1
    assert len(falso.enviados) == 1
    # Otro comentario suyo en la misma publicación: ya atendida, sin DM.
    otro = meter_perfil(base, 2, persona="4109")
    assert _uno(base, graph, otro, luego) == "saltado"
    assert procesar._fila(base, otro)["motivo"] == "ya_atendido"
    assert len(falso.enviados) == 1 and graph.tipos.count("enviar_dm") == 1
    eventos = [e[0] for e in base.execute("SELECT detalle FROM eventos WHERE tipo = 'atencion'")]
    assert any(cid in e for e in eventos)
