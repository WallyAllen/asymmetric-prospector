"""Contrato de la spec 013: si la web de una desarrolladora muestra disponibilidad
o es una vidriera de renders + PDF + «consultar».

Textos y URLs ficticios (`ejemplo.com.ar`): este repo es público.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prospector.audit.signals import ProbeResult, _consolidar  # noqa: E402
from prospector.models import Metrics  # noqa: E402

PDF = ["https://ejemplo.com.ar/emprendimientos/torre-norte/brochure.pdf"]
WA = ["https://wa.me/5491100000000"]
NADA = ["https://ejemplo.com.ar/css/app.css"]


class TestClasificar(unittest.TestCase):
    def test_tabla_de_disponibilidad_es_con_selector(self):
        from prospector.audit.vidriera import clasificar_vidriera
        texto = "Unidad 3A Disponible  Unidad 3B Reservada  Unidad 4A Vendida"
        self.assertEqual("con_selector", clasificar_vidriera(texto, PDF))

    def test_un_solo_estado_no_alcanza(self):
        # "unidades disponibles" sale en cualquier portada: no demuestra un selector.
        from prospector.audit.vidriera import clasificar_vidriera
        texto = "Últimas unidades disponibles. Descargá el brochure y consultá."
        self.assertEqual("vidriera", clasificar_vidriera(texto, PDF))

    def test_vidriera_por_pdf_o_brochure_mas_consulta(self):
        from prospector.audit.vidriera import clasificar_vidriera
        self.assertEqual("vidriera", clasificar_vidriera("Torre Norte. Consultar", PDF))
        self.assertEqual("vidriera", clasificar_vidriera("Descargar brochure", WA))
        self.assertEqual("vidriera", clasificar_vidriera("Pedí más info", PDF))

    def test_sin_pdf_ni_consulta_no_se_afirma_nada(self):
        from prospector.audit.vidriera import clasificar_vidriera
        self.assertEqual("sin_detectar", clasificar_vidriera("Somos una empresa con 30 años", NADA))
        self.assertEqual("sin_detectar", clasificar_vidriera("", []))

    def test_mayusculas_y_tildes_no_importan(self):
        from prospector.audit.vidriera import clasificar_vidriera
        texto = "DISPONIBLE · RESERVADO · VENDIDO"
        self.assertEqual("con_selector", clasificar_vidriera(texto, []))
        self.assertEqual("vidriera", clasificar_vidriera("CONSULTÁ POR WHATSAPP", PDF))


class TestConsolidar(unittest.TestCase):
    def test_se_mide_si_el_js_trae_texto(self):
        res = ProbeResult(ok=True, desktop={"texto": "Consultar", "recursos": PDF})
        _consolidar(res)
        self.assertEqual("vidriera", res.metrics.vidriera)

    def test_js_viejo_queda_sin_medir(self):
        res = ProbeResult(ok=True, desktop={"recursos": PDF})
        _consolidar(res)
        self.assertIsNone(res.metrics.vidriera)

    def test_no_toca_el_score(self):
        # Invariante 3: el score mide si la web pierde clientes. Una vidriera
        # prolija funciona; la oportunidad del nicho va en un campo aparte.
        from prospector.audit.rules import evaluar
        con = ProbeResult(ok=True, desktop={"texto": "Consultar", "recursos": PDF})
        sin = ProbeResult(ok=True, desktop={"recursos": PDF})
        _consolidar(con)
        _consolidar(sin)
        self.assertEqual(evaluar(sin)[0], evaluar(con)[0])


class TestModelo(unittest.TestCase):
    def test_json_nuevo_y_legacy(self):
        met = Metrics(vidriera="vidriera")
        self.assertEqual("vidriera", Metrics.from_dict(met.to_dict()).vidriera)
        self.assertIsNone(Metrics.from_dict({}).vidriera)


if __name__ == "__main__":
    unittest.main()
