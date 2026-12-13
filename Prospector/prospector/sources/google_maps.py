"""Minado de Google Maps con Scrapling (navegador sigiloso).

Maps es la mejor fuente para esta tesis: da negocios reales, con nombre y
teléfono, y —lo más valioso— delata a los que NO tienen web. Ese es el
prospecto perfecto: no hay nada que criticar, hay todo que construir.
"""
from __future__ import annotations

import asyncio
import re
from typing import Any
from urllib.parse import quote_plus, urlparse

from ..calificacion import (
    es_corporacion_o_franquicia,
    motivo_descarte_minado,
    potencial_comercial,
)
from ..config import MiningSettings
from ..logging_setup import get_logger
from ..models import Lead
from ..utils import clean_phone, is_directory, normalize_url

log = get_logger("maps")

MAPS_URL = "https://www.google.com/maps/search/{query}?hl={lang}"

# El scroll del panel de resultados: Maps carga por lotes al hacer scroll.
_SCROLL_JS = """
async ([maxScrolls]) => {
  const sleep = (ms) => new Promise(r => setTimeout(r, ms));
  const feed = document.querySelector('div[role="feed"]')
             || document.querySelector('div[aria-label][role="region"]');
  if (!feed) return 0;
  let previous = -1, stable = 0;
  for (let i = 0; i < maxScrolls; i++) {
    feed.scrollTo(0, feed.scrollHeight);
    await sleep(1400 + Math.random() * 900);
    const count = feed.querySelectorAll('a[href*="/maps/place/"]').length;
    if (count === previous) { stable++; if (stable >= 2) break; } else { stable = 0; }
    previous = count;
  }
  return previous;
}
"""

_CONSENT_SELECTORS = (
    'button[aria-label*="Aceptar todo"]',
    'button[aria-label*="Accept all"]',
    'form[action*="consent"] button',
    'button:has-text("Aceptar todo")',
    'button:has-text("Accept all")',
    'button[jsname="b3VHJd"]',   # botón "Aceptar todo" del muro de consentimiento de Google
)


def _make_page_action(cfg: MiningSettings):
    async def page_action(page):
        # 1. Muro de consentimiento (aparece según país/IP).
        for selector in _CONSENT_SELECTORS:
            try:
                boton = await page.query_selector(selector)
                if boton:
                    await boton.click()
                    await page.wait_for_timeout(1500)
                    break
            except Exception:  # noqa: BLE001 - el consentimiento es best effort
                continue
        # 2. Esperar al panel de resultados y desplegar todos los lotes.
        try:
            await page.wait_for_selector('a[href*="/maps/place/"]', timeout=cfg.nav_timeout_ms)
        except Exception:
            log.warning("Maps no devolvió tarjetas de resultado para esta consulta")
            return page
        await page.evaluate(_SCROLL_JS, [cfg.max_scrolls])
        await page.wait_for_timeout(800)
        return page

    return page_action


def _first(node, *selectors: str) -> str | None:
    for selector in selectors:
        try:
            value = node.css(selector).first
        except Exception:  # noqa: BLE001 - selector no soportado, probamos el siguiente
            continue
        if value is None:
            continue
        text = value if isinstance(value, str) else getattr(value, "text", None)
        text = (str(text) if text is not None else "").strip()
        if text:
            return text
    return None


def _web_de_ficha(pagina) -> str | None:
    return _first(pagina, 'a[data-item-id="authority"]::attr(href)')


def _telefono_de_ficha(pagina) -> str | None:
    item_id = _first(pagina, 'button[data-item-id^="phone:tel:"]::attr(data-item-id)')
    if item_id and "phone:tel:" in item_id:
        tel = clean_phone(item_id.split("phone:tel:", 1)[1])
        if tel:
            return tel
    bruto = _first(pagina, 'button[data-item-id^="phone:tel:"]::text')
    return clean_phone(bruto) if bruto else None


def _parse_card(card, nicho: str) -> Lead | None:
    """Extrae un lead de una tarjeta del panel de resultados.

    El nombre se busca en varias fuentes porque Google no expone siempre la
    misma: el más fiable es el aria-label del propio enlace (lo lee un lector
    de pantalla, así que Google lo mantiene), pero se cae a su texto visible
    y a un par de clases alternativas por si esa etiqueta falta.
    """
    try:
        anchor = card.css('a[href*="/maps/place/"]').first
    except Exception:  # noqa: BLE001
        anchor = None
    if anchor is None:
        return None

    nombre = (anchor.attrib.get("aria-label") or "").strip()
    if not nombre:
        nombre = _first(
            card,
            "span.xxVWCe::text", "div.qBF1Pd::text", "div.fontHeadlineSmall::text",
        ) or ""
    if not nombre:
        texto_ancla = getattr(anchor, "text", None)
        nombre = (str(texto_ancla).strip() if texto_ancla else "")
    if not nombre:
        log.debug("Tarjeta sin nombre extraíble (posible cambio de layout de Maps): %s",
                   (anchor.attrib.get("href") or "")[:120])
        return None

    place_url = anchor.attrib.get("href")

    # La web del negocio es el único enlace de la tarjeta que no apunta a Google.
    website = None
    try:
        hrefs = [a.attrib.get("href", "") for a in card.css("a[href]")]
    except Exception:  # noqa: BLE001
        hrefs = []
    for href in hrefs:
        if not href or href.startswith("/"):
            continue
        host = urlparse(href).netloc.lower()
        if "google." in host or "gstatic" in host or not host:
            continue
        website = href
        break

    texto = " ".join((card.get_all_text() or "").split()) if hasattr(card, "get_all_text") else ""
    rating, resenas = None, None
    # El rating es más fiable por el aria-label de su propio span ("4,5 estrellas")
    # que por regex sobre el texto: Maps no siempre muestra el nº de reseñas al
    # lado, así que exigir ambos juntos (como antes) perdía el rating igual.
    try:
        estrellas = card.css('span[aria-label*="estrella"], span[aria-label*="star"]').first
    except Exception:  # noqa: BLE001
        estrellas = None
    rating_match = None
    estrellas_label = ""
    if estrellas is not None:
        estrellas_label = estrellas.attrib.get("aria-label") or ""
        rating_match = re.search(r"([0-5][.,]\d)", estrellas_label)
    if not rating_match:
        rating_match = re.search(r"([0-5][.,]\d)\s*(?:\(|estrellas|stars|$)", texto)
    if rating_match:
        rating = float(rating_match.group(1).replace(",", "."))

    resenas_match = re.search(r"\(([\d.,]+)\)", texto)
    if not resenas_match and estrellas_label:
        resenas_match = re.search(
            r"([\d.,]+)\s*(?:reseñas?|resenas?|reviews?|opiniones?)", estrellas_label, re.I
        )
    if resenas_match:
        try:
            resenas = int(re.sub(r"\D", "", resenas_match.group(1)))
        except ValueError:
            resenas = None

    telefono = None
    phone_match = re.search(r"(\+?\d[\d\s\-().]{7,17}\d)", texto)
    if phone_match:
        telefono = clean_phone(phone_match.group(1))

    website_norm = normalize_url(website)
    if website_norm and is_directory(website_norm):
        # Su "web" es una ficha de directorio: cuenta como no tener web propia.
        website_norm = None

    lead = Lead(
        nombre=nombre,
        url=website_norm,
        telefono=telefono,
        rating=rating,
        resenas=resenas,
        nicho=nicho,
        fuente="google_maps",
    )
    lead.direccion = None
    if place_url:
        lead.categoria = None
    return lead


def _dedupe(leads: list[Lead]) -> list[Lead]:
    vistos: dict[str, Lead] = {}
    for lead in leads:
        if lead.id not in vistos:
            vistos[lead.id] = lead
    return list(vistos.values())


async def mine_google_maps(
    query: str,
    cfg: MiningSettings,
    lang: str | None = None,
) -> list[Lead]:
    """Devuelve los negocios que Google Maps lista para la consulta dada."""
    from scrapling.fetchers import AsyncStealthySession  # import perezoso: arranque rápido

    idioma = lang or getattr(cfg, "maps_lang", "es")
    url = MAPS_URL.format(query=quote_plus(query), lang=idioma)
    log.info("Minando Google Maps: %s", query)

    async with AsyncStealthySession(
        headless=cfg.headless,
        humanize=True,
        disable_resources=False,
        os_randomize=True,
    ) as session:
        try:
            page = await session.fetch(
                url,
                timeout=cfg.nav_timeout_ms,
                network_idle=False,
                load_dom=True,
                page_action=_make_page_action(cfg),
            )
        except Exception as exc:  # noqa: BLE001 - Maps puede bloquear o expirar
            log.error("Falló la carga de Google Maps: %s", exc)
            return []

        def _extraer_tarjetas(doc) -> list[Any]:
            # Primero las tarjetas reales (`div.Nv2PK`): `div[role="feed"] > div`
            # incluye separadores y avisos del listado que inflaban falsos descartes.
            for selector in ('div[role="feed"] div.Nv2PK', "div.Nv2PK", 'div[role="feed"] > div'):
                try:
                    encontradas = list(doc.css(selector))
                except Exception:  # noqa: BLE001
                    encontradas = []
                if encontradas:
                    return encontradas
            return []

        tarjetas = _extraer_tarjetas(page)
        url_final = str(getattr(page, "url", "") or "")
        if not tarjetas and "/maps/place/" in url_final:
            # Consultas en singular (p. ej. "promotora obra nueva Marbella") a veces
            # redirigen directo a 1 ficha puntual en lugar de abrir el listado.
            sufijo = "companies" if idioma == "en" else "empresas"
            url_lista = MAPS_URL.format(query=quote_plus(f"{query} {sufijo}"), lang=idioma)
            log.info("Maps abrió una ficha única; reintentando listado con «%s %s»", query, sufijo)
            try:
                page = await session.fetch(
                    url_lista,
                    timeout=cfg.nav_timeout_ms,
                    network_idle=False,
                    load_dom=True,
                    page_action=_make_page_action(cfg),
                )
                tarjetas = _extraer_tarjetas(page)
            except Exception as exc:  # noqa: BLE001
                log.warning("Falló el reintento de listado en Maps: %s", exc)

        if not tarjetas:
            log.warning(
                "Sin tarjetas parseables (Maps cambió el layout, hubo bloqueo por "
                "bot, o quedó atascado en el muro de consentimiento)"
            )
            return []

        leads = []
        fichas = {}
        for card in tarjetas:
            lead = _parse_card(card, query)
            if lead:
                leads.append(lead)
                anchor = card.css('a[href*="/maps/place/"]').first
                if anchor is not None:
                    fichas.setdefault(lead.id, anchor.attrib.get("href"))

        descartadas = len(tarjetas) - len(leads)
        if tarjetas and descartadas / len(tarjetas) > 0.3:
            log.warning(
                "%d de %d tarjetas se descartaron sin nombre extraíble: revisar si "
                "Maps cambió el layout (activa --visible para inspeccionar)",
                descartadas, len(tarjetas),
            )

        unicos = _dedupe(leads)
        filtrados: list[Lead] = []
        descartes_calidad: dict[str, int] = {}
        for lead in unicos:
            motivo = motivo_descarte_minado(lead, cfg)
            if motivo:
                clave = motivo.split(" (")[0]
                descartes_calidad[clave] = descartes_calidad.get(clave, 0) + 1
                continue
            filtrados.append(lead)

        if descartes_calidad:
            detalle_desc = ", ".join(
                f"{v} por {k}"
                for k, v in sorted(descartes_calidad.items(), key=lambda par: -par[1])
            )
            log.info(
                "Maps: filtrados %d resultados de bajo potencial (%s)",
                sum(descartes_calidad.values()),
                detalle_desc,
            )

        # Orden estable por potencial comercial ANTES de cortar en max_leads:
        # prioriza ≥4,8★, volumen pyme consolidado y negocios sin web.
        filtrados.sort(key=lambda l: -potencial_comercial(l))
        cola = list(filtrados[: cfg.max_leads])
        reserva = list(filtrados[cfg.max_leads :])

        finales: list[Lead] = []
        idx = 0
        while idx < len(cola):
            lead = cola[idx]
            idx += 1
            ficha_url = fichas.get(lead.id)
            if not lead.url and ficha_url:
                try:
                    ficha = await session.fetch(
                        ficha_url, timeout=cfg.nav_timeout_ms, network_idle=False, load_dom=True,
                    )
                    website = normalize_url(_web_de_ficha(ficha))
                    if website and not is_directory(website):
                        if getattr(cfg, "skip_franchises", True):
                            marca = es_corporacion_o_franquicia(lead.nombre, website)
                            if marca:
                                log.info(
                                    "Maps: descartada corporación/franquicia al abrir ficha (%s → %s)",
                                    lead.nombre, marca,
                                )
                                if reserva:
                                    cola.append(reserva.pop(0))
                                continue
                        lead.url, lead.tiene_web = website, True
                    # El de la ficha gana siempre: sale del `data-item-id`
                    # del botón, no de una regex sobre el texto de la tarjeta.
                    # Esa regex pegaba dígitos de la dirección delante del
                    # número (4201150646564 por 11 5064-6564) y dejó 203 leads
                    # de Argentina sin WhatsApp ni mail en la cola de la app.
                    tel_ficha = _telefono_de_ficha(ficha)
                    if tel_ficha:
                        lead.telefono = tel_ficha
                except Exception as exc:  # una ficha fallida no corta la tanda
                    log.warning("No se pudo leer la web de una ficha de Maps: %s", exc)
                else:
                    from ..config import settings
                    if not lead.url and (not lead.telefono or settings.whatsapp.country_code == "1"):
                        # En EEUU, sin web tampoco hay mail ni enlace wa.me, y
                        # el número de Maps de una oficina chica es la línea
                        # del local: de 10 gestorías de Hialeah sin web solo 2
                        # tenían WhatsApp (27/11/2026). Y el plan NANP no
                        # distingue fijo de celular para descartarlos antes.
                        # Ficha leída y sin web ni teléfono: no hay a quién
                        # escribirle. En España eran 59 de 154 leads (sobre
                        # todo apartamentos turísticos de Booking/Airbnb y
                        # proyectos de promotoras, con solo la dirección), que
                        # ocupaban lugar en la tanda sin poder contactarse.
                        log.info("Maps: descartado sin web ni canal (%s)", lead.nombre)
                        if reserva:
                            cola.append(reserva.pop(0))
                        continue
            finales.append(lead)

        leads = finales
        sin_web = sum(1 for lead in leads if not lead.url)
        sin_nombre = sum(1 for lead in leads if not lead.nombre)
        if sin_nombre:
            log.warning("%d leads quedaron sin nombre de negocio", sin_nombre)
        log.info("Maps: %d negocios seleccionados (%d sin web propia)", len(leads), sin_web)
        return leads


def mine_google_maps_sync(query: str, cfg: MiningSettings, lang: str = "es") -> list[Lead]:
    return asyncio.run(mine_google_maps(query, cfg, lang))
