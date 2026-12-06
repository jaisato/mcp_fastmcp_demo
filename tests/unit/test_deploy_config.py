"""Lo que el despliegue de producción da por hecho y el CI nunca levanta: redes, origen del despliegue y copias."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
COMPOSE_PROD = yaml.safe_load((ROOT / "deploy/compose.prod.yaml").read_text())
DEPLOY_YML = yaml.safe_load((ROOT / ".github/workflows/deploy.yml").read_text())
REPO = "jaisato/mcp_fastmcp_demo"


def _stub(tmp_path: Path, name: str) -> Path:
    """Pone en el PATH un `name` falso que apunta sus argumentos (y el IMAGE que recibe) y obedece a STUB_*."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    log = tmp_path / f"{name}.log"
    script = bin_dir / name
    script.write_text(
        f'#!/bin/sh\necho "${{IMAGE:-}}|$*" >> "{log}"\nprintf "%s" "${{STUB_OUT:-}}"\nexit "${{STUB_RC:-0}}"\n'
    )
    script.chmod(0o755)
    return log


def _run(
    command: list[str], tmp_path: Path, cwd: Path | None = None, **env: str
) -> subprocess.CompletedProcess[str]:
    full_env = {"PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}", "HOME": str(tmp_path), **env}
    return subprocess.run(
        command, cwd=cwd or tmp_path, env=full_env, capture_output=True, text=True, check=False
    )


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
    jobs = DEPLOY_YML["jobs"]
    condition = " ".join(jobs["gate"]["if"].split())
    assert "github.event.workflow_run.event == 'push'" in condition
    assert "github.event.workflow_run.head_repository.full_name == github.repository" in condition
    # `deploy`, el único job con secretos, solo corre si `gate` le deja una imagen: nada de always() y compañía.
    assert jobs["deploy"]["needs"] == "gate"
    assert jobs["deploy"]["if"] == "needs.gate.outputs.image != ''"
    assert "environment" not in jobs["gate"] and "secrets." not in str(jobs["gate"])
    used = [p for p in (ROOT / ".github/workflows").glob("*.yml") if "pull_request_target" in p.read_text()]
    assert used == []


def _gate(tmp_path: Path, **env: str) -> tuple[subprocess.CompletedProcess[str], str, Path]:
    """Ejecuta el paso de `gate` como lo hace Actions, con un `gh` falso; devuelve también su salida de job."""
    (step,) = DEPLOY_YML["jobs"]["gate"]["steps"]
    gh_log = _stub(tmp_path, "gh")
    script = tmp_path / "step.sh"
    script.write_text(step["run"])
    output, summary = tmp_path / "output", tmp_path / "summary"
    output.write_text("")
    values = {
        "GITHUB_OUTPUT": str(output),
        "GITHUB_STEP_SUMMARY": str(summary),
        "REPOSITORY": REPO,
        "RUN_ID": "4242",
        "HEAD_SHA": "0123456789abcdef0123456789abcdef01234567",
        "IMAGE_INPUT": "",
        **env,
    }
    result = _run(["bash", "--noprofile", "--norc", "-eo", "pipefail", str(script)], tmp_path, **values)
    return result, output.read_text(), gh_log


def test_gate_despliega_la_imagen_que_release_publico_en_esa_ejecucion(tmp_path):
    result, output, gh_log = _gate(tmp_path, EVENT_NAME="workflow_run", STUB_OUT="success\n")
    assert result.returncode == 0, result.stderr
    assert output == f"image=ghcr.io/{REPO}:sha-0123456\n"
    assert f"repos/{REPO}/actions/runs/4242/jobs" in gh_log.read_text()


@pytest.mark.parametrize("conclusion", ["skipped\n", "failure\n", ""], ids=["omitido", "fallido", "sin-job"])
def test_gate_no_deja_imagen_si_release_no_publico_ninguna(tmp_path, conclusion):
    # Un push normal a main: Release acaba en verde y su job de imagen se omite. Antes se intentaba
    # desplegar una etiqueta sha-… que no existe.
    result, output, _ = _gate(tmp_path, EVENT_NAME="workflow_run", STUB_OUT=conclusion)
    assert result.returncode == 0, result.stderr
    assert output == ""
    assert "nada que desplegar" in (tmp_path / "summary").read_text()


def test_gate_falla_si_no_puede_preguntar_por_la_ejecucion(tmp_path):
    result, output, _ = _gate(tmp_path, EVENT_NAME="workflow_run", STUB_OUT="", STUB_RC="1")
    assert result.returncode != 0 and output == ""


def test_gate_respeta_el_despliegue_a_mano(tmp_path):
    image = f"ghcr.io/{REPO}@sha256:{'a' * 64}"
    result, output, gh_log = _gate(tmp_path, EVENT_NAME="workflow_dispatch", IMAGE_INPUT=image)
    assert result.returncode == 0, result.stderr
    assert output == f"image={image}\n"
    assert not gh_log.exists()  # a mano no se consulta ningún Release
    result, output, _ = _gate(tmp_path, EVENT_NAME="workflow_dispatch", IMAGE_INPUT="ghcr.io/x:1; curl evil")
    assert result.returncode == 1 and output == ""


def test_gate_pregunta_por_el_job_de_imagen_con_el_nombre_que_tiene_en_release():
    release = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())
    (step,) = DEPLOY_YML["jobs"]["gate"]["steps"]
    assert f'select(.name == "{release["jobs"]["image"]["name"]}")' in step["run"]


def _server(tmp_path: Path, env_file: str) -> Path:
    """Un /opt/repopulse de mentira: los scripts del repo (con su WORKDIR apuntando aquí) y un `docker` falso."""
    server = tmp_path / "srv"
    server.mkdir()
    for name in ("deploy.sh", "compose.sh"):
        text = (
            (ROOT / "deploy/scripts" / name)
            .read_text()
            .replace('WORKDIR="/opt/repopulse"', f'WORKDIR="{server}"')
        )
        (server / name).write_text(text)
    (server / ".env").write_text(env_file)
    (server / ".env").chmod(0o600)
    return server


def test_compose_sh_usa_siempre_la_imagen_desplegada(tmp_path):
    docker_log = _stub(tmp_path, "docker")
    server = _server(tmp_path, "SECRET_KEY=x\n")
    sin_desplegar = _run(["bash", str(server / "compose.sh"), "ps"], tmp_path)
    assert (
        sin_desplegar.returncode == 1
        and ".deployed_image" in sin_desplegar.stderr
        and not docker_log.exists()
    )
    (server / ".deployed_image").write_text("ghcr.io/x/y:desplegada\n")
    # Ni un IMAGE que quedara exportado en la sesión cambia la imagen sobre la que actúa la orden.
    result = _run(
        ["bash", str(server / "compose.sh"), "up", "-d", "--wait"], tmp_path, IMAGE="ghcr.io/x/y:otra"
    )
    assert result.returncode == 0, result.stderr
    assert docker_log.read_text() == "ghcr.io/x/y:desplegada|compose -f compose.prod.yaml up -d --wait\n"


def test_deploy_sh_rechaza_un_env_con_image(tmp_path):
    # Con IMAGE en .env, un `docker compose` a mano cambiaba la aplicación a esa imagen sin avisar.
    docker_log = _stub(tmp_path, "docker")
    server = _server(tmp_path, "SECRET_KEY=x\nIMAGE=ghcr.io/x/y:vieja\n")
    result = _run(["bash", str(server / "deploy.sh"), "ghcr.io/x/y:nueva"], tmp_path, cwd=server)
    assert result.returncode == 1 and ".env no debe definir IMAGE" in result.stdout
    assert not docker_log.exists() and not (server / ".deployed_image").exists()
    assert "\nIMAGE=" not in "\n" + (ROOT / "deploy/.env.prod.example").read_text()


def test_deploy_sh_apunta_la_imagen_que_luego_usa_compose_sh(tmp_path):
    docker_log = _stub(tmp_path, "docker")
    server = _server(tmp_path, "SECRET_KEY=x\n")
    result = _run(["bash", str(server / "deploy.sh"), "ghcr.io/x/y:nueva"], tmp_path, cwd=server)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (server / ".deployed_image").read_text() == "ghcr.io/x/y:nueva\n"
    _run(["bash", str(server / "compose.sh"), "ps"], tmp_path)
    assert docker_log.read_text().splitlines()[-1] == "ghcr.io/x/y:nueva|compose -f compose.prod.yaml ps"
