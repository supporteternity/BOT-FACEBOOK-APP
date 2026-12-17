"""Leads básicos por Messenger (fase 4): un mensaje con teléfono → lead, email (SMTP local real), webhook y
`confirmar_numero` dentro de las 24 h. Graph falso: nada sale a internet."""

from datetime import timedelta
from email.header import decode_header, make_header

import httpx
import pytest
from conftest import AHORA, PAGINA, meter_comentario
from graph_falso import OK_DM, GraphFalso, error
from smtp_local import ServidorLocal

from bot import alertas, config, freno, leads, procesar, textos, webhook
from bot.ritmo import iso

PSID = "psid-ana"


@pytest.fixture
def smtp(monkeypatch):
    with ServidorLocal() as s:
        monkeypatch.setattr(alertas, "_contexto_tls", s.contexto_cliente)
        yield s


@pytest.fixture
def base(conn, smtp):
    textos.sembrar(conn)
    config.guardar(conn, "modo_prueba", False)
    config.guardar(conn, "emails_alerta", ["dueno@salvaje.com"])
    config.guardar_secretos(smtp.datos())
    return conn


def llega(conn, texto, mid="m1", psid=PSID, hace=timedelta(minutes=1)):
    webhook.guardar(conn, [], [webhook.EventoMensaje(mid, psid, texto, iso(AHORA - hace), PAGINA, False)], AHORA)


def test_mensaje_con_telefono_lead_email_y_confirmacion(base, smtp):
    meter_comentario(base, "c1", "Ana López", post=f"{PAGINA}_7", user_id=PSID)
    with base:
        base.execute("UPDATE contactos SET post_origen = ? WHERE user_id = ?", (f"{PAGINA}_7", PSID))
    llega(base, "Claro, mi número es (801) 555-1234")
    falso = GraphFalso()
    assert procesar.procesar_mensajes(base, falso.graph(), AHORA) == 2  # 1 mensaje + 1 confirmación
    lead = base.execute("SELECT * FROM leads").fetchone()
    assert lead["telefono"] == "8015551234" and lead["post_id"] == f"{PAGINA}_7" and lead["correo_en"]
    assert lead["confirmacion"] == "enviada" and lead["mensaje_en"] == iso(AHORA - timedelta(minutes=1))
    assert falso.de("perfil") == []  # el nombre ya se sabía por el comentario
    k = base.execute("SELECT * FROM contactos WHERE user_id = ?", (PSID,)).fetchone()
    assert k["humano"] == 1 and k["etapa"] == "C" and k["telefono"] == "8015551234"
    [correo] = smtp.mensajes
    assert "Ana López" in str(make_header(decode_header(correo["Subject"])))
    assert "801 555 1234" in correo.get_payload(decode=True).decode()
    [envio] = falso.de("mensaje")
    assert envio["cuerpo"]["recipient"] == {"id": PSID} and envio["cuerpo"]["messaging_type"] == "RESPONSE"
    assert envio["cuerpo"]["message"]["text"] in textos.TEXTOS_DE_FABRICA["confirmar_numero"]
    assert base.execute("SELECT procesado FROM mensajes WHERE de = 'persona'").fetchone()[0] == 1
    assert base.execute("SELECT COUNT(*) FROM mensajes WHERE de = 'bot'").fetchone()[0] == 1
    assert ("chat", "ok") in [tuple(f) for f in base.execute("SELECT tipo, resultado FROM acciones")]


def test_mensaje_sin_telefono_no_es_lead_pero_recibe_la_info(base, smtp):
    """Plan 2.0 (P4, P1): en la Página, cualquier mensaje recibe la información una vez, como en el perfil."""
    llega(base, "¿cuánto cuesta?")
    falso = GraphFalso()
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert len(falso.de("mensaje")) == 1 and smtp.mensajes == []
    assert base.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 0
    assert base.execute("SELECT procesado FROM mensajes").fetchone()[0] == 1


def test_idempotente_y_sin_lead_repetido(base):
    llega(base, "8015551234")
    llega(base, "8015551234")  # Meta reenvía el mismo aviso
    llega(base, "otra vez 8015551234", mid="m2")
    falso = GraphFalso()
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert base.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 1
    assert len(falso.de("mensaje")) == 1


def test_si_la_confirmacion_falla_el_lead_no_se_repite(base):
    llega(base, "mi cel 801 555 1234")
    falso = GraphFalso().poner("mensaje", error(None, None, 500))
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert base.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 1
    assert len(falso.de("mensaje")) == 1
    assert base.execute("SELECT procesado FROM mensajes").fetchone()[0] == 1
    assert base.execute("SELECT confirmacion FROM leads").fetchone()[0] == "incierta"


def test_fuera_de_las_24_horas_no_se_confirma(base):
    llega(base, "801 555 1234", hace=timedelta(hours=25))
    falso = GraphFalso()
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert base.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 1
    assert falso.de("mensaje") == []
    assert base.execute("SELECT confirmacion FROM leads").fetchone()[0] == "fuera_de_plazo"
    assert base.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'confirmar_fuera_de_plazo'").fetchone()[0] == 1


def test_persona_que_ya_lleva_el_equipo_no_hace_nada(base):
    with base:
        base.execute("INSERT INTO contactos (user_id, usuario, humano) VALUES (?, 'Ana', 1)", (PSID,))
    llega(base, "801 555 1234")
    falso = GraphFalso()
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert base.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 0 and falso.llamadas == []


def test_modo_de_prueba_registra_el_lead_pero_no_contesta(base):
    config.guardar(base, "modo_prueba", True)
    llega(base, "801 555 1234")
    falso = GraphFalso()
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert base.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 1
    assert falso.de("mensaje") == []
    assert base.execute("SELECT confirmacion FROM leads").fetchone()[0] == "simulada"
    assert ("chat", "simulado") in [tuple(f) for f in base.execute("SELECT tipo, resultado FROM acciones")]


def test_token_caducado_al_confirmar_para_el_bot_y_sale_al_reanudar(base):
    llega(base, "801 555 1234")
    falso = GraphFalso().poner("mensaje", error(190), OK_DM)
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert base.execute("SELECT modo FROM estado_bot").fetchone()[0] == "token_invalido"
    assert base.execute("SELECT COUNT(*), MAX(confirmacion) FROM leads").fetchone()[:] == (1, "pendiente")
    procesar.procesar_mensajes(base, falso.graph(), AHORA + timedelta(minutes=5))
    assert len(falso.de("mensaje")) == 1  # parado: espera
    freno.Freno(base).reanudar_manual(AHORA + timedelta(minutes=10))
    procesar.procesar_mensajes(base, falso.graph(), AHORA + timedelta(minutes=10))
    assert len(falso.de("mensaje")) == 2
    assert base.execute("SELECT confirmacion FROM leads").fetchone()[0] == "enviada"


# «cortacircuitos» ya no para a la Página (CONTRATOS §12): ver test_con_meta_caida_la_pagina_confirma_sin_esperar.
@pytest.mark.parametrize("modo", ["pausa", "parado_revision", "token_invalido", "limite_meta"])
def test_parado_registra_el_lead_y_confirma_al_volver(base, smtp, modo):
    if modo == "pausa":
        config.guardar(base, "orden_pausa", True)
    else:
        with base:
            base.execute("UPDATE estado_bot SET modo = ?", (modo,))
    llega(base, "801 555 1234")
    falso = GraphFalso()
    assert procesar.procesar_mensajes(base, falso.graph(), AHORA) == 1
    lead = base.execute("SELECT * FROM leads").fetchone()
    assert lead["correo_en"] and lead["confirmacion"] == "pendiente" and len(smtp.mensajes) == 1
    assert falso.de("mensaje") == []
    # Vuelve a activo dentro de las 24 h: sale la confirmación (una sola).
    config.guardar(base, "orden_pausa", False)
    with base:
        base.execute("UPDATE estado_bot SET modo = 'activo'")
        base.execute("DELETE FROM eventos WHERE tipo = 'meta_caida'")
    procesar.procesar_mensajes(base, falso.graph(), AHORA + timedelta(hours=2))
    procesar.procesar_mensajes(base, falso.graph(), AHORA + timedelta(hours=3))
    assert len(falso.de("mensaje")) == 1
    assert base.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 1


def test_con_meta_caida_la_pagina_confirma_sin_esperar(base, smtp):
    with base:
        base.execute("INSERT INTO eventos (tipo, detalle, creado_en) VALUES ('meta_caida', 'x', ?)", (iso(AHORA),))
    llega(base, "801 555 1234")
    falso = GraphFalso()
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert len(falso.de("mensaje")) == 1
    assert base.execute("SELECT confirmacion FROM leads").fetchone()[0] == "enviada"


def test_parado_mas_de_24_horas_fuera_de_plazo(base):
    config.guardar(base, "orden_pausa", True)
    llega(base, "801 555 1234")
    falso = GraphFalso()
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    config.guardar(base, "orden_pausa", False)
    procesar.procesar_mensajes(base, falso.graph(), AHORA + timedelta(hours=25))
    assert falso.de("mensaje") == []
    assert base.execute("SELECT confirmacion FROM leads").fetchone()[0] == "fuera_de_plazo"
    assert base.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'confirmar_fuera_de_plazo'").fetchone()[0] == 1


def test_sin_secretos_de_meta_el_lead_se_registra_igual(base):
    llega(base, "801 555 1234")
    assert procesar.procesar_mensajes(base, None, AHORA) == 1
    assert base.execute("SELECT confirmacion FROM leads").fetchone()[0] == "pendiente"


def test_si_muere_entre_el_lead_y_la_confirmacion_sale_despues(base, monkeypatch):
    llega(base, "801 555 1234")
    falso = GraphFalso()

    def muere(*_a, **_k):
        raise SystemExit("kill -9")

    original = procesar.confirmar_pendientes
    monkeypatch.setattr(procesar, "confirmar_pendientes", muere)
    with pytest.raises(SystemExit):
        procesar.procesar_mensajes(base, falso.graph(), AHORA)
    monkeypatch.setattr(procesar, "confirmar_pendientes", original)
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert len(falso.de("mensaje")) == 1 and base.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 1


def test_confirmacion_en_el_aire_no_se_repite(base):
    llega(base, "801 555 1234")
    falso = GraphFalso().poner("mensaje", httpx.ReadTimeout)  # quizá salió: no se repite
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert len(falso.de("mensaje")) == 1
    assert base.execute("SELECT confirmacion FROM leads").fetchone()[0] == "incierta"


def test_sin_conexion_la_confirmacion_se_reintenta(base):
    llega(base, "801 555 1234")
    falso = GraphFalso().poner("mensaje", httpx.ConnectError, OK_DM)
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert base.execute("SELECT confirmacion FROM leads").fetchone()[0] == "pendiente"
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert base.execute("SELECT confirmacion FROM leads").fetchone()[0] == "enviada"
    assert len(falso.de("mensaje")) == 2


def test_quedo_enviando_tras_morir_no_se_repite(base):
    llega(base, "801 555 1234")
    procesar.procesar_mensajes(base, None, AHORA)
    with base:
        base.execute("UPDATE leads SET confirmacion = 'enviando'")
    falso = GraphFalso()
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert falso.de("mensaje") == []


def test_sin_nombre_se_pregunta_a_meta_una_vez(base):
    llega(base, "801 555 1234")
    falso = GraphFalso().poner("perfil", (200, {"first_name": "Rosa", "name": "Rosa Díaz"}))
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert len(falso.de("perfil")) == 1 and falso.de("perfil")[0]["url"].endswith("fields=first_name%2Cname")
    assert base.execute("SELECT usuario FROM leads").fetchone()[0] == "Rosa Díaz"
    assert base.execute("SELECT usuario FROM contactos WHERE user_id = ?", (PSID,)).fetchone()[0] == "Rosa Díaz"


def test_si_meta_no_da_el_nombre_sigue_sin_nombre(base):
    llega(base, "801 555 1234")
    falso = GraphFalso().poner("perfil", error(100, 33))
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert base.execute("SELECT usuario, confirmacion FROM leads").fetchone()[:] == ("", "enviada")
    assert base.execute("SELECT modo FROM estado_bot").fetchone()[0] == "activo"  # no para el bot


def test_sin_telefono_no_se_pregunta_el_nombre(base):
    llega(base, "hola")
    falso = GraphFalso()
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert falso.de("perfil") == []  # Plan 2.0 (P4): sí recibe la información, pero no se busca su nombre


def test_correo_caido_el_lead_se_guarda_y_se_reintenta(conn, monkeypatch):
    textos.sembrar(conn)
    config.guardar(conn, "modo_prueba", False)
    llamadas = []

    def falla(*a, **k):
        llamadas.append(1)
        raise OSError("sin red")

    monkeypatch.setattr(alertas, "_enviar", falla)
    llega(conn, "801 555 1234")
    procesar.procesar_mensajes(conn, GraphFalso().graph(), AHORA)
    lead = conn.execute("SELECT * FROM leads").fetchone()
    assert lead["correo_en"] is None and llamadas
    monkeypatch.setattr(alertas, "_enviar", lambda *a, **k: True)
    monkeypatch.setattr(alertas, "correo_configurado", lambda: True)
    leads.reintentar(conn, AHORA + timedelta(minutes=11))
    assert conn.execute("SELECT correo_en FROM leads").fetchone()[0]


def test_si_la_base_falla_el_mensaje_no_se_pierde(base, monkeypatch):
    """Revisión: con «database is locked» al guardar el lead, el mensaje quedaba revisado y el lead se perdía."""
    import sqlite3

    llega(base, "mi número 801 555 1234")
    original = leads.apuntar

    def roto(*_a, **_k):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(leads, "apuntar", roto)
    procesar.procesar_mensajes(base, None, AHORA)
    assert base.execute("SELECT procesado FROM mensajes").fetchone()[0] == 0
    monkeypatch.setattr(leads, "apuntar", original)
    procesar.procesar_mensajes(base, None, AHORA + timedelta(minutes=1))
    assert base.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 1
    assert base.execute("SELECT procesado FROM mensajes").fetchone()[0] == 1


def test_un_mensaje_que_siempre_falla_se_descarta_al_quinto(base, monkeypatch):
    llega(base, "mi número 801 555 1234")

    def roto(*_a, **_k):
        raise ValueError("dato raro")

    monkeypatch.setattr(procesar, "_mensaje", roto)
    for i in range(4):
        procesar.procesar_mensajes(base, None, AHORA + timedelta(minutes=i))
        assert base.execute("SELECT procesado FROM mensajes").fetchone()[0] == 0
    procesar.procesar_mensajes(base, None, AHORA + timedelta(minutes=5))
    assert base.execute("SELECT procesado FROM mensajes").fetchone()[0] == 1
    assert base.execute("SELECT COUNT(*) FROM eventos WHERE tipo = 'error' AND detalle LIKE '%descartado%'"
                        ).fetchone()[0] == 1


def test_confirmaciones_a_medias_al_arrancar(base):
    llega(base, "801 555 1234")
    procesar.procesar_mensajes(base, None, AHORA)
    with base:
        base.execute("UPDATE leads SET confirmacion = 'enviando', confirmacion_en = ?", (iso(AHORA),))
    assert procesar.confirmaciones_colgadas(base, AHORA + timedelta(minutes=5)) == 0
    assert procesar.confirmaciones_colgadas(base, AHORA + timedelta(minutes=11)) == 1
    assert base.execute("SELECT confirmacion FROM leads").fetchone()[0] == "incierta"


def test_modo_de_prueba_confirma_solo_por_psid(base):
    config.guardar(base, "modo_prueba", True)
    config.guardar(base, "usuarios_prueba", [PSID])
    llega(base, "801 555 1234")
    falso = GraphFalso()
    procesar.procesar_mensajes(base, falso.graph(), AHORA)
    assert len(falso.de("mensaje")) == 1
