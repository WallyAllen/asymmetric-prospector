import os
import sys

# Forzar UTF-8 en Windows para que los caracteres Unicode del banner no rompan
if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf-8-sig"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if sys.stderr.encoding and sys.stderr.encoding.lower() not in ("utf-8", "utf-8-sig"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# Pre-lectura de --pais antes de importar config (que fija DATA_DIR al cargar).
for _i, _arg in enumerate(sys.argv[1:], start=1):
    if _arg == "--pais" and _i + 1 < len(sys.argv):
        os.environ["PROSPECTOR_PAIS"] = sys.argv[_i + 1].strip().lower()
        break
    if _arg.startswith("--pais="):
        os.environ["PROSPECTOR_PAIS"] = _arg.split("=", 1)[1].strip().lower()
        break

from .cli import main

sys.exit(main())
