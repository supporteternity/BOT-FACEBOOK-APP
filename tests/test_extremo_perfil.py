"""Perfil de punta a punta, sin Chrome ni internet: el cerebro de verdad (`bot.perfil.bucle.Cerebro`) encarga los
trabajos por la API de verdad (`/api/perfil/*`), y los recoge el agente de verdad: su bucle (`Agente.vuelta`), su
cliente HTTP (`bot.agente.cliente.Cliente`), su diario, su latido (`latir`) y su `Ejecutor`. Lo único falso es
Facebook: unas «pantallas» en memoria en lugar de Chrome.

Recorrido: vincular → comprobar_sesion → leer publicaciones y comentarios → DM → respuesta pública (o `respuesta_alt`
si la persona no acepta mensajes) → bandeja → lead, correo y `confirmar_numero`."""

import random
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import pytest
from agente_falso import CUENTA, Reloj, app_api
from fastapi.testclient import TestClient

from bot import alertas, config, textos
from bot.agente import bucle as agente_bucle
from bot.agente import red
from bot.agente.cliente import Cliente
from bot.agente.diario import Diario
from bot.agente.ejecutor import Ejecutor
from bot.agente.pantallas.chat import Envio
from bot.perfil import api, bucle, trabajos, vinculo
from bot.perfil.remoto import marca

INICIO = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)  # 11:00 en Utah: lejos del descanso de 02:00
PANEL = "http://127.0.0.1:8766"
POST = "900"
ANA, LUIS, EVA = "1001", "1002", "1003"  # Luis no acepta mensajes; Ana contesta con su teléfono


class FacebookEnMemoria:
    """Las pantallas del agente (lo que el `Ejecutor` llama), sobre un Facebook en memoria."""

    def __init__(self):
        self.cuenta_id = ""
        self.nav = self
        self.chats: dict[str, list[dict]] = {}
        self.respuestas: dict[str, list[str]] = {}
        self.posts: dict[str, list[dict]] = {}
        self.cerrados: set[str] = set()
        self.pulsados = 0
        self.tipo = "post"

    # navegador
    def cerrar(self):
        pass

    def version_chrome(self):
        return "131.0"

    def en_blanco(self):
        pass

    def c_user(self):
        return CUENTA

    def cuenta_en_sesion(self):
        return CUENTA

    # Facebook
    def _escribir(self, numero, texto, propio=True):
        chat = self.chats.setdefault(numero, [])
        firma = f"f{numero}x{len(chat)}"
        chat.append({"propio": propio, "texto": texto, "firma": firma})
        return firma

    def escribe_la_persona(self, numero, texto):
        self._escribir(numero, texto, propio=False)

    def mensajes_con(self, numero, texto):
        return sum(1 for m in self.chats.get(numero, []) if m["propio"] and texto in m["texto"])

    def enviar(self, numero, texto, marca_, antes, alias=""):
        if numero in self.cerrados:
            return Envio("cerrado")
        antes()  # el diario apunta «pulsado» antes de Intro
        self.pulsados += 1
        return Envio("enviado", self._escribir(numero, texto))

    def dm_ya_enviado(self, numero, marca_, alias=""):
        return self.mensajes_con(numero, marca_) > 0

    def responder(self, url, cid, texto, antes, alias="", nombre=""):
        antes()
        self.pulsados += 1
        self.respuestas.setdefault(cid, []).append(texto)
        return {"respuesta_id": f"r{cid}", "via": "respuesta", "existe": True}

    def ya_respondido(self, url, cid, alias=""):
        return bool(self.respuestas.get(cid))

    def estado_comentario(self, url, cid, alias=""):
        return self.ya_respondido(url, cid, alias), True

    def leer_publicaciones(self, cuenta, reels=True):
        if self.tipo == "reel":  # un reel recién subido, con su enlace de reel
            return [{"id": p, "url": f"https://www.facebook.com/reel/{p}", "tipo": "reel"} for p in self.posts]
        return [{"id": p, "url": f"https://www.facebook.com/{CUENTA}/posts/{p}", "tipo": "post"} for p in self.posts]

    def leer_comentarios(self, url, conocidos, completo):
        post = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
        return {"comentarios": list(self.posts.get(post, [])), "filtro": True, "fin": True, "conocido": False,
                "origen": "json"}

    def leer_bandeja(self, firmas, recuerdo, max_chats):
        chats = []
        for numero, mensajes in self.chats.items():
            vista = firmas.get(numero)
            desde = next((i + 1 for i, m in enumerate(mensajes) if m["firma"] == vista), 0)
            if mensajes[desde:]:
                chats.append({"numero": numero, "nombre": f"Persona {numero}", "solicitud": False,
                              "mensajes": [dict(m, aviso=False) for m in mensajes[desde:]],
                              "firma_ultima": mensajes[-1]["firma"], "firma_encontrada": vista is not None})
        return {"chats": chats, "saltados": [], "pendientes": 0}

    def autoprueba(self):
        return True, []


def comentario(cid, autor, momento):
    return {"id": cid, "autor_id": autor, "autor_nombre": f"Persona {autor}", "autor_alias": None, "texto": "info",
            "fecha": int(momento.timestamp()), "respuesta_a": None}


@pytest.fixture
def correos(monkeypatch):
    enviados = []
    monkeypatch.setattr(alertas, "_enviar", lambda asunto, *a, **k: enviados.append(asunto) or True)
    return enviados


@pytest.mark.parametrize("tipo", ["post", "reel"])
def test_perfil_de_punta_a_punta(conn, monkeypatch, tmp_path, correos, tipo):
    textos.sembrar(conn)
    config.guardar(conn, "landing", "https://salvaje.example/info")
    config.guardar(conn, "perfil_modo_prueba", False)
    config.guardar(conn, "emails_alerta", ["duena@salvaje.example"])
    reloj = Reloj(INICIO)
    monkeypatch.setattr(trabajos, "ahora", reloj)
    api.limite_api.vaciar()
    api.limite_alta.vaciar()
    monkeypatch.setattr(api.limite_api, "maximo", 10**9)
    monkeypatch.setattr(red, "hay_internet", lambda *a, **k: True)

    # El agente de verdad, con su cliente HTTP hablando con la API de verdad (sin red: TestClient).
    cliente = Cliente(PANEL, "", espera_sondeo_s=0)
    cliente._http.close()
    cliente._http = TestClient(app_api(), base_url=PANEL, headers=dict(cliente._http.headers))
    cliente.alta(vinculo.nuevo_codigo(conn, reloj()), {"sistema": "win32"})
    carpeta = tmp_path / "agente"
    carpeta.mkdir()
    fb = FacebookEnMemoria()
    fb.tipo = tipo
    agente = agente_bucle.Agente(cliente, Ejecutor(abrir_pantallas=lambda: fb, carpeta=carpeta), Diario(carpeta),
                                 hay_internet=lambda: True)
    fb.posts[POST] = [comentario("1", ANA, INICIO + timedelta(minutes=1)),
                      comentario("2", LUIS, INICIO + timedelta(minutes=2)),
                      comentario("3", EVA, INICIO + timedelta(minutes=3))]
    fb.cerrados = {LUIS}

    ultimo_latido = [None]

    def latir_si_toca():
        if ultimo_latido[0] is None or reloj() - ultimo_latido[0] >= timedelta(seconds=60):
            assert agente_bucle.latir(cliente, agente, carpeta) is not None
            ultimo_latido[0] = reloj()

    def dormir(s):
        reloj.avanzar(s)
        latir_si_toca()
        agente.vuelta()

    cerebro = bucle.Cerebro(conn, reloj=reloj, dormir=dormir, rng=random.Random(11), sondeo_s=2)
    bucle.arrancar(conn, reloj())
    escrito = False
    fin = INICIO + timedelta(hours=6)
    while reloj() < fin:
        latir_si_toca()
        reloj.avanzar(cerebro.vuelta())
        agente.vuelta()
        if not escrito and fb.mensajes_con(ANA, marca(POST)):
            fb.escribe_la_persona(ANA, "Mi número es 801 555 1234")
            escrito = True
        estados = dict(conn.execute("SELECT user_id, estado FROM comentarios").fetchall())
        lead = conn.execute("SELECT confirmacion FROM leads").fetchone()
        if len(estados) == 3 and all(e in ("completado", "completado_alt") for e in estados.values()) \
                and lead and lead[0] == "enviada":
            break
    else:
        pytest.fail(f"El perfil no terminó en 6 h simuladas: {dict(conn.execute('SELECT id, estado FROM comentarios'))}")

    # La publicación (o el reel) se detectó sola y trabajó sin que nadie la activara en el panel.
    pub = conn.execute("SELECT tipo, activa FROM publicaciones WHERE id = ?", (f"perfil:{POST}",)).fetchone()
    assert (pub["tipo"], pub["activa"]) == (tipo, 1)
    # La computadora quedó vinculada y con la cuenta del perfil comprobada.
    assert conn.execute("SELECT modo FROM estado_bot WHERE id = 2").fetchone()[0] == "activo"
    assert conn.execute("SELECT COUNT(*) FROM trabajos_perfil WHERE tipo = 'comprobar_sesion' AND estado = 'hecho'"
                        ).fetchone()[0] >= 1
    # DM y respuesta pública a Ana y Eva; a Luis (no acepta mensajes) solo la respuesta alternativa.
    assert estados == {f"perfil:{ANA}": "completado", f"perfil:{LUIS}": "completado_alt",
                       f"perfil:{EVA}": "completado"}
    for p in (ANA, EVA):
        assert fb.mensajes_con(p, marca(POST)) == 1, p
    assert LUIS not in fb.chats
    assert sorted(fb.respuestas) == ["1", "2", "3"] and all(len(r) == 1 for r in fb.respuestas.values())
    hechas = {(f[0], f[1]) for f in conn.execute("SELECT comentario_id, tipo FROM acciones WHERE resultado = 'ok' "
                                                   "AND tipo IN ('dm', 'respuesta', 'respuesta_alt')")}
    ids = dict(conn.execute("SELECT user_id, id FROM comentarios").fetchall())
    assert hechas == {(ids[f"perfil:{ANA}"], "dm"), (ids[f"perfil:{ANA}"], "respuesta"),
                      (ids[f"perfil:{EVA}"], "dm"), (ids[f"perfil:{EVA}"], "respuesta"),
                      (ids[f"perfil:{LUIS}"], "respuesta_alt")}
    # El teléfono de Ana por Messenger: lead, correo y confirmación (un mensaje más en su chat).
    [lead] = conn.execute("SELECT * FROM leads").fetchall()
    assert lead["user_id"] == f"perfil:{ANA}" and lead["telefono"] and lead["correo_en"]
    assert any("Persona 1001" in a for a in correos)
    assert sum(1 for m in fb.chats[ANA] if m["propio"]) == 2
    assert any(m["texto"] in textos.TEXTOS_DE_FABRICA["confirmar_numero"] for m in fb.chats[ANA] if m["propio"])
    # Cada trabajo pasó por el diario del agente y ninguno quedó a medias.
    assert conn.execute("SELECT COUNT(*) FROM trabajos_perfil WHERE estado IN ('pendiente', 'entregado')"
                        ).fetchone()[0] == 0
    assert agente.diario.sin_entregar() == []
