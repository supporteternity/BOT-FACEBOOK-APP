"""Guardar lo leído del perfil (DISENO-PERFIL.md §3.1–3.2; CONTRATOS §9.5)."""

from datetime import UTC, datetime, timedelta

import pytest
from agente_falso import comentario

from bot import config
from bot.canal import PERFIL
from bot.perfil import detector, vinculo
from bot.ritmo import iso

VINCULADO = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
AHORA = VINCULADO + timedelta(hours=6)
POST = "perfil:500"


@pytest.fixture
def vinculado(conn):
    with conn:
        conn.execute("INSERT INTO telemetria (clave, valor) VALUES (?, ?)", (vinculo.CLAVE_VINCULADO, iso(VINCULADO)))
    return conn


def fila(conn, cid):
    return conn.execute("SELECT * FROM comentarios WHERE id = ?", (cid,)).fetchone()


def test_publicaciones_nuevas_llegan_desactivadas(vinculado):
    # Con «solo las activadas» (ya no es lo de fábrica desde el 2 dic, pero sigue en Ajustes).
    conn = vinculado
    config.guardar(conn, "perfil_publicaciones", "activadas")
    lista = [{"id": "500", "url": "https://www.facebook.com/100/posts/500", "tipo": "publicacion"},
             {"id": "501", "url": "https://malo.example/501", "tipo": "reel"}, {"id": "no-numero"}, "basura"]
    assert detector.guardar_publicaciones(conn, lista, AHORA) == 2
    filas = {f["id"]: f for f in conn.execute("SELECT * FROM publicaciones")}
    assert set(filas) == {"perfil:500", "perfil:501"}
    assert all(f["activa"] == 0 and f["plataforma"] == PERFIL.plataforma for f in filas.values())
    assert filas["perfil:501"]["enlace"] is None and filas["perfil:501"]["tipo"] == "reel"
    # Repetido: nada nuevo y no se reactiva ni se desactiva lo que el dueño cambió.
    with conn:
        conn.execute("UPDATE publicaciones SET activa = 1 WHERE id = 'perfil:500'")
    assert detector.guardar_publicaciones(conn, lista, AHORA) == 0
    assert conn.execute("SELECT activa FROM publicaciones WHERE id = 'perfil:500'").fetchone()[0] == 1


def test_con_todas_las_publicaciones_nacen_activas(vinculado):
    config.guardar(vinculado, "perfil_publicaciones", "todas")
    detector.guardar_publicaciones(vinculado, [{"id": "500"}], AHORA)
    assert vinculado.execute("SELECT activa FROM publicaciones").fetchone()[0] == 1


def test_comentarios_nuevos_con_sus_ids_de_perfil(vinculado):
    conn = vinculado
    lista = [comentario("1", "777", AHORA - timedelta(minutes=5), texto="Info por favor"),
             comentario("2", "888", AHORA - timedelta(minutes=4), respuesta_a="1")]
    assert detector.guardar_comentarios(conn, POST, lista, AHORA) == 2
    c = fila(conn, "perfil:500_1")
    assert c["user_id"] == "perfil:777" and c["post_id"] == POST and c["plataforma"] == PERFIL.plataforma
    assert c["estado"] == "pendiente" and c["nombre"] == "Persona 777" and c["texto"] == "Info por favor"
    assert c["comentado_en"] == iso(AHORA - timedelta(minutes=5))
    assert fila(conn, "perfil:500_2")["es_respuesta"] == 1


def test_repetido_o_tardio_no_duplica(vinculado):
    lista = [comentario("1", "777", AHORA)]
    assert detector.guardar_comentarios(vinculado, POST, lista, AHORA) == 1
    assert detector.guardar_comentarios(vinculado, POST, lista, AHORA + timedelta(hours=1)) == 0
    assert vinculado.execute("SELECT COUNT(*) FROM comentarios").fetchone()[0] == 1


def test_el_mismo_comentario_en_otra_publicacion_no_se_guarda_dos_veces(vinculado):
    """CONTRATOS §29 (auditoría H5): la misma publicación con dos ids (foto y story…). El comentario (su número de
    Facebook es único) se guarda una sola vez: antes, dos filas → dos DMs y dos respuestas a la misma persona."""
    lista = [comentario("77", "777", AHORA - timedelta(minutes=1))]
    assert detector.guardar_comentarios(vinculado, "perfil:1111", lista, AHORA) == 1
    assert detector.guardar_comentarios(vinculado, "perfil:3333", lista, AHORA) == 0
    ids = [f[0] for f in vinculado.execute("SELECT id FROM comentarios")]
    assert ids == ["perfil:1111_77"]


def test_un_numero_que_solo_acaba_igual_no_cuenta_como_el_mismo(vinculado):
    assert detector.guardar_comentarios(vinculado, "perfil:1111", [comentario("177", "777", AHORA)], AHORA) == 1
    assert detector.guardar_comentarios(vinculado, "perfil:3333", [comentario("77", "778", AHORA)], AHORA) == 1


def test_sin_id_numerico_no_se_guarda_nunca_se_inventa(vinculado):
    lista = [{"id": None, "autor_id": "7"}, {"id": "abc", "autor_id": "7"}, {"autor_id": "7"}]
    assert detector.guardar_comentarios(vinculado, POST, lista, AHORA) == 0
    assert vinculado.execute("SELECT COUNT(*) FROM comentarios").fetchone()[0] == 0
    assert vinculado.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'perfil_sin_id'").fetchone()[0] == 1


def test_solo_alias_o_sin_autor(vinculado):
    lista = [{**comentario("1", None, AHORA), "autor_alias": "ana.lopez"}, comentario("2", None, AHORA)]
    detector.guardar_comentarios(vinculado, POST, lista, AHORA)
    assert fila(vinculado, "perfil:500_1")["user_id"] == "perfil:u:ana.lopez"
    c = fila(vinculado, "perfil:500_2")
    assert c["estado"] == "saltado" and c["motivo"] == "sin_autor"


def test_lo_comentado_antes_de_vincular_no_entra(vinculado):
    lista = [comentario("1", "777", VINCULADO - timedelta(days=1)), comentario("2", "888", VINCULADO + timedelta(1))]
    assert detector.guardar_comentarios(vinculado, POST, lista, AHORA) == 1
    c = fila(vinculado, "perfil:500_1")
    assert c["estado"] == "saltado" and c["motivo"] == "anterior"


def test_sin_fecha_en_la_primera_lectura_cuenta_como_anterior(vinculado):
    sin_fecha = [{**comentario("1", "777", AHORA), "fecha": None}]
    assert detector.guardar_comentarios(vinculado, POST, sin_fecha, AHORA) == 0
    assert fila(vinculado, "perfil:500_1")["motivo"] == "anterior"
    # En la siguiente lectura, uno nuevo sin fecha sí entra.
    assert detector.guardar_comentarios(vinculado, POST, [{**comentario("2", "888", AHORA), "fecha": None}], AHORA) == 1


def test_conocidos_son_los_ultimos_ids_de_esa_publicacion(vinculado):
    lista = [comentario(str(i), str(700 + i), AHORA) for i in range(1, 6)]
    detector.guardar_comentarios(vinculado, POST, lista, AHORA)
    assert sorted(detector.conocidos(vinculado, POST)) == ["1", "2", "3", "4", "5"]
    assert detector.conocidos(vinculado, "perfil:otra") == []


def test_datos_raros_del_agente_no_rompen_nada(vinculado):
    assert detector.guardar_comentarios(vinculado, POST, "no es una lista", AHORA) == 0
    assert detector.guardar_comentarios(vinculado, POST, [{"id": "1", "autor_id": "7", "texto": ["x"],
                                                          "fecha": "ayer", "autor_nombre": 5}], AHORA) == 0
    assert fila(vinculado, "perfil:500_1")["texto"] == ""  # sin fecha y primera lectura: anterior
    assert detector.guardar_publicaciones(vinculado, {"id": 1}, AHORA) == 0


# ---------------------------------------------------------------- lote sospechoso (§44.5 a)


def _lote(desde: int, n: int, momento: datetime) -> list[dict]:
    return [comentario(str(desde + i), str(7000 + desde + i), momento) for i in range(n)]


def _conocida(conn):
    """Una publicación ya leída una vez, con sus comentarios guardados."""
    assert detector.guardar_comentarios(conn, POST, _lote(1, 3, AHORA - timedelta(minutes=30)), AHORA) == 3


def _por_estado(conn):
    return dict(conn.execute("SELECT estado || '/' || COALESCE(motivo, ''), COUNT(*) FROM comentarios "
                             "WHERE post_id = ? AND id NOT IN ('perfil:500_1', 'perfil:500_2', 'perfil:500_3') "
                             "GROUP BY 1", (POST,)).fetchall())


def test_mas_de_30_nuevos_en_una_publicacion_conocida_quedan_en_cuarentena(vinculado):
    conn = vinculado
    _conocida(conn)
    assert detector.LOTE_SOSPECHOSO == 30
    lista = _lote(1, 3, AHORA - timedelta(minutes=30)) + _lote(100, 31, AHORA - timedelta(minutes=5))
    assert detector.guardar_comentarios(conn, POST, lista, AHORA) == 0
    assert _por_estado(conn) == {"saltado/lote_sospechoso": 31}
    eventos = conn.execute("SELECT * FROM eventos WHERE tipo = 'lote_sospechoso'").fetchall()
    assert len(eventos) == 1 and POST in eventos[0]["detalle"] and "31" in eventos[0]["detalle"]
    assert eventos[0]["plataforma"] == PERFIL.plataforma
    # Los de antes siguen como estaban.
    assert fila(conn, "perfil:500_1")["estado"] == "pendiente"


def test_los_que_ya_salen_saltados_no_cuentan_para_el_lote(vinculado):
    conn = vinculado
    _conocida(conn)
    # 30 que entrarían + 5 anteriores a vincular (ya `anterior`): no es sospechoso.
    lista = _lote(100, 30, AHORA - timedelta(minutes=5)) + _lote(200, 5, VINCULADO - timedelta(days=1))
    assert detector.guardar_comentarios(conn, POST, lista, AHORA) == 30
    assert _por_estado(conn) == {"pendiente/": 30, "saltado/anterior": 5}
    assert conn.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'lote_sospechoso'").fetchone()[0] == 0


def test_30_nuevos_en_una_publicacion_conocida_entran_como_siempre(vinculado):
    conn = vinculado
    _conocida(conn)
    assert detector.guardar_comentarios(conn, POST, _lote(100, 30, AHORA - timedelta(minutes=5)), AHORA) == 30
    assert _por_estado(conn) == {"pendiente/": 30}
    assert conn.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'lote_sospechoso'").fetchone()[0] == 0


def test_la_primera_lectura_no_cuenta_como_lote_sospechoso(vinculado):
    conn = vinculado
    lista = _lote(100, 50, AHORA - timedelta(minutes=5))
    assert detector.guardar_comentarios(conn, POST, lista, AHORA) == 50
    assert conn.execute("SELECT COUNT(*) FROM comentarios WHERE estado = 'pendiente'").fetchone()[0] == 50
    assert conn.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'lote_sospechoso'").fetchone()[0] == 0


def test_lo_antiguo_no_toma_un_lote_sospechoso(vinculado):
    from bot.perfil import antiguos

    conn = vinculado
    config.guardar(conn, "perfil_palabras_antiguos", ["info"])
    _conocida(conn)
    detector.guardar_comentarios(conn, POST, _lote(100, 31, AHORA - timedelta(minutes=5)), AHORA)
    cfg = {"modo_prueba": False, "cuentas_equipo": "", "palabras_ofensivas": ""}
    assert antiguos.siguiente_comentario(conn, cfg, "1") is None
