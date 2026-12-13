"""El lint mide borradores accionables en su canal, sin alterar el historial."""
from prospector.lint import _canal, informe
from prospector.models import EmailDraft, Lead


def test_historial_y_contactos_cerrados_no_generan_alertas_de_mail():
    leads = [Lead(nombre=f"Ejemplo {i}", email="hola@ejemplo.com", estado=estado,
                  email_draft=EmailDraft(asunto="", cuerpo="historico", generado_por="plantilla"))
             for i, estado in enumerate(("enviado", "enviado_whatsapp", "rebotado",
                                         "respondido", "baja", "sin_whatsapp", "descartado"))]
    reporte = informe(leads)
    assert "0 borradores en cola" in reporte
    assert "sin asunto" not in reporte
    assert all(lead.email_draft.cuerpo == "historico" for lead in leads)


def test_whatsapp_legacy_con_email_no_se_confunde_con_mail():
    lead = Lead(nombre="Negocio Ejemplo", email="hola@ejemplo.com", estado="listo_whatsapp",
                email_draft=EmailDraft(cuerpo="Hola", generado_por="claude-v4-whatsapp"))
    assert _canal(lead) == "whatsapp"
    lead.email_draft.generado_por = "manual"
    lead.canal = "whatsapp"
    assert _canal(lead) == "whatsapp"
    assert "sin asunto" not in informe([lead])


def test_mail_listo_sin_asunto_sigue_marcado():
    lead = Lead(nombre="Negocio Ejemplo", email="hola@ejemplo.com", estado="listo",
                email_draft=EmailDraft(cuerpo="Hola", generado_por="manual"))
    assert "sin asunto" in informe([lead])
