"""Pruebas unitarias para la integración opt-in con `/panel` (sin red real)."""
from __future__ import annotations

import io
import json
import sys
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from prospector.integrations import agency_panel  # noqa: E402
from prospector.integrations.agency_panel import (  # noqa: E402
    AgencyPanelConfig,
    build_dedupe_key,
    build_panel_payload,
    check_prospect_remote,
    extract_domain_normalized,
    fetch_claimed,
    flush_outbox,
    load_local_config,
    load_outbox,
    map_lead_status,
    normalize_phone_dedupe,
    save_local_config,
    send_to_panel,
    sync_leads_to_panel,
)
from prospector.models import Audit, Lead  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_local_files(tmp_path, monkeypatch):
    monkeypatch.setattr(agency_panel, "EQUIPO_CONFIG_FILE", tmp_path / "equipo_config.json")
    monkeypatch.setattr(agency_panel, "OUTBOX_FILE", tmp_path / "panel_outbox.json")
    monkeypatch.setattr(agency_panel, "CLAIMED_CACHE_FILE", tmp_path / "claimed_cache.json")


class _FakeHTTPResponse:
    def __init__(self, status: int = 200, body: str = '{"ok": true}') -> None:
        self.status = status
        self._body = body.encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "_FakeHTTPResponse":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None


def _fake_lead(**overrides) -> Lead:
    data = {
        "id": "inmobiliaria-ejemplo.com.ar",
        "nombre": "Inmobiliaria Ejemplo",
        "url": "https://inmobiliaria-ejemplo.com.ar",
        "email": "contacto@inmobiliaria-ejemplo.com.ar",
        "telefono": "+54 9 221 555-0101",
        "whatsapp_verificado": "5492215550101",
        "nicho": "inmobiliarias la plata",
        "estado": "respondido",
        "canal": "whatsapp",
        "nota_respuesta": "Pidió ver un boceto",
        "rating": 4.9,
        "resenas": 112,
        "audit": Audit(score=64, veredicto="critico"),
    }
    data.update(overrides)
    return Lead(**data)


def test_unconfigured_env_skips_without_http_calls(monkeypatch):
    monkeypatch.delenv("AGENCY_PANEL_URL", raising=False)
    monkeypatch.delenv("AGENCY_PANEL_TOKEN", raising=False)
    monkeypatch.delenv("CF_ACCESS_CLIENT_ID", raising=False)
    monkeypatch.delenv("CF_ACCESS_CLIENT_SECRET", raising=False)

    opener = mock.Mock()
    res = send_to_panel(_fake_lead(), opener=opener)

    assert res.ok is True
    assert res.sent is False
    assert res.skipped is True
    assert res.dedupe_key.startswith("prospector:")
    opener.assert_not_called()


def test_invalid_url_scheme_is_treated_as_unconfigured():
    cfg = AgencyPanelConfig(url="ftp://panel.ejemplo.invalid/hook", token="secret")
    assert cfg.enabled is False

    opener = mock.Mock()
    res = send_to_panel(_fake_lead(), config=cfg, opener=opener)
    assert res.skipped is True
    assert res.sent is False
    opener.assert_not_called()


def test_send_to_panel_posts_cf_access_headers_and_aligned_payload(monkeypatch):
    monkeypatch.setenv("AGENCY_PANEL_URL", "https://panel.ejemplo.invalid/api/panel/opportunities")
    monkeypatch.delenv("AGENCY_PANEL_TOKEN", raising=False)
    monkeypatch.setenv("CF_ACCESS_CLIENT_ID", "cf_id_abc")
    monkeypatch.setenv("CF_ACCESS_CLIENT_SECRET", "cf_secret_xyz")
    monkeypatch.setenv("AGENCY_PANEL_TIMEOUT_S", "7.5")

    captured: dict[str, object] = {}

    def fake_opener(req, timeout=None):
        captured["url"] = req.full_url
        captured["method"] = req.get_method()
        captured["headers"] = {k.lower(): v for k, v in req.header_items()}
        captured["timeout"] = timeout
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return _FakeHTTPResponse(status=201, body='{"ok": true, "created": true}')

    lead = _fake_lead()
    res = send_to_panel(lead, kind="response", opener=fake_opener)

    assert res.ok is True
    assert res.sent is True
    assert res.skipped is False
    assert res.status_code == 201
    assert captured["url"] == "https://panel.ejemplo.invalid/api/panel/opportunities"
    assert captured["method"] == "POST"
    assert captured["timeout"] == 7.5

    headers = captured["headers"]
    assert headers["cf-access-client-id"] == "cf_id_abc"
    assert headers["cf-access-client-secret"] == "cf_secret_xyz"
    assert "authorization" not in headers
    assert headers["content-type"] == "application/json; charset=utf-8"
    assert headers["x-idempotency-key"] == res.dedupe_key

    body = captured["body"]
    assert set(body.keys()) == {
        "company_name",
        "contact_email",
        "contact_phone",
        "first_seen_asset",
        "notes",
        "origin_channel",
        "response_channel",
        "status",
        "dedupe_key",
        "rubro",
        "phone_normalized",
        "domain_normalized",
    }
    assert body["company_name"] == "Inmobiliaria Ejemplo"
    assert body["contact_email"] == "contacto@inmobiliaria-ejemplo.com.ar"
    assert body["contact_phone"] == "5492215550101"
    assert body["first_seen_asset"] == "https://inmobiliaria-ejemplo.com.ar"
    assert body["origin_channel"] == "prospector"
    assert body["response_channel"] == "whatsapp"
    assert body["status"] == "qualified"
    assert body["dedupe_key"] == res.dedupe_key
    assert body["rubro"] == "inmobiliarias la plata"
    assert body["phone_normalized"] == "5492215550101"
    assert body["domain_normalized"] == "inmobiliaria-ejemplo.com.ar"
    assert "Pidió ver un boceto" in body["notes"]
    assert "inmobiliarias la plata" in body["notes"]


def test_send_to_panel_includes_optional_bearer_token_when_configured(monkeypatch):
    monkeypatch.setenv("AGENCY_PANEL_URL", "https://panel.ejemplo.invalid/api/panel/opportunities")
    monkeypatch.setenv("AGENCY_PANEL_TOKEN", "tok_prueba_123")
    monkeypatch.setenv("CF_ACCESS_CLIENT_ID", "cf_id_abc")
    monkeypatch.setenv("CF_ACCESS_CLIENT_SECRET", "cf_secret_xyz")

    captured_headers: dict[str, str] = {}

    def fake_opener(req, timeout=None):
        captured_headers.update({k.lower(): v for k, v in req.header_items()})
        return _FakeHTTPResponse(status=200)

    res = send_to_panel(_fake_lead(), opener=fake_opener)
    assert res.ok is True
    assert captured_headers["cf-access-client-id"] == "cf_id_abc"
    assert captured_headers["cf-access-client-secret"] == "cf_secret_xyz"
    assert captured_headers["authorization"] == "Bearer tok_prueba_123"


def test_contact_phone_falls_back_to_telefono_when_no_whatsapp():
    lead = _fake_lead(whatsapp_verificado=None, telefono="+54 9 221 444-9999", canal="telefono")
    payload = build_panel_payload(lead)

    assert payload["contact_phone"] == "+54 9 221 444-9999"
    assert payload["response_channel"] == "phone"
    assert payload["contact_email"] == "contacto@inmobiliaria-ejemplo.com.ar"
    assert payload["first_seen_asset"] == "https://inmobiliaria-ejemplo.com.ar"


@pytest.mark.parametrize(
    ("raw_channel", "expected"),
    [
        ("whatsapp", "whatsapp"),
        ("email", "email"),
        ("phone", "phone"),
        ("web", "web"),
        ("telefono", "phone"),
        ("TEL", "phone"),
    ],
)
def test_response_channel_normalization(raw_channel, expected):
    lead = _fake_lead(canal=raw_channel)
    payload = build_panel_payload(lead)
    assert payload["response_channel"] == expected


def test_inferred_phone_channel_when_only_telefono_present():
    lead = _fake_lead(
        canal=None,
        whatsapp_verificado=None,
        email=None,
        emails=[],
        telefono="+54 221 422-0000",
    )
    payload = build_panel_payload(lead)
    assert payload["response_channel"] == "phone"
    assert payload["contact_phone"] == "+54 221 422-0000"
    assert payload["contact_email"] is None


@pytest.mark.parametrize(
    ("lead_estado", "expected_status"),
    [
        ("respondido", "qualified"),
        ("boceto_enviado", "qualified"),
        ("propuesta_enviada", "quoted"),
        ("nuevo", "registered"),
        ("crudo", "registered"),
        ("auditado", "registered"),
        ("redactado", "registered"),
        ("enviado", "registered"),
        ("enviado_whatsapp", "registered"),
        ("descartado", "closed_lost"),
        ("baja", "closed_lost"),
        ("rebotado", "closed_lost"),
        ("deposit_paid", "deposit_paid"),
        ("in_delivery", "in_delivery"),
        ("estado_desconocido", "registered"),
        ("", "registered"),
    ],
)
def test_lead_estado_maps_to_valid_opportunity_statuses(lead_estado, expected_status):
    assert map_lead_status(lead_estado) == expected_status
    payload = build_panel_payload(_fake_lead(estado=lead_estado))
    assert payload["status"] == expected_status


def test_notes_limit_and_fallback_when_no_response_note():
    long_note = "x" * 2500
    payload = build_panel_payload(_fake_lead(), note=long_note)
    assert len(payload["notes"]) == 2000

    lead_sin_nota = _fake_lead(nota_respuesta=None, audit=None)
    payload_meta = build_panel_payload(lead_sin_nota)
    assert "lead_id=inmobiliaria-ejemplo.com.ar" in payload_meta["notes"]


def test_dedupe_key_is_deterministic_and_scoped():
    lead_a = _fake_lead(nota_respuesta="Primera nota", creado_el="2026-12-01T10:00:00+00:00")
    lead_b = _fake_lead(nota_respuesta="Otra nota", creado_el="2026-12-06T15:30:00+00:00")
    lead_other = _fake_lead(id="otra-desarrolladora.com.ar", nombre="Otra Desarrolladora")

    assert build_dedupe_key(lead_a) == build_dedupe_key(lead_b)
    assert build_dedupe_key(lead_a) != build_dedupe_key(lead_other)
    assert build_dedupe_key(lead_a, kind="opportunity") != build_dedupe_key(lead_a, kind="response")


def test_http_error_and_timeout_never_raise():
    cfg = AgencyPanelConfig(url="https://panel.ejemplo.invalid/api/panel", token="tok", timeout_s=2.0)
    lead = _fake_lead()

    def raise_http_error(req, timeout=None):
        raise urllib.error.HTTPError(
            req.full_url,
            502,
            "Bad Gateway",
            hdrs=None,
            fp=io.BytesIO(b'{"error": "upstream"}'),
        )

    res_http = send_to_panel(lead, config=cfg, opener=raise_http_error)
    assert res_http.ok is False
    assert res_http.sent is False
    assert res_http.skipped is False
    assert res_http.status_code == 502
    assert "502" in (res_http.error or "")
    assert res_http.response_body == '{"error": "upstream"}'

    def raise_timeout(req, timeout=None):
        raise TimeoutError("timed out")

    res_timeout = send_to_panel(lead, config=cfg, opener=raise_timeout)
    assert res_timeout.ok is False
    assert res_timeout.sent is False
    assert res_timeout.skipped is False
    assert res_timeout.status_code is None
    assert "timed out" in (res_timeout.error or "")


def test_sync_leads_to_panel_continues_after_individual_failure():
    cfg = AgencyPanelConfig(url="https://panel.ejemplo.invalid/api/panel", token="tok")
    leads = [
        _fake_lead(id="primera.example", nombre="Primera"),
        _fake_lead(id="segunda.example", nombre="Segunda"),
    ]
    calls = {"n": 0}

    def flaky_opener(req, timeout=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise urllib.error.URLError("connection refused")
        return _FakeHTTPResponse(status=200, body='{"ok": true}')

    results = sync_leads_to_panel(leads, config=cfg, opener=flaky_opener)
    assert len(results) == 2
    assert results[0].ok is False
    assert results[0].sent is False
    assert results[1].ok is True
    assert results[1].sent is True


def test_local_config_roundtrip_and_from_env_fallback(tmp_path, monkeypatch):
    for var in ("AGENCY_PANEL_URL", "AGENCY_PANEL_TOKEN", "CF_ACCESS_CLIENT_ID",
                "CF_ACCESS_CLIENT_SECRET", "PROSPECTOR_USER_ID"):
        monkeypatch.delenv(var, raising=False)

    cfg_path = tmp_path / "nested" / "equipo_config.json"
    save_local_config({
        "url": "https://panel.ejemplo.invalid",
        "user_id": "simon",
        "cf_access_client_id": "id_local",
        "cf_access_client_secret": "sec_local",
    }, path=cfg_path)
    assert load_local_config(cfg_path)["user_id"] == "simon"

    cfg = AgencyPanelConfig.from_env(config_path=cfg_path)
    assert cfg.enabled is True
    assert cfg.user_id == "simon"
    assert cfg.cf_access_client_id == "id_local"
    assert cfg.cf_access_client_secret == "sec_local"

    monkeypatch.setenv("PROSPECTOR_USER_ID", "mikeas")
    cfg_override = AgencyPanelConfig.from_env(config_path=cfg_path)
    assert cfg_override.user_id == "mikeas"


def test_base_and_full_url_derivation():
    base_cfg = AgencyPanelConfig(url="https://panel.ejemplo.invalid/")
    full_cfg = AgencyPanelConfig(url="https://panel.ejemplo.invalid/api/panel/opportunities")
    for cfg in (base_cfg, full_cfg):
        assert cfg.opportunities_url == "https://panel.ejemplo.invalid/api/panel/opportunities"
        assert cfg.claimed_url == "https://panel.ejemplo.invalid/api/panel/opportunities/claimed"
        assert cfg.check_url == "https://panel.ejemplo.invalid/api/panel/opportunities/check"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("+54 9 11 5555-1234", "5491155551234"),
        ("011 15 5555-1234", "5491155551234"),
        ("11 5555-1234", "5491155551234"),
        ("541155551234", "5491155551234"),
        ("https://wa.me/5491155551234", "5491155551234"),
        ("+34 612 345 678", "34612345678"),
    ],
)
def test_normalize_phone_dedupe(raw, expected):
    assert normalize_phone_dedupe(raw, cc="54") == expected


def test_extract_domain_normalized_excludes_social_hosts():
    assert extract_domain_normalized("https://www.Inmobiliaria-Ejemplo.com.ar/contacto") == "inmobiliaria-ejemplo.com.ar"
    for social in (
        "https://instagram.com/negocio",
        "https://m.facebook.com/negocio",
        "https://wa.me/5491155551234",
        "https://linktr.ee/negocio",
    ):
        assert extract_domain_normalized(social) is None


def test_build_panel_payload_with_user_id_and_contacted_at():
    lead = _fake_lead(enviado_el="2026-12-10T14:00:00+00:00")
    payload = build_panel_payload(lead, user_id="simon")
    assert payload["rubro"] == "inmobiliarias la plata"
    assert payload["phone_normalized"] == "5492215550101"
    assert payload["domain_normalized"] == "inmobiliaria-ejemplo.com.ar"
    assert payload["contacted_at"] == "2026-12-10T14:00:00+00:00"
    assert payload["mined_by_user_id"] == "simon"
    assert payload["sales_owner_id"] == "simon"


def test_send_to_panel_409_conflict_does_not_enqueue():
    cfg = AgencyPanelConfig(url="https://panel.ejemplo.invalid", user_id="simon")

    def conflict_opener(req, timeout=None):
        body = json.dumps({
            "ok": False,
            "conflict": True,
            "existing_owner_id": "felipe",
            "existing_owner_name": "Felipe",
        }).encode("utf-8")
        raise urllib.error.HTTPError(req.full_url, 409, "Conflict", hdrs=None, fp=io.BytesIO(body))

    res = send_to_panel(_fake_lead(), config=cfg, opener=conflict_opener)
    assert res.ok is True
    assert res.sent is False
    assert res.conflict is True
    assert res.status_code == 409
    assert res.existing_owner_id == "felipe"
    assert res.existing_owner_name == "Felipe"
    assert load_outbox() == []


def test_offline_outbox_dedupes_hides_secrets_and_flushes():
    cfg = AgencyPanelConfig(
        url="https://panel.ejemplo.invalid",
        token="secret_tok",
        cf_access_client_id="cf_id",
        cf_access_client_secret="cf_super_secret",
        user_id="simon",
    )
    lead = _fake_lead()

    def down_opener(req, timeout=None):
        raise urllib.error.URLError("offline")

    res1 = send_to_panel(lead, config=cfg, opener=down_opener)
    res2 = send_to_panel(lead, config=cfg, opener=down_opener)
    assert res1.ok is False and res2.ok is False

    outbox = load_outbox()
    assert len(outbox) == 1
    assert outbox[0]["attempts"] == 2
    serialized = json.dumps(outbox)
    assert "cf_super_secret" not in serialized
    assert "secret_tok" not in serialized
    assert outbox[0]["payload"]["mined_by_user_id"] == "simon"

    # Agregar un segundo lead al outbox y simular flush mixto (1 enviado, 1 conflicto)
    send_to_panel(_fake_lead(id="otro.example", nombre="Otro"), config=cfg, opener=down_opener)
    assert len(load_outbox()) == 2

    responses = iter([
        _FakeHTTPResponse(status=201, body='{"ok": true}'),
        urllib.error.HTTPError("https://panel.ejemplo.invalid", 409, "Conflict", hdrs=None, fp=io.BytesIO(b"{}")),
    ])

    def flush_opener(req, timeout=None):
        nxt = next(responses)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    summary = flush_outbox(config=cfg, opener=flush_opener)
    assert summary == {"sent": 1, "conflicts": 1, "remaining": 0}
    assert load_outbox() == []


def test_fetch_claimed_caches_and_falls_back_offline():
    cfg = AgencyPanelConfig(url="https://panel.ejemplo.invalid")
    payload = {
        "phones": ["5491155551234"],
        "emails": ["hola@ejemplo.com"],
        "domains": ["ejemplo.com"],
        "byPhone": {"5491155551234": {"sales_owner_id": "felipe", "sales_owner_name": "Felipe"}},
        "byDomain": {},
        "count": 1,
    }
    res_online = fetch_claimed(config=cfg, opener=lambda req, timeout=None: _FakeHTTPResponse(200, json.dumps(payload)))
    assert res_online["count"] == 1
    assert res_online["phones"] == ["5491155551234"]

    def offline_opener(req, timeout=None):
        raise TimeoutError("offline")

    res_offline = fetch_claimed(config=cfg, opener=offline_opener)
    assert res_offline["count"] == 1
    assert res_offline["phones"] == ["5491155551234"]

    assert fetch_claimed(config=AgencyPanelConfig(url=""))["count"] == 0


def test_check_prospect_remote_and_fail_open():
    cfg = AgencyPanelConfig(url="https://panel.ejemplo.invalid")
    captured = {}

    def ok_opener(req, timeout=None):
        captured["url"] = req.full_url
        captured["timeout"] = timeout
        return _FakeHTTPResponse(200, json.dumps({
            "ok": True,
            "claimed": True,
            "match": {"sales_owner_id": "felipe", "sales_owner_name": "Felipe"},
        }))

    res = check_prospect_remote(_fake_lead(), config=cfg, opener=ok_opener)
    assert res["ok"] is True
    assert res["offline"] is False
    assert res["claimed"] is True
    assert captured["timeout"] == 2.5
    assert "phone=5492215550101" in captured["url"]
    assert "domain=inmobiliaria-ejemplo.com.ar" in captured["url"]

    res_down = check_prospect_remote(_fake_lead(), config=cfg, opener=lambda r, timeout=None: (_ for _ in ()).throw(TimeoutError("down")))
    assert res_down == {"ok": False, "offline": True, "claimed": False, "match": None}


def test_test_connection_ok_and_error():
    cfg = AgencyPanelConfig(url="https://panel.ejemplo.invalid")
    ok = agency_panel.test_connection(config=cfg, opener=lambda req, timeout=None: _FakeHTTPResponse(200, '{"count": 7}'))
    assert ok == {"ok": True, "count": 7, "error": None}

    err = agency_panel.test_connection(config=cfg, opener=lambda req, timeout=None: (_ for _ in ()).throw(urllib.error.URLError("refused")))
    assert err["ok"] is False
    assert err["count"] == 0
    assert err["error"]


def test_panel_api_request_get_post_patch_and_headers():
    cfg = AgencyPanelConfig(
        url="https://panel.ejemplo.com/api/panel/opportunities",
        token="tok_demo",
        cf_access_client_id="cf_id_demo",
        cf_access_client_secret="cf_sec_demo",
        user_id="simon",
        timeout_s=4.0,
    )
    calls: list[dict[str, object]] = []

    def fake_opener(req, timeout=None):
        calls.append({
            "url": req.full_url,
            "method": req.get_method(),
            "headers": {k.lower(): v for k, v in req.header_items()},
            "body": json.loads(req.data.decode("utf-8")) if req.data else None,
            "timeout": timeout,
        })
        if req.get_method() == "POST":
            return _FakeHTTPResponse(201, '{"ok": true, "created": true}')
        return _FakeHTTPResponse(200, '{"ok": true, "items": [1]}')

    st_get, data_get = agency_panel.panel_api_request(
        "GET",
        "opportunities",
        params={"status": "qualified", "rubro": "", "empty": None, "flag": True, "zero": 0},
        config=cfg,
        opener=fake_opener,
    )
    assert st_get == 200
    assert data_get["ok"] is True
    assert calls[0]["method"] == "GET"
    assert calls[0]["url"] == "https://panel.ejemplo.com/api/panel/opportunities?status=qualified&flag=true&zero=0"
    h0 = calls[0]["headers"]
    assert h0["x-panel-user-id"] == "simon"
    assert h0["user-agent"] == "Prospector-AgencySync/1.0"
    assert h0["cf-access-client-id"] == "cf_id_demo"
    assert h0["cf-access-client-secret"] == "cf_sec_demo"
    assert h0["authorization"] == "Bearer tok_demo"
    assert "content-type" not in h0

    st_post, data_post = agency_panel.panel_api_request(
        "POST",
        "/bookings",
        body={"ownerId": "simon", "startUtc": "2026-12-15T14:00:00Z"},
        config=cfg,
        opener=fake_opener,
    )
    assert st_post == 201
    assert data_post["created"] is True
    assert calls[1]["method"] == "POST"
    assert calls[1]["url"] == "https://panel.ejemplo.com/api/panel/bookings"
    assert calls[1]["headers"]["content-type"] == "application/json; charset=utf-8"
    assert calls[1]["body"] == {"ownerId": "simon", "startUtc": "2026-12-15T14:00:00Z"}

    st_patch, _ = agency_panel.panel_api_request(
        "PATCH",
        "opportunities",
        body={"id": "opp-1", "status": "quoted"},
        config=cfg,
        opener=fake_opener,
    )
    assert st_patch == 200
    assert calls[2]["method"] == "PATCH"
    assert calls[2]["url"] == "https://panel.ejemplo.com/api/panel/opportunities"
    assert calls[2]["body"] == {"id": "opp-1", "status": "quoted"}


def test_panel_api_request_http_error_offline_and_unconfigured():
    opener = mock.Mock()
    st_off, data_off = agency_panel.panel_api_request(
        "GET",
        "opportunities",
        config=AgencyPanelConfig(url=""),
        opener=opener,
    )
    assert st_off == 503
    assert data_off == {"ok": False, "offline": True, "error": "Equipo no configurado"}
    opener.assert_not_called()

    cfg = AgencyPanelConfig(url="https://panel.ejemplo.com")

    def conflict_opener(req, timeout=None):
        body = json.dumps({"ok": False, "errorCode": "PROSPECT_ALREADY_CLAIMED"}).encode("utf-8")
        raise urllib.error.HTTPError(req.full_url, 409, "Conflict", hdrs=None, fp=io.BytesIO(body))

    st_409, data_409 = agency_panel.panel_api_request("POST", "opportunities", body={}, config=cfg, opener=conflict_opener)
    assert st_409 == 409
    assert data_409["errorCode"] == "PROSPECT_ALREADY_CLAIMED"

    def plain_500_opener(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 500, "Server Error", hdrs=None, fp=io.BytesIO(b"upstream fail"))

    st_500, data_500 = agency_panel.panel_api_request("GET", "metrics", config=cfg, opener=plain_500_opener)
    assert st_500 == 500
    assert data_500 == {"ok": False, "error": "upstream fail"}

    def down_opener(req, timeout=None):
        raise urllib.error.URLError("network down")

    st_net, data_net = agency_panel.panel_api_request("GET", "bookings", config=cfg, opener=down_opener)
    assert st_net == 503
    assert data_net["ok"] is False
    assert data_net["offline"] is True
    assert "network down" in data_net["error"]

    st_bad_json, data_bad_json = agency_panel.panel_api_request(
        "GET",
        "bookings",
        config=cfg,
        opener=lambda req, timeout=None: _FakeHTTPResponse(200, "{not-json"),
    )
    assert st_bad_json == 503
    assert data_bad_json["offline"] is True
