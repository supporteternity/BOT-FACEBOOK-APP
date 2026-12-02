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


def mensajes(conn):
    return conn.execute("SELECT user_id, texto, mid, procesado, plataforma FROM mensajes ORDER BY id").fetchall()


def test_guarda_lo_de_la_persona_y_mueve_ultimo_visto(conn):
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
    bandeja.guardar(conn, {"chats": [chat("999", [("a1", False, "Me pasas lo de la academia?")])]}, AHORA)
    procesar.procesar_mensajes(conn, None, AHORA, canal=PERFIL)
    assert conn.execute("SELECT resultado FROM contactos WHERE user_id = 'perfil:999'").fetchone()[0] == \
        "info_pendiente"
