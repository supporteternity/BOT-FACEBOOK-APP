"""Plan 2.0, tarea 14 (fase 3, §8.2): prioridad del bucle del perfil = notificaciones > cola > repaso > bandeja.
Un comentario que llega por un aviso no espera detrás de la lectura de repaso, y la pausa de 45-75 s tras un DM se
usa para leer (notificaciones), nunca para escribir."""

from __future__ import annotations

from datetime import datetime, timedelta

from agente_falso import CUENTA, comentario
from test_bucle_perfil import INICIO, POST, activar_post, cerebro, correos, correr, vps  # noqa: F401 (fixtures)

from bot.canal import PERFIL
from bot.ritmo import iso

REPASO = "600"


def _otra_publicacion(conn, agente, pid):
    agente.posts[pid] = []
    with conn:
        conn.execute("INSERT OR IGNORE INTO publicaciones (id, enlace, primera_vez, activa, plataforma) "
                     "VALUES (?, ?, ?, 1, ?)", (f"perfil:{pid}", f"https://www.facebook.com/{CUENTA}/posts/{pid}",
                                                 iso(INICIO), PERFIL.plataforma))


def _trabajos(conn, desde_id):
    return conn.execute("SELECT id, tipo, datos, creado_en FROM trabajos_perfil WHERE id > ? ORDER BY id",
                        (desde_id,)).fetchall()


def _ultimo_id(conn):
    return conn.execute("SELECT COALESCE(MAX(id), 0) FROM trabajos_perfil").fetchone()[0]


def test_aviso_nuevo_pasa_antes_que_el_repaso(conn, vps):  # noqa: F811
    _, agente, reloj = vps
    activar_post(conn)
    _otra_publicacion(conn, agente, REPASO)
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 30)  # sesión comprobada, primeras lecturas hechas
    # Un comentario nuevo en POST que llega por su aviso (con `comentario_id`, entra directo en la cola) y, en la
    # misma vuelta, le toca el repaso a otra publicación.
    agente.posts[POST] = [comentario("1", "777", reloj())]
    agente.notificaciones = [{"post_id": POST, "url": f"https://www.facebook.com/{CUENTA}/posts/{POST}",
                              "comentario_id": "1", "agrupado": False}]
    ahora = reloj()
    c.proximas_notificaciones = None
    c.proximas_publicaciones = ahora + timedelta(hours=1)
    c.proxima_lectura[f"perfil:{POST}"] = ahora + timedelta(hours=1)
    c.proxima_lectura[f"perfil:{REPASO}"] = ahora - timedelta(seconds=1)
    c.proximo_paso = None
    antes = _ultimo_id(conn)
    c.vuelta()
    hechos = _trabajos(conn, antes)
    responder = next((t["id"] for t in hechos if t["tipo"] == "responder"), None)
    repaso = next((t["id"] for t in hechos if t["tipo"] == "leer_comentarios" and f'"{REPASO}"' in t["datos"]),
                  None)
    assert responder is not None, [t["tipo"] for t in hechos]
    assert repaso is None or responder < repaso, [t["tipo"] for t in hechos]
    # El repaso no se pierde, pero tampoco se mete entre la pública y su DM (D2: solo los 5 s): va después del DM.
    correr(c, agente, reloj, 30)
    hechos = _trabajos(conn, antes)
    dm = next((t["id"] for t in hechos if t["tipo"] == "enviar_dm"), None)
    repaso = next((t["id"] for t in hechos if t["tipo"] == "leer_comentarios" and f'"{REPASO}"' in t["datos"]),
                  None)
    assert dm is not None and repaso is not None and responder < dm < repaso, [t["tipo"] for t in hechos]


def test_lectura_en_la_espera_de_75_s(conn, vps):  # noqa: F811
    _, agente, reloj = vps
    activar_post(conn)
    agente.posts[POST] = [comentario("1", "701", INICIO), comentario("2", "702", INICIO + timedelta(seconds=1))]
    c = cerebro(conn, agente, reloj)
    fin = reloj() + timedelta(minutes=5)
    while reloj() < fin and not conn.execute("SELECT 1 FROM trabajos_perfil WHERE tipo = 'enviar_dm'").fetchone():
        agente.latir_si_toca()
        reloj.avanzar(c.vuelta())
        agente.paso()
    dm = conn.execute("SELECT id FROM trabajos_perfil WHERE tipo = 'enviar_dm'").fetchone()
    assert dm is not None
    # Ya salió el DM del primero: empieza la pausa de 30-60 s (Cristian, 18 dic) antes del siguiente.
    hasta = c.proximo_paso
    assert hasta is not None and timedelta(seconds=30) <= hasta - reloj() <= timedelta(seconds=60)
    correr(c, agente, reloj, (hasta - reloj()).total_seconds() + 30)
    en_la_pausa = [t["tipo"] for t in _trabajos(conn, dm["id"]) if datetime.fromisoformat(t["creado_en"]) < hasta]
    assert "leer_notificaciones" in en_la_pausa
    assert "responder" not in en_la_pausa and "enviar_dm" not in en_la_pausa
    # Y al acabar la pausa, el siguiente (no es una prueba vacía).
    assert conn.execute("SELECT 1 FROM trabajos_perfil WHERE id > ? AND tipo = 'responder'",
                        (dm["id"],)).fetchone() is not None


def test_p11_reel_saltado_deja_un_aviso_cada_6_h_y_no_guarda_nada(conn, vps, monkeypatch):
    """Cristian, 18 dic (P11): si el agente salta un reel (lectura directa fallida), el VPS lo apunta como aviso en el
    panel (`reel_sin_leer`), como mucho uno por reel cada 6 h, y lo vuelve a intentar más tarde."""
    _, agente, reloj = vps
    activar_post(conn)
    agente.posts[POST] = [comentario("1", "701", INICIO)]
    monkeypatch.setattr(agente, "_leer_comentarios", lambda d: {
        "ok": True, "post_id": d["post_id"], "comentarios": [], "filtro": False, "fin": False, "conocido": False,
        "origen": "reel_saltado"})
    c = cerebro(conn, agente, reloj)
    correr(c, agente, reloj, 60 * 60)
    avisos = conn.execute("SELECT detalle FROM eventos WHERE tipo = 'reel_sin_leer'").fetchall()
    assert len(avisos) == 1 and avisos[0][0].startswith(f"perfil:{POST}:")
    assert conn.execute("SELECT COUNT(*) FROM comentarios").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM trabajos_perfil WHERE tipo = 'leer_comentarios'").fetchone()[0] >= 2
