#!/usr/bin/env python3
# /// script
# requires-python = ">=3.9"
# dependencies = [
#     "pyyaml",
# ]
# ///
"""
Quick validation script for skills.

Hard errors (exit 1): spec violations in frontmatter, body size, evals, and
agent-vendor install paths (~/.claude/, .windsurf/) in any skill markdown.
Advisory warnings (non-fatal, exit 0): best-practice gaps, dangling local file
references, host-specific home directories.
Use --strict to fail on warnings.
"""

import json
import re
import sys
from pathlib import Path

import yaml

MAX_SKILL_NAME_LENGTH = 64
MAX_SKILL_BODY_LINES = 500
MAX_DESCRIPTION_LENGTH = 1024
MAX_COMPATIBILITY_LENGTH = 500

# Advisory (non-fatal) thresholds
ADVISORY_DESCRIPTION_LENGTH = 240
# Hermes-family agents render only the first ~60 chars of a description in their
# skill list; keep the trigger phrase inside that window.
ADVISORY_TRIGGER_WINDOW = 57
ADVISORY_BODY_LINES = 300
ADVISORY_CODE_FENCE_LINES = 120
ADVISORY_CODE_FENCE_LINES_NO_REFS = 60
ADVISORY_MIN_EVALS = 3
TRIGGER_PATTERNS = (
    "use when",
    "use this skill",
    "activate",
    "when the user",
    "when asked",
    "trigger",
)

# Portability checks: skills are portable folders; agent-vendor install paths and
# host-specific home dirs break cross-agent reuse. Covers the major agent CLIs —
# Claude Code, Windsurf, Codex, OpenCode, Cursor, Gemini CLI (paths + vendor
# instruction files). Brand prose alone is NOT flagged. Add new vendors here as needed.
VENDOR_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9])\.(?:claude|windsurf)/"
    r"|(?<![A-Za-z0-9])\.codex/(?:skills|config)"
    r"|\bcodex/skills/"
    r"|/\.config/opencode/"
    r"|(?<![A-Za-z0-9])\.cursor/(?:rules|agents|commands)\b"
    r"|\bGEMINI\.md\b"
    r"|(?<![A-Za-z0-9])\.gemini/"
    r"|\bCLAUDE\.md\b",
    re.IGNORECASE,
)
HOST_HOME_RE = re.compile(r"/home/[A-Za-z0-9._-]+/")
WIN_USER_RE = re.compile(r"\b[A-Z]:\\Users\\[A-Za-z0-9._-]+")
LOCAL_REF_RE = re.compile(r"(?<![\w/.])(?:references|assets|scripts)/[A-Za-z0-9._\-/$<>{}*]+")
VENDOR_EXEMPT_KEY = "vendor-path-check"


def count_code_fence_lines(body):
    """Count body lines inside fenced code blocks."""
    count = 0
    in_fence = False
    for line in body.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            count += 1
    return count


def advise_skill(skill_path, frontmatter, description, body, body_lines, evals):
    """Advisory best-practice checks. Returns a list of warning strings."""
    warnings = []

    if "metadata" not in frontmatter:
        warnings.append(
            "No `metadata` block — keep a consistent block on every skill in a catalog (e.g., author, version)"
        )
    if "license" not in frontmatter:
        warnings.append("No `license` field — set it (e.g., MIT) or reference a bundled license file")

    if len(description) > ADVISORY_DESCRIPTION_LENGTH:
        warnings.append(
            f"Description is {len(description)} chars — trim toward what the skill does + when to use it "
            f"(descriptions load at startup for every skill, and long ones are among the first "
            f"shortened in crowded agent skill lists; the whole collection shares an ~8k char listing budget)"
        )
    low_desc = description.lower()
    trigger_positions = [pos for pos in (low_desc.find(p) for p in TRIGGER_PATTERNS) if pos != -1]
    if not trigger_positions:
        warnings.append("Description has no 'when to use' trigger language (e.g., 'Use when ...')")
    elif min(trigger_positions) > ADVISORY_TRIGGER_WINDOW:
        warnings.append(
            f"Trigger phrase starts at char {min(trigger_positions)} — hermes-family agents only show "
            f"the first ~{ADVISORY_TRIGGER_WINDOW} chars of a description in their skill list; lead with it"
        )

    if body_lines > ADVISORY_BODY_LINES:
        warnings.append(
            f"SKILL.md body is {body_lines} lines — consider moving detailed content to references/ "
            f"(progressive disclosure)"
        )

    fence_lines = count_code_fence_lines(body)
    has_refs = (skill_path / "references").is_dir()
    if fence_lines > ADVISORY_CODE_FENCE_LINES or (
        fence_lines > ADVISORY_CODE_FENCE_LINES_NO_REFS and not has_refs
    ):
        warnings.append(
            f"Body is code-heavy ({fence_lines} code lines) — consider moving detailed examples to references/"
        )

    eval_count = len(evals.get("evals", []))
    if eval_count < ADVISORY_MIN_EVALS:
        warnings.append(f"Only {eval_count} eval case(s) — aim for 3-5 realistic prompts")

    return warnings


def check_vendor_paths(skill_path, exempt):
    """Hard errors: agent-vendor install paths in any skill markdown."""
    if exempt:
        return []
    errors = []
    for md_file in sorted(Path(skill_path).rglob("*.md")):
        rel = str(md_file.relative_to(skill_path))
        for lineno, line in enumerate(md_file.read_text().splitlines(), 1):
            if VENDOR_PATH_RE.search(line):
                snippet = " ".join(line.split())[:90]
                errors.append(
                    f"{rel}:{lineno}: agent-vendor install path ({snippet!r}) — keep skills "
                    "agent-agnostic; per-agent locations belong in an exempted compatibility table "
                    "(metadata: vendor-path-check: exempt)"
                )
    return errors


def find_dangling_local_refs(skill_path):
    """Advisory: references/...|assets/<file.ext>|scripts/<file> tokens must resolve
    inside the skill directory. Placeholder-bearing paths ($VAR, <name>, {x}) are skipped."""
    warnings = []
    for md_file in sorted(Path(skill_path).rglob("*.md")):
        rel = str(md_file.relative_to(skill_path))
        seen = set()
        for m in LOCAL_REF_RE.finditer(md_file.read_text()):
            token = m.group(0).rstrip("./")
            if not token or token in seen or re.search(r"[$<>{}*]", token):
                continue
            seen.add(token)
            top, last = token.split("/", 1)[0], token.rsplit("/", 1)[-1]
            if top in ("references", "assets") and "." not in last:
                continue
            if not (Path(skill_path) / token).exists():
                warnings.append(
                    f"{rel}: dangling local reference '{token}' — does not exist in this skill"
                )
    return warnings


def find_host_identity_refs(skill_path):
    """Advisory: literal /home/<user>/ or C:\\Users\\<name> paths leak host identity."""
    warnings = []
    for md_file in sorted(Path(skill_path).rglob("*.md")):
        rel = str(md_file.relative_to(skill_path))
        text = md_file.read_text()
        hits = sorted(set(HOST_HOME_RE.findall(text) + WIN_USER_RE.findall(text)))
        if hits:
            warnings.append(
                f"{rel}: host-specific user path(s) {hits[:4]} — use $HOME or a placeholder "
                "to keep the skill portable"
            )
    return warnings


def validate_skill(skill_path):
    """Validate a skill. Returns (valid, message, warnings)."""
    skill_path = Path(skill_path)

    skill_md = skill_path / "SKILL.md"
    if not skill_md.exists():
        return False, "SKILL.md not found", []

    content = skill_md.read_text()
    if not content.startswith("---"):
        return False, "No YAML frontmatter found", []

    match = re.match(r"^---\n(.*?)\n---", content, re.DOTALL)
    if not match:
        return False, "Invalid frontmatter format", []

    frontmatter_text = match.group(1)

    try:
        frontmatter = yaml.safe_load(frontmatter_text)
        if not isinstance(frontmatter, dict):
            return False, "Frontmatter must be a YAML dictionary", []
    except yaml.YAMLError as e:
        return False, f"Invalid YAML in frontmatter: {e}", []

    allowed_properties = {
        "name",
        "description",
        "license",
        "compatibility",
        "allowed-tools",
        "metadata",
    }

    unexpected_keys = set(frontmatter.keys()) - allowed_properties
    if unexpected_keys:
        allowed = ", ".join(sorted(allowed_properties))
        unexpected = ", ".join(sorted(unexpected_keys))
        return (
            False,
            f"Unexpected key(s) in SKILL.md frontmatter: {unexpected}. Allowed properties are: {allowed}",
            [],
        )

    if "name" not in frontmatter:
        return False, "Missing 'name' in frontmatter", []
    if "description" not in frontmatter:
        return False, "Missing 'description' in frontmatter", []

    name = frontmatter.get("name", "")
    if not isinstance(name, str):
        return False, f"Name must be a string, got {type(name).__name__}", []
    name = name.strip()
    if name:
        if not re.match(r"^[a-z0-9-]+$", name):
            return (
                False,
                f"Name '{name}' should be hyphen-case (lowercase letters, digits, and hyphens only)",
                [],
            )
        if name.startswith("-") or name.endswith("-") or "--" in name:
            return (
                False,
                f"Name '{name}' cannot start/end with hyphen or contain consecutive hyphens",
                [],
            )
        if len(name) > MAX_SKILL_NAME_LENGTH:
            return (
                False,
                f"Name is too long ({len(name)} characters). "
                f"Maximum is {MAX_SKILL_NAME_LENGTH} characters.",
                [],
            )

    # Name must match directory name
    dir_name = skill_path.name
    if name and name != dir_name:
        return False, f"Name '{name}' does not match directory name '{dir_name}'", []

    description = frontmatter.get("description", "")
    if not isinstance(description, str):
        return False, f"Description must be a string, got {type(description).__name__}", []
    description = description.strip()
    if not description:
        return False, "Description must not be empty", []
    if "<" in description or ">" in description:
        return False, "Description cannot contain angle brackets (< or >)", []
    if len(description) > MAX_DESCRIPTION_LENGTH:
        return (
            False,
            f"Description is too long ({len(description)} characters). Maximum is {MAX_DESCRIPTION_LENGTH} characters.",
            [],
        )

    compatibility = frontmatter.get("compatibility")
    if compatibility is not None:
        if not isinstance(compatibility, str):
            return False, f"Compatibility must be a string, got {type(compatibility).__name__}", []
        compatibility = compatibility.strip()
        if not compatibility:
            return False, "Compatibility must not be empty", []
        if len(compatibility) > MAX_COMPATIBILITY_LENGTH:
            return (
                False,
                f"Compatibility is too long ({len(compatibility)} characters). "
                f"Maximum is {MAX_COMPATIBILITY_LENGTH} characters.",
                [],
            )

    metadata = frontmatter.get("metadata", None)
    if metadata is not None:
        if not isinstance(metadata, dict):
            return (
                False,
                f"Metadata must be a mapping of string keys to string values, got {type(metadata).__name__}",
                [],
            )
        for key, value in metadata.items():
            if not isinstance(key, str) or not isinstance(value, str):
                return (
                    False,
                    f"Metadata must be a mapping of string keys to string values "
                    f"(got key {key!r} -> {value!r})",
                    [],
                )
        version_value = metadata.get("version")
        if version_value is not None and not re.fullmatch(r"\d+\.\d+\.\d+", version_value):
            return (
                False,
                f"metadata.version '{version_value}' must be a strict semantic "
                f"version x.y.z string (e.g. \"1.0.0\"); two-part values like 1.0 "
                f"are rejected by catalog validators",
                [],
            )

    vendor_exempt = (
        isinstance(metadata, dict)
        and str(metadata.get(VENDOR_EXEMPT_KEY, "")).lower() == "exempt"
    )
    vendor_errors = check_vendor_paths(skill_path, vendor_exempt)
    if vendor_errors:
        return False, "; ".join(vendor_errors[:5]), []

    # SKILL.md body must be under MAX_SKILL_BODY_LINES
    body = content[match.end():]
    body_lines = len(body.splitlines())
    if body_lines > MAX_SKILL_BODY_LINES:
        return (
            False,
            f"SKILL.md body is {body_lines} lines. Maximum is {MAX_SKILL_BODY_LINES} lines.",
            [],
        )

    # evals/evals.json must exist and parse
    evals_json = skill_path / "evals" / "evals.json"
    if not evals_json.exists():
        return False, "evals/evals.json not found", []
    try:
        evals = json.loads(evals_json.read_text())
    except (json.JSONDecodeError, OSError) as e:
        return False, f"evals/evals.json is not valid JSON: {e}", []
    if not isinstance(evals, dict) or not isinstance(evals.get("evals"), list):
        return False, "evals/evals.json must be a JSON object with an 'evals' array", []

    warnings = advise_skill(skill_path, frontmatter, description, body, body_lines, evals)
    warnings.extend(find_dangling_local_refs(skill_path))
    warnings.extend(find_host_identity_refs(skill_path))
    return True, "Skill is valid!", warnings


if __name__ == "__main__":
    argv = sys.argv[1:]
    strict = "--strict" in argv
    args = [a for a in argv if a != "--strict"]
    if len(args) != 1:
        print("Usage: python quick_validate.py <skill_directory> [--strict]")
        sys.exit(1)

    valid, message, warnings = validate_skill(args[0])
    print(message)
    for warning in warnings:
        print(f"  [warn] {warning}")
    if not valid:
        sys.exit(1)
    sys.exit(1 if strict and warnings else 0)
