"""Calificación de potencial comercial y filtrado de corporaciones/franquicias.

El score técnico (`audit/rules.py`) mide cuánto pierde la web actual. Pero dos
negocios con la misma web rota no valen lo mismo comercialmente:

  · En una franquicia internacional o promotora cotizada en bolsa (RE/MAX,
    Century 21, Tecnocasa, AEDAS Homes, Lennar...) la web viene impuesta por la
    central o por un departamento de sistemas propio: no hay decisor accesible.
  · Un negocio con 2,3★ o 3 reseñas rara vez tiene flujo de caja para invertir.
  · Una firma de 4.000 reseñas suele operar con agencia y call center.
  · Los cierres reales del proyecto (4,9★ con 117 reseñas; 5,0★ con 414 reseñas)
    se concentraron en negocios independientes con reputación alta (≥ 4,8★),
    volumen medio de reseñas donde todavía atiende el socio/dueño y ticket alto
    por cliente nuevo.

Este módulo mantiene intacto `audit.score` (invariante del sistema) y aporta:
  1. `es_corporacion_o_franquicia` / `motivo_descarte_minado` para limpiar Maps.
  2. `potencial_comercial` (0-100) para elegir los mejores candidatos antes de
     cortar en `max_leads` o `--limite`.
  3. `prioridad_oportunidad` (0-100) para ordenar el informe y `status`
     combinando urgencia técnica + encaje comercial.
"""
from __future__ import annotations

import re
import unicodedata

from .compose.emprendimiento import es_emprendimiento, oportunidad as oportunidad_emprendimiento
from .compose.lexicon import GENERICO, rubro_de
from .config import MiningSettings
from .models import Lead
from .utils import domain_of, is_platform_profile, registrable_domain


def _plano(texto: str | None) -> str:
    limpio = unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode()
    return " ".join(limpio.lower().split())


# Dominios corporativos de franquicias inmobiliarias, grandes promotoras
# cotizadas, cadenas sanitarias/legales y portales transaccionales.
_DOMINIOS_CORPORATIVOS: dict[str, str] = {
    # Franquicias y redes inmobiliarias globales / ES / AR / US
    "remax.com": "RE/MAX",
    "remax.com.ar": "RE/MAX",
    "remax.es": "RE/MAX",
    "century21.com": "Century 21",
    "century21.com.ar": "Century 21",
    "century21.es": "Century 21",
    "century21global.com": "Century 21",
    "coldwellbanker.com": "Coldwell Banker",
    "coldwellbanker.com.ar": "Coldwell Banker",
    "coldwellbanker.es": "Coldwell Banker",
    "kw.com": "Keller Williams",
    "kwespana.es": "Keller Williams",
    "kellerwilliams.com": "Keller Williams",
    "engelvoelkers.com": "Engel & Völkers",
    "sothebysrealty.com": "Sotheby's Realty",
    "exprealty.com": "eXp Realty",
    "compass.com": "Compass",
    "bhhs.com": "Berkshire Hathaway HS",
    "weichert.com": "Weichert",
    "tecnocasa.es": "Tecnocasa",
    "tecnocasa.com": "Tecnocasa",
    "redpiso.es": "Redpiso",
    "donpiso.com": "Donpiso",
    "gilmar.es": "Gilmar",
    "lookandfind.es": "Look & Find",
    "alfainmo.com": "Alfa Inmobiliaria",
    "housfy.com": "Housfy",
    "housell.com": "Housell",
    "clicpiso.com": "Clicpiso",
    "lucasfox.com": "Lucas Fox",
    "lucasfox.es": "Lucas Fox",
    "savills.es": "Savills",
    "savills.com": "Savills",
    "cbre.es": "CBRE",
    "cbre.com": "CBRE",
    "jll.es": "JLL",
    "jll.com": "JLL",
    "cushmanwakefield.com": "Cushman & Wakefield",
    "knightfrank.com": "Knight Frank",
    "knightfrank.es": "Knight Frank",
    # Grandes promotoras / homebuilders cotizadas (España y EE. UU.)
    "aedashomes.com": "AEDAS Homes",
    "neinorhomes.com": "Neinor Homes",
    "metrovacesa.com": "Metrovacesa",
    "viacelere.com": "Vía Célere",
    "culmia.com": "Culmia",
    "kronoshomes.com": "Kronos Homes",
    "habitatinmobiliaria.com": "Habitat Inmobiliaria",
    "grupoamenabar.com": "Amenabar",
    "amenabarpromociones.com": "Amenabar",
    "pryconsa.es": "Pryconsa",
    "acciona-inmobiliaria.es": "Acciona",
    "acciona.com": "Acciona",
    "taylorwimpey.es": "Taylor Wimpey",
    "taylorwimpey.co.uk": "Taylor Wimpey",
    "insur.es": "Grupo Insur",
    "grupoinsur.com": "Grupo Insur",
    "realia.es": "Realia",
    "hercesa.com": "Hercesa",
    "gestilar.com": "Gestilar",
    "lennar.com": "Lennar",
    "drhorton.com": "D.R. Horton",
    "pulte.com": "PulteGroup",
    "pultegroupinc.com": "PulteGroup",
    "tollbrothers.com": "Toll Brothers",
    "kbhome.com": "KB Home",
    "meritagehomes.com": "Meritage Homes",
    "taylormorrison.com": "Taylor Morrison",
    "ryanhomes.com": "Ryan Homes",
    "mattamyhomes.com": "Mattamy Homes",
    "sheahomes.com": "Shea Homes",
    "centex.com": "Centex",
    "beazer.com": "Beazer Homes",
    "khov.com": "K. Hovnanian",
    "mintousa.com": "Minto",
    "glhomes.com": "GL Homes",
    "relatedgroup.com": "Related Group",
    # Cadenas dentales, médicas y legales masivas
    "sanitas.es": "Sanitas",
    "quironsalud.com": "Quirónsalud",
    "adeslasdental.es": "Adeslas",
    "vitaldent.com": "Vitaldent",
    "smile2impress.com": "Impress",
    "vivanta.es": "Vivanta",
    "aspendental.com": "Aspen Dental",
    "heartland.com": "Heartland Dental",
    "westerndental.com": "Western Dental",
    "forthepeople.com": "Morgan & Morgan",
    "morganandmorgan.com": "Morgan & Morgan",
    "legalzoom.com": "LegalZoom",
    "arriagaasociados.com": "Arriaga Asociados",
}

_PATRONES_CORPORATIVOS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(patron, re.I), marca)
    for patron, marca in (
        (r"\bre\s*/?\s*max\b", "RE/MAX"),
        (r"\bcentury\s*21\b", "Century 21"),
        (r"\bcoldwell\s+banker\b", "Coldwell Banker"),
        (r"\bkeller\s+williams\b", "Keller Williams"),
        (r"\bengel\s*(?:&|y|and)\s*volkers\b", "Engel & Völkers"),
        (r"\bsotheby'?s\b", "Sotheby's Realty"),
        (r"\bexp\s+realty\b", "eXp Realty"),
        (r"\bberkshire\s+hathaway\b", "Berkshire Hathaway"),
        (r"\btecnocasa\b", "Tecnocasa"),
        (r"\bredpiso\b", "Redpiso"),
        (r"\bdonpiso\b", "Donpiso"),
        (r"\bgilmar\b", "Gilmar"),
        (r"\blook\s*(?:&|y|and)\s*find\b", "Look & Find"),
        (r"\balfa\s+inmobiliaria\b", "Alfa Inmobiliaria"),
        (r"\bhousfy\b", "Housfy"),
        (r"\bhousell\b", "Housell"),
        (r"\bsavills\b", "Savills"),
        (r"\bcbre\b", "CBRE"),
        (r"\bcushman\s*(?:&|y|and)?\s*wakefield\b", "Cushman & Wakefield"),
        (r"\bknight\s+frank\b", "Knight Frank"),
        (r"\blucas\s+fox\b", "Lucas Fox"),
        (r"\baedas\s+homes\b", "AEDAS Homes"),
        (r"\bneinor(?:\s+homes)?\b", "Neinor Homes"),
        (r"\bmetrovacesa\b", "Metrovacesa"),
        (r"\bvia\s+celere\b", "Vía Célere"),
        (r"\bculmia\b", "Culmia"),
        (r"\bkronos\s+homes\b", "Kronos Homes"),
        (r"\bhabitat\s+inmobiliaria\b", "Habitat Inmobiliaria"),
        (r"\b(?:grupo\s+)?amenabar\b", "Amenabar"),
        (r"\bpryconsa\b", "Pryconsa"),
        (r"\bacciona\s+inmobiliaria\b", "Acciona"),
        (r"\btaylor\s+wimpey\b", "Taylor Wimpey"),
        (r"\bgestilar\b", "Gestilar"),
        (r"\blennar\b", "Lennar"),
        (r"\bd\.?\s*r\.?\s*horton\b", "D.R. Horton"),
        (r"\bpulte(?:\s+homes|\s+group)?\b", "PulteGroup"),
        (r"\btoll\s+brothers\b", "Toll Brothers"),
        (r"\bkb\s+home\b", "KB Home"),
        (r"\bmeritage\s+homes\b", "Meritage Homes"),
        (r"\btaylor\s+morrison\b", "Taylor Morrison"),
        (r"\bryan\s+homes\b", "Ryan Homes"),
        (r"\bgl\s+homes\b", "GL Homes"),
        (r"\brelated\s+group\b", "Related Group"),
        (r"\bsanitas\b", "Sanitas"),
        (r"\bquironsalud\b", "Quirónsalud"),
        (r"\bvitaldent\b", "Vitaldent"),
        (r"\badeslas\b", "Adeslas"),
        (r"\baspen\s+dental\b", "Aspen Dental"),
        (r"\bmorgan\s*(?:&|and)\s*morgan\b", "Morgan & Morgan"),
        (r"\barriaga\s+asociados\b", "Arriaga Asociados"),
        # Franquicias gastronómicas, automotrices y de lunas/servicios masivos
        (r"\b(?:mcdonald'?s|burger\s+king|telepizza|domino'?s|starbucks|subway|kfc|taco\s+bell|wendy'?s|papa\s+john'?s|rodilla|100\s+montaditos|goiko|vips|tagliatella|foster'?s\s+hollywood)\b", "franquicia gastronómica"),
        (r"\b(?:carglass|safelite|guardian\s+express|cristalbox|ralarsa|norauto|feu\s*vert|midas|euromaster|aurgi|jiffy\s+lube|meineke|pep\s+boys|maaco|caliber\s+collision|autozone|o'?reilly\s+auto)\b", "cadena automotriz/cristalería"),
        (r"\b(?:servpro|roto[\s-]?rooter|two\s+men\s+and\s+a\s+truck|u[\s-]?haul|public\s+storage|pods)\b", "franquicia de servicios"),
        # Organismos públicos, colegios profesionales y universidades
        (r"\bayuntamiento\s+de\b", "organismo público"),
        (r"\bministerio\s+de\b", "organismo público"),
        (r"\bmunicipalidad\s+de\b", "organismo público"),
        (r"\bcolegio\s+oficial\b", "colegio profesional"),
        (r"\bjuzgado\b", "organismo judicial"),
        (r"\bconsulado\b", "organismo diplomático"),
        (r"\bembajada\b", "organismo diplomático"),
    )
)

_RUBROS_ALTO_TICKET = frozenset({
    "promotoras",
    "desarrolladoras",
    "loteos",
    "despachos de inmigración",
    "alojamientos vacacionales",
    "inmobiliarias",
    "estudios jurídicos",
    "consultorios de odontología",
    "centros de estética",
    "reformas",
})


def es_corporacion_o_franquicia(
    nombre: str | None,
    url: str | None = None,
    email: str | None = None,
) -> str | None:
    """Devuelve la marca/motivo si es cadena, gran corporación u organismo público."""
    for candidato_url in (url, f"https://{email.split('@', 1)[1]}" if email and "@" in email else None):
        host = domain_of(candidato_url)
        if not host:
            continue
        if re.search(r"\.(?:gob|gov|edu|mil)(?:\.[a-z]{2})?$", host):
            return "dominio institucional"
        reg = registrable_domain(candidato_url)
        if reg in _DOMINIOS_CORPORATIVOS:
            return _DOMINIOS_CORPORATIVOS[reg]
        if host in _DOMINIOS_CORPORATIVOS:
            return _DOMINIOS_CORPORATIVOS[host]

    texto = _plano(nombre)
    if not texto:
        return None
    for patron, marca in _PATRONES_CORPORATIVOS:
        if patron.search(texto):
            return marca
    return None


def motivo_descarte_minado(lead: Lead, cfg: MiningSettings) -> str | None:
    """Razón objetiva para excluir un resultado crudo de Maps, o None si sirve.

    Si `rating` o `resenas` son `None` (tarjetas sintéticas de test o promociones
    recién abiertas sin reseñas todavía), los umbrales numéricos no descartan.
    """
    if getattr(cfg, "skip_franchises", True):
        marca = es_corporacion_o_franquicia(lead.nombre, lead.url, lead.email)
        if marca:
            return f"corporación o franquicia ({marca})"

    min_rating = getattr(cfg, "min_rating", 0.0) or 0.0
    if min_rating > 0 and lead.rating is not None and lead.rating < min_rating:
        return f"rating {lead.rating:.1f} menor a {min_rating:.1f}"

    min_reviews = getattr(cfg, "min_reviews", 0) or 0
    if min_reviews > 0 and lead.resenas is not None and lead.resenas < min_reviews:
        return f"{lead.resenas} reseñas (mínimo {min_reviews})"

    max_reviews = getattr(cfg, "max_reviews", 0) or 0
    if max_reviews > 0 and lead.resenas is not None and lead.resenas > max_reviews:
        return f"{lead.resenas} reseñas (supera tope {max_reviews})"

    return None


def potencial_comercial(lead: Lead) -> int:
    """Puntaje 0-100 de atractivo comercial del negocio (independiente del score web).

    Premia el perfil donde más se cierran ventas:
      · Reputación alta en Maps (≥ 4,8★ multiplica la tasa de respuesta).
      · Volumen pyme consolidado (negocio que factura, pero atiende quien decide).
      · Ausencia de web propia o constructor precario en negocios con tracción real.
      · Rubro donde un solo cliente nuevo amortiza la web entera.
    """
    if es_corporacion_o_franquicia(lead.nombre, lead.url, lead.email):
        return 0

    puntos = 0

    # 1. Reputación (0-32)
    r = lead.rating
    if r is None:
        puntos += 8
    elif r >= 4.8:
        puntos += 32
    elif r >= 4.6:
        puntos += 22
    elif r >= 4.4:
        puntos += 12

    # 2. Escala de reseñas: solvencia sin estructura corporativa (0-30)
    n = lead.resenas
    if es_emprendimiento(lead):
        # Una promotora o desarrolladora boutique acumula menos reseñas que un comercio.
        if n is None:
            puntos += 12
        elif 12 <= n <= 250:
            puntos += 30
        elif 5 <= n < 12 or 250 < n <= 500:
            puntos += 22
        elif n > 500:
            puntos += 8
        else:
            puntos += 6
    else:
        if n is None:
            puntos += 8
        elif 80 <= n <= 450:
            puntos += 30
        elif 35 <= n < 80:
            puntos += 24
        elif 450 < n <= 750:
            puntos += 18
        elif 15 <= n < 35:
            puntos += 15
        elif 5 <= n < 15:
            puntos += 8
        elif n > 750:
            puntos += 6

    # 3. Señal temprana de oportunidad web (0-23)
    tiene_traccion = (n or 0) >= 5 or (r or 0.0) >= 4.5
    if not lead.url:
        if tiene_traccion:
            puntos += 23
    elif is_platform_profile(lead.url):
        puntos += 18
    elif lead.url.startswith("http://"):
        puntos += 15
    elif es_emprendimiento(lead):
        puntos += 14

    # 4. Ticket del rubro (0-10)
    rubro = rubro_de(lead.nicho, lead.nombre)
    if rubro.plural in _RUBROS_ALTO_TICKET:
        puntos += 10
    elif rubro != GENERICO:
        puntos += 5

    # 5. Canal directo disponible (0-5)
    if lead.whatsapp_verificado or lead.email or (lead.telefono and tiene_traccion):
        puntos += 5

    return min(100, puntos)


def prioridad_oportunidad(lead: Lead) -> int:
    """Índice combinado 0-100 post-auditoría para ordenar `status` e `informe.html`.

    No modifica `lead.audit.score`: cruza el dolor técnico medido (55 %) con el
    potencial comercial del negocio (45 %), reconociendo también las vidrieras de
    promotoras/desarrolladoras (Spec 013) cuyo score técnico es bajo porque su web
    carga bien aunque no muestre disponibilidad por unidad.
    """
    comercial = potencial_comercial(lead)
    if not lead.audit:
        return comercial

    es_vidriera = oportunidad_emprendimiento(lead)
    tecnico = max(lead.audit.score, 68) if es_vidriera else lead.audit.score

    # Un sitio sano que tampoco es vidriera de emprendimiento no debe quedar por
    # encima de oportunidades accionables solo por tener muchas reseñas.
    if tecnico < 28 and not es_vidriera:
        return min(35, round(tecnico * 0.5 + comercial * 0.3))

    base = round(tecnico * 0.55 + comercial * 0.45)
    if lead.whatsapp_verificado or lead.contactable:
        base += 4
    return min(100, base)


def resumen_reputacion(lead: Lead) -> str:
    """Texto breve para tablas e informes: '4,9★ (142)' o vacío si no hay datos."""
    partes: list[str] = []
    if lead.rating is not None:
        partes.append(f"{lead.rating:.1f}".replace(".", ",") + "★")
    if lead.resenas is not None:
        partes.append(f"{lead.resenas} reseñas")
    return " · ".join(partes)
