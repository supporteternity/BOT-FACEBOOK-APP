"""Canales del bot (DISENO-PERFIL.md §2.2; CONTRATOS.md §8): la Página (Graph API) y el perfil personal (navegador,
fase P2 en adelante).

Un `Canal` dice sobre qué filas trabaja el núcleo (`plataforma`), qué fila de `estado_bot` es la suya, con qué
prefijo lee sus ajustes y cómo se llaman sus eventos. Con `PAGINA` (el valor por defecto en todo el núcleo), la
Página hace exactamente lo mismo que antes.

Errores propios del perfil (los lanza su adaptador; `procesar` los entiende sin cambiar sus `isinstance`):
- `ParadaCanal` (subclase de `ErrorRed`): checkpoint, captcha, «vas demasiado rápido», sesión cerrada, ventana
  desconocida. Se apunta como un error de red (`quiza_enviado = not sin_enviar`) y se vuelve a lanzar: corta el lote.
- `ErrorPerfil` (subclase de `GraphError`): el chat está cerrado o el contenido ya no está. Solo dos clases.
"""

from __future__ import annotations

from dataclasses import dataclass

from bot.graph import ErrorRed, GraphError


@dataclass(frozen=True)
class Canal:
    nombre: str  # 'pagina' | 'perfil'
    plataforma: str  # valor de las columnas `plataforma`
    fila_estado: int  # fila de `estado_bot`
    prefijo_config: str  # '' | 'perfil_'
    ev_caida: str  # evento del cortacircuitos
    ev_limite: str  # evento de «la plataforma pidió esperar»
    reintento_dm_seguro: bool  # True: Meta rechaza un 2.º DM al mismo comentario. False: reenviar = DM doble
    desborde_por_freno: bool  # ¿sigue el desborde mientras la plataforma frena los DMs?
    modo_freno: str  # modo de `estado_bot` de «la plataforma pidió esperar»
    # «Que el bot no se frene» (CONTRATOS §12): sin pausa de 30 min por caída, DM con 3 intentos al minuto y
    # reintento solo cada 15 min tras una parada. La Página y, desde el 1 dic, el perfil (§12.5).
    sigue_solo: bool = False


PAGINA = Canal("pagina", "facebook", 1, "", "meta_caida", "meta_limite", True, True, "limite_meta", sigue_solo=True)
# desborde_por_freno = True: respuesta del dueño (1 dic, pregunta 4): con el perfil frenado, el desborde sigue.
PERFIL = Canal("perfil", "facebook_perfil", 2, "perfil_", "perfil_caida", "perfil_frenado", False, True, "frenado",
               sigue_solo=True)
CANALES = (PAGINA, PERFIL)

# Ajustes que cada canal tiene por separado (en el perfil, con el prefijo `perfil_`). Los demás son compartidos.
CLAVES_DE_CANAL = ("tope_diario_dm", "desborde", "tope_diario_desborde", "modo_prueba", "usuarios_prueba",
                   "orden_pausa", "apagado", "cada_dm")
# En el perfil no hay «me gusta» (el agente no tiene ese trabajo) y solo se atienden comentarios de primer nivel.
FIJOS = {"perfil": {"me_gusta": False, "responder_respuestas": False}}


def de_plataforma(plataforma: str) -> Canal:
    for c in CANALES:
        if c.plataforma == plataforma:
            return c
    raise ValueError(f"Plataforma desconocida: {plataforma!r}")


def clave(canal: Canal, nombre: str) -> str:
    """Nombre del ajuste en ese canal: `tope_diario_dm` → `perfil_tope_diario_dm` en el perfil."""
    return canal.prefijo_config + nombre if nombre in CLAVES_DE_CANAL else nombre


def ajustes(cfg: dict, canal: Canal) -> dict:
    """Los ajustes como los ve el canal: las claves de CLAVES_DE_CANAL toman el valor de las suyas."""
    vista = dict(cfg)
    for nombre in CLAVES_DE_CANAL:
        vista[nombre] = cfg[clave(canal, nombre)]
    vista.update(FIJOS.get(canal.nombre, {}))
    return vista


class ParadaCanal(ErrorRed):
    """El perfil tiene que pararse ya (checkpoint, captcha, «vas demasiado rápido», sesión cerrada, ventana
    desconocida). `sin_enviar`: seguro que no se escribió nada en Facebook."""

    clase = "parada"

    def __init__(self, clase: str, sin_enviar: bool, detalle: str = ""):
        super().__init__(f"{clase}: {detalle}" if detalle else clase, quiza_enviado=not sin_enviar)
        self.clase_parada = clase
        self.sin_enviar = sin_enviar

    @property
    def codigo(self) -> str:
        return f"parada/{self.clase_parada}"

    @property
    def detalle(self) -> str:
        return f"parada: {self.mensaje}"


CLASES_ERROR_PERFIL = ("no_respondible", "destinatario_restringido")


# Código de un «cerrado» que salió DESPUÉS de pulsar Intro en el perfil (CONTRATOS §29): a esa persona ya se le
# escribió por esa publicación, así que cuenta como atendida (`dm_texto_id` puesto) y nunca recibe otro DM.
CODIGO_CERRADO_TRAS_PULSAR = "perfil/cerrado_tras_pulsar"


class ErrorPerfil(GraphError):
    """El perfil no pudo hacerlo y se sabe por qué: `destinatario_restringido` (chat cerrado, chat sin confirmar) o
    `no_respondible` (publicación o comentario ya no disponibles)."""

    def __init__(self, clase: str, codigo: str, mensaje: str = ""):
        if clase not in CLASES_ERROR_PERFIL:
            raise ValueError(f"Clase de ErrorPerfil no válida: {clase!r}")
        super().__init__(mensaje or codigo, status=0)
        self._clase = clase
        self._codigo = codigo

    @property
    def clase(self) -> str:
        return self._clase

    @property
    def codigo(self) -> str:
        return self._codigo

    @property
    def detalle(self) -> str:
        return f"{self._codigo}: {self.mensaje}"
