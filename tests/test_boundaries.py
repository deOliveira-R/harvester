"""H0 acceptance criteria 2 and 3: no Grimoire imports, no secrets in tracked config."""

import ast
import json
import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PACKAGE = REPO / "harvester"

# Values that are clearly placeholders, not real keys or tokens.
PLACEHOLDER = re.compile(r"^(|replace-with-.*|<.*>|changeme|example.*|x+|\$\{.*\})$", re.IGNORECASE)
SECRET_KEY_NAME = re.compile(r"(api_?key|apikey|inst_?token|insttoken|token|secret|password)", re.IGNORECASE)


def _python_files():
    return sorted(PACKAGE.rglob("*.py"))


def _imported_modules(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            yield node.module


def test_package_has_modules():
    assert _python_files(), "harvester/ package is empty"


def test_no_module_imports_grimoire():
    offenders = [
        "%s imports %s" % (path.relative_to(REPO), module)
        for path in _python_files()
        for module in _imported_modules(path)
        if module == "grimoire" or module.startswith("grimoire.")
    ]
    assert not offenders, offenders


def test_contracts_package_is_the_only_grimoire_import():
    """grimoire_contracts (D33, H2) is allowed: it is the contract, not Grimoire's code."""
    contract_users = {
        str(path.relative_to(REPO))
        for path in _python_files()
        for module in _imported_modules(path)
        if module.split(".")[0] == "grimoire_contracts"
    }
    assert {"harvester/core/c1_client.py", "harvester/core/pool.py"} <= contract_users


def _tracked_config_files():
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=REPO, capture_output=True, text=True, check=True,
    ).stdout.split()
    suffixes = {".json", ".toml", ".yaml", ".yml", ".ini", ".cfg", ".env", ".example"}
    return [REPO / p for p in out if Path(p).suffix in suffixes or Path(p).name.startswith(".env")]


def _secret_pairs(value, key=""):
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _secret_pairs(v, str(k))
    elif isinstance(value, list):
        for v in value:
            yield from _secret_pairs(v, key)
    elif isinstance(value, str) and SECRET_KEY_NAME.search(key):
        yield key, value


def _env_pairs(text):
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.removeprefix("export ").split("=", 1)
            if SECRET_KEY_NAME.search(k):
                yield k.strip(), v.strip().strip("'\"")


def test_no_config_file_contains_a_real_secret():
    offenders = []
    for path in _tracked_config_files():
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if path.suffix == ".json":
            pairs = _secret_pairs(json.loads(text))
        else:
            pairs = _env_pairs(text)
        for key, value in pairs:
            if not PLACEHOLDER.match(value):
                offenders.append("%s: %s is not a placeholder" % (path.relative_to(REPO), key))
    assert not offenders, offenders


def test_secret_scan_catches_a_real_looking_key(tmp_path):
    # Guard against the scanner silently passing everything.
    pairs = list(_secret_pairs({"apikey": "0123456789abcdef0123456789abcdef"}))
    assert pairs and not PLACEHOLDER.match(pairs[0][1])
    assert PLACEHOLDER.match("replace-with-your-elsevier-api-key")
