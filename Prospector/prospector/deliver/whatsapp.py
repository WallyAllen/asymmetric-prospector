"""Cola, volcado y registro del canal WhatsApp.

No hay envío automático acá —Maps da teléfono pero no email para los negocios
sin web, así que ese segmento (el de mayor valor según la tesis del sistema)
queda fuera de la cola de `mailer.py`—, pero sí hay todo lo demás: cola
ordenada por oportunidad, cuota diaria, ventana horaria, supresión y registro
de lo enviado.

Antes faltaba justamente eso: `scripts/send_whatsapp.py` marcaba
`estado = "enviado"` —el mismo valor que usa el correo— y nada más. Ni fecha,
ni canal, ni registro. Resultado: 56 mensajes mandados sin ningún rastro y un
`registro_envios.json` que describía 49 contactos cuando se habían hecho 105.
"""
from __future__ import annotations

import re
import unicodedata
from itertools import groupby, zip_longest
from datetime import datetime, timezone
from pathlib import Path

from ..config import SENT_DIR, WHATSAPP_DIR, WHATSAPP_SENT_FILE, Settings, settings
from ..logging_setup import get_logger
from . import traza_borrador
from ..models import Lead
from ..storage import load_suppression, read_json, write_json
from ..telefono import Telefono, como_celular, normalizar, para_whatsapp
from ..utils import slugify
from .quota import Quota

log = get_logger("whatsapp")

INDICE_FILE = "_INDICE.txt"
CUOTA_FILE = SENT_DIR / "cuota_whatsapp.json"


def _archivo(lead: Lead) -> Path:
    # Nombre estable por lead.id: no depende del score ni de nada que pueda
    # cambiar entre corridas, así nunca queda un archivo viejo huérfano.
    return WHATSAPP_DIR / f"{slugify(lead.id, max_len=60)}.txt"


def _contenido(lead: Lead) -> str:
    borrador = lead.email_draft
    auditoria = lead.audit
    if lead.rating:
        rating_txt = f"{lead.rating:.1f}".replace(".", ",")
        rating_txt += f" en Maps ({lead.resenas} reseñas)" if lead.resenas else " en Maps"
    else:
        rating_txt = "sin dato"
    adjunto = borrador.adjunto or "(sin captura)"
    numero = para_whatsapp(lead)
    return (
        f"NEGOCIO:   {lead.etiqueta}\n"
        f"TELÉFONO:  +{numero.e164} · {numero.etiqueta}\n"
        f"RATING:    {rating_txt}\n"
        f"SCORE:     {auditoria.score if auditoria else '?'}/100 ({auditoria.veredicto if auditoria else '?'})\n"
        f"IMAGEN:    {adjunto}\n"
        f"LARGO:     {len(borrador.cuerpo.split())} palabras · {len(borrador.cuerpo)} caracteres\n"
        f"{'─' * 60}\n"
        f"{borrador.cuerpo}\n"
    )


def _limpiar_huerfanos(vigentes: set[str]) -> None:
    """Borra .txt de leads que ya no califican (p. ej. un re-audit bajó el
    score bajo el umbral). Sin esto, un lead descartado se queda en la
    carpeta como si todavía estuviera listo para contactar."""
    if not WHATSAPP_DIR.exists():
        return
    for archivo in WHATSAPP_DIR.glob("*.txt"):
        if archivo.name != INDICE_FILE and archivo.name not in vigentes:
            archivo.unlink()


# ─────────────────────────────── Cola ───────────────────────────────

def _ya_escritos(leads: list[Lead], cfg: Settings) -> tuple[set[str], set[str]]:
    """IDs y números a los que ya se les escribió, según el registro.

    El registro es la fuente de verdad, no `lead.estado`: dos procesos que
    guardan `leads_listos.json` a la vez (el envío y un `compose` en otra
    terminal) se pisan, y el último devuelve a `listo_whatsapp` lo que el otro
    había marcado enviado. Así volvieron a la cola 29 chats ya escritos.
    De paso se repara el estado, para que el próximo guardado lo deje bien.
    El número cubre el mismo negocio bajo otro id (otra búsqueda, otra ficha).
    """
    registro = {e["id"]: e for e in (read_json(WHATSAPP_SENT_FILE, []) or []) if e.get("id")}
    numeros = {e.get("e164") or normalizar(e.get("telefono"), cfg.whatsapp.country_code).e164
               for e in registro.values()}
    for lead in leads:
        entrada = registro.get(lead.id)
        if entrada and lead.estado == "listo_whatsapp":
            lead.estado, lead.canal = "enviado_whatsapp", "whatsapp"
            lead.enviado_el = lead.enviado_el or entrada.get("enviado_el")
        if lead.id in registro and (numero := para_whatsapp(lead, cfg.whatsapp.country_code)):
            numeros.add(numero.e164)
    numeros.discard("")
    return set(registro), numeros


# Qué tan atractivo es el rubro como cliente, de mayor a menor. Hace falta porque
# el score casi no ordena: en la cola del 12/11/2026, 580 de 673 tenían 100, y
# entre ellos mandaba el orden en que se minó (los primeros 50 eran corralones).
# El criterio sale de las dos ventas (Monte, Portillo Kus) y de lo que frenó al
# resto: capacidad de pago, y que la web sirva a una línea de ingreso concreta
# (unidades, autos, propiedades, reservas). No es tasa de respuesta por rubro:
# con 21 respuestas registradas esa cuenta todavía no dice nada.
# Se recorre en orden y gana la primera clave contenida en el nicho, así que lo
# específico va antes ("construccion de piletas" antes que "pileta").
# Cada fila es un rubro; las tres primeras son las que se intercalan.
# ponytail: una tupla alcanza; si el peso se calibra con respuestas, va a config
_ATRACTIVO_NICHO: tuple[tuple[tuple[str, ...], int], ...] = (
    # Ticket alto y cada consulta es una venta grande.
    (("concesionaria",), 4),
    (("desarrolladora", "emprendimiento", "loteo", "lotes", "barrio cerrado"), 4),
    # Donde cerramos (Monte), con molde hecho.
    (("inmobiliari", "propiedades", "tasacion", "martillero", "corredor"), 3),
    # La web trae reservas u obras directas.
    (("alquiler temporario", "construccion de piletas", "constructora",
      "arquitectura"), 3),
    # Profesionales y oficios con ticket medio; la mayoría tiene molde.
    (("abogad", "juridic", "odontolog", "dentist", "kinesiolog", "fisioter",
      "aire acondicionado", "corralon", "consorcio", "toldo", "cerramiento",
      "estudiant", "residencia", "taller", "mecanic", "veterinari", "contad",
      "contable", "nutricion"), 2),
    # Servicio chico o recurrente de bajo ticket: pagar una web les cuesta más.
    (("pileta", "fumigac", "plaga", "parquiz", "jardin", "pasto", "mosquiter",
      "academia", "ingles"), 0),
    # Venden webs: somos su competencia, no su proveedor.
    (("marketing", "agencia", "diseno web"), -1),
)
# Sin intercalar, la tanda de 50 del 12/11/2026 salía con 47 concesionarias
# seguidas: un solo rubro sin respuestas todavía, y 47 mensajes casi iguales,
# que es lo que mira el filtro de spam de WhatsApp.
_INTERCALADOS = 3


def _rubro(nicho: str | None) -> int | None:
    """Fila de `_ATRACTIVO_NICHO` que corresponde al nicho, o None."""
    texto = unicodedata.normalize("NFKD", nicho or "").encode("ascii", "ignore").decode().lower()
    for i, (claves, _) in enumerate(_ATRACTIVO_NICHO):
        if any(clave in texto for clave in claves):
            return i
    return None


def atractivo_nicho(nicho: str | None) -> int:
    """Peso del rubro para desempatar la cola; 1 si no se reconoce."""
    i = _rubro(nicho)
    return 1 if i is None else _ATRACTIVO_NICHO[i][1]


_BARRIO_TERMINADO = re.compile(
    r"\b(barrio (cerrado|privado)|country|club de campo|marina)\b|park\b")
_EN_VENTA = re.compile(r"\b(loteo|lotes?|desarrollos?|venta|preventa)\b")


def _barrio_terminado(lead: Lead) -> bool:
    """Un barrio ya habitado, no un loteo que vende: el teléfono es la guardia.

    La búsqueda "loteo barrio cerrado" trae sobre todo barrios hechos. En la
    tanda del 12/11/2026, 7 de 8 barrios cerrados ya habitados dieron
    "sin WhatsApp" como fijo y como celular: son la
    administración, no quien compra una web. Se bajan al peso 0 hasta que el
    minado distinga un loteo en venta. Los "barrio abierto" quedan arriba:
    en Cañuelas casi todos son loteos todavía en venta.
    """
    if _rubro(lead.nicho) != 1:   # solo loteos y desarrolladoras: "Marina Automotores" vende autos
        return False
    nombre = unicodedata.normalize("NFKD", lead.nombre or "").encode("ascii", "ignore").decode().lower()
    return bool(_BARRIO_TERMINADO.search(nombre)) and not _EN_VENTA.search(nombre)


def atractivo_lead(lead: Lead) -> int:
    return 0 if _barrio_terminado(lead) else atractivo_nicho(lead.nicho)


def _intercalar(bloque: list[Lead]) -> list[Lead]:
    """Alterna los tres mejores rubros, cada uno en su orden; el resto, después."""
    filas: list[list[Lead]] = [[] for _ in range(_INTERCALADOS)]
    resto: list[Lead] = []
    for lead in bloque:
        i = None if _barrio_terminado(lead) else _rubro(lead.nicho)
        (filas[i] if i is not None and i < _INTERCALADOS else resto).append(lead)
    alternados = [lead for vuelta in zip_longest(*filas) for lead in vuelta if lead]
    return alternados + resto


def _ficha_fuerte(lead: Lead) -> bool:
    """4,8 o más con 100 reseñas o más: la única señal de la ficha que separó
    a los que respondieron y pagaron (vault: «Lo que cerró a Monte y Portillo»)."""
    return (lead.rating or 0) >= 4.8 and (lead.resenas or 0) >= 100


SIN_WHATSAPP_NI_CELULAR = "Sin WhatsApp como fijo ni como celular, comprobado manualmente"


def cola_pendiente(leads: list[Lead], cfg: Settings = settings,
                   permitir_no_verificados: bool = False,
                   reintentar_celular: bool = False) -> list[Lead]:
    """Leads listos para escribir por WhatsApp, ordenados por oportunidad.

    Con `reintentar_celular` la cola es otra: los `sin_whatsapp` cuyo fijo
    rechazado puede ser un celular cargado en Maps sin el 15 (114 de 124 el
    12/11/2026). Los que ya fallaron también como celular no vuelven.

    Aplica la lista de supresión, que este canal ignoraba por completo: quien
    pidió que no le escriban lo pidió para todos los canales, no solo para el
    correo.
    """
    suprimidos = load_suppression()
    ids_enviados, numeros_enviados = _ya_escritos(leads, cfg)

    def esta_suprimido(lead: Lead) -> bool:
        candidatos = {(lead.telefono or "").strip().lower(), lead.id.lower()}
        candidatos |= {c.lower() for c in lead.emails}
        return bool(candidatos & suprimidos)

    def numero_de(lead: Lead) -> Telefono:
        numero = para_whatsapp(lead, cfg.whatsapp.country_code)
        if not reintentar_celular or numero.tipo == "movil_probable":
            return numero
        return como_celular(numero, cfg.whatsapp.country_code)

    estado = "sin_whatsapp" if reintentar_celular else "listo_whatsapp"
    listos = [
        lead for lead in leads
        if lead.estado == estado and lead.email_draft
        and SIN_WHATSAPP_NI_CELULAR not in (lead.motivo_descarte or "")
        and not esta_suprimido(lead)
        and lead.id not in ids_enviados
        and (numero := numero_de(lead))
        and numero.e164 not in numeros_enviados
        and (permitir_no_verificados or reintentar_celular or numero.verificado)
    ]
    # Los números no verificados solo entran si el operador los pide expresamente.
    listos.sort(key=lambda l: (
        -para_whatsapp(l, cfg.whatsapp.country_code).confianza,
        -(l.audit.score if l.audit else 0),
        -atractivo_lead(l),
        not _ficha_fuerte(l),
        -(l.resenas or 0),
    ))
    # Se intercala dentro de cada score: un 46 no pasa adelante de un 100.
    def nivel(l: Lead) -> tuple[int, int]:
        return (para_whatsapp(l, cfg.whatsapp.country_code).confianza,
                l.audit.score if l.audit else 0)
    return [lead for _, bloque in groupby(listos, key=nivel) for lead in _intercalar(list(bloque))]


def cuota(cfg: Settings = settings) -> Quota:
    return Quota(cfg.whatsapp, CUOTA_FILE)


# ─────────────────────────────── Registro ───────────────────────────────

def registrar_envio(lead: Lead, *, sync_panel: bool = True) -> None:
    """Deja rastro del contacto: sin esto no hay forma de medir el canal.

    Se guarda `message_id` no porque WhatsApp lo dé, sino para que el formato
    del registro sea el mismo que el del correo y `stats` pueda leer los dos.
    """
    registro = read_json(WHATSAPP_SENT_FILE, []) or []
    ahora = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if any(entrada.get("id") == lead.id for entrada in registro):
        return  # idempotente: reenviar no duplica la fila
    registro.append({
        "id": lead.id,
        "nombre": lead.nombre,
        "telefono": lead.telefono,
        "e164": para_whatsapp(lead, settings.whatsapp.country_code).e164,
        "url": lead.url,
        "nicho": lead.nicho,
        "score": lead.audit.score if lead.audit else None,
        "veredicto": lead.audit.veredicto if lead.audit else None,
        "palabras": len(lead.email_draft.cuerpo.split()) if lead.email_draft else 0,
        "con_imagen": bool(lead.email_draft and lead.email_draft.adjunto),
        "toque": 1,
        "enviado_el": ahora,
        **traza_borrador(lead),
    })
    write_json(WHATSAPP_SENT_FILE, registro)
    lead.estado = "enviado_whatsapp"
    lead.canal = "whatsapp"
    lead.enviado_el = ahora
    if sync_panel:
        try:
            from ..integrations import agency_panel

            res = agency_panel.send_to_panel(lead)
            if res.ok and res.sent:
                agency_panel.flush_outbox()
        except Exception:  # noqa: BLE001
            pass


def ya_enviados() -> set[str]:
    return {e.get("id") for e in (read_json(WHATSAPP_SENT_FILE, []) or []) if e.get("id")}


# ─────────────────────────────── Volcado ───────────────────────────────

def exportar(leads: list[Lead], cfg: Settings = settings) -> list[Lead]:
    """Escribe un .txt por lead listo para WhatsApp más un índice ordenado
    por score. Idempotente: se reescribe todo en cada corrida a partir del
    estado actual, así el índice nunca queda desactualizado."""
    listos = cola_pendiente(leads, cfg)
    _limpiar_huerfanos({_archivo(l).name for l in listos})
    if not listos:
        (WHATSAPP_DIR / INDICE_FILE).unlink(missing_ok=True)
        return leads

    WHATSAPP_DIR.mkdir(parents=True, exist_ok=True)
    tope = cfg.whatsapp.daily_cap
    lineas = [
        "ÍNDICE — ordenado por oportunidad (score de auditoría)",
        "✓wa = WhatsApp publicado por el negocio · ok = celular · ? = línea fija, puede no tener WhatsApp",
        "Copiá el texto del archivo y pegalo en WhatsApp Web al teléfono indicado,",
        f"o usá `py scripts/send_whatsapp.py`. "
        + (f"Tope diario sugerido: {tope} mensajes." if tope > 0 else "Sin tope diario: cortás vos."),
        "=" * 70,
        "",
    ]
    for i, lead in enumerate(listos, 1):
        ruta = _archivo(lead)
        ruta.write_text(_contenido(lead), encoding="utf-8")
        score = lead.audit.score if lead.audit else 0
        numero = para_whatsapp(lead, cfg.whatsapp.country_code)
        marca = {3: "✓wa", 2: " ok", 1: " ? "}.get(numero.confianza, "   ")
        corte = "  ← tope diario" if i == tope else ""
        lineas.append(f"{marca} {score:>3}/100  {lead.etiqueta[:36]:<36} "
                      f"+{numero.e164:<15} {ruta.name}{corte}")

    (WHATSAPP_DIR / INDICE_FILE).write_text("\n".join(lineas) + "\n", encoding="utf-8")
    log.info("WhatsApp: %d mensajes listos en %s (tope diario %s)", len(listos), WHATSAPP_DIR,
             tope if tope > 0 else "sin tope")
    return leads
