# Estructura del workspace

> Reorganizado el 18/09/2026 y actualizado el 06/12/2026. Este archivo es la referencia:
> si algo no encaja con lo que dice acá, lo que está mal es la carpeta, no el documento.

## El mapa

```
.LandingPage/
├── Landing/        repo Landing-Page-Mockup    · PÚBLICO  · la vitrina: moldes de nicho
├── Prospector/     repo asymmetric-prospector  · PÚBLICO  · la herramienta, código abierto
├── agencia/        repo PRIVADO                · sitio público de la agencia + /panel interno
├── felipeborrazas/ repo propio                 · sitio personal de Felipe Borrazas (Astro)
├── clientes/       un repo PRIVADO por cliente · el trabajo hecho para alguien concreto
│   ├── monte-propiedades/
│   ├── libra-propiedades/
│   └── portillo-kus/
└── Obsidian Vault/ bóveda privada              · contexto, decisiones, aprendizajes
```

El repositorio de la raíz trackea **solo `Prospector/`** (y la documentación/configuración común de la raíz). `Landing/`, `clientes/`, `agencia/`, `felipeborrazas/` y `Obsidian Vault/` están en su `.gitignore`: cada uno maneja su propio historial.

## La regla, en una línea

**Si la página es para alguien concreto —o pertenece a la operación interna de la agencia—, no vive en la vitrina.**

| | Qué hay | Quién lo ve |
|---|---|---|
| `Landing/` | Moldes de nicho reutilizables (con foco actual en los 2 productos core: `inmobiliarias` y `desarrolladoras`, más nichos históricos) | Cualquiera. Es el catálogo público |
| `agencia/` | Web pública de la agencia + `/panel` operativo interno protegido con Cloudflare Access (`borrador_pendiente_fase_0` hasta cerrar marca y tarifas) | Repo privado. La web pública se publica en el dominio de la agencia; `/panel` solo para el equipo autorizado |
| `felipeborrazas/` | Sitio web personal de Felipe (`felipeborrazas.com`, Astro + React + Tailwind 4). Las propuestas sin permiso no muestran marca | Repo propio; verificación automática de privacidad en `dist/` |
| `clientes/<cliente>/` | Su sitio, con su nombre, sus teléfonos, sus propiedades o lotes | Vos y el cliente (repo privado) |
| `Prospector/` | El código del sistema de prospección | Cualquiera. Los **datos** (`Prospector/data/`) no salen |
| `Obsidian Vault/` | Notas de negocio, clientes, decisiones y archivo histórico (`Adjuntos/`) | Privado. Excluido del repo raíz |

Un boceto entra en `clientes/` **desde el primer día**, antes de que el
prospecto conteste siquiera. No hace falta esperar a la seña: `git init` es
gratis, y lo que cuesta caro es lo otro — que el nombre, el teléfono y la
dirección de alguien que todavía no es cliente queden publicados en un repo que
existe para ser mirado.

### Por qué la vitrina es pública y el trabajo no

`Landing/` es pública porque **ese es el punto**: un prospecto que ve seis
nichos resueltos compra distinto que uno que ve un archivo suelto. `Prospector/`
es público porque el código es más útil mirado que escondido, y porque lo que
separa una prospección de un spam no es el script, es el criterio.

Lo que no es tuyo para publicar es la información de terceros ni la operación
interna: los negocios de `Prospector/data/`, que nunca pidieron aparecer; los
clientes de `clientes/`, que te dieron sus datos para hacerles una web, no para
tenerlos en un repositorio abierto; la operación interna, agenda, márgenes y
`/panel` de `agencia/` (protegido con Cloudflare Access); y las marcas de
propuestas sin permiso en `felipeborrazas/` (controladas por
`scripts/verificar-privacidad.mjs`).

## Los 2 productos core y el ciclo de traspaso comercial

Aunque `Landing/` conserva moldes de múltiples rubros, el foco comercial actual
de la agencia se concentra en **dos productos core**:

1. **`inmobiliarias`** (`Landing/nichos/inmobiliarias/`): inmobiliarias con
   cartera activa — muestra propiedades, capta tasaciones y recibe consultas con
   la ficha identificada (incluye molde Astro y `kit-studio/`).
2. **`desarrolladoras`** (`Landing/nichos/desarrolladoras/`): desarrolladoras y
   comercializadoras de emprendimientos/loteos — web de proyecto con selector por
   unidad o lote, disponibilidad, avance de obra y consulta identificada.

### Ciclo de traspaso comercial

1. **Captación y registro:** la oportunidad entra por `Prospector/`, web pública
   de `agencia/` o pauta, y se registra una sola vez con origen, responsable y
   próxima acción (ver `agencia/` `/panel`).
2. **Demo / boceto:** si se arma boceto para un prospecto concreto, va desde el
   primer día a `clientes/<cliente>/` (repo privado, Vercel descartable con
   `noindex`), nunca a `Landing/`.
3. **Validación y cierre:** quien lleva la venta valida alcance, plazo y precio
   con quien entrega antes de presentar la propuesta. El hito de cierre es
   **alcance aceptado + seña acreditada**.
4. **Traspaso a entrega:** el traspaso deja por escrito lo prometido, los
   materiales recibidos, el responsable de entrega, los próximos pasos y la
   presentación al cliente.
5. **Producción y publicación:** desarrollo, pruebas y despliegue final en
   Cloudflare Pages en cuenta a nombre del cliente y con su dominio. Las
   ampliaciones fuera del alcance inicial se cotizan por separado.

### Qué decide entonces la seña

No dónde vive el archivo: **el hosting**.

| | Antes de la seña | Después |
|---|---|---|
| Dónde | Vercel, plan gratis | Cloudflare Pages, plan gratis |
| URL | `<algo>.vercel.app`, descartable | El dominio del cliente |
| Indexación | `noindex` siempre | Indexable |
| Cuenta | Tuya | A nombre del cliente, administrada por vos |

Vercel Hobby **no permite uso comercial**: sirve para mostrar un boceto, no para
producción. Para servir un dominio sin `www` en Pages, los nameservers tienen
que estar en Cloudflare.

## Armar un boceto nuevo

```bash
# 1. Copiar el molde del nicho
mkdir clientes/<cliente>
cp Landing/nichos/<rubro>/mockup/<molde>.html clientes/<cliente>/index.html

# 2. Personalizar: se toca SOLO el bloque CONFIG del archivo.
#    Si te encontrás editando el marcado, falta un campo en CONFIG:
#    agregalo al molde, no lo hardcodees en la copia.

# 3. Repositorio propio
cd clientes/<cliente>
git init -b main && git add -A && git commit -m "Boceto de <Cliente>"

# 4. Remoto PRIVADO
gh repo create <cliente> --private --source=. --push
```

La portada se llama **`index.html`**, siempre: así la URL termina en `/` y no en
un nombre de archivo.

## Cuándo aparece un cliente en la galería

Cuando su sitio **ya está publicado** y el cliente aceptó que se muestre. La
card apunta a su URL real, nunca a un archivo del repositorio. Un boceto en
curso no se linkea.

Los contadores de la galería (`Landing/index.html`) se calculan solos contando
las cards: no hay números que actualizar a mano.

## Convenciones que no cambian

- El nombre de la carpeta de nicho es **solo el rubro** (`inmobiliarias`,
  `abogados`), sin ciudad. La ciudad va en la copy.
- Un molde de nicho es **un solo archivo HTML** autocontenido, salvo las
  excepciones Astro documentadas en `Landing/README.md`. Un proyecto con build
  propio (Astro, Next.js, un generador en Python) nunca va a la vitrina.
- Las imágenes van como archivos en una carpeta al lado, **nunca embebidas en
  base64**. Un HTML de 60 KB con doce JPG sueltos carga mejor y versiona mejor
  que un HTML de 3 MB.
- Fin de línea LF en todos los repos, fijado por `.gitattributes`.
- En `Prospector/`, el hook de pre-commit corta cualquier commit que se lleve
  datos de leads o un `.env`. Se activa una vez por clon:
  `git config core.hooksPath Prospector/scripts/hooks`.


## Bóveda de conocimiento

Desde el 01/10/2026, la bóveda principal del proyecto vive en
`F:\.Proyectos\.LandingPage\Obsidian Vault`, junto a `Landing/`,
`Prospector/` y `clientes/`. Abrir esa carpeta como bóveda de Obsidian.

El índice es [Inicio](<Obsidian Vault/Inicio.md>). Organiza el mapa del proyecto,
modelo de negocio, clientes, nichos, decisiones, aprendizajes, procesos,
diario y plantillas. El repo conserva lo que se ejecuta; la bóveda conserva
lo que se sabe y el contexto para continuar.

La bóveda contiene información interna y está excluida del repositorio
público de la raíz. `obsidian-staging/` se conservó como origen de recuperación;
no es la bóveda principal. Los antecedentes originales y las notas
reconstruidas se distinguen en el registro de recuperación de la bóveda.
