"""CONTRATOS §40 (decisión del usuario, 15 dic): respuesta pública en reels con la caja fuera del comentario,
diagnóstico de la caja, lectura sin «Más recientes» y biografía larga. Chrome real sin ventana contra el Facebook
falso (tests/falso_facebook.py): nada sale a internet."""

from __future__ import annotations

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright no está instalado (uv sync --group perfil)")

from falso_facebook import Comentario, Publicacion
from test_pantallas_facebook import B, Pulsar, falso, fb, nav  # noqa: F401 — fixtures del Facebook falso

from bot.agente.pantallas import AvisoFacebook, ErrorPantalla, SinCaja, comentarios
from bot.agente.pantallas import perfil as pantalla_perfil

TEXTO = "Ya te lo mandé, revisa tus mensajes"


def reel(pid: str, rara: str, **extra) -> Publicacion:
    """Un reel con dos comentarios: «Otra Persona» (arriba) y «La Buena» (al que se responde)."""
    return Publicacion(pid, [Comentario("8801", "1881", "Otra Persona", "Ventas"),
                             Comentario("8802", "1882", "La Buena", "Ventas")],
                       reel=True, panel_cerrado=True, rara=rara, **extra)


# ---------------------------------------------------------------- 1. respuesta pública en reels


@pytest.mark.parametrize("rara", ["caja_fija", "caja_fija_mencion", "caja_fija_foco", "caja_abajo"])
def test_reel_responde_en_la_caja_de_fuera_del_comentario(fb, falso, rara):
    """Reel real (15 dic): la caja de responder no está dentro del artículo. O se reutiliza la caja fija de abajo
    («Write a comment…» → «Replying to <nombre>», la mención o solo el foco), o sale una nueva al final de la página.
    Antes: «No apareció el cuadro para responder…» siempre. Ahora se escribe en ella y cuelga de SU comentario."""
    falso.publicaciones["40"] = reel("40", rara)
    pulsar = Pulsar()
    r = fb.responder(f"{B}/reel/40", "8802", TEXTO, pulsar)
    assert r["via"] == "respuesta" and r["respuesta_id"]
    assert [p["padre"] for p in falso.publicados] == ["8802"]
    assert pulsar.veces == 1


def test_reel_con_dos_cajas_posibles_no_escribe_en_ninguna(fb, falso):
    """Si la caja fija dice «Replying to La Buena» y además sale otra nueva «Reply to La Buena», hay dos candidatas:
    no se escribe (nunca a ciegas) y el error dice cuántas había. Plan 2.0: tras el reintento, tampoco hay caja de la
    publicación para la @mención (la fija ya no dice «Write a comment…») → `sin_caja`."""
    falso.publicaciones["41"] = reel("41", "caja_doble")
    pulsar = Pulsar()
    with pytest.raises(SinCaja) as e:
        fb.responder(f"{B}/reel/41", "8802", TEXTO, pulsar)
    assert pulsar.veces == 0 and falso.publicados == []
    assert "candidatas=2" in e.value.detalle


def test_reel_caja_fija_colgada_de_otro_comentario_sigue_parando(fb, falso):
    """§27/§28 siguen: aunque la caja sea la fija de abajo, si la respuesta cuelga de otro comentario se para."""
    falso.publicaciones["42"] = reel("42", "caja_fija", padre_falso="8801")
    with pytest.raises(AvisoFacebook) as e:
        fb.responder(f"{B}/reel/42", "8802", TEXTO, Pulsar())
    assert e.value.clase == "desconocido" and "8801" in e.value.detalle


# ---------------------------------------------------------------- 2. diagnóstico de la caja


def test_sin_caja_el_error_lleva_un_resumen_de_las_cajas(fb, falso, monkeypatch):
    """Para calibrar con el Facebook real: cuántas cajas había, sus aria-label y si la previa cambió."""
    falso.publicaciones["43"] = Publicacion("43", [Comentario("8830", "1830", "Sin Caja", "info")], rara="sin_caja")
    monkeypatch.setattr(comentarios, "RE_CAJA_PUBLICACION", r"^nunca$")  # Plan 2.0: sin @mención posible
    pulsar = Pulsar()
    with pytest.raises(SinCaja) as e:
        fb.responder(f"{B}/43", "8830", TEXTO, pulsar)
    assert pulsar.veces == 0 and falso.publicados == []
    detalle = e.value.detalle
    assert "cajas=1" in detalle and "candidatas=0" in detalle and "Escribe un comentario" in detalle
    assert "cambió=no" in detalle
    resumen = detalle.split("[", 1)[1].split("]", 1)[0]
    assert len(resumen) <= 300


# ---------------------------------------------------------------- 3. lectura sin «Más recientes»


def test_sin_mas_recientes_se_pide_todos_los_comentarios(fb, falso):
    falso.sin_recientes = True
    r = fb.leer_comentarios(f"{B}/5", {"9008"}, completo=False)
    assert r["orden"] == "todos" and r["filtro"] is False
    assert "todos" in falso.ordenes
    assert {f"{9000 + i}" for i in range(1, 9)} <= {c["id"] for c in r["comentarios"]}


def test_sin_mas_recientes_ni_todos_avisa_de_que_va_por_relevantes(fb, falso):
    falso.sin_recientes = falso.sin_todos = True
    r = fb.leer_comentarios(f"{B}/5", {"9008"}, completo=False)
    assert r["orden"] == "relevantes" and r["filtro"] is False
    assert set(r) >= {"comentarios", "filtro", "fin", "conocido", "origen"}  # el formato de siempre sigue


def test_con_mas_recientes_el_orden_es_recientes(fb, falso):
    r = fb.leer_comentarios(f"{B}/5", set(), completo=False)
    assert r["orden"] == "recientes" and r["filtro"] is True


# ---------------------------------------------------------------- 4. URLs de reel y biografía larga


def test_leer_y_responder_un_reel_por_su_url_watch(fb, falso):
    """El servidor da de alta reels desde la URL de un aviso: /reel/<id>/?… o /watch/?v=<id>."""
    for url in (f"{B}/watch/?v=12", f"{B}/reel/12/?s=notification&notif_id=3"):
        r = fb.leer_comentarios(url, set(), completo=False)
        assert "9700" in {c["id"] for c in r["comentarios"]}, url
    r = fb.responder(f"{B}/watch/?v=12", "9700", TEXTO, Pulsar())
    assert r["via"] == "respuesta" and [p["padre"] for p in falso.publicados] == ["9700"]


def test_biografia_baja_mas_cuando_se_piden_mas_publicaciones(fb, falso):
    """`publicaciones(maximo=100)` bajaba solo 4 veces: con 8 por bajada, 40 reels como mucho."""
    falso.bio_por_bajada = 8
    for i in range(100):
        falso.publicaciones[str(600 + i)] = Publicacion(str(600 + i), reel=True)
    pubs = pantalla_perfil.publicaciones(fb.contexto(), "100", reels=True, maximo=100)
    assert len([p for p in pubs if p["tipo"] == "reel"]) == 100
    # Por defecto (30) sigue como antes.
    pubs = pantalla_perfil.publicaciones(fb.contexto(), "100", reels=True)
    assert len([p for p in pubs if p["tipo"] == "reel"]) == 30


def test_reel_caja_fija_no_borra_la_mencion(fb, falso):
    """§40.7: en la caja de fuera del comentario no se borra la mención «Nombre» que pone Facebook (borrarla puede
    quitar el modo respuesta y la respuesta saldría suelta → parada). Se escribe detrás de ella y cuelga del suyo."""
    falso.publicaciones["43"] = reel("43", "caja_fija_estricta")
    r = fb.responder(f"{B}/reel/43", "8802", TEXTO, Pulsar())
    assert r["via"] == "respuesta" and r["respuesta_id"]
    assert [p["padre"] for p in falso.publicados] == ["8802"]
    assert falso.publicados[0]["texto"].replace("\xa0", " ").split() == ["La", "Buena", *TEXTO.split()]


# ---------------------------------------------------------------- 5. el visor pasa solo a otro reel (§44)


def _reel_que_pasa(falso, video_ignora_pausa: bool = False) -> None:
    """Reel 60 del cliente (muchos comentarios, «Más recientes» no se puede poner) cuyo visor pasa solo al reel 61
    de otra cuenta al pedir más comentarios, como el 16 dic: 236 comentarios en inglés de otro reel guardados como
    de la publicación del cliente y un DM a un desconocido."""
    falso.sin_recientes = falso.sin_todos = True
    propios = [Comentario(str(6000 + i), str(1600 + i), f"Cliente {i}", "Ventas", relevante=i < 2) for i in range(30)]
    ajenos = [Comentario(str(6100 + i), str(1700 + i), f"Stranger {i}", "Iron sharpens iron", relevante=True)
              for i in range(30)]
    falso.publicaciones["60"] = Publicacion("60", propios, reel=True, panel_cerrado=True, pasa_a="61",
                                            video_ignora_pausa=video_ignora_pausa)
    falso.publicaciones["61"] = Publicacion("61", ajenos, reel=True, dueno="61500000000000")


def test_si_el_visor_pasa_a_otro_reel_la_lectura_se_descarta(fb, falso):
    """CONTRATOS §44: si la dirección deja de ser la del reel pedido, no se devuelve NINGÚN comentario (ni los de
    antes de pasar: la lectura entera queda en duda) y el error lo dice. Aquí el vídeo sigue aunque se pause (la
    pausa de §44.5 c falla): `_sigue_en` es la red de seguridad."""
    _reel_que_pasa(falso, video_ignora_pausa=True)
    with pytest.raises(ErrorPantalla) as e:
        fb.leer_comentarios(f"{B}/reel/60", set(), completo=True)
    assert "otra publicación" in e.value.detalle and "61" in e.value.detalle


def test_con_el_video_pausado_el_reel_no_pasa_y_se_lee_entero(fb, falso):
    """CONTRATOS §44.5 c: mientras se leen los comentarios, el vídeo del reel queda en pausa (y sin terminar), así
    que el visor no pasa solo al reel siguiente: la lectura del 60 termina y trae solo SUS comentarios."""
    _reel_que_pasa(falso)
    r = fb.leer_comentarios(f"{B}/reel/60", set(), completo=True)
    ids = {c["id"] for c in r["comentarios"]}
    assert ids == {"6000", "6001"}  # sin «Más recientes» ni «Todos» solo salen los «más relevantes» del 60
    assert not any(i.startswith("61") for i in ids)


def test_id_de_publicacion_de_la_url():
    from bot.agente.pantallas.comentarios import id_reel

    assert id_reel(f"{B}/reel/60") == "60"
    assert id_reel(f"{B}/reel/60/?s=notification&notif_id=3") == "60"
    assert id_reel(f"{B}/watch/?v=12") == "12"
    assert id_reel(f"{B}/cuenta/posts/5") is None  # una publicación normal no se compara (Facebook la redirige a pfbid)
