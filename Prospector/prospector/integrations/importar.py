"""Carga rápida y masiva de prospectos hacia el panel compartido (D1).

Pensado para dos usos frecuentes:
1. Desde terminal o desde Claude (`py -m prospector cargar` / `importar`),
   aceptando texto pegado, CSV, TSV o JSON sin fricción.
2. Desde el botón «Pegar lista» de `Prospector.exe`.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from . import agency_panel

_BULLET_RE = re.compile(r"^(?:[-*•]+|\d+[.)])\s+")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_URL_RE = re.compile(r"^(?:https?://|www\.)|[a-z0-9-]+\.[a-z]{2,}(?:/.*)?$", re.I)

_HEADER_MAP = {
    "nombre": "nombre",
    "empresa": "nombre",
    "negocio": "nombre",
    "company": "nombre",
    "company_name": "nombre",
    "razon_social": "nombre",
    "telefono": "telefono",
    "tel": "telefono",
    "phone": "telefono",
    "whatsapp": "telefono",
    "celular": "telefono",
    "contact_phone": "telefono",
    "rubro": "rubro",
    "nicho": "rubro",
    "sector": "rubro",
    "categoria": "rubro",
    "email": "email",
    "mail": "email",
    "correo": "email",
    "contact_email": "email",
    "web": "web",
    "url": "web",
    "sitio": "web",
    "website": "web",
    "first_seen_asset": "web",
    "contacto": "contacto",
    "contact_name": "contacto",
    "nota": "nota",
    "notas": "nota",
    "notes": "nota",
    "canal": "canal",
    "response_channel": "canal",
}


def _clean(val: Any) -> str | None:
    if val is None:
        return None
    text = str(val).strip()
    return text or None


def _looks_like_phone(token: str) -> bool:
    if "wa.me/" in token.lower() or "whatsapp.com" in token.lower():
        return True
    if "@" in token or re.search(r"[a-zA-Z]{4,}", token):
        return False
    digits = re.sub(r"\D+", "", token)
    return 8 <= len(digits) <= 16


def _normalize_item(raw: dict[str, Any], *, rubro_default: str = "") -> dict[str, str | None] | None:
    mapped: dict[str, str | None] = {}
    for key, val in raw.items():
        norm_key = _HEADER_MAP.get(str(key).strip().lower())
        if norm_key and not mapped.get(norm_key):
            mapped[norm_key] = _clean(val)

    nombre = mapped.get("nombre")
    if not nombre or len(nombre) < 2:
        return None
    return {
        "nombre": nombre,
        "telefono": mapped.get("telefono"),
        "rubro": mapped.get("rubro") or (_clean(rubro_default)),
        "email": mapped.get("email"),
        "web": mapped.get("web"),
        "contacto": mapped.get("contacto"),
        "nota": mapped.get("nota"),
        "canal": mapped.get("canal"),
    }


def _parse_free_line(line: str, *, rubro_default: str = "") -> dict[str, str | None] | None:
    cleaned = _BULLET_RE.sub("", line.strip()).strip()
    if not cleaned:
        return None

    for sep in ("|", "\t", ";", ","):
        if sep in cleaned:
            parts = [p.strip() for p in cleaned.split(sep) if p.strip()]
            break
    else:
        if " - " in cleaned:
            parts = [p.strip() for p in cleaned.split(" - ") if p.strip()]
        else:
            parts = [cleaned]

    telefono: str | None = None
    email: str | None = None
    web: str | None = None
    text_parts: list[str] = []

    for part in parts:
        if not email and _EMAIL_RE.match(part):
            email = part.lower()
        elif not telefono and _looks_like_phone(part):
            telefono = part
        elif not web and _URL_RE.match(part) and " " not in part:
            web = part
        else:
            text_parts.append(part)

    if not text_parts:
        return None

    nombre = text_parts[0]
    if len(nombre) < 2:
        return None
    rubro = text_parts[1] if len(text_parts) >= 2 else _clean(rubro_default)
    nota = " · ".join(text_parts[2:]) if len(text_parts) >= 3 else None

    return {
        "nombre": nombre,
        "telefono": telefono,
        "rubro": rubro,
        "email": email,
        "web": web,
        "contacto": None,
        "nota": nota,
        "canal": None,
    }


def parsear_prospectos_texto(texto: str, *, rubro_default: str = "") -> list[dict[str, str | None]]:
    """Convierte JSON, CSV/TSV o texto libre (una línea por prospecto) en registros limpios."""
    raw = (texto or "").lstrip("\ufeff").strip()
    if not raw:
        return []

    if raw[0] in "[{":
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            for key in ("prospectos", "leads", "items", "opportunities"):
                if isinstance(parsed.get(key), list):
                    parsed = parsed[key]
                    break
            else:
                parsed = [parsed]
        if isinstance(parsed, list):
            out: list[dict[str, str | None]] = []
            for entry in parsed:
                if isinstance(entry, dict):
                    item = _normalize_item(entry, rubro_default=rubro_default)
                    if item:
                        out.append(item)
            return out

    lines = [ln for ln in raw.splitlines() if ln.strip()]
    if lines:
        first_line = lines[0].strip()
        for delim in (",", ";", "\t"):
            if delim in first_line:
                cols = [c.strip().lower() for c in next(csv.reader([first_line], delimiter=delim))]
                if any(c in _HEADER_MAP for c in cols):
                    reader = csv.DictReader(io.StringIO(raw), delimiter=delim)
                    out_csv: list[dict[str, str | None]] = []
                    for row in reader:
                        if not row:
                            continue
                        item = _normalize_item(row, rubro_default=rubro_default)
                        if item:
                            out_csv.append(item)
                    return out_csv

    out_lines: list[dict[str, str | None]] = []
    for line in lines:
        item = _parse_free_line(line, rubro_default=rubro_default)
        if item:
            out_lines.append(item)
    return out_lines


def cargar_archivo_prospectos(
    ruta: Path | str,
    *,
    rubro_default: str = "",
) -> list[dict[str, str | None]]:
    """Lee un archivo `.json`, `.csv`, `.tsv` o `.txt` y devuelve prospectos normalizados."""
    text = Path(ruta).read_text(encoding="utf-8-sig")
    return parsear_prospectos_texto(text, rubro_default=rubro_default)


def _build_import_payload(
    item: dict[str, Any],
    *,
    rubro_default: str,
    origen: str,
    canal: str,
    user_id: str | None,
    now_iso: str,
) -> dict[str, Any]:
    nombre = str(item.get("nombre") or item.get("company_name") or "").strip()
    telefono = _clean(item.get("telefono") or item.get("contact_phone"))
    email = _clean(item.get("email") or item.get("contact_email"))
    if email:
        email = email.lower()
    web = _clean(item.get("web") or item.get("first_seen_asset"))
    rubro = _clean(item.get("rubro")) or _clean(rubro_default)
    contacto = _clean(item.get("contacto") or item.get("contact_name"))
    nota = _clean(item.get("nota") or item.get("notes"))
    resp_channel = agency_panel.normalize_response_channel(_clean(item.get("canal")) or canal) or "whatsapp"
    if resp_channel not in {"whatsapp", "email", "phone", "web", "meeting"}:
        resp_channel = "whatsapp"

    phone_norm = agency_panel.normalize_phone_dedupe(telefono) if telefono else None
    domain_norm = agency_panel.extract_domain_normalized(web) if web else None

    seed_id = phone_norm or email or domain_norm or nombre.lower()
    digest = hashlib.sha256(f"{origen}|import|{seed_id}".encode("utf-8")).hexdigest()[:24]
    dedupe_key = f"{origen}:{digest}"

    payload: dict[str, Any] = {
        "company_name": nombre,
        "contact_name": contacto,
        "contact_email": email,
        "contact_phone": telefono,
        "rubro": rubro,
        "phone_normalized": phone_norm,
        "domain_normalized": domain_norm,
        "first_seen_asset": web,
        "origin_channel": origen,
        "response_channel": resp_channel,
        "status": "registered",
        "contacted_at": now_iso,
        "notes": nota,
        "dedupe_key": dedupe_key,
    }
    if user_id:
        payload["mined_by_user_id"] = user_id
        payload["sales_owner_id"] = user_id
    return payload


def subir_lote_prospectos(
    items: Iterable[dict[str, Any]],
    *,
    rubro_default: str = "",
    origen: str = "prospector",
    canal: str = "whatsapp",
    usuario: str | None = None,
    config: agency_panel.AgencyPanelConfig | None = None,
    opener: Callable[..., Any] | None = None,
    outbox_path: Path | str | None = None,
) -> dict[str, Any]:
    """Sube una lista de prospectos a `/api/panel/opportunities` respetando duplicados y offline outbox."""
    cfg = config if config is not None else agency_panel.AgencyPanelConfig.from_env()
    resolved_user = _clean(usuario) or _clean(cfg.user_id)
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")

    creados = 0
    actualizados = 0
    conflictos = 0
    pendientes = 0
    errores = 0
    detalle: list[dict[str, Any]] = []

    for raw in items:
        if not isinstance(raw, dict):
            continue
        nombre = str(raw.get("nombre") or raw.get("company_name") or "").strip()
        if len(nombre) < 2:
            errores += 1
            detalle.append({"nombre": nombre or "(vacío)", "estado": "error", "error": "Nombre inválido"})
            continue

        payload = _build_import_payload(
            raw,
            rubro_default=rubro_default,
            origen=origen,
            canal=canal,
            user_id=resolved_user,
            now_iso=now_iso,
        )
        dedupe_key = payload["dedupe_key"]

        if not cfg.enabled:
            errores += 1
            detalle.append({
                "nombre": nombre,
                "telefono": payload.get("contact_phone"),
                "estado": "error",
                "error": "Equipo no configurado",
            })
            continue

        code, body = agency_panel.panel_api_request(
            "POST",
            "opportunities",
            body=payload,
            config=cfg,
            opener=opener,
        )
        if code == 201:
            creados += 1
            detalle.append({
                "nombre": nombre,
                "telefono": payload.get("contact_phone"),
                "rubro": payload.get("rubro"),
                "estado": "creado",
            })
        elif code == 200:
            actualizados += 1
            detalle.append({
                "nombre": nombre,
                "telefono": payload.get("contact_phone"),
                "rubro": payload.get("rubro"),
                "estado": "actualizado",
            })
        elif code == 409:
            conflictos += 1
            dueno = body.get("existingOwnerName") or body.get("existingOwnerId") or "otro compañero"
            detalle.append({
                "nombre": nombre,
                "telefono": payload.get("contact_phone"),
                "rubro": payload.get("rubro"),
                "estado": "conflicto",
                "dueno": dueno,
                "mensaje": body.get("message") or f"Ya contactado por {dueno}",
            })
        elif code == 503 or body.get("offline") or code >= 500:
            err = str(body.get("error") or body.get("message") or f"HTTP {code}")
            agency_panel._enqueue_outbox(dedupe_key, payload, err, outbox_path=outbox_path)
            pendientes += 1
            detalle.append({
                "nombre": nombre,
                "telefono": payload.get("contact_phone"),
                "rubro": payload.get("rubro"),
                "estado": "pendiente",
                "error": err,
            })
        else:
            errores += 1
            err = str(body.get("message") or body.get("error") or f"HTTP {code}")
            detalle.append({
                "nombre": nombre,
                "telefono": payload.get("contact_phone"),
                "estado": "error",
                "error": err,
            })

    return {
        "ok": errores == 0,
        "total": creados + actualizados + conflictos + pendientes + errores,
        "creados": creados,
        "actualizados": actualizados,
        "conflictos": conflictos,
        "pendientes": pendientes,
        "errores": errores,
        "detalle": detalle,
    }
