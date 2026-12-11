"""Windows: pythonw.exe no tiene consola (stdout/stderr = None). El panel se caía al arrancar bajo el Programador de
tareas porque uvicorn llama a `sys.stdout.isatty()`. `asegurar_salida` da un archivo de log a esas salidas."""

import subprocess
import sys

from bot import __main__ as principal


def test_sin_consola_la_salida_va_a_un_log(tmp_path, monkeypatch):
    monkeypatch.setenv("BOT_FB_DATOS", str(tmp_path))
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setattr(sys, "stdin", None)
    assert principal.asegurar_salida("web") is True
    assert sys.stdout.isatty() is False  # lo que hace uvicorn al configurar sus logs
    print("hola desde pythonw")
    sys.stderr.write("error de prueba\n")
    sys.stdout.flush()
    texto = (tmp_path / "logs" / "web.errores.log").read_text(encoding="utf-8")
    assert "hola desde pythonw" in texto and "error de prueba" in texto
    sys.stdout.close()


def test_con_consola_no_se_toca_nada():
    antes = (sys.stdout, sys.stderr, sys.stdin)
    assert principal.asegurar_salida("web") is False
    assert (sys.stdout, sys.stderr, sys.stdin) == antes


def test_windows_abre_chrome_corriente_sin_puerto_de_depuracion(monkeypatch, tmp_path):
    from bot.agente import sesion

    monkeypatch.setattr(sys, "platform", "win32")
    orden = sesion._orden(tmp_path / "chrome.exe", tmp_path / "perfil")
    assert not any("remote-debugging" in a or "mock-keychain" in a or "password-store" in a for a in orden)
    assert f"--user-data-dir={tmp_path / 'perfil'}" in orden
    monkeypatch.setattr(sys, "platform", "darwin")
    assert "--remote-debugging-port=0" in sesion._orden(tmp_path / "chrome", tmp_path / "perfil")


def test_ya_entre_si_chrome_no_se_cierra_se_fuerza_para_soltar_el_perfil(monkeypatch, tmp_path):
    """11 dic: «Ya entré» cerraba el Chrome de inicio de sesión con un cierre normal y, si a los 20 s seguía abierto,
    lo dejaba así: ese Chrome se quedaba con el perfil y el agente no podía abrir el suyo ni comprobar la sesión."""
    from bot.agente import sesion

    monkeypatch.setenv("BOT_FB_AGENTE_DATOS", str(tmp_path))
    sesion.archivo_pid().write_text("4321", encoding="utf-8")
    ordenes, vivo = [], {"si": True}

    def run(orden, **_):
        ordenes.append(orden)
        if "/F" in orden:
            vivo["si"] = False
        return subprocess.CompletedProcess(orden, 0, "", "")

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sesion.subprocess, "run", run)
    monkeypatch.setattr(sesion, "_pid_vivo", lambda pid: vivo["si"])
    assert sesion.cerrar_ventana(espera_s=0) is True
    assert ordenes[0] == ["taskkill", "/PID", "4321"]  # primero, como pulsar la X (guarda las cookies)
    assert ordenes[-1] == ["taskkill", "/T", "/F", "/PID", "4321"]
    assert not sesion.archivo_pid().exists()


def _powershell(linea_de_ordenes):
    def run(orden, **_):
        if orden[0] == "powershell":
            return subprocess.CompletedProcess(orden, 0, linea_de_ordenes, "")
        return subprocess.CompletedProcess(orden, 0, "", "")
    return run


def test_pid_reutilizado_por_el_chrome_de_tiktok_no_cuenta_como_nuestro(monkeypatch, tmp_path):
    """11 dic: Windows reutiliza los pid. Si el Chrome de TikTok hereda el pid de nuestra ventana ya cerrada, ni se
    cree abierta (el agente no trabajaría) ni «Ya entré» la cierra."""
    from bot.agente import navegador, sesion

    monkeypatch.setenv("BOT_FB_AGENTE_DATOS", str(tmp_path))
    monkeypatch.setattr(sys, "platform", "win32")
    sesion.archivo_pid().write_text("4321", encoding="utf-8")
    tiktok = r'"C:\Program Files\Google\Chrome\Application\chrome.exe" --user-data-dir=C:\Users\x\AppData\Local\BotTikTok\perfil'
    monkeypatch.setattr(sesion.subprocess, "run", _powershell(tiktok))
    assert sesion.ventana_abierta() is False
    assert not sesion.archivo_pid().exists()  # el pid viejo no se guarda
    sesion.archivo_pid().write_text("4321", encoding="utf-8")
    llamadas = []
    monkeypatch.setattr(sesion.subprocess, "run", lambda o, **k: llamadas.append(o) or _powershell(tiktok)(o))
    assert sesion.cerrar_ventana(espera_s=0) is False
    assert not any(o[0] == "taskkill" for o in llamadas)  # el Chrome de TikTok no se toca
    nuestro = f'"chrome.exe" --user-data-dir={navegador.carpeta_perfil()} https://www.facebook.com/login'
    sesion.archivo_pid().write_text("4321", encoding="utf-8")
    monkeypatch.setattr(sesion.subprocess, "run", _powershell(nuestro))
    assert sesion.ventana_abierta() is True


def test_nunca_el_puerto_del_panel_de_tiktok(monkeypatch, tmp_path):
    """11 dic: en Windows dos programas pueden escuchar en el mismo puerto sin error. El 8765 es del bot de TikTok."""
    from bot import publico
    from panel import app as panel_app

    monkeypatch.setenv("BOT_FB_DATOS", str(tmp_path))
    monkeypatch.setenv("PANEL_PUERTO", "8765")
    monkeypatch.setenv("PUBLICO_PUERTO", "8765")
    assert principal.direccion_web()[1] == 8766
    assert panel_app.direccion()[1] == 8766
    assert publico.puerto() == 8767
    monkeypatch.setenv("PANEL_PUERTO", "9000")
    assert principal.direccion_web()[1] == 9000
