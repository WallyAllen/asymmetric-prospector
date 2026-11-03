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
   - **`con_selector`** si los estados (`disponib`, `reservad`, `vendid`)
     aparecen **5 veces o más** en total, después de sacar «derechos
     reservados». Una tabla de unidades los repite; el marketing los dice una
     o dos veces («77 lotes · 20% vendido»).
   - **`vidriera`** si el texto habla de lotes, unidades, departamentos,
     emprendimientos o ambientes.
   - **`sin_detectar`** en cualquier otro caso. No significa «no tiene
     selector»: desde afuera no se distingue de uno que no reconocemos.
5. **La ficha del emprendimiento.** Para los rubros `desarrolladoras` y
   `loteos`, si la portada no dio `con_selector`, el probe abre la primera ruta
   propia con un segmento `desarrollo*`, `emprendimiento*`, `proyecto*` o
   `loteo*` seguido de otro segmento, y reclasifica con las dos páginas
   juntas. Guarda la ficha en `Metrics.pagina_emprendimiento`.

### Calibración (03/11, muestra de 13 webs de La Plata y Escobar)

La primera versión pedía dos estados distintos y, para `vidriera`, un PDF más
una vía de consulta. Dio 1 `con_selector` falso (el pie «derechos reservados»
más «vendido en un 90%») y 0 `vidriera`. Ninguna de las webs tenía PDF, y el
requisito de «consultá» o WhatsApp dejaba afuera a las que solo decían
«Contacto». Con las reglas de arriba, las 10 webs medibles dan `vidriera`.
Se revisaron a mano 5 (las de las dos fallas) y las 5 son prospectas. Las 3 restantes son 2
dominios caídos y 1 detrás de un «no soy un robot». **`con_selector` no tiene
todavía un caso real que lo confirme**: está cubierto solo por el test.
2. `probe_js.AUDIT_JS` devuelve `texto`: `document.body.innerText`, con tope
   de 20000 caracteres.
3. `Metrics.vidriera: str | None = None`. `signals._consolidar` lo llena solo
   si el JS trajo `texto` (igual que `sistema_web` con `recursos`): JS viejo
   queda `None`, que es «no medido».
4. **El score no cambia.** No es una regla de `rules.py` ni suma puntos: una
   vidriera funciona, y el invariante 3 dice que el score mide solo si la web
   pierde clientes. La oportunidad del nicho va en este campo aparte.

### Parte 2: mensajes (03/11)

`compose/emprendimiento.py` decide a quién se le escribe (sin web, o
`vidriera`) y arma el gancho; los textos están en `lexicon.py`, sección
«Spec 013». Estos leads no pasan por `regla_toque1` ni por el umbral de score.
`con_selector` se descarta con motivo. Contrato: `tests/test_emprendimiento_mensajes.py`.

## Criterio de aceptación

```
tests/test_vidriera.py
```

```bash
pytest tests/ -x -q
```

## Alcance

**Tocar:** `prospector/audit/vidriera.py` (nuevo), `prospector/audit/probe_js.py`,
`prospector/audit/signals.py`, `prospector/audit/runner.py`, `prospector/models.py`.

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
