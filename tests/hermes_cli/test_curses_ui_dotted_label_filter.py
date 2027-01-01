"""Filtering a menu label whose lowercase form is longer than the label itself (U+0130).

``_fuzzy_score`` matches against ``label.lower()`` while ``_score_positions`` asked
``_is_boundary`` to index the original label with those lower-space positions.  For a
capital dotted İ (lowercases to ``i`` + U+0307) a match after the expansion indexes past
the end of the label and raises ``IndexError`` (issue #181280).
"""

import pytest

from hermes_cli.curses_ui import _filter_indices, _fuzzy_score


@pytest.mark.parametrize("label", ["İa", "Ia", "İstanbul", "Istanbul"])
def test_dotted_label_filter_does_not_raise(label):
    assert _filter_indices([label, "zzz"], label[-1]) == [0]


def test_dotted_label_scores_like_ascii_equivalent():
    assert _fuzzy_score("İstanbul", "l") is not None
    assert _fuzzy_score("İa", "a") is not None
    # A label whose lowercase form keeps its length still gets the camelCase boundary bonus.
    assert _fuzzy_score("gpt-4o", "gpt") > _fuzzy_score("gpt-4o", "g4o")
