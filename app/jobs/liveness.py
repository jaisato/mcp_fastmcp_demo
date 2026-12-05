"""Latido en fichero para el healthcheck de worker y scheduler, que no sirven HTTP.

El proceso apunta en la fecha de modificación de ``ALIVE_FILE`` hasta cuándo se da por vivo. El
healthcheck del contenedor (``deploy/compose.prod.yaml``) solo compara esa fecha con la hora actual:
no arranca Python ni necesita conocer el intervalo de cada proceso.
"""

from __future__ import annotations

import contextlib
import os
import time
from pathlib import Path

# Ruta fija: la consulta el healthcheck de compose. En producción /tmp es un tmpfs del contenedor.
ALIVE_FILE = Path("/tmp/repopulse-alive")  # noqa: S108


def beat(valid_for: float) -> None:
    """Da el proceso por vivo durante ``valid_for`` segundos más."""
    deadline = time.time() + valid_for
    # Si no se puede escribir, el latido caduca y el contenedor pasa a unhealthy; el proceso sigue.
    with contextlib.suppress(OSError):
        ALIVE_FILE.touch()
        os.utime(ALIVE_FILE, (deadline, deadline))
