"""Plan 2.0 (tarea 4, D2 y P1): el orden nuevo en los dos canales, Página y perfil.

Respuesta pública → 5 s → DM. Si el comentario ya no existe, no hay DM. Si la pública falla, el DM sale igual. Un
solo DM por persona y publicación. Lo que quedó «en el aire» nunca se repite. Con el `CanalFalso` (la misma
interfaz que `Graph` y `PerfilRemoto`): nada sale a internet ni abre un navegador.
"""

from __future__ import annotations

import random
from datetime import timedelta

import pytest
from canal_falso import CanalFalso, meter_perfil, perfil_activo
from conftest import AHORA, meter_comentario
from conftest import PAGINA as PAGE_ID

from bot import alertas, config, procesar, textos
from bot.canal import PAGINA, PERFIL, ErrorPerfil, ParadaCanal
from bot.graph import ErrorRed

NOMBRES = {"responder_comentario": "responder", "enviar_dm_comentario": "dm"}


class Falso(CanalFalso):
    """`llamadas` como la lista de los tests del plan: ["responder", "dm", …]."""

    @property
    def pasos(self) -> list[str]:
        return [NOMBRES[m] for m, _ in self.llamadas if m in NOMBRES]


@pytest.fixture(params=[PAGINA, PERFIL], ids=["pagina", "perfil"])
def canal(request):
    return request.param


@pytest.fixture
def base(conn, monkeypatch, canal):
    monkeypatch.setattr(alertas, "_enviar", lambda asunto, cuerpo, dest, adjunto=None: True)
    textos.sembrar(conn)
    config.guardar(conn, "landing", "https://salvaje.com/info")
    config.guardar(conn, "modo_prueba", False)
    config.guardar(conn, "perfil_modo_prueba", False)
    perfil_activo(conn)
    return conn


@pytest.fixture
def falso(canal):
    return Falso(PAGE_ID if canal is PAGINA else f"perfil:{100200300}")


def meter(conn, canal, n: int, persona: str = "777") -> str:
    if canal is PAGINA:
        return meter_comentario(conn, f"c{n}", f"Persona {persona}", user_id=f"psid-{persona}")
    return meter_perfil(conn, n, persona=persona)


def uno(conn, falso, cid, canal, ahora=AHORA):
    return procesar.procesar_comentario(conn, falso, cid, ahora, random.Random(1), canal)


def fila(conn, cid):
    return conn.execute("SELECT * FROM comentarios WHERE id = ?", (cid,)).fetchone()


def test_publica_primero_y_dm_despues(base, falso, canal):
    cid = meter(base, canal, 1)
    assert uno(base, falso, cid, canal) == "publica_enviada" and falso.pasos == ["responder"]
    assert uno(base, falso, cid, canal, AHORA + timedelta(seconds=5)) == "completado"
    assert falso.pasos == ["responder", "dm"]
    c = fila(base, cid)
    assert c["publica_en"] and c["dm_en"] and c["publica_texto_id"] and c["dm_texto_id"]


def test_la_publica_es_una_de_las_variantes_y_el_dm_lleva_el_enlace(base, falso, canal):
    cid = meter(base, canal, 1)
    uno(base, falso, cid, canal)
    uno(base, falso, cid, canal, AHORA + timedelta(seconds=5))
    publica = falso.de("responder_comentario")[0][1]
    dm = falso.de("enviar_dm_comentario")[0][1]
    pila = textos.nombre_de_pila(fila(base, cid)["nombre"])
    assert publica in [textos.rellenar(t, pila, None) for t in textos.TEXTOS_DE_FABRICA["respuesta"]]
    assert "https://salvaje.com/info" in dm


def test_no_dm_antes_de_5_s(base, falso, canal):
    cid = meter(base, canal, 1)
    uno(base, falso, cid, canal)
    assert uno(base, falso, cid, canal, AHORA + timedelta(seconds=4)) == "publica_enviada"
    assert "dm" not in falso.pasos


def test_comentario_borrado_sin_dm(base, falso, canal):
    if canal is PAGINA:  # la Página: Meta no deja responder y el comentario ya no existe
        from bot.graph import GraphError
        falso.poner("responder_comentario", GraphError("no existe", 400, 100, 33)).poner("comentario_existe", False)
    else:  # el perfil: el agente abrió el comentario y no estaba
        falso.poner("responder_comentario", {"id": None, "via": None, "existe": False})
    cid = meter(base, canal, 1)
    assert uno(base, falso, cid, canal) == "saltado" and "dm" not in falso.pasos
    assert fila(base, cid)["motivo"] == "no_existe"
    assert uno(base, falso, cid, canal, AHORA + timedelta(minutes=10)) == "saltado" and "dm" not in falso.pasos


def test_publica_falla_dos_veces_y_dm_sale_igual(base, falso, canal):
    falso.poner("responder_comentario", ErrorRed("no se pudo", quiza_enviado=False))
    cid = meter(base, canal, 1)
    assert uno(base, falso, cid, canal) == "publica_enviada"
    assert falso.pasos == ["responder", "responder"]
    assert fila(base, cid)["motivo"] == "publica_fallida" and fila(base, cid)["publica_en"] is None
    assert uno(base, falso, cid, canal, AHORA + timedelta(seconds=5)) == "completado"
    assert falso.pasos == ["responder", "responder", "dm"]


def test_sin_caja_del_perfil_no_se_repite_y_dm_sale_igual(base, falso, canal):
    """contracts/agente-vps.md: `sin_caja` = el agente ya hizo el reintento y la @mención: el VPS no repite."""
    e = ErrorRed("responder: sin_caja", quiza_enviado=False)
    e.sin_caja = True
    falso.poner("responder_comentario", e)
    cid = meter(base, canal, 1)
    assert uno(base, falso, cid, canal) == "publica_enviada" and falso.pasos == ["responder"]
    assert fila(base, cid)["motivo"] == "publica_fallida"


def _otra_publicacion() -> ErrorRed:
    e = ErrorRed("responder: otra_publicacion la página abierta no es la publicación pedida", quiza_enviado=False)
    e.otra_publicacion = True
    return e


def test_otra_publicacion_no_manda_dm_y_vuelve_a_la_cola(base, falso, canal):
    """CONTRATOS §45: la página abierta no era la publicación pedida → nada escrito, sin DM; se reintenta a los 5 min."""
    falso.poner("responder_comentario", _otra_publicacion(), {"respuesta_id": "r1", "via": "mencion", "existe": True})
    cid = meter(base, canal, 1)
    assert uno(base, falso, cid, canal) == "pendiente" and falso.pasos == ["responder"]
    c = fila(base, cid)
    assert c["motivo"] is None and c["intentos"] == 1 and c["publica_en"] is None and c["dm_en"] is None
    assert uno(base, falso, cid, canal, AHORA + timedelta(minutes=1)) == "pendiente"  # aún no le toca
    assert falso.pasos == ["responder"]
    assert uno(base, falso, cid, canal, AHORA + timedelta(minutes=5)) == "publica_enviada"  # 2.º intento: bien
    assert uno(base, falso, cid, canal, AHORA + timedelta(minutes=5, seconds=5)) == "completado"
    assert falso.pasos == ["responder", "responder", "dm"]


def test_otra_publicacion_agotados_los_intentos_queda_fallido_sin_dm(base, falso, canal):
    falso.poner("responder_comentario", _otra_publicacion())
    cid = meter(base, canal, 1)
    assert uno(base, falso, cid, canal) == "pendiente"
    assert uno(base, falso, cid, canal, AHORA + timedelta(minutes=5)) == "fallido"
    for minutos in (6, 30, 60 * 24):
        assert uno(base, falso, cid, canal, AHORA + timedelta(minutes=minutos)) == "fallido"
    assert falso.pasos == ["responder", "responder"]  # nunca el DM
    c = fila(base, cid)
    assert c["motivo"] is None and c["dm_en"] is None and c["publica_en"] is None
    assert "otra_publicacion" in c["ultimo_error"]


def test_otra_publicacion_reintentar_del_registro_vuelve_a_pendiente(base, falso, canal):
    """Nada se publicó: «Reintentar» lo devuelve a `pendiente` (pública y después DM), nunca directo al DM."""
    falso.poner("responder_comentario", _otra_publicacion())
    cid = meter(base, canal, 1)
    uno(base, falso, cid, canal)
    uno(base, falso, cid, canal, AHORA + timedelta(minutes=5))
    assert procesar.reintentar(base, cid, AHORA + timedelta(minutes=10))
    assert fila(base, cid)["estado"] == "pendiente"


def test_publica_en_el_aire_no_se_repite_y_pasa_al_dm(base, falso, canal):
    falso.poner("responder_comentario", ErrorRed("tiempo agotado", quiza_enviado=True))
    cid = meter(base, canal, 1)
    assert uno(base, falso, cid, canal) == "publica_enviada" and falso.pasos == ["responder"]
    assert fila(base, cid)["motivo"] == "publica_incierta"
    assert uno(base, falso, cid, canal, AHORA + timedelta(seconds=5)) == "completado"
    assert falso.pasos == ["responder", "dm"]


def test_tres_comentarios_misma_persona_un_solo_dm(base, falso, canal):
    cids = [meter(base, canal, n) for n in (1, 2, 3)]
    # Cristian, 18 dic: 30-60 s entre un comentario y el siguiente, también en la Página (antes, públicas seguidas)
    for i, cid in enumerate(cids):
        assert uno(base, falso, cid, canal, AHORA + timedelta(seconds=61 * i)) == "publica_enviada"
    for i, cid in enumerate(cids):
        assert uno(base, falso, cid, canal, AHORA + timedelta(seconds=61 * 3 + 5 + i)) == "completado"
    assert falso.pasos.count("dm") == 1 and falso.pasos.count("responder") == 3
    assert [fila(base, c)["motivo"] for c in cids] == [None, "ya_atendido", "ya_atendido"]


def test_con_dm_ya_dado_otro_comentario_suyo_se_salta(base, falso, canal):
    primero, segundo = meter(base, canal, 1), meter(base, canal, 2)
    uno(base, falso, primero, canal)
    uno(base, falso, primero, canal, AHORA + timedelta(seconds=5))
    assert uno(base, falso, segundo, canal, AHORA + timedelta(seconds=10)) == "saltado"
    assert falso.pasos == ["responder", "dm"]


def test_dm_en_el_aire_no_se_repite(base, falso, canal):
    falso.poner("enviar_dm_comentario", ErrorRed("enviar_dm: ya_empezado", quiza_enviado=True))
    cid = meter(base, canal, 1)
    uno(base, falso, cid, canal)
    assert uno(base, falso, cid, canal, AHORA + timedelta(seconds=5)) == "completado"
    assert uno(base, falso, cid, canal, AHORA + timedelta(minutes=10)) == "completado"
    assert falso.pasos.count("dm") == 1
    c = fila(base, cid)
    assert c["motivo"] == "dm_incierto" and c["dm_en"]


def test_proceso_muerto_con_el_dm_encargado_no_se_repite(base, falso, canal):
    """Si el proceso se cae con el DM encargado, la marca `dm_incierto` ya está guardada: cuenta como enviado."""
    cid = meter(base, canal, 1)
    uno(base, falso, cid, canal)
    with base:
        base.execute("UPDATE comentarios SET motivo = 'dm_incierto', listo_desde = NULL WHERE id = ?", (cid,))
    assert uno(base, falso, cid, canal, AHORA + timedelta(seconds=5)) == "completado" and "dm" not in falso.pasos


def test_dm_falla_un_reintento_a_los_5_min_y_despues_fallido(base, falso, canal):
    falso.poner("enviar_dm_comentario", ErrorRed("no se pudo", quiza_enviado=False))
    cid = meter(base, canal, 1)
    uno(base, falso, cid, canal)
    assert uno(base, falso, cid, canal, AHORA + timedelta(seconds=5)) == "reintentar"
    assert uno(base, falso, cid, canal, AHORA + timedelta(minutes=4)) == "reintentar"  # aún no toca
    assert falso.pasos == ["responder", "dm"]
    assert uno(base, falso, cid, canal, AHORA + timedelta(minutes=6)) == "fallido"
    assert falso.pasos == ["responder", "dm", "dm"] and fila(base, cid)["motivo"] == "dm_fallido"


def test_persona_que_no_acepta_mensajes_queda_completada(base, falso, canal):
    falso.poner("enviar_dm_comentario", ErrorPerfil("destinatario_restringido", "perfil/cerrado"))
    cid = meter(base, canal, 1)
    uno(base, falso, cid, canal)
    assert uno(base, falso, cid, canal, AHORA + timedelta(seconds=5)) == "completado"
    assert fila(base, cid)["motivo"] == "no_acepta_dm"


def test_parada_en_la_publica_sin_escribir_vuelve_a_la_cola(base, falso, canal):
    falso.poner("responder_comentario", ParadaCanal("verificacion", sin_enviar=True))
    cid = meter(base, canal, 1)
    with pytest.raises(ParadaCanal):
        uno(base, falso, cid, canal)
    c = fila(base, cid)
    assert c["estado"] == "pendiente" and c["motivo"] is None


def test_modo_prueba_no_publica_ni_manda(base, falso, canal):
    config.guardar(base, "perfil_modo_prueba" if canal is PERFIL else "modo_prueba", True)
    cid = meter(base, canal, 1)
    assert uno(base, falso, cid, canal) == "simulado" and falso.pasos == []


def test_el_lote_hace_la_publica_y_espera_al_dm(base, falso, canal):
    """El lote no adelanta la pública del siguiente mientras uno espera sus 5 s para el DM."""
    primero, segundo = meter(base, canal, 1, persona="1"), meter(base, canal, 2, persona="2")
    procesar.procesar_lote(base, falso, AHORA, random.Random(1), canal=canal)
    assert falso.pasos == ["responder"] and fila(base, segundo)["estado"] == "pendiente"
    procesar.procesar_lote(base, falso, AHORA + timedelta(seconds=2), random.Random(1), canal=canal)
    assert falso.pasos == ["responder"]
    procesar.procesar_lote(base, falso, AHORA + timedelta(seconds=5), random.Random(1), canal=canal)
    assert falso.pasos[:2] == ["responder", "dm"] and fila(base, primero)["estado"] == "completado"


def test_pagina_me_gusta_opcional_tras_la_publica(base, falso, canal):
    """El «me gusta» de la Página (apagado de fábrica) sigue tras la respuesta pública; en el perfil, nunca."""
    if canal is PERFIL:
        pytest.skip("el perfil no tiene «me gusta» (canal.me_gusta False)")
    config.guardar(base, "me_gusta", True)
    cid = meter(base, canal, 1)
    uno(base, falso, cid, canal)
    assert [m for m, _ in falso.llamadas][:2] == ["responder_comentario", "me_gusta"]


# ---------------------------------------------------------------- tarea 12 (P5, P7, P8)


def test_comentario_con_insulto_se_atiende(base, falso, canal):
    """P5: sin filtro de palabras ofensivas. Un insulto recibe respuesta y DM como cualquiera."""
    cid = meter(base, canal, 1)
    with base:
        base.execute("UPDATE comentarios SET texto = 'eres un IDIOTA' WHERE id = ?", (cid,))
    assert uno(base, falso, cid, canal) == "publica_enviada"
    assert uno(base, falso, cid, canal, AHORA + timedelta(seconds=5)) == "completado"
    assert falso.pasos == ["responder", "dm"]


def test_comentario_propio_se_salta(base, falso, canal):
    """P8: el bot no se responde a sí mismo. P7: una respuesta dentro de otro comentario se salta."""
    if canal is PAGINA:
        cid = meter_comentario(base, "c9", "SALVAJE", user_id=PAGE_ID)
    else:
        cid = meter(base, canal, 9, persona="100200300")
    assert uno(base, falso, cid, canal) == "saltado" and fila(base, cid)["motivo"] == "propio"
    otro = meter(base, canal, 2, persona="888")
    with base:
        base.execute("UPDATE comentarios SET es_respuesta = 1 WHERE id = ?", (otro,))
    assert uno(base, falso, otro, canal) == "saltado" and fila(base, otro)["motivo"] == "respuesta_a_comentario"
    assert falso.pasos == []


def test_pagina_5xx_en_la_publica_no_se_repite(base, falso, canal):
    """Revisión de la fase 2 (I2): un 5xx de Meta pudo publicar la respuesta. No se repite: se pasa al DM."""
    from bot.graph import GraphError
    falso.poner("responder_comentario", GraphError("Meta caída", 500))
    cid = meter(base, canal, 1)
    assert uno(base, falso, cid, canal) == "publica_enviada" and falso.pasos == ["responder"]
    assert fila(base, cid)["motivo"] == "publica_incierta"
    assert uno(base, falso, cid, canal, AHORA + timedelta(seconds=5)) == "completado"
    assert falso.pasos == ["responder", "dm"]


def test_pagina_4xx_en_la_publica_se_reintenta_una_vez(base, falso, canal):
    """Un 4xx corriente es un «no» seguro de Meta: nada se publicó y se puede probar otra vez."""
    from bot.graph import GraphError
    falso.poner("responder_comentario", GraphError("no", 400))
    cid = meter(base, canal, 1)
    assert uno(base, falso, cid, canal) == "publica_enviada"
    assert falso.pasos == ["responder", "responder"] and fila(base, cid)["motivo"] == "publica_fallida"


def test_publica_que_la_computadora_no_empezo_vuelve_a_la_cola(base, falso, canal):
    """Revisión de la fase 2: un trabajo que la computadora no llegó a tocar (`no_empezado`) no gasta intentos ni se
    da por fallido: el comentario sigue `pendiente` y sale cuando vuelva, con su respuesta pública."""
    e = ErrorRed("responder: no_empezado (sin entregar a la computadora)", quiza_enviado=False)
    e.no_empezado = True
    falso.poner("responder_comentario", e, {"id": "r1", "existe": True})
    cid = meter(base, canal, 1)
    assert uno(base, falso, cid, canal) == "pendiente" and falso.pasos == ["responder"]
    assert fila(base, cid)["motivo"] is None and fila(base, cid)["publica_en"] is None
    assert uno(base, falso, cid, canal, AHORA + timedelta(minutes=2)) == "publica_enviada"
    assert falso.pasos == ["responder", "responder"] and fila(base, cid)["publica_en"]
