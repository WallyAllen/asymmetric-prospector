# 013 · El auditor distingue la web de una desarrolladora que muestra disponibilidad de la que es solo una vidriera

> Estado: implementada por Claude el 03/11 · test en `tests/test_vidriera.py`
> El rubro `desarrolladoras` y `loteos` ya existe en `compose/lexicon.py` (02/11).

## Qué pasa hoy

El nicho nuevo (desarrolladoras, edificios en pozo, loteos en preventa) se
vende con un selector de unidades: fachada o plano clickeable, estado de cada
unidad (disponible / reservada / vendida) y una ficha con WhatsApp. El
prospecto es el que **ya tiene web** pero muestra los emprendimientos como
galería de renders + PDF + «consultar». El auditor no ve esa diferencia: una
vidriera prolija funciona, saca score bajo y queda igual que cualquier web sana.

```bash
py -m prospector audit --nicho "desarrolladora" --umbral 0 --sin-ia
# Metrics no dice si la web muestra disponibilidad o no
```

## Qué tiene que pasar

1. Nuevo `prospector/audit/vidriera.py`, sin dependencias, con
   `clasificar_vidriera(texto: str, recursos) -> str`. Compara sin tildes ni
   mayúsculas. En este orden:
   - **`con_selector`** si en `texto` aparecen **al menos dos** de los tres
     estados: `disponible`, `reservad`, `vendid`. Uno solo no alcanza:
     «unidades disponibles» sale en cualquier portada.
   - **`vidriera`** si hay material descargable (algún recurso cuya ruta
     termina en `.pdf`, o `brochure` en el texto) **y** una vía de consulta
     (`consult`, `mas info` o `más info` en el texto, o un recurso a `wa.me` /
     `whatsapp.com`).
   - **`sin_detectar`** en cualquier otro caso. No significa «no tiene
     selector»: desde afuera no se distingue de uno que no reconocemos.
2. `probe_js.AUDIT_JS` devuelve `texto`: `document.body.innerText`, con tope
   de 20000 caracteres.
3. `Metrics.vidriera: str | None = None`. `signals._consolidar` lo llena solo
   si el JS trajo `texto` (igual que `sistema_web` con `recursos`): JS viejo
   queda `None`, que es «no medido».
4. **El score no cambia.** No es una regla de `rules.py` ni suma puntos: una
   vidriera funciona, y el invariante 3 dice que el score mide solo si la web
   pierde clientes. La oportunidad del nicho va en este campo aparte.

## Criterio de aceptación

```
tests/test_vidriera.py
```

```bash
pytest tests/ -x -q
```

## Alcance

**Tocar:** `prospector/audit/vidriera.py` (nuevo), `prospector/audit/probe_js.py`,
`prospector/audit/signals.py`, `prospector/models.py`.

**No tocar:** `rules.py`, `compose/`, `templates/`. Los mensajes para este nicho
(«tus compradores no pueden ver qué unidades quedan libres») los redacta Claude
después, cuando este campo exista; dependen de `vidriera`, no de una falla.
Tampoco el default de `send`, la idempotencia ni el origen del score.

**Tamaño:** el mínimo que haga pasar el test. Dos tuplas de palabras y una
función, como `sistema.py`.

## Cómo verificar que no se rompió nada

```bash
pytest tests/ -q
py -m prospector status
```
