Las instrucciones de este workspace están en @AGENTS.md — un solo archivo,
compartido con Codex y con cualquier otro agente, para que no puedan divergir.

<!-- Divergieron una vez: AGENTS.md quedó con la organización vieja y mandaba
     el trabajo de clientes a Landing/, que es un repo público. Si hace falta
     agregar algo que valga solo para Claude, va acá abajo; todo lo demás va en
     AGENTS.md. -->

## Resumen rápido de arquitectura (fuente canónica: `@AGENTS.md` y `ESTRUCTURA.md`)

- **Repositorios separados:** `Landing/` (público, vitrina), `Prospector/` (público, código; `Prospector/data/` privado), `agencia/` (privado: web pública + `/panel` con Cloudflare Access, `borrador_pendiente_fase_0`), `felipeborrazas/` (propio, Astro), `clientes/<cliente>/` (privado por cliente) y `Obsidian Vault/` (privado, excluido de Git).
- **2 productos core:** `inmobiliarias` y `desarrolladoras`.
- **Ciclo de traspaso comercial:** captación -> boceto privado en `clientes/` (`noindex`) -> validación de alcance/plazo/precio -> aceptación + seña -> traspaso a entrega -> Cloudflare Pages del cliente.
- **Privacidad y commits:** no publicar leads, datos de clientes, `/panel`, documentos internos ni marcas sin permiso (`felipeborrazas/`); sin `Co-Authored-By` en ningún commit o PR.
