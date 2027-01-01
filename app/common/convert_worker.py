"""Conversión documental en un proceso aparte (lo lanza ``document_converter.convert_document``).

No lo importa nadie: se ejecuta como ``python -m app.common.convert_worker ORIGEN DESTINO``, recibe el texto
por la entrada estándar y escribe el documento generado en la salida estándar. Quien lo lanza lo mata si agota
su plazo: python-markdown es cuadrático con algunas entradas (``[`` sin cerrar en la 3.11.3, muchos enlaces en
un mismo párrafo en la 3.11.4, corchetes anidados en la 3.11.5) y unos KB pueden pedir horas de CPU, que en
el proceso del servidor ocupaban un hilo sin forma de interrumpirlo.

Códigos de salida: 0 y el documento en stdout; ``RENDER_FAILED`` y el motivo en stderr si el render falló de
una forma que se puede contar al cliente (``RenderError``); cualquier otro si falló por otra cosa.
"""

from __future__ import annotations

import sys

RENDER_FAILED = 3  # el mismo valor que _RENDER_FAILED en document_converter.py


def main(source_format: str, output_format: str) -> int:
    from app.common.document_converter import _title_of, normalize_to_markdown
    from app.rendering.render import RenderError, render_document

    raw = sys.stdin.buffer.read().decode("utf-8", "surrogatepass")
    markdown_text = normalize_to_markdown(raw, source_format)
    try:
        artifact = render_document(markdown_text or " ", _title_of(markdown_text), [output_format])  # type: ignore[list-item]
    except RenderError as exc:
        sys.stderr.write(str(exc))
        return RENDER_FAILED
    sys.stdout.buffer.write(artifact[output_format].content)  # type: ignore[index]
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2]))
