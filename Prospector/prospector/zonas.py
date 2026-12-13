"""Zonas horarias por prospecto: inferencia, alias y cálculo de ventana en hora argentina.

Separar solo por país (`ar`, `es`, `us`) resuelve España peninsular vs. Argentina,
pero en EE. UU. conviven cuatro husos continentales (Miami en `America/New_York`,
Texas en `America/Chicago`, Denver en `America/Denver`, California en
`America/Los_Angeles`) y en España Canarias va una hora detrás de Madrid.

Este módulo resuelve el huso IANA de cada `Lead` sin dependencias externas,
permite filtrar por `--zona` con alias cortos (`madrid`, `canarias`, `miami`,
`texas`, `pacifico`...) y traduce cualquier ventana comercial del destino a la
hora local de Argentina (`America/Argentina/Buenos_Aires`).
"""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from .config import _TZ_POR_PAIS, PAIS
from .models import Lead
from .utils import registrable_domain

ZONA_ARGENTINA = "America/Argentina/Buenos_Aires"

ETIQUETAS_ZONA: dict[str, str] = {
    "America/Argentina/Buenos_Aires": "Argentina (Buenos Aires)",
    "Europe/Madrid": "España peninsular y Baleares (Madrid)",
    "Atlantic/Canary": "España · Islas Canarias",
    "America/New_York": "EE. UU. Este (Miami / Nueva York)",
    "America/Chicago": "EE. UU. Centro (Texas / Chicago)",
    "America/Denver": "EE. UU. Montaña (Denver)",
    "America/Phoenix": "EE. UU. Arizona (Phoenix)",
    "America/Los_Angeles": "EE. UU. Pacífico (California / LA)",
}

ALIAS_ZONA: dict[str, str] = {
    "ar": "America/Argentina/Buenos_Aires",
    "arg": "America/Argentina/Buenos_Aires",
    "argentina": "America/Argentina/Buenos_Aires",
    "bsas": "America/Argentina/Buenos_Aires",
    "buenos-aires": "America/Argentina/Buenos_Aires",
    "es": "Europe/Madrid",
    "espana": "Europe/Madrid",
    "madrid": "Europe/Madrid",
    "peninsula": "Europe/Madrid",
    "cet": "Europe/Madrid",
    "cest": "Europe/Madrid",
    "canarias": "Atlantic/Canary",
    "tenerife": "Atlantic/Canary",
    "este": "America/New_York",
    "east": "America/New_York",
    "et": "America/New_York",
    "est": "America/New_York",
    "miami": "America/New_York",
    "florida": "America/New_York",
    "ny": "America/New_York",
    "new-york": "America/New_York",
    "centro": "America/Chicago",
    "central": "America/Chicago",
    "ct": "America/Chicago",
    "cst": "America/Chicago",
    "texas": "America/Chicago",
    "tx": "America/Chicago",
    "houston": "America/Chicago",
    "dallas": "America/Chicago",
    "austin": "America/Chicago",
    "chicago": "America/Chicago",
    "montana": "America/Denver",
    "mountain": "America/Denver",
    "mt": "America/Denver",
    "denver": "America/Denver",
    "arizona": "America/Phoenix",
    "phoenix": "America/Phoenix",
    "pacifico": "America/Los_Angeles",
    "pacific": "America/Los_Angeles",
    "pt": "America/Los_Angeles",
    "pst": "America/Los_Angeles",
    "california": "America/Los_Angeles",
    "la": "America/Los_Angeles",
    "los-angeles": "America/Los_Angeles",
}

_PISTAS_TEXTO: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(patron, re.I), zona)
    for patron, zona in (
        # España · Canarias (antes que España general)
        (r"\b(canarias|tenerife|gran\s+canaria|las\s+palmas|lanzarote|fuerteventura|arona|adeje)\b", "Atlantic/Canary"),
        # España peninsular y Baleares
        (r"\b(madrid|barcelona|valencia|sevilla|zaragoza|bilbao|malaga|marbella|estepona|"
         r"costa\s+del\s+sol|costa\s+blanca|alicante|mallorca|ibiza|murcia|granada|cadiz|"
         r"cordoba\s+espana|valladolid|vigo|gijon|coruna|san\s+sebastian|donostia)\b", "Europe/Madrid"),
        # EE. UU. · Pacífico
        (r"\b(los\s+angeles|san\s+diego|san\s+francisco|san\s+jose|sacramento|fresno|"
         r"irvine|anaheim|long\s+beach|oakland|california|seattle|portland|las\s+vegas)\b", "America/Los_Angeles"),
        # EE. UU. · Arizona (sin cambio de hora de verano)
        (r"\b(phoenix|scottsdale|tucson|mesa|chandler|arizona)\b", "America/Phoenix"),
        # EE. UU. · Montaña
        (r"\b(denver|boulder|colorado\s+springs|colorado|salt\s+lake|utah|albuquerque|el\s+paso)\b", "America/Denver"),
        # EE. UU. · Centro (Texas, Illinois, etc.)
        (r"\b(houston|dallas|austin|san\s+antonio|fort\s+worth|plano|irving|katy|frisco|"
         r"mcallen|laredo|brownsville|texas|chicago|nashville|new\s+orleans)\b", "America/Chicago"),
        # EE. UU. · Este (Florida, NY, etc.)
        (r"\b(miami|doral|hialeah|coral\s+gables|kendall|homestead|aventura|fort\s+lauderdale|"
         r"west\s+palm\s+beach|boca\s+raton|orlando|kissimmee|tampa|jacksonville|naples|"
         r"florida|new\s+york|brooklyn|queens|newark|jersey\s+city|atlanta|boston|charlotte)\b", "America/New_York"),
    )
)

# Códigos de área NANP (+1) frecuentes cuando el nicho no nombra ciudad
_AREAS_US_PACIFICO = frozenset({"213", "310", "323", "424", "619", "714", "818", "949", "415", "510", "408", "206", "702"})
_AREAS_US_CENTRO = frozenset({"214", "469", "972", "713", "281", "832", "346", "512", "737", "210", "817", "682", "956", "312", "773"})
_AREAS_US_ARIZONA = frozenset({"480", "602", "623", "520"})


def _plano(texto: str | None) -> str:
    limpio = unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode()
    return " ".join(limpio.lower().split())


def normalizar_zona(valor: str | None) -> str | None:
    """Convierte un alias ('madrid', 'texas') o nombre IANA a un IANA válido."""
    if not valor:
        return None
    limpio = valor.strip()
    clave = _plano(limpio).replace(" ", "-")
    if clave in ALIAS_ZONA:
        return ALIAS_ZONA[clave]
    try:
        ZoneInfo(limpio)
        return limpio
    except Exception:  # noqa: BLE001
        return None


def zona_de(lead: Lead, pais_default: str | None = None) -> str:
    """Devuelve el huso IANA del prospecto a partir de su ficha, ciudad, teléfono o país."""
    explicita = normalizar_zona(getattr(lead, "zona_horaria", None))
    if explicita:
        return explicita

    texto = f"{_plano(lead.nicho)} {_plano(lead.direccion)}"
    for patron, zona in _PISTAS_TEXTO:
        if patron.search(texto):
            return zona

    digitos = re.sub(r"\D", "", lead.telefono or "")
    if digitos.startswith("34") and len(digitos) == 11:
        if digitos[2:5] in {"922", "928", "822", "828"}:
            return "Atlantic/Canary"
        return "Europe/Madrid"
    if digitos.startswith("1") and len(digitos) == 11:
        area = digitos[1:4]
        if area in _AREAS_US_PACIFICO:
            return "America/Los_Angeles"
        if area in _AREAS_US_CENTRO:
            return "America/Chicago"
        if area in _AREAS_US_ARIZONA:
            return "America/Phoenix"
        return "America/New_York"
    if digitos.startswith("54"):
        return ZONA_ARGENTINA

    dom = registrable_domain(lead.url)
    if dom.endswith(".es"):
        return "Europe/Madrid"
    if dom.endswith(".ar"):
        return ZONA_ARGENTINA

    pais = (pais_default or PAIS or "ar").lower()
    return _TZ_POR_PAIS.get(pais, ZONA_ARGENTINA)


def coincide_zona(lead: Lead, filtro: str | None, pais_default: str | None = None) -> bool:
    """True si el lead pertenece al huso pedido (acepta alias como 'madrid' o 'texas')."""
    if not filtro:
        return True
    zona_lead = zona_de(lead, pais_default)
    canonica = normalizar_zona(filtro)
    if canonica:
        return zona_lead == canonica
    buscado = _plano(filtro)
    etiqueta = _plano(ETIQUETAS_ZONA.get(zona_lead, ""))
    return buscado in zona_lead.lower() or buscado in etiqueta


def estado_zona(
    zona_iana: str,
    start_h: int = 9,
    end_h: int = 19,
    skip_weekends: bool = True,
    momento: datetime | None = None,
) -> dict[str, object]:
    """Calcula la hora actual en `zona_iana`, si está abierta la ventana y su equivalente en ARG."""
    tz_dest = ZoneInfo(zona_iana)
    tz_arg = ZoneInfo(ZONA_ARGENTINA)
    base = momento or datetime.now(tz_arg)
    ahora_dest = base.astimezone(tz_dest)
    ahora_arg = base.astimezone(tz_arg)

    off_dest = (ahora_dest.utcoffset() or timedelta(0)).total_seconds() / 3600
    off_arg = (ahora_arg.utcoffset() or timedelta(0)).total_seconds() / 3600
    dif_h = off_dest - off_arg

    apertura_dest = ahora_dest.replace(hour=start_h, minute=0, second=0, microsecond=0)
    cierre_dest = ahora_dest.replace(hour=end_h, minute=0, second=0, microsecond=0)
    apertura_arg = apertura_dest.astimezone(tz_arg)
    cierre_arg = cierre_dest.astimezone(tz_arg)

    def _habil(m: datetime) -> bool:
        if skip_weekends and m.weekday() >= 5:
            return False
        return time(start_h, 0) <= m.time() < time(end_h, 0)

    abierta = _habil(ahora_dest)
    proxima_arg = None
    if not abierta:
        cursor = ahora_dest.replace(minute=0, second=0, microsecond=0)
        if cursor <= ahora_dest:
            cursor += timedelta(hours=1)
        for _ in range(24 * 8):
            if _habil(cursor):
                break
            cursor += timedelta(hours=1)
        loc = cursor.astimezone(tz_arg)
        if loc.date() == ahora_arg.date():
            dia = "hoy"
        elif loc.date() == ahora_arg.date() + timedelta(days=1):
            dia = "mañana"
        else:
            dia = loc.strftime("el %d/%m")
        proxima_arg = f"{dia} a las {loc:%H:%M} ARG"

    signo = "+" if dif_h >= 0 else ""
    dif_txt = f"{signo}{int(dif_h)}h" if dif_h == int(dif_h) else f"{signo}{dif_h:.1f}h"
    return {
        "zona": zona_iana,
        "etiqueta": ETIQUETAS_ZONA.get(zona_iana, zona_iana),
        "hora_destino": ahora_dest.strftime("%H:%M"),
        "hora_arg": ahora_arg.strftime("%H:%M"),
        "diferencia": dif_txt,
        "ventana_destino": f"{start_h:02d}:00–{end_h:02d}:00",
        "ventana_arg": f"{apertura_arg:%H:%M}–{cierre_arg:%H:%M} ARG",
        "en_ventana": abierta,
        "proxima_arg": proxima_arg,
    }
