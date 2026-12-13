"""Normalización de teléfonos a formato WhatsApp, y de dónde sacar el mejor.

Por qué esto es un módulo propio y no dos líneas sueltas: **el 69% de los
teléfonos que Maps devuelve son líneas fijas**, y la versión anterior
(`scripts/send_whatsapp.py`) les anteponía un `9` a todos. Un `9` delante de
un número argentino no lo convierte en el celular de ese negocio: lo convierte
en *otro* número, el celular de alguien más. De los 56 mensajes de la primera
tanda, 33 salieron así.

La regla del plan de numeración argentino, que es lo único que hay que
respetar:

    fijo    0 221 421-9413      →  54 221 4219413      (sin 9)
    móvil   0 221 15-421-9413   →  54 9 221 4219413    (con 9, sin el 15)

No hay forma de deducir el segundo a partir del primero. Son dos números
distintos. Así que acá **nunca se inventa un dígito**: se convierte fielmente
y se etiqueta con qué confianza, y quien envía decide.

Orden de preferencia para elegir a qué número escribir:

    1. el `wa.me` de su propia web  → verificado: lo publicó el negocio
    2. un `tel:` de su web que sea móvil
    3. el teléfono de Maps, si es móvil
    4. cualquier fijo                → puede tener WhatsApp Business, o no:
                                       si no lo tiene, WhatsApp lo dice al
                                       abrir el chat y no se manda nada, que
                                       es exactamente el fallo que se quiere
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlparse

# Países donde el móvil lleva un dígito extra después del código de país.
# Argentina intercala un 9; España y EE. UU. no.
_MOVIL_NACIONAL = {"54": "9"}

# Largo del número nacional (área + abonado, sin 0 ni 15).
# Argentina: 10 · España: 9 · EE. UU. / NANP: 10.
_LARGO_NACIONAL = {"54": 10, "34": 9, "1": 10}
_NO_GEOGRAFICOS = {
    "54": ("800", "810", "600", "610"),
    "34": ("800", "900", "901", "902"),
    "1": ("800", "888", "877", "866", "855", "844", "833"),
}

# Un E.164 sin el "+" tiene entre 8 y 15 dígitos.
_LARGO_MIN, _LARGO_MAX = 8, 15


@dataclass(frozen=True, slots=True)
class Telefono:
    """Un número listo para `wa.me`, con su procedencia.

    · `e164`      dígitos, sin "+", como lo quiere wa.me. "" si no se pudo.
    · `tipo`      movil | fijo | internacional | invalido
    · `verificado` True solo si el número salió de un enlace de WhatsApp
                   publicado por el propio negocio.
    """

    e164: str
    tipo: str
    verificado: bool = False

    def __bool__(self) -> bool:
        return bool(self.e164)

    @property
    def confianza(self) -> int:
        """Para ordenar la cola: primero a quien seguro está en WhatsApp."""
        if not self.e164:
            return 0
        if self.verificado:
            return 3
        return {"movil": 2, "internacional": 2, "fijo": 1, "movil_probable": 1}.get(self.tipo, 1)

    @property
    def etiqueta(self) -> str:
        if self.verificado:
            return "WhatsApp publicado por el negocio"
        return {"movil": "celular",
                "movil_probable": "celular cargado sin 15: confirmá que el chat sea del negocio",
                "fijo": "línea fija (puede no tener WhatsApp)",
                "internacional": "número internacional"}.get(self.tipo, "sin teléfono usable")


SIN_TELEFONO = Telefono("", "invalido")


def _digitos(crudo: str | None) -> tuple[str, bool]:
    """(solo dígitos, venía con prefijo internacional explícito)."""
    limpio = re.sub(r"[^\d+]", "", crudo or "")
    if limpio.startswith("+"):
        return re.sub(r"\D", "", limpio), True
    solo = re.sub(r"\D", "", limpio)
    if solo.startswith("00"):          # prefijo de salida internacional
        return solo[2:], True
    return solo, False


def _clasificar_nacional(cc: str, nacional: str) -> str | None:
    """Devuelve 'movil', 'fijo' o None si el número nacional es inválido."""
    largo = _LARGO_NACIONAL.get(cc)
    if largo and len(nacional) != largo:
        return None
    if cc in _NO_GEOGRAFICOS and nacional.startswith(_NO_GEOGRAFICOS[cc]):
        return None
    if cc == "34":
        if nacional[0] in "67":
            return "movil"
        if nacional[0] in "89":
            return "fijo"
        return None
    if cc == "1":
        # Plan NANP: área [2-9]XX y central [2-9]XX. Móvil y fijo no se distinguen.
        if nacional[0] in "01" or nacional[3] in "01":
            return None
        return "fijo"
    return "fijo"


def normalizar(crudo: str | None, cc: str = "54") -> Telefono:
    """Un teléfono en cualquier formato → E.164 sin "+", sin inventar dígitos."""
    digitos, internacional = _digitos(crudo)
    if not digitos:
        return SIN_TELEFONO

    movil = _MOVIL_NACIONAL.get(cc, "")
    largo_esperado = _LARGO_NACIONAL.get(cc, 9)

    if internacional or (digitos.startswith(cc) and len(digitos) >= len(cc) + largo_esperado):
        if not digitos.startswith(cc):
            # Otro país: se respeta tal cual, no se le aplica el plan local.
            return _acotar(digitos, "internacional")
        resto = digitos[len(cc):]
        largo = _LARGO_NACIONAL.get(cc)
        if movil and resto.startswith(movil) and len(resto) >= 10:
            if largo and len(resto) != largo + len(movil):
                return SIN_TELEFONO
            return _acotar(digitos, "movil")
        tipo = _clasificar_nacional(cc, resto)
        return _acotar(digitos, tipo) if tipo else SIN_TELEFONO

    nacional = digitos.lstrip("0")     # el 0 es prefijo de larga distancia
    if not nacional:
        return SIN_TELEFONO

    # Móvil escrito a la argentina: área + 15 + abonado.
    # Área + abonado suman 10 dígitos. Con el 15 intercalado deben ser 12;
    # sin esto, 0221 590-0000 se confundía con 022 15 900000.
    coincidencia = re.fullmatch(r"(\d{2,4})15(\d{6,8})", nacional) if movil and len(nacional) == 12 else None
    if coincidencia:
        area, abonado = coincidencia.groups()
        return _acotar(f"{cc}{movil}{area}{abonado}", "movil")

    tipo = _clasificar_nacional(cc, nacional)
    if not tipo:
        return SIN_TELEFONO
    return _acotar(f"{cc}{nacional}", tipo)


def _acotar(digitos: str, tipo: str) -> Telefono:
    return Telefono(digitos, tipo) if _LARGO_MIN <= len(digitos) <= _LARGO_MAX else SIN_TELEFONO


def de_enlace_whatsapp(href: str | None) -> Telefono:
    """El número detrás de un `wa.me/…`, `api.whatsapp.com/send?phone=…`.

    Es el único número del que se sabe con certeza que está en WhatsApp: lo
    publicó el negocio en su propia web. `probe_js.py` ya encontraba estos
    enlaces desde el principio — los contaba y tiraba el href.
    """
    if not href:
        return SIN_TELEFONO
    try:
        url = urlparse(href)
    except ValueError:
        return SIN_TELEFONO
    crudo = (parse_qs(url.query).get("phone") or [""])[0]
    if not crudo:
        crudo = url.path.strip("/").split("/")[-1]
    digitos = re.sub(r"\D", "", crudo)
    if not (_LARGO_MIN <= len(digitos) <= _LARGO_MAX):
        return SIN_TELEFONO
    es_movil = digitos.startswith("549") or (
        digitos.startswith("34") and len(digitos) == 11 and digitos[2] in "67"
    )
    tipo = "movil" if es_movil else "fijo"
    return Telefono(digitos, tipo, verificado=True)


def como_celular(tel: Telefono, cc: str = "54") -> Telefono:
    """El mismo número leído como celular: con el 9, para el segundo intento.

    Maps guarda muchos celulares sin el 15 (`011 3555-0100`) y `normalizar` los
    toma por fijos, porque escritos así no se distinguen. Ni la metadata de
    `phonenumbers` los separa: el 12/11/2026 dio "válido como fijo y como
    celular" a 627 de 671 números de la cola, y a 112 de los 124 que WhatsApp
    ya había rechazado. El único árbitro es WhatsApp.

    Por eso esto nunca se usa solo: se ofrece después de que la versión fija
    dio "no está en WhatsApp", y se manda únicamente si el chat que se abre es
    del negocio. Si el número era un fijo de verdad, con el 9 es el celular de
    otra persona, que es el bug que este módulo existe para evitar.
    """
    movil = _MOVIL_NACIONAL.get(cc, "")
    if not movil or tel.verificado or tel.tipo != "fijo" or not tel.e164.startswith(cc):
        return SIN_TELEFONO
    return Telefono(f"{cc}{movil}{tel.e164[len(cc):]}", "movil")


def _celular_sin_15(tel: Telefono) -> bool:
    """Un 011 2xxx o 3xxx: en el AMBA los fijos empiezan con 4, 5 o 6.

    En el historial, los 011 que WhatsApp rechazó como fijo eran 4xxx y 5xxx,
    y los que sí abrieron, 4xxx a 7xxx. Ningún 3xxx abrió como fijo. Y el
    12/11/2026 la primera concesionaria de la cola tenía su `011 3xxx-xxxx` en
    Maps y publicaba ese número con el 9 en su Linktree. Fuera del 011 no hay
    un corte así de limpio, y ahí sigue mandando `como_celular` a pedido.
    """
    return tel.tipo == "fijo" and not tel.verificado and tel.e164[:4] == "5411" and tel.e164[4:5] in "23"


def para_whatsapp(lead, cc: str = "54") -> Telefono:
    """El mejor número al que escribirle a este lead, o SIN_TELEFONO.

    Nunca devuelve algo "aproximado": si no se puede normalizar con confianza,
    devuelve vacío y quien envía saltea el lead. Abrir el chat equivocado es
    peor que no escribir.
    """
    manual = de_enlace_whatsapp(getattr(lead, "whatsapp_verificado", None))
    if manual:
        return manual
    metricas = getattr(getattr(lead, "audit", None), "metrics", None)

    if metricas is not None:
        verificado = de_enlace_whatsapp(getattr(metricas, "whatsapp_web", None))
        if verificado:
            return verificado
        del_sitio = normalizar(getattr(metricas, "tel_web", None), cc)
        if del_sitio.tipo == "movil":
            return del_sitio
    else:
        del_sitio = SIN_TELEFONO

    de_maps = normalizar(getattr(lead, "telefono", None), cc)
    if de_maps.tipo in ("movil", "internacional"):
        return de_maps
    if _celular_sin_15(de_maps):
        return Telefono(como_celular(de_maps, cc).e164, "movil_probable")
    return de_maps or del_sitio
