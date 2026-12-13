"""Tests de zonas horarias por prospecto, filtrado por `--zona` y equivalencia en ARG."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from prospector.deliver.quota import Quota
from prospector.config import WhatsAppSettings
from prospector.models import Lead
from prospector.zonas import coincide_zona, estado_zona, normalizar_zona, zona_de


def test_infiere_zonas_por_ciudad_telefono_y_dominio():
    madrid = Lead(nombre="Promotora Ejemplo", nicho="promotoras inmobiliarias Marbella", url="https://ejemplo.es")
    canarias = Lead(nombre="Villas Ejemplo", nicho="alquiler vacacional Tenerife")
    miami = Lead(nombre="Law Ejemplo", nicho="immigration lawyer Doral", telefono="+1 305-555-0101")
    texas = Lead(nombre="Builder Ejemplo", nicho="home builder Houston", telefono="+1 713-555-0102")
    california = Lead(nombre="Realty Ejemplo", nicho="real estate Los Ángeles")
    la_por_tel = Lead(nombre="Dental Ejemplo", nicho="dental clinic", telefono="+1 310-555-0199")
    argentina = Lead(nombre="Estudio Ejemplo", nicho="abogados La Plata", url="https://ejemplo.com.ar")

    assert zona_de(madrid, "es") == "Europe/Madrid"
    assert zona_de(canarias, "es") == "Atlantic/Canary"
    assert zona_de(miami, "us") == "America/New_York"
    assert zona_de(texas, "us") == "America/Chicago"
    assert zona_de(california, "us") == "America/Los_Angeles"
    assert zona_de(la_por_tel, "us") == "America/Los_Angeles"
    assert zona_de(argentina, "ar") == "America/Argentina/Buenos_Aires"


def test_coincide_zona_acepta_alias_e_iana():
    texas = Lead(nombre="Roofing Ejemplo", nicho="roofing Dallas")
    miami = Lead(nombre="Law Ejemplo", nicho="immigration lawyer Miami")

    assert normalizar_zona("texas") == "America/Chicago"
    assert normalizar_zona("madrid") == "Europe/Madrid"
    assert normalizar_zona("canarias") == "Atlantic/Canary"

    assert coincide_zona(texas, "texas", "us") is True
    assert coincide_zona(texas, "America/Chicago", "us") is True
    assert coincide_zona(texas, "miami", "us") is False
    assert coincide_zona(miami, "este", "us") is True
    assert coincide_zona(miami, None, "us") is True


def test_estado_zona_calcula_ventana_argentina_invierno_y_verano():
    # Invierno europeo (noviembre): Madrid UTC+1 vs Argentina UTC-3 (+4h).
    # Ventana 10:00–19:00 en Madrid equivale a 06:00–15:00 ARG.
    inv = datetime(2026, 11, 26, 8, 30, tzinfo=ZoneInfo("America/Argentina/Buenos_Aires"))
    info_inv = estado_zona("Europe/Madrid", start_h=10, end_h=19, momento=inv)
    assert info_inv["diferencia"] == "+4h"
    assert info_inv["hora_destino"] == "12:30"
    assert info_inv["ventana_arg"] == "06:00–15:00 ARG"
    assert info_inv["en_ventana"] is True

    # A las 16:00 ARG en invierno ya son las 20:00 en Madrid → cerrada, abre mañana 06:00 ARG.
    tarde_arg = datetime(2026, 11, 26, 16, 0, tzinfo=ZoneInfo("America/Argentina/Buenos_Aires"))
    cerrada = estado_zona("Europe/Madrid", start_h=10, end_h=19, momento=tarde_arg)
    assert cerrada["en_ventana"] is False
    assert cerrada["proxima_arg"] == "mañana a las 06:00 ARG"

    # Verano europeo (julio): Madrid UTC+2 vs Argentina UTC-3 (+5h) → 05:00–14:00 ARG.
    ver = datetime(2026, 7, 15, 8, 30, tzinfo=ZoneInfo("America/Argentina/Buenos_Aires"))
    info_ver = estado_zona("Europe/Madrid", start_h=10, end_h=19, momento=ver)
    assert info_ver["diferencia"] == "+5h"
    assert info_ver["ventana_arg"] == "05:00–14:00 ARG"


def test_quota_evalua_zona_especifica_del_lead(tmp_path):
    cuota = Quota(WhatsAppSettings(window_start_h=10, window_end_h=19), tmp_path / "cuota.json")
    # 11:30 ARG (jueves 26/11/2026):
    # - Madrid: 15:30 → abierta
    # - Miami (EST): 09:30 → cerrada (abre 10:00 EST = 12:00 ARG)
    # - Los Ángeles (PST): 06:30 → cerrada
    momento = datetime(2026, 11, 26, 11, 30, tzinfo=ZoneInfo("America/Argentina/Buenos_Aires"))
    assert cuota.en_ventana(momento=momento, zona="Europe/Madrid")[0] is True
    assert cuota.en_ventana(momento=momento, zona="America/New_York")[0] is False
    assert cuota.en_ventana(momento=momento, zona="America/Los_Angeles")[0] is False
