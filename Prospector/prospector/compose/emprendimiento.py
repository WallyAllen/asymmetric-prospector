"""Desarrolladoras y loteos: a quién se le escribe y con qué gancho (spec 013).

El resto del Prospector le escribe al que tiene una falla medida. Acá es al revés:
la web anda, y el gancho es que el comprador no puede ver qué unidades quedan
libres. Por eso estos leads no pasan por `regla_toque1` ni por el umbral de score.
"""
from __future__ import annotations

from urllib.parse import urlparse

from ..models import Lead
from .lexicon import (CONSECUENCIA_VIDRIERA, OBSERVACION_VIDRIERA, OFERTA_SIN_WEB_EMPRENDIMIENTO,
                      OFERTA_VIDRIERA, UNIDADES, elegir, rubro_de)

# Las dos se presentan igual: el que vende lotes en preventa es una desarrolladora,
# y «hago webs para loteos» suena a otra cosa.
PLURAL_PRESENTACION = "desarrolladoras"


def es_emprendimiento(lead: Lead) -> bool:
    return rubro_de(lead.nicho, nombre=lead.nombre).plural in UNIDADES


def _vidriera(lead: Lead) -> str | None:
    return lead.audit.metrics.vidriera if lead.audit else None


def oportunidad(lead: Lead) -> bool:
    """Sin web, o con una web que muestra el proyecto pero no qué queda libre."""
    return es_emprendimiento(lead) and (not lead.url or _vidriera(lead) == "vidriera")


def motivo_sin_oportunidad(lead: Lead) -> str:
    vidriera = _vidriera(lead)
    if vidriera == "con_selector":
        return "ya muestra el estado de las unidades: tiene selector"
    if lead.audit and lead.audit.veredicto == "inaccesible":
        return "la web no cargó al auditar: revisar a mano"
    if vidriera is None:
        return "vidriera sin medir: re-auditar antes de redactar"
    return "la web no habla de unidades ni lotes: revisar a mano"


def nombre_emprendimiento(lead: Lead) -> str | None:
    """El nombre sale de la ruta de la ficha que midió el auditor: /desarrollos/torre-norte/."""
    ficha = lead.audit.metrics.pagina_emprendimiento if lead.audit else None
    partes = [p for p in urlparse(ficha or "").path.split("/") if p]
    if len(partes) < 2:
        return None
    return " ".join(w.capitalize() for w in partes[-1].replace("_", "-").split("-") if w)


def _campos(lead: Lead, dominio: str = "") -> dict[str, str]:
    # Sin ficha medida solo se miró la portada, que lista los emprendimientos: la
    # observación habla de todos («miré tus emprendimientos») y no dice que se
    # recorrió uno. La primera redacción real del 03/11 decía «recorrí uno de tus
    # emprendimientos» en 4 de 8 mails, y no era cierto.
    u, us, a = UNIDADES[rubro_de(lead.nicho, nombre=lead.nombre).plural]
    nombre = nombre_emprendimiento(lead)
    return dict(d=dominio, emp=nombre or "tus emprendimientos",
                emp1=nombre or "uno de tus emprendimientos", u=u, us=us, a=a)


def hallazgo_vidriera(lead: Lead, dominio: str) -> str:
    campos = _campos(lead, dominio)
    return (f"{elegir(OBSERVACION_VIDRIERA, lead.id, 'observacion').format(**campos)} "
            f"{elegir(CONSECUENCIA_VIDRIERA, lead.id, 'consecuencia')}")


def oferta_vidriera(lead: Lead) -> str:
    campos = _campos(lead)
    opciones = OFERTA_VIDRIERA if lead.url else OFERTA_SIN_WEB_EMPRENDIMIENTO
    return elegir(opciones, lead.id, "oferta_wa").format(**campos)
