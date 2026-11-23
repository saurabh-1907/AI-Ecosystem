from __future__ import annotations

from pathlib import Path

from brain import loader


def test_example_loads_with_inheritance(platform: Path):
    b = loader.load(platform)
    assert not b.errors, [str(d) for d in b.errors]
    assert b.name == "acme-platform"
    # org skill inherited, local skills added
    assert {"incident-postmortem", "code-review", "db-migration", "release-notes"} <= set(b.skills)
    assert b.skills["incident-postmortem"].origin == "acme-org"
    assert b.skills["code-review"].origin == "local"
    # org instructions come first, then local
    assert b.instructions[0].origin == "acme-org"
    assert b.instructions[-1].origin == "local"
    # profiles inherited from the org brain
    assert {"smart", "deep", "fast", "local"} <= set(b.profiles)
    assert b.default_profile == "smart"
    # memories from both brains
    assert {m.origin for m in b.memories} == {"acme-org", "local"}


def test_org_policy_is_locked_and_merged(platform: Path):
    b = loader.load(platform)
    reasons = [r.reason for r in b.policy.shell_deny]
    assert any("force-push" in r for r in reasons)  # org
    assert any("production database" in r for r in reasons)  # repo
    org_rules = [r for r in b.policy.shell_deny if "force-push" in r.reason]
    assert all(r.locked for r in org_rules)
    assert b.policy.fail_closed is True
    assert ".env" in b.policy.protected_paths
    assert "migrations/applied/**" in b.policy.readonly_paths
    assert b.policy.mcp_allow == ["github", "postgres-readonly"]


def test_invalid_definitions_are_reported(platform: Path):
    bad = platform / ".brain" / "skills" / "Bad_Name"
    bad.mkdir()
    (bad / "SKILL.md").write_text("---\nname: Bad_Name\ndescription: x\n---\nbody\n")
    (platform / ".brain" / "agents" / "pinned.md").write_text(
        "---\nname: pinned\ndescription: pins a vendor model\nmodel: gpt-6.2-sol\ntools: [read, teleport]\n---\nDo things.\n"
    )
    b = loader.load(platform)
    messages = " | ".join(d.message for d in b.errors)
    assert "invalid skill name" in messages
    assert "never pin vendor model ids" in messages
    assert "unknown capability 'teleport'" in messages


def test_skill_name_must_match_directory(platform: Path):
    d = platform / ".brain" / "skills" / "alpha"
    d.mkdir()
    (d / "SKILL.md").write_text("---\nname: beta\ndescription: mismatch\n---\nbody\n")
    b = loader.load(platform)
    assert any("must match its directory" in d.message for d in b.errors)


def test_find_root_walks_up(platform: Path):
    sub = platform / "services" / "api"
    sub.mkdir(parents=True)
    assert loader.find_root(sub) == platform.resolve()


def test_extends_cycle_detected(tmp_path: Path):
    for name, other in (("a", "../b"), ("b", "../a")):
        (tmp_path / name / ".brain").mkdir(parents=True)
        (tmp_path / name / ".brain" / "brain.yaml").write_text(f"name: {name}\nextends: [{other}]\n")
    b = loader.load(tmp_path / "a")
    assert any("cycle" in d.message for d in b.diagnostics)
