"""Lo que el despliegue de producción da por hecho y el CI nunca levanta: redes, origen del despliegue y copias."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
COMPOSE_PROD = yaml.safe_load((ROOT / "deploy/compose.prod.yaml").read_text())


def test_redes_de_produccion_aislan_los_datos_y_dan_salida_a_quien_la_necesita():
    services, networks = COMPOSE_PROD["services"], COMPOSE_PROD["networks"]
    assert networks["internal"] == {"internal": True}
    assert not networks["egress"] and not networks["web"]  # redes puente normales, con salida
    for name in ("postgres", "redis", "migrate"):
        assert services[name]["networks"] == ["internal"], name
    for name in ("worker", "scheduler", "backup"):
        assert services[name]["networks"] == ["internal", "egress"], name
        assert "ports" not in services[name], name
    assert services["caddy"]["networks"] == ["web"]
    assert [name for name, service in services.items() if "ports" in service] == ["caddy"]


def test_deploy_sh_construye_la_imagen_de_copias_antes_de_migrar():
    script = (ROOT / "deploy/scripts/deploy.sh").read_text()
    build = script.index('docker compose -f "$COMPOSE_FILE" build backup')
    assert build < script.index('docker compose -f "$COMPOSE_FILE" run --rm migrate')


def test_el_despliegue_encadenado_exige_un_push_del_propio_repositorio():
    workflow = yaml.safe_load((ROOT / ".github/workflows/deploy.yml").read_text())
    condition = " ".join(workflow["jobs"]["deploy"]["if"].split())
    assert "github.event.workflow_run.event == 'push'" in condition
    assert "github.event.workflow_run.head_repository.full_name == github.repository" in condition
    used = [p for p in (ROOT / ".github/workflows").glob("*.yml") if "pull_request_target" in p.read_text()]
    assert used == []
