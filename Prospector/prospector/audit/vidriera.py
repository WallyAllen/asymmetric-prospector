"""Si la web de una desarrolladora muestra qué unidades quedan, o es una vidriera (spec 013).

El prospecto de este nicho ya tiene web y anda: muestra los emprendimientos con
renders, «N lotes disponibles» y un «consultá» o WhatsApp. Eso no es una falla y
no suma al score (invariante 3): es la oportunidad de ofrecerle el selector de
unidades. Sin señal clara es `sin_detectar`, que no significa «no tiene
selector»: puede usar uno que no reconocemos.

Calibrado sobre la muestra del 03/11 (desarrolladoras de La Plata y loteos de
Escobar). La primera versión pedía dos estados distintos y un PDF, y erró en las
dos prospectas revisadas a mano: el pie «Todos los derechos reservados» más un
«vendido en un 90%» la hacían `con_selector`, y ninguna de las dos tenía PDF.
"""
from __future__ import annotations

import re
import unicodedata
from urllib.parse import urlparse

# Cada mención cuenta. Un selector real repite el estado por unidad; el
# marketing lo dice una o dos veces («77 lotes · 20% vendido»).
ESTADOS = re.compile(r"disponib|reservad|vendid")
MINIMO_ESTADOS = 5
PIE = re.compile(r"(todos los )?derechos reservados")
# La segunda pasada pedía además «consultá» o WhatsApp, y dejó afuera a dos de
# tres prospectas: tenían «Contacto» o «Solicitá una entrevista». Toda web tiene
# una vía de contacto, así que no distinguía nada.
OFERTA = ("lote", "unidad", "departamento", "emprendimiento", "monoambiente", "ambientes")
# La portada lista los emprendimientos; los datos están en la ficha de cada uno.
# Cubre /desarrollos/innovar/, /desarrollo/pinares y /proyectos-altos/altos-15/.
RUTA_EMPRENDIMIENTO = re.compile(r"/(desarrollo|emprendimiento|proyecto|loteo)[^/]*/[^/]+")


def _plano(texto: str) -> str:
    return unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode().lower()


def _host(url) -> str:
    return (url.hostname or "").lower().removeprefix("www.")


def clasificar_vidriera(texto: str, recursos=None) -> str:
    # `recursos` ya no decide (ver OFERTA); se acepta para no romper a quien lo pasa.
    plano = PIE.sub(" ", _plano(texto))
    if len(ESTADOS.findall(plano)) >= MINIMO_ESTADOS:
        return "con_selector"
    return "vidriera" if any(o in plano for o in OFERTA) else "sin_detectar"


def pagina_emprendimiento(url: str, recursos) -> str | None:
    """La ficha del primer emprendimiento enlazado desde la portada, en el mismo sitio."""
    propio = _host(urlparse(url or ""))
    for u in recursos or []:
        destino = urlparse((u or "").strip())
        if (_host(destino) == propio and RUTA_EMPRENDIMIENTO.search(destino.path.lower())
                and not destino.path.lower().endswith((".pdf", ".jpg", ".jpeg", ".png", ".webp"))):
            return destino._replace(fragment="", query="").geturl()
    return None
