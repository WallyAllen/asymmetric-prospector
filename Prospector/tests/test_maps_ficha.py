"""La web de un comercio está en su ficha de Maps, no en la tarjeta del listado."""
import unittest
from unittest.mock import AsyncMock, patch

from scrapling.parser import Selector

from prospector.sources.google_maps import _parse_card
from prospector.config import MiningSettings

FICHA_CON_WEB = """
<div role="main" aria-label="Tienda Ejemplo La Plata">
  <a data-item-id="authority" href="https://tiendaejemplo.com.ar/"
     aria-label="Sitio web: tiendaejemplo.com.ar ">tiendaejemplo.com.ar</a>
  <button data-item-id="phone:tel:02210000000">0221 000-0000</button>
</div>
"""

FICHA_SIN_WEB = """
<div role="main" aria-label="Otra Tienda Ejemplo">
  <button data-item-id="address">C. 1 100</button>
</div>
"""

# Tarjeta del listado tal como la devuelve Maps para una tienda (15/10/2026):
# ningún enlace externo, aunque el negocio tiene web.
TARJETA_TIENDA = """
<div class="Nv2PK">
  <a href="https://www.google.com/maps/place/Tienda+Ejemplo+La+Plata/data=!4m7"
     aria-label="Tienda Ejemplo La Plata"></a>
  <div>Tienda Ejemplo La Plata 4,8(120) Tienda de ropa para jóvenes · C. 2 200
       Abierto · Cierra a las 8 p. m. · 0221 000-0000</div>
</div>
"""


class TestWebDesdeLaFicha(unittest.TestCase):
    def test_web_de_ficha_lee_authority(self):
        from prospector.sources.google_maps import _web_de_ficha
        self.assertEqual(_web_de_ficha(Selector(FICHA_CON_WEB)), "https://tiendaejemplo.com.ar/")

    def test_web_de_ficha_sin_web(self):
        from prospector.sources.google_maps import _web_de_ficha
        self.assertIsNone(_web_de_ficha(Selector(FICHA_SIN_WEB)))

    def test_tarjeta_de_tienda_no_trae_web(self):
        # Documenta por qué hace falta abrir la ficha: la tarjeta sola no alcanza.
        tarjeta = Selector(TARJETA_TIENDA).css("div.Nv2PK").first
        lead = _parse_card(tarjeta, "tiendas de ropa La Plata")
        self.assertEqual(lead.nombre, "Tienda Ejemplo La Plata")
        self.assertIsNone(lead.url)


class TestMinadoDeFichas(unittest.IsolatedAsyncioTestCase):
    async def test_completa_solo_sin_web_respeta_limite_y_sigue_tras_error(self):
        from prospector.sources.google_maps import mine_google_maps

        def tarjeta(nombre, web=""):
            return (f'<div class="Nv2PK"><a href="https://www.google.com/maps/place/{nombre}" '
                    f'aria-label="{nombre}"></a>{web}</div>')

        listado = Selector("".join([
            tarjeta("ConWeb", '<a href="https://existente.example/">Web</a>'),
            tarjeta("ConFicha"), tarjeta("Falla"), tarjeta("Directorio"), tarjeta("Fuera"),
        ]))
        session = AsyncMock()
        session.__aenter__.return_value = session
        respuestas = iter([
            listado, Selector(FICHA_CON_WEB), TimeoutError("fixture timeout"),
            Selector('<a data-item-id="authority" href="https://www.instagram.com/ejemplo/">Web</a>'
                     '<button data-item-id="phone:tel:02210000000">0221 000-0000</button>'),
        ])

        async def fetch(*args, **kwargs):
            self.assertEqual(0, session.__aexit__.await_count)
            respuesta = next(respuestas)
            if isinstance(respuesta, Exception):
                raise respuesta
            return respuesta

        session.fetch.side_effect = fetch
        with patch("scrapling.fetchers.AsyncStealthySession", return_value=session):
            leads = await mine_google_maps("tiendas ejemplo", MiningSettings(max_leads=4))

        self.assertEqual(4, len(leads))
        self.assertEqual("https://existente.example/", leads[0].url)
        self.assertEqual("https://tiendaejemplo.com.ar/", leads[1].url)
        self.assertTrue(leads[1].tiene_web)
        self.assertIsNone(leads[2].url)
        self.assertIsNone(leads[3].url)
        self.assertFalse(leads[3].tiene_web)
        self.assertEqual(4, session.fetch.await_count)
        self.assertEqual([
            "https://www.google.com/maps/place/ConFicha",
            "https://www.google.com/maps/place/Falla",
            "https://www.google.com/maps/place/Directorio",
        ], [call.args[0] for call in session.fetch.await_args_list[1:]])

    async def test_sin_web_ni_telefono_en_la_ficha_se_descarta_y_entra_el_siguiente(self):
        # Apartamentos turísticos de Booking/Airbnb: la ficha trae solo la dirección.
        from prospector.sources.google_maps import mine_google_maps

        listado = Selector("".join(
            f'<div class="Nv2PK"><a href="https://www.google.com/maps/place/{n}" aria-label="{n}"></a></div>'
            for n in ("SoloDireccion", "ConTelefono")))
        session = AsyncMock()
        session.__aenter__.return_value = session
        session.fetch.side_effect = [
            listado, Selector(FICHA_SIN_WEB),
            Selector('<button data-item-id="phone:tel:02210000000">0221 000-0000</button>'),
        ]
        with patch("scrapling.fetchers.AsyncStealthySession", return_value=session):
            leads = await mine_google_maps("apartamentos ejemplo", MiningSettings(max_leads=1))

        self.assertEqual(["ConTelefono"], [l.nombre for l in leads])

    async def test_en_eeuu_sin_web_se_descarta_aunque_tenga_telefono(self):
        # Gestorías sin web: el número de Maps es la línea del local, sin WhatsApp.
        from prospector.sources.google_maps import mine_google_maps

        listado = Selector("".join(
            f'<div class="Nv2PK"><a href="https://www.google.com/maps/place/{n}" aria-label="{n}"></a></div>'
            for n in ("SinWeb", "ConWeb")))
        session = AsyncMock()
        session.__aenter__.return_value = session
        session.fetch.side_effect = [
            listado,
            Selector('<button data-item-id="phone:tel:+13055550100">305-555-0100</button>'),
            Selector('<a data-item-id="authority" href="https://conweb.example"></a>'),
        ]
        with patch("scrapling.fetchers.AsyncStealthySession", return_value=session), \
             patch("prospector.config.settings.whatsapp.country_code", "1"):
            leads = await mine_google_maps("immigration ejemplo", MiningSettings(max_leads=1))

        self.assertEqual(["ConWeb"], [l.nombre for l in leads])


if __name__ == "__main__":
    unittest.main()
