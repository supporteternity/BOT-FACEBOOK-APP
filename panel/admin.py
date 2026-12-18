"""Datos de la página «Administración» del panel (copiado del bot de TikTok). Solo para Dueño y Soporte.

Pestañas:
- linea:   todo junto por fecha: lo que hizo cada usuario en el panel (`auditoria`) y lo que hizo o le pasó al bot
           (`eventos`), con su nivel (info, aviso, error, crítico).
- errores: errores y fallos agrupados (los de `eventos` y los de los logs del bot), con cuántas veces, la primera y
           la última, y el final de los archivos de errores del sistema.
- meta:    avisos de Meta: todos los eventos meta_* (permisos, token, límite, caída), lo de Conexión y reanudar.
- salud:   estado del bot, latido, cola, versión, sistema, disco y tamaños.
- accesos: usuarios, entradas al panel, contraseñas incorrectas e intentos sin permiso.
- perfil:  «Avisos de Facebook (perfil)»: los eventos del perfil personal (`plataforma = 'facebook_perfil'`) con la
           captura borrosa que sube la computadora. Va por su propia ruta (`/admin/perfil/avisos`).
"""

from __future__ import annotations

import json
import platform
import re
import shutil
import sqlite3
import sys
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

import bot
from bot import config, db
from bot.ritmo import _fecha, iso

PESTANAS = {"linea": "Línea de tiempo", "errores": "Errores y fallos", "meta": "Avisos de Meta",
            "salud": "Salud", "accesos": "Usuarios y accesos"}
NIVELES = {"info": "Info", "aviso": "Aviso", "error": "Error", "critico": "Crítico"}
TONO_NIVEL = {"info": "gris", "aviso": "ambar", "error": "rojo", "critico": "rojo"}
LIMITE = 500
LEER_LOG_BYTES = 2 * 1024 * 1024  # de cada log se lee solo el final (los logs rotan a 10 MB)
LINEAS_ERRORES = 60

# Qué es cada evento del bot y lo grave que es.
EVENTOS: dict[str, tuple[str, str]] = {
    "meta_permisos": ("Meta: falta permiso para mandar mensajes", "critico"),
    "meta_token": ("Meta: el token de la Página no vale", "critico"),
    "alerta_pendiente": ("Alerta urgente sin enviar (se reintenta)", "critico"),
    "error": ("Error del bot", "error"),
    "alerta_fallida": ("No salió un correo de aviso", "error"),
    "meta_limite": ("Meta: límite de envíos, el bot espera", "aviso"),
    "meta_caida": ("Meta no responde: el bot espera 30 min", "aviso"),
    # Cristian, 18 dic: freno y parada de los mensajes privados, y reels que no se leen (P11)
    "dm_frenado": ("Facebook frenó los mensajes privados 24 h", "aviso"),
    "dm_parado": ("Mensajes privados parados tras 3 fallos", "error"),
    "dm_reanudado": ("Mensajes privados reanudados", "info"),
    "reel_sin_leer": ("Reel sin leer: falla la lectura directa", "aviso"),
    "token_error": ("Conexión: el token de la Página no funciona", "aviso"),
    "webhook_error": ("Conexión: no se pudo suscribir la Página", "aviso"),
    "token_ok": ("Conexión: token comprobado, correcto", "info"),
    "webhook_suscrito": ("Conexión: Página suscrita al webhook", "info"),
    "conexion_guardada": ("Conexión: datos de la Página guardados", "info"),
    "falta_texto": ("Falta un texto", "aviso"),
    "antiguo": ("Perfil: mensaje a un comentario o chat antiguo", "info"),  # CONTRATOS §38
    "mensaje_ofensivo": ("Mensaje con palabras ofensivas (sin respuesta)", "info"),
    "pasado_a_persona": ("Pasado a una persona del equipo", "aviso"),
    "reanudar": ("Reanudado", "info"),
    "reintentar": ("Reintento pedido desde el panel", "info"),
    "sin_secretos": ("Faltan los datos de la Página (Conexión)", "aviso"),  # uno al día (auditoría 7 dic)
    "sin_correo": ("Sin correo de alertas: el bot no escribe a nadie", "aviso"),  # CONTRATOS §13
    "confirmar_fuera_de_plazo": ("Lead sin confirmar: pasaron las 24 h de Messenger", "aviso"),
    "pausa": ("En pausa", "info"),
    "simulado": ("Modo de prueba: lo habría hecho", "info"),
    "arranque": ("El bot arrancó", "info"),
    "apagado": ("Apagado", "info"),
    "encendido": ("Encendido", "info"),
    "modo_prueba": ("Modo de prueba", "info"),
    "correo_guardado": ("Correo de alertas guardado", "info"),
    "alerta_email": ("Correo de aviso enviado", "info"),
    "resumen": ("Resumen diario enviado", "info"),
    "lead": ("Lead nuevo", "info"),
    "hablado": ("El equipo ya habló con un lead", "info"),
    # Perfil personal (DISENO-PERFIL.md §2.6 y §6.3).
    "perfil_sesion": ("Perfil: Facebook cerró la sesión", "critico"),
    "perfil_sesion_ok": ("Perfil: la sesión de Facebook volvió", "info"),
    "perfil_revision": ("Perfil: parado, necesita a una persona", "critico"),
    "perfil_frenado": ("Perfil: Facebook pidió ir más despacio", "aviso"),
    "perfil_caida": ("Perfil: Facebook no responde, el perfil espera", "aviso"),
    "perfil_autoprueba": ("Perfil: Facebook cambió algo (prueba diaria)", "aviso"),
    "perfil_captura": ("Perfil: captura de un aviso (borrosa)", "info"),
    "perfil_sin_id": ("Perfil: comentarios sin número (no se guardan)", "aviso"),
    "perfil_alta_aviso": ("Perfil: publicación nueva dada de alta por un aviso de Facebook", "info"),  # §42
    "lote_ajeno": ("Perfil: comentarios de otra publicación descartados", "aviso"),  # §44
    "comentario_no_esta": ("Perfil: el comentario no está en su publicación: sin mensaje privado", "aviso"),  # §44.5 b
    "perfil_arranque": ("Perfil: el proceso del perfil arrancó", "info"),
    "perfil_codigo": ("Perfil: código de vinculación pedido", "info"),
    "perfil_vinculado": ("Perfil: computadora vinculada", "info"),
    "perfil_desvinculado": ("Perfil: computadora desvinculada", "aviso"),
    "perfil_trabajo": ("Perfil: encargo a la computadora desde el panel", "info"),
}
# «Avisos de Meta»: todos los eventos meta_* (los que el núcleo apunte, también los nuevos), lo de Conexión y «Reanudar».
META = ("reanudar", "token_ok", "token_error", "webhook_suscrito", "webhook_error", "conexion_guardada")
ERRORES = tuple(t for t, (_, n) in EVENTOS.items() if n in ("error", "critico"))
# Acciones del panel que son un aviso (alguien que no debía, o una contraseña mal).
_PANEL_AVISO = re.compile(r"^(Sin permiso|Contraseña incorrecta)")


def nombre_evento(tipo: str) -> str:
    if tipo not in EVENTOS and tipo.startswith("meta_"):
        return "Meta: " + tipo[5:].replace("_", " ")
    return EVENTOS.get(tipo, (tipo.replace("_", " ").capitalize(), "info"))[0]


def nivel_evento(tipo: str) -> str:
    if tipo not in EVENTOS and tipo.startswith("meta_"):
        return "aviso"  # un aviso de Meta que este panel aún no conoce: mejor a la vista
    return EVENTOS.get(tipo, ("", "info"))[1]


def _datos_legibles(datos: str | None) -> str:
    """El formulario guardado, como «campo: valor · campo: valor» (sin el código de respuesta si fue bien)."""
    if not datos:
        return ""
    try:
        d = json.loads(datos)
    except ValueError:
        return datos
    resultado = d.pop("resultado", None)
    partes = [f"{k}: {', '.join(v) if isinstance(v, list) else v}" for k, v in d.items() if v not in ("", None)]
    if resultado and not resultado.startswith(("2", "3")):
        partes.append(f"resultado: error {resultado}")
    return " · ".join(partes)


def _cambios_legibles(cambios: str | None) -> list[tuple[str, str, str]]:
    if not cambios:
        return []
    try:
        d = json.loads(cambios)
    except ValueError:
        return []
    return [(k.replace("ajuste:", "Ajuste ").replace("texto:", "Texto "), a if a is not None else "—",
             b if b is not None else "(borrado)") for k, (a, b) in d.items()]


def linea(conn: sqlite3.Connection, ahora: datetime, origen: str = "", nivel: str = "", quien: str = "",
          buscar: str = "", dias: int = 7) -> list[dict]:
    """Lo último primero (máximo LIMITE). origen: '' | panel | bot."""
    desde = iso(ahora - timedelta(days=max(1, dias)))
    filas: list[dict] = []
    if origen in ("", "panel"):
        for a in conn.execute("SELECT * FROM auditoria WHERE creado_en >= ? ORDER BY id DESC LIMIT ?", (desde, LIMITE)):
            filas.append({"cuando": a["creado_en"], "origen": "panel", "quien": a["usuario"],
                          "rol": a["rol"] or "", "que": a["accion"], "detalle": _datos_legibles(a["datos"]),
                          "cambios": _cambios_legibles(a["cambios"]), "captura": None, "ip": a["ip"] or "",
                          "nivel": "aviso" if _PANEL_AVISO.match(a["accion"]) else "info"})
    if origen in ("", "bot") and not quien:
        for e in conn.execute("SELECT * FROM eventos WHERE creado_en >= ? ORDER BY id DESC LIMIT ?", (desde, LIMITE)):
            filas.append({"cuando": e["creado_en"], "origen": "bot", "quien": "bot", "rol": "",
                          "que": nombre_evento(e["tipo"]), "tipo": e["tipo"], "detalle": e["detalle"] or "",
                          "cambios": [], "captura": e["captura"], "ip": "", "nivel": nivel_evento(e["tipo"])})
    if quien:
        filas = [f for f in filas if f["quien"].lower() == quien.lower()]
    if nivel:
        orden = list(NIVELES)
        filas = [f for f in filas if orden.index(f["nivel"]) >= orden.index(nivel)] if nivel in orden else filas
    if buscar:
        b = buscar.lower()
        filas = [f for f in filas if b in f"{f['quien']} {f['que']} {f['detalle']}".lower()]
    filas.sort(key=lambda f: f["cuando"], reverse=True)
    return filas[:LIMITE]


def _normalizar(mensaje: str) -> str:
    """Para agrupar: el mismo fallo con otro número, otra persona u otra hora cuenta como el mismo."""
    m = re.sub(r"@[\w.]+", "@…", mensaje)
    m = re.sub(r"\d{4}-\d{2}-\d{2}T[\d:+.-]+", "‹fecha›", m)
    m = re.sub(r"\d+", "#", m)
    return m[:200]


def _final(ruta: Path, bytes_: int = LEER_LOG_BYTES) -> str:
    try:
        with ruta.open("rb") as f:
            f.seek(0, 2)
            tam = f.tell()
            f.seek(max(0, tam - bytes_))
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def carpeta_logs() -> Path:
    return config.carpeta_datos() / "logs"


def errores_de_logs(carpeta: Path, ahora: datetime, dias: int = 7) -> list[dict]:
    """Avisos y errores de bot.log (proceso «trabajar») y web.log (panel y webhook), con sus copias rotadas, agrupados."""
    desde = ahora - timedelta(days=dias)
    grupos: dict[tuple[str, str], dict] = {}
    for ruta in sorted([*carpeta.glob("bot.log*"), *carpeta.glob("web.log*")]):
        for linea_ in _final(ruta).splitlines():
            try:
                d = json.loads(linea_)
            except ValueError:
                continue
            if d.get("nivel") not in ("WARNING", "ERROR", "CRITICAL"):
                continue
            try:
                momento = _fecha(d["momento"])
            except (KeyError, ValueError):
                continue
            if momento < desde:
                continue
            clave = (d.get("origen", ""), _normalizar(str(d.get("mensaje", ""))))
            g = grupos.setdefault(clave, {"origen": clave[0], "mensaje": str(d.get("mensaje", ""))[:300],
                                          "nivel": d["nivel"], "veces": 0, "primera": d["momento"],
                                          "ultima": d["momento"], "error": None})
            g["veces"] += 1
            g["primera"], g["ultima"] = min(g["primera"], d["momento"]), max(g["ultima"], d["momento"])
            if d["momento"] >= g["ultima"]:
                g["mensaje"] = str(d.get("mensaje", ""))[:300]
                g["error"] = (d.get("error") or "")[-1500:] or g["error"]
    return sorted(grupos.values(), key=lambda g: g["ultima"], reverse=True)


def errores_de_eventos(conn: sqlite3.Connection, ahora: datetime, dias: int = 7) -> list[dict]:
    marcas = ",".join("?" * len(ERRORES))
    grupos: dict[tuple[str, str], dict] = {}
    for e in conn.execute(f"SELECT * FROM eventos WHERE tipo IN ({marcas}) AND creado_en >= ? ORDER BY id",
                          (*ERRORES, iso(ahora - timedelta(days=dias)))):
        clave = (e["tipo"], _normalizar(e["detalle"] or ""))
        g = grupos.setdefault(clave, {"tipo": e["tipo"], "que": nombre_evento(e["tipo"]),
                                      "nivel": nivel_evento(e["tipo"]), "veces": 0, "primera": e["creado_en"]})
        g.update(veces=g["veces"] + 1, ultima=e["creado_en"], detalle=e["detalle"] or "",
                 captura=e["captura"] or g.get("captura"))
    return sorted(grupos.values(), key=lambda g: g["ultima"], reverse=True)


def finales_de_errores(carpeta: Path) -> list[dict]:
    """El final de cada «<servicio>.errores.log» (lo que Python escribe cuando algo revienta)."""
    salida = []
    for ruta in sorted(carpeta.glob("*.errores.log")):
        texto = _final(ruta, 64 * 1024).strip()
        if texto:
            salida.append({"archivo": ruta.name, "texto": "\n".join(texto.splitlines()[-LINEAS_ERRORES:])})
    return salida


def avisos_meta(conn: sqlite3.Connection, ahora: datetime, dias: int = 30) -> list[dict]:
    marcas = ",".join("?" * len(META))
    return [{"cuando": e["creado_en"], "tipo": e["tipo"], "que": nombre_evento(e["tipo"]),
             "nivel": nivel_evento(e["tipo"]), "detalle": e["detalle"] or ""}
            for e in conn.execute(f"SELECT * FROM eventos WHERE (tipo LIKE 'meta\\_%' ESCAPE '\\' OR tipo IN ({marcas})) "
                                  f"AND creado_en >= ? ORDER BY id DESC LIMIT ?",
                                  (*META, iso(ahora - timedelta(days=dias)), LIMITE))]


def avisos_perfil(conn: sqlite3.Connection, ahora: datetime, dias: int = 30) -> list[dict]:
    """«Avisos de Facebook (perfil)»: los eventos del perfil, lo último primero. `captura` solo dice si hay una
    (la imagen se pide por el id del evento: el panel nunca recibe una ruta)."""
    return [{"id": e["id"], "cuando": e["creado_en"], "tipo": e["tipo"], "que": nombre_evento(e["tipo"]),
             "nivel": nivel_evento(e["tipo"]), "detalle": _detalle_perfil(e["tipo"], e["detalle"]),
             "captura": bool(e["captura"])}
            for e in conn.execute("SELECT id, tipo, detalle, captura, creado_en FROM eventos "
                                  "WHERE plataforma = 'facebook_perfil' AND creado_en >= ? ORDER BY id DESC LIMIT ?",
                                  (iso(ahora - timedelta(days=dias)), LIMITE))]


def _detalle_perfil(tipo: str, detalle: str | None) -> str:
    """`alerta_pendiente` guarda el correo en JSON: se enseña su asunto."""
    if tipo == "alerta_pendiente" and detalle:
        try:
            d = json.loads(detalle)
        except ValueError:
            return detalle
        if isinstance(d, dict) and d.get("asunto"):
            return str(d["asunto"])
    return detalle or ""


def ruta_captura_perfil(conn: sqlite3.Connection, evento_id: int) -> Path | None:
    """La captura borrosa de un evento del perfil, solo si está dentro de `<datos>/capturas/perfil/` (la ruta de la
    base no se cree a ciegas: nada de rutas fuera de esa carpeta)."""
    fila = conn.execute("SELECT captura FROM eventos WHERE id = ? AND plataforma = 'facebook_perfil'",
                        (evento_id,)).fetchone()
    if not fila or not fila[0]:
        return None
    carpeta = (config.carpeta_datos() / "capturas" / "perfil").resolve()
    try:
        ruta = Path(fila[0]).resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if ruta.parent != carpeta or ruta.suffix.lower() != ".png" or not ruta.is_file():
        return None
    return ruta


def _tam(ruta: Path) -> int:
    try:
        if ruta.is_dir():
            return sum(f.stat().st_size for f in ruta.rglob("*") if f.is_file())
        return ruta.stat().st_size
    except OSError:
        return 0


def tam_legible(n: int) -> str:
    for unidad in ("B", "KB", "MB", "GB"):
        if n < 1024 or unidad == "GB":
            return f"{n:.0f} {unidad}" if unidad == "B" else f"{n:.1f} {unidad}".replace(".", ",")
        n /= 1024
    return str(n)


def salud(conn: sqlite3.Connection, ahora: datetime) -> dict:
    estado = dict(conn.execute("SELECT * FROM estado_bot WHERE id = 1").fetchone() or {})
    datos = config.carpeta_datos()
    try:
        disco = shutil.disk_usage(datos)
        libre = f"{tam_legible(disco.free)} libres de {tam_legible(disco.total)}"
        poco_disco = disco.free < 2 * 1024 ** 3
    except OSError:
        libre, poco_disco = "—", False
    latido = estado.get("ultimo_latido")
    segundos = (ahora - _fecha(latido)).total_seconds() if latido else None
    dia = iso(ahora - timedelta(hours=24))
    return {
        "modo": estado.get("modo", "—"), "mensaje": estado.get("mensaje") or "",
        "frenado_hasta": estado.get("frenado_hasta"), "nivel_ritmo": estado.get("nivel_ritmo"),
        "latido": latido, "sin_latido": segundos is None or segundos > 10 * 60,
        "latido_hace": "—" if segundos is None else (f"{int(segundos)} s" if segundos < 120 else f"{int(segundos // 60)} min"),
        "cola": conn.execute("SELECT COUNT(*) FROM comentarios WHERE estado IN ('pendiente', 'reintentar') AND plataforma = 'facebook'").fetchone()[0],
        "acciones_24h": conn.execute("SELECT COUNT(*) FROM acciones WHERE hecho_en >= ? AND plataforma = 'facebook'", (dia,)).fetchone()[0],
        "dm_24h": conn.execute("SELECT COUNT(*) FROM acciones WHERE tipo = 'dm' AND resultado = 'ok' AND hecho_en >= ? "
                               "AND plataforma = 'facebook'",
                               (dia,)).fetchone()[0],
        "errores_24h": conn.execute(f"SELECT COUNT(*) FROM eventos WHERE tipo IN ({','.join('?' * len(ERRORES))}) "
                                    f"AND creado_en >= ? AND plataforma = 'facebook'", (*ERRORES, dia)).fetchone()[0],
        "version": bot.__version__, "esquema": db.VERSION_ESQUEMA,
        "sistema": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "python": sys.version.split()[0], "carpeta_datos": str(datos), "disco": libre, "poco_disco": poco_disco,
        "tam_db": tam_legible(_tam(db.ruta_db())), "tam_logs": tam_legible(_tam(datos / "logs")),
        "hora": ahora.astimezone(UTC).isoformat(timespec="seconds"),
        "perfil": _salud_perfil(conn, ahora),
    }


def _salud_perfil(conn: sqlite3.Connection, ahora: datetime) -> dict | None:
    """El perfil personal (fila 2 de `estado_bot`). None si la base aún no la tiene."""
    fila = conn.execute("SELECT * FROM estado_bot WHERE id = 2").fetchone()
    if fila is None:
        return None
    from bot.perfil import computadora

    e = dict(fila)
    latido = e.get("ultimo_latido")
    segundos = (ahora - _fecha(latido)).total_seconds() if latido else None
    if config.leer(conn, "perfil_apagado"):  # revisión P5, D3: apagar no escribe en la fila 2
        e["modo"], e["mensaje"] = "apagado", "Apagado desde el panel"
    return {"modo": e.get("modo", "—"), "mensaje": e.get("mensaje") or "", "frenado_hasta": e.get("frenado_hasta"),
            "latido": latido,
            "latido_hace": "—" if segundos is None else (f"{int(segundos)} s" if segundos < 120 else f"{int(segundos // 60)} min"),
            "computadora": computadora.etiqueta(conn, ahora),
            "cola": conn.execute("SELECT COUNT(*) FROM comentarios WHERE plataforma = 'facebook_perfil' "
                                 "AND estado IN ('pendiente', 'reintentar')").fetchone()[0]}


def accesos(conn: sqlite3.Connection, ahora: datetime, dias: int = 30) -> dict:
    filas = conn.execute(
        "SELECT * FROM auditoria WHERE creado_en >= ? AND (accion IN ('Entrar al panel', 'Contraseña incorrecta al entrar', "
        "'Salir del panel', 'Crear la contraseña del panel') OR accion LIKE 'Sin permiso%' OR accion LIKE '%usuario%') "
        "ORDER BY id DESC LIMIT ?", (iso(ahora - timedelta(days=dias)), LIMITE)).fetchall()
    fallos = Counter(f["usuario"] for f in filas if f["accion"] == "Contraseña incorrecta al entrar")
    return {"filas": [dict(f, detalle=_datos_legibles(f["datos"]),
                           nivel="aviso" if _PANEL_AVISO.match(f["accion"]) else "info") for f in filas],
            "fallos": fallos.most_common()}


def quienes(conn: sqlite3.Connection) -> list[str]:
    return [f[0] for f in conn.execute("SELECT DISTINCT usuario FROM auditoria ORDER BY usuario")]
