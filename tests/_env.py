"""Captura el entorno original antes de que conftest lo sobrescriba para los tests unitarios.

Los tests de integración y e2e lo usan para hablar con los servicios reales.
"""

import os

ORIGINAL: dict[str, str] = dict(os.environ)
