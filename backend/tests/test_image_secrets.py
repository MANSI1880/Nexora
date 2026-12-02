"""Regression tests: no environment files, database credentials or JWT secrets in images.

Root cause being guarded against: `.env` in the root .dockerignore only matched at the
build-context root, so `COPY backend /app/backend` shipped backend/.env (Neon DATABASE_URL)
inside the backend and migrate images.
"""
import importlib.util
import subprocess
import uuid
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("check_image_secrets", REPO_ROOT / "docker" / "check_image_secrets.py")
checker = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(checker)

DOCKER = checker.docker_bin()
APP_IMAGES = ["naxora-backend", "naxora-migrate"]
# Bases for the negative control (any local image with sh/find/grep); tests never pull.
NEGATIVE_CONTROL_BASES = ["python:3.11-slim", "naxora-backend", "naxora-migrate"]


def docker_ok(*args) -> bool:
    return bool(DOCKER) and subprocess.run([DOCKER, *args], capture_output=True).returncode == 0


requires_docker = pytest.mark.skipif(not docker_ok("info"), reason="Docker daemon not available")


# --- .dockerignore rules (no Docker needed) ---------------------------------

def ignore_rules(path: Path) -> list[str]:
    return [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip() and not line.startswith("#")]


@pytest.mark.parametrize("ignore_file", [".dockerignore", "frontend/.dockerignore"])
def test_env_files_excluded_at_any_depth(ignore_file):
    rules = ignore_rules(REPO_ROOT / ignore_file)
    for pattern in ("**/.env", "**/.env.*"):
        assert pattern in rules, f"{ignore_file} must exclude {pattern}"
    # A root-only `.env` rule is exactly what let backend/.env through.
    assert ".env" not in rules and ".env.*" not in rules
    # The example file is re-included, after (so it overrides) the exclusions.
    assert rules.index("!**/.env.example") > rules.index("**/.env.*")


def test_backend_build_context_is_the_repo_root():
    """The root .dockerignore is the one Docker applies to backend/migrate builds."""
    import yaml
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    for service in ("backend", "migrate"):
        assert compose["services"][service]["build"]["context"] == "."
    assert not (REPO_ROOT / "backend" / "Dockerfile.dockerignore").exists()


# --- Built images -----------------------------------------------------------

@pytest.mark.docker
@requires_docker
@pytest.mark.parametrize("image", APP_IMAGES)
def test_built_image_contains_no_secrets(image):
    if not docker_ok("image", "inspect", image):
        pytest.skip(f"{image} has not been built (docker compose build backend migrate)")
    findings, error = checker.check_image(image, DOCKER)
    assert error is None, error
    assert findings == []


@pytest.mark.docker
@requires_docker
def test_checker_detects_contamination(tmp_path):
    """Negative control: an image with every kind of leak must fail, without printing values."""
    base = next((image for image in NEGATIVE_CONTROL_BASES if docker_ok("image", "inspect", image)), None)
    if base is None:
        pytest.skip(f"none of {NEGATIVE_CONTROL_BASES} available locally (tests never pull images)")
    fake_password = f"fake-pw-{uuid.uuid4().hex}"
    fake_jwt = f"fake-jwt-{uuid.uuid4().hex}"
    (tmp_path / "app.env").write_text(
        f"DATABASE_URL=postgresql+asyncpg://user:{fake_password}@ep-fake-1.us-east-2.aws.neon.tech/neondb\n",
        encoding="utf-8",
    )
    (tmp_path / "settings.py").write_text(
        f'URL = "postgresql://svc:{fake_password}@db.example.invalid:5432/prod"\nJWT_SECRET = "{fake_jwt}"\n',
        encoding="utf-8",
    )
    (tmp_path / "Dockerfile").write_text(
        f"FROM {base}\n"
        "COPY app.env /app/backend/.env\n"
        "COPY settings.py /app/backend/settings.py\n"
        f"ENV JWT_SECRET={fake_jwt}\n",
        encoding="utf-8",
    )
    tag = f"naxora-secret-check-negative:{uuid.uuid4().hex[:8]}"
    build = subprocess.run([DOCKER, "build", "-q", "-t", tag, str(tmp_path)], capture_output=True, text=True)
    assert build.returncode == 0, build.stderr
    try:
        findings, error = checker.check_image(tag, DOCKER)
        assert error is None, error
        kinds = {f.split("\t", 1)[0] for f in findings}
        assert {"ENVFILE", "DBURL", "NEON", "JWTFILE", "ENV", "HISTORY"} <= kinds, findings
        assert any("/app/backend/.env" in f for f in findings)
        report = "\n".join(findings)
        assert fake_password not in report and fake_jwt not in report
    finally:
        subprocess.run([DOCKER, "image", "rm", "-f", tag], capture_output=True)


def test_local_default_urls_are_not_findings():
    assert not checker._has_remote_credentials("postgresql+asyncpg://user:password@localhost:5432/nexora_db")
    assert not checker._has_remote_credentials("postgresql://nexora_test:x@127.0.0.1:5433/nexora_test")
    assert checker._has_remote_credentials("postgresql://u:p@ep-x.us-east-2.aws.neon.tech/db")
    assert checker._has_remote_credentials("postgresql://u:p@203.0.113.9:5432/db")
