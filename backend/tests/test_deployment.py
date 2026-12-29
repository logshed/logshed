"""
Tests for packaging, deployment, container privilege dropping, Unraid template, and GitHub Actions workflow.
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import pathlib
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
import pytest
import pytest_asyncio
import yaml
import httpx
from httpx import ASGITransport, AsyncClient

from app.core.migrations import run_migrations
from app.main import _api_docs_enabled, create_app

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent.parent


def _built_frontend_app(static_dir: Path, monkeypatch):
    """An app serving a small synthetic frontend build, so these tests run without `npm run build`."""
    import app.main as main_mod

    (static_dir / "assets").mkdir(parents=True)
    (static_dir / "assets" / "index-abc123.js").write_text("export{};\n")
    (static_dir / "index.html").write_text(
        '<!doctype html><html><head><script type="module" src="/assets/index-abc123.js"></script>'
        "</head><body><div id=\"root\"></div></body></html>"
    )
    (static_dir / "docs-assets").mkdir()
    (static_dir / "docs-assets" / "swagger-ui-bundle.js").write_text("window.SwaggerUIBundle = function () {};\n")
    (static_dir / "docs-assets" / "swagger-ui.css").write_text(".swagger-ui { color: inherit; }\n")
    monkeypatch.setattr(main_mod, "STATIC_DIR", static_dir)
    return main_mod.create_app.uncached()
DOCKERFILE_PATH = REPO_ROOT / "Dockerfile"
ENTRYPOINT_PATH = REPO_ROOT / "entrypoint.sh"
UNRAID_TEMPLATE_PATH = REPO_ROOT / "unraid-template.xml"
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "build-publish.yml"
SCOUT_SCRIPT_PATH = REPO_ROOT / ".github" / "scripts" / "scout-image.sh"
SCAN_SCRIPT_PATH = REPO_ROOT / ".github" / "scripts" / "scan-image.sh"


def is_docker_daemon_running() -> bool:
    try:
        res = subprocess.run(
            ["docker", "info"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        return res.returncode == 0
    except Exception:
        return False


# ===================================================================
# 1. Runtime Sanity & Skeleton
# ===================================================================

class TestRuntimeSanity:

    def test_python_version(self):
        assert sys.version_info >= (3, 14), f"Expected Python >= 3.14, got {sys.version_info}"

    def test_directory_skeleton(self):
        backend_dir = REPO_ROOT / "backend"
        app_dir = backend_dir / "app"

        expected_directories = [
            app_dir / "api",
            app_dir / "core",
            app_dir / "collectors",
            app_dir / "services",
            backend_dir / "tests",
        ]

        expected_files = [
            app_dir / "main.py",
            app_dir / "models.py",
        ]

        for d in expected_directories:
            assert d.is_dir(), f"Expected directory {d} to exist"

        for f in expected_files:
            assert f.is_file(), f"Expected file {f} to exist"


# ===================================================================
# 2. SPA Static File Serving
# ===================================================================

class TestSpaStaticServing:

    @pytest_asyncio.fixture
    async def client(self, tmp_path: Path, monkeypatch):
        db_file = tmp_path / "logs.db"
        monkeypatch.setenv("DATA_DIR", str(tmp_path))
        monkeypatch.setenv("DB_PATH", str(db_file))
        run_migrations(db_file)

        app = _built_frontend_app(tmp_path / "static", monkeypatch)
        transport = ASGITransport(app=app)
        async with AsyncClient(
            transport=transport,
            base_url="http://test",
            headers={"X-Requested-With": "XMLHttpRequest"},
        ) as ac:
            yield ac

    @pytest.mark.asyncio
    async def test_spa_serves_index_html_for_frontend_routes(self, client: AsyncClient):
        res = await client.get("/stream")
        assert res.status_code == 200
        assert "text/html" in res.headers["content-type"]
        assert "<!doctype html>" in res.text or "<html" in res.text

    @pytest.mark.asyncio
    async def test_api_404_does_not_serve_spa_html(self, client: AsyncClient):
        res = await client.get("/api/nonexistent_route")
        assert res.status_code == 404
        assert res.headers["content-type"].startswith("application/json")

    @pytest.mark.asyncio
    async def test_spa_path_traversal_rejected(self, client: AsyncClient):
        res = await client.get("/..%2f..%2frequirements.txt")
        assert res.status_code == 404

    @pytest.mark.asyncio
    async def test_security_headers_present(self, client: AsyncClient):
        res = await client.get("/stream")
        assert res.headers.get("X-Frame-Options") == "DENY"
        assert res.headers.get("X-Content-Type-Options") == "nosniff"
        assert res.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"


# ===================================================================
# 3. Unraid Community Applications Template
# ===================================================================

class TestUnraidTemplate:

    def test_unraid_template_valid_xml(self):
        assert UNRAID_TEMPLATE_PATH.exists(), "unraid-template.xml must exist"
        tree = ET.parse(UNRAID_TEMPLATE_PATH)
        root = tree.getroot()
        assert root.tag == "Container"
        assert root.attrib.get("version") == "2"

    def test_unraid_container_identity_and_network(self):
        tree = ET.parse(UNRAID_TEMPLATE_PATH)
        root = tree.getroot()

        name = root.find("Name")
        assert name is not None and name.text == "LogShed"

        network = root.find("Network")
        assert network is not None and network.text == "bridge"

        webui = root.find("WebUI")
        assert webui is not None and "8080" in webui.text

    def test_community_applications_listing_fields(self):
        """What Community Applications asks of a listing: the template's own URL, categories and requirements."""
        root = ET.parse(UNRAID_TEMPLATE_PATH).getroot()

        assert root.findtext("TemplateURL") == (
            "https://raw.githubusercontent.com/logshed/logshed/main/unraid-template.xml"
        )
        # Space-separated Category:Subcategory names, none of them empty
        categories = root.findtext("Category").split()
        assert categories and all(re.fullmatch(r"[A-Za-z]+:[A-Za-z]+", c) for c in categories)
        assert "/mnt/user" in root.findtext("Requires")

    def test_community_applications_profile(self):
        """CA refuses to finish a submission without ca_profile.xml at the root and a non-empty Profile."""
        root = ET.parse(REPO_ROOT / "ca_profile.xml").getroot()

        assert root.tag == "CommunityApplications"
        assert (root.findtext("Profile") or "").strip()
        assert root.findtext("Icon") == ET.parse(UNRAID_TEMPLATE_PATH).getroot().findtext("Icon")
        assert root.findtext("WebPage") == "https://logshed.dev"

    def test_unraid_port_mappings(self):
        tree = ET.parse(UNRAID_TEMPLATE_PATH)
        root = tree.getroot()

        configs = root.findall("Config")
        ports = [c for c in configs if c.attrib.get("Type") == "Port"]

        port_8080 = next((p for p in ports if p.attrib.get("Target") == "8080"), None)
        assert port_8080 is not None
        assert port_8080.attrib.get("Mode") == "tcp"

        port_1514_udp = next((p for p in ports if p.attrib.get("Target") == "1514" and p.attrib.get("Mode") == "udp"), None)
        assert port_1514_udp is not None

        port_1514_tcp = next((p for p in ports if p.attrib.get("Target") == "1514" and p.attrib.get("Mode") == "tcp"), None)
        assert port_1514_tcp is not None

    def test_unraid_path_mappings(self):
        tree = ET.parse(UNRAID_TEMPLATE_PATH)
        root = tree.getroot()

        configs = root.findall("Config")
        paths = [c for c in configs if c.attrib.get("Type") == "Path"]

        data_path = next((p for p in paths if p.attrib.get("Target") == "/data"), None)
        assert data_path is not None
        assert data_path.attrib.get("Default") == "/mnt/cache/appdata/logshed"
        assert data_path.attrib.get("Mode") == "rw"

        sock_path = next((p for p in paths if p.attrib.get("Target") == "/var/run/docker.sock"), None)
        assert sock_path is not None
        assert sock_path.attrib.get("Default") == "/var/run/docker.sock"
        assert sock_path.attrib.get("Mode") == "ro"

    def test_unraid_variables_and_no_docker_host(self):
        tree = ET.parse(UNRAID_TEMPLATE_PATH)
        root = tree.getroot()

        configs = root.findall("Config")
        variables = [c for c in configs if c.attrib.get("Type") == "Variable"]
        var_targets = {v.attrib.get("Target"): v.attrib.get("Default") for v in variables}

        assert "PUID" in var_targets and var_targets["PUID"] == "99"
        assert "PGID" in var_targets and var_targets["PGID"] == "100"
        assert "TZ" in var_targets and var_targets["TZ"] == "UTC"
        assert "DOCKER_HOST" not in var_targets


# ===================================================================
# 4. Dockerfile & Entrypoint Static Checks
# ===================================================================

class TestDockerfileStatic:

    def test_dockerfile_exists_and_multistage(self):
        assert DOCKERFILE_PATH.exists(), "Dockerfile must exist"
        content = DOCKERFILE_PATH.read_text()
        assert "node:24-alpine" in content and "frontend-builder" in content
        assert "RUN npm ci" in content
        assert "npm run build" in content
        assert "FROM python:3.14-slim AS runtime" in content
        assert "tini" in content

    def test_dockerfile_ports_volumes_and_entrypoint(self):
        content = DOCKERFILE_PATH.read_text()
        assert "EXPOSE 8080/tcp 1514/tcp 1514/udp" in content or ("8080" in content and "1514" in content)
        assert 'VOLUME ["/data"]' in content or "VOLUME /data" in content
        assert "HEALTHCHECK" in content
        assert "/api/health" in content
        assert 'ENTRYPOINT ["/entrypoint.sh"]' in content

    def test_dockerfile_points_sqlite_temporary_files_at_the_data_volume(self):
        """Commands run with docker exec skip the entrypoint, so the image itself sets the folder."""
        content = DOCKERFILE_PATH.read_text()
        assert "SQLITE_TMPDIR=/data/.tmp" in content

    def test_image_has_no_curl_gosu_or_pip(self):
        code = [line for line in DOCKERFILE_PATH.read_text().splitlines() if not line.lstrip().startswith("#")]
        assert not any("curl" in line or "gosu" in line for line in code)
        assert any("pip uninstall -y" in line for line in code)

    def test_image_has_no_perl_and_runs_nothing_that_needs_it(self):
        """Debian's adduser commands are Perl scripts, so the image and its entrypoint use useradd and usermod."""
        code = [
            line for path in (DOCKERFILE_PATH, REPO_ROOT / "entrypoint.sh")
            for line in path.read_text().splitlines() if not line.lstrip().startswith("#")
        ]
        removal = next(i for i, line in enumerate(code) if "dpkg --purge --force-remove-essential perl-base" in line)
        assert not any(re.search(r"\bapt(-get)? |\bdpkg (-i|--install)\b", line) for line in code[removal:])
        perl_scripts = r"\b(adduser|addgroup|deluser|delgroup|debconf|dpkg-reconfigure|update-rc\.d|pam-auth-update|c_rehash)\b"
        assert not any(re.search(perl_scripts, line) for line in code)


class TestDockerfileHealthcheck:
    """Runs the image's own health check command against a small local server."""

    @staticmethod
    def run_healthcheck(port: int, **env: str) -> subprocess.CompletedProcess:
        command = re.search(r"^HEALTHCHECK .*\\\n\s*CMD (.+)$", DOCKERFILE_PATH.read_text(), re.MULTILINE).group(1)
        path = f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}"
        return subprocess.run(
            ["sh", "-c", command],
            env={"PATH": path, "PORT": str(port), **env},
            capture_output=True,
            text=True,
            timeout=30,
        )

    @pytest.fixture
    def health_server(self):
        class Handler(BaseHTTPRequestHandler):
            status = 200
            paths: list[str] = []

            def do_GET(self):
                self.paths.append(self.path)
                self.send_response(self.status)
                self.end_headers()
                self.wfile.write(b'{"status":"test"}')

            def log_message(self, *args):
                pass

        Handler.paths = []
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
            thread.start()
            yield server.server_address[1], Handler
            server.shutdown()
            thread.join()

    @pytest.mark.parametrize("status,healthy", [(200, True), (401, False), (503, False)])
    def test_the_status_decides(self, health_server, status: int, healthy: bool):
        port, handler = health_server
        handler.status = status
        res = self.run_healthcheck(port)
        assert (res.returncode == 0) is healthy, res.stderr
        assert res.returncode in (0, 1)
        assert handler.paths == ["/api/health"]
        assert '{"status":"test"}' in res.stdout

    def test_proxy_variables_are_ignored(self, health_server):
        port, handler = health_server
        proxy = "http://127.0.0.1:9"
        res = self.run_healthcheck(port, HTTP_PROXY=proxy, http_proxy=proxy, ALL_PROXY=proxy)
        assert res.returncode == 0, res.stderr
        assert handler.paths == ["/api/health"]

    def test_no_server_is_unhealthy(self):
        with socket.socket() as unused:
            unused.bind(("127.0.0.1", 0))
            res = self.run_healthcheck(unused.getsockname()[1])
        assert res.returncode == 1


class TestEntrypointStatic:

    def test_entrypoint_syntax(self):
        assert ENTRYPOINT_PATH.exists(), "entrypoint.sh must exist"
        res = subprocess.run(["sh", "-n", str(ENTRYPOINT_PATH)], capture_output=True, text=True)
        assert res.returncode == 0, f"entrypoint.sh syntax error: {res.stderr}"

    def test_entrypoint_privilege_dropping_logic(self):
        content = ENTRYPOINT_PATH.read_text()
        assert "PUID" in content and "PGID" in content
        assert "1000" in content
        assert "docker.sock" in content
        assert "stat" in content
        assert "usermod -aG root appuser" in content
        assert "CURRENT_OWNER" in content
        assert "chown -R appuser:appuser /data" in content
        # The web server starts through app.serve (one uvicorn worker on IPv4 and IPv6, test_serve.py)
        assert "exec setpriv --reuid=appuser --regid=appuser --init-groups tini -- python3 -m app.serve" in content
        assert "tini" in content


# ===================================================================
# 5. GitHub Actions Workflow
# ===================================================================

class TestGitHubWorkflow:

    def test_workflow_valid_yaml(self):
        assert WORKFLOW_PATH.exists(), ".github/workflows/build-publish.yml must exist"
        content = WORKFLOW_PATH.read_text()
        parsed = yaml.safe_load(content)
        assert parsed is not None
        assert "name" in parsed
        assert "jobs" in parsed

    def test_workflow_triggers_and_permissions(self):
        content = WORKFLOW_PATH.read_text()
        parsed = yaml.safe_load(content)

        triggers = parsed.get("on") or parsed.get(True) or {}
        if isinstance(triggers, dict):
            push = triggers.get("push", {})
            assert any("v*" in tag for tag in push.get("tags", []))

        permissions = parsed.get("permissions", {})
        assert permissions.get("packages") == "write"

    def test_workflow_multiarch_and_ghcr(self):
        content = WORKFLOW_PATH.read_text()
        assert "ghcr.io" in content
        assert "linux/amd64" in content
        assert "linux/arm64" in content

    def test_image_label_names_the_license_in_the_repository(self):
        jobs = yaml.safe_load(WORKFLOW_PATH.read_text())["jobs"]
        metadata = [
            step
            for job in jobs.values()
            for step in job["steps"]
            if step.get("uses", "").startswith("docker/metadata-action@")
        ]
        assert metadata
        for step in metadata:
            assert "org.opencontainers.image.licenses=AGPL-3.0-only" in step["with"].get("labels", "")
        assert "SPDX: AGPL-3.0-only" in (REPO_ROOT / "NOTICE").read_text()

    def test_docker_hub_copy_cannot_hold_back_a_release(self):
        jobs = yaml.safe_load(WORKFLOW_PATH.read_text())["jobs"]
        assert jobs["mirror-to-docker-hub"]["needs"] == "tag-image"
        assert jobs["create-release"]["needs"] == "tag-image"
        copy = jobs["mirror-to-docker-hub"]["steps"][-1]
        assert copy["env"]["TARGET"] == "docker.io/logshed/logshed"
        assert "needs.tag-image.outputs.digest" in copy["env"]["SOURCE"]

    def test_no_tag_moves_before_the_scan_passes(self):
        """Each platform is pushed by digest only and that digest is scanned. The tags wait for them all."""
        jobs = yaml.safe_load(WORKFLOW_PATH.read_text())["jobs"]
        steps = jobs["build-and-scan"]["steps"]
        build = next(i for i, s in enumerate(steps) if s.get("id") == "build")
        scan = next(i for i, s in enumerate(steps) if "scan-image.sh" in s.get("run", ""))
        assert build < scan
        assert not any("imagetools" in s.get("run", "") for s in steps)
        assert "tags" not in steps[build]["with"] and "push" not in steps[build]["with"]
        assert "push-by-digest=true" in steps[build]["with"]["outputs"]
        assert steps[build]["with"]["platforms"] == steps[scan]["env"]["PLATFORM"] == "${{ matrix.platform }}"
        assert "steps.build.outputs.digest" in steps[scan]["env"]["IMAGE"]
        for script in (SCAN_SCRIPT_PATH, SCOUT_SCRIPT_PATH):
            assert f'{script.name} "registry:$IMAGE" "$PLATFORM"' in steps[scan]["run"]
            assert re.search(r'^SCANNER="[^"]+@sha256:[0-9a-f]{64}"$', script.read_text(), re.M)
        assert jobs["tag-image"]["needs"] == "build-and-scan"
        tag = next(s for s in jobs["tag-image"]["steps"] if "imagetools create" in s.get("run", ""))
        for part in (jobs["build-and-scan"], steps[scan], jobs["tag-image"], tag):
            assert "if" not in part and "continue-on-error" not in part

    def test_every_published_digest_is_signed(self):
        """Both platforms are signed before a tag moves, and the joined image as soon as it has a digest."""
        jobs = yaml.safe_load(WORKFLOW_PATH.read_text())["jobs"]
        steps = jobs["tag-image"]["steps"]
        tag = next(i for i, s in enumerate(steps) if s.get("id") == "tag")
        signed = {s["with"]["subject-digest"]: i for i, s in enumerate(steps) if "actions/attest@" in s.get("uses", "")}
        assert signed.pop("${{ steps.tag.outputs.digest }}") > tag
        assert set(signed) == {f"${{{{ needs.build-and-scan.outputs.digest-{arch} }}}}" for arch in ("amd64", "arm64")}
        assert max(signed.values()) < tag
        for step in steps:
            assert "if" not in step and "continue-on-error" not in step
            if "actions/attest@" in step.get("uses", ""):
                assert step["with"]["subject-name"] == "ghcr.io/${{ github.repository }}"

    def test_only_the_job_that_signs_can_sign(self):
        workflow = yaml.safe_load(WORKFLOW_PATH.read_text())
        signing = {"id-token", "attestations"}
        assert not signing & set(workflow["permissions"])
        assert [name for name, job in workflow["jobs"].items() if signing & set(job.get("permissions", {}))] == ["tag-image"]
        assert workflow["jobs"]["tag-image"]["permissions"] == {
            "contents": "read",
            "packages": "write",
            "id-token": "write",
            "attestations": "write",
        }

    def test_release_notes_hold_the_changelog_section_and_how_to_verify(self, tmp_path):
        jobs = yaml.safe_load(WORKFLOW_PATH.read_text())["jobs"]
        step = next(s for s in jobs["create-release"]["steps"] if s.get("id") == "notes")
        assert step["env"]["DIGEST"] == "${{ needs.tag-image.outputs.digest }}"
        (tmp_path / "CHANGELOG.md").write_text(
            "# Changelog\n\n## [2.0.0] - 2027-01-05\n\n### Added\n- First.\n\n### Fixed\n- Last.\n\n## [1.5.3] - 2026-12-26\n- Old.\n"
        )
        digest = "sha256:" + "a" * 64
        env = {
            "PATH": os.environ["PATH"],
            "DIGEST": digest,
            "GITHUB_REF_NAME": "v2.0.0",
            "GITHUB_REPOSITORY": "logshed/logshed",
        }
        subprocess.run(["bash", "-e", "-c", step["run"]], cwd=tmp_path, env=env, check=True)
        notes = (tmp_path / "release_notes.md").read_text()
        assert notes.startswith("### Added\n- First.\n\n### Fixed\n- Last.\n\n### Verify this release\n")
        assert "Old." not in notes
        assert f"\nghcr.io/logshed/logshed@{digest}\n" in notes
        # The same command as in SECURITY.md, whose example names 2.0.0
        command = re.search(r"^gh attestation verify .*?(?=\n```)", notes, re.M | re.S).group()
        assert command in (REPO_ROOT / "SECURITY.md").read_text()

    def test_every_platform_is_built_on_its_own_kind_of_machine_and_tagged(self):
        jobs = yaml.safe_load(WORKFLOW_PATH.read_text())["jobs"]
        build = jobs["build-and-scan"]
        tag = next(s for s in jobs["tag-image"]["steps"] if "imagetools create" in s.get("run", ""))
        assert "setup-qemu-action" not in WORKFLOW_PATH.read_text()
        for entry in build["strategy"]["matrix"]["include"]:
            arch = entry["arch"]
            assert entry["platform"] == f"linux/{arch}"
            assert entry["runner"].endswith("-arm") == (arch == "arm64")
            assert build["outputs"][f"digest-{arch}"] == f"${{{{ steps.digest.outputs.{arch} }}}}"
            assert f"outputs.digest-{arch} " in tag["env"][arch.upper()]
            assert f'"$REPOSITORY@${arch.upper()}"' in tag["run"]

    @pytest.mark.parametrize(
        "grype,scout,repository,passes",
        [
            (0, 0, "logshed/logshed", True),
            (1, 0, "logshed/logshed", False),
            (0, 1, "logshed/logshed", False),
            (0, 2, "logshed/logshed", False),
            (0, 3, "logshed/logshed", True),
            (1, 3, "logshed/logshed", False),
            (0, 1, "someone/fork", True),
            (1, 0, "someone/fork", False),
        ],
    )
    def test_a_finding_of_either_scanner_stops_the_release(self, tmp_path, grype, scout, repository, passes):
        """Only a Docker Scout that could not scan (status 3) lets the run go on. A fork has no Scout."""
        steps = yaml.safe_load(WORKFLOW_PATH.read_text())["jobs"]["build-and-scan"]["steps"]
        step = next(s for s in steps if "scan-image.sh" in s.get("run", ""))
        scripts = tmp_path / ".github" / "scripts"
        scripts.mkdir(parents=True)
        for name, status in (("scan-image.sh", grype), ("scout-image.sh", scout)):
            (scripts / name).write_text(f"#!/bin/sh\necho {name} ran\nexit {status}\n")
            (scripts / name).chmod(0o755)
        res = subprocess.run(
            ["bash", "-e", "-c", step["run"]],
            cwd=tmp_path,
            env={
                **os.environ,
                "IMAGE": "example/image",
                "PLATFORM": "linux/arm64",
                "GITHUB_REPOSITORY": repository,
                "RUNNER_TEMP": str(tmp_path),
            },
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert (res.returncode == 0) == passes, res.stdout + res.stderr
        assert "scan-image.sh ran" in res.stdout
        assert ("scout-image.sh ran" in res.stdout) == (repository == "logshed/logshed")

    def test_a_build_takes_current_debian_packages(self):
        steps = yaml.safe_load(WORKFLOW_PATH.read_text())["jobs"]["build-and-scan"]["steps"]
        build = next(s for s in steps if s.get("id") == "build")["with"]
        assert build["pull"] is True
        dockerfile = DOCKERFILE_PATH.read_text()
        assert f"AS {build['no-cache-filters']}\n" in dockerfile
        assert "apt-get upgrade -y" in dockerfile

    def test_scan_stops_only_for_a_fixable_critical_or_high(self):
        settings = yaml.safe_load((REPO_ROOT / ".grype.yaml").read_text())
        assert settings["fail-on-severity"] == "high"
        assert settings["only-fixed"] is True
        assert all(entry.get("reason") for entry in settings["ignore"])

    @pytest.mark.skipif(shutil.which("jq") is None, reason="scout-image.sh needs jq")
    @pytest.mark.parametrize(
        "docker_body,ignore,status",
        [
            ("cat report.json", "", 1),
            ("cat report.json", "  - vulnerability: CVE-2026-0001\n", 0),
            ("cat report.json", "#   - vulnerability: CVE-2026-0001\n", 1),
            ("""echo '{"runs":[{"tool":{"driver":{"name":"docker scout","rules":[]}}}]}'""", "", 0),
            ("exit 1", "", 3),
            ("echo not a report", "", 3),
            ("true", "", 3),
        ],
    )
    def test_docker_scout_tells_findings_from_a_failed_scan(self, tmp_path, docker_body, ignore, status):
        scripts = tmp_path / ".github" / "scripts"
        scripts.mkdir(parents=True)
        shutil.copy(SCOUT_SCRIPT_PATH, scripts)
        (tmp_path / ".grype.yaml").write_text("ignore:\n" + ignore)
        rule = {
            "id": "CVE-2026-0001",
            "properties": {"cvssV3_severity": "HIGH", "fixed_version": "2.0", "purls": ["pkg:pypi/x@1.0"]},
        }
        report = {"runs": [{"tool": {"driver": {"name": "docker scout", "rules": [rule]}}}]}
        (tmp_path / "report.json").write_text(json.dumps(report))
        docker = tmp_path / "docker"
        docker.write_text(f"#!/bin/sh\n{docker_body}\n")
        docker.chmod(0o755)
        res = subprocess.run(
            ["bash", str(scripts / "scout-image.sh"), "registry:example/image", "linux/amd64", "linux/arm64"],
            cwd=tmp_path,
            env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "HOME": str(tmp_path)},
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert res.returncode == status, res.stdout + res.stderr
        assert ("::warning::" in res.stdout) == (status == 3)

    def test_scan_reports_the_go_version_a_program_was_built_with(self):
        golang = yaml.safe_load((REPO_ROOT / ".grype.yaml").read_text())["match"]["golang"]
        assert golang["using-cpes"] is True
        assert golang["always-use-cpe-for-stdlib"] is True

    def test_changed_and_published_images_are_scanned(self):
        """A change to what the image installs is scanned on push, the published image every week."""
        workflow = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "image-scan.yml").read_text())
        triggers = workflow.get("on") or workflow.get(True)
        assert triggers["schedule"]
        for event in ("push", "pull_request"):
            assert {"Dockerfile", "backend/requirements.txt"} <= set(triggers[event]["paths"])
            assert all((REPO_ROOT / path).exists() for path in triggers[event]["paths"])
        for job in workflow["jobs"].values():
            assert "scan-image.sh" in job["steps"][-1]["run"]
        assert os.access(SCAN_SCRIPT_PATH, os.X_OK)

    def test_every_action_is_pinned_to_a_commit(self):
        """A tag can be moved to other code, and these jobs hold the tokens that publish the image."""
        workflows = sorted((REPO_ROOT / ".github" / "workflows").glob("*.y*ml"))
        assert workflows
        for path in workflows:
            uses = [line.strip() for line in path.read_text().splitlines() if re.match(r"\s*(- )?uses:", line)]
            assert uses, path.name
            for line in uses:
                assert re.fullmatch(r"(- )?uses: [\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+", line), f"{path.name}: {line}"
        updates = yaml.safe_load((REPO_ROOT / ".github" / "dependabot.yml").read_text())["updates"]
        assert "github-actions" in [update["package-ecosystem"] for update in updates]

    def test_ci_workflow_and_issue_templates_valid_yaml(self):
        ci_path = REPO_ROOT / ".github" / "workflows" / "ci.yml"
        assert ci_path.exists(), ".github/workflows/ci.yml must exist"
        ci_parsed = yaml.safe_load(ci_path.read_text())
        assert ci_parsed is not None
        assert "jobs" in ci_parsed
        triggers = ci_parsed.get("on") or ci_parsed.get(True) or {}
        assert "pull_request" in triggers

        issue_dir = REPO_ROOT / ".github" / "ISSUE_TEMPLATE"
        for filename in ("config.yml", "bug_report.yml", "feature_request.yml"):
            template_path = issue_dir / filename
            assert template_path.exists(), f"{filename} must exist"
            parsed = yaml.safe_load(template_path.read_text())
            assert isinstance(parsed, dict)


# ===================================================================
# 6. Live Container Execution (Requires Docker Daemon)
# ===================================================================

@pytest.fixture(scope="module")
def docker_available():
    if not is_docker_daemon_running():
        pytest.skip("Docker daemon is not running or accessible in this test environment.")
    return True


# Each run names its image and containers after its own id and labels the containers with it, so two
# runs at once (two worktrees, or a run beside CI) do not collide, and cleanup removes only this run's.
E2E_RUN_ID = f"{os.getpid()}-{secrets.token_hex(3)}"
E2E_RUN_LABEL = f"logshed.e2e-run={E2E_RUN_ID}"


def start_test_container(image: str, purpose: str, *docker_args: str) -> str:
    """Start a detached container for this run and return its name."""
    name = f"test-logshed-{purpose}-{E2E_RUN_ID}"
    res = subprocess.run(
        ["docker", "run", "-d", "--name", name, "--label", E2E_RUN_LABEL, *docker_args, image],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, f"Failed to start container: {res.stderr}"
    return name


def published_port(container_name: str, container_port: str) -> str:
    """The host port Docker picked for a container port published as 127.0.0.1::<port>."""
    res = subprocess.run(
        ["docker", "port", container_name, f"{container_port}/tcp"],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, f"No published port: {res.stderr}"
    return res.stdout.splitlines()[0].rsplit(":", 1)[1]


def remove_test_containers() -> None:
    """Remove every container this run started, found by its label."""
    ids = subprocess.run(
        ["docker", "ps", "-aq", "--filter", f"label={E2E_RUN_LABEL}"],
        capture_output=True,
        text=True,
    ).stdout.split()
    if ids:
        subprocess.run(["docker", "rm", "-f", *ids], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


@pytest.fixture(scope="module")
def built_image(docker_available):
    image_name = f"logshed:test-deployment-{E2E_RUN_ID}"
    build_cmd = ["docker", "build", "-t", image_name, str(REPO_ROOT)]
    res = subprocess.run(build_cmd, capture_output=True, text=True, timeout=300)
    assert res.returncode == 0, f"Docker build failed: {res.stderr}\n{res.stdout}"
    yield image_name
    remove_test_containers()
    subprocess.run(["docker", "rmi", "-f", image_name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


@pytest.mark.e2e
class TestDockerLiveContainer:

    def test_image_has_no_perl_and_no_broken_package(self, built_image):
        script = "! command -v perl && ! dpkg-query -W perl-base 2>/dev/null && dpkg --audit"
        res = subprocess.run(
            ["docker", "run", "--rm", "--entrypoint", "sh", built_image, "-c", script],
            capture_output=True,
            text=True,
        )
        assert (res.returncode, res.stdout) == (0, ""), res.stdout + res.stderr

    def test_container_default_port_and_healthcheck(self, built_image):
        container_name = start_test_container(built_image, "default-port", "-p", "127.0.0.1::8080")

        try:
            host_port = published_port(container_name, "8080")
            health_url = f"http://localhost:{host_port}/api/health"
            healthy = False
            for _ in range(30):
                time.sleep(1)
                try:
                    r = httpx.get(health_url, timeout=2.0)
                    if r.status_code == 200 and r.json().get("status") == "ok":
                        healthy = True
                        break
                except Exception:
                    continue

            assert healthy, "Container failed to pass GET /api/health on default port 8080 within 30 seconds."

            ps_res = subprocess.run(
                ["docker", "exec", container_name, "ps", "aux"],
                capture_output=True,
                text=True,
            )
            assert ps_res.returncode == 0
            server_lines = [
                line for line in ps_res.stdout.splitlines()
                # tini's own line names the command it runs
                if "python" in line and "app.serve" in line and "tini" not in line
            ]
            assert len(server_lines) == 1, f"Expected 1 web server process, found: {server_lines}"

        finally:
            remove_test_containers()

    def test_container_custom_port_override(self, built_image):
        target_port = "9090"
        container_name = start_test_container(
            built_image, "custom-port", "-e", f"PORT={target_port}", "-p", f"127.0.0.1::{target_port}"
        )

        try:
            host_port = published_port(container_name, target_port)
            health_url = f"http://localhost:{host_port}/api/health"
            healthy = False
            for _ in range(30):
                time.sleep(1)
                try:
                    r = httpx.get(health_url, timeout=2.0)
                    if r.status_code == 200 and r.json().get("status") == "ok":
                        healthy = True
                        break
                except Exception:
                    continue

            assert healthy, f"Container failed to pass GET /api/health on overridden port {target_port} within 30 seconds."

        finally:
            remove_test_containers()

    def test_container_privilege_drop_and_permissions(self, built_image):
        container_name = start_test_container(built_image, "privilege-test", "-e", "PUID=1001", "-e", "PGID=1001")

        try:
            time.sleep(3)
            id_res = subprocess.run(
                ["docker", "exec", container_name, "id", "-u", "appuser"],
                capture_output=True,
                text=True,
            )
            assert id_res.returncode == 0
            assert id_res.stdout.strip() == "1001"

            stat_res = subprocess.run(
                ["docker", "exec", container_name, "stat", "-c", "%u:%g", "/data"],
                capture_output=True,
                text=True,
            )
            assert stat_res.returncode == 0
            assert stat_res.stdout.strip() == "1001:1001"

        finally:
            remove_test_containers()

    @pytest.mark.parametrize("variable", ["PUID", "PGID"])
    def test_container_refuses_to_start_as_root(self, built_image, variable):
        container_name = "test-logshed-root-refused"
        try:
            res = subprocess.run(
                ["docker", "run", "--name", container_name, "-e", f"{variable}=0", built_image],
                capture_output=True,
                text=True,
                timeout=60,
            )
            assert res.returncode == 1, res.stderr
            assert f"{variable}=0" in res.stderr
            assert "refuses to start" in res.stderr
            assert "Web interface listening" not in res.stdout + res.stderr
        finally:
            subprocess.run(["docker", "rm", "-f", container_name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ===================================================================
# Entrypoint hardening (non-e2e: sh plus stub commands, no root, no Docker)
# ===================================================================

class TestEntrypointHardening:

    @staticmethod
    def _run_entrypoint(tmp_path: Path, env_extra: dict, socket_gid: str = "999", args: tuple = ()):
        """Run entrypoint.sh with stub commands first on PATH; return (result, calls list)."""
        stubs = tmp_path / "stubs"
        stubs.mkdir()
        log = tmp_path / "calls.log"
        sock = tmp_path / "docker.sock"
        sock.write_text("")

        def stub(name: str, body: str):
            path = stubs / name
            path.write_text("#!/bin/sh\n" + body + "\n")
            path.chmod(0o755)

        record = f'echo "{{name}} $*" >> "{log}"'
        for name in ("usermod", "groupmod", "groupadd", "useradd", "chown", "chmod", "mkdir", "tini"):
            stub(name, record.format(name=name))
        stub("getent", "exit 2")
        stub("stat", f'echo "{socket_gid}"')
        stub(
            "setpriv",
            f'echo "setpriv $*" >> "{log}"\necho "umask $(umask)" >> "{log}"\n'
            f'echo "SQLITE_TMPDIR=$SQLITE_TMPDIR" >> "{log}"\necho "HOME=$HOME" >> "{log}"',
        )

        env = {
            "PATH": f"{stubs}:/usr/bin:/bin",
            "DOCKER_HOST": f"unix://{sock}",
        }
        env.update(env_extra)
        res = subprocess.run(
            ["sh", str(ENTRYPOINT_PATH), *args], env=env, capture_output=True, text=True, timeout=30
        )
        calls = log.read_text().splitlines() if log.exists() else []
        return res, calls

    @pytest.mark.parametrize("var", ["PUID", "PGID"])
    def test_root_id_refuses_to_start_and_changes_nothing(self, tmp_path: Path, var: str):
        res, calls = self._run_entrypoint(tmp_path, {var: "0"})
        assert res.returncode != 0
        error = [line for line in res.stderr.splitlines() if f"{var}=0" in line]
        assert error, res.stderr
        assert "ERROR" in error[0]
        assert "refuses to start" in res.stderr
        assert "non-root" in res.stderr and "1000" in res.stderr
        assert "ALLOW_ROOT" not in res.stderr
        assert calls == []

    def test_root_ids_name_both_variables(self, tmp_path: Path):
        res, calls = self._run_entrypoint(tmp_path, {"PUID": "0", "PGID": "0"})
        assert res.returncode != 0
        assert "PUID=0" in res.stderr and "PGID=0" in res.stderr
        assert calls == []

    def test_root_id_only_names_the_variable_that_is_zero(self, tmp_path: Path):
        res, calls = self._run_entrypoint(tmp_path, {"PUID": "0", "PGID": "1000"})
        assert res.returncode != 0
        assert "PUID=0" in res.stderr and "PGID=" not in res.stderr

    @pytest.mark.parametrize("value", ["00", "000"])
    def test_zero_with_leading_zeros_is_root_too(self, tmp_path: Path, value: str):
        res, calls = self._run_entrypoint(tmp_path, {"PUID": value})
        assert res.returncode != 0
        assert f"PUID={value}" in res.stderr
        assert calls == []

    def test_root_id_refuses_a_custom_command_too(self, tmp_path: Path):
        res, calls = self._run_entrypoint(tmp_path, {"PUID": "0"}, args=("python", "-m", "app.cli"))
        assert res.returncode != 0
        assert calls == []

    def test_allow_root_is_not_a_setting(self, tmp_path: Path):
        assert "ALLOW_ROOT" not in ENTRYPOINT_PATH.read_text()
        res, calls = self._run_entrypoint(tmp_path, {"PUID": "0", "PGID": "0", "ALLOW_ROOT": "true"})
        assert res.returncode != 0
        assert calls == []

    @pytest.mark.parametrize("puid,pgid", [("1", "1"), ("10", "100"), ("1000", "0100"), ("99", "100")])
    def test_other_ids_start(self, tmp_path: Path, puid: str, pgid: str):
        res, calls = self._run_entrypoint(tmp_path, {"PUID": puid, "PGID": pgid})
        assert res.returncode == 0, res.stderr
        assert "refuses to start" not in res.stderr
        assert any(c.startswith("setpriv") for c in calls)

    def test_non_root_ids_print_no_root_warning(self, tmp_path: Path):
        res, calls = self._run_entrypoint(tmp_path, {"PUID": "1000", "PGID": "1000"})
        assert res.returncode == 0, res.stderr
        assert "ERROR" not in res.stderr and "WARNING" not in res.stderr

    def test_root_socket_gid_adds_root_group_and_recommends_a_proxy(self, tmp_path: Path):
        res, calls = self._run_entrypoint(tmp_path, {}, socket_gid="0")
        assert res.returncode == 0, res.stderr
        assert "usermod -aG root appuser" in calls
        assert "WARNING" in res.stderr
        assert "socket proxy" in res.stderr.lower()
        assert any(c.startswith("setpriv") for c in calls)

    def test_other_socket_gid_does_not_add_root_group(self, tmp_path: Path):
        res, calls = self._run_entrypoint(tmp_path, {}, socket_gid="999")
        assert res.returncode == 0, res.stderr
        assert "usermod -aG root appuser" not in calls
        assert "WARNING: Docker socket" not in res.stderr

    @pytest.mark.parametrize("args,command", [((), "python3 -m app.serve"), (("id", "-u"), "id -u")])
    def test_hands_over_to_appuser_with_its_groups_and_home(self, tmp_path: Path, args: tuple, command: str):
        res, calls = self._run_entrypoint(tmp_path, {"HOME": "/root"}, args=args)
        assert res.returncode == 0, res.stderr
        assert f"setpriv --reuid=appuser --regid=appuser --init-groups tini -- {command}" in calls
        assert "HOME=/app" in calls

    def test_umask_027_applied_before_exec(self, tmp_path: Path):
        res, calls = self._run_entrypoint(tmp_path, {})
        assert res.returncode == 0, res.stderr
        assert "umask 0027" in calls

    @pytest.mark.parametrize(
        "env_extra,folder",
        [
            ({}, "/data/.tmp"),
            ({"SQLITE_TMPDIR": "/data/.tmp"}, "/data/.tmp"),
            ({"DATA_DIR": "/srv/logshed"}, "/srv/logshed/.tmp"),
            ({"DATA_DIR": "/srv/logshed", "DB_PATH": "/db/logs.db"}, "/db/.tmp"),
        ],
    )
    def test_sqlite_temporary_files_go_beside_the_database(self, tmp_path: Path, env_extra: dict, folder: str):
        """SQLite's temporary files (Compact's copy of the database, large sorts) stay on the data disk."""
        res, calls = self._run_entrypoint(tmp_path, env_extra)
        assert res.returncode == 0, res.stderr
        assert f"mkdir -p {folder}" in calls
        assert f"chown appuser:appuser {folder}" in calls
        assert f"chmod 700 {folder}" in calls
        assert f"SQLITE_TMPDIR={folder}" in calls
        handoff = next(i for i, c in enumerate(calls) if c.startswith("setpriv"))
        assert calls.index(f"chown appuser:appuser {folder}") < handoff

    def test_sqlite_temporary_folder_chosen_by_the_user_is_left_alone(self, tmp_path: Path):
        res, calls = self._run_entrypoint(tmp_path, {"SQLITE_TMPDIR": "/scratch"})
        assert res.returncode == 0, res.stderr
        assert "SQLITE_TMPDIR=/scratch" in calls
        assert not [c for c in calls if "/scratch" in c and not c.startswith("SQLITE_TMPDIR=")]


# ===================================================================
# HTTP perimeter: CSP, no-store and API docs toggle
# ===================================================================

STRICT_CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'; "
    "connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'self'"
)


class TestHttpPerimeterHeaders:

    @pytest.fixture
    def perimeter_env(self, tmp_path: Path, monkeypatch):
        from app.core.security import get_or_create_master_key, reset_crypto_cache

        db_file = tmp_path / "logs.db"
        key_file = tmp_path / ".secret_key"
        monkeypatch.setenv("DATA_DIR", str(tmp_path))
        monkeypatch.setenv("DB_PATH", str(db_file))
        monkeypatch.setenv("SECRET_KEY_PATH", str(key_file))
        monkeypatch.delenv("LOGSHED_SECRET_KEY", raising=False)
        monkeypatch.delenv("ENABLE_API_DOCS", raising=False)
        reset_crypto_cache()
        run_migrations(db_file)
        get_or_create_master_key(key_file)
        yield
        reset_crypto_cache()

    @staticmethod
    def _client(app) -> AsyncClient:
        return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")

    @staticmethod
    def _assert_security_headers(res) -> None:
        assert res.headers.get("X-Frame-Options") == "DENY"
        assert res.headers.get("X-Content-Type-Options") == "nosniff"
        assert res.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"
        assert res.headers.get("Content-Security-Policy") == STRICT_CSP

    @pytest.mark.asyncio
    async def test_spa_html_carries_content_security_policy(self, perimeter_env, tmp_path, monkeypatch):
        app = _built_frontend_app(tmp_path / "static", monkeypatch)
        async with self._client(app) as ac:
            res = await ac.get("/stream")
        assert res.status_code == 200
        assert "text/html" in res.headers["content-type"]
        self._assert_security_headers(res)

    @pytest.mark.asyncio
    async def test_api_responses_are_not_stored(self, perimeter_env):
        async with self._client(create_app()) as ac:
            res = await ac.get("/api/health")
        assert res.status_code == 200
        assert res.headers.get("Cache-Control") == "no-store"
        self._assert_security_headers(res)

    @pytest.mark.asyncio
    async def test_created_api_token_response_is_not_stored(self, perimeter_env):
        from app.core.security import SESSION_COOKIE_NAME, create_session_token

        async with self._client(create_app()) as ac:
            ac.cookies.set(SESSION_COOKIE_NAME, create_session_token(user_id=1))
            res = await ac.post(
                "/api/tokens",
                json={"name": "Runner", "scopes": ["logs:read"]},
                headers={"X-Requested-With": "XMLHttpRequest"},
            )
        assert res.status_code in (200, 201)
        assert "raw_token" in res.json()
        assert res.headers.get("Cache-Control") == "no-store"

    @pytest.mark.asyncio
    async def test_csrf_rejection_carries_security_headers(self, perimeter_env):
        async with self._client(create_app()) as ac:
            res = await ac.post("/api/auth/logout")
        assert res.status_code == 403
        assert "X-Requested-With" in res.json()["detail"]
        self._assert_security_headers(res)
        assert res.headers.get("Cache-Control") == "no-store"

    @pytest.mark.asyncio
    async def test_api_docs_are_served_by_default_with_a_docs_policy(self, perimeter_env):
        from app.core.security import SESSION_COOKIE_NAME, create_session_token

        async with self._client(create_app()) as ac:
            ac.cookies.set(SESSION_COOKIE_NAME, create_session_token(user_id=1))
            docs = await ac.get("/docs")
            redoc = await ac.get("/redoc")
            spec = await ac.get("/openapi.json")
        assert docs.status_code == 200 and "swagger-ui" in docs.text
        assert redoc.status_code == 302 and redoc.headers["location"] == "/docs"
        assert spec.status_code == 200 and "openapi" in spec.json()
        for res in (docs, redoc):
            csp = res.headers.get("Content-Security-Policy", "")
            assert "cdn.jsdelivr.net" not in csp
            assert "frame-ancestors 'none'" in csp
            assert "object-src 'none'" in csp
            assert res.headers.get("X-Frame-Options") == "DENY"

    @pytest.mark.parametrize("value, enabled", [("false", False), ("0", False), ("no", False), ("off", False), ("true", True)])
    def test_api_docs_setting_reads_yes_no_words(self, monkeypatch, value, enabled):
        monkeypatch.setenv("ENABLE_API_DOCS", value)
        assert _api_docs_enabled() is enabled
        monkeypatch.delenv("ENABLE_API_DOCS")
        assert _api_docs_enabled() is True

    @pytest.mark.asyncio
    async def test_api_docs_can_be_turned_off(self, perimeter_env, monkeypatch):
        monkeypatch.setenv("ENABLE_API_DOCS", "off")
        async with self._client(create_app()) as ac:
            docs = await ac.get("/docs")
            redoc = await ac.get("/redoc")
            spec = await ac.get("/openapi.json")
        assert "swagger-ui" not in docs.text
        assert redoc.headers.get("location") != "/docs"
        assert spec.status_code == 404 or "application/json" not in spec.headers.get("content-type", "")
        for res in (docs, redoc, spec):
            assert "cdn.jsdelivr.net" not in res.headers.get("Content-Security-Policy", "")


# ===================================================================
# API docs behind the login, served from local assets
# ===================================================================

DOCS_ASSET_FILES = (
    "swagger-ui-bundle.js",
    "swagger-ui.css",
)


class TestApiDocsAccess:

    @pytest.fixture
    def docs_env(self, tmp_path: Path, monkeypatch):
        from app.core.security import get_or_create_master_key, reset_crypto_cache

        db_file = tmp_path / "logs.db"
        key_file = tmp_path / ".secret_key"
        monkeypatch.setenv("DATA_DIR", str(tmp_path))
        monkeypatch.setenv("DB_PATH", str(db_file))
        monkeypatch.setenv("SECRET_KEY_PATH", str(key_file))
        monkeypatch.delenv("LOGSHED_SECRET_KEY", raising=False)
        monkeypatch.delenv("ENABLE_API_DOCS", raising=False)
        reset_crypto_cache()
        run_migrations(db_file)
        get_or_create_master_key(key_file)
        yield
        reset_crypto_cache()

    @staticmethod
    def _client(app, logged_in: bool = False) -> AsyncClient:
        from app.core.security import SESSION_COOKIE_NAME, create_session_token

        ac = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
        if logged_in:
            ac.cookies.set(SESSION_COOKIE_NAME, create_session_token(user_id=1))
        return ac

    @staticmethod
    def _inline_scripts(html: str) -> list[str]:
        import re

        return re.findall(r"<script>(.*?)</script>", html, re.DOTALL)

    @staticmethod
    def _csp_directives(csp: str) -> dict[str, list[str]]:
        out = {}
        for part in csp.split(";"):
            tokens = part.split()
            if tokens:
                out[tokens[0]] = tokens[1:]
        return out

    @pytest.mark.asyncio
    async def test_anonymous_docs_pages_redirect_to_the_login(self, docs_env):
        async with self._client(create_app()) as ac:
            docs = await ac.get("/docs")
            redoc = await ac.get("/redoc", follow_redirects=True)
        for res in (docs, redoc):
            assert "swagger-ui" not in res.text
        assert docs.status_code == 302 and docs.headers["location"] == "/"
        # /redoc goes to /docs, which sends a caller without a session to the login
        assert [str(r.url.path) for r in redoc.history] == ["/redoc", "/docs"]

    @pytest.mark.asyncio
    async def test_anonymous_openapi_json_is_refused(self, docs_env):
        async with self._client(create_app()) as ac:
            res = await ac.get("/openapi.json")
        assert res.status_code == 401
        assert "paths" not in res.text

    @pytest.mark.asyncio
    async def test_logged_in_user_gets_all_three_with_the_docs_policy(self, docs_env):
        async with self._client(create_app(), logged_in=True) as ac:
            docs = await ac.get("/docs")
            redoc = await ac.get("/redoc")
            spec = await ac.get("/openapi.json")
        assert docs.status_code == 200 and "SwaggerUIBundle" in docs.text
        assert redoc.status_code == 302 and redoc.headers["location"] == "/docs"
        assert spec.status_code == 200 and "/api/v1/logs" in spec.json()["paths"]
        for res in (docs, redoc, spec):
            csp = res.headers.get("Content-Security-Policy", "")
            assert "'sha256-" in csp
            assert "frame-ancestors 'none'" in csp
            assert "object-src 'none'" in csp
            assert res.headers.get("X-Frame-Options") == "DENY"

    @pytest.mark.asyncio
    async def test_docs_policy_is_strict_and_hashes_the_served_inline_script(self, docs_env):
        import base64
        import hashlib

        async with self._client(create_app(), logged_in=True) as ac:
            docs = await ac.get("/docs")
        csp = docs.headers["Content-Security-Policy"]
        assert "cdn.jsdelivr.net" not in csp
        assert "fonts.googleapis.com" not in csp
        assert "fonts.gstatic.com" not in csp
        directives = self._csp_directives(csp)
        assert "'unsafe-inline'" not in directives["script-src"]
        assert "'unsafe-eval'" not in directives["script-src"]
        assert "https:" not in directives.get("img-src", [])
        # Fonts and workers fall back to default-src: Swagger UI needs neither from elsewhere
        assert "font-src" not in directives
        assert "worker-src" not in directives
        assert directives["default-src"] == ["'self'"]

        scripts = self._inline_scripts(docs.text)
        assert len(scripts) == 1
        digest = base64.b64encode(hashlib.sha256(scripts[0].encode("utf-8")).digest()).decode("ascii")
        assert f"'sha256-{digest}'" in directives["script-src"]

    @pytest.mark.asyncio
    async def test_docs_html_references_only_local_assets(self, docs_env):
        import re

        async with self._client(create_app(), logged_in=True) as ac:
            docs = await ac.get("/docs")
        urls = re.findall(r'(?:src|href)="([^"]*)"', docs.text)
        assert urls
        for url in urls:
            assert url.startswith("/") and not url.startswith("//"), url
        assert "http://" not in docs.text and "https://" not in docs.text
        assert 'href="/favicon.svg"' in docs.text
        assert 'src="/docs-assets/swagger-ui-bundle.js"' in docs.text
        assert 'href="/docs-assets/swagger-ui.css"' in docs.text
        # The online validator badge would send the spec URL to validator.swagger.io
        assert '"validatorUrl": null' in docs.text

    @pytest.mark.asyncio
    async def test_the_old_redoc_page_leads_to_swagger_ui(self, docs_env):
        async with self._client(create_app(), logged_in=True) as ac:
            redoc = await ac.get("/redoc", follow_redirects=True)
        assert redoc.status_code == 200 and "SwaggerUIBundle" in redoc.text
        assert "redoc" not in redoc.text.lower()

    @pytest.mark.asyncio
    async def test_any_valid_api_token_reads_openapi_json(self, docs_env):
        async with self._client(create_app(), logged_in=True) as ac:
            created = await ac.post(
                "/api/tokens",
                json={"name": "Docs reader", "scopes": ["logs:read"]},
                headers={"X-Requested-With": "XMLHttpRequest"},
            )
        assert created.status_code in (200, 201)
        raw_token = created.json()["raw_token"]

        async with self._client(create_app()) as ac:
            ok = await ac.get("/openapi.json", headers={"Authorization": f"Bearer {raw_token}"})
            lower = await ac.get("/openapi.json", headers={"Authorization": f"bearer {raw_token}"})
            bad = await ac.get("/openapi.json", headers={"Authorization": "Bearer ls_live_bogus"})
            docs_with_token = await ac.get("/docs", headers={"Authorization": f"Bearer {raw_token}"})
        assert ok.status_code == 200 and "paths" in ok.json()
        assert lower.status_code == 200
        assert bad.status_code == 401
        # The docs pages themselves are for the web login only
        assert docs_with_token.status_code == 302

    @pytest.mark.asyncio
    async def test_invalid_token_is_not_rescued_by_the_session_cookie(self, docs_env):
        async with self._client(create_app(), logged_in=True) as ac:
            res = await ac.get("/openapi.json", headers={"Authorization": "Bearer ls_live_bogus"})
        assert res.status_code == 401

    @pytest.mark.asyncio
    async def test_docs_turned_off_stay_off_with_a_session(self, docs_env, monkeypatch):
        monkeypatch.setenv("ENABLE_API_DOCS", "false")
        async with self._client(create_app(), logged_in=True) as ac:
            docs = await ac.get("/docs")
            redoc = await ac.get("/redoc")
            spec = await ac.get("/openapi.json")
        assert "SwaggerUIBundle" not in docs.text
        assert redoc.headers.get("location") != "/docs"
        assert spec.status_code == 404 or "application/json" not in spec.headers.get("content-type", "")
        for res in (docs, redoc, spec):
            assert "'sha256-" not in res.headers.get("Content-Security-Policy", "")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", DOCS_ASSET_FILES)
    async def test_docs_assets_are_served_after_a_build(self, docs_env, name, tmp_path, monkeypatch):
        app = _built_frontend_app(tmp_path / "static", monkeypatch)
        asset = tmp_path / "static" / "docs-assets" / name
        async with self._client(app) as ac:
            res = await ac.get(f"/docs-assets/{name}")
        assert res.status_code == 200
        expected = "text/css" if name.endswith(".css") else "javascript"
        assert expected in res.headers["content-type"]
        assert len(res.content) == asset.stat().st_size

    def test_docs_packages_are_pinned_dev_dependencies(self):
        import json

        package = json.loads((REPO_ROOT / "frontend" / "package.json").read_text())
        lock = json.loads((REPO_ROOT / "frontend" / "package-lock.json").read_text())
        assert package["devDependencies"]["swagger-ui-dist"]
        assert lock["packages"]["node_modules/swagger-ui-dist"]["version"]
        vite_config = (REPO_ROOT / "frontend" / "vite.config.ts").read_text()
        for name in DOCS_ASSET_FILES:
            assert name in vite_config, name
