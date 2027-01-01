from tests.agent.compaction.test_summary_snowball_properties import _compressor
from agent.compaction.skills import carried_sections
import pytest


def users(*texts):
    return [dict(role="user", content=t) for t in texts]


@pytest.mark.parametrize("repeat", [True, False])
@pytest.mark.parametrize("fallback", [True, False])
def test_opening(repeat, fallback):
    c = _compressor(rewrite_only=True)
    a, b = "Keep all notes local.", "Publish the notes."
    first = c._generate_summary(users(a, b, a if repeat else "Look at notes."))
    following = users("Check headings.")
    second = (c._build_static_fallback_summary(following, reason="test") if fallback
              else c._generate_summary(following))
    before, after = [[q.text for q in carried_sections(s).quotes] for s in (first, second)]
    print("OPENING", repeat, fallback, before, after)
    assert after[-1] == a and b not in after


def test_fallback_to_fallback_keeps_newer_order_and_original_opening():
    from agent.compaction.skills import static_fallback_quote_section

    c = _compressor(rewrite_only=True)
    a, b = "Keep all notes local.", "Publish the notes."
    first = c._build_static_fallback_summary(users(a, b, a), reason="first")
    c._previous_summary = first
    second = c._build_static_fallback_summary(users("Check headings."), reason="second")
    carried = carried_sections(second)
    assert [q.text for q in carried.quotes] == ["Check headings.", a, b]
    assert carried.opening is not None and carried.opening.text == a
    handed = carried_sections(static_fallback_quote_section(second))
    assert handed.opening is not None and handed.opening.text == a
    assert [q.text for q in handed.quotes] == ["Check headings.", a, b]
