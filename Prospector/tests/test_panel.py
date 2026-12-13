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


def _http_json(base_url: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=data,
        headers={"Content-Type": "application/json"} if data is not None else {},
        method="POST" if data is not None else "GET",
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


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
