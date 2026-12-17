"""Canal falso del perfil para los tests (fase P1): un adaptador en memoria con la interfaz de `PerfilRemoto`
(DISENO-PERFIL.md §2.2). No abre navegador ni sale a internet.

`poner(metodo, r1, r2, …)`: resultados en orden (el último se repite). Un resultado es un valor o una excepción
(instancia), que se lanza. Por defecto todo sale bien y `dm_ya_enviado` / `pagina_ya_respondio` dicen False.
"""

from __future__ import annotations

CUENTA = "100200300"
PAGE_ID = f"perfil:{CUENTA}"


class CanalFalso:
    METODOS = ("enviar_dm_comentario", "enviar_mensaje", "responder_comentario", "me_gusta", "pagina_ya_respondio",
               "nombre_de", "comentario_existe", "comprobar_token", "dm_ya_enviado", "comentario_en_publicacion")

    def __init__(self, page_id: str = PAGE_ID):
        self.page_id = page_id
        self.llamadas: list[tuple[str, tuple]] = []
        self.respuestas: dict[str, list] = {}
        self.enviados: list[tuple[str, str]] = []  # (comment_id o persona, texto) de lo que salió de verdad
        self.publicados: list[tuple[str, str]] = []

    def poner(self, metodo: str, *resultados) -> CanalFalso:
        assert metodo in self.METODOS, metodo
        self.respuestas[metodo] = list(resultados)
        return self

    def de(self, metodo: str) -> list[tuple]:
        return [args for m, args in self.llamadas if m == metodo]

    def _resultado(self, metodo: str, args: tuple, defecto):
        self.llamadas.append((metodo, args))
        cola = self.respuestas.get(metodo)
        if not cola:
            return defecto
        r = cola.pop(0) if len(cola) > 1 else cola[0]
        if isinstance(r, BaseException):
            raise r
        return r

    # ------------------------------------------------------------ la interfaz de Graph / PerfilRemoto

    def enviar_dm_comentario(self, comment_id: str, texto: str) -> dict:
        # Sin `recipient_id` por defecto (el falso no sabe de quién es el comentario): procesar usa el user_id de la
        # fila, que en el perfil ya es «perfil:<número>».
        r = self._resultado("enviar_dm_comentario", (comment_id, texto), {"message_id": f"firma-{comment_id}"})
        self.enviados.append((comment_id, texto))
        return r

    def enviar_mensaje(self, persona: str, texto: str) -> dict:
        r = self._resultado("enviar_mensaje", (persona, texto), {"recipient_id": persona, "message_id": "firma-chat"})
        self.enviados.append((persona, texto))
        return r

    def responder_comentario(self, comment_id: str, texto: str, nombre: str = "") -> dict:
        r = self._resultado("responder_comentario", (comment_id, texto), {"id": f"resp-{comment_id}"})
        self.publicados.append((comment_id, texto))
        return r

    def me_gusta(self, comment_id: str) -> None:
        self._resultado("me_gusta", (comment_id,), None)

    def pagina_ya_respondio(self, comment_id: str) -> bool:
        return self._resultado("pagina_ya_respondio", (comment_id,), False)

    def nombre_de(self, persona: str) -> str | None:
        return self._resultado("nombre_de", (persona,), None)

    def comentario_existe(self, comment_id: str) -> bool:
        return self._resultado("comentario_existe", (comment_id,), True)

    def comentario_en_publicacion(self, comment_id: str) -> bool:  # CONTRATOS §44.5 b: por defecto, está
        return self._resultado("comentario_en_publicacion", (comment_id,), True)

    def comprobar_token(self) -> dict:
        return self._resultado("comprobar_token", (), {"id": CUENTA})

    def dm_ya_enviado(self, comment_id: str) -> bool | None:
        return self._resultado("dm_ya_enviado", (comment_id,), False)


# ---------------------------------------------------------------- datos del perfil para los tests

POST_PERFIL = "perfil:500"
PLATAFORMA = "facebook_perfil"


def meter_perfil(conn, numero: int, persona: str = "777", nombre: str = "Ana López", post: str = POST_PERFIL,
                 recibido_en: str = "2026-11-24T17:50:00+00:00", estado: str = "pendiente", motivo: str | None = None,
                 es_respuesta: int = 0, activa: int = 1) -> str:
    """Un comentario del perfil (ids con el prefijo `perfil:`, plataforma `facebook_perfil`). Devuelve su id."""
    cid = f"{post}_{numero}"
    with conn:
        conn.execute("INSERT OR IGNORE INTO publicaciones (id, primera_vez, activa, plataforma) VALUES (?, ?, ?, ?)",
                     (post, recibido_en, activa, PLATAFORMA))
        conn.execute(
            "INSERT INTO comentarios (id, post_id, user_id, nombre, texto, plataforma, comentado_en, recibido_en, "
            "estado, motivo, es_respuesta, actualizado_en) VALUES (?, ?, ?, ?, 'info', ?, ?, ?, ?, ?, ?, ?)",
            (cid, post, f"perfil:{persona}", nombre, PLATAFORMA, recibido_en, recibido_en, estado, motivo,
             es_respuesta, recibido_en))
    return cid


def perfil_activo(conn) -> None:
    with conn:
        conn.execute("UPDATE estado_bot SET modo = 'activo', mensaje = 'Activo' WHERE id = 2")
