"""El embudo después de la respuesta: boceto enviado → propuesta enviada.

Antes de esto, «respondido» era el último estado: lo que pasaba después (si
se mandó el boceto, si llegó a propuesta) vivía solo en la cabeza de Felipe o
en una nota suelta, y no había forma de medir en qué paso se caen los leads.

Datos ficticios: este repo es público.
"""
from __future__ import annotations

import json
from unittest import mock

from prospector import lint, respuestas
from prospector.models import Lead
from prospector.storage import load_leads, merge_leads, save_leads


def _lead(estado: str, **extra) -> Lead:
    return Lead(id="ejemplo.com", nombre="Negocio Ejemplo", url="https://ejemplo.com",
                estado=estado, **extra)


def _fusion(a: str, b: str) -> str:
    return merge_leads([_lead(a)], [_lead(b)])[0].estado


def test_cada_etapa_le_gana_a_la_anterior_al_fusionar():
    assert _fusion("respondido", "boceto_enviado") == "boceto_enviado"
    assert _fusion("boceto_enviado", "respondido") == "boceto_enviado"
    assert _fusion("propuesta_enviada", "boceto_enviado") == "propuesta_enviada"


def test_la_baja_le_gana_a_todo():
    # Un «no, gracias» después de la propuesta no puede volver a ser «propuesta».
    assert _fusion("propuesta_enviada", "baja") == "baja"
    assert _fusion("baja", "boceto_enviado") == "baja"


def test_las_etapas_estan_fuera_de_toda_cola():
    assert {"boceto_enviado", "propuesta_enviada"} <= lint.FUERA_DE_COLA


def _con_archivos(tmp_path, *leads):
    listos = tmp_path / "leads_listos.json"
    save_leads(listos, list(leads))
    registro = tmp_path / "respuestas.json"
    return listos, registro, mock.patch.multiple(respuestas, COMPOSED_FILE=listos, RESPUESTAS_FILE=registro)


def test_avanzar_registra_la_etapa_con_fecha_y_nota(tmp_path):
    listos, registro, parche = _con_archivos(tmp_path, _lead("respondido", enviado_el="2026-11-20T10:00:00+00:00"))
    with parche:
        assert respuestas.avanzar("ejemplo.com", "boceto_enviado", nota="le gustó el azul")
        assert respuestas.avanzar("ejemplo.com", "propuesta_enviada")
    assert load_leads(listos)[0].estado == "propuesta_enviada"
    filas = json.loads(registro.read_text(encoding="utf-8"))
    assert [f["tipo"] for f in filas] == ["boceto_enviado", "propuesta_enviada"]
    assert filas[0]["nota"] == "le gustó el azul" and filas[0]["fecha"]


def test_no_avanza_a_quien_nunca_fue_contactado(tmp_path):
    _, _, parche = _con_archivos(tmp_path, _lead("listo_whatsapp"))
    with parche:
        assert respuestas.avanzar("ejemplo.com", "boceto_enviado") is None


def test_no_retrocede(tmp_path):
    listos, _, parche = _con_archivos(tmp_path, _lead("propuesta_enviada", enviado_el="2026-11-20T10:00:00+00:00"))
    with parche:
        assert respuestas.avanzar("ejemplo.com", "boceto_enviado") is None
    assert load_leads(listos)[0].estado == "propuesta_enviada"
