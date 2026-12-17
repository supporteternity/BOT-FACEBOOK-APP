"""Plan 2.0, fase 2 (tareas 9-12): lo que se quita no vuelve."""

from bot.agente import trabajos


def test_tipo_ya_respondido_no_existe():
    """Tarea 9 (C5): la respuesta pública ya abre el comentario; no hay un trabajo aparte para comprobarla."""
    assert "ya_respondido" not in trabajos.TIPOS


def test_tipo_dm_ya_enviado_no_existe():
    """Tarea 10 (C1): lo que impide un DM doble es el diario del agente, no ir a mirar el chat."""
    from bot.perfil import trabajos as trabajos_perfil

    assert "dm_ya_enviado" not in trabajos.TIPOS
    assert "dm_ya_enviado" not in trabajos_perfil.TIPOS


def test_chat_py_sin_continue():
    """Tarea 10 (C1): un solo camino para el DM (chat conocido o perfil → «Message»), sin pasar por «Continue»."""
    from pathlib import Path

    assert "Continue" not in (Path(__file__).parent.parent / "bot/agente/pantallas/chat.py").read_text()


# ---------------------------------------------------------------- tarea 11 (D3, C3)


def test_sin_descanso_de_noche():
    """D3: ni descanso de noche ni descansos largos. A las 03:00 (hora del cliente) la pausa sigue en 45-75 s."""
    import random
    from datetime import UTC, datetime

    from bot import config, db
    from bot.perfil import ritmo as ritmo_perfil

    conn = db.conectar(":memory:")
    db.migrar(conn)
    a_las_3 = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)  # 03:00 en México (UTC-6)
    assert not hasattr(ritmo_perfil, "fin_descanso") and not hasattr(ritmo_perfil, "Contador")
    assert "perfil_descanso" not in config.DEFAULTS and "descanso" not in config.DEFAULTS
    rng = random.Random(3)
    for _ in range(200):
        assert 45 <= ritmo_perfil.pausa(conn, a_las_3, rng).total_seconds() <= 75


class _PaginaLigera:
    """Página de mentira: la URL y lo que contestan los selectores; `content()` no se puede llamar."""

    def __init__(self, url, algo=False):
        self.url, self.algo = url, algo
        self.contenidos = 0

    def evaluate(self, _js, _args=None):
        return self.algo

    def content(self):
        self.contenidos += 1
        return "<html><body></body></html>"


class _NavLigero:
    def __init__(self, pagina):
        self.pagina = pagina


def test_vigia_no_lee_toda_la_pagina():
    """C3: si la URL, la sesión y los selectores de aviso, captcha y ventana están bien, no se copia la página."""
    from bot.agente.pantallas import vigia

    pagina = _PaginaLigera("https://www.facebook.com/messages/t/111")
    vigia.revisar(_NavLigero(pagina), "100", "100")
    assert pagina.contenidos == 0
    # Si algún selector ve algo, se mira la página entera (como antes).
    con_algo = _PaginaLigera("https://www.facebook.com/messages/t/111", algo=True)
    vigia.revisar(_NavLigero(con_algo), "100", "100")
    assert con_algo.contenidos == 1


def test_vigilante_3_min():
    from bot.agente import vigilante

    assert vigilante.LIMITE == 3 * 60


# ---------------------------------------------------------------- tarea 12 (P5)


def test_un_reintento_a_los_5_min_y_fallido():
    """P5: un solo reintento, a los 5 min; después, fallido (antes 1, 2, 5, 15 y 30 min)."""
    from datetime import timedelta

    from bot import procesar

    assert procesar.REINTENTOS == (timedelta(minutes=5),)
    assert procesar.MAX_INTENTOS == 2


def test_filtros_quitados():
    """P5: sin filtro de palabras ofensivas, de cuentas del equipo ni de «sin teléfono en público»."""
    from bot import config, reglas, textos

    assert not hasattr(reglas, "es_equipo") and not hasattr(reglas, "es_ofensivo")
    assert not hasattr(textos, "numero_en_publico")
    assert "palabras_ofensivas" not in config.DEFAULTS and "cuentas_equipo" not in config.DEFAULTS


# ---------------------------------------------------------------- tarea 13 (C6, panel)


def test_version_no_es_010():
    """C6: la versión real del código, la misma en bot y en pyproject; el VPS pide un agente del Plan 2.0."""
    import tomllib
    from pathlib import Path

    import bot
    from bot import perfil

    assert bot.__version__ != "0.1.0" and bot.__version__ == "2.0.0"
    raiz = Path(__file__).parent.parent
    assert tomllib.loads((raiz / "pyproject.toml").read_text())["project"]["version"] == bot.__version__
    assert perfil.VERSION_MINIMA_AGENTE == "2.0.0"


def test_recomendados_del_panel():
    """contracts/panel.md: tope 1000 marcado en el perfil; «Cada cuánto escribe» 60 s en los dos canales."""
    from bot import config

    assert config.TOPES_DIA["perfil_tope_diario_dm"][1] == 1000
    assert config.CADAS["perfil_cada_dm"][1] == 60 and config.CADAS["cada_dm"][1] == 60
