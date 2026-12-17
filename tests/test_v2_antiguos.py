"""Plan 2.0, tarea 15 (D4): lo antiguo solo si el usuario lo pide (apagado de fábrica) y, encendido, con el flujo nuevo:
respuesta pública → 5 s → DM (§4.2-4.4), un reintento del DM a los 5 min y nunca dos DMs a la misma persona por
publicación. Sin respuesta alternativa, de desborde ni de error."""

import random
import re
from datetime import timedelta

import pytest
from canal_falso import PLATAFORMA, CanalFalso, perfil_activo
from conftest import AHORA
from test_antiguos_perfil import LANDING, antiguo, chat, fila

from bot import alertas, config, procesar, textos
from bot.canal import PERFIL, ParadaCanal
from bot.graph import ErrorRed
from bot.perfil import antiguos


@pytest.fixture
def base(conn, monkeypatch):
    monkeypatch.setattr(alertas, "_enviar", lambda asunto, cuerpo, dest, adjunto=None: True)
    textos.sembrar(conn)
    config.guardar(conn, "landing", LANDING)
    config.guardar(conn, "perfil_modo_prueba", False)
    config.guardar(conn, "perfil_antiguos", True)
    perfil_activo(conn)
    return conn


@pytest.fixture
def canal():
    return CanalFalso()


def atender(conn, canal, ahora=AHORA):
    return antiguos.atender(conn, canal, ahora, random.Random(1))


def lote(conn, canal, ahora):
    return procesar.procesar_lote(conn, canal, ahora, random.Random(1), maximo=1, canal=PERFIL)


def tipo_texto(conn, texto_id):
    return conn.execute("SELECT tipo FROM textos WHERE id = ?", (texto_id,)).fetchone()[0]


def test_antiguos_apagado_de_fabrica(conn, monkeypatch):
    """D4: de fábrica apagado, el panel lo enseña apagado y no se atiende nada antiguo (ni comentarios ni chats)."""
    from test_panel_perfil import CLAVE, entrar, nuevo_cliente, perfil

    monkeypatch.setattr(alertas, "_enviar", lambda asunto, cuerpo, dest, adjunto=None: True)
    assert config.leer(conn, "perfil_antiguos") is False
    textos.sembrar(conn)
    config.guardar(conn, "landing", LANDING)
    config.guardar(conn, "perfil_modo_prueba", False)
    perfil_activo(conn)
    (config.carpeta_datos() / ".env").write_text(f"PANEL_CONTRASENA={CLAVE}\n", encoding="utf-8")
    c = nuevo_cliente()
    assert entrar(c).status_code == 303
    html = perfil(c).get("/ajustes").text
    casilla = re.search(r'<input[^>]*name="perfil_antiguos"[^>]*>', html)
    assert casilla and "checked" not in casilla.group(0)

    cid = antiguo(conn, 1, "Ventas")
    uid = chat(conn, "301", [(False, "info")])
    canal = CanalFalso()
    assert antiguos.puede(conn, AHORA) is False
    assert atender(conn, canal) is False and canal.llamadas == []
    assert (fila(conn, cid)["estado"], fila(conn, cid)["motivo"]) == ("saltado", "anterior")
    assert conn.execute("SELECT resultado FROM contactos WHERE user_id = ?", (uid,)).fetchone()[0] is None
    assert antiguos.enviados_24h(conn, AHORA) == 0


def test_antiguo_respuesta_publica_5_s_y_despues_el_dm(base, canal):
    """Encendido: primero la respuesta pública (texto «respuesta»), el DM a los 5 s por la cola de siempre."""
    cid = antiguo(base, 1, "VENTAS!!")
    assert atender(base, canal) is True
    assert [m for m, _ in canal.llamadas] == ["responder_comentario"]
    c = fila(base, cid)
    assert (c["estado"], c["publica_en"], c["dm_en"]) == (procesar.PUBLICA_ENVIADA, c["publica_en"], None)
    assert c["publica_en"] and c["listo_desde"] == procesar.iso(AHORA + timedelta(seconds=5))
    assert tipo_texto(base, c["publica_texto_id"]) == "respuesta"
    assert antiguos.enviados_24h(base, AHORA) == 1
    # Antes de los 5 s no sale nada; tampoco otro antiguo mientras su DM espera.
    antiguo(base, 2, "info")
    assert lote(base, canal, AHORA + timedelta(seconds=4)) == 0
    assert atender(base, canal, AHORA + timedelta(seconds=4)) is False
    lote(base, canal, AHORA + timedelta(seconds=5))
    assert [m for m, _ in canal.llamadas] == ["responder_comentario", "enviar_dm_comentario"]
    c = fila(base, cid)
    assert c["estado"] == "completado" and c["dm_en"] and c["motivo"] is None
    assert "utm_content=perfil-500" in canal.enviados[0][1]
    assert tipo_texto(base, c["dm_texto_id"]) == "dm"
    usados = {r[0] for r in base.execute("SELECT DISTINCT t.tipo FROM acciones a JOIN textos t ON t.id = a.texto_id")}
    assert usados == {"respuesta", "dm"}  # nada de respuesta_alt, _desborde ni _error


def test_antiguo_dm_que_falla_un_reintento_a_los_5_min(base, canal):
    canal.poner("enviar_dm_comentario", ErrorRed("enviar_dm: antes_de_enviar", quiza_enviado=False))
    cid = antiguo(base, 1)
    atender(base, canal)
    lote(base, canal, AHORA + timedelta(seconds=5))
    c = fila(base, cid)
    assert c["estado"] == "reintentar"
    assert c["listo_desde"] == procesar.iso(AHORA + timedelta(seconds=5) + procesar.REINTENTO_DM_V2)
    lote(base, canal, AHORA + timedelta(minutes=5, seconds=5))
    assert (fila(base, cid)["estado"], fila(base, cid)["motivo"]) == ("fallido", procesar.DM_FALLIDO)
    assert len(canal.de("enviar_dm_comentario")) == 2 and len(canal.de("responder_comentario")) == 1


def test_antiguo_nunca_dos_dms_a_la_misma_persona(base, canal):
    """Dos comentarios antiguos de la misma persona en la misma publicación (y otro en otra): un solo mensaje."""
    a = antiguo(base, 1, persona="42", hace_dias=3)
    antiguo(base, 2, "info", persona="42", hace_dias=5)
    antiguo(base, 3, "venta", persona="42", post="perfil:700", hace_dias=6)
    momento = AHORA
    while atender(base, canal, momento):
        lote(base, canal, momento + timedelta(seconds=5))
        momento += timedelta(minutes=2)
    assert [x[0] for x in canal.de("responder_comentario")] == [a]
    assert [x[0] for x in canal.de("enviar_dm_comentario")] == [a]


def test_antiguo_dm_en_el_aire_no_se_repite(base, canal):
    canal.poner("enviar_dm_comentario", ErrorRed("enviar_dm: tras_enviar", quiza_enviado=True))
    cid = antiguo(base, 1)
    atender(base, canal)
    lote(base, canal, AHORA + timedelta(seconds=5))
    c = fila(base, cid)
    assert (c["estado"], c["motivo"]) == ("completado", procesar.DM_INCIERTO) and c["dm_en"]
    lote(base, canal, AHORA + timedelta(minutes=10))
    assert atender(base, canal, AHORA + timedelta(minutes=10)) is False
    assert len(canal.de("enviar_dm_comentario")) == 1


def test_parada_sin_enviar_en_la_publica_vuelve_a_lo_antiguo(base, canal):
    """Nada salió: el comentario vuelve a `saltado/anterior` (no se queda en la cola de lo nuevo) y no cuenta."""
    canal.poner("responder_comentario", ParadaCanal("captcha", sin_enviar=True))
    cid = antiguo(base, 1)
    with pytest.raises(ParadaCanal):
        atender(base, canal)
    c = fila(base, cid)
    assert (c["estado"], c["motivo"], c["intentos"]) == ("saltado", "anterior", 0)
    assert antiguos.enviados_24h(base, AHORA) == 0 and canal.de("enviar_dm_comentario") == []


def test_comentario_antiguo_que_ya_no_existe_sin_dm(base, canal):
    canal.poner("responder_comentario", {"existe": False})
    cid = antiguo(base, 1)
    assert atender(base, canal) is True
    assert (fila(base, cid)["estado"], fila(base, cid)["motivo"]) == ("saltado", procesar.NO_EXISTE)
    lote(base, canal, AHORA + timedelta(seconds=5))
    assert canal.de("enviar_dm_comentario") == [] and antiguos.enviados_24h(base, AHORA) == 0


def test_chats_antiguos_siguen_con_su_palabra(base, canal):
    """El filtro de palabras de lo antiguo se queda (tasks.md: solo se quita si Cristian lo pide)."""
    chat(base, "301", [(False, "hola")])
    assert atender(base, canal) is False
    uid = chat(base, "302", [(False, "info porfa")])
    assert atender(base, canal) is True
    assert [a[0] for a in canal.de("enviar_mensaje")] == [uid]
    assert base.execute("SELECT plataforma FROM contactos WHERE user_id = ?", (uid,)).fetchone()[0] == PLATAFORMA
