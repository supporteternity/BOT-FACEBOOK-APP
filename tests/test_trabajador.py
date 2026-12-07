"""Proceso «trabajar» (CONTRATOS §5): latido, modos, cortacircuitos, sin secretos y parada limpia."""

import threading
import time
from datetime import UTC, datetime, timedelta

import pytest
from conftest import AHORA, meter_comentario
from graph_falso import OK_DM, GraphFalso, error

from bot import alertas, config, graph, textos, trabajador
from bot.ritmo import iso


@pytest.fixture
def base(conn, monkeypatch):
    textos.sembrar(conn)
    config.guardar(conn, "modo_prueba", False)
    monkeypatch.setattr(alertas, "_enviar", lambda *a, **k: True)
    return conn


def nuevo(conn, falso=None, **kw):
    falso = falso or GraphFalso()
    return trabajador.Trabajador(conn, falso.graph, espera_corta=(0.0, 0.0), espera_larga=5.0, **kw), falso


def estado(conn):
    return conn.execute("SELECT * FROM estado_bot").fetchone()


def test_una_vuelta_procesa_la_cola_y_da_latido(base):
    meter_comentario(base, "c1", "Ana")
    t, _ = nuevo(base)
    assert t.vuelta(AHORA) == 0.0
    assert estado(base)["ultimo_latido"] == iso(AHORA)
    assert base.execute("SELECT estado FROM comentarios").fetchone()[0] == "completado"
    assert t.vuelta(AHORA + timedelta(seconds=5)) == 5.0  # sin cola: espera larga


def test_pausa_del_panel(base):
    meter_comentario(base, "c1", "Ana")
    config.guardar(base, "orden_pausa", True)
    t, falso = nuevo(base)
    assert t.vuelta(AHORA) == 5.0
    assert estado(base)["modo"] == "pausado" and falso.llamadas == []
    assert estado(base)["ultimo_latido"] == iso(AHORA)  # parado también da señales
    config.guardar(base, "orden_pausa", False)
    t.vuelta(AHORA + timedelta(seconds=10))
    assert estado(base)["modo"] == "activo" and len(falso.de("dm")) == 1


def test_apagado_no_procesa(base):
    meter_comentario(base, "c1", "Ana")
    config.guardar(base, "apagado", True)
    t, falso = nuevo(base)
    t.vuelta(AHORA)
    assert falso.llamadas == []


@pytest.mark.parametrize("modo", ["parado_revision", "token_invalido"])
def test_paradas_para_una_persona_no_procesan(base, modo):
    meter_comentario(base, "c1", "Ana")
    with base:
        base.execute("UPDATE estado_bot SET modo = ?", (modo,))
    t, falso = nuevo(base)
    t.vuelta(AHORA + timedelta(days=3))
    assert falso.llamadas == [] and estado(base)["modo"] == modo


def test_token_invalido_en_una_vuelta(base):
    meter_comentario(base, "c1", "Ana")
    t, _ = nuevo(base, GraphFalso().poner("dm", error(190)))
    t.vuelta(AHORA)
    assert estado(base)["modo"] == "token_invalido"


def test_limite_meta_espera_y_vuelve_a_activo(base):
    from bot import config

    config.guardar(base, "desborde", False)  # con desborde, el 613 va por el desborde (test_no_se_frena.py)
    meter_comentario(base, "c1", "Ana")
    t, falso = nuevo(base, GraphFalso().poner("dm", error(613), OK_DM))
    t.vuelta(AHORA)
    assert estado(base)["modo"] == "limite_meta"
    t.vuelta(AHORA + timedelta(minutes=59))
    assert estado(base)["modo"] == "limite_meta" and len(falso.de("dm")) == 1
    t.vuelta(AHORA + timedelta(hours=1))
    assert estado(base)["modo"] == "activo"
    assert base.execute("SELECT estado FROM comentarios").fetchone()[0] == "completado"


def test_meta_caida_no_pausa_la_pagina_y_sigue_al_minuto(base):
    # CONTRATOS §12: ya no hay pausa de 30 min; al minuto se reintenta y, si Meta vuelve, sigue.
    for i in range(6):
        meter_comentario(base, f"c{i}", f"Persona{i}", hace_min=30 - i)
    t, falso = nuevo(base, GraphFalso().poner("dm", error(None, None, 500)))
    t.vuelta(AHORA)
    assert base.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'meta_caida'").fetchone()[0] == 1
    falso.poner("dm", OK_DM)
    t.vuelta(AHORA + timedelta(minutes=1))
    assert base.execute("SELECT COUNT(*) FROM comentarios WHERE estado = 'completado'").fetchone()[0] == 6
    assert estado(base)["modo"] == "activo"


def test_sin_secretos_no_peta_y_avisa_una_vez(base):
    meter_comentario(base, "c1", "Ana")
    t = trabajador.Trabajador(base, graph.desde_entorno, espera_larga=5.0, espera_sin_secretos=7.0)
    assert t.vuelta(AHORA) == 7.0
    assert t.vuelta(AHORA + timedelta(minutes=1)) == 7.0
    assert base.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'sin_secretos'").fetchone()[0] == 1
    assert base.execute("SELECT estado FROM comentarios").fetchone()[0] == "pendiente"
    assert estado(base)["ultimo_latido"] == iso(AHORA + timedelta(minutes=1))


def test_el_graph_se_rehace_si_cambia_el_env(base):
    creados = []

    def fabrica():
        creados.append(1)
        return GraphFalso().graph()

    t = trabajador.Trabajador(base, fabrica, espera_larga=5.0)
    t.vuelta(AHORA)
    t.vuelta(AHORA)
    assert len(creados) == 1
    config.guardar_secretos({"META_PAGE_TOKEN": "nuevo"})
    t.vuelta(AHORA)
    assert len(creados) == 2


def test_bucle_una_vuelta_y_para_limpio(base):
    # El bucle usa el reloj de verdad: el comentario se fecha ahora (con AHORA fijo, a los 7 días caducaba y el test
    # dependía del día en que se pasara).
    meter_comentario(base, "c1", "Ana")
    with base:
        base.execute("UPDATE comentarios SET recibido_en = ?, comentado_en = ? WHERE id = 'c1'",
                     (iso(datetime.now(UTC)),) * 2)
    falso = GraphFalso()
    parar = threading.Event()
    hilo = threading.Thread(target=trabajador.bucle, args=(parar, falso.graph),
                            kwargs={"espera_corta": (0.01, 0.01), "espera_larga": 0.01})
    hilo.start()
    limite = time.monotonic() + 5
    while not falso.de("respuesta") and time.monotonic() < limite:
        time.sleep(0.01)
    parar.set()
    hilo.join(timeout=5)
    assert not hilo.is_alive()
    assert len(falso.de("dm")) == 1 and len(falso.de("respuesta")) == 1


def test_bucle_sobrevive_a_un_fallo_en_una_vuelta(base, monkeypatch):
    parar = threading.Event()
    vueltas = []

    def rota(self, ahora=None):
        vueltas.append(1)
        if len(vueltas) >= 2:
            parar.set()
        raise RuntimeError("algo raro")

    monkeypatch.setattr(trabajador.Trabajador, "vuelta", rota)
    trabajador.bucle(parar, GraphFalso().graph, conn=base, espera_larga=0.0)
    assert len(vueltas) == 2
    assert base.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'error'").fetchone()[0] == 2


def test_parar_antes_de_empezar_sale_enseguida(base):
    parar = threading.Event()
    parar.set()
    trabajador.bucle(parar, GraphFalso().graph, conn=base)


def test_limpieza_diaria_y_leads(base, monkeypatch):
    llamadas = []
    monkeypatch.setattr(trabajador.limpieza, "podar_base", lambda conn, ahora: llamadas.append("poda"))
    monkeypatch.setattr(trabajador.leads, "reintentar", lambda conn, ahora: llamadas.append("leads"))
    t, _ = nuevo(base)
    t.vuelta(AHORA)
    t.vuelta(AHORA + timedelta(seconds=30))
    t.vuelta(AHORA + timedelta(minutes=2))
    t.vuelta(AHORA + timedelta(days=1, minutes=1))
    assert llamadas.count("poda") == 2 and llamadas.count("leads") == 3


def test_en_pausa_registra_leads_pero_no_confirma(base):
    from bot import webhook

    config.guardar(base, "orden_pausa", True)
    webhook.guardar(base, [], [webhook.EventoMensaje("m1", "psid-1", "mi número 801 555 1234", iso(AHORA), "p",
                                                     False)], AHORA)
    meter_comentario(base, "c1", "Ana")
    t, falso = nuevo(base)
    t.vuelta(AHORA)
    assert base.execute("SELECT confirmacion FROM leads").fetchone()[0] == "pendiente"
    assert falso.de("mensaje") == [] and falso.de("dm") == []
    config.guardar(base, "orden_pausa", False)
    t.vuelta(AHORA + timedelta(minutes=1))
    assert len(falso.de("mensaje")) == 1 and len(falso.de("dm")) == 1


def test_sin_secretos_avisa_como_mucho_una_vez_al_dia_y_como_aviso(base):
    """Auditoría 7 dic: con la Página sin conectar salía un «error» cada hora (unas 90 entradas en 4 días) que tapaba
    lo importante. Ahora: uno al día, también si el proceso se reinicia, y con nivel «aviso»."""
    from panel import admin

    def cuantos():
        return base.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'sin_secretos'").fetchone()[0]

    t = trabajador.Trabajador(base, graph.desde_entorno, espera_larga=5.0, espera_sin_secretos=7.0)
    t.vuelta(AHORA)
    t.vuelta(AHORA + timedelta(hours=2))
    t.vuelta(AHORA + timedelta(hours=23))
    assert cuantos() == 1
    otro = trabajador.Trabajador(base, graph.desde_entorno, espera_larga=5.0, espera_sin_secretos=7.0)  # reinicio
    otro.vuelta(AHORA + timedelta(hours=3))
    assert cuantos() == 1
    otro.vuelta(AHORA + timedelta(hours=24, minutes=1))
    assert cuantos() == 2
    assert admin.nivel_evento("sin_secretos") == "aviso"


def test_sin_secretos_registra_leads(base):
    from bot import webhook

    webhook.guardar(base, [], [webhook.EventoMensaje("m1", "psid-1", "801 555 1234", iso(AHORA), "p", False)], AHORA)
    t = trabajador.Trabajador(base, graph.desde_entorno, espera_larga=5.0, espera_sin_secretos=7.0)
    t.vuelta(AHORA)
    assert base.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 1


def test_candado_un_solo_proceso_trabajar(tmp_path):
    primero = trabajador.candado(tmp_path)
    try:
        assert primero is not None
        assert trabajador.candado(tmp_path) is None
    finally:
        primero.close()
    otro = trabajador.candado(tmp_path)
    assert otro is not None
    otro.close()


def test_main_trabajar_sale_si_ya_hay_otro(conn, monkeypatch, capsys):
    from bot import __main__ as principal

    primero = trabajador.candado()
    try:
        monkeypatch.setattr(trabajador, "bucle", lambda parar: pytest.fail("no debía arrancar"))
        assert principal.trabajar() == 3
        assert "Ya hay otro proceso" in capsys.readouterr().err
    finally:
        primero.close()
        from bot import registro

        registro.limpiar()


def test_bucle_al_arrancar_resuelve_confirmaciones_a_medias(base):
    with base:
        base.execute("INSERT INTO contactos (user_id, usuario) VALUES ('p', 'Ana')")
        base.execute("INSERT INTO leads (user_id, usuario, telefono, creado_en, confirmacion, confirmacion_en) "
                     "VALUES ('p', 'Ana', '8015551234', ?, 'enviando', ?)",
                     (iso(AHORA), iso(AHORA - timedelta(days=1))))
    parar = threading.Event()
    parar.set()
    trabajador.bucle(parar, GraphFalso().graph, conn=base)
    assert base.execute("SELECT confirmacion FROM leads").fetchone()[0] == "incierta"


# ---------------------------------------------------------------- CONTRATOS §13: sin correo, no trabaja


@pytest.mark.sin_correo
def test_sin_correo_la_pagina_no_escribe_pero_guarda_leads(base, monkeypatch):
    monkeypatch.setattr(trabajador, "_correo_listo", lambda: False)
    from bot import webhook

    meter_comentario(base, "c1", "Ana")
    webhook.guardar(base, [], [webhook.EventoMensaje("m1", "psid-1", "801 555 1234", iso(AHORA), "p", False)], AHORA)
    t, falso = nuevo(base)
    falso.poner("dm", OK_DM)
    assert t.vuelta(AHORA) == 5.0
    t.vuelta(AHORA + timedelta(hours=2))
    assert falso.de("dm") == [] and falso.de("respuesta") == []
    assert base.execute("SELECT estado FROM comentarios").fetchone()[0] == "pendiente"
    assert base.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 1
    assert base.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'sin_correo'").fetchone()[0] == 1
    from panel import admin

    assert admin.nivel_evento("sin_correo") == "aviso" and "Sin correo" in admin.nombre_evento("sin_correo")
    assert estado(base)["ultimo_latido"] == iso(AHORA + timedelta(hours=2))
    # Se guarda el correo: la vuelta siguiente trabaja sola.
    monkeypatch.setattr(trabajador, "_correo_listo", lambda: True)
    t.vuelta(AHORA + timedelta(hours=2, minutes=1))
    assert base.execute("SELECT estado FROM comentarios").fetchone()[0] != "pendiente"


@pytest.mark.sin_correo
def test_correo_listo_mira_el_smtp_del_env(base):
    assert trabajador._correo_listo() is False
    config.guardar_secretos({"SMTP_HOST": "smtp.ejemplo.com", "SMTP_PUERTO": "587", "SMTP_USUARIO": "bot@ejemplo.com",
                             "SMTP_CONTRASENA": "x"})
    assert trabajador._correo_listo() is True
