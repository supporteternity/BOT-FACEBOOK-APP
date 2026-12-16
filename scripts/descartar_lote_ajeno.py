"""CONTRATOS §44: descarta los comentarios de OTRA publicación que una lectura guardó como de una del cliente.

El 16 dic, el visor de reels pasó solo al reel siguiente mientras se leía `perfil:4558935021094856` y se guardaron
236 comentarios ajenos (en inglés, de otro reel). Este script los deja `saltado/otra_publicacion` para que el bot no
escriba a esas personas. No borra nada.

Uso (en la computadora del cliente, desde la carpeta del bot):
    uv run python scripts/descartar_lote_ajeno.py perfil:4558935021094856 2026-12-16T18:47:14            # solo cuenta
    uv run python scripts/descartar_lote_ajeno.py perfil:4558935021094856 2026-12-16T18:47:14 --aplicar  # los descarta
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot import db  # noqa: E402
from bot.canal import PERFIL  # noqa: E402

MOTIVO = "otra_publicacion"
EN_COLA = ("pendiente", "reintentar", "dm_enviado")


def descartar(conn, post_id: str, recibido: str, aplicar: bool) -> int:
    """Los comentarios de `post_id` dados de alta en el segundo `recibido` (prefijo de `recibido_en`) y aún en la
    cola. Devuelve cuántos son; con `aplicar`, los pasa a `saltado/otra_publicacion` y lo apunta en el Registro."""
    filas = conn.execute(
        f"SELECT id FROM comentarios WHERE post_id = ? AND recibido_en LIKE ? AND estado IN "
        f"({','.join('?' * len(EN_COLA))})", (post_id, recibido + "%", *EN_COLA)).fetchall()
    if aplicar and filas:
        ahora = datetime.now(UTC).isoformat(timespec="seconds")
        with db.junto(conn):
            conn.executemany("UPDATE comentarios SET estado = 'saltado', motivo = ?, listo_desde = NULL, "
                             "actualizado_en = ? WHERE id = ?", [(MOTIVO, ahora, f["id"]) for f in filas])
            conn.execute("INSERT INTO eventos (tipo, detalle, creado_en, plataforma) VALUES (?, ?, ?, ?)",
                         ("lote_ajeno", f"{len(filas)} comentario(s) de otra publicación guardados en {post_id} "
                          f"({recibido}): descartados", ahora, PERFIL.plataforma))
    return len(filas)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("post_id")
    p.add_argument("recibido", help="recibido_en del lote, p. ej. 2026-12-16T18:47:14")
    p.add_argument("--aplicar", action="store_true")
    a = p.parse_args()
    conn = db.conectar()
    try:
        n = descartar(conn, a.post_id, a.recibido, a.aplicar)
    finally:
        conn.close()
    print(f"{n} comentario(s) {'descartados' if a.aplicar else 'se descartarían (añade --aplicar)'}")


if __name__ == "__main__":
    main()
