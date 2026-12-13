"""Tests de calificación comercial, filtro de corporaciones y ranking de minado.

Todos los nombres y dominios de pymes son ficticios (`*ejemplo*`).
"""
import unittest
from unittest.mock import AsyncMock, patch

from scrapling.parser import Selector

from prospector.calificacion import (
    es_corporacion_o_franquicia,
    motivo_descarte_minado,
    potencial_comercial,
    prioridad_oportunidad,
)
from prospector.config import MiningSettings
from prospector.models import Audit, Lead, Metrics
from prospector.sources.contacts import _extract_emails, _extract_whatsapp
from prospector.sources.google_maps import mine_google_maps


class TestFiltroCorporaciones(unittest.TestCase):
    def test_detecta_franquicias_y_grandes_promotoras(self):
        self.assertIsNotNone(es_corporacion_o_franquicia("RE/MAX Puerto Ejemplo"))
        self.assertIsNotNone(es_corporacion_o_franquicia("Century 21 Bahía Ejemplo"))
        self.assertIsNotNone(es_corporacion_o_franquicia("Tecnocasa Estudio Centro"))
        self.assertIsNotNone(es_corporacion_o_franquicia("AEDAS Homes Costa"))
        self.assertIsNotNone(es_corporacion_o_franquicia("Lennar at Westview"))
        self.assertIsNotNone(
            es_corporacion_o_franquicia("Oficina Ventas Sur", "https://www.habitatinmobiliaria.com/es")
        )
        self.assertIsNotNone(
            es_corporacion_o_franquicia("Registro Urbano", "https://urbanismo.ejemplo.gob.es/")
        )
        # Franquicia con dominio propio pero email corporativo de cadena
        self.assertEqual(
            es_corporacion_o_franquicia(
                "Costa Blanca Luxury Ejemplo",
                "https://costablancaejemplo.com/",
                "oficina@engelvoelkers.com",
            ),
            "Engel & Völkers",
        )

    def test_no_descarta_pymes_independientes(self):
        self.assertIsNone(
            es_corporacion_o_franquicia("Inmobiliaria Ejemplo Sur", "https://inmoejemplosur.com/")
        )
        self.assertIsNone(
            es_corporacion_o_franquicia("Promotora Ejemplo Costa", "https://promotoraejemplo.es/")
        )
        # "Habitat" suelto en un nombre pyme no debe confundirse con "Habitat Inmobiliaria"
        self.assertIsNone(
            es_corporacion_o_franquicia("Estudio Hábitat Diseño Ejemplo", "https://habitatejemplo.com.ar/")
        )

    def test_umbrales_de_minado(self):
        cfg = MiningSettings(min_rating=4.4, min_reviews=5, max_reviews=1200, skip_franchises=True)

        malo = Lead(nombre="Reformas Ejemplo", rating=3.2, resenas=40, nicho="reformas madrid")
        self.assertIn("rating", motivo_descarte_minado(malo, cfg) or "")

        fantasma = Lead(nombre="Reformas Ejemplo Dos", rating=5.0, resenas=2, nicho="reformas madrid")
        self.assertIn("mínimo", motivo_descarte_minado(fantasma, cfg) or "")

        masivo = Lead(nombre="Bufete Masivo Ejemplo", rating=4.8, resenas=3500, nicho="immigration lawyer miami")
        self.assertIn("supera tope", motivo_descarte_minado(masivo, cfg) or "")

        # Tarjetas sin rating ni reseñas no se descartan por umbral numérico
        sin_datos = Lead(nombre="Obra Nueva Ejemplo", rating=None, resenas=None, nicho="obra nueva malaga")
        self.assertIsNone(motivo_descarte_minado(sin_datos, cfg))


class TestPotencialYPrioridad(unittest.TestCase):
    def test_perfil_ideal_supera_a_negocio_flojo_y_a_megafirma(self):
        ideal_sin_web = Lead(
            nombre="Estudio Ejemplo Ciudadanía",
            url=None,
            telefono="+541145550101",
            rating=5.0,
            resenas=240,
            nicho="ciudadania italiana buenos aires",
        )
        ideal_con_web = Lead(
            nombre="Inmobiliaria Ejemplo Norte",
            url="https://inmoejemplonorte.com.ar/",
            email="info@inmoejemplonorte.com.ar",
            rating=4.9,
            resenas=130,
            nicho="inmobiliarias zona norte",
        )
        flojo = Lead(
            nombre="Inmobiliaria Ejemplo Floja",
            url="https://inmoflojaejemplo.com.ar/",
            rating=4.4,
            resenas=9,
            nicho="inmobiliarias zona norte",
        )
        megafirma = Lead(
            nombre="Inmobiliaria Ejemplo Gigante",
            url="https://inmogiganteejemplo.com/",
            rating=4.6,
            resenas=950,
            nicho="inmobiliarias zona norte",
        )

        self.assertGreater(potencial_comercial(ideal_sin_web), potencial_comercial(ideal_con_web))
        self.assertGreater(potencial_comercial(ideal_con_web), potencial_comercial(megafirma))
        self.assertGreater(potencial_comercial(ideal_con_web), potencial_comercial(flojo))

    def test_prioridad_oportunidad_pondera_vidriera_y_frena_sitios_sanos(self):
        sano = Lead(
            nombre="Clínica Ejemplo Sana",
            url="https://clinicasanaejemplo.es/",
            rating=4.9,
            resenas=220,
            nicho="clinicas dentales valencia",
            audit=Audit(score=12, veredicto="sano"),
        )
        mejorable_top = Lead(
            nombre="Clínica Ejemplo Ideal",
            url="https://clinicaidealejemplo.es/",
            email="hola@clinicaidealejemplo.es",
            rating=4.9,
            resenas=180,
            nicho="clinicas dentales valencia",
            audit=Audit(score=52, veredicto="mejorable"),
        )
        promotora_vidriera = Lead(
            nombre="Promotora Ejemplo Sol",
            url="https://promotorasolejemplo.es/",
            email="comercial@promotorasolejemplo.es",
            rating=4.8,
            resenas=42,
            nicho="promotora obra nueva marbella",
            audit=Audit(score=18, veredicto="sano", metrics=Metrics(vidriera="vidriera")),
        )

        self.assertGreater(prioridad_oportunidad(mejorable_top), prioridad_oportunidad(sano))
        self.assertGreater(prioridad_oportunidad(promotora_vidriera), prioridad_oportunidad(sano))
        # El score técnico original jamás se altera
        self.assertEqual(promotora_vidriera.audit.score, 18)


class TestContactosMejorados(unittest.TestCase):
    def test_ignora_buzones_dpo_y_prioriza_comerciales(self):
        html = """
        <a href="mailto:dpo@promotoraejemplo.es">DPO</a>
        <a href="mailto:rgpd@promotoraejemplo.es">RGPD</a>
        <a href="mailto:privacy@promotoraejemplo.es">Privacy</a>
        <a href="mailto:comercial@promotoraejemplo.es">Ventas</a>
        <a href="https://wa.me/34612345678?text=Hola">WhatsApp</a>
        """
        emails = _extract_emails(html)
        self.assertEqual(emails, ["comercial@promotoraejemplo.es"])
        self.assertEqual(_extract_whatsapp(html), "https://wa.me/34612345678?text=Hola")


class TestRankingEnMaps(unittest.IsolatedAsyncioTestCase):
    async def test_filtra_franquicias_y_prioriza_mejor_potencial_antes_de_cortar_max_leads(self):
        tarjetas = Selector("".join([
            # 1. Franquicia al principio del feed -> debe descartarse
            '<div class="Nv2PK"><a href="https://www.google.com/maps/place/1" aria-label="RE/MAX Centro Ejemplo"></a>'
            '<div>4,9(310)</div><a href="https://www.remax.es/oficina">Web</a></div>',
            # 2. Rating muy bajo -> debe descartarse
            '<div class="Nv2PK"><a href="https://www.google.com/maps/place/2" aria-label="Promotora Quejas Ejemplo"></a>'
            '<div>2,1(34)</div><a href="https://quejasejemplo.es/">Web</a></div>',
            # 3. Negocio mediocre pero primero en orden -> debe quedar detrás del mejor
            '<div class="Nv2PK"><a href="https://www.google.com/maps/place/3" aria-label="Inmobiliaria Regular Ejemplo"></a>'
            '<div>4,4(11)</div><a href="https://regularejemplo.es/">Web</a></div>',
            # 4. Pyme oculta al fondo con 4,9★, 160 reseñas y sin web -> debe subir al puesto #1
            '<div class="Nv2PK"><a href="https://www.google.com/maps/place/4" aria-label="Inmobiliaria Joya Ejemplo"></a>'
            '<div>4,9(160) · +34 611 22 33 44</div></div>',
            # 5. Otra pyme sólida 4,8★ con 120 reseñas -> debe entrar en max_leads=2 desplazando a la regular
            '<div class="Nv2PK"><a href="https://www.google.com/maps/place/5" aria-label="Inmobiliaria Sólida Ejemplo"></a>'
            '<div>4,8(120)</div><a href="https://solidaejemplo.es/">Web</a></div>',
        ]))

        session = AsyncMock()
        session.__aenter__.return_value = session
        session.fetch.side_effect = [
            tarjetas,
            Selector('<div role="main"><span>Sin web en ficha</span></div>'),
        ]

        with patch("scrapling.fetchers.AsyncStealthySession", return_value=session):
            leads = await mine_google_maps("inmobiliarias malaga", MiningSettings(max_leads=2))

        self.assertEqual([l.nombre for l in leads], [
            "Inmobiliaria Joya Ejemplo",
            "Inmobiliaria Sólida Ejemplo",
        ])
        self.assertIsNone(leads[0].url)
        self.assertEqual(leads[1].url, "https://solidaejemplo.es/")


if __name__ == "__main__":
    unittest.main()
