import logging

import pytest

from bot import config, db

TABLAS = {"publicaciones", "contactos", "comentarios", "avisos_meta", "acciones", "eventos", "textos", "config",
          "estado_bot", "mensajes", "leads", "usuarios", "auditoria", "telemetria"}


@pytest.fixture
def datos(tmp_path, monkeypatch):
    carpeta = tmp_path / "datos con espacios"
    monkeypatch.setenv(config.VAR_CARPETA_DATOS, str(carpeta))
    return carpeta


def test_preparar_crea_base_con_todas_las_tablas_y_wal(datos):
    conn = db.preparar()
    assert (datos / "bot.db").is_file()
    tablas = {f["name"] for f in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert TABLAS <= tablas
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.VERSION_ESQUEMA


def test_config_por_defecto(datos):
    conn = db.preparar()
    # CONTRATOS §5: valores por defecto de los ajustes nuevos.
    assert config.leer(conn, "modo_prueba") is True
    assert config.leer(conn, "me_gusta") is False
    assert config.leer(conn, "tope_diario_dm") == 1000
    assert config.leer(conn, "usuarios_prueba") == []
    assert config.leer(conn, "responder_respuestas") is False
    assert config.leer(conn, "utm")["utm_source"] == "facebook"
    assert config.leer(conn, "inicio_desde")  # fecha de instalación
    assert set(config.DEFAULTS) <= {f["clave"] for f in conn.execute("SELECT clave FROM config")}
    estado = conn.execute("SELECT * FROM estado_bot").fetchone()
    assert estado["id"] == 1 and estado["modo"] == "activo"


def test_carpeta_de_datos_por_defecto_sin_variable(monkeypatch, tmp_path):
    monkeypatch.delenv(config.VAR_CARPETA_DATOS, raising=False)
    monkeypatch.setattr(config, "CARPETA_POR_DEFECTO", tmp_path / ".bot-facebook")
    assert config.VAR_CARPETA_DATOS == "BOT_FB_DATOS"
    assert config.carpeta_datos(crear=True) == tmp_path / ".bot-facebook"
    assert (tmp_path / ".bot-facebook").is_dir()


def test_secretos_de_meta_se_pueden_guardar(datos):
    config.guardar_secretos({"META_PAGE_ID": "123", "META_PAGE_TOKEN": "EAAB…", "GRAPH_VERSION": "v27.0",
                             "PANEL_DOMINIO": "bot.ejemplo.com", "PANEL_PUERTO": "8766"})
    s = config.cargar_secretos()
    assert s.get("META_PAGE_ID") == "123" and s.get("PANEL_DOMINIO") == "bot.ejemplo.com"
    assert config.GRAPH_VERSION_POR_DEFECTO == "v27.0"
    with pytest.raises(ValueError):
        config.guardar_secretos({"OTRA_COSA": "x"})


def test_preparar_dos_veces_no_pisa_nada(datos):
    conn = db.preparar()
    inicio = config.leer(conn, "inicio_desde")
    config.guardar(conn, "tope_diario_dm", 50)
    conn.close()
    conn = db.preparar()
    assert config.leer(conn, "inicio_desde") == inicio
    assert config.leer(conn, "tope_diario_dm") == 50


def test_config_toml_da_valores_iniciales(datos):
    datos.mkdir(parents=True)
    (datos / "config.toml").write_text(
        'tope_diario_dm = 120\nme_gusta = true\ncuentas_equipo = ["setter1"]\ndescanso = "02:00-06:00"\n', encoding="utf-8"
    )
    conn = db.preparar()
    assert config.leer(conn, "tope_diario_dm") == 120
    assert config.leer(conn, "me_gusta") is True
    # Plan 2.0: claves quitadas de un config.toml viejo se ignoran, sin parar el arranque.
    assert conn.execute("SELECT COUNT(*) FROM config WHERE clave IN ('cuentas_equipo', 'descanso')").fetchone()[0] == 0


def test_config_toml_con_clave_desconocida_o_valor_invalido_falla(datos):
    datos.mkdir(parents=True)
    (datos / "config.toml").write_text('modo_publica = "todos"\n', encoding="utf-8")  # ajuste de TikTok: ya no existe
    with pytest.raises(config.ErrorConfig, match="modo_publica"):
        db.preparar()
    (datos / "config.toml").write_text('me_gusta = "a_veces"\n', encoding="utf-8")
    with pytest.raises(config.ErrorConfig, match="me_gusta"):
        db.preparar()


def test_secretos_salen_del_env_y_nunca_van_a_la_base_ni_a_los_logs(datos, caplog):
    datos.mkdir(parents=True)
    (datos / ".env").write_text("SMTP_USUARIO=yo@ejemplo.com\nSMTP_CONTRASENA=supersecreta123\n", encoding="utf-8")
    caplog.set_level(logging.DEBUG)
    conn = db.preparar()
    secretos = config.cargar_secretos()
    assert secretos.get("SMTP_CONTRASENA") == "supersecreta123"
    assert "supersecreta123" not in repr(secretos) and "supersecreta123" not in str(secretos)
    logging.getLogger("bot").info("secretos: %s", secretos)
    assert "supersecreta123" not in caplog.text
    volcado = "\n".join(conn.iterdump())
    assert "supersecreta123" not in volcado
    with pytest.raises(config.ErrorConfig):
        config.guardar(conn, "SMTP_CONTRASENA", "x")


def test_textos_de_fabrica_precargados_sin_pisar(datos):
    """Al crear la base vienen 3 variantes de fábrica por tipo y el enlace de la academia; no se pisa lo escrito."""
    from bot import textos

    conn = db.preparar()
    por_tipo = {t: n for t, n in conn.execute("SELECT tipo, COUNT(*) FROM textos GROUP BY tipo")}
    assert por_tipo == {"dm": 3, "respuesta": 3, "confirmar_numero": 3}  # Plan 2.0 (R6, P6)
    assert config.leer(conn, "landing") == textos.LANDING_DE_FABRICA
    with conn:
        conn.execute("DELETE FROM textos WHERE tipo = 'confirmar_numero'")
        conn.execute("UPDATE textos SET contenido = 'mío' WHERE tipo = 'dm'")
    config.guardar(conn, "landing", "https://otra.com")
    conn.close()
    conn = db.preparar()
    assert conn.execute("SELECT COUNT(*) FROM textos WHERE tipo = 'confirmar_numero'").fetchone()[0] == 3  # vacío → se vuelve a cargar
    assert {f[0] for f in conn.execute("SELECT contenido FROM textos WHERE tipo = 'dm'")} == {"mío"}
    assert config.leer(conn, "landing") == "https://otra.com"


# ---------------------------------------------------------------- auditoría 29 nov #22: bot y panel a la vez


def _a_la_vez(n: int, funcion) -> list[str]:
    """Lanza `funcion` en n procesos que arrancan a la vez (como el bot y el panel al iniciar sesión)."""
    import multiprocessing as mp

    ctx = mp.get_context("spawn")
    barrera, cola = ctx.Barrier(n), ctx.Queue()
    procesos = [ctx.Process(target=_arrancar, args=(str(config.carpeta_datos()), barrera, cola, funcion))
                for _ in range(n)]
    [p.start() for p in procesos]
    [p.join(60) for p in procesos]
    return [cola.get(timeout=5) for _ in procesos]


def _arrancar(datos, barrera, cola, funcion):
    import os

    os.environ[config.VAR_CARPETA_DATOS] = datos
    from bot import db as base

    barrera.wait()
    try:
        if funcion == "preparar":
            base.preparar().close()
        cola.put("ok")
    except Exception as e:  # noqa: BLE001
        cola.put(f"{type(e).__name__}: {e}")


def test_bot_y_panel_migrando_a_la_vez_no_se_caen_ni_siembran_dos_veces(datos, monkeypatch):
    """Auditoría 29 nov #22: `migrar` leía la versión fuera de la transacción y `sembrar` no era atómico. Bot y panel
    arrancando a la vez sobre una base sin migrar: uno se caía («table usuarios already exists») y los textos se
    sembraban dos veces. Se repite varias veces porque es una carrera."""
    import sqlite3

    from bot import textos

    esperado = sum(len(v) for v in textos.TEXTOS_DE_FABRICA.values())
    for ronda in range(6):
        carpeta = datos / f"ronda{ronda}"
        carpeta.mkdir(parents=True)
        monkeypatch.setenv(config.VAR_CARPETA_DATOS, str(carpeta))
        assert _a_la_vez(3, "preparar") == ["ok"] * 3, f"ronda {ronda}"
        c = sqlite3.connect(carpeta / db.NOMBRE_DB)
        assert c.execute("SELECT COUNT(*) FROM textos").fetchone()[0] == esperado, f"ronda {ronda}"
        assert c.execute("PRAGMA user_version").fetchone()[0] == db.VERSION_ESQUEMA
        c.close()
