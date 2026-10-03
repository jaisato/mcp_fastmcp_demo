# ADR 0004: Render: Markdown canónico → HTML saneado → WeasyPrint (PDF) y pandoc (DOCX)

- Estado: aceptada
- Fecha: 2026-09-27

## Contexto

El conversor de la demo generaba PDF/DOCX línea a línea (sin tablas, listas ni formato) e instalaba LibreOffice sin usarlo. Los informes contienen texto no confiable (commits, títulos de PR).

## Decisión

Plantillas Jinja → Markdown (los datos pasan por `md_escape`) → HTML con python-markdown + nh3 → PDF con WeasyPrint (solo recursos `data:`) → DOCX con pandoc, que recibe un AST JSON sin imágenes ni contenido raw. Se elimina LibreOffice.

## Consecuencias

Buena fidelidad (tablas, listas, enlaces, paginación) y superficie de SSRF/XSS cerrada. La imagen sigue pesando por pandoc (~190 MB). `--sandbox` de pandoc no sirve con el paquete de Debian, que lee sus data files del disco.
