# /// script
# requires-python = ">=3.9"
# dependencies = [
#     "pyyaml",
# ]
# ///
"""Tests for quick_validate.py, focused on portability checks (agent-vendor paths,
dangling local references, host-specific home dirs) plus regression guards for the
pre-existing spec rules."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import quick_validate  # noqa: E402


def make_skill(root, name, body="", frontmatter_extra="", extra_files=None):
    skill = root / name
    (skill / "evals").mkdir(parents=True)
    frontmatter = f"---\nname: {name}\ndescription: \"Test fixture. Use when validating the validator.\"\n{frontmatter_extra}---\n\n"
    (skill / "SKILL.md").write_text(frontmatter + body)
    evals = {"skill_name": name, "evals": [
        {"id": i, "prompt": f"fixture prompt {i}", "expected_output": "ok", "files": []}
        for i in range(1, 4)
    ]}
    (skill / "evals" / "evals.json").write_text(json.dumps(evals))
    for rel_path, content in (extra_files or {}).items():
        target = skill / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    return skill


def has_warning(warnings, *needles):
    return any(all(n.lower() in w.lower() for n in needles) for w in warnings)


class RegressionGuards(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_clean_skill_passes(self):
        skill = make_skill(self.root, "clean-skill", body="Do the thing.\n")
        valid, message, warnings = quick_validate.validate_skill(skill)
        self.assertTrue(valid, message)

    def test_name_directory_mismatch_still_fails(self):
        skill = make_skill(self.root, "other-name", body="x\n")
        (skill / "SKILL.md").write_text(
            (skill / "SKILL.md").read_text().replace("name: other-name", "name: yet-another"))
        valid, message, _ = quick_validate.validate_skill(skill)
        self.assertFalse(valid)
        self.assertIn("does not match directory name", message)

    def test_directory_mention_without_filename_not_flagged(self):
        body = "Put templates under assets/templates/ and helpers under scripts/ as needed.\n"
        skill = make_skill(self.root, "dir-mentions", body=body)
        valid, _, warnings = quick_validate.validate_skill(skill)
        self.assertTrue(valid)
        self.assertFalse(has_warning(warnings, "dangling"), f"{warnings}")


class VendorPathChecks(unittest.TestCase):
    """Agent-vendor install paths (~/.claude/skills etc.) are hard errors unless the
    skill opts out via metadata: vendor-path-check: exempt (e.g. compatibility tables)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_vendor_path_in_body_is_hard_error(self):
        body = "After provisioning run:\n\nsudo bash ~/.claude/skills/scripts/server-audit.sh\n"
        skill = make_skill(self.root, "vendor-body", body=body)
        valid, message, _ = quick_validate.validate_skill(skill)
        self.assertFalse(valid, "expected hard error for vendor install path in SKILL.md")
        self.assertIn(".claude", message)

    def test_vendor_path_in_reference_file_is_hard_error(self):
        skill = make_skill(
            self.root,
            "vendor-ref",
            extra_files={"references/steps.md": "## 10. Install\n\ncd ~/.claude/skills && ls\n"},
        )
        valid, message, _ = quick_validate.validate_skill(skill)
        self.assertFalse(valid, "expected hard error for vendor install path in references/")
        self.assertIn(".claude", message)

    def test_vendor_path_exempt_via_metadata_passes(self):
        extra = 'metadata:\n  author: test\n  vendor-path-check: exempt\n'
        body = "| Claude Code | `~/.claude/skills/<name>/` |\n"
        skill = make_skill(self.root, "vendor-exempt", body=body, frontmatter_extra=extra)
        valid, message, warnings = quick_validate.validate_skill(skill)
        self.assertTrue(valid, message)
        self.assertFalse(has_warning(warnings, ".claude"), f"{warnings}")


class ExtendedVendorChecks(unittest.TestCase):
    """The vendor set covers the major agent CLIs (Claude Code, Windsurf, Codex,
    OpenCode, Cursor, Gemini CLI), not just two; brand prose alone is NOT a path."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_cursor_rules_path_is_hard_error(self):
        body = "Copy the rules into `.cursor/rules/project.md` first.\n"
        skill = make_skill(self.root, "ext-cursor", body=body)
        valid, message, _ = quick_validate.validate_skill(skill)
        self.assertFalse(valid, "expected hard error for .cursor/rules path")
        self.assertIn(".cursor/rules", message)

    def test_codex_system_skills_path_is_hard_error(self):
        skill = make_skill(
            self.root,
            "ext-codex",
            extra_files={"references/install.md": "System skills live in /etc/codex/skills/.\n"},
        )
        valid, message, _ = quick_validate.validate_skill(skill)
        self.assertFalse(valid, "expected hard error for /etc/codex/skills path")
        self.assertIn("codex/skills", message)

    def test_gemini_md_instruction_file_is_hard_error(self):
        body = "Some CLIs look for a GEMINI.md at the repo root.\n"
        skill = make_skill(self.root, "ext-gemini-md", body=body)
        valid, message, _ = quick_validate.validate_skill(skill)
        self.assertFalse(valid, "expected hard error for GEMINI.md mention")
        self.assertIn("GEMINI.MD", message.upper())

    def test_opencode_config_path_is_hard_error(self):
        body = "The CLI reads `~/.config/opencode/config.json`.\n"
        skill = make_skill(self.root, "ext-opencode", body=body)
        valid, message, _ = quick_validate.validate_skill(skill)
        self.assertFalse(valid, "expected hard error for .config/opencode path")
        self.assertIn(".config/opencode", message)

    def test_claude_md_instruction_file_is_hard_error(self):
        skill = make_skill(
            self.root,
            "ext-claude-md",
            extra_files={"references/notes.md": "It also honors a CLAUDE.md file.\n"},
        )
        valid, message, _ = quick_validate.validate_skill(skill)
        self.assertFalse(valid, "expected hard error for CLAUDE.md mention")
        self.assertIn("CLAUDE.MD", message.upper())

    def test_vendor_neutral_prose_is_not_flagged(self):
        body = (
            "- Codex CLI supports skills in an open directory layout.\n"
            "- Windsurf Cascade limits tool calls per prompt.\n"
            "- Listing works via the `opencode-skill-list` command.\n"
        )
        skill = make_skill(self.root, "ext-prose", body=body)
        valid, message, warnings = quick_validate.validate_skill(skill)
        self.assertTrue(valid, f"vendor-neutral prose must not fail: {message}")

    def test_exempt_covers_extended_set(self):
        extra = 'metadata:\n  author: test\n  vendor-path-check: exempt\n'
        body = (
            "| Codex | `/etc/codex/skills/<name>/` |\n"
            "| Cursor | `.cursor/rules/<name>.md` |\n"
            "| OpenCode | `~/.config/opencode/skills/` |\n"
        )
        skill = make_skill(self.root, "ext-exempt", body=body, frontmatter_extra=extra)
        valid, message, _ = quick_validate.validate_skill(skill)
        self.assertTrue(valid, f"exemption must cover extended vendor set: {message}")


class DanglingReferenceChecks(unittest.TestCase):
    """Local references (references/..., assets/... with a filename, scripts/<file>)
    mentioned in any skill markdown must resolve inside the skill directory."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_dangling_reference_warns(self):
        body = "See [the guide](references/missing-guide.md) for details.\n"
        skill = make_skill(self.root, "dangling-ref", body=body)
        valid, _, warnings = quick_validate.validate_skill(skill)
        self.assertTrue(valid)
        self.assertTrue(
            has_warning(warnings, "references/missing-guide.md"),
            f"expected dangling-reference warning, got: {warnings}",
        )

    def test_existing_reference_produces_no_dangling_warning(self):
        body = "See [the guide](references/guide.md) for details.\n"
        skill = make_skill(
            self.root, "good-ref", body=body,
            extra_files={"references/guide.md": "# Guide\ncontent\n"},
        )
        valid, message, warnings = quick_validate.validate_skill(skill)
        self.assertTrue(valid, message)
        self.assertFalse(has_warning(warnings, "dangling"), f"{warnings}")

    def test_dangling_script_reference_warns(self):
        body = "Run scripts/rotate_pdf.py to rotate.\n"
        skill = make_skill(self.root, "dangling-script", body=body)
        valid, _, warnings = quick_validate.validate_skill(skill)
        self.assertTrue(valid)
        self.assertTrue(
            has_warning(warnings, "scripts/rotate_pdf.py"),
            f"expected dangling-script warning, got: {warnings}",
        )

    def test_template_paths_with_placeholders_are_skipped(self):
        body = "Copy assets/frontend-template/<name>/ to the project root.\n"
        skill = make_skill(self.root, "tpl-skip", body=body)
        valid, _, warnings = quick_validate.validate_skill(skill)
        self.assertTrue(valid)
        self.assertFalse(has_warning(warnings, "dangling"), f"{warnings}")


class HostIdentityChecks(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_home_dir_path_advisory(self):
        body = "Backups live in /home/administrator/backups/mysql/\n"
        skill = make_skill(self.root, "host-home", body=body)
        valid, _, warnings = quick_validate.validate_skill(skill)
        self.assertTrue(valid)
        self.assertTrue(
            has_warning(warnings, "/home/administrator"),
            f"expected host-identity advisory, got: {warnings}",
        )

    def test_windows_user_path_advisory(self):
        body = "Install the helper to C:\\Users\\jcaven\\tools\n"
        skill = make_skill(self.root, "win-host", body=body)
        valid, _, warnings = quick_validate.validate_skill(skill)
        self.assertTrue(valid)
        self.assertTrue(
            has_warning(warnings, "C:\\"),
            f"expected Windows host-path advisory, got: {warnings}",
        )


class WindsurfAndStrictChecks(unittest.TestCase):
    """The .windsurf branch of the vendor set is hard, and --strict promotes
    advisories to failures while plain mode still passes them."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.validator = Path(__file__).resolve().parents[1] / "scripts" / "quick_validate.py"

    def tearDown(self):
        self._tmp.cleanup()

    def test_windsurf_path_is_hard_error(self):
        body = "Copy the skill into ~/.windsurf/skills to install it.\n"
        skill = make_skill(self.root, "wf-branch", body=body)
        valid, message, _ = quick_validate.validate_skill(skill)
        self.assertFalse(valid, "expected hard error for .windsurf/ install path")
        self.assertIn(".windsurf", str(message))

    def test_strict_cli_fails_on_advisory_warnings(self):
        body = "Backups live in /home/administrator/backups/mysql/\n"
        skill = make_skill(self.root, "strict-skill", body=body)
        proc = subprocess.run(
            [sys.executable, str(self.validator), "--strict", str(skill)],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(proc.returncode, 1, f"stdout={proc.stdout}\nstderr={proc.stderr}")

    def test_plain_cli_passes_despite_advisories(self):
        body = "Backups live in /home/administrator/backups/mysql/\n"
        skill = make_skill(self.root, "lax-skill", body=body)
        proc = subprocess.run(
            [sys.executable, str(self.validator), str(skill)],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(proc.returncode, 0, f"stdout={proc.stdout}\nstderr={proc.stderr}")


class TriggerPlacement(unittest.TestCase):
    """Trigger phrase must sit inside the short-window harness budget (~57 chars)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    @staticmethod
    def set_description(skill, text):
        path = skill / "SKILL.md"
        content = (path).read_text().replace(
            'description: "Test fixture. Use when validating the validator."',
            f'description: "{text}"',
        )
        path.write_text(content)

    def test_buried_trigger_warns_but_still_valid(self):
        skill = make_skill(self.root, "buried-trigger", body="Review the diff.\n")
        self.set_description(
            skill,
            "Reviews GitHub pull requests and pre-push branch diffs, preparing actionable findings. Use when asked to review a PR.",
        )
        valid, message, warnings = quick_validate.validate_skill(skill)
        self.assertTrue(valid, message)
        self.assertTrue(
            has_warning(warnings, "trigger phrase starts at char"),
            f"expected trigger-placement advisory: {warnings}",
        )

    def test_trigger_first_description_has_no_placement_warning(self):
        skill = make_skill(self.root, "lead-trigger", body="Review the diff.\n")
        self.set_description(
            skill,
            "Use when reviewing a PR or pre-push branch diff; produces findings and comment drafts.",
        )
        valid, message, warnings = quick_validate.validate_skill(skill)
        self.assertTrue(valid, message)
        self.assertFalse(has_warning(warnings, "trigger phrase starts at char"), f"{warnings}")


if __name__ == "__main__":
    unittest.main()
