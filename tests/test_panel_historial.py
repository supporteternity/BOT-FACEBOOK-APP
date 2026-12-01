"""El panel con mucho historial (copiado del bot de TikTok: allí, con un año de historial, el CSV del Registro tardaba
~170 s porque cada fila volvía a recorrer tablas enteras sin índice). Aquí, una base más pequeña con la misma forma."""

import time
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from bot import config
from bot.ritmo import iso
from conftest import AHORA, PAGINA
from panel.app import crear_app

CONTRASENA = "clave-panel"
COMENTARIOS, EVENTOS, PUBLICACIONES = 20_000, 3_000, 60


@pytest.fixture
def cliente_grande(conn):
    (config.carpeta_datos() / ".env").write_text(f"PANEL_CONTRASENA={CONTRASENA}\n", encoding="utf-8")
    with conn:
        conn.executemany("INSERT INTO publicaciones (id, primera_vez) VALUES (?, ?)",
                         [(f"{PAGINA}_{i}", iso(AHORA)) for i in range(PUBLICACIONES)])
        conn.executemany("INSERT INTO contactos (user_id, usuario) VALUES (?, ?)",
                         [(f"u{i}", f"persona{i}") for i in range(COMENTARIOS // 2)])
        conn.executemany(
            "INSERT INTO comentarios (id, post_id, user_id, nombre, texto, recibido_en, estado, actualizado_en, "
            "ultimo_error) VALUES (?, ?, ?, ?, 'info', ?, ?, ?, ?)",
            [(f"c{i}", f"{PAGINA}_{i % PUBLICACIONES}", f"u{i // 2}", f"persona{i // 2}",
              iso(AHORA - timedelta(minutes=i)), "saltado" if i % 7 else "fallido", iso(AHORA),
              None if i % 7 else "falló") for i in range(COMENTARIOS)])
        conn.executemany("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('error', ?, ?)",
                         [(f"c{i * 7}: falló", iso(AHORA)) for i in range(EVENTOS)])
    c = TestClient(crear_app(), base_url="http://127.0.0.1")
    assert c.post("/entrar", data={"contrasena": CONTRASENA}, follow_redirects=False).status_code == 303
    return c


def _segundos(cliente, ruta):
    t = time.perf_counter()
    r = cliente.get(ruta)
    assert r.status_code == 200
    return time.perf_counter() - t, r


def test_registro_csv_con_mucho_historial_sale_enseguida_y_completo(cliente_grande):
    tarda, r = _segundos(cliente_grande, "/registro.csv")
    assert tarda < 3, f"el CSV tardó {tarda:.1f} s"
    assert r.text.count("\n") == COMENTARIOS + 1  # cabecera + todas las filas, nada se recorta


def test_registro_y_publicaciones_con_mucho_historial_cargan_rapido(cliente_grande):
    tarda, r = _segundos(cliente_grande, "/registro")
    assert tarda < 1.5, f"el Registro tardó {tarda:.1f} s"
    tarda, r = _segundos(cliente_grande, "/publicaciones")
    assert tarda < 1.5, f"Publicaciones tardó {tarda:.1f} s"


def test_las_consultas_del_registro_no_recorren_comentarios_enteros(conn):
    """Lo que hace rápido al panel son los índices: que no se pierdan en una migración."""
    plan = lambda sql: " | ".join(f[3] for f in conn.execute("EXPLAIN QUERY PLAN " + sql))  # noqa: E731
    assert "SCAN" not in plan("SELECT COUNT(*) FROM comentarios c WHERE c.post_id = 'p1'")
    assert "SCAN" not in plan("SELECT 1 FROM comentarios WHERE user_id = 'u1' AND post_id = 'p1' LIMIT 1")
    assert "TEMP B-TREE" not in plan("SELECT id FROM comentarios ORDER BY recibido_en DESC LIMIT 500")
    assert "SCAN" not in plan("SELECT id FROM comentarios WHERE estado = 'pendiente' ORDER BY listo_desde LIMIT 10")
