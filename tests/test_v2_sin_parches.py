"""Plan 2.0, fase 2 (tareas 9-12): lo que se quita no vuelve."""

from bot.agente import trabajos


def test_tipo_ya_respondido_no_existe():
    """Tarea 9 (C5): la respuesta pública ya abre el comentario; no hay un trabajo aparte para comprobarla."""
    assert "ya_respondido" not in trabajos.TIPOS
