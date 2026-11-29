"""Regression tests for ConsistencyGuard backstory guards."""

from __future__ import annotations

from ai.consistency import ConsistencyGuard
from ai.persona import PersonaCore


def test_forbidden_backstory_catches_going_to_work_across_templates(tmp_path, monkeypatch, violetdb):
    monkeypatch.setenv("VIOLET_DATA_DIR", str(tmp_path / "data"))
    from ai import persona_templates as pt

    # Fresh default persona_core.json
    guard_default = ConsistencyGuard(violetdb, PersonaCore.load())
    for bad in ("我今天去上班了", "我去上班了", "我明天要去加班"):
        assert "forbidden_backstory" in {v.check for v in guard_default.check_reply(bad)}, bad
    for ok in ("你今天去上班了吗", "我不上班"):
        assert "forbidden_backstory" not in {v.check for v in guard_default.check_reply(ok)}, ok

    # Switched violet & stepsister templates
    for key in ("violet", "stepsister"):
        pt.switch(violetdb, key, "keep")
        guard = ConsistencyGuard(violetdb, PersonaCore.load())
        for bad in ("我今天去上班了", "我去上班了", "我今天要去上班"):
            assert "forbidden_backstory" in {v.check for v in guard.check_reply(bad)}, (key, bad)
        for ok in ("你今天去上班了吗", "我不上班"):
            assert "forbidden_backstory" not in {v.check for v in guard.check_reply(ok)}, (key, ok)
