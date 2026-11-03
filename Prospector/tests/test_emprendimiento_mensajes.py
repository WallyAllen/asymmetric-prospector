"""Mensajes para desarrolladoras y loteos (spec 013, parte 2).

El gancho no es una falla de la web: es que el comprador no puede ver qué
unidades quedan libres. Leads ficticios (`ejemplo.com.ar`): este repo es público.
"""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prospector.models import Audit, Lead, Metrics  # noqa: E402
from tests.test_plantilla_v6 import HOY, RECIENTE, _bloques, _Cfg, _f, _mail  # noqa: E402

FICHA = "https://ejemplo.com.ar/desarrollos/torre-norte/"


def _lead(vidriera: str | None = "vidriera", nicho: str = "desarrolladora inmobiliaria La Plata",
          url: str | None = "https://ejemplo.com.ar", email: str | None = None,
          ficha: str | None = FICHA, score: int = 12, id: str = "dev-1", hallazgos=()) -> Lead:
    lead = Lead(id=id, nombre="Desarrollos Ejemplo", url=url, email=email,
                telefono="1100000000", nicho=nicho, estado="auditado")
    lead.audit = Audit(score=score if url else 100, veredicto="sano" if url else "sin_web",
                       findings=list(hallazgos), auditado_el=RECIENTE,
                       metrics=Metrics(vidriera=vidriera, pagina_emprendimiento=ficha))
    return lead


def _wa(*leads: Lead) -> list[Lead]:
    from prospector.compose.whatsapp import redactar_whatsapp
    return redactar_whatsapp(list(leads), _Cfg(), hoy=HOY)


def _sin_tildes(self, texto: str) -> None:
    self.assertIsNone(re.search(r"[áéíóúÁÉÍÓÚ¿¡]", texto), texto)


class TestOportunidad(unittest.TestCase):
    def test_vidriera_o_sin_web_son_oportunidad(self):
        from prospector.compose.emprendimiento import oportunidad
        self.assertTrue(oportunidad(_lead()))
        self.assertTrue(oportunidad(_lead(url=None, vidriera=None)))
        self.assertFalse(oportunidad(_lead(vidriera="con_selector")))
        self.assertFalse(oportunidad(_lead(vidriera=None)))
        self.assertFalse(oportunidad(_lead(nicho="inmobiliarias La Plata")))

    def test_nombre_del_emprendimiento_sale_de_la_ficha(self):
        from prospector.compose.emprendimiento import nombre_emprendimiento
        self.assertEqual("Torre Norte", nombre_emprendimiento(_lead()))
        self.assertEqual("Altos 15", nombre_emprendimiento(
            _lead(ficha="https://ejemplo.com.ar/proyectos-altos/altos-15/")))
        self.assertIsNone(nombre_emprendimiento(_lead(ficha=None)))

    def test_sin_ficha_no_dice_que_recorrio_uno(self):
        # Solo se miró la portada: decir «recorrí uno de tus emprendimientos» sería falso.
        for n in range(8):
            cuerpo = _wa(_lead(ficha=None, id=f"sf-{n}"))[0].email_draft.cuerpo
            observacion = cuerpo.split("\n\n")[1]
            self.assertIn("tus emprendimientos", observacion)
            self.assertNotIn("uno de tus", observacion)


class TestWhatsApp(unittest.TestCase):
    def test_vidriera_con_score_bajo_se_redacta_con_el_gancho(self):
        lead = _wa(_lead())[0]
        self.assertEqual("listo_whatsapp", lead.estado)
        cuerpo = lead.email_draft.cuerpo
        self.assertEqual("vidriera", lead.email_draft.regla)
        self.assertIn("Torre Norte", cuerpo)
        self.assertIn("unidad", cuerpo)
        self.assertIn("desarrolladoras", cuerpo)
        self.assertNotRegex(cuerpo, r"segundos|tarda|carga")
        _sin_tildes(self, cuerpo)
        self.assertEqual(3, len(_bloques(cuerpo)))

    def test_falla_medida_no_reemplaza_al_gancho(self):
        lead = _wa(_lead(hallazgos=[_f("carga_lenta")]))[0]
        self.assertEqual("vidriera", lead.email_draft.regla)

    def test_loteo_habla_de_lotes(self):
        lead = _wa(_lead(nicho="loteo Escobar", ficha="https://ejemplo.com.ar/loteos/las-acacias/"))[0]
        self.assertIn("lote", lead.email_draft.cuerpo)
        self.assertNotIn("unidad", lead.email_draft.cuerpo)
        self.assertIn("Las Acacias", lead.email_draft.cuerpo)

    def test_sin_web_ofrece_las_unidades(self):
        lead = _wa(_lead(url=None, vidriera=None, ficha=None))[0]
        self.assertEqual("listo_whatsapp", lead.estado)
        self.assertIn("unidades", lead.email_draft.cuerpo.split("\n\n")[-1])

    def test_con_selector_o_sin_medir_se_descarta_con_motivo(self):
        con, sin = _wa(_lead(vidriera="con_selector", id="a"), _lead(vidriera=None, id="b"))
        self.assertEqual("descartado", con.estado)
        self.assertIn("selector", con.motivo_descarte)
        self.assertEqual("descartado", sin.estado)
        self.assertIn("re-auditar", sin.motivo_descarte)
        caida = _lead(vidriera=None, id="c")
        caida.audit.veredicto = "inaccesible"
        self.assertIn("no cargó", _wa(caida)[0].motivo_descarte)

    def test_variantes_estables_y_distintas(self):
        a = _wa(_lead(id="dev-1"))[0].email_draft.cuerpo
        self.assertEqual(a, _wa(_lead(id="dev-1"))[0].email_draft.cuerpo)
        otros = {_wa(_lead(id=f"dev-{n}"))[0].email_draft.cuerpo for n in range(12)}
        self.assertGreaterEqual(len(otros), 6)

    def test_pasa_la_validacion_del_canal(self):
        from prospector.compose.writer import validar
        borrador = _wa(_lead())[0].email_draft
        self.assertEqual([], validar(borrador, canal="whatsapp", dominio_propio="ejemplo.com.ar"))


class TestMail(unittest.TestCase):
    def test_mail_con_firma_y_sin_falla(self):
        lead = _mail(_lead(email="hola@ejemplo.com.ar"))[0]
        self.assertEqual("listo", lead.estado)
        borrador = lead.email_draft
        self.assertEqual("vidriera", borrador.regla)
        self.assertIn("Torre Norte", borrador.cuerpo)
        self.assertIn("Webs para desarrolladoras", borrador.cuerpo)
        self.assertNotRegex(borrador.cuerpo, r"segundos|tarda")
        _sin_tildes(self, borrador.asunto + borrador.cuerpo)

    def test_mail_con_selector_se_descarta(self):
        lead = _mail(_lead(email="hola@ejemplo.com.ar", vidriera="con_selector"))[0]
        self.assertEqual("descartado", lead.estado)


if __name__ == "__main__":
    unittest.main()
