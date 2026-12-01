"""Poda diaria (copiado del bot de TikTok, auditoría 29 nov #25): las tablas de registro y las copias de seguridad no
crecen sin tope. Lo que sostiene las reglas del negocio no se toca nunca."""

import os
from datetime import timedelta

from bot import config, limpieza
from bot.ritmo import iso
from conftest import AHORA, meter_comentario


def _viejo_y_nuevo(conn, dias_viejo):
    viejo, nuevo = iso(AHORA - timedelta(days=dias_viejo)), iso(AHORA - timedelta(days=1))
    with conn:
        for cuando in (viejo, nuevo):
            conn.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('error', 'x', ?)", (cuando,))
            conn.execute("INSERT INTO mensajes (user_id, de, texto, clase, creado_en, procesado) "
                         "VALUES ('psid-ana', 'persona', 'mi cel 8015551234', 'x', ?, 1)", (cuando,))
            conn.execute("INSERT INTO acciones (tipo, resultado, hecho_en) VALUES ('dm', 'ok', ?)", (cuando,))
            conn.execute("INSERT INTO auditoria (usuario, accion, ruta, creado_en) VALUES ('Dueño', 'x', '/x', ?)",
                         (cuando,))
            conn.execute("INSERT INTO avisos_meta (recibido_en, campo, firma_ok) VALUES (?, 'feed', 1)", (cuando,))


def contar(conn, tabla):
    return conn.execute(f"SELECT COUNT(*) FROM {tabla}").fetchone()[0]


def test_se_podan_los_registros_viejos_y_se_queda_lo_reciente(conn):
    meter_comentario(conn, "c1", "ana")
    _viejo_y_nuevo(conn, dias_viejo=200)
    borrados = limpieza.podar_base(conn, AHORA)
    assert contar(conn, "eventos") == 1 and contar(conn, "mensajes") == 1 and contar(conn, "auditoria") == 1
    assert contar(conn, "acciones") == 2  # se guardan 400 días: el historial de un año sigue completo
    assert contar(conn, "avisos_meta") == 1
    assert borrados["eventos"] == 1 and borrados["avisos_meta"] == 1


def test_los_avisos_de_meta_se_podan_a_los_7_dias(conn):
    _viejo_y_nuevo(conn, dias_viejo=8)
    limpieza.podar_base(conn, AHORA)
    assert contar(conn, "avisos_meta") == 1 and contar(conn, "eventos") == 2


def test_las_acciones_se_podan_pasado_mas_de_un_anio(conn):
    _viejo_y_nuevo(conn, dias_viejo=420)
    limpieza.podar_base(conn, AHORA)
    assert contar(conn, "acciones") == 1


def test_lo_que_sostiene_las_reglas_nunca_se_borra(conn):
    """Las personas atendidas, sus comentarios, las publicaciones y los leads se quedan: sin ellos el bot volvería a
    escribir a quien ya tiene el enlace o trataría un aviso repetido de Meta como nuevo."""
    meter_comentario(conn, "c1", "ana", estado="completado")
    with conn:
        conn.execute("UPDATE comentarios SET recibido_en = ?, actualizado_en = ?",
                     (iso(AHORA - timedelta(days=900)),) * 2)
        conn.execute("INSERT INTO leads (user_id, usuario, telefono, creado_en) VALUES ('psid-ana', 'ana', '1', ?)",
                     (iso(AHORA - timedelta(days=900)),))
    limpieza.podar_base(conn, AHORA)
    assert (contar(conn, "comentarios"), contar(conn, "contactos"), contar(conn, "leads"),
            contar(conn, "publicaciones")) == (1, 1, 1, 1)


def _copia(carpeta, nombre, dias):
    archivo = carpeta / nombre
    archivo.write_bytes(b"x")
    t = (AHORA - timedelta(days=dias)).timestamp()
    os.utime(archivo, (t, t))
    return archivo


def test_se_borran_las_copias_viejas(conn):
    copias = config.carpeta_datos() / "copias"
    copias.mkdir()
    antiguas = [_copia(copias, f"bot-2026060{i}-diaria.db", 150 + i) for i in range(1, 8)]
    nueva = _copia(copias, "bot-20261128-diaria.db", 1)
    otro = _copia(copias, "notas.txt", 300)  # algo que no es una copia del bot: no se toca
    borrados = limpieza.podar_carpetas(AHORA)
    # siempre quedan las 5 más recientes, aunque sean viejas
    quedan = sorted(p.name for p in copias.iterdir())
    assert nueva.name in quedan and otro.name in quedan and len(quedan) == 6
    assert sum(not a.exists() for a in antiguas) == 3
    assert borrados["copias"] == 3


def test_sin_carpetas_no_falla(conn):
    assert limpieza.podar_carpetas(AHORA) == {"copias": 0}
