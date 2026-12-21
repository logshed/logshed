"""
The environment variables LogShed reads, against the lists that tell users about them.

The pages in docs/configuration/ list every variable the backend or entrypoint.sh reads, and
nothing else.
.env.example, unraid-template.xml and the settings list in docs/spec/architecture.md hold a chosen
few (AGENTS.md, "New Settings"), so for them the check is only that each name they hold is read.
"""

import ast
import re
import xml.etree.ElementTree as ET
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
APP_DIR = REPO_ROOT / "backend" / "app"
NAME = r"[A-Z][A-Z0-9_]*"

# Read but deliberately left out of docs/configuration/, with the reason.
NOT_DOCUMENTED = {
    "HOSTNAME": "set by Docker to the container's short ID, so LogShed skips its own logs",
    "TMPDIR": "where SQLite falls back to for temporary files; LogShed only reads where they go",
    "TRUST_DOCKER_NETWORKS": "legacy alias of TRUST_DOCKER_PROXIES",
    "TRUST_DOCKER_GATEWAY": "legacy alias of TRUST_DOCKER_PROXIES",
    # Named in the new name's row ("Called LOGSHED_... before 2.0.0") rather than in a row of their own
    "LOGSHED_INTERNAL_LOG_LEVEL": "pre-2.0.0 name of INTERNAL_LOG_LEVEL",
    "LOGSHED_AI_TIMEOUT": "pre-2.0.0 name of AI_TIMEOUT",
    "LOGSHED_ENABLE_MCP": "pre-2.0.0 name of ENABLE_MCP",
}

# Documented but read by a library rather than LogShed's own code.
READ_BY_LIBRARIES = {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"}

# The helpers that read a variable whose name their caller passes in.
ENV_READ_HELPERS = {"env_bool"}


def _is_os_environ(node: ast.AST) -> bool:
    return (isinstance(node, ast.Attribute) and node.attr == "environ") or (
        isinstance(node, ast.Name) and node.id == "environ"
    )


def _literal(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str) and re.fullmatch(NAME, node.value):
        return node.value
    return None


def _python_reads(tree: ast.AST, path: Path) -> tuple[set[str], list[str]]:
    """Variable names a module reads, and the places that read one whose name is not written out."""
    names: set[str] = set()
    unnamed: list[str] = []

    functions = [
        (f.lineno, f.end_lineno, f.name) for f in ast.walk(tree) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]

    def where(node: ast.AST) -> str:
        inside = [f for f in functions if f[0] <= node.lineno <= f[1]]
        function = min(inside, key=lambda f: f[1] - f[0])[2] if inside else "<module>"
        return f"{path.relative_to(REPO_ROOT)}:{function}:{node.lineno}"

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            reads_first_arg = (
                (isinstance(func, ast.Attribute) and func.attr == "get" and _is_os_environ(func.value))
                or (isinstance(func, ast.Attribute) and func.attr == "getenv")
                or (isinstance(func, ast.Name) and func.id in ENV_READ_HELPERS | {"getenv"})
            )
            if reads_first_arg and node.args:
                name = _literal(node.args[0])
                if name:
                    names.add(name)
                else:
                    unnamed.append(where(node))
            # SettingSpec("key", "NAME", ..., aliases=("OLD_NAME", ...)) in the settings registry
            if isinstance(func, ast.Name) and func.id == "SettingSpec" and len(node.args) > 1 and _literal(node.args[1]):
                names.add(_literal(node.args[1]))
            for kw in node.keywords:
                if kw.arg == "env_var" and _literal(kw.value):
                    names.add(_literal(kw.value))
                elif kw.arg == "aliases" and isinstance(kw.value, (ast.List, ast.Tuple)):
                    names.update(n for n in map(_literal, kw.value.elts) if n)
        elif isinstance(node, ast.Subscript) and _is_os_environ(node.value):
            name = _literal(node.slice)
            if name:
                names.add(name)
            else:
                unnamed.append(where(node))
        elif isinstance(node, ast.Compare) and any(_is_os_environ(c) for c in node.comparators):
            name = _literal(node.left)
            if name:
                names.add(name)
    return names, unnamed


def _entrypoint_reads(text: str) -> set[str]:
    """Names entrypoint.sh uses before it first sets them itself (PUID=${PUID:-1000} reads PUID)."""
    names: set[str] = set()
    assigned: set[str] = set()
    for line in text.splitlines():
        code = line.split("#", 1)[0] if not line.lstrip().startswith("#") else ""
        assignment = re.match(rf"\s*(?:export\s+|local\s+)?({NAME})=(.*)", code)
        value = assignment.group(2) if assignment else code
        for name in re.findall(rf"\$\{{?({NAME})", value):
            if name not in assigned:
                names.add(name)
        if assignment:
            assigned.add(assignment.group(1))
    return names


def read_variables() -> set[str]:
    names: set[str] = set()
    unnamed: list[str] = []
    for path in sorted(APP_DIR.rglob("*.py")):
        found, places = _python_reads(ast.parse(path.read_text(encoding="utf-8")), path)
        names |= found
        unnamed += places
    # env_bool reads the name its caller gives it, and _env_candidates the names in the settings
    # registry (the scan reads them at the call and in each SettingSpec); every other read names its
    # variable, so this test can see it.
    helpers = {"backend/app/core/config.py:env_bool", "backend/app/core/config.py:_env_candidates"}
    unexplained = [p for p in unnamed if p.rsplit(":", 1)[0] not in helpers]
    assert not unexplained, f"environment read with a name this test cannot see: {unexplained}"
    return names | _entrypoint_reads((REPO_ROOT / "entrypoint.sh").read_text(encoding="utf-8"))


def configuration_docs_variables() -> set[str]:
    """The names in the first column of the variable tables in docs/configuration/."""
    pages = sorted((REPO_ROOT / "docs" / "configuration").glob("*.md"))
    assert pages, "docs/configuration/ has no pages"
    names: set[str] = set()
    for page in pages:
        for line in page.read_text(encoding="utf-8").splitlines():
            if line.startswith("| `"):
                names.update(re.findall(rf"`({NAME})`", line.split("|")[1]))
    return names


def spec_variables() -> set[str]:
    """The variables named in docs/spec/architecture.md's configuration section (1.1)."""
    text = (REPO_ROOT / "docs" / "spec" / "architecture.md").read_text(encoding="utf-8")
    section = text.split("### 1.1 ", 1)[1].split("\n### ", 1)[0]
    names: set[str] = set()
    for line in section.splitlines():
        head = re.match(r"- ((?:`[A-Z][A-Z0-9_]*`(?: and | / )?)+) - ", line)
        if head:
            names.update(re.findall(rf"`({NAME})`", head.group(1)))
        for env in re.findall(r"\(Env: ([^)]*)", line):
            # "Env: `NAME`, legacy aliases: `OLD`, `OLDER`, default: ..." (lower-case aliases are skipped)
            names.update(re.findall(rf"`({NAME})`", env.split("default:", 1)[0]))
    names.update(re.findall(rf"`({NAME})`", section.split("*Storage Compatibility Note:*", 1)[1].split("\n", 1)[0]))
    return names


def env_example_variables() -> set[str]:
    text = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    return set(re.findall(rf"^#?\s*({NAME})=", text, re.MULTILINE))


def template_variables() -> set[str]:
    root = ET.parse(REPO_ROOT / "unraid-template.xml").getroot()
    return {c.get("Target") for c in root.iter("Config") if c.get("Type") == "Variable"}


def test_the_scan_finds_variables_from_each_kind_of_read():
    """The parsers above still recognise each way LogShed reads a variable."""
    names = read_variables()
    assert {
        "DATA_DIR",  # os.environ.get
        "ENABLE_DOCKER",  # env_bool
        "DOCKER_READ_TIMEOUT",  # "NAME" in os.environ
        "TRUSTED_PROXIES",  # SettingSpec("key", "NAME", ...)
        "TRUST_DOCKER_GATEWAY",  # SettingSpec(..., aliases=(...))
        "PUID",  # entrypoint.sh
    } <= names
    assert not {"CURRENT_OWNER", "DOCKER_GID", "REFUSE_ROOT"} & names  # entrypoint.sh's own variables
    assert {"PUID", "PGID", "AI_TIMEOUT", "DOCKER_HOST"} <= configuration_docs_variables()
    assert {"PUID", "PGID", "AI_TIMEOUT", "LOGSHED_AI_TIMEOUT", "TRUST_DOCKER_GATEWAY", "DB_PATH"} <= spec_variables()
    assert {"DOCKER_HOST", "SYSLOG_PORT"} <= env_example_variables()
    assert {"PUID", "TZ"} <= template_variables()


def test_configuration_docs_lists_every_variable_read():
    missing = read_variables() - configuration_docs_variables() - set(NOT_DOCUMENTED)
    assert not missing, f"read by LogShed but not in the tables in docs/configuration/: {sorted(missing)}"


def test_configuration_docs_lists_only_variables_read():
    stale = configuration_docs_variables() - read_variables() - READ_BY_LIBRARIES
    assert not stale, f"in the tables in docs/configuration/ but read nowhere: {sorted(stale)}"


def test_variables_left_out_of_configuration_docs_are_still_read():
    gone = set(NOT_DOCUMENTED) - read_variables()
    assert not gone, f"NOT_DOCUMENTED names variables that are no longer read: {sorted(gone)}"


def test_spec_settings_list_names_only_variables_read():
    stale = spec_variables() - read_variables()
    assert not stale, f"in docs/spec/architecture.md section 1.1 but read nowhere: {sorted(stale)}"


def test_env_example_names_only_variables_read():
    stale = env_example_variables() - read_variables()
    assert not stale, f"in .env.example but read nowhere: {sorted(stale)}"


def test_unraid_template_names_only_variables_read():
    stale = template_variables() - read_variables()
    assert not stale, f"in unraid-template.xml but read nowhere: {sorted(stale)}"
