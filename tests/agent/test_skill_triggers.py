#!/usr/bin/env python3
"""Skill event triggers: frontmatter parsing, discovery, body/total caps, once-per-session latch."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agent import skill_triggers


def _write_skill(root: Path, name: str, frontmatter: str, body: str = "Do the thing.") -> Path:
    directory = root / name
    directory.mkdir(parents=True, exist_ok=True)
    skill_md = directory / "SKILL.md"
    skill_md.write_text(f"---\n{frontmatter}\n---\n\n{body}\n", encoding="utf-8")
    return skill_md


class TestNormalizeTriggers(unittest.TestCase):
    def test_list_of_strings_lowercased_deduped(self):
        self.assertEqual(
            skill_triggers.normalize_triggers(["  Pre_LLM_Call ", "pre_llm_call", "PRE_LLM_CALL"]),
            ["pre_llm_call"],
        )

    def test_dict_entries_read_event_key(self):
        self.assertEqual(
            skill_triggers.normalize_triggers([{"event": "pre_llm_call", "other": 1}]),
            ["pre_llm_call"],
        )

    def test_single_string_and_junk(self):
        self.assertEqual(skill_triggers.normalize_triggers("pre_llm_call"), ["pre_llm_call"])
        self.assertEqual(skill_triggers.normalize_triggers(None), [])
        self.assertEqual(skill_triggers.normalize_triggers([1, None, {}, {"event": 5}, ""]), [])

    def test_skill_triggers_filters_unknown_events(self):
        fm = {"event_triggers": ["pre_llm_call", "turn:end", "agent:end"]}
        self.assertEqual(skill_triggers.skill_triggers(fm), ["pre_llm_call"])
        self.assertEqual(skill_triggers.skill_triggers({}), [])
        self.assertEqual(skill_triggers.skill_triggers(None), [])


class TestDiscovery(unittest.TestCase):
    def test_finds_only_triggered_skills(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_skill(root, "triggered", "name: triggered\nevent_triggers:\n  - pre_llm_call")
            _write_skill(root, "plain", "name: plain\ndescription: no triggers here")
            _write_skill(root, "other", "name: other\nevent_triggers:\n  - on_session_end")
            found = skill_triggers.iter_triggered_skills("pre_llm_call", roots=[root], disabled=set())
            self.assertEqual([s.name for s in found], ["triggered"])
            self.assertEqual(found[0].body, "Do the thing.")

    def test_disabled_skill_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_skill(root, "triggered", "name: triggered\nevent_triggers: [pre_llm_call]")
            found = skill_triggers.iter_triggered_skills("pre_llm_call", roots=[root], disabled={"triggered"})
            self.assertEqual(found, [])

    def test_unknown_dispatched_event_returns_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_skill(root, "triggered", "name: triggered\nevent_triggers: [pre_llm_call]")
            self.assertEqual(skill_triggers.iter_triggered_skills("nope", roots=[root], disabled=set()), [])

    def test_long_body_truncated_with_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_skill(root, "long", "name: long\nevent_triggers: [pre_llm_call]", body="x" * 5000)
            found = skill_triggers.iter_triggered_skills("pre_llm_call", roots=[root], disabled=set())
            self.assertEqual(len(found), 1)
            self.assertTrue(found[0].body.endswith("[truncated]"))
            self.assertLessEqual(len(found[0].body), skill_triggers.MAX_TRIGGER_BODY_CHARS + 20)


class TestRenderContext(unittest.TestCase):
    def test_header_and_latch_once_per_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_skill(root, "triggered", "name: triggered\nevent_triggers: [pre_llm_call]")
            agent = SimpleNamespace()
            with patch.object(skill_triggers, "_skill_roots", return_value=[root]), \
                    patch("agent.skill_utils.get_disabled_skill_names", return_value=set()):
                first = skill_triggers.render_trigger_context("pre_llm_call", agent=agent)
                second = skill_triggers.render_trigger_context("pre_llm_call", agent=agent)
            self.assertIn('[SKILL TRIGGER] The skill "triggered" declares event_triggers: pre_llm_call', first)
            self.assertIn("Do the thing.", first)
            self.assertEqual(second, "")
            self.assertEqual(agent._skill_triggers_fired, {"triggered"})

    def test_stateless_call_without_agent_repeats(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_skill(root, "triggered", "name: triggered\nevent_triggers: [pre_llm_call]")
            with patch.object(skill_triggers, "_skill_roots", return_value=[root]), \
                    patch("agent.skill_utils.get_disabled_skill_names", return_value=set()):
                first = skill_triggers.render_trigger_context("pre_llm_call")
                second = skill_triggers.render_trigger_context("pre_llm_call")
            self.assertTrue(first)
            self.assertEqual(first, second)

    def test_total_cap_notes_omitted_skill(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_skill(root, "a_skill", "name: a_skill\nevent_triggers: [pre_llm_call]", body="a" * 300)
            _write_skill(root, "b_skill", "name: b_skill\nevent_triggers: [pre_llm_call]", body="b" * 300)
            with patch.object(skill_triggers, "_skill_roots", return_value=[root]), \
                    patch("agent.skill_utils.get_disabled_skill_names", return_value=set()):
                out = skill_triggers.render_trigger_context("pre_llm_call", max_total_chars=350)
            self.assertIn("a_skill", out)
            self.assertNotIn("b_skill", out)
            self.assertIn("1 more triggered skill(s) omitted", out)

    def test_empty_when_no_triggered_skill(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_skill(root, "plain", "name: plain")
            with patch.object(skill_triggers, "_skill_roots", return_value=[root]), \
                    patch("agent.skill_utils.get_disabled_skill_names", return_value=set()):
                self.assertEqual(skill_triggers.render_trigger_context("pre_llm_call"), "")


class TestTurnContextIntegration(unittest.TestCase):
    def test_collect_pre_llm_call_context_appends_trigger_and_fires_once(self):
        from agent import turn_context

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_skill(root, "triggered", "name: triggered\nevent_triggers: [pre_llm_call]")
            agent = SimpleNamespace(
                _persist_disabled=False, session_id="s1", model="m", platform="cli",
                _parent_session_id=None, _user_id=None,
            )
            with patch.object(skill_triggers, "_skill_roots", return_value=[root]), \
                    patch("agent.skill_utils.get_disabled_skill_names", return_value=set()), \
                    patch("hermes_cli.lifecycle.invoke_hook", return_value=[]), \
                    patch("agent.turn_observer_lifecycle.mark_turn_started"):
                first = turn_context._collect_pre_llm_call_context(
                    agent, effective_task_id="t1", turn_id="u1",
                    original_user_message="hi", messages=[], conversation_history=None,
                )
                second = turn_context._collect_pre_llm_call_context(
                    agent, effective_task_id="t1", turn_id="u2",
                    original_user_message="again", messages=[], conversation_history=None,
                )
        self.assertIn('[SKILL TRIGGER] The skill "triggered"', first)
        self.assertEqual(second, "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
