"""Contrato de la spec 013: si la web de una desarrolladora muestra disponibilidad
o es una vidriera de renders + «N lotes disponibles» + «consultá».

Textos y URLs ficticios (`ejemplo.com.ar`): este repo es público. Los casos de
vidriera imitan, con otros nombres, las dos prospectas revisadas a mano el 03/11.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prospector.audit.signals import ProbeResult, _consolidar  # noqa: E402
from prospector.models import Metrics  # noqa: E402

HOME = "https://www.ejemplo.com.ar/"
WA = ["https://wa.me/5491100000000"]
NADA = ["https://ejemplo.com.ar/css/app.css"]
TABLA = " ".join(f"Unidad {n}A {estado}" for n, estado in
                 enumerate(["Disponible", "Reservada", "Vendida", "Disponible", "Vendida", "Disponible"]))


class TestClasificar(unittest.TestCase):
    def test_tabla_de_disponibilidad_es_con_selector(self):
        from prospector.audit.vidriera import clasificar_vidriera
        self.assertEqual("con_selector", clasificar_vidriera(TABLA, []))

    def test_marketing_y_pie_no_son_un_selector(self):
        # Club de campo: «vendido en un 90%», «54 lotes disponibles» y el pie.
        from prospector.audit.vidriera import clasificar_vidriera
        texto = ("Barrio Las Acacias, vendido en un 90%. Con 54 lotes disponibles. "
                 "© 2025 Ejemplo. Todos los derechos reservados")
        self.assertEqual("vidriera", clasificar_vidriera(texto, WA))

    def test_ficha_de_loteo_con_porcentaje_vendido_es_vidriera(self):
        from prospector.audit.vidriera import clasificar_vidriera
        texto = ("CANTIDAD 77 LOTES DISPONIBILIDAD 20% VENDIDO. Lotes con escrituras "
                 "disponibles. Completá el formulario con tu consulta.")
        self.assertEqual("vidriera", clasificar_vidriera(texto, NADA))

    def test_sin_whatsapp_ni_consulta_tambien_es_vidriera(self):
        # Dos de las prospectas del 03/11 solo tenían «Contacto» o «Solicitá una entrevista».
        from prospector.audit.vidriera import clasificar_vidriera
        self.assertEqual("vidriera", clasificar_vidriera("Semipisos de 1 dormitorio. Departamentos. Ventas", NADA))
        self.assertEqual("vidriera", clasificar_vidriera("Barrio semicerrado. 43 lotes. Ver más", NADA))

    def test_sin_oferta_no_se_afirma_nada(self):
        from prospector.audit.vidriera import clasificar_vidriera
        self.assertEqual("sin_detectar", clasificar_vidriera("Somos una empresa con 30 años", WA))
        self.assertEqual("sin_detectar", clasificar_vidriera("", []))

    def test_mayusculas_y_tildes_no_importan(self):
        from prospector.audit.vidriera import clasificar_vidriera
        self.assertEqual("con_selector", clasificar_vidriera(TABLA.upper(), []))
        self.assertEqual("vidriera", clasificar_vidriera("EMPRENDIMIENTO · CONSULTÁ", NADA))


class TestPaginaEmprendimiento(unittest.TestCase):
    def test_primera_ficha_del_mismo_sitio(self):
        from prospector.audit.vidriera import pagina_emprendimiento
        recursos = ["https://ejemplo.com.ar/nosotros/", "https://otro.com/desarrollos/x/",
                    "https://ejemplo.com.ar/desarrollos/", "https://ejemplo.com.ar/desarrollo/pinares#galeria",
                    "https://ejemplo.com.ar/desarrollos/innovar/"]
        self.assertEqual("https://ejemplo.com.ar/desarrollo/pinares", pagina_emprendimiento(HOME, recursos))

    def test_ruta_con_sufijo(self):
        from prospector.audit.vidriera import pagina_emprendimiento
        recursos = ["https://ejemplo.com.ar/proyectos-terminados/",
                    "https://ejemplo.com.ar/proyectos-norte/torre-15/"]
        self.assertEqual("https://ejemplo.com.ar/proyectos-norte/torre-15/", pagina_emprendimiento(HOME, recursos))

    def test_sin_ficha_ni_archivos(self):
        from prospector.audit.vidriera import pagina_emprendimiento
        self.assertIsNone(pagina_emprendimiento(HOME, ["https://ejemplo.com.ar/proyectos/torre/plano.pdf"]))
        self.assertIsNone(pagina_emprendimiento(HOME, []))


class TestConsolidar(unittest.TestCase):
    def test_se_mide_si_el_js_trae_texto(self):
        res = ProbeResult(ok=True, desktop={"texto": "Lotes. Consultar", "recursos": NADA})
        _consolidar(res)
        self.assertEqual("vidriera", res.metrics.vidriera)

    def test_js_viejo_queda_sin_medir(self):
        res = ProbeResult(ok=True, desktop={"recursos": NADA})
        _consolidar(res)
        self.assertIsNone(res.metrics.vidriera)

    def test_no_toca_el_score(self):
        # Invariante 3: el score mide si la web pierde clientes. Una vidriera
        # prolija funciona; la oportunidad del nicho va en un campo aparte.
        from prospector.audit.rules import evaluar
        con = ProbeResult(ok=True, desktop={"texto": "Lotes. Consultar", "recursos": NADA})
        sin = ProbeResult(ok=True, desktop={"recursos": NADA})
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
