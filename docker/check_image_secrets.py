"""Fail if a built image contains environment files, database credentials or a JWT secret.

    python docker/check_image_secrets.py naxora-backend naxora-migrate

Run it after every image build (locally or in CI) and before any image is pushed.
It inspects each image without starting the app (entrypoint overridden, no network) and
reports only paths, variable names and finding types; secret values are never printed.
Exit status: 0 clean, 1 findings, 2 the image could not be inspected.

Checks:
  * ENVFILE    a `.env` / `.env.*` file anywhere in the filesystem (`.env.example` allowed)
  * DBURL      a database URL with credentials for a non-local host in app/config locations
  * NEON       any Neon hostname in app/config locations
  * GEMINIKEY  something shaped like a Google API key in app/config locations
  * JWTFILE    a file assigning a value to JWT_SECRET (other than `.env.example`)
  * ENV        a secret-bearing variable (JWT_SECRET, DATABASE_URL with credentials,
               GEMINI_API_KEY, ...) baked into the image config
  * HISTORY    a secret-bearing variable assigned in the image build history
"""
import json
import os
import shutil
import subprocess
import sys
from urllib.parse import urlsplit

# Where application code, config and copied files live. Library code under site-packages is
# skipped: its docstrings contain example URLs and it is installed by pip, not copied by us.
SCAN_PATHS = "/app /root /home /etc /tmp /var/tmp /usr/local/etc"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "db", "test-db"}
SECRET_ENV_VARS = {"JWT_SECRET", "GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY", "LANGCHAIN_API_KEY"}

SCAN_SCRIPT = f"""
find / -xdev \\( -name '.env' -o -name '.env.*' \\) ! -name '.env.example' \\
    ! -path '/proc/*' ! -path '/sys/*' 2>/dev/null | sed 's/^/ENVFILE\\t/'
grep -rIoHE "postgres(ql)?(\\+[a-z0-9]+)?://[^[:space:]\\"'<>]+" {SCAN_PATHS} 2>/dev/null | sed 's/^/URL\\t/'
grep -rIlE "neon\\.tech" {SCAN_PATHS} 2>/dev/null | sed 's/^/NEON\\t/'
grep -rIlE "AIza[0-9A-Za-z_-]{{30,}}" {SCAN_PATHS} 2>/dev/null | sed 's/^/GEMINIKEY\\t/'
grep -rIlE "^[[:space:]]*(export[[:space:]]+)?JWT_SECRET[[:space:]]*=[[:space:]]*[^[:space:]]" {SCAN_PATHS} 2>/dev/null \\
    | grep -v '\\.env\\.example$' | sed 's/^/JWTFILE\\t/'
echo SCAN_COMPLETE
"""


def docker_bin() -> str | None:
    return os.environ.get("DOCKER") or shutil.which("docker")


def _has_remote_credentials(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return True  # unparseable but credential-shaped: treat as a finding
    return bool(parts.password) and (parts.hostname or "") not in LOCAL_HOSTS


def _env_findings(name: str, value: str) -> list[str]:
    if name in SECRET_ENV_VARS and value:
        return [f"ENV\t{name} is baked into the image config"]
    if "neon.tech" in value or ("://" in value and _has_remote_credentials(value)):
        return [f"ENV\t{name} contains a remote credential or Neon host"]
    return []


def check_image(image: str, docker: str) -> tuple[list[str], str | None]:
    """Returns (findings, error). Findings never contain secret values."""
    inspect = subprocess.run([docker, "image", "inspect", image], capture_output=True, text=True)
    if inspect.returncode != 0:
        return [], f"cannot inspect image {image!r}"
    config = json.loads(inspect.stdout)[0].get("Config") or {}
    findings = []
    for entry in config.get("Env") or []:
        name, _, value = entry.partition("=")
        findings += _env_findings(name, value)

    history = subprocess.run(
        [docker, "history", "--no-trunc", "--format", "{{.CreatedBy}}", image], capture_output=True, text=True
    )
    for line in history.stdout.splitlines():
        for var in SECRET_ENV_VARS | {"DATABASE_URL"}:
            if f"{var}=" in line and f"{var}=$" not in line:
                findings.append(f"HISTORY\t{var} assigned in a build step")

    scan = subprocess.run(
        [docker, "run", "--rm", "--network", "none", "--entrypoint", "sh", image, "-c", SCAN_SCRIPT],
        capture_output=True, text=True,
    )
    if "SCAN_COMPLETE" not in scan.stdout:
        return findings, f"filesystem scan of {image!r} did not complete"
    for line in scan.stdout.splitlines():
        kind, _, rest = line.partition("\t")
        if kind == "URL":
            path, _, url = rest.partition(":")
            if _has_remote_credentials(url):
                findings.append(f"DBURL\t{path} contains a database URL with credentials for a non-local host")
        elif kind in {"ENVFILE", "NEON", "GEMINIKEY", "JWTFILE"}:
            findings.append(f"{kind}\t{rest}")
    return sorted(set(findings)), None


def main(images: list[str]) -> int:
    docker = docker_bin()
    if not docker:
        print("docker CLI not found (set DOCKER to its path)", file=sys.stderr)
        return 2
    status = 0
    for image in images:
        findings, error = check_image(image, docker)
        if error:
            print(f"[ERROR] {error}")
            status = max(status, 2)
            continue
        if findings:
            print(f"[FAIL] {image}: {len(findings)} finding(s)")
            for finding in findings:
                print(f"    {finding}")
            status = max(status, 1)
        else:
            print(f"[OK] {image}: no env files, credentials or JWT secrets found")
    return status


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(2)
    sys.exit(main(sys.argv[1:]))
