"""Tests para carga rápida/masiva de prospectos (`importar.py`, CLI y `/api/remoto/importar`)."""
from __future__ import annotations

import http.client
import json
import threading
import urllib.error
from http.server import ThreadingHTTPServer

from prospector import cli, panel
from prospector.integrations import agency_panel, importar


def test_parsear_prospectos_json_y_wrapper_dict():
    raw_list = json.dumps([
        {"nombre": "Inmobiliaria Uno", "telefono": "11 5555-1111", "rubro": "Inmobiliarias"},
        {"company_name": "Clínica Dos", "contact_phone": "+54 9 11 4444-2222", "email": "hola@dos.test"},
    ])
    items = importar.parsear_prospectos_texto(raw_list, rubro_default="General")
    assert len(items) == 2
    assert items[0]["nombre"] == "Inmobiliaria Uno"
    assert items[0]["rubro"] == "Inmobiliarias"
    assert items[1]["rubro"] == "General"
    assert items[1]["email"] == "hola@dos.test"

    wrapped = json.dumps({"prospectos": [{"empresa": "Estudio Tres", "whatsapp": "221 555-3333"}]})
    items2 = importar.parsear_prospectos_texto(wrapped, rubro_default="Estudios")
    assert items2 == [{
        "nombre": "Estudio Tres",
        "telefono": "221 555-3333",
        "rubro": "Estudios",
        "email": None,
        "web": None,
        "contacto": None,
        "nota": None,
        "canal": None,
    }]


def test_parsear_prospectos_csv_y_texto_libre():
    csv_txt = "\ufeffnombre,telefono,rubro,web\nInmo Sur,11 5555-1234,Inmobiliarias,https://inmosur.test\n"
    items_csv = importar.parsear_prospectos_texto(csv_txt)
    assert len(items_csv) == 1
    assert items_csv[0]["nombre"] == "Inmo Sur"
    assert items_csv[0]["web"] == "https://inmosur.test"

    free_txt = """
    - Inmobiliaria Alfa, 11 3333-4444
    2. Propiedades Beta | 011 15 5555-6666 | Desarrolladoras | https://beta.com.ar
    Estudio Gamma - +54 9 221 444-7777 - contacto@gamma.test
    """
    items_free = importar.parsear_prospectos_texto(free_txt, rubro_default="General")
    assert len(items_free) == 3
    assert items_free[0]["nombre"] == "Inmobiliaria Alfa"
    assert items_free[0]["telefono"] == "11 3333-4444"
    assert items_free[0]["rubro"] == "General"
    assert items_free[1]["rubro"] == "Desarrolladoras"
    assert items_free[1]["web"] == "https://beta.com.ar"
    assert items_free[2]["email"] == "contacto@gamma.test"


def test_subir_lote_prospectos_maneja_201_200_409_y_offline(tmp_path):
    cfg = agency_panel.AgencyPanelConfig(
        url="https://panel.ejemplo.invalid",
        user_id="simon",
        cf_access_client_id="id",
        cf_access_client_secret="sec",
    )
    outbox = tmp_path / "panel_outbox.json"

    class _Resp:
        def __init__(self, status: int, body: dict):
            self.status = status
            self._raw = json.dumps(body).encode("utf-8")

        def read(self):
            return self._raw

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    calls = {"n": 0}

    def fake_opener(req, timeout=5.0):
        calls["n"] += 1
        body = json.loads(req.data.decode("utf-8"))
        assert body["mined_by_user_id"] == "simon"
        assert body["sales_owner_id"] == "simon"
        assert req.get_header("X-panel-user-id") == "simon"
        n = calls["n"]
        if n == 1:
            return _Resp(201, {"ok": True, "created": True, "opportunity": {"id": "1"}})
        if n == 2:
            return _Resp(200, {"ok": True, "created": False, "opportunity": {"id": "2"}})
        if n == 3:
            import io
            raise urllib.error.HTTPError(
                req.full_url,
                409,
                "Conflict",
                {},
                io.BytesIO(json.dumps({"ok": False, "existingOwnerName": "Felipe"}).encode("utf-8")),
            )
        raise urllib.error.URLError("sin red")

    res = importar.subir_lote_prospectos(
        [
            {"nombre": "Uno", "telefono": "11 1111-1111"},
            {"nombre": "Dos", "telefono": "11 2222-2222"},
            {"nombre": "Tres", "telefono": "11 3333-3333"},
            {"nombre": "Cuatro", "telefono": "11 4444-4444"},
        ],
        rubro_default="Inmobiliarias",
        config=cfg,
        opener=fake_opener,
        outbox_path=outbox,
    )
    assert res["total"] == 4
    assert res["creados"] == 1
    assert res["actualizados"] == 1
    assert res["conflictos"] == 1
    assert res["pendientes"] == 1
    assert res["errores"] == 0
    assert res["detalle"][2]["dueno"] == "Felipe"
    assert len(agency_panel.load_outbox(outbox)) == 1


def test_cli_cargar_e_importar_desde_archivo_y_stdin(monkeypatch, tmp_path, capsys):
    captured: list[dict] = []

    def fake_subir(items, **kwargs):
        item_list = list(items)
        captured.append({"items": item_list, "kwargs": kwargs})
        return {
            "ok": True,
            "total": len(item_list),
            "creados": len(item_list),
            "actualizados": 0,
            "conflictos": 0,
            "pendientes": 0,
            "errores": 0,
            "detalle": [{"nombre": i["nombre"], "telefono": i.get("telefono"), "estado": "creado"} for i in item_list],
        }

    monkeypatch.setattr(importar, "subir_lote_prospectos", fake_subir)

    rc1 = cli.main([
        "cargar", "Inmo Norte", "--tel", "11 5555-8888", "--rubro", "inmobiliarias", "--usuario", "mikeas"
    ])
    assert rc1 == 0
    assert captured[0]["items"][0]["nombre"] == "Inmo Norte"
    assert captured[0]["kwargs"]["usuario"] == "mikeas"
    assert "Cargado" in capsys.readouterr().out

    csv_file = tmp_path / "lote.csv"
    csv_file.write_text("nombre,telefono\nPropiedades A,11 4444-1111\nPropiedades B,11 4444-2222\n", encoding="utf-8")
    rc2 = cli.main(["importar", str(csv_file), "--rubro", "inmobiliarias"])
    assert rc2 == 0
    assert len(captured[1]["items"]) == 2
    assert "2 cargados" in capsys.readouterr().out


def test_panel_endpoint_remoto_importar(monkeypatch):
    monkeypatch.setattr(
        importar,
        "subir_lote_prospectos",
        lambda items, **kwargs: {
            "ok": True,
            "total": len(items),
            "creados": len(items),
            "actualizados": 0,
            "conflictos": 0,
            "pendientes": 0,
            "errores": 0,
            "detalle": [],
        },
    )
    monkeypatch.setattr(panel, "_invalidar_cache_claimed", lambda: None)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), panel._Handler)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request(
            "POST",
            "/api/remoto/importar",
            body=json.dumps({
                "texto": "Inmobiliaria Uno, 11 5555-1234\nInmobiliaria Dos, 11 5555-9999",
                "rubro": "Inmobiliarias",
            }),
            headers={"Content-Type": "application/json"},
        )
        resp = conn.getresponse()
        data = json.loads(resp.read().decode("utf-8"))
        assert resp.status == 200
        assert data["ok"] is True
        assert data["creados"] == 2
    finally:
        srv.shutdown()
        srv.server_close()
