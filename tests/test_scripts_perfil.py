"""Botones de doble clic del bot del perfil (MAC/*.command y WINDOWS/*.bat) y scripts/probar_selectores_perfil.py.
Adaptado de tests/test_scripts_instalacion.py de TikTok.

Los scripts de Mac se ejecutan de verdad, pero en una casa falsa (HOME temporal) y con uv, curl y Python falsos:
no se instala nada ni se sale a internet. Los de Windows se comprueban como texto.
"""

import importlib.util
import os
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1]
BOTONES = ("INSTALAR", "INICIAR-SESION", "ACTUALIZAR", "DESINSTALAR")
SCRIPTS_WINDOWS = [*sorted((APP / "WINDOWS").glob("*.bat")), APP / "WINDOWS" / "_lugar_seguro.ps1"]
solo_mac = pytest.mark.skipif(sys.platform == "win32", reason="script de Mac")


# ---------------------------------------------------------------- los botones existen y se pueden abrir


def test_mac_y_windows_con_los_mismos_botones():
    assert sorted(p.stem for p in (APP / "MAC").glob("*.command")) == sorted(BOTONES)
    assert sorted(p.stem for p in (APP / "WINDOWS").glob("*.bat") if not p.stem.startswith("_")) == sorted(BOTONES)
    assert (APP / "MAC" / "_comun.sh").is_file() and (APP / "WINDOWS" / "_lugar_seguro.ps1").is_file()


def test_botones_mac_se_pueden_abrir_con_doble_clic():
    for ruta in (APP / "MAC").glob("*.command"):
        assert os.access(ruta, os.X_OK), ruta
        assert ruta.read_text(encoding="utf-8").startswith("#!/bin/bash\n")


def test_scripts_mac_sin_errores_de_sintaxis():
    for ruta in (*(APP / "MAC").glob("*.command"), APP / "MAC" / "_comun.sh"):
        subprocess.run(["bash", "-n", str(ruta)], check=True)


@pytest.mark.parametrize("ruta", SCRIPTS_WINDOWS, ids=lambda r: r.name)
def test_scripts_windows_en_ascii_y_con_saltos_de_windows(ruta):
    datos = ruta.read_bytes()
    datos.decode("ascii")  # cmd y PowerShell 5 leen mal los acentos
    assert b"\r\n" in datos and datos.count(b"\n") == datos.count(b"\r\n")


def test_windows_avisa_si_no_se_descomprimio():
    for boton in BOTONES:
        texto = (APP / "WINDOWS" / f"{boton}.bat").read_text("ascii")
        assert 'if not exist "%~dp0..\\pyproject.toml" goto sin_descomprimir' in texto, boton
        assert f"haz doble clic en {boton}." in texto


def test_windows_instalar_y_actualizar_copian_a_la_carpeta_segura():
    for boton in ("INSTALAR", "ACTUALIZAR"):
        texto = (APP / "WINDOWS" / f"{boton}.bat").read_text("ascii")
        assert 'call "%~dp0_lugar_seguro.bat" || goto error' in texto
        assert "uv sync --frozen --no-dev --group perfil || goto error" in texto
        assert "astral.sh/uv/install.ps1" in texto
    assert r"Programs\Bot Facebook Perfil" in (APP / "WINDOWS" / "_lugar_seguro.bat").read_text("ascii")
    ps1 = (APP / "WINDOWS" / "_lugar_seguro.ps1").read_text("ascii")
    assert "Unblock-File" in ps1 and "robocopy" in ps1 and ".venv" in ps1


def test_windows_cada_boton_llama_a_su_orden():
    ordenes = {
        "INSTALAR": '".venv\\Scripts\\python.exe" "bot\\agente\\instalador.py" instalar',
        "INICIAR-SESION": '"bot\\agente\\instalador.py" iniciar-sesion',
        "ACTUALIZAR": '".venv\\Scripts\\python.exe" "bot\\agente\\actualizar.py" cambiar',
        "DESINSTALAR": '"bot\\agente\\instalador.py" desinstalar',
    }
    for boton, orden in ordenes.items():
        assert orden in (APP / "WINDOWS" / f"{boton}.bat").read_text("ascii"), boton
    actualizar = (APP / "WINDOWS" / "ACTUALIZAR.bat").read_text("ascii")
    assert 'if /i "%~1"=="--restaurar" goto restaurar' in actualizar
    assert '"bot\\agente\\actualizar.py" restaurar' in actualizar


def test_windows_sin_venv_usa_uv_y_si_no_explica_que_falta_instalar():
    for boton in ("INICIAR-SESION", "DESINSTALAR"):
        texto = (APP / "WINDOWS" / f"{boton}.bat").read_text("ascii")
        assert 'if exist ".venv\\Scripts\\python.exe" (' in texto
        assert "uv run --no-project --python 3.12 python" in texto
        assert "abre primero WINDOWS\\INSTALAR" in texto


def test_ningun_script_lleva_secretos_ni_rutas_de_la_agencia():
    for ruta in (*(APP / "MAC").iterdir(), *(APP / "WINDOWS").iterdir()):
        texto = ruta.read_text(encoding="utf-8").lower()
        for prohibido in ("token=", "agency maestria", "galapetrona", "bottiktok", "bot tiktok"):
            assert prohibido not in texto, (ruta.name, prohibido)


# ---------------------------------------------------------------- los scripts de Mac, de verdad (casa falsa)


def _bot_en(carpeta: Path) -> Path:
    """Una copia mínima del bot: los botones, pyproject y los dos módulos del agente."""
    (carpeta / "bot" / "agente").mkdir(parents=True)
    shutil.copytree(APP / "MAC", carpeta / "MAC")
    shutil.copy(APP / "pyproject.toml", carpeta)
    for nombre in ("instalador.py", "actualizar.py"):
        shutil.copy(APP / "bot" / "agente" / nombre, carpeta / "bot" / "agente")
    return carpeta


def _falsos(tmp_path: Path, uv: str, anotado: Path) -> Path:
    """uv y curl falsos en ~/.local/bin (donde los deja el instalador de uv). Apuntan carpeta y argumentos."""
    falsos = tmp_path / "casa" / ".local" / "bin"
    falsos.mkdir(parents=True, exist_ok=True)
    (falsos / "uv").write_text(f'#!/bin/bash\n{{ pwd; echo "uv $@"; }} >> "{anotado}"\n{uv}\n')
    (falsos / "curl").write_text("#!/bin/bash\nexit 7\n")
    for programa in ("uv", "curl"):
        (falsos / programa).chmod(0o755)
    return falsos


def _ejecutar(boton: Path, tmp_path: Path, *args: str) -> subprocess.CompletedProcess:
    entorno = {**os.environ, "HOME": str(tmp_path / "casa"), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}
    entorno.pop("BOT_FB_DATOS", None)
    entorno.pop("BOT_FB_AGENTE_DATOS", None)
    return subprocess.run(["bash", str(boton), *args], check=False, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          env=entorno, timeout=60)


@solo_mac
def test_instalar_mac_sin_el_resto_del_bot_avisa_y_para(tmp_path):
    (tmp_path / "MAC").mkdir()
    shutil.copy(APP / "MAC" / "INSTALAR.command", tmp_path / "MAC")
    r = _ejecutar(tmp_path / "MAC" / "INSTALAR.command", tmp_path)
    assert r.returncode == 1 and "Descomprime el .zip entero" in r.stdout


@solo_mac
def test_instalar_mac_desde_descargas_copia_a_la_carpeta_segura(tmp_path):
    """Desde «Descargas» se copia a ~/Applications/Bot Facebook Perfil/BOT-FACEBOOK-APP-<fecha> y sigue desde la
    copia. uv falso que falla: no se instala nada y la ventana explica el fallo."""
    origen = _bot_en(tmp_path / "casa" / "Downloads" / "Begoña & Cía 'bot'" / "BOT-FACEBOOK-APP-main")
    anotado = tmp_path / "uv.txt"
    _falsos(tmp_path, "exit 3", anotado)
    r = _ejecutar(origen / "MAC" / "INSTALAR.command", tmp_path)
    copias = list((tmp_path / "casa" / "Applications" / "Bot Facebook Perfil").glob("BOT-FACEBOOK-APP-*"))
    assert len(copias) == 1 and (copias[0] / "MAC" / "INSTALAR.command").is_file()
    assert "carpeta segura" in r.stdout and "Algo ha fallado" in r.stdout and r.returncode == 1
    assert anotado.read_text().splitlines() == [str(copias[0]), "uv sync --frozen --no-dev --group perfil"]
    assert not (origen / ".venv").exists()  # la carpeta original no se toca


@solo_mac
def test_instalar_mac_en_la_carpeta_segura_no_copia_y_llama_al_instalador(tmp_path):
    app = _bot_en(tmp_path / "casa" / "Applications" / "Bot Facebook Perfil" / "BOT-FACEBOOK-APP-1")
    anotado = tmp_path / "uv.txt"
    # uv sync falso: crea un «python» de la venv que solo apunta con qué lo llaman.
    crear_python = (f'mkdir -p .venv/bin; printf \'#!/bin/bash\\necho "python $@" >> "{anotado}"\\n\' > .venv/bin/python;'
                    " chmod +x .venv/bin/python")
    _falsos(tmp_path, crear_python, anotado)
    r = _ejecutar(app / "MAC" / "INSTALAR.command", tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "carpeta segura" not in r.stdout
    lineas = anotado.read_text().splitlines()
    assert lineas == [str(app), "uv sync --frozen --no-dev --group perfil",
                      f"python {app}/bot/agente/instalador.py instalar"]
    assert len(list(app.parent.iterdir())) == 1


@solo_mac
def test_actualizar_mac_restaurar_no_copia_nada(tmp_path):
    origen = _bot_en(tmp_path / "casa" / "Downloads" / "BOT-FACEBOOK-APP-viejo")
    anotado = tmp_path / "uv.txt"
    _falsos(tmp_path, "", anotado)
    r = _ejecutar(origen / "MAC" / "ACTUALIZAR.command", tmp_path, "--restaurar")
    assert r.returncode == 0, r.stdout + r.stderr
    assert not (tmp_path / "casa" / "Applications").exists()
    assert anotado.read_text().splitlines()[1] == (
        f"uv run --no-project --python 3.12 python {origen}/bot/agente/actualizar.py restaurar")


@solo_mac
@pytest.mark.parametrize(("boton", "orden"), [("INICIAR-SESION", "instalador.py iniciar-sesion"),
                                              ("DESINSTALAR", "instalador.py desinstalar")])
def test_mac_desde_la_carpeta_original_sin_venv_usa_uv(tmp_path, boton, orden):
    origen = _bot_en(tmp_path / "casa" / "Downloads" / "BOT-FACEBOOK-APP-main")
    anotado = tmp_path / "uv.txt"
    _falsos(tmp_path, "", anotado)
    r = _ejecutar(origen / "MAC" / f"{boton}.command", tmp_path)
    assert "No such file" not in r.stderr, r.stderr
    assert anotado.read_text().splitlines()[1] == f"uv run --no-project --python 3.12 python {origen}/bot/agente/{orden}"


@solo_mac
def test_mac_sin_venv_ni_uv_explica_que_falta_instalar(tmp_path):
    origen = _bot_en(tmp_path / "casa" / "Downloads" / "BOT-FACEBOOK-APP-main")
    (tmp_path / "casa").mkdir(exist_ok=True)
    r = _ejecutar(origen / "MAC" / "INICIAR-SESION.command", tmp_path)
    assert r.returncode == 1 and "abre primero MAC/INSTALAR" in r.stdout


def test_el_servicio_arranca_la_orden_del_agente():
    """Los botones instalan; lo que arranca solo es `python -m bot agente` (la orden la añade otra fase)."""
    spec = importlib.util.spec_from_file_location("instalador_scripts", APP / "bot" / "agente" / "instalador.py")
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    assert modulo.orden_servicio("agente", Path("/a"), "darwin")[1:] == ["-m", "bot", "agente"]
    assert modulo.orden_servicio("agente", Path("C:/a"), "win32")[0].endswith("pythonw.exe")


# ---------------------------------------------------------------- probar_selectores_perfil.py (fase 0)


def _cargar_probador():
    spec = importlib.util.spec_from_file_location("probar_selectores_perfil", APP / "scripts" / "probar_selectores_perfil.py")
    modulo = importlib.util.module_from_spec(spec)
    sys.modules["probar_selectores_perfil"] = modulo
    spec.loader.exec_module(modulo)
    return modulo


probador = _cargar_probador()


class Sel:
    def __init__(self, nombre, css, pantalla, estado="por_calibrar"):
        self.nombre, self.css, self.pantalla, self.estado = nombre, css, pantalla, estado


@pytest.fixture
def selectores_falsos(monkeypatch):
    modulo = types.ModuleType("bot.agente.selectores")
    modulo.CHATS_LISTA = Sel("chats_lista", '[role="navigation"] [role="row"]', "chats")
    modulo.COMENTARIO = Sel("comentario", '[role="article"]', "publicacion")
    modulo.CHAT_PERSONA = Sel("chat_persona", 'a[href="/{id}"]', "chat")
    modulo.RARO = Sel("raro", "div", "estudio")
    modulo.OTRA_COSA = "no es un selector"
    monkeypatch.setitem(sys.modules, "bot.agente.selectores", modulo)
    return modulo


@pytest.fixture
def sin_facebook(monkeypatch):
    def prohibido(*a, **k):
        pytest.fail("no puede abrir Facebook")

    monkeypatch.setattr(probador, "probar_de_verdad", prohibido)


def test_probador_por_defecto_es_un_ensayo(selectores_falsos, sin_facebook, capsys):
    assert probador.main([]) == 0
    salida = capsys.readouterr().out
    assert "ENSAYO: no se abre Chrome ni Facebook" in salida
    assert "https://www.facebook.com/messages/t/" in salida


def test_probador_sin_selectores_aun(monkeypatch, sin_facebook, capsys):
    monkeypatch.setattr(probador, "cargar_selectores", list)
    assert probador.main([]) == 0
    assert "fase P3" in capsys.readouterr().out
    assert probador.main(["--de-verdad"]) == 1


def test_probador_plan(selectores_falsos):
    filas = {f.nombre: f for f in probador.plan(probador.cargar_selectores(), probador.urls_de_pantallas())}
    assert set(filas) == {"chats_lista", "comentario", "chat_persona", "raro"}
    assert filas["chats_lista"].resultado == "ENSAYO"
    assert filas["comentario"].detalle == "falta --publicacion URL"
    assert filas["chat_persona"].resultado == "SIN COMPROBAR"  # necesita el id de una persona
    assert filas["raro"].detalle == "pantalla sin URL en este script"


def test_probador_de_verdad_sin_persona_delante_no_hace_nada(selectores_falsos, sin_facebook, capsys):
    assert probador.main(["--de-verdad"], preguntar=lambda t: "SI", es_terminal=False) == 1
    assert "persona delante" in capsys.readouterr().out


@pytest.mark.parametrize("respuesta", ["", "si", "s", "no", "SÍ"])
def test_probador_de_verdad_sin_escribir_SI_no_hace_nada(selectores_falsos, sin_facebook, respuesta):
    assert probador.main(["--de-verdad"], preguntar=lambda t: respuesta, es_terminal=True) == 1


def test_probador_de_verdad_con_SI_mira_sin_actuar(selectores_falsos, monkeypatch, capsys):
    vistos = []

    def falso(selectores, urls):
        vistos.append(urls)
        return [probador.Fila("chats", "chats_lista", "OK", "por_calibrar", "3 encontrados")]

    monkeypatch.setattr(probador, "probar_de_verdad", falso)
    assert probador.main(["--de-verdad", "--publicacion", "https://www.facebook.com/ana/posts/1"],
                         preguntar=lambda t: "SI", es_terminal=True) == 0
    assert vistos[0]["publicacion"] == "https://www.facebook.com/ana/posts/1"
    assert "OK: 1" in capsys.readouterr().out


def test_probador_solo_acepta_urls_de_facebook(sin_facebook, capsys):
    assert probador.main(["--reel", "https://evil.example.com/reel/1"]) == 2
    assert "https://www.facebook.com/" in capsys.readouterr().out


def test_probador_no_importa_patchright_en_el_ensayo(selectores_falsos, sin_facebook, monkeypatch):
    monkeypatch.setitem(sys.modules, "patchright", None)  # si alguien lo importa, falla
    assert probador.main([]) == 0


def test_probador_encuentra_los_selectores_de_verdad(monkeypatch):
    """11 dic: los selectores viven en `selectores.todos()` (no como variables del módulo) y el probador no
    encontraba ninguno: la fase 0 decía «falta selectores.py» y no comprobaba nada."""
    monkeypatch.delitem(sys.modules, "bot.agente.selectores", raising=False)
    from bot.agente import selectores

    encontrados = probador.cargar_selectores()
    assert {s.nombre for s in encontrados} == set(selectores.todos())


def test_probador_tiene_url_para_cada_pantalla_de_verdad(monkeypatch):
    """Cada selector de verdad tiene una pantalla que el probador sabe abrir (comentarios → la publicación,
    bandeja → la lista de chats): ninguno se queda en «pantalla sin URL en este script»."""
    monkeypatch.delitem(sys.modules, "bot.agente.selectores", raising=False)
    urls = probador.urls_de_pantallas("https://www.facebook.com/ana/posts/1", "https://www.facebook.com/reel/2",
                                      "https://www.facebook.com/messages/t/3")
    filas = probador.plan(probador.cargar_selectores(), urls)
    assert filas and [f.nombre for f in filas if f.resultado != "ENSAYO"] == []
    assert {f.detalle for f in filas if f.pantalla == "publicacion"} == {"https://www.facebook.com/ana/posts/1"}


def test_probador_guarda_html_y_captura_de_cada_pantalla(tmp_path):
    """11 dic: para calibrar con el Facebook real hace falta ver la página, no solo contar elementos."""
    import probar_selectores_perfil as probador

    class Pagina:
        url = "https://www.facebook.com/reel/1"

        def content(self):
            return "<html>reel</html>"

        def screenshot(self, path, full_page):
            Path(path).write_bytes(b"png")

    probador.guardar_pantalla(Pagina(), tmp_path, "reel")
    assert (tmp_path / "reel.html").read_text(encoding="utf-8") == "<html>reel</html>"
    assert (tmp_path / "reel.png").read_bytes() == b"png"
    assert "reel/1" in (tmp_path / "reel.url.txt").read_text(encoding="utf-8")


def test_probador_una_pantalla_que_no_se_puede_guardar_no_corta_la_prueba(tmp_path):
    import probar_selectores_perfil as probador

    class Rota:
        url = "x"

        def content(self):
            raise RuntimeError("navegando")

        def screenshot(self, path, full_page):
            raise RuntimeError("navegando")

    probador.guardar_pantalla(Rota(), tmp_path, "chats")  # no lanza
