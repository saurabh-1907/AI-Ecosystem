from __future__ import annotations

import shutil
from pathlib import Path

from brain import compiler, loader
from brain.cli import main


def _build(root: Path):
    return compiler.build(loader.load(root))


def test_check_clean_after_compile(compiled: Path):
    assert compiler.check(compiled, _build(compiled)) == []


def test_hand_edit_is_detected_and_protected(compiled: Path):
    target = compiled / ".claude/settings.json"
    target.write_text(target.read_text().replace("sonnet", "opus"))
    problems = compiler.check(compiled, _build(compiled))
    assert any("hand-edited" in p and ".claude/settings.json" in p for p in problems)
    rep = compiler.write(compiled, _build(compiled))
    assert rep.conflicts and "hand-edited" in rep.conflicts[0]
    rep = compiler.write(compiled, _build(compiled), force=True)
    assert not rep.conflicts and compiler.check(compiled, _build(compiled)) == []


def test_unmanaged_file_is_not_clobbered(platform: Path):
    (platform / "CLAUDE.md").write_text("my hand-written notes\n")
    rep = compiler.write(platform, _build(platform))
    assert any("not managed" in c for c in rep.conflicts)
    assert (platform / "CLAUDE.md").read_text() == "my hand-written notes\n"


def test_removed_skill_orphans_are_cleaned(compiled: Path):
    shutil.rmtree(compiled / ".brain/skills/release-notes")
    result = _build(compiled)
    assert any("orphaned" in p for p in compiler.check(compiled, result))
    rep = compiler.write(compiled, result)
    assert ".claude/skills/release-notes/SKILL.md" in rep.removed
    assert not (compiled / ".claude/skills/release-notes").exists()
    assert compiler.check(compiled, _build(compiled)) == []


def test_policy_change_changes_digest(compiled: Path):
    before = _build(compiled).digest
    pol = compiled / ".brain/policy.yaml"
    pol.write_text(pol.read_text().replace("production database", "prod db"))
    after = _build(compiled).digest
    assert before != after  # harnesses that fingerprint hooks (Codex, Gemini) re-prompt for trust


def test_cli_compile_check_matrix(platform: Path, capsys):
    assert main(["--root", str(platform), "compile"]) == 0
    assert main(["--root", str(platform), "check"]) == 0
    assert main(["--root", str(platform), "matrix"]) == 0
    out = capsys.readouterr().out
    assert "| `pre_tool` |" in out and "`BeforeTool`" in out and "`preToolUse`" in out
    assert main(["--root", str(platform), "report"]) == 0


def test_cli_init_scaffold_compiles(tmp_path: Path):
    assert main(["--root", str(tmp_path), "init", "--name", "demo"]) == 0
    assert main(["--root", str(tmp_path), "compile"]) == 0
    assert (tmp_path / "AGENTS.md").is_file() and (tmp_path / ".codex/hooks.json").is_file()
    assert main(["--root", str(tmp_path), "check"]) == 0
