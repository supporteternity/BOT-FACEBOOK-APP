"""Chats del perfil (DISENO-PERFIL.md §2.7 «Lecturas» y §3.5; CONTRATOS §9.5): un resultado perdido no pierde el
teléfono, el `mid` no duplica, `ultimo_visto` se mueve junto a los mensajes y se leen todos los chats."""

from datetime import UTC, datetime

import pytest

from bot import config, procesar
from bot.canal import PERFIL
from bot.perfil import bandeja

AHORA = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)


def chat(numero, mensajes, solicitud=False):
    return {"numero": numero, "nombre": f"Persona {numero}", "solicitud": solicitud,
            "mensajes": [{"firma": f, "propio": p, "texto": t} for f, p, t in mensajes],
            "firma_ultima": mensajes[-1][0] if mensajes else None}


def conocido(conn, numero, nombre="Ana"):
    """Alguien que el bot ya conoce (comentó o ya se leyó su chat): sus mensajes cuentan desde la primera lectura."""
    with conn:
        conn.execute("INSERT INTO contactos (user_id, usuario, plataforma) VALUES (?, ?, ?)",
                     (f"perfil:{numero}", nombre, PERFIL.plataforma))


def mensajes(conn):
    return conn.execute("SELECT user_id, texto, mid, procesado, plataforma FROM mensajes ORDER BY id").fetchall()


def test_guarda_lo_de_la_persona_y_mueve_ultimo_visto(conn):
    conocido(conn, "777", "")
    r = {"chats": [chat("777", [("f1", True, "Hola, aquí la info"), ("f2", False, "Gracias"),
                                ("f3", False, "Mi número es 801 555 1234")])]}
    assert bandeja.guardar(conn, r, AHORA) == 2
    filas = mensajes(conn)
    assert [(m["texto"], m["mid"]) for m in filas] == [("Gracias", "perfil:f2"), ("Mi número es 801 555 1234",
                                                                                   "perfil:f3")]
    assert all(m["user_id"] == "perfil:777" and m["plataforma"] == PERFIL.plataforma and m["procesado"] == 0
               for m in filas)
    k = conn.execute("SELECT * FROM contactos WHERE user_id = 'perfil:777'").fetchone()
    assert k["ultimo_visto"] == "f3" and k["usuario"] == "Persona 777" and k["plataforma"] == PERFIL.plataforma
    assert bandeja.datos_trabajo(conn) == {"firmas": {"777": "f3"}, "max_chats": bandeja.MAX_CHATS}


def test_ultimo_visto_se_mueve_aunque_el_ultimo_sea_nuestro(conn):
    bandeja.guardar(conn, {"chats": [chat("777", [("f1", False, "Hola"), ("f2", True, "Te escribo")])]}, AHORA)
    assert conn.execute("SELECT ultimo_visto FROM contactos").fetchone()[0] == "f2"


def test_un_resultado_perdido_no_pierde_el_telefono_y_no_duplica(conn):
    config.guardar(conn, "perfil_modo_prueba", False)
    conocido(conn, "777")
    lectura = {"chats": [chat("777", [("f1", False, "Mi número es 801 555 1234")])]}
    # La primera lectura se perdió por el camino: el VPS no guardó nada y su firma sigue vacía.
    assert bandeja.datos_trabajo(conn)["firmas"] == {}
    # La siguiente trae lo mismo otra vez (y una tercera, repetida, tampoco duplica).
    assert bandeja.guardar(conn, lectura, AHORA) == 1
    assert bandeja.guardar(conn, lectura, AHORA) == 0
    procesar.procesar_mensajes(conn, None, AHORA, canal=PERFIL)
    leads = conn.execute("SELECT * FROM leads").fetchall()
    assert len(leads) == 1 and leads[0]["user_id"] == "perfil:777" and leads[0]["plataforma"] == PERFIL.plataforma
    assert leads[0]["confirmacion"] == "pendiente"  # sin computadora: el lead queda; la confirmación espera


def test_lee_todos_los_chats_tambien_los_de_amigos(conn):
    assert config.leer(conn, "perfil_bandeja") == "todos"
    bandeja.guardar(conn, {"chats": [chat("999", [("a1", False, "info")])]}, AHORA)
    assert len(mensajes(conn)) == 1


# ---------------------------------------------------------------- chats antiguos (CONTRATOS §15.12, 12 dic)


def test_primera_lectura_de_un_desconocido_es_solo_punto_de_partida(conn):
    """El historial de un chat que el bot no conocía no hace leads ni pide confirmar números viejos."""
    config.guardar(conn, "perfil_modo_prueba", False)
    r = {"chats": [chat("999", [("a1", False, "Mi número es 801 555 1234"), ("a2", True, "Gracias"),
                                ("a3", False, "Me pasas lo de la academia?")])]}
    assert bandeja.guardar(conn, r, AHORA) == 0
    assert [m["procesado"] for m in mensajes(conn)] == [1, 1]
    procesar.procesar_mensajes(conn, None, AHORA, canal=PERFIL)
    assert conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 0
    k = conn.execute("SELECT ultimo_visto, resultado FROM contactos WHERE user_id = 'perfil:999'").fetchone()
    assert k["ultimo_visto"] == "a3" and k["resultado"] != "info_pendiente"


def test_lo_que_escribe_despues_si_cuenta(conn):
    config.guardar(conn, "perfil_modo_prueba", False)
    bandeja.guardar(conn, {"chats": [chat("999", [("a1", False, "Hola de hace meses")])]}, AHORA)
    assert bandeja.guardar(conn, {"chats": [chat("999", [("a2", False, "Mi número es 801 555 1234")])]},
                           AHORA) == 1
    procesar.procesar_mensajes(conn, None, AHORA, canal=PERFIL)
    lead = conn.execute("SELECT * FROM leads").fetchone()
    assert lead["user_id"] == "perfil:999" and lead["confirmacion"] == "pendiente"


def test_quien_comento_cuenta_desde_su_primer_mensaje(conn):
    conocido(conn, "777")
    assert bandeja.guardar(conn, {"chats": [chat("777", [("a1", False, "Mi número es 801 555 1234")])]},
                           AHORA) == 1


def test_una_solicitud_de_mensaje_cuenta_desde_su_primer_mensaje(conn):
    r = {"chats": [chat("999", [("c1", False, "Hola, quiero info")], solicitud=True)]}
    assert bandeja.guardar(conn, r, AHORA) == 1
    assert mensajes(conn)[0]["procesado"] == 0


def test_con_conocidos_solo_personas_conocidas_y_solicitudes(conn):
    config.guardar(conn, "perfil_bandeja", "conocidos")
    with conn:
        conn.execute("INSERT INTO contactos (user_id, usuario, plataforma) VALUES ('perfil:777', 'Ana', ?)",
                     (PERFIL.plataforma,))
    r = {"chats": [chat("777", [("a1", False, "hola")]), chat("888", [("b1", False, "amigo")]),
                   chat("999", [("c1", False, "desconocido")], solicitud=True)]}
    assert bandeja.guardar(conn, r, AHORA) == 2
    assert {m["user_id"] for m in mensajes(conn)} == {"perfil:777", "perfil:999"}


@pytest.mark.parametrize("raro", [None, "x", {"chats": "no"}, {"chats": [{"numero": "abc"}]},
                                  {"chats": [{"numero": "7", "mensajes": [{"firma": "!!", "propio": False,
                                                                           "texto": "x"}]}]},
                                  {"chats": [{"numero": "7", "mensajes": [{"firma": "abcd", "texto": "sin propio"}]}]}])
def test_datos_raros_no_guardan_nada_de_la_persona(conn, raro):
    bandeja.guardar(conn, raro, AHORA)
    assert mensajes(conn) == []


def test_info_en_el_chat_de_cualquiera_recibe_la_informacion(conn):
    """Respuesta del dueño: todos los chats. Un amigo que escribe la palabra clave (ACADEMIA por defecto; antes «info»,
    CONTRATOS §12) también recibe la información."""
    bandeja.guardar(conn, {"chats": [chat("999", [("a0", False, "Hola")])]}, AHORA)  # su chat ya se leyó
    bandeja.guardar(conn, {"chats": [chat("999", [("a1", False, "Me pasas lo de la academia?")])]}, AHORA)
    procesar.procesar_mensajes(conn, None, AHORA, canal=PERFIL)
    assert conn.execute("SELECT resultado FROM contactos WHERE user_id = 'perfil:999'").fetchone()[0] == \
        "info_pendiente"


def test_arreglo_unico_no_manda_confirmaciones_ni_informacion_pendientes_del_perfil(conn):
    """CONTRATOS §15.12: al arrancar el perfil tras actualizar, lo que dejó la primera lectura de chats antiguos no se
    manda. Una sola vez. La Página no se toca."""
    from bot.perfil import bucle

    def meter():
        with conn:
            for uid, plat in (("perfil:1", PERFIL.plataforma), ("psid-1", "facebook")):
                conn.execute("INSERT INTO leads (user_id, usuario, telefono, creado_en, plataforma, confirmacion) "
                             "VALUES (?, 'x', '8015551234', '2026-12-12T01:21:44+00:00', ?, 'pendiente')", (uid, plat))
                conn.execute("INSERT OR REPLACE INTO contactos (user_id, usuario, plataforma, resultado) "
                             "VALUES (?, 'x', ?, 'info_pendiente')", (uid, plat))

    meter()
    bucle.arrancar(conn, AHORA)
    assert sorted(map(tuple, conn.execute("SELECT plataforma, confirmacion FROM leads").fetchall())) == [
        ("facebook", "pendiente"), (PERFIL.plataforma, "fuera_de_plazo")]
    assert dict(conn.execute("SELECT plataforma, resultado FROM contactos").fetchall()) == {
        PERFIL.plataforma: "info_omitida", "facebook": "info_pendiente"}
    # Una sola vez: lo que llegue después sigue su camino normal.
    with conn:
        conn.execute("DELETE FROM leads")
    meter()
    assert bandeja.arreglo_chats_antiguos(conn, AHORA) is False
    bucle.arrancar(conn, AHORA)
    assert conn.execute("SELECT COUNT(*) FROM leads WHERE confirmacion = 'pendiente'").fetchone()[0] == 2
