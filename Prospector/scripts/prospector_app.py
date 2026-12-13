"""La app de escritorio: una ventana propia que prende y apaga el servidor.

Se empaqueta como `app/Prospector.exe` con `scripts/armar_app.ps1`. El .exe
lleva solo la ventana (pywebview): el servidor y el pipeline corren con el
Python del sistema, así un cambio en `prospector/` se ve al reabrir la app sin
volver a empaquetar. Si se empaquetara todo, el .exe quedaría desactualizado
en cuanto se tocara una línea del código.
"""
from __future__ import annotations

import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import webview

PUERTO = 8765
URL = f"http://127.0.0.1:{PUERTO}/"
# El .exe vive en Prospector/app/; el script, en Prospector/scripts/.
RAIZ = (Path(sys.executable) if getattr(sys, "frozen", False) else Path(__file__)).resolve().parent.parent


def _escuchando() -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", PUERTO)) == 0


def _python() -> str:
    """El Python del proyecto primero, el del sistema solo si no hay venv.

    Las dependencias del pipeline (Scrapling, Playwright, tzdata) se instalan
    en `scripts/venv`. Con el Python del sistema, una búsqueda lanzada desde la
    app fallaba por un paquete que en la terminal, con el venv activado, sí
    estaba.
    """
    for nombre in ("pythonw.exe", "python.exe"):
        venv = RAIZ / "scripts" / "venv" / "Scripts" / nombre
        if venv.exists():
            return str(venv)
    for nombre in ("pythonw", "python", "py"):
        if ruta := shutil.which(nombre):
            return ruta
    raise RuntimeError("No encontré Python instalado.")


def _error(texto: str) -> str:
    return (f"<body style='font:16px Segoe UI;padding:40px;color:#1f2421'>"
            f"<h2>No pude arrancar Prospector</h2><pre style='white-space:pre-wrap'>{texto}</pre></body>")


def main() -> None:
    servidor = None
    html_error = None
    if not _escuchando():
        try:
            log = RAIZ / "data" / "logs" / "app.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            servidor = subprocess.Popen(
                [_python(), "-m", "prospector.panel"], cwd=RAIZ,
                stdout=log.open("w", encoding="utf-8"), stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            for _ in range(60):
                if _escuchando() or servidor.poll() is not None:
                    break
                time.sleep(0.25)
            if not _escuchando():
                html_error = _error(log.read_text(encoding="utf-8", errors="replace") or "El servidor no respondió.")
        except Exception as exc:  # noqa: BLE001 — se muestra en la ventana
            html_error = _error(str(exc))

    if html_error:
        webview.create_window("Prospector", html=html_error, width=760, height=520)
    else:
        webview.create_window("Prospector", URL, width=1320, height=860, min_size=(1000, 680),
                              background_color="#f4f2ee")
    webview.start()
    if servidor is not None:
        servidor.terminate()


if __name__ == "__main__":
    main()
