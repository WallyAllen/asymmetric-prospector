"""Los mensajes a España salen en tuteo y con léxico de allá.

El 26/11/2026 la primera tanda de Marbella salió en rioplatense: «no
encuentra cómo pedir un turno», «¿querés?», «sin cargo». A una clínica de
Marbella eso le suena a mensaje masivo armado en otro país, que es justo lo
que el mensaje intenta no parecer.

Leads ficticios: este repo es público.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prospector.compose import whatsapp as wa  # noqa: E402
from prospector.compose.writer import limpiar  # noqa: E402
from prospector.config import ComposeSettings  # noqa: E402
from prospector.models import Audit, Finding, Lead, Metrics  # noqa: E402
from prospector.utils import dialecto_de  # noqa: E402

# Formas que solo existen en rioplatense (con tilde: se revisa antes de que
# `estilo_felipe` las quite, porque sin tilde «sabes» o «haces» son tuteo).
VOSEO = re.compile(
    r"\b(vos|sos|tenés|podés|querés|sabés|hacés|decís|mirás|entrás|buscás|necesitás|perdés|"
    r"ofrecés|pensás|comparás|cargás|encontrás|decime|fijate|mandame|contame|avisame|"
    r"escribime|pasame|mirá|probá|contá|dale)(?!\w)", re.I)
LEXICO_AR = re.compile(r"\b(turnos?|celular(es)?|obras? sociales?|sin cargo|charlamos|acá|allá|computadora|"
                       r"armo|armarte|armar|consultorios|estudios jurídicos|desarrolladoras|costados)\b", re.I)

NICHOS = ("clínicas dentales Marbella", "fisioterapia Málaga", "inmobiliarias Estepona",
          "promotoras inmobiliarias Málaga", "abogados Sevilla", "centros de estética Madrid",
          "veterinarias Valencia", "gestorías Bilbao")


def _f(rule_id: str) -> Finding:
    return Finding(rule_id=rule_id, titulo=rule_id, severidad=8, peso=20, evidencia="dato medido",
                   observacion="en el celular hay que arrastrar para leer",
                   consecuencia="el que entra desde el celular se va sin sacar turno",
                   argumento="Lo abrí desde el celular y no encontrás cómo sacar turno.",
                   categoria="killer")


def _leads():
    for i, nicho in enumerate(NICHOS):
        for j in range(12):
            con_web = j % 3 != 0
            lead = Lead(id=f"ejemplo-{i}-{j}", nombre="Negocio Ejemplo",
                        url="https://ejemplo.com" if con_web else None, email="hola@ejemplo.com",
                        telefono="600000000", nicho=nicho, rating=4.9, resenas=80)
            regla = ("carga_lenta", "sin_contacto", "overflow_mobile", "sin_tel_movil")[j % 4]
            lead.audit = Audit(score=70, veredicto="critico", findings=[_f(regla)] if con_web else [],
                               metrics=Metrics(lcp_ms=6100), auditado_el="2026-11-26T12:00:00+00:00")
            yield lead


def _cfg() -> ComposeSettings:
    return ComposeSettings(sender_name="Felipe Ejemplo", sender_role="", sender_site="",
                           sender_phone="+54 9 11 0000 0000", sender_proof="",
                           sender_pitch="armo páginas web")


def _textos(pais: str) -> list[str]:
    with mock.patch("prospector.config.PAIS", pais), \
         mock.patch.object(wa, "estilo_felipe", lambda t: t):
        return [wa.componer_whatsapp(l, _cfg()).cuerpo for l in _leads()]


def test_el_pais_de_la_campana_decide_el_dialecto():
    lead = Lead(id="x", url="https://ejemplo.com", nicho="dentistas")
    with mock.patch("prospector.config.PAIS", "es"):
        assert dialecto_de(lead) == "tuteo"
    with mock.patch("prospector.config.PAIS", "ar"):
        assert dialecto_de(lead) == "voseo"
        assert dialecto_de(Lead(id="y", url="https://ejemplo.es")) == "tuteo"


def test_whatsapp_a_espana_sin_voseo_ni_lexico_argentino():
    for texto in _textos("es"):
        assert not VOSEO.search(texto), (VOSEO.search(texto).group(), texto)
        assert not LEXICO_AR.search(texto), (LEXICO_AR.search(texto).group(), texto)


def test_argentina_no_cambia():
    textos = " ".join(_textos("ar"))
    assert VOSEO.search(textos)  # los mismos leads en Argentina siguen en voseo


def test_conserva_mayusculas_y_signos():
    assert limpiar("¿Querés que te lo pase? Decime.", "tuteo") == "¿Quieres que te lo pase? Dime."
    assert limpiar("Para sacar un turno desde el celular, acá.", "tuteo") == \
        "Para pedir cita desde el móvil, aquí."
    assert limpiar("Vos tenés las obras sociales a la vista.", "tuteo") == \
        "Tú tienes las mutuas a la vista."


def test_no_toca_nombres_propios():
    # «La Plata» quedó «La Dinero» en la primera versión de la tabla.
    assert limpiar("Soy Felipe, de La Plata, y hago webs.", "tuteo") == "Soy Felipe, de La Plata, y hago webs."
