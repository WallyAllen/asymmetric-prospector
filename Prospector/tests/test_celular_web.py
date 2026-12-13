"""El celular de la web, aunque no esté en un enlace `tel:`.

En España, de 94 teléfonos de Maps 58 eran fijos (9xx), y la auditoría solo
encontró 9 celulares en las webs porque leía nada más los enlaces `tel:` —y
los leía con el código de Argentina: un `tel:612345678` daba inválido.

Datos ficticios: este repo es público.
"""
from __future__ import annotations

from prospector.audit.signals import tel_de_la_web


def test_el_tel_sin_prefijo_se_lee_con_el_pais_del_lead():
    assert tel_de_la_web(["612345678"], "", "34") == "34612345678"


def test_un_celular_escrito_en_el_texto_le_gana_al_fijo_del_enlace():
    texto = "Oficina: 952 123 456 · Móvil y WhatsApp: 612 34 56 78 · info@ejemplo.es"
    assert tel_de_la_web(["+34952123456"], texto, "34") == "34612345678"


def test_entre_varios_enlaces_prefiere_el_celular():
    assert tel_de_la_web(["+34952123456", "+34612345678"], "", "34") == "34612345678"


def test_sin_celular_queda_el_primer_enlace():
    assert tel_de_la_web(["+34952123456"], "Llámenos al 952 123 456", "34") == "34952123456"


def test_precios_y_referencias_no_son_celulares():
    texto = "Desde 650.000 € · Ref. 2024-118 · 3 dormitorios · 120 m2 · CP 29600"
    assert tel_de_la_web([], texto, "34") is None


def test_celular_argentino_escrito_con_15():
    assert tel_de_la_web([], "Consultas al (011) 15 5000-0000", "54") == "5491150000000"
