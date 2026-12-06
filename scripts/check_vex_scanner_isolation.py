#!/usr/bin/env python3
"""Static guard: no vulnerability scanner may consume a VEX record without a reviewed change.

Every GitHub workflow (and composite action) is parsed as YAML and checked per step, so a scanner argument on a
shell continuation line, a folded scalar, a YAML alias, a step ``with:`` input or a job/workflow ``env`` entry is
seen together with the rest of its step. Only two named evidence steps in the isolated Alpine candidate workflow
may mention VEX at all; they are pinned by content hash, may only run the binder/validator, and may not invoke a
scanner, write runner environment/output files, copy files or redirect output. Scanner configuration files that
Grype or Trivy load implicitly must not carry VEX or an ignore entry for the reviewed CVE.

Shell inspection joins quoted fragments and resolves simple literal assignments without executing commands.
Computed shell expressions and externally supplied values still require review at the repository boundary.
"""
from __future__ import annotations

import argparse
import json
import re
import shlex
import sys
from pathlib import Path
from typing import Any, Iterable, Iterator

import yaml

CVE = "CVE-2026-119586"
EVIDENCE_WORKFLOW = "kraken-alpine-runtime-candidate.yml"
EVIDENCE_STEPS = (
    "Record whether the CVE-2026-119586 VEX record binds this exact image",
    "Bind a draft CVE-2026-119586 VEX record to this exact scanned image",
)
CANDIDATE_SCANNER_STEPS = (
    "Scan the exact candidate with Trivy",
    "Scan the exact candidate with Grype",
    "Generate the exact-image software bill of materials",
)
# Reviewed copies of the five steps above; any edit to them must update this file in the same change.
PINNED_STEPS_FILE = "docs/security/vex/pinned-candidate-workflow-steps.json"
VEX_TOKEN = re.compile(r"vex|" + re.escape(CVE), re.IGNORECASE)
BENIGN_VEX_REFS = re.compile(r"tests/test_\w*vex\w*\.py|scripts/check_vex_scanner_isolation\.py")
SCANNER_TOKEN = re.compile(r"trivy|grype|anchore|syft|scan-action", re.IGNORECASE)
BENIGN_SCANNER_REFS = re.compile(
    r"steps\.grype-scan\.outputs\.sarif|GRYPE_SARIF|grype\.sarif|trivy\.json|trivy-results[\w.${}\[\] -]*\.sarif"
    r"|install_pinned_trivy\.sh|nija-trivy-scan\.log|trivy-scan-diagnostics|category: '?(?:trivy|grype)-",
    re.IGNORECASE,
)
FORBIDDEN_IN_EVIDENCE = re.compile(
    r"GITHUB_ENV|GITHUB_PATH|GITHUB_OUTPUT|GITHUB_STEP_SUMMARY|\.grype|trivy\.ya?ml|\.trivyignore|attest|cosign"
    r"|\boras\b|docker\s+(?:push|tag|build|buildx|cp|import|load|commit)|(?<![\w-])(?:cp|mv|ln|tee|install|rsync"
    r"|dd|curl|wget|eval|source)(?![\w-])",
    re.IGNORECASE,
)
# " --option value" pairs; a value never contains whitespace or an unquoted '"', so matching is linear.
_OPTIONS = r'(?: --[a-z-]+ (?:"[^"]*"|[^\s"]+))+'
ALLOWED_EVIDENCE_COMMANDS = (
    re.compile(r'python3 -I -S scripts/bind_vex_to_image\.py --template docs/security/vex/CVE-2026-119586\.openvex'
               r'\.json' + _OPTIONS),
    re.compile(r'docker export "\$container" \| python3 -I -S scripts/validate_vex_image_binding\.py'
               + _OPTIONS + r' \|\| status=\$\?'),
    re.compile(r"jq -e --arg image \"\$SCAN_IMAGE_ID\" '[^']*' \"[\w$/.-]+vex-[\w-]*binding\.json\" >/dev/null"),
    re.compile(r'echo "vex_[a-z_]+_exit=\$status"'),
)
IMPLICIT_SCANNER_CONFIGS = (
    ".grype.yaml", ".grype.yml", ".grype/config.yaml", ".grype/config.yml", "grype.yaml", "grype.yml",
    ".trivy.yaml", ".trivy.yml", "trivy.yaml", "trivy.yml", ".trivyignore", ".trivyignore.yaml",
    ".trivyignore.yml",
)
VEX_DOC_DIR = "docs/security/vex/"
_VARIABLE = re.compile(r"\$\{([A-Za-z_]\w*)\}|\$([A-Za-z_]\w*)")
_LITERAL_ASSIGNMENT = re.compile(r"(?P<name>[A-Za-z_]\w*)=(?P<value>[A-Za-z0-9_.:/-]*)$")


class _UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader that refuses duplicate mapping keys, so a second ``run:`` cannot hide behind the first."""


def _construct_unique(loader: _UniqueKeyLoader, node: yaml.MappingNode, deep: bool = False) -> dict:
    loader.flatten_mapping(node)
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if not isinstance(key, (str, int, bool, float, type(None))) or key in result:
            raise yaml.constructor.ConstructorError(None, None, "duplicate or unsupported key", node.start_mark)
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


_UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique)


def mentions_vex(text: str) -> bool:
    """VEX token outside the guard's own file names and the VEX test file names (which consume no VEX)."""
    return bool(VEX_TOKEN.search(BENIGN_VEX_REFS.sub("", text)))


def canonical(obj: Any) -> str:
    """Stable JSON text of a parsed YAML node (aliases already expanded)."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def load_pins(root: Path) -> dict:
    """Reviewed step copies keyed by step name ({} when the file is missing or malformed)."""
    try:
        pins = json.loads((root / PINNED_STEPS_FILE).read_text())
    except (OSError, ValueError):
        return {}
    return pins if isinstance(pins, dict) else {}


def strip_comments(script: str) -> str:
    """Drop whole-line shell comments (they never execute)."""
    return "\n".join(ln for ln in script.splitlines() if not ln.strip().startswith("#"))


def logical_commands(script: str) -> list[str]:
    """Shell commands with backslash continuations and open single/double-quoted spans joined, whitespace
    collapsed, blank and comment lines dropped."""
    commands, pending = [], ""
    for line in strip_comments(script).splitlines():
        pending = f"{pending} {line.strip()}" if pending else line.strip()
        if pending.endswith("\\"):
            pending = pending[:-1]
            continue
        bare = re.sub(r"\\.", "", pending)
        if bare.count("'") % 2 or re.sub(r"'[^']*'", "", bare).count('"') % 2:
            continue
        if pending:
            commands.append(re.sub(r"\s+", " ", pending).strip())
        pending = ""
    if pending:
        commands.append(re.sub(r"\s+", " ", pending).strip())
    return commands


def _executable(step: dict) -> dict:
    """The step without its display name and with comment lines removed from ``run``."""
    out = {k: v for k, v in step.items() if k != "name"}
    if "run" in out:
        out["run"] = strip_comments(str(out["run"]))
    return out


def _steps(doc: dict) -> Iterator[tuple[str, int, dict]]:
    jobs = doc.get("jobs") if isinstance(doc.get("jobs"), dict) else {}
    for job_id, job in jobs.items():
        for index, step in enumerate((job or {}).get("steps") or []):
            yield str(job_id), index, step if isinstance(step, dict) else {"_invalid": step}
    runs = doc.get("runs")
    if isinstance(runs, dict):
        for index, step in enumerate(runs.get("steps") or []):
            yield "composite", index, step if isinstance(step, dict) else {"_invalid": step}


def _invokes_scanner(text: str) -> bool:
    return bool(SCANNER_TOKEN.search(BENIGN_SCANNER_REFS.sub("", text)))


def normalized_shell(script: str, environment: dict | None = None) -> str:
    """Recover literal shell words and simple variables for inspection, without evaluating shell code."""
    values = {key: value for key, value in (environment or {}).items()
              if isinstance(value, str) and "$" not in value}
    commands = []
    for command in logical_commands(script):
        try:
            words = shlex.shlex(command, posix=True, punctuation_chars=True)
            words.whitespace_split = True
            tokens = list(words)
        except ValueError:
            commands.append(command)
            continue
        for token in tokens:
            assignment = _LITERAL_ASSIGNMENT.fullmatch(token)
            if assignment:
                values[assignment["name"]] = assignment["value"]
            else:
                commands.append(_VARIABLE.sub(
                    lambda match: values.get(match[1] or match[2], match[0]), token
                ))
    return " ".join(commands)


def _evidence_step_violations(where: str, step: dict) -> list[str]:
    out = []
    if set(step) - {"name", "id", "if", "env", "run"}:
        out.append(f"{where}: evidence step has keys beyond name/id/if/env/run: {sorted(set(step))}")
    if _invokes_scanner(canonical(_executable(step))):
        out.append(f"{where}: evidence step references a scanner")
    hit = FORBIDDEN_IN_EVIDENCE.search(strip_comments(str(step.get("run", ""))))
    if hit:
        out.append(f"{where}: evidence step uses forbidden construct {hit.group(0)!r}")
    for key in (step.get("env") or {}):
        if VEX_TOKEN.search(str(key)) or SCANNER_TOKEN.search(str(key)):
            out.append(f"{where}: evidence step sets env {key!r}")
    for command in logical_commands(str(step.get("run", ""))):
        if re.search(r"(?<![0-9&])>(?!/dev/null)|\$\(\s*(?:cat|<)|;|&&", command.replace("2>&1", "")) and (
                VEX_TOKEN.search(command)):
            out.append(f"{where}: evidence command chains or redirects: {command[:120]}")
        if VEX_TOKEN.search(command) and not any(p.fullmatch(command) for p in ALLOWED_EVIDENCE_COMMANDS):
            out.append(f"{where}: VEX command is not an allowed binder/validator invocation: {command[:120]}")
    return out


def _scanner_step_violations(where: str, step: dict) -> list[str]:
    out = []
    uses = str(step.get("uses", ""))
    if uses.startswith("anchore/scan-action"):
        with_ = step.get("with") or {}
        if with_.get("fail-build") is not True:
            out.append(f"{where}: Grype fail-build is not true")
        if with_.get("severity-cutoff", "high") not in ("negligible", "low", "medium", "high"):
            out.append(f"{where}: Grype severity cutoff above high")
        if set(with_) - {"image", "fail-build", "severity-cutoff", "cache-db", "output-format", "path", "by-cve"}:
            out.append(f"{where}: Grype step has unreviewed inputs {sorted(set(with_))}")
    if step.get("continue-on-error", False) is not False:
        out.append(f"{where}: scanner step must propagate failures")
    return out


def workflow_violations(name: str, text: str, evidence_workflow: bool, pins: dict | None = None) -> list[str]:
    """Per-step VEX/scanner isolation violations for one workflow or composite action."""
    pins = pins or {}
    loader = _UniqueKeyLoader(text)
    try:
        doc = loader.get_single_data()
    except yaml.YAMLError as exc:
        return [f"{name}: unparseable YAML ({type(exc).__name__})"]
    finally:
        loader.dispose()
    if not isinstance(doc, dict):
        return [f"{name}: not a mapping"]
    out = []
    for scope in [k for k in doc if k not in ("jobs", "runs")]:
        value = canonical(doc.get(scope) or {})
        if scope is True or scope == "on":
            value = value.replace('"docs/security/vex/**"', '""')
        if mentions_vex(value):
            out.append(f"{name}: workflow-level {scope} mentions VEX")
    runs = doc.get("runs")
    if isinstance(runs, dict) and mentions_vex(canonical({k: v for k, v in runs.items() if k != "steps"})):
        out.append(f"{name}: composite metadata mentions VEX")
    for job_id, job in (doc.get("jobs") or {}).items():
        for scope in ("env", "defaults", "container", "services", "with"):
            if mentions_vex(canonical((job or {}).get(scope) or {})):
                out.append(f"{name}:{job_id}: job-level {scope} mentions VEX")
        if (job or {}).get("uses") and mentions_vex(canonical(job)):
            out.append(f"{name}:{job_id}: reusable-workflow call mentions VEX")
    seen: dict[str, int] = {}
    scanner_jobs: set[str] = set()
    for job_id, index, step in _steps(doc):
        where = f"{name}:{job_id}[{index}] {step.get('name', '')!s}"
        text_ = canonical(step)
        job = (doc.get("jobs") or {}).get(job_id) or {}
        environment = {}
        for scope in (doc, job, step):
            if isinstance(scope.get("env"), dict):
                environment.update(scope["env"])
        shell = normalized_shell(str(step.get("run", "")), environment)
        is_candidate_job = evidence_workflow and job_id == "candidate"
        step_name = str(step.get("name", ""))
        if re.search(r"(?:GITHUB_ENV|GITHUB_PATH)", str(step.get("run", ""))) and re.search(
                r"GRYPE|TRIVY|SYFT", str(step.get("run", "")), re.IGNORECASE):
            out.append(f"{where}: writes scanner settings to the runner environment")
        is_evidence = is_candidate_job and step_name in EVIDENCE_STEPS
        if is_evidence:
            seen[step_name] = seen.get(step_name, 0) + 1
            out.extend(_evidence_step_violations(where, step))
            if canonical(step) != canonical(pins.get(step_name)):
                out.append(f"{where}: evidence step changed from {PINNED_STEPS_FILE}; review and re-pin")
        elif mentions_vex(text_) or mentions_vex(shell):
            out.append(f"{where}: VEX referenced outside the two pinned evidence steps")
        if _invokes_scanner(canonical(_executable(step))) or _invokes_scanner(shell):
            scanner_jobs.add(job_id)
            out.extend(_scanner_step_violations(where, step))
            if is_candidate_job and step_name in CANDIDATE_SCANNER_STEPS:
                seen[step_name] = seen.get(step_name, 0) + 1
                if canonical(step) != canonical(pins.get(step_name)):
                    out.append(f"{where}: candidate scanner step changed from {PINNED_STEPS_FILE}; review")
            elif is_candidate_job:
                out.append(f"{where}: unpinned scanner step in the candidate workflow")
    for job_id, job in (doc.get("jobs") or {}).items():
        if str(job_id) in scanner_jobs and (job or {}).get("continue-on-error", False) is not False:
            out.append(f"{name}:{job_id}: scanner job must propagate failures")
    if evidence_workflow:
        for required in (*EVIDENCE_STEPS, *CANDIDATE_SCANNER_STEPS):
            if seen.get(required, 0) != 1:
                out.append(f"{name}: step {required!r} must appear exactly once (found {seen.get(required, 0)})")
    return out


def config_violations(root: Path, extra_files: Iterable[str] = ()) -> list[str]:
    """Implicitly loaded scanner configs and stray VEX documents."""
    out = []
    for rel in IMPLICIT_SCANNER_CONFIGS:
        path = root / rel
        if path.is_file():
            text = path.read_text(errors="replace")
            if VEX_TOKEN.search(text):
                out.append(f"{rel}: implicitly loaded scanner config mentions VEX or {CVE}")
    for path in [*root.glob("*vex*"), *root.glob(".github/**/*vex*"), *root.glob("scripts/*vex*"),
                 *(root / f for f in extra_files)]:
        rel = path.relative_to(root).as_posix()
        if path.is_file() and rel.endswith((".json", ".yaml", ".yml")) and not rel.startswith(VEX_DOC_DIR):
            out.append(f"{rel}: VEX-like document outside {VEX_DOC_DIR}")
    for script in sorted({*(root / "scripts").rglob("*.sh"), *(root / ".github").rglob("*.sh")}):
        text = script.read_text(errors="replace")
        shell = normalized_shell(text)
        if (_invokes_scanner(text) or _invokes_scanner(shell)) and (
                VEX_TOKEN.search(text) or VEX_TOKEN.search(shell)):
            out.append(f"{script.relative_to(root).as_posix()}: scanner wrapper mentions VEX")
    return out


def violations(root: Path) -> list[str]:
    """All violations for a repository root."""
    out = []
    pins = load_pins(root)
    if sorted(pins) != sorted((*EVIDENCE_STEPS, *CANDIDATE_SCANNER_STEPS)):
        out.append(f"{PINNED_STEPS_FILE}: missing, malformed or not exactly the five reviewed steps")
    files = sorted([*(root / ".github/workflows").glob("*.y*ml"), *(root / ".github/actions").glob("**/action.y*ml")])
    for path in files:
        out.extend(workflow_violations(path.relative_to(root).as_posix(), path.read_text(),
                                       path.name == EVIDENCE_WORKFLOW and path.parent.name == "workflows", pins))
    if not (root / ".github/workflows" / EVIDENCE_WORKFLOW).is_file():
        out.append(f"{EVIDENCE_WORKFLOW} missing")
    return out + config_violations(root)


def main(argv: list[str] | None = None) -> int:
    """CLI: print violations and exit 1 when any exist."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument("--print-pins", action="store_true", help="print the current five steps for review")
    args = parser.parse_args(argv)
    root = Path(args.root)
    if args.print_pins:
        doc = yaml.safe_load((root / ".github/workflows" / EVIDENCE_WORKFLOW).read_text())
        print(json.dumps({step["name"]: step for _job, _i, step in _steps(doc)
                          if step.get("name") in (*EVIDENCE_STEPS, *CANDIDATE_SCANNER_STEPS)}, indent=2))
        return 0
    found = violations(root)
    print(json.dumps({"violations": found, "ok": not found}, indent=2))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
