"""Integración opt-in con el endpoint `/panel` de la agencia.

Módulo desacoplado y opcional: si `AGENCY_PANEL_URL` (o `data/equipo_config.json`)
no está configurado, no realiza llamadas de red y devuelve un resultado omitido
sin afectar el flujo normal de Prospector. Todos los errores de red, HTTP o
serialización se capturan y registran de forma segura.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import parse_qs, urlencode, urlparse

from .. import config as prospector_config
from ..calificacion import potencial_comercial, prioridad_oportunidad
from ..logging_setup import get_logger
from ..models import Lead
from ..storage import read_json, write_json
from ..telefono import para_whatsapp
from ..utils import lead_id as make_lead_id

log = get_logger("integrations.agency_panel")

ORIGIN_CHANNEL = "prospector"
DEFAULT_TIMEOUT_S = 5.0
CHECK_TIMEOUT_S = 2.5

EQUIPO_CONFIG_FILE = prospector_config.BASE_DIR / "data" / "equipo_config.json"
OUTBOX_FILE = prospector_config.BASE_DIR / "data" / "panel_outbox.json"
CLAIMED_CACHE_FILE = prospector_config.BASE_DIR / "data" / "claimed_cache.json"

_VALID_RESPONSE_CHANNELS = {"whatsapp", "email", "phone", "web"}
_CHANNEL_ALIASES = {
    "telefono": "phone",
    "tel": "phone",
    "teléfono": "phone",
}
_VALID_OPPORTUNITY_STATUSES = {
    "registered",
    "qualified",
    "validated",
    "quoted",
    "deposit_paid",
    "in_delivery",
    "delivered",
    "closed_lost",
    "on_hold",
}
_STATUS_MAP = {
    "nuevo": "registered",
    "crudo": "registered",
    "auditado": "registered",
    "redactado": "registered",
    "listo": "registered",
    "listo_whatsapp": "registered",
    "enviado": "registered",
    "enviado_whatsapp": "registered",
    "sin_whatsapp": "registered",
    "revisar_web": "registered",
    "respondido": "qualified",
    "boceto_enviado": "qualified",
    "propuesta_enviada": "quoted",
    "descartado": "closed_lost",
    "baja": "closed_lost",
    "rebotado": "closed_lost",
}

_IGNORED_SOCIAL_OR_PLATFORM_HOSTS = {
    "instagram.com",
    "facebook.com",
    "fb.com",
    "wa.me",
    "whatsapp.com",
    "api.whatsapp.com",
    "linktr.ee",
    "google.com",
    "goo.gl",
    "maps.app.goo.gl",
    "maps.google.com",
    "linkedin.com",
    "tiktok.com",
    "youtube.com",
    "x.com",
    "twitter.com",
    "t.me",
}


def _empty_claimed() -> dict[str, Any]:
    return {
        "phones": [],
        "emails": [],
        "domains": [],
        "byPhone": {},
        "byDomain": {},
        "count": 0,
    }


def _parse_timeout(raw: str | None, default: float = DEFAULT_TIMEOUT_S) -> float:
    try:
        value = float((raw or "").strip() or default)
        return value if value > 0 else default
    except (TypeError, ValueError):
        return default


def _is_valid_http_url(url: str) -> bool:
    if not url:
        return False
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _derive_endpoint(url: str, suffix: str = "") -> str:
    """Normaliza URL base o completa al endpoint `/api/panel/opportunities{suffix}` o `/api/panel/...`."""
    clean = (url or "").strip().rstrip("/")
    if not clean:
        return ""
    try:
        parsed = urlparse(clean)
    except ValueError:
        return clean
    path = parsed.path.rstrip("/")
    if suffix.startswith("/api/panel"):
        if path.endswith("/api/panel/opportunities"):
            root = clean[: -len("/api/panel/opportunities")]
        elif path.endswith("/api/panel"):
            root = clean[: -len("/api/panel")]
        else:
            root = clean
        return f"{root}{suffix}"
    if path.endswith("/api/panel/opportunities"):
        base_opp = clean
    elif path.endswith("/api/panel"):
        base_opp = f"{clean}/opportunities"
    elif not path:
        base_opp = f"{clean}/api/panel/opportunities"
    else:
        base_opp = clean
    return f"{base_opp}{suffix}"


def _resolve_path(path: Path | str | None, default: Path) -> Path:
    return Path(path) if path is not None else default


def load_local_config(path: Path | str | None = None) -> dict[str, Any]:
    """Lee la configuración local del equipo (`Prospector/data/equipo_config.json`)."""
    target = _resolve_path(path, EQUIPO_CONFIG_FILE)
    if not target.exists():
        return {}
    data = read_json(target, {})
    return data if isinstance(data, dict) else {}


def save_local_config(data: dict[str, Any], path: Path | str | None = None) -> Path:
    """Guarda la configuración local del equipo creando `data/` si no existe."""
    target = _resolve_path(path, EQUIPO_CONFIG_FILE)
    target.parent.mkdir(parents=True, exist_ok=True)
    write_json(target, dict(data))
    return target


@dataclass(slots=True)
class AgencyPanelConfig:
    """Configuración del endpoint remoto `/panel` desde env con fallback a `equipo_config.json`."""

    url: str = ""
    token: str = ""
    cf_access_client_id: str = ""
    cf_access_client_secret: str = ""
    timeout_s: float = DEFAULT_TIMEOUT_S
    user_id: str = ""

    def __post_init__(self) -> None:
        self.url = (self.url or "").strip()
        self.token = (self.token or "").strip()
        self.cf_access_client_id = (self.cf_access_client_id or "").strip()
        self.cf_access_client_secret = (self.cf_access_client_secret or "").strip()
        self.user_id = (self.user_id or "").strip()
        self.timeout_s = _parse_timeout(str(self.timeout_s), DEFAULT_TIMEOUT_S)

    @property
    def enabled(self) -> bool:
        return _is_valid_http_url(self.url)

    @property
    def opportunities_url(self) -> str:
        return _derive_endpoint(self.url, "")

    @property
    def claimed_url(self) -> str:
        return _derive_endpoint(self.url, "/claimed")

    @property
    def check_url(self) -> str:
        return _derive_endpoint(self.url, "/check")

    @classmethod
    def from_env(cls, *, config_path: Path | str | None = None) -> "AgencyPanelConfig":
        local = load_local_config(config_path)

        def _pick(env_key: str, local_key: str) -> str:
            val = os.environ.get(env_key, "").strip()
            if val:
                return val
            return str(local.get(local_key) or "").strip()

        timeout_raw = os.environ.get("AGENCY_PANEL_TIMEOUT_S", "").strip()
        if not timeout_raw and local.get("timeout_s") is not None:
            timeout_raw = str(local.get("timeout_s"))

        return cls(
            url=_pick("AGENCY_PANEL_URL", "url"),
            token=_pick("AGENCY_PANEL_TOKEN", "token"),
            cf_access_client_id=_pick("CF_ACCESS_CLIENT_ID", "cf_access_client_id"),
            cf_access_client_secret=_pick("CF_ACCESS_CLIENT_SECRET", "cf_access_client_secret"),
            timeout_s=_parse_timeout(timeout_raw),
            user_id=_pick("PROSPECTOR_USER_ID", "user_id"),
        )


@dataclass(slots=True)
class PanelSyncResult:
    """Resultado de un intento de envío al panel, sin lanzar excepciones."""

    ok: bool
    sent: bool
    skipped: bool
    dedupe_key: str
    status_code: int | None = None
    error: str | None = None
    response_body: str | None = None
    conflict: bool = False
    existing_owner_id: str | None = None
    existing_owner_name: str | None = None


def _extract_phone_digits(raw: str) -> tuple[str, bool]:
    """Extrae dígitos crudos desde teléfono o enlace `wa.me` / `api.whatsapp.com`."""
    trimmed = raw.strip()
    wa_match = re.search(r"wa\.me/(\d{6,16})", trimmed, re.I)
    if wa_match:
        return wa_match.group(1), True

    if re.match(r"^https?://", trimmed, re.I):
        try:
            parsed = urlparse(trimmed)
            qp = parse_qs(parsed.query).get("phone") or []
            if qp:
                d = re.sub(r"\D+", "", qp[0])
                if d:
                    return d, True
        except ValueError:
            pass

    cleaned_for_prefix = re.sub(r"[^\d+]", "", trimmed)
    had_plus = cleaned_for_prefix.startswith("+")
    digits = re.sub(r"\D+", "", cleaned_for_prefix)
    if had_plus:
        return digits, True
    if digits.startswith("00") and len(digits) > 10:
        return digits[2:], True
    return digits, False


def normalize_phone_dedupe(raw: str | None, cc: str = "54") -> str | None:
    """Normaliza un teléfono a E.164 sin `+` alineado con `agencia/src/lib/phone.ts`.

    Para Argentina (`54`), unifica `+54 9 11 5555-1234`, `011 15 5555-1234`,
    `11 5555-1234` y `541155551234` a `5491155551234`.
    """
    if not isinstance(raw, str):
        return None
    trimmed = raw.strip()
    if not trimmed:
        return None

    digits, had_intl_prefix = _extract_phone_digits(trimmed)
    if len(digits) < 8 or len(digits) > 15:
        return None

    if cc == "54":
        if had_intl_prefix and not digits.startswith("54"):
            return digits

        if not digits.startswith("54") and not digits.startswith("0"):
            if (digits.startswith("34") and len(digits) == 11) or (
                digits.startswith("1") and len(digits) == 11
            ):
                return digits

        national = digits
        if national.startswith("54"):
            national = national[2:].lstrip("0")
            if national.startswith("9") and len(national) >= 11:
                national = national[1:].lstrip("0")
        else:
            national = national.lstrip("0")

        if len(national) == 12:
            match15 = re.fullmatch(r"(\d{2,4})15(\d{6,8})", national)
            if match15:
                national = f"{match15.group(1)}{match15.group(2)}"

        if len(national) == 10:
            return f"549{national}"
        if 8 <= len(national) <= 13:
            return digits if digits.startswith("54") else f"54{national}"
        return None

    return digits


def extract_domain_normalized(url: str | None) -> str | None:
    """Extrae el host en minúsculas sin `www.`, excluyendo redes sociales y plataformas."""
    if not isinstance(url, str):
        return None
    trimmed = url.strip()
    if not trimmed:
        return None

    candidate = trimmed if re.match(r"^https?://", trimmed, re.I) else f"https://{trimmed}"
    try:
        parsed = urlparse(candidate)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower().removeprefix("www.")
    if not host or "." not in host:
        return None
    if host in _IGNORED_SOCIAL_OR_PLATFORM_HOSTS or any(
        host.endswith(f".{ignored}") for ignored in _IGNORED_SOCIAL_OR_PLATFORM_HOSTS
    ):
        return None
    return host


def normalize_response_channel(raw: str | None) -> str:
    """Normaliza aliases locales (`telefono`) al catálogo del panel (`phone`)."""
    cleaned = (raw or "").strip().lower()
    return _CHANNEL_ALIASES.get(cleaned, cleaned)


def map_lead_status(estado: str | None) -> str:
    """Traduce `Lead.estado` al catálogo `OPPORTUNITY_STATUSES` para evitar 400."""
    cleaned = (estado or "").strip().lower()
    if cleaned in _STATUS_MAP:
        return _STATUS_MAP[cleaned]
    if cleaned in _VALID_OPPORTUNITY_STATUSES:
        return cleaned
    return "registered"


def infer_response_channel(lead: Lead, override: str | None = None) -> str:
    """Determina el canal de respuesta normalizado (`whatsapp`, `email`, `phone`, `web`)."""
    if override and override.strip():
        return normalize_response_channel(override)
    if lead.canal and lead.canal.strip():
        return normalize_response_channel(lead.canal)
    if (
        lead.estado in {"listo_whatsapp", "enviado_whatsapp", "sin_whatsapp"}
        or lead.whatsapp_verificado
    ):
        return "whatsapp"
    if lead.email or lead.emails:
        return "email"
    if lead.telefono:
        return "phone"
    if lead.url:
        return "web"
    return "whatsapp"


def _build_notes(lead: Lead, note: str = "") -> str | None:
    """Combina la nota de respuesta con metadatos del lead sin pasar de 2000 caracteres."""
    base_note = (note or lead.nota_respuesta or "").strip()
    meta: list[str] = []
    if lead.id:
        meta.append(f"lead_id={lead.id}")
    if lead.nicho:
        meta.append(f"nicho={lead.nicho.strip()}")
    if lead.audit:
        meta.append(f"audit={lead.audit.score}/100 ({lead.audit.veredicto})")
    meta.append(f"potencial={potencial_comercial(lead)}")
    meta.append(f"prioridad={prioridad_oportunidad(lead)}")
    if lead.estado:
        meta.append(f"estado_prospector={lead.estado}")
    if lead.respondido_el:
        meta.append(f"respondido_el={lead.respondido_el}")
    elif lead.enviado_el:
        meta.append(f"enviado_el={lead.enviado_el}")

    meta_block = " | ".join(meta)
    if base_note and meta_block:
        combined = f"{base_note}\n[{meta_block}]"
    else:
        combined = base_note or (f"[{meta_block}]" if meta_block else "")
    return combined[:2000] or None


def build_dedupe_key(
    lead: Lead,
    *,
    origin_channel: str = ORIGIN_CHANNEL,
    kind: str = "opportunity",
) -> str:
    """Genera una clave determinista para deduplicar oportunidades en `/panel`."""
    identity = (lead.id or make_lead_id(lead.url, lead.nombre, lead.email)).strip().lower()
    normalized_origin = (origin_channel or ORIGIN_CHANNEL).strip().lower()
    normalized_kind = (kind or "opportunity").strip().lower()
    seed = f"{normalized_origin}|{normalized_kind}|{identity}"
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:24]
    return f"{normalized_origin}:{digest}"


def _lead_phone_normalized(lead: Lead, cc: str | None = None) -> str | None:
    resolved_cc = cc or prospector_config._CC_POR_PAIS.get(prospector_config.PAIS, "54")
    candidates = [
        lead.whatsapp_verificado,
        para_whatsapp(lead, resolved_cc).e164,
        lead.telefono,
    ]
    for raw in candidates:
        if raw:
            normalized = normalize_phone_dedupe(raw, cc=resolved_cc)
            if normalized:
                return normalized
    return None


def build_panel_payload(
    lead: Lead,
    *,
    response_channel: str | None = None,
    kind: str = "opportunity",
    note: str = "",
    user_id: str | None = None,
    cc: str | None = None,
) -> dict[str, Any]:
    """Mapea un `Lead` de Prospector al contrato de `/api/panel/opportunities`."""
    channel = infer_response_channel(lead, override=response_channel)
    if channel not in _VALID_RESPONSE_CHANNELS:
        channel = "whatsapp" if (lead.whatsapp_verificado or lead.telefono) else "email"

    company_name = (lead.nombre or lead.etiqueta or lead.id).strip()
    contact_email = (lead.email or (lead.emails[0] if lead.emails else "") or "").strip() or None
    contact_phone = (lead.whatsapp_verificado or lead.telefono or "").strip() or None
    first_seen_asset = (lead.url or "").strip() or None
    dedupe_key = build_dedupe_key(lead, origin_channel=ORIGIN_CHANNEL, kind=kind)

    payload: dict[str, Any] = {
        "company_name": company_name,
        "contact_email": contact_email,
        "contact_phone": contact_phone,
        "first_seen_asset": first_seen_asset,
        "notes": _build_notes(lead, note=note),
        "origin_channel": ORIGIN_CHANNEL,
        "response_channel": channel,
        "status": map_lead_status(lead.estado),
        "dedupe_key": dedupe_key,
        "rubro": (lead.nicho or "").strip() or None,
        "phone_normalized": _lead_phone_normalized(lead, cc=cc),
        "domain_normalized": extract_domain_normalized(lead.url),
    }
    if lead.enviado_el:
        payload["contacted_at"] = lead.enviado_el
    uid = (user_id or "").strip()
    if uid:
        payload["mined_by_user_id"] = uid
        payload["sales_owner_id"] = uid
    return payload


def _build_headers(
    cfg: AgencyPanelConfig,
    *,
    dedupe_key: str | None = None,
    json_body: bool = False,
) -> dict[str, str]:
    headers: dict[str, str] = {
        "Accept": "application/json",
        "User-Agent": "Prospector-AgencySync/1.0",
    }
    if json_body:
        headers["Content-Type"] = "application/json; charset=utf-8"
    if dedupe_key:
        headers["X-Idempotency-Key"] = dedupe_key
    if cfg.cf_access_client_id and cfg.cf_access_client_secret:
        headers["CF-Access-Client-Id"] = cfg.cf_access_client_id
        headers["CF-Access-Client-Secret"] = cfg.cf_access_client_secret
    if cfg.token:
        headers["Authorization"] = f"Bearer {cfg.token}"
    return headers


def _parse_conflict_owners(resp_text: str) -> tuple[str | None, str | None]:
    if not resp_text:
        return None, None
    try:
        data = json.loads(resp_text)
    except json.JSONDecodeError:
        return None, None
    if not isinstance(data, dict):
        return None, None
    existing = data.get("existing") if isinstance(data.get("existing"), dict) else {}
    opportunity = data.get("opportunity") if isinstance(data.get("opportunity"), dict) else {}
    owner_id = (
        data.get("existing_owner_id")
        or data.get("owner_id")
        or data.get("sales_owner_id")
        or existing.get("sales_owner_id")
        or existing.get("owner_id")
        or opportunity.get("sales_owner_id")
    )
    owner_name = (
        data.get("existing_owner_name")
        or data.get("owner_name")
        or data.get("sales_owner_name")
        or existing.get("owner_name")
        or existing.get("sales_owner_name")
        or opportunity.get("owner_name")
        or opportunity.get("sales_owner_name")
    )
    return (
        str(owner_id).strip() if owner_id else None,
        str(owner_name).strip() if owner_name else None,
    )


def _conflict_result(dedupe_key: str, resp_text: str) -> PanelSyncResult:
    owner_id, owner_name = _parse_conflict_owners(resp_text)
    return PanelSyncResult(
        ok=True,
        sent=False,
        skipped=False,
        dedupe_key=dedupe_key,
        status_code=409,
        response_body=resp_text or None,
        conflict=True,
        existing_owner_id=owner_id,
        existing_owner_name=owner_name,
    )


def load_outbox(outbox_path: Path | str | None = None) -> list[dict[str, Any]]:
    """Lee el outbox offline (`Prospector/data/panel_outbox.json`)."""
    target = _resolve_path(outbox_path, OUTBOX_FILE)
    if not target.exists():
        return []
    data = read_json(target, [])
    return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []


def _enqueue_outbox(
    dedupe_key: str,
    payload: dict[str, Any],
    error: str,
    outbox_path: Path | str | None = None,
) -> None:
    """Guarda payload pendiente deduplicado por `dedupe_key` sin persistir secretos."""
    target = _resolve_path(outbox_path, OUTBOX_FILE)
    items = load_outbox(target)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for item in items:
        if item.get("dedupe_key") == dedupe_key:
            item["payload"] = payload
            item["headers_context"] = {"X-Idempotency-Key": dedupe_key}
            item["attempts"] = int(item.get("attempts") or 0) + 1
            item["last_error"] = error
            item["updated_at"] = now
            write_json(target, items)
            return
    items.append({
        "dedupe_key": dedupe_key,
        "payload": payload,
        "headers_context": {"X-Idempotency-Key": dedupe_key},
        "queued_at": now,
        "attempts": 1,
        "last_error": error,
    })
    write_json(target, items)


def _post_payload(
    payload: dict[str, Any],
    *,
    cfg: AgencyPanelConfig,
    dedupe_key: str,
    opener: Callable[..., Any] | None = None,
) -> tuple[PanelSyncResult, bool]:
    """Ejecuta el POST y devuelve `(PanelSyncResult, retriable)`."""
    body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = _build_headers(cfg, dedupe_key=dedupe_key, json_body=True)
    req = urllib.request.Request(
        cfg.opportunities_url,
        data=body_bytes,
        headers=headers,
        method="POST",
    )
    http_open = opener or urllib.request.urlopen

    try:
        with http_open(req, timeout=cfg.timeout_s) as resp:
            status = getattr(resp, "status", None)
            if status is None and hasattr(resp, "getcode"):
                status = resp.getcode()
            raw_resp = resp.read()
            resp_text = (
                raw_resp.decode("utf-8", errors="replace")
                if isinstance(raw_resp, (bytes, bytearray))
                else str(raw_resp or "")
            )
            status_int = int(status) if status is not None else 200
            if status_int == 409:
                return _conflict_result(dedupe_key, resp_text), False
            if not (200 <= status_int < 300):
                msg = f"HTTP {status_int}"
                return (
                    PanelSyncResult(
                        ok=False,
                        sent=False,
                        skipped=False,
                        dedupe_key=dedupe_key,
                        status_code=status_int,
                        error=msg,
                        response_body=resp_text,
                    ),
                    status_int >= 500,
                )
            return (
                PanelSyncResult(
                    ok=True,
                    sent=True,
                    skipped=False,
                    dedupe_key=dedupe_key,
                    status_code=status_int,
                    response_body=resp_text,
                ),
                False,
            )
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        if exc.code == 409:
            return _conflict_result(dedupe_key, err_body), False
        msg = f"HTTP {exc.code}: {exc.reason}"
        return (
            PanelSyncResult(
                ok=False,
                sent=False,
                skipped=False,
                dedupe_key=dedupe_key,
                status_code=exc.code,
                error=msg,
                response_body=err_body or None,
            ),
            exc.code >= 500,
        )
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        msg = str(exc) or exc.__class__.__name__
        return (
            PanelSyncResult(
                ok=False,
                sent=False,
                skipped=False,
                dedupe_key=dedupe_key,
                error=msg,
            ),
            True,
        )


def send_to_panel(
    lead: Lead,
    *,
    config: AgencyPanelConfig | None = None,
    response_channel: str | None = None,
    kind: str = "opportunity",
    note: str = "",
    opener: Callable[..., Any] | None = None,
    user_id: str | None = None,
    enqueue_on_error: bool = True,
    outbox_path: Path | str | None = None,
) -> PanelSyncResult:
    """Envía una oportunidad calificada o respuesta al endpoint `/panel`.

    Si `AGENCY_PANEL_URL` (y `equipo_config.json`) no está configurado, no envía
    datos y devuelve `PanelSyncResult(ok=True, sent=False, skipped=True, ...)`.
    Ante `409` devuelve `conflict=True` sin encolar; ante red/timeout/5xx encola
    en `panel_outbox.json` cuando `enqueue_on_error=True`.
    """
    cfg = config if config is not None else AgencyPanelConfig.from_env()
    effective_user = (user_id if user_id is not None else cfg.user_id).strip() or None
    payload = build_panel_payload(
        lead,
        response_channel=response_channel,
        kind=kind,
        note=note,
        user_id=effective_user,
    )
    dedupe_key = payload["dedupe_key"]

    if not cfg.enabled:
        log.debug("Integración /panel no configurada; se omite envío de %s", lead.id)
        return PanelSyncResult(
            ok=True,
            sent=False,
            skipped=True,
            dedupe_key=dedupe_key,
        )

    result, retriable = _post_payload(payload, cfg=cfg, dedupe_key=dedupe_key, opener=opener)
    if not result.ok and result.error:
        log.warning("Error enviando %s a /panel: %s", lead.id, result.error)
        if enqueue_on_error and retriable:
            try:
                _enqueue_outbox(dedupe_key, payload, result.error, outbox_path=outbox_path)
            except Exception as exc:  # noqa: BLE001
                log.warning("No se pudo encolar %s en outbox: %s", lead.id, exc)
    return result


def flush_outbox(
    config: AgencyPanelConfig | None = None,
    opener: Callable[..., Any] | None = None,
    outbox_path: Path | str | None = None,
) -> dict[str, int]:
    """Reintenta envíos pendientes en `panel_outbox.json`; limpia 2xx y 409."""
    target = _resolve_path(outbox_path, OUTBOX_FILE)
    items = load_outbox(target)
    if not items:
        return {"sent": 0, "conflicts": 0, "remaining": 0}

    cfg = config if config is not None else AgencyPanelConfig.from_env()
    if not cfg.enabled:
        return {"sent": 0, "conflicts": 0, "remaining": len(items)}

    sent = 0
    conflicts = 0
    remaining: list[dict[str, Any]] = []
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")

    for item in items:
        payload = item.get("payload")
        if not isinstance(payload, dict):
            continue
        dedupe_key = str(item.get("dedupe_key") or payload.get("dedupe_key") or "")
        result, _ = _post_payload(payload, cfg=cfg, dedupe_key=dedupe_key, opener=opener)
        if result.conflict:
            conflicts += 1
        elif result.ok and result.sent:
            sent += 1
        else:
            updated = dict(item)
            updated["attempts"] = int(item.get("attempts") or 0) + 1
            updated["last_error"] = result.error or "error"
            updated["updated_at"] = now
            remaining.append(updated)

    write_json(target, remaining)
    return {"sent": sent, "conflicts": conflicts, "remaining": len(remaining)}


def _get_json(
    url: str,
    *,
    cfg: AgencyPanelConfig,
    timeout_s: float,
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    req = urllib.request.Request(url, headers=_build_headers(cfg), method="GET")
    http_open = opener or urllib.request.urlopen
    with http_open(req, timeout=timeout_s) as resp:
        status = getattr(resp, "status", None)
        if status is None and hasattr(resp, "getcode"):
            status = resp.getcode()
        raw = resp.read()
        text = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw or "")
        if status is not None and not (200 <= int(status) < 300):
            raise urllib.error.HTTPError(url, int(status), f"HTTP {status}", hdrs=None, fp=None)
        data = json.loads(text) if text.strip() else {}
        if not isinstance(data, dict):
            raise ValueError("Respuesta JSON inválida")
        return data


def _normalize_claimed_payload(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        return _empty_claimed()
    phones = [str(p).strip() for p in (data.get("phones") or []) if p]
    emails = [str(e).strip().lower() for e in (data.get("emails") or []) if e]
    domains = [str(d).strip().lower() for d in (data.get("domains") or []) if d]
    by_phone = data.get("byPhone") if isinstance(data.get("byPhone"), dict) else {}
    by_domain = data.get("byDomain") if isinstance(data.get("byDomain"), dict) else {}
    out: dict[str, Any] = {
        "phones": phones,
        "emails": emails,
        "domains": domains,
        "byPhone": by_phone,
        "byDomain": by_domain,
        "count": int(data["count"]) if isinstance(data.get("count"), int) else max(len(phones), len(domains), len(emails)),
    }
    if isinstance(data.get("byEmail"), dict):
        out["byEmail"] = data["byEmail"]
    return out


def fetch_claimed(
    config: AgencyPanelConfig | None = None,
    opener: Callable[..., Any] | None = None,
    cache_path: Path | str | None = None,
) -> dict[str, Any]:
    """Obtiene los prospectos ya reclamados por el equipo, con caché offline."""
    cfg = config if config is not None else AgencyPanelConfig.from_env()
    if not cfg.enabled:
        return _empty_claimed()

    cache_file = _resolve_path(cache_path, CLAIMED_CACHE_FILE)
    try:
        raw = _get_json(cfg.claimed_url, cfg=cfg, timeout_s=cfg.timeout_s, opener=opener)
        normalized = _normalize_claimed_payload(raw)
        write_json(cache_file, normalized)
        return normalized
    except Exception as exc:  # noqa: BLE001
        log.warning("No se pudo obtener /claimed del panel (%s); usando caché local", exc)
        if cache_file.exists():
            cached = read_json(cache_file, None)
            if isinstance(cached, dict):
                return _normalize_claimed_payload(cached)
        return _empty_claimed()


def check_prospect_remote(
    lead: Lead,
    config: AgencyPanelConfig | None = None,
    opener: Callable[..., Any] | None = None,
    *,
    cc: str | None = None,
) -> dict[str, Any]:
    """Consulta `/api/panel/opportunities/check` antes de abrir chat/mail (fail-open)."""
    cfg = config if config is not None else AgencyPanelConfig.from_env()
    if not cfg.enabled:
        return {"ok": False, "offline": True, "claimed": False, "match": None}

    params: dict[str, str] = {}
    phone = _lead_phone_normalized(lead, cc=cc)
    if phone:
        params["phone"] = phone
    email = (lead.email or (lead.emails[0] if lead.emails else "") or "").strip().lower()
    if email:
        params["email"] = email
    domain = extract_domain_normalized(lead.url)
    if domain:
        params["domain"] = domain

    if not params:
        return {"ok": True, "offline": False, "claimed": False, "match": None}

    url = f"{cfg.check_url}?{urlencode(params)}"
    timeout_s = min(cfg.timeout_s, CHECK_TIMEOUT_S)
    try:
        data = _get_json(url, cfg=cfg, timeout_s=timeout_s, opener=opener)
        return {
            **data,
            "ok": bool(data.get("ok", True)),
            "offline": False,
            "claimed": bool(data.get("claimed", False)),
            "match": data.get("match"),
        }
    except Exception as exc:  # noqa: BLE001
        log.warning("Check remoto falló para %s (%s); fail-open", lead.id, exc)
        return {"ok": False, "offline": True, "claimed": False, "match": None}


def test_connection(
    config: AgencyPanelConfig | None = None,
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Prueba conectividad y credenciales contra GET `/claimed`."""
    cfg = config if config is not None else AgencyPanelConfig.from_env()
    if not cfg.enabled:
        return {"ok": False, "count": 0, "error": "URL del servidor no configurada o inválida."}

    try:
        raw = _get_json(cfg.claimed_url, cfg=cfg, timeout_s=cfg.timeout_s, opener=opener)
        normalized = _normalize_claimed_payload(raw)
        return {"ok": True, "count": normalized["count"], "error": None}
    except urllib.error.HTTPError as exc:
        return {"ok": False, "count": 0, "error": f"HTTP {exc.code}: {exc.reason}"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "count": 0, "error": str(exc) or exc.__class__.__name__}


def _format_query_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def panel_api_request(
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    body: dict[str, Any] | None = None,
    config: AgencyPanelConfig | None = None,
    opener: Callable[..., Any] | None = None,
    timeout_s: float | None = None,
) -> tuple[int, dict[str, Any]]:
    """Ejecuta una llamada JSON genérica contra `/api/panel/{path}` sin lanzar excepciones."""
    cfg = config if config is not None else AgencyPanelConfig.from_env()
    if not cfg.enabled:
        return 503, {"ok": False, "offline": True, "error": "Equipo no configurado"}

    clean_path = path.lstrip("/")
    endpoint = _derive_endpoint(cfg.url, f"/api/panel/{clean_path}" if clean_path else "/api/panel")
    if params:
        filtered = {
            k: _format_query_value(v)
            for k, v in params.items()
            if v is not None and str(v) != ""
        }
        if filtered:
            sep = "&" if "?" in endpoint else "?"
            endpoint = f"{endpoint}{sep}{urlencode(filtered)}"

    headers = _build_headers(cfg, json_body=body is not None)
    if cfg.user_id:
        headers["X-Panel-User-Id"] = cfg.user_id

    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        endpoint,
        data=data,
        headers=headers,
        method=method.strip().upper(),
    )
    http_open = opener or urllib.request.urlopen
    eff_timeout = timeout_s if timeout_s is not None else cfg.timeout_s

    try:
        with http_open(req, timeout=eff_timeout) as resp:
            status = getattr(resp, "status", None)
            if status is None and hasattr(resp, "getcode"):
                status = resp.getcode()
            status_int = int(status) if status is not None else 200
            raw = resp.read()
            text = (
                raw.decode("utf-8", errors="replace")
                if isinstance(raw, (bytes, bytearray))
                else str(raw or "")
            )
            if not text.strip():
                return status_int, {"ok": 200 <= status_int < 300}
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return status_int, parsed
            return status_int, {"ok": 200 <= status_int < 300, "data": parsed}
    except urllib.error.HTTPError as exc:
        err_text = ""
        try:
            raw_err = exc.read()
            err_text = (
                raw_err.decode("utf-8", errors="replace")
                if isinstance(raw_err, (bytes, bytearray))
                else str(raw_err or "")
            )
        except Exception:  # noqa: BLE001
            pass
        if err_text.strip():
            try:
                parsed_err = json.loads(err_text)
                if isinstance(parsed_err, dict):
                    return int(exc.code), parsed_err
            except ValueError:
                pass
        return int(exc.code), {
            "ok": False,
            "error": err_text or f"HTTP {exc.code}: {exc.reason}",
        }
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return 503, {
            "ok": False,
            "offline": True,
            "error": str(exc) or exc.__class__.__name__,
        }


def sync_leads_to_panel(
    leads: Iterable[Lead],
    *,
    config: AgencyPanelConfig | None = None,
    response_channel: str | None = None,
    kind: str = "opportunity",
    opener: Callable[..., Any] | None = None,
) -> list[PanelSyncResult]:
    """Envía en lote una colección de leads sin detenerse ante errores individuales."""
    cfg = config if config is not None else AgencyPanelConfig.from_env()
    lead_list = list(leads)
    if not cfg.enabled:
        return [
            PanelSyncResult(
                ok=True,
                sent=False,
                skipped=True,
                dedupe_key=build_dedupe_key(lead, origin_channel=ORIGIN_CHANNEL, kind=kind),
            )
            for lead in lead_list
        ]
    return [
        send_to_panel(
            lead,
            config=cfg,
            response_channel=response_channel,
            kind=kind,
            opener=opener,
        )
        for lead in lead_list
    ]
