"""Auditoría de la base, la configuración y el despliegue (agente C, 1 dic). Cada test reproduce un fallo concreto."""

from __future__ import annotations

import gzip
import os
import shutil
import sqlite3
import stat
import subprocess
import threading
from datetime import timedelta
from pathlib import Path
from typing import ClassVar

import pytest
from conftest import AHORA

from bot import alertas, config, db, limpieza
from bot.ritmo import iso

RAIZ = Path(__file__).resolve().parent.parent
DESPLIEGUE = RAIZ / "despliegue"


def _modo(ruta: Path) -> int:
    return stat.S_IMODE(ruta.stat().st_mode)


# ---------------------------------------------------------------- .env


@pytest.mark.parametrize("separador", ["\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", " ", " "])
def test_env_rechaza_separadores_de_linea_que_partirian_el_valor(tmp_path, monkeypatch, separador):
    """C1: `guardar_secretos` solo miraba \\n y \\r, pero relee el archivo con `splitlines()`, que también corta en
    \\x0b, \\x85, \\u2028… En la siguiente escritura el valor quedaba partido en dos líneas (la contraseña cambiaba
    sola y el trozo de después podía acabar leyéndose como otra clave del .env)."""
    monkeypatch.setenv(config.VAR_CARPETA_DATOS, str(tmp_path))
    with pytest.raises(ValueError):
        config.guardar_secretos({"SMTP_CONTRASENA": f"abc{separador}CENTRAL_URL=https://otro"})
    config.guardar_secretos({"PANEL_SESION": "x"})
    assert config.cargar_secretos().get("SMTP_CONTRASENA") is None
    assert config.cargar_secretos().get("CENTRAL_URL") is None


def test_env_valor_raro_se_conserva_tras_varias_escrituras(tmp_path, monkeypatch):
    """Lo que sí se acepta (comillas, #, barras, $, espacios, ñ) se lee igual después de reescribir el .env."""
    monkeypatch.setenv(config.VAR_CARPETA_DATOS, str(tmp_path))
    raro = 'a"b\\c #d $HOME e\\nñ\t'
    config.guardar_secretos({"SMTP_CONTRASENA": raro})
    config.guardar_secretos({"PANEL_SESION": "x"})
    config.guardar_secretos({"META_PAGE_TOKEN": "EAAB"})
    assert config.cargar_secretos().get("SMTP_CONTRASENA") == raro


@pytest.mark.skipif(os.name == "nt", reason="permisos de Unix")
def test_env_nace_solo_legible_por_el_usuario(tmp_path, monkeypatch):
    """C2: el temporal del .env se escribía con la umask del proceso (0644 en una terminal) y luego se le hacía chmod:
    entre una cosa y otra el token de la Página quedaba legible para otros usuarios. Aquí el chmod no hace nada:
    el archivo tiene que nacer ya con 0600."""
    monkeypatch.setenv(config.VAR_CARPETA_DATOS, str(tmp_path))
    monkeypatch.setattr(Path, "chmod", lambda self, modo, **k: None)
    anterior = os.umask(0o022)
    try:
        config.guardar_secretos({"META_PAGE_TOKEN": "EAABsecreto"})
    finally:
        os.umask(anterior)
    assert _modo(tmp_path / ".env") == 0o600


@pytest.mark.skipif(os.name == "nt", reason="permisos de Unix")
def test_carpeta_de_datos_nueva_solo_para_el_usuario(tmp_path, monkeypatch):
    """C3: la carpeta de datos (bot.db con teléfonos, .env, logs) se creaba con 0755 en una terminal normal."""
    monkeypatch.setenv(config.VAR_CARPETA_DATOS, str(tmp_path / "datos"))
    anterior = os.umask(0o022)
    try:
        carpeta = config.carpeta_datos(crear=True)
    finally:
        os.umask(anterior)
    assert _modo(carpeta) == 0o700


def test_env_dos_escrituras_a_la_vez_no_se_pisan(tmp_path, monkeypatch):
    """C4: `guardar_secretos` lee, cambia y escribe sin candado y con un temporal de nombre fijo. Dos peticiones del
    panel a la vez (p. ej. «Guardar token» y «Salir», que cambia PANEL_SESION) podían perder una de las dos claves."""
    monkeypatch.setenv(config.VAR_CARPETA_DATOS, str(tmp_path))
    config.guardar_secretos({"PANEL_SESION": "vieja"})
    leer_original = Path.read_text
    otro_listo = threading.Event()
    hilo: list[threading.Thread] = []

    def leer(self, *a, **k):
        texto = leer_original(self, *a, **k)
        if self.name == ".env" and not hilo:
            # Mientras este hilo tiene el .env leído, otro guarda otra clave.
            t = threading.Thread(target=lambda: (config.guardar_secretos({"META_PAGE_TOKEN": "EAABnuevo"}),
                                                 otro_listo.set()))
            hilo.append(t)
            t.start()
            otro_listo.wait(0.5)  # con candado, el otro espera a que este termine
        return texto

    monkeypatch.setattr(Path, "read_text", leer)
    config.guardar_secretos({"PANEL_SESION": "nueva"})
    hilo[0].join(5)
    s = config.cargar_secretos()
    assert s.get("PANEL_SESION") == "nueva" and s.get("META_PAGE_TOKEN") == "EAABnuevo"


# ---------------------------------------------------------------- poda


def test_la_poda_no_borra_mensajes_sin_revisar(conn):
    """C5: la poda borraba los mensajes de más de 180 días aunque aún no se hubieran revisado (`procesado = 0`).
    La limpieza corre en la primera vuelta, antes de revisar los mensajes: tras una parada larga del proceso
    «trabajar», un teléfono que llegó por Messenger se borraba sin crear el lead."""
    viejo = iso(AHORA - timedelta(days=200))
    with conn:
        conn.execute("INSERT INTO mensajes (user_id, de, texto, creado_en, procesado) "
                     "VALUES ('psid-ana', 'persona', 'mi cel 8015551234', ?, 0)", (viejo,))
        conn.execute("INSERT INTO mensajes (user_id, de, texto, creado_en, procesado) "
                     "VALUES ('psid-ana', 'persona', 'gracias', ?, 1)", (viejo,))
    borrados = limpieza.podar_base(conn, AHORA)
    assert borrados["mensajes"] == 1
    assert [f[0] for f in conn.execute("SELECT texto FROM mensajes")] == ["mi cel 8015551234"]


def test_la_poda_no_toca_lo_que_sostiene_un_dm_por_persona_ni_los_leads(conn):
    """I1 y leads: comentarios con DM (o DM en el aire) y leads de hace años siguen tras la poda."""
    muy_viejo = iso(AHORA - timedelta(days=1000))
    with conn:
        conn.execute("INSERT INTO publicaciones (id, primera_vez) VALUES ('P_1', ?)", (muy_viejo,))
        conn.execute("INSERT INTO comentarios (id, post_id, user_id, recibido_en, estado, dm_en, actualizado_en) "
                     "VALUES ('c1', 'P_1', 'u1', ?, 'completado', ?, ?)", (muy_viejo, muy_viejo, muy_viejo))
        conn.execute("INSERT INTO comentarios (id, post_id, user_id, recibido_en, estado, motivo, actualizado_en) "
                     "VALUES ('c2', 'P_1', 'u2', ?, 'fallido', 'dm_incierto', ?)", (muy_viejo, muy_viejo))
        conn.execute("INSERT INTO leads (user_id, usuario, telefono, creado_en) VALUES ('u1', 'Ana', '8015551234', ?)",
                     (muy_viejo,))
    limpieza.podar_base(conn, AHORA)
    assert conn.execute("SELECT COUNT(*) FROM comentarios").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 1


# ---------------------------------------------------------------- correo


class _SMTPFalso:
    enviados: ClassVar[list] = []

    def __init__(self, *a, **k):
        self.esmtp_features = {"auth": "PLAIN"}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self, **k):
        pass

    def ehlo_or_helo_if_needed(self):
        pass

    def docmd(self, *a):
        return 235, b"ok"

    def send_message(self, msg):
        _SMTPFalso.enviados.append(msg)


def test_un_salto_de_linea_en_el_asunto_no_tumba_el_aviso(tmp_path, monkeypatch):
    """C6: el asunto lleva el nombre de Facebook de la persona («Lead nuevo: …», «Contesta a …»). Con un salto de
    línea, `EmailMessage` lanzaba ValueError, que nadie captura (solo OSError/SMTPException/UnicodeError): el aviso
    del lead no salía y `leads.reintentar` se cortaba ahí, sin reintentar los leads de después."""
    monkeypatch.setenv(config.VAR_CARPETA_DATOS, str(tmp_path))
    config.guardar_secretos({"SMTP_HOST": "smtp.local", "SMTP_PUERTO": "587", "SMTP_USUARIO": "a@b.com",
                             "SMTP_CONTRASENA": "clave"})
    monkeypatch.setattr(alertas.smtplib, "SMTP", _SMTPFalso)
    _SMTPFalso.enviados = []
    assert alertas._enviar("Lead nuevo: Ana\r\nBcc: otro@x.com", "cuerpo", ["c@d.com"]) is True
    asunto = _SMTPFalso.enviados[0]["Subject"]
    assert "\n" not in asunto and "\r" not in asunto and _SMTPFalso.enviados[0]["Bcc"] is None


# ---------------------------------------------------------------- copia de seguridad


def _base_con_datos(carpeta: Path) -> sqlite3.Connection:
    """Una base real (con el esquema), con cambios que aún están solo en el WAL."""
    os.environ[config.VAR_CARPETA_DATOS] = str(carpeta)
    c = db.preparar(sembrar=False)
    c.execute("PRAGMA wal_autocheckpoint = 0")  # que lo último se quede en el -wal
    with c:
        c.execute("INSERT INTO publicaciones (id, primera_vez) VALUES ('P_1', '2026-12-01T00:00:00+00:00')")
        c.execute("INSERT INTO comentarios (id, post_id, user_id, recibido_en, estado, dm_en, actualizado_en) "
                  "VALUES ('c1', 'P_1', 'u1', 'x', 'completado', 'x', 'x')")
        c.execute("INSERT INTO leads (user_id, usuario, telefono, creado_en) VALUES ('u1', 'Ana', '8015551234', 'x')")
    return c


@pytest.mark.skipif(shutil.which("bash") is None or shutil.which("python3") is None, reason="hace falta bash y python3")
def test_copia_de_seguridad_se_puede_restaurar(tmp_path, monkeypatch):
    """La copia (API de backup de SQLite) con el bot escribiendo en WAL se restaura y pasa integrity_check, con lo
    que aún no se había pasado del -wal a la base."""
    monkeypatch.setenv(config.VAR_CARPETA_DATOS, str(tmp_path / "datos"))
    datos = tmp_path / "datos"
    c = _base_con_datos(datos)
    try:
        assert (datos / "bot.db-wal").stat().st_size > 0
        (datos / ".env").write_text('META_PAGE_TOKEN="EAABx"\n', encoding="utf-8")
        r = subprocess.run(["bash", str(DESPLIEGUE / "copia-seguridad.sh"), str(datos), str(datos / "copias")],
                           capture_output=True, text=True, timeout=60, check=False)
        assert r.returncode == 0, r.stderr
    finally:
        c.close()
    copias = list((datos / "copias").glob("bot-*.db.gz"))
    assert len(copias) == 1
    restaurada = tmp_path / "restaurada.db"
    with gzip.open(copias[0], "rb") as f:
        restaurada.write_bytes(f.read())
    r_conn = sqlite3.connect(restaurada)
    try:
        assert r_conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert r_conn.execute("SELECT COUNT(*) FROM comentarios WHERE dm_en IS NOT NULL").fetchone()[0] == 1
        assert r_conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 1
        assert r_conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION_ESQUEMA
    finally:
        r_conn.close()
    if os.name != "nt":
        assert _modo(copias[0]) == 0o600 and _modo(datos / "copias" / "env.ultimo") == 0o600


@pytest.mark.skipif(shutil.which("bash") is None or shutil.which("python3") is None, reason="hace falta bash y python3")
def test_copia_fallida_no_deja_un_archivo_a_medias(tmp_path):
    """C7: si la copia fallaba (base dañada, disco lleno, integrity_check malo), `set -e` cortaba el script pero el
    `bot-….db` a medias se quedaba en copias/ para siempre (ni el script ni la poda lo borran: no es .db.gz) y podía
    confundirse con una copia buena al restaurar."""
    datos = tmp_path / "datos"
    datos.mkdir()
    (datos / "bot.db").write_bytes(b"esto no es una base de SQLite" * 100)
    r = subprocess.run(["bash", str(DESPLIEGUE / "copia-seguridad.sh"), str(datos), str(datos / "copias")],
                       capture_output=True, text=True, timeout=60, check=False)
    assert r.returncode != 0
    assert [p.name for p in (datos / "copias").iterdir()] == []


# ---------------------------------------------------------------- despliegue


def test_desplegar_usa_la_version_de_graph_del_contrato():
    """C8: DESPLEGAR.md mandaba poner GRAPH_VERSION=v23.0 en el .env, distinta de la del contrato y de la que usa el
    código por defecto (v27.0): con el .env de la guía, el bot llamaba a otra versión de la Graph API que la probada."""
    texto = (DESPLIEGUE / "DESPLEGAR.md").read_text(encoding="utf-8")
    versiones = [linea.split("=", 1)[1].strip() for linea in texto.splitlines() if linea.startswith("GRAPH_VERSION=")]
    assert versiones and all(v == config.GRAPH_VERSION_POR_DEFECTO for v in versiones)


@pytest.mark.parametrize("unidad", ["bot-fb-web.service", "bot-fb.service", "bot-fb-copia.service"])
def test_unidades_systemd_endurecidas(unidad):
    """Las tres unidades: usuario sin privilegios, sin escalar, sistema de solo lectura salvo los datos, umask 077."""
    lineas = {linea.split("=", 1)[0]: linea.split("=", 1)[1] for linea in
              (DESPLIEGUE / unidad).read_text(encoding="utf-8").splitlines() if "=" in linea and not linea.startswith("#")}
    assert lineas["User"] == "botfb" and lineas["NoNewPrivileges"] == "yes"
    assert lineas["ProtectSystem"] == "strict" and lineas["ProtectHome"] == "yes" and lineas["PrivateTmp"] == "yes"
    assert lineas["UMask"] == "0077" and lineas["CapabilityBoundingSet"] == ""
    assert "/var/lib/bot-facebook" in lineas["ReadWritePaths"]


def test_caddy_solo_hace_de_proxy_a_localhost_y_limita_el_cuerpo():
    texto = (DESPLIEGUE / "Caddyfile").read_text(encoding="utf-8")
    proxys = [linea.split()[1] for linea in texto.splitlines() if linea.strip().startswith("reverse_proxy")]
    assert proxys == ["127.0.0.1:8766"]
    assert "max_size" in texto and "Strict-Transport-Security" in texto
