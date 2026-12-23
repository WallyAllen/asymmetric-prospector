"""Servidor de la app de escritorio: buscar, revisar y contactar sin comandos.

La ventana la abre `scripts/prospector_app.py` (el .exe); esto es lo que hay
detrás. Escucha solo en 127.0.0.1: los datos de leads no salen de la PC.

Las búsquedas corren el mismo pipeline de la terminal (`mine`, `audit`,
`compose`) como procesos aparte, uno por paso, y la app muestra su avance. Así
lo que se haga desde la app y desde la terminal es exactamente lo mismo, y un
corte a mitad de camino se retoma igual que siempre.

    python -m prospector.panel      # solo el servidor, en el puerto 8765
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
import webbrowser
from collections import deque
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

from ..calificacion import potencial_comercial, prioridad_oportunidad
from ..config import _CC_POR_PAIS, _TZ_POR_PAIS, BASE_DIR, PAISES_VALIDOS, settings
from ..integrations import agency_panel
from ..storage import load_leads, merge_leads, read_json, to_absolute
from ..telefono import para_whatsapp
from ..utils import registrable_domain
from ..zonas import ETIQUETAS_ZONA, estado_zona, zona_de
from . import updater

PUERTO = 8765
APAGAR_TRAS_S = 10 * 60
_PAGINA = Path(__file__).with_name("index.html")
_NOMBRE_PAIS = {"ar": "Argentina", "es": "España", "us": "EE. UU."}
_ZONA_LOCAL = ZoneInfo(_TZ_POR_PAIS["ar"])
_LISTOS = {"listo", "listo_whatsapp"}
_servidor_http: ThreadingHTTPServer | None = None


def _reiniciar_servidor() -> None:
    """Cierra el servidor actual para liberar el puerto y relanza `prospector.panel`."""
    global _servidor_http
    srv = _servidor_http
    _servidor_http = None
    if srv is not None:
        try:
            srv.shutdown()
            srv.server_close()
        except Exception:
            pass
    subprocess.Popen(
        [sys.executable, "-m", "prospector.panel"],
        cwd=BASE_DIR,
        close_fds=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    os._exit(0)


# ─────────────────────────────── Leads ───────────────────────────────

def _dir_pais(pais: str) -> Path:
    return BASE_DIR / "data" if pais == "ar" else BASE_DIR / "data" / pais


def _rutas(pais: str) -> tuple[Path, Path, Path]:
    d = _dir_pais(pais)
    return (d / "01_raw" / "leads_crudos.json",
            d / "02_audited" / "leads_auditados.json",
            d / "03_composed" / "leads_listos.json")


# Cache por fecha de modificación: el JSON de Argentina pesa 16 MB.
_cache: dict[str, tuple[tuple, list]] = {}


def _leads(pais: str):
    """Une las tres etapas: un lead minado después del último compose no está
    en leads_listos, y uno ya redactado está más avanzado ahí que en auditados."""
    rutas = _rutas(pais)
    firma = tuple(p.stat().st_mtime if p.exists() else 0 for p in rutas)
    if pais not in _cache or _cache[pais][0] != firma:
        leads = load_leads(rutas[0])
        for ruta in rutas[1:]:
            leads = merge_leads(leads, load_leads(ruta))
        _cache[pais] = (firma, leads)
    return _cache[pais][1]


def _fila(pais: str, lead) -> dict:
    a = lead.audit
    return {
        "pais": pais, "id": lead.id, "nombre": lead.etiqueta, "nicho": lead.nicho,
        "estado": lead.estado, "score": a.score if a else None,
        "potencial": potencial_comercial(lead), "tiene_web": lead.tiene_web,
        "email": lead.email, "telefono": lead.telefono, "rating": lead.rating,
        "resenas": lead.resenas, "borrador": bool(lead.email_draft and lead.email_draft.cuerpo),
        "enviado_el": lead.enviado_el, "zona_horaria": zona_de(lead, pais),
    }


def _detalle(pais: str, lead_id: str) -> dict | None:
    lead = next((l for l in _leads(pais) if l.id == lead_id), None)
    if lead is None:
        return None
    d = lead.email_draft
    numero = para_whatsapp(lead, _CC_POR_PAIS[pais])
    zona = zona_de(lead, pais)
    cfg = settings.whatsapp
    return {
        **_fila(pais, lead),
        "url": lead.url, "direccion": lead.direccion, "motivo_descarte": lead.motivo_descarte,
        "canal": lead.canal, "asunto": d.asunto if d else "", "mensaje": d.cuerpo if d else "",
        "nota": lead.nota_respuesta,
        "hallazgos": [{"titulo": f.titulo, "argumento": f.argumento}
                      for f in (lead.audit.findings if lead.audit else [])],
        "whatsapp": numero.e164 or None,
        "tipo_telefono": _tipo_telefono(numero),
        "captura": bool(d and d.adjunto and to_absolute(d.adjunto)),
        "horario": estado_zona(zona, cfg.window_start_h, cfg.window_end_h, cfg.skip_weekends),
    }


def _tipo_telefono(numero) -> str:
    """Lo que hay que saber antes de abrir el chat.

    En España la mitad de las fichas de Maps traen un fijo (9xx, 8xx): el chat
    se abre igual y queda vacío, porque ese número no tiene WhatsApp. Decirlo en
    la tarjeta evita abrir chats que no existen.
    """
    if not numero.e164:
        return "sin_numero"
    if numero.verificado:
        return "verificado"
    return "fijo" if numero.tipo == "fijo" else "movil" if numero.tipo.startswith("movil") else "otro"


def _ya_contactados(pais: str) -> tuple[set[str], set[str]]:
    """Ids/mails/números/dominios a los que ya se escribió o que pidieron que no.

    Los mismos tres archivos que miran `deliver/mailer.py` y `deliver/whatsapp.py`.
    El estado del lead no alcanza: una segunda búsqueda («dentistas Marbella»
    después de «clínicas dentales Marbella») trae el mismo negocio con otro
    nicho y lo deja `listo` otra vez, aunque ya tenga un mensaje encima.
    """
    envios = _dir_pais(pais) / "04_sent"
    enviados: set[str] = set()
    for archivo in ("registro_envios.json", "registro_whatsapp.json"):
        for fila in read_json(envios / archivo, []) or []:
            for clave in ("id", "email", "e164"):
                if fila.get(clave):
                    enviados.add(str(fila[clave]).strip().lower())
            if fila.get("url"):
                enviados.add(registrable_domain(fila["url"]))
    supresion = envios / "lista_supresion.txt"
    suprimidos = {
        l.split("#", 1)[0].strip().lower()
        for l in (supresion.read_text(encoding="utf-8").splitlines() if supresion.exists() else [])
    } - {""}
    return enviados, suprimidos


_CLAIMED_TTL_S = 60.0
_claimed_lock = threading.Lock()
_claimed_cache: dict = {"ts": 0.0, "data": None}


def _invalidar_cache_claimed() -> None:
    with _claimed_lock:
        _claimed_cache["ts"] = 0.0
        _claimed_cache["data"] = None


def _claimed_cached(force: bool = False) -> dict:
    with _claimed_lock:
        ahora = time.monotonic()
        if not force and _claimed_cache["data"] is not None and ahora - _claimed_cache["ts"] < _CLAIMED_TTL_S:
            return _claimed_cache["data"]
        datos = agency_panel.fetch_claimed()
        _claimed_cache["data"] = datos
        _claimed_cache["ts"] = time.monotonic()
        return datos


def _claimed_sets(claimed: dict) -> tuple[set[str], set[str], set[str]]:
    phones = {str(p).strip() for p in (claimed.get("phones") or []) if p}
    phones |= {str(k).strip() for k in (claimed.get("byPhone") or {}).keys() if k}
    emails = {str(e).strip().lower() for e in (claimed.get("emails") or []) if e}
    emails |= {str(k).strip().lower() for k in (claimed.get("byEmail") or {}).keys() if k}
    domains = {str(d).strip().lower() for d in (claimed.get("domains") or []) if d}
    domains |= {str(k).strip().lower() for k in (claimed.get("byDomain") or {}).keys() if k}
    return phones, emails, domains


def _es_pendiente_propio(entry: dict | None, current_user: str) -> bool:
    """Devuelve True solo si el prospecto es del usuario actual y aún no tiene fecha de contacto."""
    if not current_user or not isinstance(entry, dict):
        return False
    owner = str(entry.get("owner_id") or entry.get("sales_owner_id") or "").strip().lower()
    contacted_at = entry.get("contacted_at")
    return bool(owner and owner == current_user and not contacted_at)


def _cola(pais: str) -> list[dict]:
    """Los que ya tienen mensaje y falta mandar, el mejor primero."""
    enviados, suprimidos = _ya_contactados(pais)
    cc = _CC_POR_PAIS[pais]
    claimed = _claimed_cached()
    claimed_phones, claimed_emails, claimed_domains = _claimed_sets(claimed)
    by_phone = claimed.get("byPhone") or {}
    by_domain = claimed.get("byDomain") or {}
    by_email = claimed.get("byEmail") or {}
    current_user = (agency_panel.AgencyPanelConfig.from_env().user_id or "").strip().lower()

    def libre(l) -> bool:
        wa_e164 = para_whatsapp(l, cc).e164
        claves = {l.id.lower(), (l.email or "").lower(), wa_e164,
                  re.sub(r"\D", "", l.telefono or "")} - {""}
        dominio = registrable_domain(l.url) if l.url else ""
        if claves & (enviados | suprimidos) or (dominio and dominio in (enviados | suprimidos)):
            return False
        if claimed_phones or claimed_emails or claimed_domains:
            own_pending = False
            phone_keys = {
                p for p in (
                    wa_e164,
                    agency_panel.normalize_phone_dedupe(wa_e164, cc) if wa_e164 else None,
                    agency_panel.normalize_phone_dedupe(l.telefono, cc) if l.telefono else None,
                    agency_panel.normalize_phone_dedupe(l.whatsapp_verificado, cc) if l.whatsapp_verificado else None,
                ) if p
            }
            if phone_keys & claimed_phones:
                entry = next((by_phone[p] for p in phone_keys if p in by_phone), None)
                if _es_pendiente_propio(entry, current_user):
                    own_pending = True
                else:
                    return False

            dom_norm = agency_panel.extract_domain_normalized(l.url)
            if dom_norm and dom_norm in claimed_domains:
                entry = by_domain.get(dom_norm)
                if _es_pendiente_propio(entry, current_user):
                    own_pending = True
                else:
                    return False

            lead_emails = {(l.email or "").strip().lower()} | {(e or "").strip().lower() for e in (l.emails or [])}
            lead_emails.discard("")
            if lead_emails & claimed_emails:
                entry = next((by_email[em] for em in lead_emails if em in by_email), None)
                if not own_pending and not _es_pendiente_propio(entry, current_user):
                    return False
        return True

    listos = [l for l in _leads(pais)
              if l.estado in _LISTOS and l.email_draft and l.email_draft.cuerpo and libre(l)]
    # Los que no tienen por dónde escribirles (ni WhatsApp válido ni mail) van
    # al fondo: con el teléfono roto del minado, 26 de los primeros 60 de
    # Argentina tapaban a los que sí se podían mandar.
    listos.sort(key=lambda l: (not (l.email or para_whatsapp(l, cc).e164),
                               -prioridad_oportunidad(l), -(l.audit.score if l.audit else 0)))
    return [_detalle(pais, l.id) for l in listos[:60]]


def _captura(pais: str, lead_id: str) -> Path | None:
    lead = next((l for l in _leads(pais) if l.id == lead_id), None)
    if lead is None or not lead.email_draft or not lead.email_draft.adjunto:
        return None
    return to_absolute(lead.email_draft.adjunto)


def _copiar_captura(ruta: Path) -> bool:
    """Deja la captura en el portapapeles para pegarla en el chat o el mail.

    wa.me y el enlace de Gmail solo llevan texto; sin esto, la captura anotada
    que respalda el mensaje no salía nunca desde la app. Mismo método que
    `scripts/send_whatsapp.py`.
    """
    ps = ("Add-Type -AssemblyName System.Windows.Forms; "
          f"[System.Windows.Forms.Clipboard]::SetImage([System.Drawing.Image]::FromFile('{ruta}'))")
    res = subprocess.run(["powershell", "-sta", "-NoProfile", "-c", ps], capture_output=True,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return res.returncode == 0


def _busquedas() -> list[dict]:
    """Cada búsqueda hecha, con cuántos leads dio y cuántos quedan por contactar."""
    salida = []
    for pais in PAISES_VALIDOS:
        por_nicho: dict[str, dict] = {}
        for l in _leads(pais):
            b = por_nicho.setdefault(l.nicho or "", {
                "pais": pais, "nicho": l.nicho or "", "total": 0, "utiles": 0,
                "por_contactar": 0, "contactados": 0, "respondieron": 0, "ultima": ""})
            b["total"] += 1
            b["utiles"] += l.estado != "descartado"
            b["por_contactar"] += l.estado in _LISTOS
            b["contactados"] += bool(l.enviado_el)
            b["respondieron"] += l.estado in ("respondido", "boceto_enviado", "propuesta_enviada")
            b["ultima"] = max(b["ultima"], l.creado_el or "")
        salida += por_nicho.values()
    return sorted(salida, key=lambda b: b["ultima"], reverse=True)


# ─────────────────────────────── Horario ───────────────────────────────

def _relojes() -> list[dict]:
    """Hora de cada país, si se puede escribir ahora y, si no, cuándo (en hora de acá)."""
    cfg = settings.whatsapp
    salida = []
    for pais in PAISES_VALIDOS:
        zona = ZoneInfo(_TZ_POR_PAIS[pais])
        ahora = datetime.now(zona)

        def habil(m: datetime) -> bool:
            return not (cfg.skip_weekends and m.weekday() >= 5) and cfg.window_start_h <= m.hour < cfg.window_end_h

        proxima = None
        if not habil(ahora):
            m = ahora.replace(minute=0, second=0, microsecond=0)
            while not habil(m):
                m += timedelta(hours=1)
            local = m.astimezone(_ZONA_LOCAL)
            dia = "hoy" if local.date() == datetime.now(_ZONA_LOCAL).date() else (
                "mañana" if local.date() == datetime.now(_ZONA_LOCAL).date() + timedelta(days=1)
                else local.strftime("el %d/%m"))
            proxima = f"{dia} a las {local:%H:%M} de acá"
        salida.append({
            "pais": pais, "nombre": _NOMBRE_PAIS[pais], "hora": ahora.strftime("%H:%M"),
            "en_ventana": proxima is None, "proxima": proxima,
            "ventana": f"{cfg.window_start_h}:00 a {cfg.window_end_h}:00",
        })
    return salida


# ─────────────────────────────── Búsquedas ───────────────────────────────

_trabajo: dict = {"activo": False}
_lock = threading.Lock()
_PREFIJO_LOG = re.compile(r"^\d{4}-\d\d-\d\d [\d:,]+ +\w+ +[\w.]+: ")


def _py(pais: str, *args: str) -> subprocess.Popen:
    env = {**os.environ, "PROSPECTOR_PAIS": pais, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    return subprocess.Popen(
        [sys.executable, "-m", *args], cwd=BASE_DIR, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
        errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _correr_busqueda(pais: str, consulta: str, cantidad: int) -> None:
    pasos = [
        ("Buscando negocios en Google Maps",
         ["prospector", "--pais", pais, "mine", consulta, "--max", str(cantidad)]),
        ("Revisando sus webs", ["prospector", "--pais", pais, "audit", "--nicho", consulta]),
        ("Escribiendo los mensajes", ["prospector", "--pais", pais, "compose", "--nicho", consulta]),
    ]
    t = _trabajo
    for i, (titulo, args) in enumerate(pasos):
        t["paso"] = i
        proc = _py(pais, *args)
        t["proc"] = proc
        for linea in proc.stdout:
            linea = _PREFIJO_LOG.sub("", linea.rstrip())
            linea = re.sub(r"^\[[→✓✗!·]\]\s?", "", linea)
            # Las líneas "[2026-…] INFO: Fetched (200) <GET …>" son de Scrapling,
            # una por página visitada: decenas por búsqueda, ninguna útil acá.
            if linea.startswith("[20") or not linea.strip() or set(linea.strip()) <= set("─│┌┐└┘ "):
                continue
            t["lineas"].append(linea)
        proc.wait()
        if t.get("cancelado"):
            t["resultado"] = "Cancelado. Lo que ya se midió quedó guardado."
            break
        if proc.returncode != 0:
            t["resultado"] = f"Falló en «{titulo}». Mirá el detalle abajo."
            t["error"] = True
            break
    else:
        t["paso"] = len(pasos)
        nuevos = sum(1 for l in _leads(pais) if l.nicho == consulta and l.estado in _LISTOS)
        t["resultado"] = f"Listo: {nuevos} negocios con mensaje para contactar."
    t["activo"] = False
    t.pop("proc", None)


def _iniciar_busqueda(datos: dict) -> tuple[bool, str]:
    pais = datos.get("pais")
    consulta = " ".join(f"{datos.get('rubro', '')} {datos.get('zona', '')}".split())
    if pais not in PAISES_VALIDOS or not consulta:
        return False, "Falta el país o qué buscar."
    with _lock:
        if _trabajo.get("activo"):
            return False, "Ya hay una búsqueda en curso."
        _trabajo.clear()
        _trabajo.update(activo=True, pais=pais, consulta=consulta, paso=0, lineas=deque(maxlen=300),
                        resultado=None, inicio=time.time(),
                        pasos=["Buscando negocios en Google Maps", "Revisando sus webs",
                               "Escribiendo los mensajes"])
    cantidad = max(5, min(int(datos.get("cantidad") or 20), 60))
    threading.Thread(target=_correr_busqueda, args=(pais, consulta, cantidad), daemon=True).start()
    return True, "ok"


def _estado_trabajo() -> dict:
    t = _trabajo
    return {k: (list(v) if k == "lineas" else v) for k, v in t.items() if k != "proc"}


# ─────────────────────────────── Acciones ───────────────────────────────

def _marcar(datos: dict) -> tuple[bool, str]:
    pais, accion, lead_id = datos.get("pais"), datos.get("accion"), datos.get("id")
    if pais not in PAISES_VALIDOS or not lead_id:
        return False, "Faltan datos."
    if _trabajo.get("activo") and _trabajo.get("pais") == pais:
        return False, "Esperá a que termine la búsqueda: está escribiendo los mismos archivos."
    extra = []
    for campo in ("texto", "asunto"):
        if datos.get(campo) is not None:
            extra += [f"--{campo}", datos[campo]]
    proc = _py(pais, "prospector.panel.tarea", "--pais", pais, accion, lead_id,
               "--nota", datos.get("nota", ""), *extra)
    salida = proc.communicate()[0].strip()
    return proc.returncode == 0, salida.splitlines()[-1] if salida else "sin respuesta"


def _abrir(url: str) -> bool:
    """Abre en el navegador de siempre (WhatsApp Web, Gmail, la web del negocio)."""
    if not re.match(r"^https?://", url or ""):
        return False
    webbrowser.open(url)
    return True


def _estado_equipo(conn: dict | None = None, check_remote: bool = True) -> dict:
    cfg = agency_panel.AgencyPanelConfig.from_env()
    outbox_count = len(agency_panel.load_outbox())
    if not cfg.enabled:
        return {
            "configured": False,
            "user_id": cfg.user_id,
            "url": cfg.url,
            "cf_access_client_id": cfg.cf_access_client_id,
            "has_service_token": bool(cfg.cf_access_client_id and cfg.cf_access_client_secret),
            "outbox_count": outbox_count,
            "claimed_count": 0,
            "connected": False,
            "error": None,
        }
    if conn is None and check_remote:
        conn = agency_panel.test_connection(cfg)
    connected = bool(conn.get("ok")) if conn is not None else False
    error = conn.get("error") if conn is not None else None
    claimed_count = (
        int(conn.get("count") or 0)
        if (conn is not None and connected)
        else int((_claimed_cache.get("data") or {}).get("count") or 0)
    )
    return {
        "configured": True,
        "user_id": cfg.user_id,
        "url": cfg.url,
        "cf_access_client_id": cfg.cf_access_client_id,
        "has_service_token": bool(cfg.cf_access_client_id and cfg.cf_access_client_secret),
        "outbox_count": outbox_count,
        "claimed_count": claimed_count,
        "connected": connected,
        "error": error,
    }


def _guardar_equipo(datos: dict) -> dict:
    local = agency_panel.load_local_config()
    if "url" in datos:
        local["url"] = str(datos.get("url") or "").strip()
    if "user_id" in datos:
        local["user_id"] = str(datos.get("user_id") or "").strip()
    if "cf_access_client_id" in datos:
        local["cf_access_client_id"] = str(datos.get("cf_access_client_id") or "").strip()
    secret = str(datos.get("cf_access_client_secret") or "").strip()
    if secret:
        local["cf_access_client_secret"] = secret
    agency_panel.save_local_config(local)
    _invalidar_cache_claimed()
    cfg = agency_panel.AgencyPanelConfig.from_env()
    conn = agency_panel.test_connection(cfg)
    flush_res = {"sent": 0, "conflicts": 0, "remaining": len(agency_panel.load_outbox())}
    if conn.get("ok"):
        flush_res = agency_panel.flush_outbox(cfg)
        _claimed_cached(force=True)
    estado = _estado_equipo(conn=conn)
    return {
        "ok": True,
        "connected": estado["connected"],
        "error": estado["error"],
        "claimed_count": estado["claimed_count"],
        "flush": flush_res,
        "equipo": estado,
    }


def _sincronizar_equipo() -> dict:
    cfg = agency_panel.AgencyPanelConfig.from_env()
    flush_res = agency_panel.flush_outbox(cfg)
    claimed = _claimed_cached(force=True)
    conn = agency_panel.test_connection(cfg)
    estado = _estado_equipo(conn=conn)
    return {
        "ok": True,
        "flush": flush_res,
        "claimed_count": claimed.get("count", 0),
        "equipo": estado,
    }


def _check_remoto_local(lead, cc: str) -> dict:
    cached = _claimed_cache.get("data")
    if cached is None and agency_panel.CLAIMED_CACHE_FILE.exists():
        raw = read_json(agency_panel.CLAIMED_CACHE_FILE, None)
        if isinstance(raw, dict):
            cached = raw
    if not isinstance(cached, dict):
        return {"ok": False, "offline": True, "claimed": False, "match": None}

    wa_e164 = para_whatsapp(lead, cc).e164
    phone_keys = [
        p for p in (
            wa_e164,
            agency_panel.normalize_phone_dedupe(wa_e164, cc) if wa_e164 else None,
            agency_panel.normalize_phone_dedupe(lead.telefono, cc) if lead.telefono else None,
            agency_panel.normalize_phone_dedupe(lead.whatsapp_verificado, cc) if lead.whatsapp_verificado else None,
        ) if p
    ]
    by_phone = cached.get("byPhone") or {}
    phones = set(cached.get("phones") or [])
    for p in phone_keys:
        if p in by_phone or p in phones:
            return {"ok": True, "offline": True, "claimed": True, "from_cache": True, "match": by_phone.get(p)}

    lead_emails = [(lead.email or "").strip().lower(), *((e or "").strip().lower() for e in (lead.emails or []))]
    by_email = cached.get("byEmail") or {}
    emails = {str(e).strip().lower() for e in (cached.get("emails") or [])}
    for em in lead_emails:
        if em and (em in by_email or em in emails):
            return {"ok": True, "offline": True, "claimed": True, "from_cache": True, "match": by_email.get(em)}

    dom = agency_panel.extract_domain_normalized(lead.url)
    by_domain = cached.get("byDomain") or {}
    domains = {str(d).strip().lower() for d in (cached.get("domains") or [])}
    if dom and (dom in by_domain or dom in domains):
        return {"ok": True, "offline": True, "claimed": True, "from_cache": True, "match": by_domain.get(dom)}

    return {"ok": False, "offline": True, "claimed": False, "match": None}


def _check_remoto(datos: dict) -> tuple[dict, int]:
    pais, lead_id = datos.get("pais"), datos.get("id")
    if pais not in PAISES_VALIDOS or not lead_id:
        return {"ok": False, "error": "Faltan datos."}, 400
    lead = next((l for l in _leads(pais) if l.id == lead_id), None)
    if lead is None:
        return {"ok": False, "error": "Lead no encontrado."}, 404
    cc = _CC_POR_PAIS[pais]
    current_user = (agency_panel.AgencyPanelConfig.from_env().user_id or "").strip().lower()
    res = agency_panel.check_prospect_remote(lead, cc=cc)
    if res.get("offline"):
        local_res = _check_remoto_local(lead, cc)
        if local_res.get("claimed"):
            res = local_res
    if res.get("claimed") and _es_pendiente_propio(res.get("match"), current_user):
        return {**res, "claimed": False, "own_pending": True}, 200
    return res, 200


# ─────────────────────────────── HTTP ───────────────────────────────

class _Handler(BaseHTTPRequestHandler):
    ultimo_pedido = time.monotonic()

    def log_message(self, *args) -> None:
        pass

    def _responder(self, codigo: int, cuerpo: bytes, tipo: str) -> None:
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(cuerpo)

    def _json(self, datos, codigo: int = 200) -> None:
        self._responder(codigo, json.dumps(datos, ensure_ascii=False).encode("utf-8"),
                        "application/json; charset=utf-8")

    def _read_json_body(self) -> dict:
        largo = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(largo) if largo > 0 else b"{}"
        if not raw:
            return {}
        try:
            data = json.loads(raw)
            return data if isinstance(data, dict) else {}
        except ValueError:
            return {}

    def do_GET(self) -> None:
        _Handler.ultimo_pedido = time.monotonic()
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        pais = q.get("pais")
        if url.path == "/":
            self._responder(200, _PAGINA.read_bytes(), "text/html; charset=utf-8")
        elif url.path == "/api/inicio":
            self._json({"relojes": _relojes(), "busquedas": _busquedas(), "trabajo": _estado_trabajo(),
                        "pendientes": {p: sum(1 for l in _leads(p) if l.estado in _LISTOS)
                                       for p in PAISES_VALIDOS},
                        "equipo": _estado_equipo(check_remote=False)})
        elif url.path == "/api/leads":
            self._json([_fila(p, l) for p in PAISES_VALIDOS for l in _leads(p)])
        elif url.path == "/api/cola" and pais in PAISES_VALIDOS:
            self._json(_cola(pais))
        elif url.path == "/api/lead" and pais in PAISES_VALIDOS:
            d = _detalle(pais, q.get("id", ""))
            self._json(d or {"error": "no existe"}, 200 if d else 404)
        elif url.path == "/api/captura" and pais in PAISES_VALIDOS:
            ruta = _captura(pais, q.get("id", ""))
            if ruta:
                tipo = "image/png" if ruta.suffix.lower() == ".png" else "image/jpeg"
                self._responder(200, ruta.read_bytes(), tipo)
            else:
                self._responder(404, b"sin captura", "text/plain")
        elif url.path == "/api/trabajo":
            self._json(_estado_trabajo())
        elif url.path == "/api/equipo":
            self._json(_estado_equipo())
        elif url.path == "/api/actualizacion":
            self._json(updater.check_updates(force=q.get("forzar") in ("1", "true")))
        elif url.path == "/api/remoto/opportunities":
            cfg = agency_panel.AgencyPanelConfig.from_env()
            params = {
                k: q[k]
                for k in ("rubro", "search", "status", "is_referral", "owner_id", "origin_channel")
                if q.get(k)
            }
            viewer = q.get("viewer_user_id") or cfg.user_id
            if viewer:
                params["viewer_user_id"] = viewer
            st, data = agency_panel.panel_api_request("GET", "opportunities", params=params, config=cfg)
            self._json(data, st)
        elif url.path == "/api/remoto/check":
            params = {k: q[k] for k in ("phone", "email", "domain") if q.get(k)}
            st, data = agency_panel.panel_api_request("GET", "opportunities/check", params=params)
            self._json(data, st)
        elif url.path == "/api/remoto/bookings":
            params = {k: q[k] for k in ("status", "owner_id") if q.get(k)}
            st, data = agency_panel.panel_api_request("GET", "bookings", params=params)
            self._json(data, st)
        elif url.path == "/api/remoto/capacity":
            params = {k: q[k] for k in ("week", "offerId", "materialAndDepositConfirmed") if q.get(k)}
            st, data = agency_panel.panel_api_request("GET", "capacity", params=params)
            self._json(data, st)
        elif url.path == "/api/remoto/quote":
            params = {k: q[k] for k in ("opportunityId", "includeCatalog") if q.get(k)}
            st, data = agency_panel.panel_api_request("GET", "quote", params=params)
            self._json(data, st)
        elif url.path == "/api/cotizador/catalogo":
            catalog_path = Path(__file__).resolve().parents[3] / "agencia" / "config" / "catalog.json"
            try:
                if catalog_path.is_file():
                    data = json.loads(catalog_path.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        self._json({"ok": True, "source": "workspace", "catalog": data}, 200)
                        return
            except (OSError, ValueError):
                pass
            self._json({"ok": False}, 200)
        elif url.path == "/api/remoto/metrics":
            params = {
                k: q[k]
                for k in ("spend_prospector", "spend_google_ads", "spend_meta_ads",
                          "spend_organic_direct", "spend_referrals")
                if q.get(k) not in (None, "")
            }
            st, data = agency_panel.panel_api_request("GET", "metrics", params=params)
            self._json(data, st)
        else:
            self._responder(404, b"no existe", "text/plain")

    def do_POST(self) -> None:
        _Handler.ultimo_pedido = time.monotonic()
        datos = self._read_json_body()
        ruta = urlparse(self.path).path
        if ruta == "/api/equipo":
            return self._json(_guardar_equipo(datos), 200)
        if ruta == "/api/equipo/sincronizar":
            return self._json(_sincronizar_equipo(), 200)
        if ruta == "/api/check_remoto":
            resp, codigo = _check_remoto(datos)
            return self._json(resp, codigo)
        if ruta == "/api/remoto/opportunities":
            cfg = agency_panel.AgencyPanelConfig.from_env()
            payload = dict(datos)
            if cfg.user_id:
                if not (payload.get("mined_by_user_id") or payload.get("minedByUserId")):
                    payload["mined_by_user_id"] = cfg.user_id
                if not (payload.get("sales_owner_id") or payload.get("salesOwnerId")):
                    payload["sales_owner_id"] = cfg.user_id
            st, data = agency_panel.panel_api_request("POST", "opportunities", body=payload, config=cfg)
            if st in (200, 201):
                _invalidar_cache_claimed()
            return self._json(data, st)
        if ruta == "/api/remoto/importar":
            from ..integrations.importar import parsear_prospectos_texto, subir_lote_prospectos
            rubro_default = str(datos.get("rubro") or "").strip()
            canal = str(datos.get("canal") or "whatsapp").strip() or "whatsapp"
            origen = str(datos.get("origen") or "prospector").strip() or "prospector"
            items = datos.get("items")
            if not isinstance(items, list):
                items = parsear_prospectos_texto(str(datos.get("texto") or ""), rubro_default=rubro_default)
            if not items:
                return self._json({"ok": False, "error": "No se detectaron prospectos válidos."}, 400)
            res = subir_lote_prospectos(
                items,
                rubro_default=rubro_default,
                origen=origen,
                canal=canal,
            )
            if res.get("creados") or res.get("actualizados"):
                _invalidar_cache_claimed()
            return self._json(res, 200 if res.get("total") else 400)
        if ruta == "/api/remoto/bookings/cancel":
            st, data = agency_panel.panel_api_request(
                "PATCH", "bookings", body={**datos, "action": "cancel"}
            )
            return self._json(data, st)
        if ruta == "/api/remoto/bookings":
            method = "PATCH" if datos.get("action") in ("cancel", "reschedule") else "POST"
            st, data = agency_panel.panel_api_request(method, "bookings", body=datos)
            return self._json(data, st)
        if ruta == "/api/remoto/capacity":
            cfg = agency_panel.AgencyPanelConfig.from_env()
            payload = dict(datos)
            if cfg.user_id and payload.get("action") not in ("release", "complete"):
                if not (payload.get("ownerId") or payload.get("owner_id")):
                    payload["ownerId"] = cfg.user_id
            st, data = agency_panel.panel_api_request("POST", "capacity", body=payload, config=cfg)
            return self._json(data, st)
        if ruta == "/api/actualizacion/aplicar":
            codigo, res = updater.apply_update(busy_check=lambda: bool(_trabajo.get("activo")))
            self._json(res, codigo)
            if codigo == 200 and res.get("updated") and res.get("needs_restart") and _servidor_http is not None:
                threading.Timer(0.35, _reiniciar_servidor).start()
            return
        if ruta == "/api/remoto/quote":
            st, data = agency_panel.panel_api_request("POST", "quote", body=datos)
            return self._json(data, st)
        if ruta == "/api/buscar":
            ok, msg = _iniciar_busqueda(datos)
        elif ruta == "/api/cancelar":
            _trabajo["cancelado"] = True
            if proc := _trabajo.get("proc"):
                proc.terminate()
            ok, msg = True, "ok"
        elif ruta == "/api/marcar":
            ok, msg = _marcar(datos)
        elif ruta == "/api/abrir":
            ok, msg = _abrir(datos.get("url", "")), "ok"
        elif ruta == "/api/copiar_captura" and datos.get("pais") in PAISES_VALIDOS:
            captura = _captura(datos["pais"], datos.get("id", ""))
            ok = bool(captura) and _copiar_captura(captura)
            msg = "ok" if ok else "No pude copiar la captura."
        else:
            ok, msg = False, "no existe"
        self._json({"ok": ok, "mensaje": msg}, 200 if ok else 400)

    def do_PATCH(self) -> None:
        _Handler.ultimo_pedido = time.monotonic()
        datos = self._read_json_body()
        ruta = urlparse(self.path).path
        if ruta == "/api/remoto/opportunities":
            st, data = agency_panel.panel_api_request("PATCH", "opportunities", body=datos)
            if st == 200:
                _invalidar_cache_claimed()
            return self._json(data, st)
        if ruta == "/api/remoto/bookings":
            st, data = agency_panel.panel_api_request("PATCH", "bookings", body=datos)
            return self._json(data, st)
        self._json({"ok": False, "error": "no existe"}, 404)


def main() -> int:
    global _servidor_http
    servidor = ThreadingHTTPServer(("127.0.0.1", PUERTO), _Handler)
    _servidor_http = servidor

    def vigilar() -> None:
        # Red de seguridad por si la app se cerró sin apagarlo: sin pedidos ni
        # búsqueda en curso durante 10 minutos, no hay razón para seguir.
        while _trabajo.get("activo") or time.monotonic() - _Handler.ultimo_pedido < APAGAR_TRAS_S:
            time.sleep(30)
        servidor.shutdown()

    threading.Thread(target=vigilar, daemon=True).start()
    try:
        servidor.serve_forever()
    finally:
        _servidor_http = None
    return 0


if __name__ == "__main__":
    sys.exit(main())
