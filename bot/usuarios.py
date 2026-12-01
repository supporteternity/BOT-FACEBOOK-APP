"""Usuarios del panel (copiado del bot de TikTok; PLAN-PANEL-ADMIN A1, 29 nov).

Antes había una sola contraseña (PANEL_CONTRASENA en .env) y no se sabía quién hacía qué. Ahora cada persona tiene
su usuario y su rol:

| Rol      | Qué puede hacer                                                                         |
|----------|-----------------------------------------------------------------------------------------|
| dueno    | todo                                                                                    |
| soporte  | todo (es quien lleva la instalación)                                                    |
| equipo   | Inicio (ver, pausar y reanudar), Leads, Registro, Publicaciones y Textos. Ni Ajustes,    |
|          | ni Correo, ni la Conexión con la Página, ni apagar, ni Usuarios, ni Administración       |

Al actualizar, la contraseña de siempre pasa a ser el usuario «Dueño» (`desde_contrasena_antigua`): nadie se queda
fuera. Las contraseñas solo se guardan como resumen pbkdf2 (como la de soporte).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime

from bot import config
from bot.ritmo import iso

ROLES = {"dueno": "Dueño", "soporte": "Soporte", "equipo": "Equipo"}
ADMIN = ("dueno", "soporte")  # pueden ver Administración y gestionar usuarios
NOMBRE_DUENO = "Dueño"
MIN_CLAVE = 6
MAX_NOMBRE = 40
# Resumen con el que se compara la contraseña cuando el usuario no existe (no coincide con ninguna).
_RESUMEN_FALSO = "pbkdf2$" + "0" * 32 + "$" + "0" * 64


@dataclass(frozen=True)
class Usuario:
    id: int
    nombre: str
    rol: str
    clave: str  # resumen

    @property
    def es_admin(self) -> bool:
        return self.rol in ADMIN

    @property
    def nombre_rol(self) -> str:
        return ROLES.get(self.rol, self.rol)


class ErrorUsuario(ValueError):
    """Algo que el panel le explica a quien gestiona los usuarios (nombre repetido, contraseña corta…)."""


def _usuario(fila: sqlite3.Row | None) -> Usuario | None:
    return Usuario(fila["id"], fila["nombre"], fila["rol"], fila["clave"]) if fila else None


def hay(conn: sqlite3.Connection) -> bool:
    desde_contrasena_antigua(conn)
    return conn.execute("SELECT 1 FROM usuarios WHERE activo = 1 LIMIT 1").fetchone() is not None


def desde_contrasena_antigua(conn: sqlite3.Connection) -> None:
    """Instalaciones de antes: la contraseña del panel (su resumen, en .env) pasa a ser el usuario «Dueño».

    Recuperar el acceso: si alguien (soporte) escribe a mano una contraseña nueva en .env (PANEL_CONTRASENA, en
    claro), se convierte en su resumen y pasa a ser la contraseña del primer usuario Dueño."""
    guardada = config.cargar_secretos().get("PANEL_CONTRASENA")
    a_mano = bool(guardada) and not config.es_resumen(guardada)
    if a_mano:
        guardada = config.resumen_clave(guardada)
        config.guardar_secretos({"PANEL_CONTRASENA": guardada})
    if conn.execute("SELECT 1 FROM usuarios LIMIT 1").fetchone():
        if a_mano:
            with conn:
                conn.execute("UPDATE usuarios SET clave = ?, activo = 1 WHERE id = (SELECT id FROM usuarios "
                             "WHERE rol = 'dueno' ORDER BY activo DESC, id LIMIT 1)", (guardada,))
        return
    if guardada:
        with conn:
            conn.execute("INSERT OR IGNORE INTO usuarios (nombre, rol, clave, creado_en) VALUES (?, 'dueno', ?, ?)",
                         (NOMBRE_DUENO, guardada, iso(datetime.now().astimezone())))


def por_id(conn: sqlite3.Connection, uid: int) -> Usuario | None:
    return _usuario(conn.execute("SELECT * FROM usuarios WHERE id = ? AND activo = 1", (uid,)).fetchone())


def activos(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM usuarios WHERE activo = 1 ORDER BY id").fetchall()


def todos(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM usuarios ORDER BY activo DESC, id").fetchall()


def comprobar(conn: sqlite3.Connection, nombre: str, clave: str) -> tuple[Usuario | None, str | None]:
    """(usuario, None) si entra; (None, motivo) si no. Sin nombre vale si la contraseña es de un solo usuario
    (así quien entraba solo con la contraseña sigue igual mientras haya un usuario)."""
    desde_contrasena_antigua(conn)
    nombre = (nombre or "").strip()
    if nombre:
        u = _usuario(conn.execute("SELECT * FROM usuarios WHERE nombre = ? AND activo = 1", (nombre,)).fetchone())
        # Auditoría 29 nov (#21): si el usuario no existe se calcula igual el resumen (con uno que nunca coincide),
        # así el tiempo de respuesta no dice qué nombres existen.
        coincide = config.clave_coincide(clave, u.clave if u else _RESUMEN_FALSO)
        if u and coincide:
            return u, None
        return None, "Usuario o contraseña incorrectos"
    filas = activos(conn)
    buenos = [u for u in map(_usuario, filas) if config.clave_coincide(clave, u.clave)]
    if len(buenos) == 1:
        return buenos[0], None
    if len(filas) > 1:
        return None, "Escribe tu usuario y tu contraseña"
    return None, "Contraseña incorrecta"


def apuntar_acceso(conn: sqlite3.Connection, uid: int, ahora: datetime) -> None:
    with conn:
        conn.execute("UPDATE usuarios SET ultimo_acceso = ? WHERE id = ?", (iso(ahora), uid))


def _validar(nombre: str, rol: str, clave: str | None) -> str:
    nombre = " ".join((nombre or "").split())
    if not nombre or len(nombre) > MAX_NOMBRE:
        raise ErrorUsuario(f"Escribe un nombre de usuario (máximo {MAX_NOMBRE} caracteres).")
    if rol not in ROLES:
        raise ErrorUsuario("Elige un rol: Dueño, Soporte o Equipo.")
    if clave is not None and len(clave) < MIN_CLAVE:
        raise ErrorUsuario(f"La contraseña tiene que tener al menos {MIN_CLAVE} caracteres.")
    return nombre


def crear(conn: sqlite3.Connection, nombre: str, rol: str, clave: str, ahora: datetime) -> Usuario:
    nombre = _validar(nombre, rol, clave)
    viejo = conn.execute("SELECT id, activo FROM usuarios WHERE nombre = ?", (nombre,)).fetchone()
    if viejo and viejo["activo"]:
        raise ErrorUsuario(f"Ya hay un usuario «{nombre}». Elige otro nombre.")
    with conn:
        if viejo:  # se dio de baja antes: vuelve con la contraseña y el rol nuevos
            conn.execute("UPDATE usuarios SET rol = ?, clave = ?, activo = 1 WHERE id = ?",
                         (rol, config.resumen_clave(clave), viejo["id"]))
            uid = viejo["id"]
        else:
            uid = conn.execute("INSERT INTO usuarios (nombre, rol, clave, creado_en) VALUES (?, ?, ?, ?)",
                               (nombre, rol, config.resumen_clave(clave), iso(ahora))).lastrowid
    return por_id(conn, uid)


def _quedan_duenos(conn: sqlite3.Connection, sin: int) -> int:
    return conn.execute("SELECT COUNT(*) FROM usuarios WHERE activo = 1 AND rol = 'dueno' AND id != ?",
                        (sin,)).fetchone()[0]


def cambiar(conn: sqlite3.Connection, uid: int, rol: str | None = None, clave: str | None = None) -> None:
    u = por_id(conn, uid)
    if not u:
        raise ErrorUsuario("Ese usuario ya no existe.")
    rol = rol or u.rol
    _validar(u.nombre, rol, clave)
    if u.rol == "dueno" and rol != "dueno" and not _quedan_duenos(conn, uid):
        raise ErrorUsuario("Tiene que quedar al menos un usuario Dueño.")
    with conn:
        conn.execute("UPDATE usuarios SET rol = ? WHERE id = ?", (rol, uid))
        if clave:
            conn.execute("UPDATE usuarios SET clave = ? WHERE id = ?", (config.resumen_clave(clave), uid))


def dar_de_baja(conn: sqlite3.Connection, uid: int, quien: int) -> None:
    u = por_id(conn, uid)
    if not u:
        raise ErrorUsuario("Ese usuario ya no existe.")
    if uid == quien:
        raise ErrorUsuario("No puedes darte de baja a ti mismo.")
    if u.rol == "dueno" and not _quedan_duenos(conn, uid):
        raise ErrorUsuario("Tiene que quedar al menos un usuario Dueño.")
    with conn:
        conn.execute("UPDATE usuarios SET activo = 0 WHERE id = ?", (uid,))
