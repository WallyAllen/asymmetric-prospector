"""Tests del soporte internacional (España +34 y EE. UU. +1) y aislamiento por país."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from prospector.audit.sistema import detectar_sistema
from prospector.compose.emprendimiento import es_emprendimiento
from prospector.compose.lexicon import ciudad_de, rubro_de
from prospector.models import Lead
from prospector.telefono import SIN_TELEFONO, de_enlace_whatsapp, normalizar
from prospector.utils import is_directory


def test_telefono_espana_movil_fijo_y_especiales():
    movil = normalizar("612 00 00 01", cc="34")
    assert movil.e164 == "34612000001"
    assert movil.tipo == "movil"

    movil_int = normalizar("+34 711 00 00 02", cc="34")
    assert movil_int.e164 == "34711000002"
    assert movil_int.tipo == "movil"

    fijo = normalizar("952 00 00 03", cc="34")
    assert fijo.e164 == "34952000003"
    assert fijo.tipo == "fijo"

    assert normalizar("900 00 00 04", cc="34") == SIN_TELEFONO
    assert normalizar("902 00 00 05", cc="34") == SIN_TELEFONO
    assert normalizar("612 00", cc="34") == SIN_TELEFONO

    wa = de_enlace_whatsapp("https://wa.me/34612000001")
    assert wa.verificado is True
    assert wa.tipo == "movil"


def test_telefono_estados_unidos_nanp():
    local = normalizar("(305) 555-0101", cc="1")
    assert local.e164 == "13055550101"
    assert local.tipo == "fijo"

    con_prefijo = normalizar("+1 786-555-0199", cc="1")
    assert con_prefijo.e164 == "17865550199"
    assert con_prefijo.tipo == "fijo"

    assert normalizar("800-555-0100", cc="1") == SIN_TELEFONO
    assert normalizar("888-555-0100", cc="1") == SIN_TELEFONO
    assert normalizar("123-555-0100", cc="1") == SIN_TELEFONO


def test_rubros_y_ciudades_exterior():
    lead_es = Lead(nombre="Residencial Ejemplo", nicho="promotoras obra nueva Malaga")
    assert rubro_de(lead_es.nicho).plural == "promotoras"
    assert es_emprendimiento(lead_es) is True
    assert ciudad_de(lead_es.nicho) == "Málaga"

    lead_us = Lead(nombre="Example Law Group", nicho="abogados de inmigracion Miami")
    assert rubro_de(lead_us.nicho).plural == "despachos de inmigración"
    assert ciudad_de(lead_us.nicho) == "Miami"

    lead_vac = Lead(nombre="Villas Ejemplo", nicho="alquiler vacacional Costa del Sol")
    assert rubro_de(lead_vac.nicho).plural == "alojamientos vacacionales"
    assert ciudad_de(lead_vac.nicho) == "Costa del Sol"


def test_directorios_y_crms_exterior():
    assert is_directory("https://www.idealista.com/pro/agencia-ejemplo/") is True
    assert is_directory("https://www.zillow.com/profile/example/") is True
    assert is_directory("https://www.avvo.com/attorneys/example.html") is True

    assert detectar_sistema(None, ["https://procesos.inmovilla.com/app.js"]) == "inmovilla"
    assert detectar_sistema(None, ["https://cdn.luxurypresence.com/main.js"]) == "luxurypresence"


def test_cli_pais_aisla_directorio():
    raiz = Path(__file__).resolve().parent.parent
    res = subprocess.run(
        [sys.executable, "-c",
         "import os; os.environ['PROSPECTOR_PAIS']='es'; "
         "from prospector import config; "
         "print(config.DATA_DIR.as_posix(), config.settings.whatsapp.country_code)"],
        cwd=raiz,
        capture_output=True,
        text=True,
        check=True,
    )
    salida = res.stdout.strip()
    assert salida.endswith("data/es 34"), salida
