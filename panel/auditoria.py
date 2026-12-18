"""Registro de quién hizo qué en el panel (copiado del bot de TikTok; PLAN-PANEL-ADMIN A2, 29 nov).

Lo apunta el middleware del panel en CADA petición que cambia algo (todo lo que no es GET), y además las
descargas de CSV (llevan teléfonos) y las entradas al panel. Así ningún botón nuevo se queda sin registrar. Lo que
llega de Meta al webhook (/webhook) no es del panel y no se apunta aquí (va a `avisos_meta`).

Por cada una se guarda: quién (usuario y rol), qué (nombre de la acción), sobre qué (id de la ruta), lo que se
envió en el formulario (con las contraseñas enmascaradas), qué cambió en los ajustes y en los textos (antes y
después) y el resultado (código HTTP).
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timedelta
from urllib.parse import parse_qsl

from bot.ritmo import iso

RETENCION = timedelta(days=180)
MAX_VALOR = 300  # caracteres por campo del formulario que se guardan
OCULTO = "•••"
# Campos que nunca se guardan tal cual (contraseñas, claves, la contraseña de aplicación del correo…). Auditoría 29 nov
# (#18): también el webhook de leads, porque su URL suele llevar un token (el de GoHighLevel, p. ej.).
# A4: también el código de alta del servidor de soporte (si el intento falla, el código sigue valiendo).
_SENSIBLE = re.compile(r"contrasena|clave|password|secret|token|repetida|nueva|webhook|codigo", re.IGNORECASE)
# Ajustes que tampoco se enseñan en «antes / después».
_CONFIG_SENSIBLE = re.compile(r"clave|contrasena|token|secret|webhook", re.IGNORECASE)

# (ruta, nombre de la acción). La primera que encaja manda; {n} es el id que va en la ruta.
ACCIONES: list[tuple[re.Pattern, str]] = [(re.compile(p), n) for p, n in (
    (r"^/entrar/crear$", "Crear la contraseña del panel"),
    (r"^/salir$", "Salir del panel"),
    (r"^/pausar$", "Pausar el bot"),
    (r"^/reanudar$", "Reanudar el bot"),
    (r"^/aviso-visto$", "Cerrar el aviso de mensajes privados"),
    (r"^/apagar$", "Apagar el bot"),
    (r"^/encender$", "Encender el bot"),
    (r"^/textos/nuevo$", "Añadir un texto"),
    (r"^/textos/(\d+)$", "Editar un texto"),
    (r"^/ajustes$", "Guardar Ajustes"),
    (r"^/ajustes/perfil$", "Guardar Ajustes del perfil"),
    (r"^/tope$", "Cambiar el máximo de mensajes al día"),
    (r"^/ver$", "Cambiar de canal en el panel (Página o Perfil)"),
    (r"^/correo$", "Guardar el correo de alertas"),
    (r"^/correo/probar$", "Enviar correo de prueba"),
    (r"^/registro\.csv$", "Descargar el Registro (CSV)"),
    (r"^/registro/(.+)/reintentar$", "Reintentar un comentario fallido"),
    (r"^/conexion$", "Guardar la conexión con la Página"),
    (r"^/conexion/comprobar$", "Comprobar el token de la Página"),
    (r"^/conexion/suscribir$", "Suscribir la Página al webhook"),
    (r"^/conexion/token-usuario$", "Buscar las Páginas con un token de usuario"),
    (r"^/conexion/facebook/usar$", "Conectar una Página con «Conectar con Facebook»"),
    (r"^/publicaciones/(.+)/activa$", "Activar o desactivar una publicación"),
    (r"^/leads/persona/(.+)/devolver$", "Lead: que la atienda el bot"),
    (r"^/leads/persona/(.+)/atendida$", "Lead: ya le contesté"),
    (r"^/leads/(\d+)/hablado$", "Lead: ya hablé con la persona"),
    (r"^/leads\.csv$", "Descargar los Leads (CSV)"),
    (r"^/usuarios/nuevo$", "Crear un usuario"),
    (r"^/usuarios/cerrar-sesiones$", "Cerrar todas las sesiones del panel"),
    (r"^/usuarios/(\d+)/baja$", "Dar de baja a un usuario"),
    (r"^/usuarios/(\d+)$", "Cambiar un usuario"),
    (r"^/admin/central/conectar$", "Conectar con el servidor de soporte"),
    (r"^/admin/central/desconectar$", "Desconectar del servidor de soporte"),
    (r"^/admin/central/interruptor$", "Encender o apagar el aviso a soporte"),
    (r"^/admin/perfil/vincular$", "Pedir un código para vincular la computadora del perfil"),
    (r"^/admin/perfil/desvincular$", "Desvincular la computadora del perfil"),
    (r"^/admin/perfil/abrir-sesion$", "Abrir la ventana de inicio de sesión en la computadora del perfil"),
    (r"^/admin/perfil/ya-entre$", "Cerrar la ventana de inicio de sesión de la computadora del perfil"),
    (r"^/admin/perfil/actualizacion$", "Subir la versión nueva de la computadora del perfil"),
    (r"^/admin/perfil/actualizar$", "Actualizar la computadora del perfil"),
    (r"^/api/perfil/", "API de la computadora del perfil (no se apunta)"),
    (r"^/admin/.+\.csv$", "Descargar el registro de Administración (CSV)"),
)]
# GET que también se apuntan: descargas con datos de personas.
GET_AUDITADOS = re.compile(r"^/(registro|leads)\.csv$|^/admin/.+\.csv$")


def accion(ruta: str) -> tuple[str, str | None]:
    """(nombre de la acción, objeto) de una ruta del panel."""
    for patron, nombre in ACCIONES:
        m = patron.match(ruta)
        if m:
            return nombre, (m.group(1) if m.groups() else None)
    return ruta, None


def datos_formulario(cuerpo: bytes, tipo: str = "") -> dict[str, str | list[str]]:
    """Lo que se envió, con las contraseñas enmascaradas y los textos largos recortados. Auditoría 29 nov #12: también
    `multipart/form-data` (antes se guardaba el cuerpo entero, sin enmascarar). Con otro formato (JSON…) no se guarda
    el contenido, solo el formato."""
    tipo = (tipo or "").lower()
    if tipo.startswith("multipart/"):
        pares = _pares_multipart(cuerpo, tipo)
    elif not cuerpo or not tipo or tipo.startswith("application/x-www-form-urlencoded"):
        try:
            pares = parse_qsl(cuerpo.decode("utf-8", "replace"), keep_blank_values=True)
        except ValueError:
            return {}
    else:
        return {"formato": tipo.split(";")[0][:100] + " (no se guarda el contenido)"}
    datos: dict[str, str | list[str]] = {}
    for clave, valor in pares:
        valor = OCULTO if _SENSIBLE.search(clave) and valor else valor[:MAX_VALOR]
        if clave in datos:
            previo = datos[clave]
            datos[clave] = (previo if isinstance(previo, list) else [previo]) + [valor]
        else:
            datos[clave] = valor
    return datos


def _pares_multipart(cuerpo: bytes, tipo: str) -> list[tuple[str, str]]:
    from email.parser import BytesParser
    from email.policy import HTTP

    try:
        mensaje = BytesParser(policy=HTTP).parsebytes(b"Content-Type: " + tipo.encode("latin-1", "replace")
                                                      + b"\r\n\r\n" + cuerpo)
        pares = []
        for parte in mensaje.iter_parts():
            nombre = parte.get_param("name", header="content-disposition")
            if not nombre:
                continue
            if parte.get_filename():
                pares.append((str(nombre), "[archivo]"))
            else:
                pares.append((str(nombre), (parte.get_payload(decode=True) or b"").decode("utf-8", "replace")))
        return pares
    except Exception:  # noqa: BLE001 — mal formado: mejor no guardar nada que guardarlo en claro
        return [("formato", "multipart (no se pudo leer)")]


def instantanea(conn: sqlite3.Connection) -> dict[str, str]:
    """Ajustes y textos ahora (para ver después qué cambió). Son tablas pequeñas: unos cientos de filas."""
    foto = {f"ajuste:{c}": v for c, v in conn.execute("SELECT clave, valor FROM config")
            if not _CONFIG_SENSIBLE.search(c)}
    for t in conn.execute("SELECT id, tipo, contenido, activo FROM textos"):
        foto[f"texto:{t['id']}:{t['tipo']}"] = ("" if t["activo"] else "[desactivado] ") + t["contenido"]
    return foto


def diferencias(antes: dict[str, str], despues: dict[str, str]) -> dict[str, list]:
    cambios = {}
    for clave in sorted(set(antes) | set(despues)):
        a, d = antes.get(clave), despues.get(clave)
        if a != d:
            cambios[clave] = [None if a is None else a[:MAX_VALOR], None if d is None else d[:MAX_VALOR]]
    return cambios


def registrar(conn: sqlite3.Connection, ahora: datetime, *, usuario: str, usuario_id: int | None = None,
              rol: str | None = None, accion_: str, ruta: str | None = None, objeto: str | None = None,
              datos: dict | None = None, cambios: dict | None = None, ip: str | None = None) -> None:
    with conn:
        conn.execute(
            "INSERT INTO auditoria (usuario_id, usuario, rol, accion, ruta, objeto, datos, cambios, ip, creado_en) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (usuario_id, usuario, rol, accion_, ruta, objeto,
             json.dumps(datos, ensure_ascii=False) if datos else None,
             json.dumps(cambios, ensure_ascii=False) if cambios else None, ip, iso(ahora)))


def limpiar(conn: sqlite3.Connection, ahora: datetime) -> int:
    """Borra lo que tiene más de RETENCION (180 días)."""
    with conn:
        return conn.execute("DELETE FROM auditoria WHERE creado_en < ?", (iso(ahora - RETENCION),)).rowcount
