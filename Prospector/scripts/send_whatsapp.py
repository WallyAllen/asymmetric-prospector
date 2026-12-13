"""Envío semi-manual por WhatsApp Web, con las mismas salvaguardas que el correo.

Abre el chat con el texto ya cargado y, si hay captura, la deja en el
portapapeles para pegarla. Lo que cambió respecto de la versión anterior:

  · **cuota diaria y ventana horaria** (`WA_DAILY_CAP`). Por defecto en 0 =
    sin tope: frenás vos con 'q', o con `--limite N` para una tanda. Con un
    número mayor que 0 vuelve el freno automático. Ojo: en correo pasarse
    cuesta entregabilidad; acá cuesta el número, con los chats adentro.
  · **registro real de lo enviado** en `data/04_sent/registro_whatsapp.json`,
    con fecha. Antes solo se marcaba `estado = "enviado"` —el mismo valor que
    usa el correo— así que 56 mensajes quedaron sin fecha, sin canal y fuera
    de todo registro: el sistema creía haber hecho 49 contactos cuando había
    hecho 105.
  · **lista de supresión**: quien pidió que no le escriban lo pidió para todos
    los canales, no solo para el correo.
  · **el número correcto** (ver `prospector/telefono.py`). La conversión
    anterior le ponía un `9` a todos los teléfonos, y el 69% de los que
    devuelve Maps son líneas fijas: un `9` delante no da el celular de ese
    negocio, da el de otra persona. Ahora se convierte fielmente, se elige el
    mejor número disponible (el `wa.me` de su propia web primero) y, si no se
    puede normalizar con confianza, se saltea el lead en vez de adivinar.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.parse
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

for _i, _arg in enumerate(sys.argv[1:], start=1):
    if _arg == "--pais" and _i + 1 < len(sys.argv):
        os.environ["PROSPECTOR_PAIS"] = sys.argv[_i + 1].strip().lower()
        break
    if _arg.startswith("--pais="):
        os.environ["PROSPECTOR_PAIS"] = _arg.split("=", 1)[1].strip().lower()
        break

from prospector.config import COMPOSED_FILE, PAIS, PAISES_VALIDOS, settings  # noqa: E402
from prospector.deliver import cola_whatsapp, cuota_whatsapp, registrar_whatsapp  # noqa: E402
from prospector.deliver.whatsapp import SIN_WHATSAPP_NI_CELULAR  # noqa: E402
from prospector.telefono import como_celular, para_whatsapp  # noqa: E402
from prospector.storage import load_leads, to_absolute, upsert  # noqa: E402
from prospector.utils import coincide_nicho  # noqa: E402
from prospector.zonas import coincide_zona, estado_zona, zona_de  # noqa: E402

def copiar_imagen(ruta: Path) -> bool:
    """Deja la captura en el portapapeles (solo Windows)."""
    ps = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        f"[System.Windows.Forms.Clipboard]::SetImage([System.Drawing.Image]::FromFile('{ruta}'))"
    )
    try:
        res = subprocess.run(["powershell", "-sta", "-c", ps], capture_output=True, text=True)
        return res.returncode == 0
    except OSError:
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description="Envío semi-manual por WhatsApp Web.")
    parser.add_argument("--sin-fijos", action="store_true",
                        help="saltear las líneas fijas: solo celulares y WhatsApp publicados")
    parser.add_argument("--probar-no-verificados", action="store_true",
                        help="incluir teléfonos sin WhatsApp publicado; el chat puede no existir")
    seleccion = parser.add_mutually_exclusive_group()
    seleccion.add_argument("--solo", metavar="TELEFONOS",
                           help="teléfonos de Maps separados por coma para limitar la tanda")
    seleccion.add_argument("--lista", type=Path, metavar="ARCHIVO",
                           help="archivo JSON con los IDs de los leads, en el orden de la tanda")
    parser.add_argument("--listar", action="store_true",
                        help="mostrar la selección sin abrir chats ni registrar envíos")
    parser.add_argument("--limite", type=int, help="tope para esta tanda, además del diario")
    parser.add_argument("--reintentar-celular", action="store_true",
                        help="los 'sin WhatsApp' cuyo fijo puede ser un celular sin 15: se abren con el 9")
    parser.add_argument("--pais", choices=PAISES_VALIDOS, default=PAIS,
                        help="campaña por país: ar (data/), es (data/es/) o us (data/us/)")
    parser.add_argument("--nicho", help="filtrar por parte de la búsqueda, sin distinguir tildes ni mayúsculas")
    parser.add_argument("--zona", help="filtrar por zona horaria o alias (madrid, canarias, miami, texas, pacifico)")
    parser.add_argument("--en-horario", action="store_true",
                        help="dejar solo los prospectos cuya ventana comercial está abierta ahora")
    args = parser.parse_args()
    ids_elegidos = None
    if args.lista is not None:
        try:
            ids_elegidos = json.loads(args.lista.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            parser.error(f"no se pudo leer --lista: {exc}")
        if not isinstance(ids_elegidos, list) or not all(
                isinstance(id_lead, str) and id_lead.strip() for id_lead in ids_elegidos):
            parser.error("--lista requiere un array JSON de IDs de leads")

    cfg = settings
    print("=" * 62)
    print(f"  WHATSAPP · envío semi-manual ({PAIS.upper()})")
    print("=" * 62)

    leads = load_leads(COMPOSED_FILE)
    cola = cola_whatsapp(leads, cfg, permitir_no_verificados=args.probar_no_verificados,
                         reintentar_celular=args.reintentar_celular)
    cola = [
        lead for lead in cola
        if coincide_nicho(lead.nicho, args.nicho) and coincide_zona(lead, args.zona)
    ]
    if args.en_horario and cola:
        cuota_tmp = cuota_whatsapp(cfg)
        cola = [l for l in cola if cuota_tmp.en_ventana(zona=zona_de(l))[0]]
    if args.solo:
        elegidos = {telefono.strip() for telefono in args.solo.split(",") if telefono.strip()}
        cola = [lead for lead in cola if lead.telefono in elegidos]
        faltantes = elegidos - {lead.telefono for lead in cola}
        if faltantes:
            print(f"  Fuera de la cola: {', '.join(sorted(faltantes))}")
    if args.sin_fijos:
        # Un fijo puede tener WhatsApp Business, pero la mayoría no, y cada uno
        # gasta un lugar del cupo diario para abrir un chat que no existe.
        # Conviene sobre todo mientras la auditoría no haya capturado todavía
        # los números que cada negocio publica en su propia web.
        antes = len(cola)
        cola = [l for l in cola if para_whatsapp(l, cfg.whatsapp.country_code).confianza >= 2]
        print(f"  --sin-fijos: {antes - len(cola)} líneas fijas fuera de esta tanda")
    if ids_elegidos is not None:
        por_id = {lead.id: lead for lead in cola}
        cola = [por_id[id_lead] for id_lead in dict.fromkeys(ids_elegidos) if id_lead in por_id]
        fuera = len(set(ids_elegidos) - por_id.keys())
        if fuera:
            print(f"  {fuera} IDs de la lista quedaron fuera de la cola pendiente.")
    if not cola:
        print("No hay mensajes de WhatsApp pendientes para esta selección.")
        return 0
    if args.listar:
        for i, lead in enumerate(cola[:args.limite or None], 1):
            print(f"  {i}. {lead.etiqueta}")
        return 0

    cuota = cuota_whatsapp(cfg)
    en_ventana, motivo = cuota.en_ventana(zona=zona_de(cola[0]))
    if not en_ventana:
        print(f"⚠  {motivo}.")
        if input("¿Seguir igual? (s/N): ").strip().lower() != "s":
            return 0
    if cuota.restantes <= 0:
        print(f"Cuota diaria agotada ({cuota.resumen}). Seguimos mañana.")
        return 0

    tope = min(cuota.restantes, args.limite) if args.limite else cuota.restantes
    tanda = cola[:tope]
    if cuota.sin_tope:
        print(f"{len(cola)} en cola · {len(tanda)} en esta tanda ({cuota.resumen}) "
              "· 'q' para cortar cuando quieras")
    else:
        print(f"{len(cola)} en cola · {cuota.restantes} disponibles hoy ({cuota.resumen})")
    print("-" * 62)

    for i, lead in enumerate(tanda, 1):
        numero = para_whatsapp(lead, cfg.whatsapp.country_code)
        # Un 011 2xxx/3xxx ya viene con el 9: probarlo como fijo solo daba
        # "no tiene WhatsApp" antes de llegar al número bueno.
        probo_celular = args.reintentar_celular or numero.tipo == "movil_probable"
        if args.reintentar_celular and numero.tipo != "movil_probable":
            numero = como_celular(numero, cfg.whatsapp.country_code)
        if not numero:
            print(f"[{i}/{len(tanda)}] {lead.etiqueta}: sin número usable "
                  f"({lead.telefono!r}), lo salteo.")
            continue

        borrador = lead.email_draft
        huso = zona_de(lead)
        info_h = estado_zona(huso, start_h=cfg.whatsapp.window_start_h,
                             end_h=cfg.whatsapp.window_end_h,
                             skip_weekends=cfg.whatsapp.skip_weekends)
        print(f"[{i}/{len(tanda)}] {lead.etiqueta}")
        print(f"          score {lead.audit.score if lead.audit else '?'}/100 · "
              f"{len(borrador.cuerpo.split())} palabras · allá {info_h['hora_destino']} ({huso})")
        print(f"          +{numero.e164} · {numero.etiqueta}")
        if probo_celular:
            print("          ⚠ número con 9 agregado: mandalo SOLO si el chat es del negocio")
        elif numero.tipo == "fijo":
            print("          ⚠ si no tiene WhatsApp Business, el chat no va a existir: no fuerces el envío")

        imagen_lista = False
        if borrador.adjunto:
            ruta = to_absolute(borrador.adjunto)
            if ruta and ruta.exists():
                imagen_lista = copiar_imagen(ruta)

        accion = input("          ENTER para abrir · 's' saltear · 'q' salir: ").strip().lower()
        if accion == "q":
            break
        if accion == "s":
            continue

        webbrowser.open(f"https://wa.me/{numero.e164}?text={urllib.parse.quote(borrador.cuerpo)}")
        if imagen_lista:
            print("          ✓ captura en el portapapeles: Ctrl+V para pegarla")

        resultado = input("          ¿Enviado? (ENTER sí / 'n' no / 'x' sin WhatsApp): ").strip().lower()
        # `upsert` y no `save_leads(leads)`: la tanda puede durar una hora, y
        # guardar la foto que se cargó al empezar pisaba lo que otro proceso
        # hubiera escrito mientras tanto.
        if resultado == "x" and not probo_celular and (
                celular := como_celular(numero, cfg.whatsapp.country_code)):
            # Maps guarda muchos celulares sin el 15: el mismo número con 9 puede
            # ser el WhatsApp del negocio. O el de un desconocido, si era un fijo.
            print(f"          ↻ probando como celular: +{celular.e164}")
            print("          ⚠ mandalo SOLO si el chat es del negocio (nombre o perfil de empresa)")
            webbrowser.open(f"https://wa.me/{celular.e164}?text={urllib.parse.quote(borrador.cuerpo)}")
            resultado = input("          ¿Enviado? (ENTER sí / 'n' no / 'x' tampoco): ").strip().lower()
            numero, probo_celular = celular, True
        if resultado == "" and probo_celular:
            # Comprobado a mano: la próxima vez sale directo como verificado.
            lead.whatsapp_verificado = f"https://wa.me/{numero.e164}"
            lead.whatsapp_fuente = "celular sin 15 en Maps, comprobado en el chat"
        if resultado == "x":
            lead.estado = "sin_whatsapp"
            # Con el celular también probado no vuelve a --reintentar-celular.
            lead.motivo_descarte = (SIN_WHATSAPP_NI_CELULAR if probo_celular
                                    else "Número sin acceso a WhatsApp, comprobado manualmente")
            upsert(COMPOSED_FILE, [lead])
            print("          ↷ registrado sin WhatsApp; sale de la cola")
        elif resultado == "":
            registrar_whatsapp(lead)
            cuota.anotar()
            upsert(COMPOSED_FILE, [lead])
            print(f"          ✓ registrado ({cuota.resumen})")
            if cuota.restantes <= 0:
                print("\nCuota diaria alcanzada. Mejor cortar acá.")
                break
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
