"""Si la web de una desarrolladora muestra qué unidades quedan, o es una vidriera (spec 013).

El prospecto de este nicho ya tiene web y anda: muestra los emprendimientos como
renders + PDF + «consultar». Eso no es una falla y no suma al score (invariante 3);
es la oportunidad de ofrecerle el selector de unidades. Sin señal clara es
`sin_detectar`, que no significa «no tiene selector»: puede usar uno que no
reconocemos.
"""
from __future__ import annotations

import unicodedata
from urllib.parse import urlparse

# Uno solo no alcanza: «unidades disponibles» sale en cualquier portada.
ESTADOS = ("disponible", "reservad", "vendid")
CONSULTA = ("consult", "mas info")
WHATSAPP = ("wa.me", "whatsapp.com")


def _plano(texto: str) -> str:
    return unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode().lower()


def clasificar_vidriera(texto: str, recursos) -> str:
    plano = _plano(texto)
    if sum(estado in plano for estado in ESTADOS) >= 2:
        return "con_selector"
    urls = [urlparse((u or "").strip()) for u in recursos or []]
    descargable = "brochure" in plano or any(u.path.lower().endswith(".pdf") for u in urls)
    hosts = [(u.hostname or "").lower() for u in urls]
    consulta = (any(c in plano for c in CONSULTA)
                or any(h == w or h.endswith("." + w) for h in hosts for w in WHATSAPP))
    return "vidriera" if descargable and consulta else "sin_detectar"
