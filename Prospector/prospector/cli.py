"""Punto de entrada único:  py -m prospector <comando>"""
from __future__ import annotations

import argparse
import sys

from . import __version__
from .config import AUDITED_FILE, COMPOSED_FILE, PAIS, PAISES_VALIDOS, RAW_FILE, ensure_dirs, settings
from .logging_setup import setup_logging
from .storage import load_leads
from .utils import coincide_nicho
from .zonas import ETIQUETAS_ZONA, coincide_zona, estado_zona, zona_de

BANNER = r"""
  ┌─────────────────────────────────────────────┐
  │  PROSPECTOR  ·  prospección asimétrica      │
  └─────────────────────────────────────────────┘"""


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="prospector",
        description="Encuentra negocios con webs malas (o sin web) y escríbeles con pruebas.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Ejemplos:\n"
            "  py -m prospector mine \"clinicas dentales valencia\"\n"
            "  py -m prospector audit --limite 10\n"
            "  py -m prospector compose\n"
            "  py -m prospector send                # simulación\n"
            "  py -m prospector send --enviar-de-verdad --limite 5\n"
            "  py -m prospector lint                # calidad de la redacción\n"
            "  py -m prospector respondio un-dominio.com   # contestó: fuera de la cola\n"
            "  py -m prospector run \"fisioterapia sevilla\"\n"
        ),
    )
    p.add_argument("--verbose", "-v", action="store_true", help="traza detallada")
    p.add_argument("--pais", choices=PAISES_VALIDOS, default=PAIS,
                   help="campaña aislada por país: ar (data/), es (data/es/) o us (data/us/)")
    p.add_argument("--version", action="version", version=f"prospector {__version__}")
    sub = p.add_subparsers(dest="comando", required=True)

    m = sub.add_parser("mine", help="minar prospectos de un nicho")
    m.add_argument("query", nargs="+", help='p. ej. "clinicas dentales valencia"')
    m.add_argument("--fuente", choices=["maps", "buscador"], default="maps")
    m.add_argument("--max", type=int, help="tope de leads a extraer")
    m.add_argument("--scrolls", type=int, help="pasadas de scroll en Maps para ampliar el pool")
    m.add_argument("--min-rating", type=float, help="rating mínimo en Maps (por defecto 4.4; 0 desactiva)")
    m.add_argument("--min-resenas", type=int, help="mínimo de reseñas en Maps (por defecto 5; 0 desactiva)")
    m.add_argument("--max-resenas", type=int, help="tope de reseñas para evitar megafirmas (por defecto 1200; 0 desactiva)")
    m.add_argument("--incluir-franquicias", action="store_true", help="no filtrar franquicias ni grandes corporaciones")
    m.add_argument("--sin-contactos", action="store_true", help="no visitar las webs a por el email")
    m.add_argument("--visible", action="store_true", help="mostrar el navegador")

    e = sub.add_parser("enrich", help="segunda pasada buscando emails en lo ya minado")
    e.add_argument("--visible", action="store_true")

    a = sub.add_parser("audit", help="auditar las webs y calificar la oportunidad")
    a.add_argument("--limite", type=int, help="auditar solo los primeros N leads")
    a.add_argument("--forzar", action="store_true", help="reauditar incluso lo ya auditado")
    a.add_argument("--reanudar", action="store_true",
                   help="retomar una tanda cortada: saltea lo ya medido hoy")
    a.add_argument("--solo", metavar="VEREDICTO",
                   help="re-medir solo los de ese veredicto (p. ej. inaccesible, no_medido)")
    a.add_argument("--sin-ia", action="store_true", help="solo señales objetivas, sin jurado visual")
    a.add_argument("--umbral", type=int, help="score mínimo para no descartar (configurado en AUDIT_MIN_SCORE)")
    a.add_argument("--concurrencia", type=int, help="webs auditadas en paralelo")
    a.add_argument("--visible", action="store_true")

    c = sub.add_parser("compose", help="redactar los primeros mensajes")
    c.add_argument("--forzar", action="store_true", help="reescribir los que ya tienen borrador")
    c.add_argument("--sin-ia", action="store_true", help="usar solo el motor de plantillas")

    s = sub.add_parser("send", help="enviar la cola (simula por defecto)")
    s.add_argument("--enviar-de-verdad", action="store_true", help="enviar realmente los correos")
    s.add_argument("--limite", type=int, help="máximo de correos en esta tanda")
    s.add_argument("--lista", help="archivo JSON con los IDs de los leads a enviar")

    r = sub.add_parser("run", help="pipeline completo de una tirada")
    r.add_argument("query", nargs="+")
    r.add_argument("--fuente", choices=["maps", "buscador"], default="maps")
    r.add_argument("--enviar-de-verdad", action="store_true")
    r.add_argument("--limite", type=int)

    sub.add_parser("status", help="estado actual del embudo")
    sub.add_parser("horarios", help="ventanas de envío por zona horaria en hora argentina")
    sub.add_parser("lint", help="auditar la calidad de la redacción del corpus")
    rp = sub.add_parser("respondio", help="marcar que un lead contestó: sale de toda cola")
    rp.add_argument("clave", help="id, dominio, email o teléfono del lead")
    rp.add_argument("--nota", default="", help="qué dijo, para acordarte después")
    rp.add_argument("--baja", action="store_true",
                    help="no le interesa: además lo suprime en los dos canales")
    rw = sub.add_parser("recuperar-whatsapp",
                        help="dar de alta en el registro los envíos de WhatsApp sin rastro")
    rw.add_argument("--aplicar", action="store_true", help="escribir los cambios (por defecto simula)")
    rw.add_argument("--fecha", help="día real de esos envíos, AAAA-MM-DD (si no, queda sin fecha)")
    i = sub.add_parser("report", help="generar el informe HTML")
    i.add_argument("--minimo", type=int, default=0, help="score mínimo a incluir")

    cg = sub.add_parser("cargar", help="subir un prospecto directo al panel compartido (D1)")
    cg.add_argument("nombre", help="nombre del negocio o empresa")
    cg.add_argument("--tel", "--telefono", dest="telefono", default="", help="teléfono o WhatsApp")
    cg.add_argument("--rubro", default="", help="rubro o nicho del negocio")
    cg.add_argument("--email", default="", help="email de contacto")
    cg.add_argument("--web", default="", help="sitio web del negocio")
    cg.add_argument("--contacto", default="", help="nombre de la persona de contacto")
    cg.add_argument("--nota", default="", help="nota inicial o próxima acción")
    cg.add_argument("--canal", default="whatsapp", help="whatsapp | email | phone | web | meeting")
    cg.add_argument("--origen", default="prospector", help="prospector | direct | referral")
    cg.add_argument("--usuario", default="", help="id de empleado (felipe, simon, mikeas)")

    im = sub.add_parser("importar", help="subir un lote (CSV, JSON, TXT o stdin '-') al panel compartido")
    im.add_argument("origen_datos", help="ruta a archivo (.csv/.json/.txt) o '-' para leer desde stdin")
    im.add_argument("--rubro", default="", help="rubro por defecto si las filas no lo traen")
    im.add_argument("--canal", default="whatsapp", help="whatsapp | email | phone | web | meeting")
    im.add_argument("--origen", default="prospector", help="prospector | direct | referral")
    im.add_argument("--usuario", default="", help="id de empleado (felipe, simon, mikeas)")

    for comando in (e, a, c, s, sub.choices["status"], i):
        comando.add_argument("--nicho", help="filtrar por parte de la búsqueda, sin distinguir tildes ni mayúsculas")
        comando.add_argument("--zona", help="filtrar por huso o alias (madrid, canarias, miami, texas, pacifico, ar)")
    return p


def _imprimir_horarios() -> None:
    print(BANNER)
    print(f"  Ventana configurada · Mail {settings.mail.window_start_h:02d}:00–{settings.mail.window_end_h:02d}:00"
          f" · WhatsApp {settings.whatsapp.window_start_h:02d}:00–{settings.whatsapp.window_end_h:02d}:00 (hora del prospecto)\n")
    for huso in ETIQUETAS_ZONA:
        info = estado_zona(huso, start_h=settings.whatsapp.window_start_h,
                           end_h=settings.whatsapp.window_end_h,
                           skip_weekends=settings.whatsapp.skip_weekends)
        estado = "● ABIERTA" if info["en_ventana"] else f"○ cerrada (abre {info['proxima_arg']})"
        print(f"  {info['etiqueta']:<40} allá {info['hora_destino']} ({info['diferencia']:>3})  "
              f"→ {info['ventana_arg']}   {estado}")
    print()


def _estado(nicho: str | None = None, zona: str | None = None) -> None:
    etapas = (
        ("1 · minados", RAW_FILE),
        ("2 · auditados", AUDITED_FILE),
        ("3 · redactados", COMPOSED_FILE),
    )
    print(BANNER)
    print(f"  Campaña: --pais {PAIS}" + (f" · --zona {zona}" if zona else ""))
    for titulo, ruta in etapas:
        leads = [l for l in load_leads(ruta) if coincide_nicho(l.nicho, nicho) and coincide_zona(l, zona)]
        conteo: dict[str, int] = {}
        for lead in leads:
            conteo[lead.estado] = conteo.get(lead.estado, 0) + 1
        detalle = ", ".join(f"{v} {k}" for k, v in sorted(conteo.items())) or "vacío"
        print(f"  {titulo:<16} {len(leads):>4} leads   ({detalle})")

    crudos_filtrados = [l for l in load_leads(RAW_FILE) if coincide_nicho(l.nicho, nicho) and coincide_zona(l, zona)]
    if crudos_filtrados:
        por_zona: dict[str, int] = {}
        for lead in crudos_filtrados:
            z = zona_de(lead)
            por_zona[z] = por_zona.get(z, 0) + 1
        print("\n  Por zona horaria:")
        for z, cant in sorted(por_zona.items(), key=lambda par: -par[1]):
            info = estado_zona(z, start_h=settings.whatsapp.window_start_h,
                               end_h=settings.whatsapp.window_end_h,
                               skip_weekends=settings.whatsapp.skip_weekends)
            marca_h = "● en horario" if info["en_ventana"] else f"○ abre {info['proxima_arg']}"
            print(f"    {z:<32} {cant:>4} leads · allá {info['hora_destino']} ({info['ventana_arg']}) · {marca_h}")

    from .calificacion import potencial_comercial, prioridad_oportunidad, resumen_reputacion

    auditados = [l for l in load_leads(AUDITED_FILE) if coincide_nicho(l.nicho, nicho) and coincide_zona(l, zona)]
    calificados = [l for l in auditados if l.audit and l.estado != "descartado"]
    if calificados:
        calificados.sort(key=lambda l: (-prioridad_oportunidad(l), -l.audit.score))
        print("\n  Mejores oportunidades (dolor técnico + potencial comercial):")
        for lead in calificados[:5]:
            marca = "✉" if lead.contactable else "·"
            rep = resumen_reputacion(lead)
            rep_txt = f" · {rep}" if rep else ""
            print(
                f"    {marca} {lead.audit.score:>3}/100 (pot. {potencial_comercial(lead):>2})  "
                f"{lead.etiqueta[:44]:<44} {lead.audit.veredicto}{rep_txt}"
            )
    print()


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    log = setup_logging(verbose=args.verbose)
    ensure_dirs()

    from . import pipeline, report

    cfg = settings
    if getattr(args, "visible", False):
        cfg.mining.headless = False
        cfg.audit.headless = False
    if getattr(args, "max", None):
        cfg.mining.max_leads = args.max
    if getattr(args, "scrolls", None):
        cfg.mining.max_scrolls = args.scrolls
    if getattr(args, "min_rating", None) is not None:
        cfg.mining.min_rating = args.min_rating
    if getattr(args, "min_resenas", None) is not None:
        cfg.mining.min_reviews = args.min_resenas
    if getattr(args, "max_resenas", None) is not None:
        cfg.mining.max_reviews = args.max_resenas
    if getattr(args, "incluir_franquicias", False):
        cfg.mining.skip_franchises = False
    if getattr(args, "umbral", None) is not None:
        cfg.audit.min_score = args.umbral
    if getattr(args, "concurrencia", None):
        cfg.audit.concurrency = args.concurrencia
    if getattr(args, "sin_ia", False):
        cfg.audit.use_vision = False
        cfg.compose.use_ai = False

    try:
        if args.comando == "mine":
            pipeline.minar(" ".join(args.query), cfg, fuente=args.fuente,
                           enriquecer=not args.sin_contactos)
        elif args.comando == "enrich":
            pipeline.enriquecer_contactos(cfg, nicho=args.nicho, zona=args.zona)
        elif args.comando == "audit":
            pipeline.auditar_leads(cfg, forzar=args.forzar, limite=args.limite,
                                   solo_veredicto=args.solo, reanudar=args.reanudar,
                                   nicho=args.nicho, zona=args.zona)
        elif args.comando == "compose":
            pipeline.redactar_correos(cfg, forzar=args.forzar, nicho=args.nicho, zona=args.zona)
        elif args.comando == "send":
            lista_ids = None
            if args.lista:
                import json
                from pathlib import Path
                datos_lista = json.loads(Path(args.lista).read_text(encoding="utf-8-sig"))
                if not isinstance(datos_lista, list) or not all(isinstance(x, str) and x.strip() for x in datos_lista):
                    raise SystemExit("--lista requiere un array JSON de IDs de leads")
                lista_ids = set(datos_lista)
            pipeline.enviar_correos(cfg, simular=not args.enviar_de_verdad, limite=args.limite,
                                    nicho=args.nicho, zona=args.zona, lista_ids=lista_ids)
        elif args.comando == "run":
            pipeline.ejecutar_todo(" ".join(args.query), cfg, fuente=args.fuente,
                                   simular=not args.enviar_de_verdad, limite_envio=args.limite)
        elif args.comando == "status":
            _estado(nicho=args.nicho, zona=args.zona)
        elif args.comando == "horarios":
            _imprimir_horarios()
        elif args.comando == "respondio":
            from . import respuestas
            if respuestas.marcar(args.clave, nota=args.nota, baja=args.baja) is None:
                return 1
        elif args.comando == "lint":
            from . import lint
            lint.imprimir()
        elif args.comando == "recuperar-whatsapp":
            from . import migrate
            migrate.recuperar_whatsapp(simular=not args.aplicar, fecha=args.fecha)
        elif args.comando == "report":
            report.generar(minimo=args.minimo, nicho=args.nicho, zona=args.zona)
        elif args.comando == "cargar":
            from .integrations.importar import subir_lote_prospectos
            res = subir_lote_prospectos(
                [{
                    "nombre": args.nombre,
                    "telefono": args.telefono,
                    "rubro": args.rubro,
                    "email": args.email,
                    "web": args.web,
                    "contacto": args.contacto,
                    "nota": args.nota,
                    "canal": args.canal,
                }],
                rubro_default=args.rubro,
                origen=args.origen,
                canal=args.canal,
                usuario=args.usuario or None,
            )
            item = (res.get("detalle") or [{}])[0]
            est = item.get("estado")
            if est == "creado":
                print(f"✓ Cargado: {item.get('nombre')} ({item.get('telefono') or 'sin tel'})")
            elif est == "actualizado":
                print(f"= Ya existía (actualizado): {item.get('nombre')}")
            elif est == "conflicto":
                print(f"✗ Ya contactado por {item.get('dueno')}: {item.get('nombre')}")
                return 2
            elif est == "pendiente":
                print(f"! Sin conexión: guardado en pendientes ({item.get('error')})")
            else:
                print(f"✗ Error: {item.get('error') or 'no se pudo cargar'}")
                return 1
        elif args.comando == "importar":
            from .integrations.importar import (
                cargar_archivo_prospectos,
                parsear_prospectos_texto,
                subir_lote_prospectos,
            )
            if args.origen_datos == "-":
                items = parsear_prospectos_texto(sys.stdin.read(), rubro_default=args.rubro)
            else:
                items = cargar_archivo_prospectos(args.origen_datos, rubro_default=args.rubro)
            if not items:
                print("No se detectaron prospectos válidos para importar.")
                return 1
            res = subir_lote_prospectos(
                items,
                rubro_default=args.rubro,
                origen=args.origen,
                canal=args.canal,
                usuario=args.usuario or None,
            )
            print(
                f"Importación lista ({res['total']}): "
                f"{res['creados']} cargados · {res['actualizados']} actualizados · "
                f"{res['conflictos']} ya tomados · {res['pendientes']} pendientes · {res['errores']} errores"
            )
            for row in res.get("detalle", []):
                if row.get("estado") == "conflicto":
                    print(f"  - Conflicto: {row.get('nombre')} -> ya tomado por {row.get('dueno')}")
                elif row.get("estado") == "error":
                    print(f"  - Error: {row.get('nombre')} -> {row.get('error')}")
            if res["errores"] > 0 and res["creados"] == 0 and res["actualizados"] == 0 and res["pendientes"] == 0:
                return 1
    except KeyboardInterrupt:
        log.warning("Interrumpido. Lo ya medido quedó guardado: "
                    "retomá con `py -m prospector audit --reanudar`.")
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
