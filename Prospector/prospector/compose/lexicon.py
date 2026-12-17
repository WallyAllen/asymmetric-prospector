"""Vocabulario del prospecto y elección determinista de variantes.

Dos problemas del motor anterior se resuelven acá:

1. **Todos los rubros hablaban igual.** A una veterinaria, a un estudio
   contable y a una inmobiliaria se les decía la misma frase: "forma de
   reservar", "cómo contactar". El `nicho` —que es la consulta tal como se
   tipeó en el buscador— ya trae el rubro y la ciudad adentro y nadie los
   usaba. Es la única personalización disponible para el 73% del segmento de
   WhatsApp, que no tiene web y por lo tanto no tiene hallazgos que contar.

2. **La variación venía de `random.choice`.** Eso hace que el mismo lead
   recompuesto (`compose --forzar`) cambie de texto, que no se pueda
   reproducir un mensaje ya mandado, y que el reparto entre variantes sea
   parejo solo en promedio. Acá se elige por hash estable del id del lead:
   mismo lead, mismo texto, siempre; y reparto plano por construcción.

`hash()` de Python NO sirve para esto: está aleatorizado por proceso
(PYTHONHASHSEED), así que daría un texto distinto en cada corrida. Se usa
sha1, que es estable entre procesos y entre máquinas.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from typing import Sequence
from ..utils import es_indumentaria


# ─────────────────────────────── Elección determinista ───────────────────────────────

def _semilla(*partes: str) -> int:
    crudo = "|".join(p or "" for p in partes).encode("utf-8")
    return int.from_bytes(hashlib.sha1(crudo).digest()[:4], "big")


def elegir(opciones: Sequence[str], *partes: str) -> str:
    """Una opción estable para esta combinación de semillas.

    `partes` suele ser (lead.id, "apertura"): el id fija el lead y la etiqueta
    hace que dos ranuras distintas del mismo mensaje no elijan siempre el
    mismo índice (que produciría "variante 2 en todo" para un lead y
    "variante 0 en todo" para otro, o sea tres mensajes distintos en vez de
    3×3×3).
    """
    if not opciones:
        return ""
    return opciones[_semilla(*partes) % len(opciones)]


# ─────────────────────────────── Normalización ───────────────────────────────

def _plano(texto: str) -> str:
    """Minúsculas sin tildes, para comparar 'Odontologia' con 'odontología'."""
    limpio = unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode()
    return limpio.lower().strip()


# ─────────────────────────────── Rubros ───────────────────────────────

@dataclass(frozen=True, slots=True)
class Rubro:
    """Cómo habla el dueño de este negocio de lo que le pasa.

    · `plural`  → cómo nombrar el rubro en una búsqueda ("veterinarias")
    · `accion`  → lo que el cliente quiere hacer y no puede ("sacar un turno")
    · `no_ve`   → lo que no encuentra en la ficha de Maps ("los servicios ni los horarios")
    · `cliente` → cómo llamar a quien busca ("el que necesita un veterinario")
    """

    plural: str
    accion: str
    no_ve: str
    cliente: str


GENERICO = Rubro(
    plural="servicios de la zona",
    accion="ponerse en contacto",
    no_ve="qué hacen ni cómo contactarlos",
    cliente="el que los busca",
)

INDUMENTARIA = Rubro(
    plural="tiendas de ropa",
    accion="elegir una prenda y hacer un pedido",
    no_ve="las prendas, los talles disponibles ni cómo hacer un pedido",
    cliente="el que está buscando ropa",
)

# Se recorre en orden: la primera clave contenida en el nicho gana. Por eso las
# claves más específicas van antes que las genéricas ("clinica veterinaria"
# tiene que resolver a veterinaria, no a clínica médica).
_RUBROS: tuple[tuple[tuple[str, ...], Rubro], ...] = (
    (("veterinaria", "veterinario", "mascota", "pet shop"), Rubro(
        plural="veterinarias",
        accion="sacar un turno",
        no_ve="los horarios, si hay urgencias ni cómo sacar turno",
        cliente="el que tiene la mascota enferma")),
    (("odontolog", "dentista", "dental"), Rubro(
        plural="consultorios de odontología",
        accion="pedir un turno",
        no_ve="los tratamientos, las obras sociales ni cómo pedir turno",
        cliente="el que anda con dolor de muelas")),
    (("fisioterapia", "kinesiolog", "kinesio", "rehabilitacion"), Rubro(
        plural="centros de fisioterapia",
        accion="pedir un turno",
        no_ve="los tratamientos, las obras sociales ni cómo sacar turno",
        cliente="el que sale del traumatólogo con una orden")),
    (("academia", "ingles", "idiomas", "instituto", "curso"), Rubro(
        plural="academias de inglés",
        accion="preguntar por horarios y precios",
        no_ve="los cursos, los horarios ni cuánto sale",
        cliente="el que está buscando dónde anotarse")),
    # Desarrolladoras, promotoras de obra nueva y loteos en preventa: lo que se les
    # ofrece es el selector de unidades/viviendas o de lotes, no arreglar una web rota.
    (("promotora", "obra nueva", "promocion inmobiliaria", "new construction", "home builder", "homebuilder"), Rubro(
        plural="promotoras",
        accion="ver qué viviendas quedan libres",
        no_ve="qué viviendas siguen disponibles ni sus planos",
        cliente="el comprador que busca obra nueva")),
    (("desarrolladora", "emprendimiento", "en pozo", "fideicomiso", "constructora", "preventa", "land developer", "subdivision"), Rubro(
        plural="desarrolladoras",
        accion="ver qué unidades quedan libres",
        no_ve="qué unidades quedan disponibles ni cuánto salen",
        cliente="el que está por comprar en pozo")),
    (("loteo", "lotes", "parcelas", "urbanizacion", "barrio cerrado", "barrio privado"), Rubro(
        plural="loteos",
        accion="ver qué lotes quedan",
        no_ve="qué lotes quedan libres ni cuánto salen",
        cliente="el que está buscando terreno")),
    (("alquiler vacacional", "alquiler temporario", "apartamento turistico", "apartamentos turisticos", "vacation rental", "cabanas", "cabañas", "villas"), Rubro(
        plural="alojamientos vacacionales",
        accion="consultar disponibilidad y reservar directo",
        no_ve="las unidades, las fechas disponibles ni cómo reservar sin intermediarios",
        cliente="el que busca reservar directo sin comisión de portal")),
    (("inmigracion", "immigration", "extranjeria", "ciudadania", "visas"), Rubro(
        plural="despachos de inmigración",
        accion="pedir una consulta",
        no_ve="qué trámites llevan, en qué idiomas atienden ni cómo agendar una consulta",
        cliente="el que necesita resolver su residencia o ciudadanía")),
    # "tasaciones" es como se buscó a las inmobiliarias de Tigre, Pilar y Mar del
    # Plata: sin la clave caían en el rubro genérico ("hago webs para servicios
    # de la zona") y no recibían los textos del toque 1 para inmobiliarias.
    (("inmobiliaria", "propiedades", "bienes raices", "real estate", "realtor", "brokerage", "tasacion"), Rubro(
        plural="inmobiliarias",
        accion="consultar por una propiedad",
        no_ve="las propiedades ni cómo consultar por una",
        cliente="el que está buscando dónde mudarse")),
    (("abogado", "juridico", "legal", "estudio juridico"), Rubro(
        plural="estudios jurídicos",
        accion="pedir una consulta",
        no_ve="en qué se especializan ni cómo pedir una consulta",
        cliente="el que tiene un problema y no sabe a quién llamar")),
    (("contador", "contable", "impuesto"), Rubro(
        plural="estudios contables",
        accion="pedir una consulta",
        no_ve="qué servicios dan ni cómo pedir una consulta",
        cliente="el monotributista que necesita ordenarse")),
    (("taller", "mecanic", "automotor", "gomeria", "repuesto", "chapa y pintura", "carroceria", "detailing", "auto repair", "body shop"), Rubro(
        plural="talleres",
        accion="pedir un presupuesto",
        no_ve="qué arreglan, si atienden su marca ni cómo pedir presupuesto",
        cliente="el que tiene el auto parado")),
    (("cristaleria", "vidrieria", "vidrios", "espejos", "mampara", "cerramiento", "carpinteria de aluminio", "carpinteria metalica", "aberturas", "ventanas", "glass"), Rubro(
        plural="cristalerías",
        accion="pedir un presupuesto con las medidas",
        no_ve="qué trabajos hacen a medida ni cómo mandar las medidas para cotizar",
        cliente="el que necesita cambiar un cristal o cerrar un espacio")),
    (("carpinteria", "ebanisteria", "muebles a medida", "amoblamiento", "armarios", "vestidores", "gabinetes", "tapiceria"), Rubro(
        plural="carpinterías",
        accion="ver trabajos hechos y pedir presupuesto",
        no_ve="fotos de trabajos terminados ni cómo pedir un presupuesto a medida",
        cliente="el que quiere encargar un mueble o cocina a medida")),
    (("aire acondicionado", "climatizacion", "calefaccion", "aerotermia", "hvac", "refrigeracion", "toldo", "persiana", "cerrajer"), Rubro(
        plural="empresas de climatización y cierres",
        accion="pedir presupuesto o una visita técnica",
        no_ve="qué equipos instalan, qué zonas cubren ni cómo pedir presupuesto rápido",
        cliente="el que necesita instalar o reparar un equipo")),
    (("mudanza", "portes", "guardamuebles", "flete", "moving"), Rubro(
        plural="empresas de mudanzas",
        accion="pedir presupuesto para una mudanza",
        no_ve="qué incluye el servicio, si embalan ni cómo cotizar por WhatsApp",
        cliente="el que se está por mudar y compara presupuestos")),
    (("pasteleria", "reposteria", "panaderia", "obrador", "catering", "tartas", "tortas", "bakery"), Rubro(
        plural="obradores y empresas de catering",
        accion="ver qué preparan y hacer un encargo",
        no_ve="fotos de lo que hacen, las opciones por encargo ni cómo pedir",
        cliente="el que quiere encargar para un cumpleaños o un evento")),
    (("restaurante", "asador", "parrilla", "arroceria", "marisqueria", "trattoria", "pizzeria", "taberna", "bodegon", "comida casera", "casa de comidas"), Rubro(
        plural="restaurantes",
        accion="ver la carta y reservar mesa",
        no_ve="la carta actualizada, los precios ni cómo reservar directo",
        cliente="el que está buscando dónde comer hoy")),
    (("floristeria", "floreria", "ramos", "arreglos florales"), Rubro(
        plural="floristerías",
        accion="elegir un ramo y encargarlo",
        no_ve="los ramos, los precios ni cómo encargar un envío en el día",
        cliente="el que quiere mandar flores hoy")),
    (("peluqueria canina", "estetica canina", "guarderia canina", "residencia canina"), Rubro(
        plural="peluquerías caninas",
        accion="pedir un turno",
        no_ve="los servicios según tamaño, los horarios ni cómo pedir turno",
        cliente="el que busca dónde llevar a su perro")),
    (("agencia", "marketing", "publicidad", "diseño web", "diseno web"), Rubro(
        plural="agencias",
        accion="pedir un presupuesto",
        no_ve="qué hacen, para quién trabajaron ni cómo pedirles presupuesto",
        cliente="el que está buscando con quién trabajar")),
    (("reforma", "construc", "albañil", "albanil", "pintura", "plomer"), Rubro(
        plural="reformas",
        accion="pedir un presupuesto",
        no_ve="qué trabajos hacen ni cómo pedir un presupuesto",
        cliente="el que quiere arreglar la casa")),
    (("estetica", "belleza", "peluquer", "spa", "wellness"), Rubro(
        plural="centros de estética",
        accion="sacar un turno",
        no_ve="los tratamientos, los precios ni cómo sacar turno",
        cliente="el que está eligiendo dónde ir")),
    (("clinica", "medic", "salud", "consultorio", "laboratorio"), Rubro(
        plural="centros de salud",
        accion="sacar un turno",
        no_ve="las especialidades, las obras sociales ni cómo sacar turno",
        cliente="el que necesita atenderse")),
)


def rubro_de(nicho: str | None, nombre: str = "") -> Rubro:
    """El vocabulario del rubro, o el genérico si no se reconoce.

    Degradación elegante a propósito: un nicho nuevo no rompe la redacción,
    solo la deja tan genérica como estaba antes de existir este módulo.
    """
    texto = _plano(nicho or "")
    if es_indumentaria(nicho or ""):
        return INDUMENTARIA
    for claves, rubro in _RUBROS:
        if any(clave in texto for clave in claves):
            if "contable" in claves and re.search(r"\b(asociados|srl|s\.r\.l|sa|s\.a)\b", _plano(nombre)):
                return Rubro(rubro.plural, rubro.accion, rubro.no_ve,
                             "la empresa que necesita llevar la contabilidad al día")
            return rubro
    return GENERICO


# ─────────────────────────────── Ciudades ───────────────────────────────

# El nicho se tipea como "veterinarias La Plata": la ciudad va al final y no
# hay separador. Se buscan por lista porque partir por palabras es frágil
# (una ciudad de tres palabras como "San Miguel de Tucumán" se rompe sola).
# Las compuestas van primero para que "Mar del Plata" gane sobre "La Plata".
_CIUDADES: tuple[str, ...] = (
    "San Miguel de Tucumán", "Mar del Plata", "Bahía Blanca", "Buenos Aires",
    "La Plata", "Villa Carlos Paz", "San Isidro", "Santa Fe", "La Rioja",
    "Vicente López", "Tigre", "Pilar", "Escobar", "City Bell", "Martínez",
    "Córdoba", "Mendoza", "Rosario", "Salta", "Quilmes", "Tucumán", "Neuquén",
    "Corrientes", "Posadas", "Resistencia", "San Juan", "San Luis", "Paraná",
    "Barcelona", "Madrid", "Valencia", "Sevilla", "Zaragoza", "Bilbao",
    "Costa del Sol", "Costa Blanca", "Palma de Mallorca", "Mallorca", "Marbella",
    "Estepona", "Málaga", "Alicante", "Murcia", "Granada", "Vigo", "Gijón",
    "A Coruña", "Coruña", "Santander", "San Sebastián", "Donostia", "Valladolid",
    "Elche", "Jerez", "Cádiz", "Tenerife", "Las Palmas", "Castellón", "Tarragona",
    "Girona", "Sabadell", "Terrassa", "Alcalá de Henares", "Móstoles", "Getafe",
    "Leganés", "Pozuelo", "Majadahonda", "Las Rozas",
    "Miami Beach", "Coral Gables", "Fort Lauderdale", "West Palm Beach",
    "Los Ángeles", "San Antonio", "Miami", "Doral", "Hialeah", "Kendall",
    "Homestead", "Orlando", "Kissimmee", "Tampa", "Houston", "Katy",
    "Dallas", "Irving", "Plano", "Fort Worth", "Austin",
)


def ciudad_de(nicho: str | None) -> str:
    """La ciudad del nicho, bien escrita, o "" si no se reconoce.

    Devuelve la forma canónica de la lista, no la que tipeó el usuario: el
    nicho real del corpus incluye "dentistas en mar del plata" y
    "Odontologia estética La Plata". Citarlo crudo entre comillas —como hacía
    `_termino_busqueda()`— metía en el mensaje los errores de tipeo propios.
    """
    texto = _plano(nicho or "")
    for ciudad in _CIUDADES:
        if _plano(ciudad) in texto:
            return ciudad
    return ""


def busqueda_de(nicho: str | None) -> str:
    """Cómo referirse a la búsqueda que llevó hasta el prospecto.

    "veterinarias en La Plata", no '"veterinarias La Plata"'. Sin comillas,
    con preposición y con la ciudad bien escrita.
    """
    rubro = rubro_de(nicho)
    ciudad = ciudad_de(nicho)
    return f"{rubro.plural} en {ciudad}" if ciudad else rubro.plural


# ─────────────────────────────── Toque 1 por WhatsApp: inmobiliarias ───────────────────────────────
# Spec 009. La v4 (125 mensajes en cola) abría describiendo la portada, cerraba
# preguntando qué sistema usaban y tres rechazos contestaron "ya tenemos CRM":
# la pregunta les servía de salida. Acá lidera una falla que se comprueba
# abriendo la web, y la consecuencia está escrita para una inmobiliaria.
# `{v}`/`{vc}` salen de VERBO/VERBO_CELU, `{d}` es el dominio, `{s}` los segundos.

VERBO = ("Entré a {d}", "Abrí {d}", "Miré {d}")
VERBO_CELU = ("Entré a {d} desde el celu", "Abrí {d} en el celu", "Miré {d} desde el celular")

SALUDOS_V5 = ("Hola, ¿qué tal?", "Hola, buenas.", "Hola, ¿cómo va?", "Buenas, ¿qué tal?")
PRESENTACIONES_V5 = (
    "Soy {nombre}, hago webs para {plural}.",
    "Soy {nombre} y armo webs para {plural}.",
    "Te escribo por algo puntual. Soy {nombre}, hago webs para {plural}.",
    "Me llamo {nombre} y trabajo haciendo webs de {plural}.",
    "Soy {nombre}, diseño webs para {plural}.",
)

OBSERVACION = {
    "carga_lenta": (
        "{v} y tardó {s} segundos en mostrar algo.",
        "{v} y la portada tardó {s} segundos en aparecer, con una conexión normal.",
        "{v}: {s} segundos hasta que se ve la portada.",
    ),
    "sin_contacto": (
        "{v} y no encontré cómo consultar: no hay formulario, ni teléfono para tocar, ni WhatsApp.",
        "{v} y no hay forma de consultar desde la web: ni WhatsApp, ni teléfono para tocar, ni formulario.",
    ),
    "sin_tel_movil": (
        "{vc} y la única forma de consultar es un formulario: no hay WhatsApp ni teléfono para tocar.",
        "{vc} y para consultar hay que llenar un formulario; no hay botón de WhatsApp ni de llamar.",
    ),
    "overflow_mobile": (
        "{vc} y la página se sale de la pantalla: hay que arrastrar para los costados para leer.",
        "{vc} y queda más ancha que la pantalla, así que se lee cortada.",
    ),
    "sin_viewport": (
        "{vc} y se ve la web de la compu en miniatura: hay que hacer zoom para leer.",
        "{vc} y aparece la versión de escritorio achicada; sin zoom no se lee.",
    ),
    "popup_intrusivo": (
        "{v} y lo primero que aparece es un aviso que tapa la pantalla y hay que cerrar.",
    ),
    "sitio_inaccesible": (
        "Quise entrar a {d} y no cargó, probé dos veces.",
    ),
}

# El que más pesa para una inmobiliaria es el propietario que quiere vender: llega
# recomendado y mira la web antes de llamar. El comprador consulta en el portal.
CONSECUENCIA_INMOBILIARIA = {
    "carga_lenta": (
        "El propietario que te recomendaron entra a mirarte antes de llamar, y lo primero que ve es la espera.",
        "El que busca casa tiene diez pestañas abiertas y cierra la que tarda.",
        "En ese tiempo, el que estaba mirando una propiedad ya volvió atrás.",
        "El que está eligiendo a quién darle su casa para vender compara dos o tres webs, y la que tarda queda última.",
    ),
    "sin_contacto": (
        "El que ve una casa que le gusta tiene que buscar tu número, y casi siempre lo deja para después.",
        "El propietario que te recomendaron entra a mirarte y no tiene cómo escribirte desde ahí.",
    ),
    "sin_tel_movil": (
        "El que mira casas desde el celu quiere escribir por WhatsApp y listo; un formulario lo deja para después.",
        "El que encontró la casa que buscaba quiere preguntar ya, y un formulario lo enfría.",
    ),
    "overflow_mobile": (
        "Casi todo el que busca casa lo hace desde el celu, y lo ve roto en los primeros segundos.",
        "El propietario que te recomendaron entra a mirarte desde el celu y se lleva esa imagen.",
    ),
    "sin_viewport": (
        "Casi todo el que busca casa lo hace desde el celu, y nadie hace zoom para leer una ficha.",
        "El propietario que te recomendaron entra a mirarte desde el celu y se lleva esa imagen.",
    ),
    "popup_intrusivo": (
        "El que entra a ver propiedades tiene que sacarse eso de encima antes de ver una sola casa.",
        "La primera impresión de la inmobiliaria termina siendo un cartel que estorba.",
    ),
    "sitio_inaccesible": (
        "El que te busca y se encuentra con eso no vuelve a probar: entra al siguiente resultado.",
        "El propietario que te recomendaron te busca para chequearte y termina llamando a la otra que le nombraron.",
    ),
}

# La oferta nombra lo que se arregla; "esa pantalla" no dice nada.
# En las fallas de contacto la oferta muestra lo que hace el sistema detrás de la
# web (la consulta que llega con la propiedad, la tasación que queda anotada) sin
# decir "sistema": la palabra la leen como "otro CRM" y contestan "ya tenemos".
OFERTA = {
    "carga_lenta": (
        "Te armo un boceto de esa misma portada cargando rápido.",
        "Te hago un boceto de cómo quedaría esa portada, liviana.",
        "Te muestro en un boceto cómo sería esa portada sin la espera.",
    ),
    "sin_contacto": (
        "Te armo un boceto donde la consulta te llega al WhatsApp con la propiedad que miraban.",
        "Te hago un boceto con un botón de tasación que te deja los datos del que quiere vender.",
        "Te armo un boceto con WhatsApp en cada propiedad: la consulta llega con la ficha.",
    ),
    "sin_tel_movil": (
        "Te armo un boceto con WhatsApp en cada propiedad: la consulta llega diciendo cuál es.",
        "Te hago un boceto donde la consulta te llega al WhatsApp con la propiedad que miraban.",
    ),
    "overflow_mobile": (
        "Te armo un boceto de cómo se vería bien en el celu.",
        "Te hago un boceto de esa portada adaptada al celular.",
    ),
    "sin_viewport": (
        "Te armo un boceto de cómo se vería bien en el celu.",
        "Te hago un boceto de esa portada adaptada al celular.",
    ),
    "popup_intrusivo": (
        "Te armo un boceto de la portada sin ese aviso, mostrando las propiedades de entrada.",
    ),
}

# Siete y no cinco: con cinco, el cierre era la oración más repetida del corpus (26 %).
CIERRE = ("¿Te lo paso?", "¿Te lo mando?", "¿Querés verlo?", "Es sin cargo, ¿te lo paso?",
          "¿Te sirve que te lo pase?", "¿Lo querés ver?", "Si te sirve, ¿te lo mando?")
CIERRE_INACCESIBLE = ("Si querés te paso qué error me apareció, ¿te sirve?",)


# ─────────────────────────────── Spec 010: mail v6 e identidad en WhatsApp ───────────────────────────────
# Los dos clientes que pagaron seña (Monte, Portillo) recibieron el formato formal:
# nombre completo, qué hace, LinkedIn y teléfono. El cuerpo es el de la v5.

SALUDOS_MAIL_V6 = ("Hola, ¿qué tal?", "Hola, ¿cómo va?", "Buenas, ¿cómo estás?")
PRESENTACIONES_MAIL_V6 = (
    "Soy {nombre}, de La Plata, y hago {oficio}.",
    "Me llamo {nombre} y me dedico a hacer {oficio}.",
    "Te escribo por algo puntual de tu web. Soy {nombre} y hago {oficio}.",
)
REPUTACION_MAIL_V6 = (
    "En Maps tenés {rep}: gente que te busca hay.",
    "Vi que tenés {rep} en Maps, así que demanda hay.",
)
# Real: Monte pidió la web orientada a tasaciones. No se nombra.
QUE_HAGO_MAIL_V6 = (
    "Ahora estoy armando la web de una inmobiliaria de Zona Norte, orientada a tasaciones.",
    "Hoy estoy terminando la web de una inmobiliaria de Zona Norte que la pidió pensada para captar propiedades.",
    "Es lo que estoy haciendo para una inmobiliaria de Zona Norte: una web pensada para que el que quiere vender pida la tasación.",
)
CIERRE_MAIL_V6 = (
    "Me lleva un par de horas armarlo. ¿Te lo paso para que lo veas?",
    "No tiene costo. ¿Querés que te lo mande?",
    "Lo armo en un par de horas. ¿Te lo mando y lo ves con calma?",
    "No te cobro el boceto. ¿Te lo paso y me decís qué te parece?",
)
IDENTIDAD_V6 = (
    "Te dejo mi LinkedIn por si querés ver quién soy: {enlace}",
    "Por si querés saber quién te escribe: {enlace}",
)


# ─────────────────────────────── Spec 012: qué usa la web ───────────────────────────────
# Cinco de las siete inmobiliarias que respondieron ya tenían CRM. Con CRM se nombra
# el suyo: la web lee lo que ya cargan, no es otra cosa más para administrar. Sin CRM
# detectado no se sabe si no usan nada o usan uno que no reconocemos, así que la frase
# es cierta en los dos casos y no nombra productos. Ni "sistema" ni "CRM": abren la
# salida del "ya tenemos" (009). Tope 11 palabras: el peor mail v6 queda en 150.
NOMBRE_SISTEMA = {
    "tokko": "Tokko",
    "wasi": "Wasi",
    "inmovilla": "Inmovilla",
    "witei": "Witei",
    "mobilia": "Mobilia",
    "inmoweb": "Inmoweb",
    "habitatsoft": "HabitatSoft",
    "mediaelx": "Mediaelx",
    "kvcore": "BoldTrail",
    "sierrainteractive": "Sierra Interactive",
    "realgeeks": "Real Geeks",
    "luxurypresence": "Luxury Presence",
    "idxbroker": "IDX Broker",
}
PROPIEDADES_MAIL_V6 = {
    "crm": (
        "Tus propiedades saldrían solas de {sistema}, sin cargarlas dos veces.",
        "Las propiedades salen de tu {sistema}: no cargás nada dos veces.",
    ),
    "desconocido": (
        # Diez palabras como mucho, igual que las de "crm". La línea de
        # felipeborrazas.com en la firma (e1c3c94) llevó el peor mail de
        # `sin_contacto` a 151 palabras, sobre el tope de 150 de `validar`.
        "Tu web nueva funciona con lo que uses para las propiedades.",
        "Tu web nueva se adapta a lo que uses para propiedades.",
    ),
}


# ─────────────────────────────── Spec 013: desarrolladoras y loteos ───────────────────────────────
# Acá no hay falla que contar: la web anda (score bajo) y muestra el proyecto. Lo que
# el comprador no puede hacer es ver qué queda libre, y eso es lo que se vende. La
# observación se comprueba abriendo la ficha que midió el auditor: en la muestra del
# 03/11 ninguna de las 10 webs mostraba el estado por unidad. {emp} es el nombre del
# emprendimiento (de la ruta de la ficha; {emp1} cuando hace falta uno solo), {u}/{us} el plural/singular y {a} su
# género: «unidad reservada», «lote reservado».
UNIDADES = {
    "desarrolladoras": ("unidades", "unidad", "a"),
    "promotoras": ("viviendas", "vivienda", "a"),
    "loteos": ("lotes", "lote", "o"),
}
OBSERVACION_VIDRIERA = (
    "Entré a {d} y miré {emp}: está la info del proyecto, pero no se ve qué {u} quedan libres.",
    "Miré {emp} en {d}. Se ve el proyecto, pero no qué {u} siguen disponibles.",
    "Abrí {d}, miré {emp} y no encontré cómo ver qué {u} quedan.",
)
CONSECUENCIA_VIDRIERA = (
    "Para saber si queda algo, el comprador tiene que escribir y esperar, y muchos no escriben.",
    "El interesado tiene que preguntar qué queda, y el que no pregunta se va a mirar otro proyecto.",
    "El que llega con ganas de comprar no sabe si todavía hay algo para él, y sigue de largo.",
)
OFERTA_VIDRIERA = (
    "Te armo un boceto de {emp1} donde cada {us} se toca y muestra si sigue libre, con WhatsApp para consultar.",
    "Puedo armarte un boceto de {emp1} con cada {us} marcad{a} como libre, reservad{a} o vendid{a}.",
    "Te hago un boceto de {emp1} con el estado de cada {us} a la vista y un WhatsApp en cada un{a}.",
)
OFERTA_SIN_WEB_EMPRENDIMIENTO = (
    "Te armo un boceto de una página con tus emprendimientos y qué {u} quedan libres en cada uno.",
    "Puedo armarte un boceto de una página donde se ve qué {u} te quedan y se consulta por WhatsApp.",
)
ASUNTOS_VIDRIERA = ("qué {u} quedan", "una idea para la web", "{u} disponibles en la web")
