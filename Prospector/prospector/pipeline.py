"""Las cuatro etapas, encadenables y reanudables.

Todas leen y escriben el mismo almacén por etapa, fusionando por `lead.id`.
Se puede cortar la ejecución en cualquier punto y retomarla sin duplicar trabajo.
"""
from __future__ import annotations

import asyncio

from .audit import auditar
from .calificacion import (
    es_corporacion_o_franquicia,
    potencial_comercial,
    prioridad_oportunidad,
)
from .compose import redactar_mail_v6, redactar_whatsapp
from .compose.emprendimiento import oportunidad as oportunidad_emprendimiento
from .config import (AUDITED_FILE, COMPOSED_FILE, RAW_FILE, Settings, ensure_dirs, settings)
from .deliver import enviar, exportar_preview, exportar_whatsapp
from .logging_setup import get_logger
from .models import Lead
from .sources import enrich_contacts, mine_google_maps, mine_search_engine
from .storage import load_leads, merge_leads, save_leads
from .utils import coincide_nicho, negocio_domain, registrable_domain
from .zonas import coincide_zona, zona_de

log = get_logger("pipeline")


def _resumen(leads: list[Lead], titulo: str) -> None:
    conteo: dict[str, int] = {}
    for lead in leads:
        conteo[lead.estado] = conteo.get(lead.estado, 0) + 1
    detalle = ", ".join(f"{v} {k}" for k, v in sorted(conteo.items()))
    log.info("%s → %d leads (%s)", titulo, len(leads), detalle or "sin estados")


# ─────────────────────────────── Etapa 1 ───────────────────────────────

def minar(query: str, cfg: Settings = settings, fuente: str = "maps", enriquecer: bool | None = None) -> list[Lead]:
    ensure_dirs()
    if fuente == "buscador":
        nuevos = mine_search_engine(query, cfg.mining)
    else:
        nuevos = asyncio.run(mine_google_maps(query, cfg.mining))
        if not nuevos:
            log.warning("Maps no devolvió nada; probando con el buscador como respaldo")
            nuevos = mine_search_engine(query, cfg.mining)

    if not cfg.mining.include_without_site:
        nuevos = [lead for lead in nuevos if lead.url]

    # Conservar ids históricos: el cambio de identidad de subdominios no
    # debe crear otra fila para una tienda ya conocida ni perder su estado.
    existentes = load_leads(RAW_FILE)
    ids_tiendas = {negocio_domain(l.url): l.id for l in existentes
                   if negocio_domain(l.url) != registrable_domain(l.url)}
    for lead in nuevos:
        if negocio_domain(lead.url) in ids_tiendas:
            lead.id = ids_tiendas[negocio_domain(lead.url)]
        if not lead.zona_horaria:
            lead.zona_horaria = zona_de(lead)

    quiere_enriquecer = cfg.mining.fetch_contacts if enriquecer is None else enriquecer
    if quiere_enriquecer:
        # Guardar los leads que ya llegaron ANTES de enriquecer,
        # así si se interrumpe el enriquecimiento no se pierde nada.
        leads_pre = merge_leads(load_leads(RAW_FILE), nuevos)
        save_leads(RAW_FILE, leads_pre)

        async def _guardar_progreso(leads_actuales: list) -> None:
            """Persiste el estado tras procesar cada lead individualmente."""
            save_leads(RAW_FILE, merge_leads(load_leads(RAW_FILE), leads_actuales))

        nuevos = asyncio.run(
            enrich_contacts(nuevos, cfg.mining, on_lead_done=_guardar_progreso)
        )
        if cfg.mining.skip_franchises:
            # Algunas franquicias usan dominio local propio pero correo central
            # (p. ej. @engelvoelkers.com o @remax.es): se filtran al descubrirlo.
            filtrados = []
            ids_descartados: set[str] = set()
            for lead in nuevos:
                marca = es_corporacion_o_franquicia(lead.nombre, lead.url, lead.email)
                if marca:
                    log.info("  Descartada franquicia tras leer correo (%s → %s)", lead.etiqueta, marca)
                    ids_descartados.add(lead.id)
                else:
                    filtrados.append(lead)
            if ids_descartados:
                nuevos = filtrados
                existentes_limpios = [l for l in load_leads(RAW_FILE) if l.id not in ids_descartados]
                save_leads(RAW_FILE, existentes_limpios)

    leads = merge_leads(load_leads(RAW_FILE), nuevos)
    save_leads(RAW_FILE, leads)
    _resumen(leads, "Minado")
    con_email = sum(1 for lead in leads if lead.contactable)
    sin_web = sum(1 for lead in leads if not lead.url)
    log.info("  %d con email · %d sin web (los de mayor valor)", con_email, sin_web)
    return leads


def enriquecer_contactos(cfg: Settings = settings, nicho: str | None = None,
                         zona: str | None = None) -> list[Lead]:
    """Segunda pasada de contacto sobre lo ya minado."""
    ensure_dirs()
    leads = load_leads(RAW_FILE)

    async def _guardar_progreso(leads_actuales: list) -> None:
        # Sin esto, si el proceso se corta a mitad de camino (Ctrl+C, timeout,
        # corte de red) se pierde CADA email ya encontrado hasta ese momento.
        save_leads(RAW_FILE, merge_leads(load_leads(RAW_FILE), leads_actuales))

    objetivo = [l for l in leads if coincide_nicho(l.nicho, nicho) and coincide_zona(l, zona)]
    asyncio.run(enrich_contacts(objetivo, cfg.mining, on_lead_done=_guardar_progreso))
    save_leads(RAW_FILE, leads)
    _resumen(leads, "Enriquecido")
    return leads


# ─────────────────────────────── Etapa 2 ───────────────────────────────

def auditar_leads(cfg: Settings = settings, forzar: bool = False, limite: int | None = None,
                  solo_veredicto: str | None = None, reanudar: bool = False,
                  nicho: str | None = None, zona: str | None = None) -> list[Lead]:
    ensure_dirs()
    crudos = load_leads(RAW_FILE)
    auditados = load_leads(AUDITED_FILE)
    leads = merge_leads(auditados, crudos)

    # Preservamos el trabajo previo: merge_leads da prioridad al lead ya auditado.
    # Ordenamos por potencial comercial para que `--limite N` audite primero los
    # negocios mejor posicionados para cerrar.
    objetivo = [l for l in leads if coincide_nicho(l.nicho, nicho) and coincide_zona(l, zona)]
    objetivo.sort(key=lambda l: -potencial_comercial(l))
    def guardar(_parcial) -> None:
        save_leads(AUDITED_FILE, leads)

    asyncio.run(auditar(objetivo, cfg, forzar=forzar, solo_veredicto=solo_veredicto,
                        reanudar=reanudar, on_progreso=guardar, limite=limite))

    save_leads(AUDITED_FILE, leads)
    _resumen(objetivo, "Auditoría")
    calificados = [l for l in objetivo if l.estado == "auditado" and l.audit]
    if calificados:
        mejor = max(calificados, key=lambda l: (prioridad_oportunidad(l), l.audit.score))
        log.info(
            "  Mejor oportunidad: %s (score %d · potencial %d/100)",
            mejor.etiqueta, mejor.audit.score, potencial_comercial(mejor),
        )
    return leads


# ─────────────────────────────── Etapa 3 ───────────────────────────────

def redactar_correos(cfg: Settings = settings, forzar: bool = False,
                    nicho: str | None = None, zona: str | None = None) -> list[Lead]:
    ensure_dirs()
    leads = merge_leads(load_leads(COMPOSED_FILE), load_leads(AUDITED_FILE))
    objetivo = [l for l in leads if coincide_nicho(l.nicho, nicho) and coincide_zona(l, zona)]
    for lead in objetivo:
        # Spec 013: una vidriera de desarrolladora funciona (score bajo) y es justo
        # a quien se le escribe; si se descartó por score antes, vuelve a la cola.
        if oportunidad_emprendimiento(lead):
            if lead.estado == "descartado" and (lead.motivo_descarte or "").startswith("score "):
                lead.estado, lead.motivo_descarte = "auditado", None
            continue
        if (lead.audit and lead.audit.score < cfg.audit.min_score
                and lead.estado in {"auditado", "listo", "listo_whatsapp", "descartado"}):
            lead.email_draft = None
            lead.estado = "descartado"
            lead.motivo_descarte = (
                f"score {lead.audit.score} por debajo del umbral {cfg.audit.min_score}"
            )
    redactar_mail_v6(objetivo, cfg, forzar=forzar)
    redactar_whatsapp(objetivo, cfg, forzar=forzar)
    exportar_preview(leads)
    exportar_whatsapp(leads)
    save_leads(COMPOSED_FILE, leads)
    _resumen(objetivo, "Redacción")
    return leads


# ─────────────────────────────── Etapa 4 ───────────────────────────────

def enviar_correos(cfg: Settings = settings, simular: bool = True, limite: int | None = None,
                   nicho: str | None = None, zona: str | None = None,
                   lista_ids: set[str] | None = None) -> list[Lead]:
    ensure_dirs()
    leads = load_leads(COMPOSED_FILE)
    objetivo = [
        l for l in leads
        if coincide_nicho(l.nicho, nicho) and coincide_zona(l, zona)
        and (lista_ids is None or l.id in lista_ids)
    ]
    enviar(objetivo, cfg, simular=simular, limite=limite)
    save_leads(COMPOSED_FILE, leads)
    return leads


# ─────────────────────────────── Todo seguido ───────────────────────────────

def ejecutar_todo(
    query: str,
    cfg: Settings = settings,
    fuente: str = "maps",
    simular: bool = True,
    limite_envio: int | None = None,
) -> list[Lead]:
    log.info("═══ Prospección completa para: %s ═══", query)
    minar(query, cfg, fuente=fuente)
    auditar_leads(cfg, nicho=query)
    redactar_correos(cfg, nicho=query)
    return enviar_correos(cfg, simular=simular, limite=limite_envio, nicho=query)
