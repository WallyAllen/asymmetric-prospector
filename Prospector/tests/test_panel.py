"""La app de escritorio: el horario de cada país y el aviso de cuándo escribir."""
from __future__ import annotations

from datetime import datetime
from unittest import mock
from zoneinfo import ZoneInfo

from prospector import panel


def _relojes_a(momento_utc: str) -> dict:
    fijo = datetime.fromisoformat(momento_utc)

    class Reloj(datetime):
        @classmethod
        def now(cls, tz=None):
            return fijo.astimezone(tz) if tz else fijo

    with mock.patch.object(panel, "datetime", Reloj):
        return {r["pais"]: r for r in panel._relojes()}


def test_mediodia_argentino_es_tarde_en_madrid_y_manana_en_miami():
    # Jueves 26/11/2026, 12:00 en Buenos Aires = 16:00 Madrid = 10:00 Miami.
    r = _relojes_a("2026-11-26T15:00:00+00:00")
    assert r["ar"]["hora"] == "12:00"
    assert r["es"]["hora"] == "16:00"
    assert r["us"]["hora"] == "10:00"
    assert all(x["en_ventana"] for x in r.values())


def test_fuera_de_horario_dice_cuando_en_hora_argentina():
    # Jueves 20:00 en Buenos Aires = medianoche en Madrid: abre el viernes a
    # las 10:00 de Madrid, que son las 06:00 de acá.
    r = _relojes_a("2026-11-26T23:00:00+00:00")
    assert not r["es"]["en_ventana"]
    assert r["es"]["proxima"] == "mañana a las 06:00 de acá"


def test_el_fin_de_semana_salta_al_lunes():
    # Sábado 28/11 a la mañana en Madrid: lo próximo es el lunes 30 a las 10:00.
    r = _relojes_a("2026-11-28T10:00:00+00:00")
    assert not r["es"]["en_ventana"]
    assert r["es"]["proxima"] == "el 30/11 a las 06:00 de acá"


def test_zonas_usadas_existen():
    for zona in ("America/Argentina/Buenos_Aires", "Europe/Madrid", "America/New_York"):
        ZoneInfo(zona)


# ─────────────── Cola sin repetidos y texto enviado (datos ficticios) ───────────────

import json  # noqa: E402
import threading  # noqa: E402
import urllib.request  # noqa: E402
from http.server import ThreadingHTTPServer  # noqa: E402

import pytest  # noqa: E402

from prospector.integrations import agency_panel  # noqa: E402
from prospector.models import EmailDraft, Lead  # noqa: E402
from prospector.panel import tarea  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_panel_team_files(tmp_path, monkeypatch):
    monkeypatch.setattr(agency_panel, "EQUIPO_CONFIG_FILE", tmp_path / "equipo_config.json")
    monkeypatch.setattr(agency_panel, "OUTBOX_FILE", tmp_path / "panel_outbox.json")
    monkeypatch.setattr(agency_panel, "CLAIMED_CACHE_FILE", tmp_path / "claimed_cache.json")
    panel._invalidar_cache_claimed()
    yield
    panel._invalidar_cache_claimed()


def _lead(id: str, telefono: str, email: str | None = None, url: str | None = None) -> Lead:
    l = Lead(id=id, nombre=id, telefono=telefono, email=email, url=url, estado="listo_whatsapp",
             nicho="dentistas ejemplo")
    l.email_draft = EmailDraft(cuerpo="Hola, mensaje de ejemplo.")
    return l


def test_la_cola_saltea_a_quien_ya_recibio_mensaje_con_otro_id(tmp_path):
    envios = tmp_path / "04_sent"
    envios.mkdir()
    (envios / "registro_whatsapp.json").write_text(json.dumps([{"id": "otro-id", "e164": "34600000001"}]))
    (envios / "lista_supresion.txt").write_text("suprimido.example  # pidió la baja\n", encoding="utf-8")
    leads = [_lead("repetido", "+34600000001"), _lead("nuevo", "+34600000002"),
             _lead("baja", "+34600000003", url="https://suprimido.example")]
    with mock.patch.object(panel, "_dir_pais", lambda p: tmp_path), \
         mock.patch.object(panel, "_leads", lambda p: leads):
        assert [l["id"] for l in panel._cola("es")] == ["nuevo"]


def test_lo_que_se_manda_queda_como_borrador():
    lead = _lead("x", "+34600000001")
    tarea._fijar_texto(lead, "Hola, texto retocado a mano.", None)
    assert lead.email_draft.cuerpo == "Hola, texto retocado a mano."
    assert lead.email_draft.generado_por.endswith("+editado")
    tarea._fijar_texto(lead, "Hola, texto retocado a mano.", None)  # sin cambios: no suma otra marca
    assert lead.email_draft.generado_por.count("+editado") == 1


def test_los_que_no_tienen_por_donde_escribirles_van_al_fondo(tmp_path):
    # Teléfono con dígitos de la dirección pegados adelante, como los guardaba el minado.
    roto, bueno = _lead("roto", "4201150646564"), _lead("bueno", "+5491150646565")
    with mock.patch.object(panel, "_dir_pais", lambda p: tmp_path), \
         mock.patch.object(panel, "_leads", lambda p: [roto, bueno]):
        assert [l["id"] for l in panel._cola("ar")] == ["bueno", "roto"]


def test_el_numero_pegado_a_mano_gana_al_de_maps(tmp_path):
    from prospector.telefono import para_whatsapp
    lead = _lead("roto", "4201150646564")
    assert not para_whatsapp(lead, "54").e164
    with mock.patch.object(tarea, "_cambiar", lambda _id, cambio: cambio(lead) or True), \
         mock.patch("prospector.config.settings.whatsapp.country_code", "54"):
        assert tarea.ejecutar("fijar_whatsapp", "roto", texto="11 5064-6564") == "ok"
        assert tarea.ejecutar("fijar_whatsapp", "roto", texto="123") != "ok"
    assert para_whatsapp(lead, "54").e164 == "5491150646564"


# ─────────────── Equipo, anti-duplicados y sync automático ───────────────


def test_cola_excluye_leads_reclamados_por_el_equipo(tmp_path):
    leads = [
        _lead("tel-ar", "11 5555-1234"),
        _lead("por-mail", "+5491155559999", email="duplicado@ejemplo.com"),
        _lead("por-dominio", "+5491155558888", url="https://www.ya-tomado.com.ar/contacto"),
        _lead("libre", "+5491155557777", email="nuevo@ejemplo.com", url="https://libre.com.ar"),
    ]
    claimed = {
        "phones": ["5491155551234"],
        "emails": ["duplicado@ejemplo.com"],
        "domains": ["ya-tomado.com.ar"],
        "byPhone": {},
        "byDomain": {},
        "count": 3,
    }
    with mock.patch.object(panel, "_dir_pais", lambda p: tmp_path), \
         mock.patch.object(panel, "_leads", lambda p: leads), \
         mock.patch.object(agency_panel, "fetch_claimed", return_value=claimed):
        assert [l["id"] for l in panel._cola("ar")] == ["libre"]


def test_cola_y_check_permiten_pendientes_propios_pero_bloquean_companeros(tmp_path, monkeypatch):
    leads = [
        _lead("propio-pendiente", "11 5555-1001", email="uno@ejemplo.com", url="https://uno.com.ar"),
        _lead("propio-contactado", "11 5555-1002", url="https://dos.com.ar"),
    ]
    claimed = {
        "phones": ["5491155551001", "5491155551002"],
        "emails": ["uno@ejemplo.com"],
        "domains": ["uno.com.ar", "dos.com.ar"],
        "byPhone": {
            "5491155551001": {"owner_id": "felipe", "owner_name": "Felipe", "contacted_at": None},
            "5491155551002": {"owner_id": "felipe", "owner_name": "Felipe", "contacted_at": "2026-12-10T12:00:00Z"},
        },
        "byDomain": {
            "uno.com.ar": {"owner_id": "felipe", "owner_name": "Felipe", "contacted_at": None},
            "dos.com.ar": {"owner_id": "felipe", "owner_name": "Felipe", "contacted_at": "2026-12-10T12:00:00Z"},
        },
        "count": 2,
    }

    monkeypatch.setenv("AGENCY_PANEL_URL", "https://panel.ejemplo.invalid")
    monkeypatch.setenv("PROSPECTOR_USER_ID", "felipe")
    with mock.patch.object(panel, "_dir_pais", lambda p: tmp_path), \
         mock.patch.object(panel, "_leads", lambda p: leads), \
         mock.patch.object(agency_panel, "fetch_claimed", return_value=claimed):
        panel._invalidar_cache_claimed()
        assert [l["id"] for l in panel._cola("ar")] == ["propio-pendiente"]

        with mock.patch.object(
            agency_panel,
            "check_prospect_remote",
            return_value={"ok": True, "claimed": True, "match": claimed["byPhone"]["5491155551001"]},
        ):
            chk_felipe, code = panel._check_remoto({"pais": "ar", "id": "propio-pendiente"})
            assert code == 200
            assert chk_felipe["claimed"] is False
            assert chk_felipe["own_pending"] is True

    # Para Simón, el pendiente de Felipe sigue bloqueado tanto en cola como en check_remoto
    monkeypatch.setenv("PROSPECTOR_USER_ID", "simon")
    with mock.patch.object(panel, "_dir_pais", lambda p: tmp_path), \
         mock.patch.object(panel, "_leads", lambda p: leads), \
         mock.patch.object(agency_panel, "fetch_claimed", return_value=claimed):
        panel._invalidar_cache_claimed()
        assert panel._cola("ar") == []

        with mock.patch.object(
            agency_panel,
            "check_prospect_remote",
            return_value={"ok": True, "claimed": True, "match": claimed["byPhone"]["5491155551001"]},
        ):
            chk_simon, code = panel._check_remoto({"pais": "ar", "id": "propio-pendiente"})
            assert code == 200
            assert chk_simon["claimed"] is True


def test_dotenv_quita_comentarios_inline_y_env_example_limpio(tmp_path, monkeypatch):
    import os
    from prospector import config as cfg_mod

    assert cfg_mod._parse_env_value("54          # prefijo para teléfonos") == "54"
    assert cfg_mod._parse_env_value('"valor # literal"') == "valor # literal"

    env_tmp = tmp_path / ".env"
    env_tmp.write_text("TEST_WA_CC_PARSED=54   # comentario\n", encoding="utf-8")
    monkeypatch.delenv("TEST_WA_CC_PARSED", raising=False)
    cfg_mod._load_dotenv(env_tmp)
    assert os.environ["TEST_WA_CC_PARSED"] == "54"

    example_txt = (cfg_mod.BASE_DIR / ".env.example").read_text(encoding="utf-8")
    for line in example_txt.splitlines():
        if line.startswith(("WA_COUNTRY_CODE=", "AUDIT_MIN_SCORE=", "AUDIT_VISION_THRESHOLD=")):
            assert "#" not in line


def test_tarea_enviado_whatsapp_y_mail_disparan_sync_best_effort(tmp_path):
    lead_wa = _lead("wa-1", "+5491155551111")
    lead_mail = _lead("mail-1", "+5491155552222", email="uno@ejemplo.com")
    lead_mail.estado = "listo"
    sent_file = tmp_path / "registro_envios.json"
    wa_sent_file = tmp_path / "registro_whatsapp.json"
    cuota_file = tmp_path / "cuota_wa.json"
    composed_file = tmp_path / "leads_listos.json"
    from prospector.storage import save_leads
    save_leads(composed_file, [lead_wa, lead_mail])

    from prospector.deliver import whatsapp as wa_mod
    from prospector.deliver.quota import Quota
    from prospector.config import settings

    enviados_panel = []

    def fake_send(lead, **kwargs):
        enviados_panel.append((lead.id, lead.estado, lead.canal))
        return agency_panel.PanelSyncResult(ok=True, sent=True, skipped=False, dedupe_key="prospector:x")

    with mock.patch.object(tarea, "COMPOSED_FILE", composed_file), \
         mock.patch.object(tarea, "RAW_FILE", tmp_path / "raw.json"), \
         mock.patch.object(tarea, "AUDITED_FILE", tmp_path / "audited.json"), \
         mock.patch.object(tarea, "SENT_FILE", sent_file), \
         mock.patch.object(wa_mod, "WHATSAPP_SENT_FILE", wa_sent_file), \
         mock.patch.object(tarea, "cuota_whatsapp", lambda: Quota(settings.whatsapp, cuota_file)), \
         mock.patch.object(agency_panel, "send_to_panel", side_effect=fake_send) as m_send, \
         mock.patch.object(agency_panel, "flush_outbox", return_value={"sent": 0, "conflicts": 0, "remaining": 0}) as m_flush:
        assert tarea.ejecutar("enviado_whatsapp", "wa-1") == "ok"
        assert tarea.ejecutar("enviado_mail", "mail-1") == "ok"

    assert enviados_panel == [
        ("wa-1", "enviado_whatsapp", "whatsapp"),
        ("mail-1", "enviado", "email"),
    ]
    assert m_send.call_count == 2
    assert m_flush.call_count == 2

    # Un error inesperado en send_to_panel nunca rompe la acción local
    lead_wa2 = _lead("wa-2", "+5491155553333")
    save_leads(composed_file, [lead_wa2])
    with mock.patch.object(tarea, "COMPOSED_FILE", composed_file), \
         mock.patch.object(tarea, "RAW_FILE", tmp_path / "raw.json"), \
         mock.patch.object(tarea, "AUDITED_FILE", tmp_path / "audited.json"), \
         mock.patch.object(wa_mod, "WHATSAPP_SENT_FILE", wa_sent_file), \
         mock.patch.object(tarea, "cuota_whatsapp", lambda: Quota(settings.whatsapp, cuota_file)), \
         mock.patch.object(agency_panel, "send_to_panel", side_effect=RuntimeError("boom")):
        assert tarea.ejecutar("enviado_whatsapp", "wa-2") == "ok"


def _http_json(
    base_url: str,
    path: str,
    payload: dict | None = None,
    method: str | None = None,
) -> tuple[int, dict]:
    import urllib.error

    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req_method = method or ("POST" if data is not None else "GET")
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=data,
        headers={"Content-Type": "application/json"} if data is not None else {},
        method=req_method,
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_endpoints_equipo_y_check_remoto(tmp_path, monkeypatch):
    for var in ("AGENCY_PANEL_URL", "AGENCY_PANEL_TOKEN", "CF_ACCESS_CLIENT_ID",
                "CF_ACCESS_CLIENT_SECRET", "PROSPECTOR_USER_ID"):
        monkeypatch.delenv(var, raising=False)

    lead = _lead("ejemplo-ar", "+54 9 11 5555-1234", email="contacto@ejemplo.com.ar",
                 url="https://ejemplo.com.ar")
    server = ThreadingHTTPServer(("127.0.0.1", 0), panel._Handler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{port}"

    try:
        with mock.patch.object(panel, "_leads", lambda p: [lead] if p == "ar" else []), \
             mock.patch.object(agency_panel, "test_connection", return_value={"ok": True, "count": 4, "error": None}), \
             mock.patch.object(agency_panel, "flush_outbox", return_value={"sent": 1, "conflicts": 0, "remaining": 0}), \
             mock.patch.object(agency_panel, "fetch_claimed", return_value={"phones": ["5491155551234"], "emails": [], "domains": [], "byPhone": {"5491155551234": {"sales_owner_id": "felipe", "sales_owner_name": "Felipe"}}, "byDomain": {}, "count": 1}):
            st, saved = _http_json(base, "/api/equipo", {
                "url": "https://panel.ejemplo.invalid",
                "user_id": "simon",
                "cf_access_client_id": "id_123",
                "cf_access_client_secret": "secreto_muy_privado",
            })
            assert st == 200
            assert saved["connected"] is True
            assert saved["flush"] == {"sent": 1, "conflicts": 0, "remaining": 0}
            assert "secreto_muy_privado" not in json.dumps(saved)

            # Editar solo usuario sin reenviar secret no borra el secret guardado
            st2, saved2 = _http_json(base, "/api/equipo", {
                "url": "https://panel.ejemplo.invalid",
                "user_id": "mikeas",
                "cf_access_client_id": "id_123",
                "cf_access_client_secret": "",
            })
            assert st2 == 200
            assert saved2["equipo"]["user_id"] == "mikeas"
            assert saved2["equipo"]["has_service_token"] is True
            assert agency_panel.load_local_config()["cf_access_client_secret"] == "secreto_muy_privado"

            st_get, eq = _http_json(base, "/api/equipo")
            assert st_get == 200
            assert eq["configured"] is True
            assert eq["user_id"] == "mikeas"
            assert eq["has_service_token"] is True
            assert eq["claimed_count"] == 4
            assert "cf_access_client_secret" not in eq

            # Sincronizar ahora
            st_sync, sync_res = _http_json(base, "/api/equipo/sincronizar", {})
            assert st_sync == 200
            assert sync_res["claimed_count"] == 1

            # Check remoto offline usa caché local claimed
            with mock.patch.object(agency_panel, "check_prospect_remote",
                                   return_value={"ok": False, "offline": True, "claimed": False, "match": None}):
                st_chk, chk = _http_json(base, "/api/check_remoto", {"pais": "ar", "id": "ejemplo-ar"})
                assert st_chk == 200
                assert chk["claimed"] is True
                assert chk["from_cache"] is True
                assert chk["match"]["sales_owner_name"] == "Felipe"
    finally:
        server.shutdown()
        server.server_close()


def test_deliver_whatsapp_y_mailer_disparan_sync_solo_en_envio_real(tmp_path):
    from prospector.config import Settings
    from prospector.deliver import mailer as mail_mod, whatsapp as wa_mod
    from prospector.deliver.quota import Quota

    lead_wa = _lead("wa-cli", "+5491155554444")
    wa_file = tmp_path / "reg_wa.json"
    with mock.patch.object(wa_mod, "WHATSAPP_SENT_FILE", wa_file), \
         mock.patch.object(agency_panel, "send_to_panel",
                           return_value=agency_panel.PanelSyncResult(ok=True, sent=True, skipped=False, dedupe_key="k")) as m_wa, \
         mock.patch.object(agency_panel, "flush_outbox") as m_flush:
        wa_mod.registrar_envio(lead_wa)
        assert m_wa.call_count == 1
        assert m_flush.call_count == 1

    lead_mail = _lead("mail-cli", "+5491155555555", email="cli@ejemplo.com")
    lead_mail.estado = "listo"
    lead_mail.email_draft = EmailDraft(asunto="Asunto", cuerpo="Cuerpo de prueba")
    cfg = Settings()
    cfg.mail.user = "sender@ejemplo.com"
    cfg.mail.password = "app-pass"
    cfg.mail.daily_cap = 10

    sent_file = tmp_path / "reg_mail.json"
    quota_file = tmp_path / "cuota_mail.json"

    class FakeSMTP:
        def send_message(self, msg):
            pass

        def quit(self):
            pass

    with mock.patch.object(mail_mod, "SENT_FILE", sent_file), \
         mock.patch.object(mail_mod, "QUOTA_FILE", quota_file), \
         mock.patch.object(mail_mod, "load_suppression", return_value=set()), \
         mock.patch.object(mail_mod, "_conectar", return_value=FakeSMTP()), \
         mock.patch.object(Quota, "en_ventana", return_value=(True, "ok")), \
         mock.patch.object(agency_panel, "send_to_panel",
                           return_value=agency_panel.PanelSyncResult(ok=True, sent=True, skipped=False, dedupe_key="k2")) as m_mail, \
         mock.patch.object(agency_panel, "flush_outbox") as m_flush_mail:
        # Simulación NO debe enviar al panel
        mail_mod.enviar([lead_mail], cfg, simular=True, limite=1)
        assert m_mail.call_count == 0

        # Envío real SÍ debe enviar al panel
        mail_mod.enviar([lead_mail], cfg, simular=False, limite=1)
        assert m_mail.call_count == 1
        assert m_mail.call_args.kwargs.get("response_channel") == "email"
        assert m_flush_mail.call_count == 1


class _MockUpstreamResponse:
    def __init__(self, status: int, body: dict) -> None:
        self.status = status
        self._raw = json.dumps(body).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "_MockUpstreamResponse":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None


def test_endpoints_remotos_proxy_sin_red(monkeypatch):
    for var in ("AGENCY_PANEL_URL", "AGENCY_PANEL_TOKEN", "CF_ACCESS_CLIENT_ID",
                "CF_ACCESS_CLIENT_SECRET", "PROSPECTOR_USER_ID"):
        monkeypatch.delenv(var, raising=False)

    server = ThreadingHTTPServer(("127.0.0.1", 0), panel._Handler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{port}"

    upstream_calls: list[dict] = []
    real_urlopen = urllib.request.urlopen

    def fake_urlopen(req, timeout=None):
        if req.full_url.startswith(base):
            return real_urlopen(req, timeout=timeout)
        upstream_calls.append({
            "url": req.full_url,
            "method": req.get_method(),
            "headers": {k.lower(): v for k, v in req.header_items()},
            "body": json.loads(req.data.decode("utf-8")) if req.data else None,
        })
        if "/api/panel/opportunities/check" in req.full_url:
            return _MockUpstreamResponse(200, {
                "ok": True,
                "claimed": True,
                "match": {"company_name": "Inmobiliaria Sur", "owner_id": "felipe"},
            })
        if "/api/panel/opportunities" in req.full_url:
            if req.get_method() == "POST" and upstream_calls[-1]["body"].get("company_name") == "Duplicada":
                import io
                import urllib.error
                raise urllib.error.HTTPError(
                    req.full_url, 409, "Conflict", hdrs=None,
                    fp=io.BytesIO(json.dumps({
                        "ok": False,
                        "errorCode": "PROSPECT_ALREADY_CLAIMED",
                        "existingOwnerId": "felipe",
                    }).encode("utf-8")),
                )
            if req.get_method() == "POST":
                return _MockUpstreamResponse(201, {"ok": True, "created": True, "opportunity": {"id": "opp-1"}})
            if req.get_method() == "PATCH":
                return _MockUpstreamResponse(200, {"ok": True, "opportunity": {"id": "opp-1", "status": "quoted"}})
            return _MockUpstreamResponse(200, {"ok": True, "opportunities": [{"id": "opp-1"}], "teamMembers": []})
        if "/api/panel/bookings" in req.full_url:
            if req.get_method() == "PATCH":
                return _MockUpstreamResponse(200, {"ok": True, "booking": {"id": "bk-1", "status": "cancelled"}})
            return _MockUpstreamResponse(200, {"ok": True, "bookings": [{"id": "bk-1"}], "members": []})
        if "/api/panel/capacity" in req.full_url:
            if req.get_method() == "POST":
                return _MockUpstreamResponse(201, {"ok": True, "allocation": {"id": "cap-1"}})
            return _MockUpstreamResponse(200, {"ok": True, "allAllocations": [], "snapshot": {}, "evaluation": {}})
        if "/api/panel/quote" in req.full_url:
            if req.get_method() == "POST":
                return _MockUpstreamResponse(200, {"ok": True, "quoteLogId": "ql-1", "result": {"status": "quoted"}})
            return _MockUpstreamResponse(200, {"ok": True, "logs": []})
        if "/api/panel/metrics" in req.full_url:
            return _MockUpstreamResponse(200, {"ok": True, "metrics": {"coreChannels": []}})
        raise AssertionError(f"URL inesperada: {req.full_url}")

    try:
        with mock.patch.object(panel, "_leads", lambda p: []), \
             mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            # Sin configurar devuelve 503 offline
            st_off, data_off = _http_json(base, "/api/remoto/opportunities")
            assert st_off == 503
            assert data_off["offline"] is True

            # Configurar equipo local (solo placeholder)
            agency_panel.save_local_config({
                "url": "https://panel.ejemplo.com",
                "user_id": "simon",
                "cf_access_client_id": "id_test",
                "cf_access_client_secret": "sec_test",
            })

            st_ini, ini = _http_json(base, "/api/inicio")
            assert st_ini == 200
            assert ini["equipo"]["user_id"] == "simon"

            # 1. GET /api/remoto/opportunities
            st_get, d_get = _http_json(base, "/api/remoto/opportunities?rubro=inmobiliarias&status=qualified")
            assert st_get == 200
            assert d_get["opportunities"] == [{"id": "opp-1"}]
            assert "rubro=inmobiliarias" in upstream_calls[-1]["url"]
            assert "viewer_user_id=simon" in upstream_calls[-1]["url"]
            assert upstream_calls[-1]["headers"]["x-panel-user-id"] == "simon"

            # 2. POST /api/remoto/opportunities (inyecta mined_by_user_id / sales_owner_id e invalida caché)
            panel._claimed_cache["data"] = {"count": 1}
            panel._claimed_cache["ts"] = 999999.0
            st_post, d_post = _http_json(base, "/api/remoto/opportunities", {"company_name": "Inmobiliaria Nueva"})
            assert st_post == 201
            assert d_post["created"] is True
            assert upstream_calls[-1]["body"]["mined_by_user_id"] == "simon"
            assert upstream_calls[-1]["body"]["sales_owner_id"] == "simon"
            assert panel._claimed_cache["data"] is None

            # POST 409 conflicto propagado
            st_409, d_409 = _http_json(base, "/api/remoto/opportunities", {"company_name": "Duplicada"})
            assert st_409 == 409
            assert d_409["errorCode"] == "PROSPECT_ALREADY_CLAIMED"

            # 3. PATCH /api/remoto/opportunities
            panel._claimed_cache["data"] = {"count": 2}
            st_patch, d_patch = _http_json(base, "/api/remoto/opportunities", {"id": "opp-1", "status": "quoted"}, method="PATCH")
            assert st_patch == 200
            assert d_patch["opportunity"]["status"] == "quoted"
            assert upstream_calls[-1]["method"] == "PATCH"
            assert panel._claimed_cache["data"] is None

            # 4. GET /api/remoto/check
            st_chk, d_chk = _http_json(base, "/api/remoto/check?phone=5491155551234")
            assert st_chk == 200
            assert d_chk["claimed"] is True
            assert "/api/panel/opportunities/check?phone=5491155551234" in upstream_calls[-1]["url"]

            # 5. GET / PATCH / POST cancel bookings
            st_bk, d_bk = _http_json(base, "/api/remoto/bookings")
            assert st_bk == 200
            assert d_bk["bookings"] == [{"id": "bk-1"}]

            st_bk_patch, d_bk_patch = _http_json(
                base, "/api/remoto/bookings", {"bookingId": "bk-1", "action": "cancel"}, method="PATCH"
            )
            assert st_bk_patch == 200
            assert d_bk_patch["booking"]["status"] == "cancelled"
            assert upstream_calls[-1]["method"] == "PATCH"

            st_bk_cancel, _ = _http_json(base, "/api/remoto/bookings/cancel", {"bookingId": "bk-1"})
            assert st_bk_cancel == 200
            assert upstream_calls[-1]["method"] == "PATCH"
            assert upstream_calls[-1]["body"]["action"] == "cancel"

            # 6. GET / POST capacity
            st_cap_g, _ = _http_json(base, "/api/remoto/capacity?week=2026-12-14&offerId=web-inmobiliaria")
            assert st_cap_g == 200
            assert "week=2026-12-14" in upstream_calls[-1]["url"]

            st_cap_p, d_cap_p = _http_json(
                base, "/api/remoto/capacity",
                {"targetWeekDate": "2026-12-14", "offerId": "web-inmobiliaria", "materialAndDepositConfirmed": True},
            )
            assert st_cap_p == 201
            assert d_cap_p["allocation"]["id"] == "cap-1"
            assert upstream_calls[-1]["body"]["ownerId"] == "simon"

            # 7. GET / POST quote
            st_qg, _ = _http_json(base, "/api/remoto/quote")
            assert st_qg == 200
            st_qp, d_qp = _http_json(base, "/api/remoto/quote", {"offerId": "web-inmobiliaria", "propertyCount": 20})
            assert st_qp == 200
            assert d_qp["quoteLogId"] == "ql-1"

            # 8. GET metrics
            st_m, _ = _http_json(base, "/api/remoto/metrics?spend_prospector=100&spend_google_ads=200&spend_meta_ads=50")
            assert st_m == 200
            assert "spend_prospector=100" in upstream_calls[-1]["url"]
            assert "spend_google_ads=200" in upstream_calls[-1]["url"]
            assert "spend_meta_ads=50" in upstream_calls[-1]["url"]
    finally:
        server.shutdown()
        server.server_close()


def test_cotizador_remoto_query_params_y_catalogo_local(monkeypatch):
    for var in ("AGENCY_PANEL_URL", "AGENCY_PANEL_TOKEN", "CF_ACCESS_CLIENT_ID",
                "CF_ACCESS_CLIENT_SECRET", "PROSPECTOR_USER_ID"):
        monkeypatch.delenv(var, raising=False)

    server = ThreadingHTTPServer(("127.0.0.1", 0), panel._Handler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{port}"

    upstream_calls: list[dict] = []
    real_urlopen = urllib.request.urlopen

    def fake_urlopen(req, timeout=None):
        if req.full_url.startswith(base):
            return real_urlopen(req, timeout=timeout)
        upstream_calls.append({"url": req.full_url, "method": req.get_method()})
        if "/api/panel/quote" in req.full_url:
            return _MockUpstreamResponse(200, {
                "ok": True,
                "logs": [],
                "catalog": {"offers": [{"id": "web-inmobiliaria"}]},
            })
        raise AssertionError(f"URL inesperada: {req.full_url}")

    try:
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            agency_panel.save_local_config({
                "url": "https://panel.ejemplo.com",
                "user_id": "simon",
                "cf_access_client_id": "id_test",
                "cf_access_client_secret": "sec_test",
            })

            st_qg, d_qg = _http_json(base, "/api/remoto/quote?includeCatalog=1&opportunityId=opp-1")
            assert st_qg == 200
            assert d_qg["ok"] is True
            assert "includeCatalog=1" in upstream_calls[-1]["url"]
            assert "opportunityId=opp-1" in upstream_calls[-1]["url"]

            st_cat, d_cat = _http_json(base, "/api/cotizador/catalogo")
            assert st_cat == 200
            assert isinstance(d_cat, dict)
            assert d_cat["ok"] is True
            assert [o["id"] for o in d_cat["catalog"]["offers"]] == [
                "web-inmobiliaria",
                "web-emprendimiento",
                "web-alojamiento",
            ]
    finally:
        server.shutdown()
        server.server_close()


def test_actualizacion_endpoints_get_y_post():
    server = ThreadingHTTPServer(("127.0.0.1", 0), panel._Handler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{port}"

    try:
        with mock.patch.object(
            panel.updater,
            "check_updates",
            return_value={
                "ok": True,
                "mode": "git",
                "local_sha": "aaa1111",
                "remote_sha": "bbb2222",
                "behind": 1,
                "has_update": True,
                "can_update": True,
            },
        ) as m_check, mock.patch.object(
            panel.updater,
            "apply_update",
            return_value=(200, {
                "ok": True,
                "updated": True,
                "before_sha": "aaa1111",
                "after_sha": "bbb2222",
                "changed_files": ["Prospector/prospector/panel/index.html"],
                "needs_restart": False,
                "deps_installed": False,
            }),
        ) as m_apply:
            st_get, d_get = _http_json(base, "/api/actualizacion?forzar=1")
            assert st_get == 200
            assert d_get["has_update"] is True
            assert d_get["behind"] == 1
            m_check.assert_called_once_with(force=True)

            st_post, d_post = _http_json(base, "/api/actualizacion/aplicar", {})
            assert st_post == 200
            assert d_post["updated"] is True
            assert d_post["needs_restart"] is False
            m_apply.assert_called_once()
    finally:
        server.shutdown()
        server.server_close()
