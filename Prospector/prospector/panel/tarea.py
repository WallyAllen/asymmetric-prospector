"""Lo que la app le hace a un lead: marcarlo enviado, sin WhatsApp, respondido...

Corre en un proceso aparte, uno por acción, porque `config` fija las rutas de
`data/` según `PROSPECTOR_PAIS` al importarse: el servidor de la app atiende
los tres países a la vez y no puede escribir con las rutas de uno solo.

    python -m prospector.panel.tarea --pais es enviado_whatsapp <id>

Escribe con las mismas funciones que `send_whatsapp.py` y `respondio`, así el
registro y la cuota quedan iguales vengan de la terminal o de la app.
"""
from __future__ import annotations

import os
import sys

if __name__ == "__main__":
    os.environ["PROSPECTOR_PAIS"] = sys.argv[sys.argv.index("--pais") + 1]

from datetime import datetime, timezone  # noqa: E402

from ..config import AUDITED_FILE, COMPOSED_FILE, RAW_FILE, SENT_FILE  # noqa: E402
from ..deliver import cuota_whatsapp, registrar_whatsapp, traza_borrador  # noqa: E402
from ..storage import load_leads, read_json, save_leads, write_json  # noqa: E402

ACCIONES = ("enviado_whatsapp", "enviado_mail", "sin_whatsapp", "respondio", "baja", "descartar",
            "boceto_enviado", "propuesta_enviada", "fijar_whatsapp")


def _cambiar(lead_id: str, cambio) -> bool:
    """Aplica `cambio` al lead en cada etapa donde esté.

    En todas y no solo en leads_listos: al fusionar gana la etapa más avanzada,
    así que un "descartado" escrito en una sola etapa perdía contra el
    "auditado" de la otra y el lead volvía a aparecer.
    """
    encontrado = False
    for ruta in (RAW_FILE, AUDITED_FILE, COMPOSED_FILE):
        leads = load_leads(ruta)
        objetivo = [l for l in leads if l.id == lead_id]
        if objetivo:
            cambio(objetivo[0])
            save_leads(ruta, leads)
            encontrado = True
    return encontrado


def _fijar_texto(lead, texto: str | None, asunto: str | None) -> None:
    """Lo que se mandó es lo que queda en el borrador.

    En España los mensajes se retocan a mano antes de mandarlos (la LSSI pide
    contacto de a uno). Si se guardara la versión de la plantilla, después no
    habría forma de saber qué texto contestaron, y la regla de redacción dice
    que un mensaje enviado conserva el texto con el que salió.
    """
    if lead.email_draft is None:
        return
    if texto is not None and texto.strip() and texto != lead.email_draft.cuerpo:
        lead.email_draft.cuerpo = texto
        lead.email_draft.generado_por = f"{lead.email_draft.generado_por}+editado"
    if asunto is not None and asunto != lead.email_draft.asunto:
        lead.email_draft.asunto = asunto


def _sync_panel_best_effort(lead) -> None:
    if lead is None:
        return
    try:
        from ..integrations import agency_panel

        res = agency_panel.send_to_panel(lead)
        if res.ok and res.sent:
            agency_panel.flush_outbox()
    except Exception:  # noqa: BLE001
        pass


def ejecutar(accion: str, lead_id: str, nota: str = "", texto: str | None = None,
             asunto: str | None = None) -> str:
    ahora = datetime.now(timezone.utc).isoformat(timespec="seconds")

    if accion in ("respondio", "baja", "boceto_enviado", "propuesta_enviada"):
        from ..respuestas import avanzar, marcar
        lead = (marcar(lead_id, nota=nota, baja=accion == "baja") if accion in ("respondio", "baja")
                else avanzar(lead_id, accion, nota=nota))
        if lead is None:
            return "no se pudo: mirá el estado del lead"

        # `respuestas` escribe solo leads_listos; se copia a las otras etapas
        # para que todas digan lo mismo y ninguna fusión dependa del orden.
        def copiar(l):
            l.estado, l.respondido_el, l.nota_respuesta = lead.estado, lead.respondido_el, lead.nota_respuesta
        _cambiar(lead_id, copiar)
        _sync_panel_best_effort(lead)
        return "ok"

    if accion == "enviado_whatsapp":
        lead = next((l for l in load_leads(COMPOSED_FILE) if l.id == lead_id), None)
        if lead is None:
            return "no encontrado"
        _fijar_texto(lead, texto, asunto)
        registrar_whatsapp(lead, sync_panel=False)  # deja el registro y fija estado, canal y fecha
        cuota_whatsapp().anotar()

        def cambio(l):
            l.estado, l.canal, l.enviado_el = lead.estado, lead.canal, lead.enviado_el
            l.email_draft = lead.email_draft
    elif accion == "enviado_mail":
        lead = next((l for l in load_leads(COMPOSED_FILE) if l.id == lead_id), None)
        if lead is None:
            return "no encontrado"
        _fijar_texto(lead, texto, asunto)
        # Mismo registro que usa `send`: sin esta fila, el próximo `send` lo
        # vería pendiente y le mandaría el mail otra vez.
        registro = read_json(SENT_FILE, []) or []
        registro.append({
            "id": lead.id, "nombre": lead.nombre, "email": lead.email, "url": lead.url,
            "asunto": lead.email_draft.asunto if lead.email_draft else "",
            "score": lead.audit.score if lead.audit else None,
            "enviado_el": ahora, "manual": True, **traza_borrador(lead),
        })
        write_json(SENT_FILE, registro)
        lead.estado, lead.canal, lead.enviado_el = "enviado", "email", ahora

        def cambio(l):
            l.estado, l.canal, l.enviado_el = "enviado", "email", ahora
            l.email_draft = lead.email_draft
    elif accion == "sin_whatsapp":
        def cambio(l):
            l.estado = "sin_whatsapp"
            l.motivo_descarte = "Número sin acceso a WhatsApp, comprobado desde la app"
    elif accion == "fijar_whatsapp":
        # El número que Felipe encontró a mano (en la ficha de Maps o en su
        # Instagram). Va a `whatsapp_verificado`, que `para_whatsapp` mira
        # antes que nada: corrige los teléfonos que el minado guardó rotos.
        from ..config import settings
        from ..telefono import como_celular, normalizar
        cc = settings.whatsapp.country_code
        numero = normalizar(texto, cc)
        if numero.tipo == "fijo":
            # Lo pegó como WhatsApp: es un celular escrito sin el 15/9.
            numero = como_celular(numero, cc)
        if not numero.e164:
            return "ese número no parece válido"

        def cambio(l):
            l.whatsapp_verificado = f"https://wa.me/{numero.e164}"
            l.whatsapp_fuente = "a mano desde la app"
            l.telefono = texto.strip()
    elif accion == "descartar":
        def cambio(l):
            l.estado = "descartado"
            l.motivo_descarte = "Descartado a mano desde la app"
    else:
        return f"acción desconocida: {accion}"

    if not _cambiar(lead_id, cambio):
        return "no encontrado"
    if accion in ("enviado_whatsapp", "enviado_mail"):
        actualizado = next((l for l in load_leads(COMPOSED_FILE) if l.id == lead_id), lead)
        _sync_panel_best_effort(actualizado)
    return "ok"


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--pais", required=True)
    p.add_argument("accion", choices=ACCIONES)
    p.add_argument("id")
    p.add_argument("--nota", default="")
    p.add_argument("--texto")
    p.add_argument("--asunto")
    a = p.parse_args()
    resultado = ejecutar(a.accion, a.id, a.nota, a.texto, a.asunto)
    print(resultado)
    sys.exit(0 if resultado == "ok" else 1)
