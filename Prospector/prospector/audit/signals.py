"""Recolección de señales objetivas con Playwright.

Nada de opiniones aquí: solo se miden hechos (milisegundos, kilobytes, número
de CTAs, desbordes). La interpretación vive en `rules.py`.
"""
from __future__ import annotations

import asyncio
import re
import socket
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ..config import settings, DESKTOP_VIEWPORT, MOBILE_DEVICE_SCALE, MOBILE_UA, MOBILE_VIEWPORT, SHOTS_DIR, AuditSettings
from ..logging_setup import get_logger
from ..models import Metrics
from ..telefono import de_enlace_whatsapp, normalizar
from ..utils import negocio_domain, slugify
from .probe_js import AUDIT_JS, WEB_VITALS_INIT_JS
from .sistema import detectar_sistema
from .vidriera import clasificar_vidriera, pagina_emprendimiento

_FICHA_JS = """() => ({
  texto: (document.body?.innerText || '').slice(0, 20000),
  recursos: Array.from(document.querySelectorAll('a[href]')).map(a => a.href)
    .filter(u => /^https?:/i.test(u)).slice(0, 400),
})"""

log = get_logger("señales")


@dataclass(slots=True)
class ProbeResult:
    url_final: str | None = None
    metrics: Metrics = field(default_factory=Metrics)
    desktop: dict[str, Any] = field(default_factory=dict)
    mobile: dict[str, Any] = field(default_factory=dict)
    capturas: dict[str, Path] = field(default_factory=dict)
    ok: bool = False
    error: str | None = None
    # None mientras no hizo falta preguntarlo. False = el dominio NO existe
    # (caída real). True = el dominio existe pero el navegador no pudo entrar:
    # eso no es una web caída, es una medición fallida, y no da para escribirle
    # a nadie diciéndole que su sitio no anda.
    dns_ok: bool | None = None
    tienda: dict[str, Any] = field(default_factory=dict)


class SiteProbe:
    """Un único navegador reutilizado para toda la tanda: mucho más rápido."""

    def __init__(self, cfg: AuditSettings) -> None:
        self.cfg = cfg
        self._pw = None
        self._browser = None

    async def __aenter__(self) -> "SiteProbe":
        from playwright.async_api import async_playwright

        self._pw = await async_playwright().start()
        self._browser = await self._pw.chromium.launch(
            headless=self.cfg.headless,
            args=["--disable-dev-shm-usage", "--no-sandbox", "--disable-blink-features=AutomationControlled"],
        )
        return self

    async def __aexit__(self, *exc) -> None:
        if self._browser:
            await self._browser.close()
        if self._pw:
            await self._pw.stop()

    async def _new_context(self, mobile: bool):
        kwargs: dict[str, Any] = {
            "locale": "es-ES",
            "timezone_id": "Europe/Madrid",
            "ignore_https_errors": True,
        }
        if mobile:
            kwargs.update(
                viewport=MOBILE_VIEWPORT,
                user_agent=MOBILE_UA,
                is_mobile=True,
                has_touch=True,
                device_scale_factor=MOBILE_DEVICE_SCALE,
            )
        else:
            kwargs.update(viewport=DESKTOP_VIEWPORT, device_scale_factor=2)
        context = await self._browser.new_context(**kwargs)
        context.set_default_timeout(self.cfg.nav_timeout_ms)
        await context.add_init_script(WEB_VITALS_INIT_JS)
        return context

    async def probe(self, url: str, slug: str | None = None, tienda: bool = False,
                    emprendimiento: bool = False) -> ProbeResult:
        resultado = ProbeResult()
        carpeta = SHOTS_DIR / (slug or slugify(negocio_domain(url) or url))
        carpeta.mkdir(parents=True, exist_ok=True)

        # Dos intentos, con una pausa. El mensaje que se manda cuando un sitio
        # no carga dice literalmente "probé dos veces": antes era mentira,
        # había un solo `goto`. Y un fallo de red puntual alcanzaba para
        # marcar como caída una web que anda perfecto.
        ultimo: Exception | None = None
        for intento in range(2):
            try:
                await self._probe_desktop(url, resultado, carpeta)
                ultimo = None
                break
            except Exception as exc:  # noqa: BLE001 - un sitio caído es un dato, no un crash
                ultimo = exc
                if intento == 0:
                    await asyncio.sleep(2.0)

        if ultimo is not None:
            resultado.error = f"{type(ultimo).__name__}: {ultimo}"
            resultado.metrics.error = resultado.error
            # ¿El dominio existe? Se consulta el DNS por fuera del navegador,
            # que es la única forma de distinguir un dominio muerto de un
            # tropiezo del navegador o de la conexión de casa. Medido sobre la
            # tanda anterior: de 36 sitios marcados "inaccesible", 17 tenían el
            # dominio perfectamente vivo. A esos 17 el sistema les escribía
            # "intenté entrar y no cargó", que el dueño desmiente abriendo su
            # web — la forma más rápida de quemar la credibilidad que da el
            # resto del diagnóstico.
            resultado.dns_ok = await self._resuelve(url)
            nivel = log.warning if not resultado.dns_ok else log.info
            nivel("No se pudo auditar %s (%s)%s", url, resultado.error,
                  "" if not resultado.dns_ok else " — pero el dominio resuelve: no se declara caído")
            return resultado

        try:
            await self._probe_mobile(resultado.url_final or url, resultado, carpeta)
        except Exception as exc:  # noqa: BLE001 - sin móvil seguimos con lo de escritorio
            log.debug("Auditoría móvil incompleta en %s: %s", url, exc)

        resultado.ok = True
        _consolidar(resultado)
        if tienda:
            from .tienda import inspeccionar
            context = await self._new_context(mobile=True)
            try:
                resultado.tienda = await inspeccionar(context, resultado.url_final or url,
                                                      carpeta, self.cfg.nav_timeout_ms)
                for clave, ruta in resultado.tienda.pop("capturas", {}).items():
                    resultado.capturas[clave] = Path(ruta)
                if any(p.get("senales", {}).get("compra") for p in resultado.tienda.get("paginas", [])):
                    resultado.metrics.tiene_compra = True
            except Exception as exc:
                log.info("Revisión de tienda incompleta: %s", type(exc).__name__)
                resultado.tienda = {"tipo": "no_medido", "pendientes": ["Revisar manualmente el flujo de compra"]}
            finally:
                await context.close()
        if emprendimiento and resultado.metrics.vidriera not in (None, "con_selector"):
            await self._ficha_emprendimiento(resultado, resultado.url_final or url)
        return resultado

    async def _ficha_emprendimiento(self, res: ProbeResult, url: str) -> None:
        """Spec 013: la portada lista los emprendimientos, la ficha tiene los datos.

        En la muestra del 03/11 las dos prospectas revisadas decían «54 lotes
        disponibles» o «20% vendido» solo en la ficha; la portada daba
        `sin_detectar`. Se reclasifica con las dos páginas juntas.
        """
        destino = pagina_emprendimiento(url, res.desktop.get("recursos"))
        if not destino:
            return
        context = await self._new_context(mobile=False)
        try:
            page = await context.new_page()
            respuesta = await page.goto(destino, wait_until="domcontentloaded", timeout=self.cfg.nav_timeout_ms)
            if not respuesta or not respuesta.ok:
                return
            await page.wait_for_timeout(600)
            ficha = await page.evaluate(_FICHA_JS)
            res.metrics.pagina_emprendimiento = page.url
            res.metrics.vidriera = clasificar_vidriera(
                f"{res.desktop.get('texto') or ''} {ficha['texto']}",
                [*(res.desktop.get("recursos") or []), *ficha["recursos"]])
        except Exception as exc:  # noqa: BLE001 - sin ficha queda lo medido en la portada
            log.info("Ficha de emprendimiento sin medir: %s", type(exc).__name__)
        finally:
            await context.close()

    async def _probe_desktop(self, url: str, res: ProbeResult, carpeta: Path) -> None:
        context = await self._new_context(mobile=False)
        page = await context.new_page()
        bytes_totales = {"n": 0, "peticiones": 0, "imagenes": 0}

        def on_response(response):
            bytes_totales["peticiones"] += 1
            try:
                largo = int(response.headers.get("content-length") or 0)
            except (TypeError, ValueError):
                largo = 0
            bytes_totales["n"] += largo
            tipo = (response.headers.get("content-type") or "").lower()
            if tipo.startswith("image/"):
                bytes_totales["imagenes"] += largo

        page.on("response", on_response)

        inicio = time.perf_counter()
        respuesta = await page.goto(url, wait_until="domcontentloaded", timeout=self.cfg.nav_timeout_ms)
        try:
            await page.wait_for_load_state("networkidle", timeout=6000)
        except Exception:  # noqa: BLE001 - webs con polling nunca quedan "idle"
            pass
        transcurrido = (time.perf_counter() - inicio) * 1000

        res.url_final = page.url
        res.metrics.http_status = respuesta.status if respuesta else None
        res.metrics.https = page.url.startswith("https://")
        if respuesta and respuesta.url != url:
            res.metrics.redirected_to = respuesta.url

        await page.evaluate("window.scrollTo(0, document.body.scrollHeight * 0.5)")
        await page.wait_for_timeout(600)
        await page.evaluate("window.scrollTo(0, 0)")
        await page.wait_for_timeout(400)

        res.desktop = await page.evaluate(AUDIT_JS)
        vitals = await page.evaluate("() => window.__vitals || {}")

        res.metrics.load_ms = round(transcurrido, 1)
        timing = res.desktop.get("timing") or {}
        res.metrics.dom_ready_ms = _redondear(timing.get("domReady"))
        res.metrics.ttfb_ms = _redondear(timing.get("ttfb"))
        res.metrics.lcp_ms = _redondear(vitals.get("lcp"))
        res.metrics.cls = round(float(vitals.get("cls") or 0), 3)
        res.metrics.peso_kb = round(bytes_totales["n"] / 1024, 1) or None
        res.metrics.peticiones = bytes_totales["peticiones"] or None
        res.metrics.imagenes_pesadas_kb = round(bytes_totales["imagenes"] / 1024, 1) or None

        if not res.desktop.get("popupIntrusivo"):
            try:
                await page.evaluate("""() => {
                    const btns = Array.from(document.querySelectorAll('button, a, [role="button"]'));
                    const accept = btns.find(e => {
                        const t = (e.innerText || '').toLowerCase();
                        return (t.includes('aceptar') || t.includes('accept') || t.includes('entendido') || t.includes('agree') || t.includes('got it')) && !t.includes('env');
                    });
                    if (accept && accept.offsetHeight > 0) accept.click();
                }""")
                await page.wait_for_timeout(400)
            except Exception:
                pass

        fold = carpeta / "desktop-fold.png"
        await page.screenshot(path=str(fold), animations="disabled")
        res.capturas["desktop_fold"] = fold

        await context.close()

    @staticmethod
    async def _resuelve(url: str) -> bool:
        """True si el dominio resuelve por DNS, mirado fuera del navegador."""
        host = urlparse(url).hostname
        if not host:
            return False
        bucle = asyncio.get_running_loop()
        try:
            await asyncio.wait_for(
                bucle.getaddrinfo(host, None), timeout=6.0)
            return True
        except (OSError, socket.gaierror, asyncio.TimeoutError):
            return False

    async def _probe_mobile(self, url: str, res: ProbeResult, carpeta: Path) -> None:
        context = await self._new_context(mobile=True)
        page = await context.new_page()
        await page.goto(url, wait_until="domcontentloaded", timeout=self.cfg.nav_timeout_ms)
        try:
            await page.wait_for_load_state("networkidle", timeout=5000)
        except Exception:  # noqa: BLE001
            pass
        await page.wait_for_timeout(600)
        res.mobile = await page.evaluate(AUDIT_JS)

        if not res.mobile.get("popupIntrusivo"):
            try:
                await page.evaluate("""() => {
                    const btns = Array.from(document.querySelectorAll('button, a, [role="button"]'));
                    const accept = btns.find(e => {
                        const t = (e.innerText || '').toLowerCase();
                        return (t.includes('aceptar') || t.includes('accept') || t.includes('entendido') || t.includes('agree') || t.includes('got it')) && !t.includes('env');
                    });
                    if (accept && accept.offsetHeight > 0) accept.click();
                }""")
                await page.wait_for_timeout(400)
            except Exception:
                pass

        fold = carpeta / "mobile-fold.png"
        await page.screenshot(path=str(fold), animations="disabled")
        res.capturas["mobile_fold"] = fold

        # El desborde horizontal es invisible en una captura de viewport: el
        # propio viewport recorta justo lo que se sale, así que una imagen de
        # 390px jamás puede mostrar que el contenido mide más que eso. Para
        # probarlo hace falta full_page=True, que usa el scrollWidth real.
        # Se captura solo cuando hay desborde: en el resto de los sitios
        # equivaldría al fold y sería una captura de más.
        if res.mobile.get("overflowHorizontal"):
            try:
                completa = carpeta / "mobile-full.png"
                await page.screenshot(path=str(completa), full_page=True, animations="disabled")
                res.capturas["mobile_full"] = completa
            except Exception:  # noqa: BLE001 - páginas gigantes pueden reventar la captura
                pass

        await context.close()


def _numero_de_whatsapp(hrefs) -> str | None:
    """El primer enlace de WhatsApp de la web que dé un número usable.

    Es el dato de contacto de mejor calidad del sistema y hasta ahora se
    descartaba: `probe_js` contaba estos enlaces y tiraba el href.
    """
    for href in hrefs or []:
        numero = de_enlace_whatsapp(href)
        if numero:
            return numero.e164
    return None


_TEL_EN_TEXTO = re.compile(r"\+?\(?\d[\d\s().\-]{7,18}\d")


def tel_de_la_web(hrefs, texto: str | None, cc: str) -> str | None:
    """El mejor número de la web para WhatsApp: un celular si hay alguno.

    Antes era el primer enlace `tel:` y nada más, leído con el código de
    Argentina. En España eso dejaba 9 celulares de 154 leads: el enlace suele
    ser la centralita (9xx), el móvil aparece escrito en el pie o en
    «Contacto» sin enlace, y un `tel:612345678` sin +34 daba inválido.
    Del texto solo se toma un celular: un fijo escrito no agrega nada al de
    Maps, y aceptar cualquier número abre la puerta a precios y referencias.
    """
    enlaces = [n for n in (normalizar(h, cc) for h in hrefs or []) if n.e164]
    for numero in enlaces:
        if numero.tipo == "movil":
            return numero.e164
    for crudo in _TEL_EN_TEXTO.findall(texto or ""):
        numero = normalizar(crudo, cc)
        if numero.tipo == "movil":
            return numero.e164
    return enlaces[0].e164 if enlaces else None


def _redondear(valor) -> float | None:
    try:
        return round(float(valor), 1) if valor else None
    except (TypeError, ValueError):
        return None


def _consolidar(res: ProbeResult) -> None:
    """Vuelca el JS crudo en el modelo Metrics, cruzando escritorio y móvil."""
    d, m = res.desktop or {}, res.mobile or {}
    met = res.metrics
    met.tiene_viewport_meta = d.get("tieneViewportMeta")
    met.h1 = d.get("h1")
    met.title = d.get("title")
    met.meta_description = d.get("metaDescription")
    met.og_image = d.get("ogImage")
    met.favicon = d.get("favicon")
    met.imagenes_sin_alt = d.get("imagenesSinAlt")
    met.palabras_en_fold = d.get("palabrasEnFold")
    met.ctas_en_fold = d.get("ctasEnFold")
    met.tiene_formulario = bool(d.get("formularios"))
    met.tiene_tel = bool(d.get("telLinks"))
    met.tiene_whatsapp = bool(d.get("whatsapp"))
    met.tiene_compra = bool(d.get("tieneCompra"))
    met.whatsapp_web = _numero_de_whatsapp(d.get("whatsappHrefs"))
    met.tel_web = tel_de_la_web(d.get("telHrefs"), d.get("texto"), settings.whatsapp.country_code)
    met.generador = d.get("generador")
    # Sin `recursos` (JS viejo) queda None: no medido, que no es "sin_detectar".
    if "recursos" in d:
        met.sistema_web = detectar_sistema(d.get("generador"), d.get("recursos"))
    # Igual que arriba: sin `texto` (JS viejo) queda None, no medido.
    if "texto" in d:
        met.vidriera = clasificar_vidriera(d.get("texto"), d.get("recursos"))
    met.ano_copyright = d.get("anoCopyright")
    met.popup_intrusivo = bool(d.get("popupIntrusivo"))
    met.items_menu = d.get("itemsMenu")
    met.tels_unicos = d.get("telsUnicos")
    met.emails_unicos = d.get("emailsUnicos")
    met.titulo_parece_directorio = bool(d.get("tituloDirectorio"))
    if m:
        # Sin meta viewport el móvil abre un lienzo virtual de ~1000px, así que
        # innerWidth ya viene inflado y el desborde no se detecta comparando
        # contra él: hay que medirlo contra el ancho real del teléfono.
        ancho_real = MOBILE_VIEWPORT["width"]
        ancho_scroll = m.get("anchoScroll") or 0
        met.overflow_horizontal_mobile = bool(
            m.get("overflowHorizontal") or ancho_scroll > ancho_real * 1.05
        )
        met.ancho_scroll_mobile = m.get("anchoScroll")
        met.texto_pequeno_mobile = m.get("textoPequeno")
        met.tap_targets_pequenos = m.get("tapPequenos")


async def probe_many(urls: list[str], cfg: AuditSettings) -> dict[str, ProbeResult]:
    """Audita varias URLs con concurrencia limitada."""
    resultados: dict[str, ProbeResult] = {}
    semaforo = asyncio.Semaphore(max(1, cfg.concurrency))

    async with SiteProbe(cfg) as probe:
        async def tarea(url: str) -> None:
            async with semaforo:
                resultados[url] = await probe.probe(url)

        await asyncio.gather(*(tarea(u) for u in urls), return_exceptions=True)
    return resultados
