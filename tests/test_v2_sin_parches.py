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
