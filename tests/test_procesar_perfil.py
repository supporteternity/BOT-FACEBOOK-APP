"""La máquina de estados de `procesar` con el canal «perfil» (DISENO-PERFIL.md §2.2, §3.3, §3.4 y §5.4) y el
`CanalFalso`. Lo que no puede fallar: I1 (nunca dos DMs a la misma persona en la misma publicación) e I2 (nunca
«revisa tus mensajes» sin DM confirmado). Lo incierto nunca se repite a ciegas: en el perfil un DM en el aire nunca
se reenvía, se comprueba con `dm_ya_enviado`."""

import random
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from canal_falso import CanalFalso, meter_perfil, perfil_activo
from conftest import AHORA

from bot import alertas, config, procesar, textos
from bot.canal import PERFIL, ErrorPerfil, ParadaCanal
from bot.graph import ErrorRed, GraphError
from bot.ritmo import iso

LANDING = "https://salvaje.com/info"


@pytest.fixture
def base(conn, monkeypatch):
    monkeypatch.setattr(alertas, "_enviar", lambda asunto, cuerpo, dest, adjunto=None: True)
    textos.sembrar(conn)
    config.guardar(conn, "landing", LANDING)
    config.guardar(conn, "perfil_modo_prueba", False)
    perfil_activo(conn)
    return conn


@pytest.fixture
def canal():
    return CanalFalso()


def rng():
    return random.Random(1)


def fila(conn, cid):
    return conn.execute("SELECT * FROM comentarios WHERE id = ?", (cid,)).fetchone()


def uno(conn, canal, cid, ahora=AHORA):
    return procesar.procesar_comentario(conn, canal, cid, ahora, rng(), canal=PERFIL)


def lote(conn, canal, ahora=AHORA, **kw):
    return procesar.procesar_lote(conn, canal, ahora, rng(), canal=PERFIL, **kw)


LUEGO = AHORA + timedelta(minutes=31)  # pasada la espera del primer reintento


def de_fabrica(tipo, nombre="Ana"):
    return [textos.rellenar(t, nombre, None) if "{landing}" not in t else None for t in textos.TEXTOS_DE_FABRICA[tipo]]


# ---------------------------------------------------------------- camino feliz



def test_comentario_de_la_propia_cuenta_se_salta(base, canal):
    cid = meter_perfil(base, 1, persona="100200300")  # la cuenta del perfil (page_id = perfil:100200300)
    assert uno(base, canal, cid) == "saltado" and fila(base, cid)["motivo"] == "propio"
    assert not canal.llamadas



def test_publicacion_desactivada_se_salta(base, canal):
    cid = meter_perfil(base, 1, post="perfil:600", activa=0)
    assert uno(base, canal, cid) == "saltado" and fila(base, cid)["motivo"] == "publicacion_inactiva"
    assert not canal.llamadas


# ---------------------------------------------------------------- §3.3: puntos de duda del DM



def test_error_perfil_solo_admite_dos_clases():
    with pytest.raises(ValueError):
        ErrorPerfil("permisos", "perfil/x")
    e = ErrorPerfil("destinatario_restringido", "perfil/cerrado", "cerrado")
    assert isinstance(e, GraphError) and e.destinatario_restringido and not e.permisos and not e.temporal
    assert e.codigo == "perfil/cerrado" and "perfil/cerrado" in e.detalle


# ---------------------------------------------------------------- ParadaCanal



# ---------------------------------------------------------------- §3.4: la respuesta pública



def test_sin_saber_si_se_publico_no_se_publica(base, canal):
    cid = meter_perfil(base, 1, estado="dm_enviado", motivo="publica_incierta")
    canal.poner("pagina_ya_respondio", ErrorRed("sin computadora", quiza_enviado=False))
    # 18 dic: `dm_enviado` vuelve a estar en la cola (orden al azar). La pública en el aire se cierra sin repetirla.
    assert uno(base, canal, cid) == "completado"
    assert fila(base, cid)["motivo"] == "publica_incierta" and not canal.de("responder_comentario")


# ---------------------------------------------------------------- «Reintentar» del Registro


def test_reintentar_no_acepta_un_dm_incierto_en_el_perfil(base, canal):
    cid = meter_perfil(base, 1, estado="fallido", motivo="dm_incierto")
    assert procesar.reintentar(base, cid, AHORA) is False
    assert fila(base, cid)["estado"] == "fallido"


def test_reintentar_en_el_perfil_si_acepta_lo_demas(base, canal):
    """Plan 2.0: sin pública vuelve a la cola; con la pública hecha, solo falta el DM; con el DM dado, nada."""
    cid = meter_perfil(base, 1, estado="fallido")
    assert procesar.reintentar(base, cid, AHORA) is True
    assert fila(base, cid)["estado"] == "pendiente" and fila(base, cid)["motivo"] is None
    con_publica = meter_perfil(base, 2, persona="777", estado="fallido", motivo="dm_fallido")
    assert procesar.reintentar(base, con_publica, AHORA) is True
    assert fila(base, con_publica)["estado"] == "publica_enviada"  # la pública nunca se repite
    otro = meter_perfil(base, 3, persona="888", estado="fallido")
    with base:
        base.execute("UPDATE comentarios SET dm_en = ? WHERE id = ?", (iso(AHORA), otro))
    assert procesar.reintentar(base, otro, AHORA) is False  # el DM ya llegó: nunca otro
    assert fila(base, otro)["estado"] == "fallido"


# ---------------------------------------------------------------- topes y desborde (§5)


def _dms_hechos(conn, n, hace=timedelta(hours=1), plataforma="facebook_perfil"):
    with conn:
        conn.executemany("INSERT INTO acciones (tipo, resultado, hecho_en, plataforma) VALUES ('dm', 'ok', ?, ?)",
                         [(iso(AHORA - hace - timedelta(seconds=i)), plataforma) for i in range(n)])


def test_calentamiento_y_tope_del_perfil(base):
    from bot import ritmo

    assert config.leer(base, "perfil_tope_diario_dm") == 1000  # Plan 2.0 (P2): tope de fábrica 1000
    config.guardar(base, "perfil_tope_diario_dm", 500)
    assert ritmo.tope_dm(base, AHORA, PERFIL) == 500  # §37: sin calentamiento, desde el primer día
    _dms_hechos(base, 1, hace=timedelta(days=8))
    assert ritmo.tope_dm(base, AHORA, PERFIL) == 500
    _dms_hechos(base, 1, hace=timedelta(days=15))
    assert ritmo.tope_dm(base, AHORA, PERFIL) == 500
    config.guardar(base, "perfil_tope_diario_dm", 1000)
    assert ritmo.tope_dm(base, AHORA, PERFIL) == 1000
    assert ritmo.tope_dm(base, AHORA) == config.leer(base, "tope_diario_dm")  # la Página no se calienta


def test_tope_del_perfil_solo_admite_los_botones():
    for valor in (100, 200, 300, 500, 750, 1000):  # CONTRATOS §14
        assert config.validar("perfil_tope_diario_dm", valor) == valor
    for valor in (0, 50, 501, 1300):
        with pytest.raises(config.ErrorConfig):
            config.validar("perfil_tope_diario_dm", valor)
    with pytest.raises(config.ErrorConfig):
        config.validar("perfil_publicaciones", "algunas")
    with pytest.raises(config.ErrorConfig):
        config.validar("perfil_descanso", "02:00-06:00")  # Plan 2.0 (D3): la clave ya no existe
    with pytest.raises(config.ErrorConfig):
        config.validar("perfil_zona", "Marte/Olimpo")
    # 2 dic: entrar con la cuenta y que el bot ya trabaje: todas las publicaciones recientes, sin activarlas a mano.
    assert config.DEFAULTS["perfil_publicaciones"] == "todas"
    assert config.DEFAULTS["perfil_bandeja"] == "todos"
    assert "perfil_descanso" not in config.DEFAULTS


# ---------------------------------------------------------------- modo de prueba



# ---------------------------------------------------------------- mensajes del perfil (leads)


def _mensaje(conn, persona, texto, mid):
    with conn:
        conn.execute("INSERT INTO mensajes (user_id, de, texto, creado_en, plataforma, mid) "
                     "VALUES (?, 'persona', ?, ?, 'facebook_perfil', ?)", (persona, texto, iso(AHORA), mid))


def test_telefono_por_el_chat_del_perfil_da_un_lead_del_perfil(base, canal, monkeypatch):
    from bot import leads

    monkeypatch.setattr(leads, "enviar", lambda *a, **k: None)
    _mensaje(base, "perfil:777", "mi número es 801 555 1234", "perfil:f1")
    procesar.procesar_mensajes(base, canal, AHORA, canal=PERFIL)
    lead = base.execute("SELECT * FROM leads").fetchone()
    assert lead["plataforma"] == "facebook_perfil" and lead["confirmacion"] == "enviada"
    assert canal.de("enviar_mensaje")[0][0] == "perfil:777"
    bot = base.execute("SELECT plataforma FROM mensajes WHERE de = 'bot'").fetchone()
    assert bot["plataforma"] == "facebook_perfil"
    assert base.execute("SELECT plataforma FROM acciones WHERE tipo = 'chat'").fetchone()[0] == "facebook_perfil"


def test_parada_al_confirmar_el_numero_corta_y_no_lo_da_por_enviado(base, canal, monkeypatch):
    from bot import leads

    monkeypatch.setattr(leads, "enviar", lambda *a, **k: None)
    _mensaje(base, "perfil:777", "801 555 1234", "perfil:f1")
    canal.poner("enviar_mensaje", ParadaCanal("captcha", sin_enviar=True))
    with pytest.raises(ParadaCanal):
        procesar.procesar_mensajes(base, canal, AHORA, canal=PERFIL)
    assert base.execute("SELECT confirmacion FROM leads").fetchone()[0] == "pendiente"
    canal.poner("enviar_mensaje", ParadaCanal("captcha", sin_enviar=False))
    with pytest.raises(ParadaCanal):
        procesar.procesar_mensajes(base, canal, AHORA, canal=PERFIL)
    assert base.execute("SELECT confirmacion FROM leads").fetchone()[0] == "incierta"  # nunca se repite
    procesar.procesar_mensajes(base, canal, AHORA, canal=PERFIL)
    assert len(canal.de("enviar_mensaje")) == 2


def test_info_por_el_chat_del_perfil(base, canal):
    _mensaje(base, "perfil:999", "ACADEMIA por favor", "perfil:f2")  # palabra clave (CONTRATOS §12)
    procesar.procesar_mensajes(base, canal, AHORA, canal=PERFIL)
    k = base.execute("SELECT * FROM contactos WHERE user_id = 'perfil:999'").fetchone()
    assert k["resultado"] == "info" and k["plataforma"] == "facebook_perfil"
    assert [a[0] for a in canal.de("enviar_mensaje")] == ["perfil:999"]
