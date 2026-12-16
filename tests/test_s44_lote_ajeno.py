"""CONTRATOS §44: el script que descarta los comentarios de otra publicación guardados por error (16 dic)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

from bot.canal import PERFIL

_ruta = Path(__file__).resolve().parent.parent / "scripts" / "descartar_lote_ajeno.py"
_spec = importlib.util.spec_from_file_location("descartar_lote_ajeno", _ruta)
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)

POST = "perfil:4558935021094856"
LOTE = "2026-12-16T18:47:14"


def _comentario(conn, cid, recibido, estado, user):
    conn.execute("INSERT INTO comentarios (id, post_id, user_id, nombre, plataforma, recibido_en, estado, "
                 "actualizado_en) VALUES (?, ?, ?, 'X', ?, ?, ?, ?)",
                 (cid, POST, user, PERFIL.plataforma, recibido, estado, recibido))


def test_descarta_solo_el_lote_que_sigue_en_la_cola(conn):
    conn.execute("INSERT INTO publicaciones (id, primera_vez, plataforma) VALUES (?, ?, ?)",
                 (POST, "2026-12-12T00:00:00+00:00", PERFIL.plataforma))
    _comentario(conn, "c1", LOTE + "+00:00", "pendiente", "1")
    _comentario(conn, "c2", LOTE + "+00:00", "reintentar", "2")
    _comentario(conn, "c3", LOTE + "+00:00", "dm_enviado", "3")
    _comentario(conn, "c4", LOTE + "+00:00", "completado", "4")      # ya terminado: no se toca
    _comentario(conn, "c5", "2026-12-12T07:50:48+00:00", "pendiente", "5")  # de otra lectura: no se toca
    conn.commit()
    assert script.descartar(conn, POST, LOTE, aplicar=False) == 3
    assert conn.execute("SELECT COUNT(*) FROM comentarios WHERE estado = 'saltado'").fetchone()[0] == 0
    assert script.descartar(conn, POST, LOTE, aplicar=True) == 3
    estados = dict(conn.execute("SELECT id, estado || '/' || COALESCE(motivo, '') FROM comentarios").fetchall())
    assert estados == {"c1": "saltado/otra_publicacion", "c2": "saltado/otra_publicacion",
                       "c3": "saltado/otra_publicacion", "c4": "completado/", "c5": "pendiente/"}
    assert conn.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'lote_ajeno'").fetchone()[0] == 1
