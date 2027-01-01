"""The assistant anchor prices each tail row a bounded number of times (#181213).

``_assistant_anchored_cut`` tries visible reply anchors earliest first. A candidate rejected for
an over-ceiling span must not re-price the whole remaining ``[new_cut, cut)`` span, or a long
tool-heavy single reply turns the planner quadratic. Pinned on the reporter's transcript: the
price-call count stays linear in the transcript length and the chosen cut is unchanged.
"""

from __future__ import annotations

from unittest.mock import patch

from agent.compaction._cut_planner import plan_compaction_cut
from agent.compaction.context_compressor import ContextCompressor


def _compressor():
    with patch("agent.compaction.context_compressor.get_model_context_length", return_value=128_000):
        cc = ContextCompressor(
            model="test/model",
            threshold_percent=0.75,
            protect_first_n=3,
            protect_last_n=20,
            quiet_mode=True,
        )
        _ = cc.context_length
    cc.tail_token_budget = 10_000
    return cc


def _transcript(steps: int):
    rows = [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "ok"},
        {"role": "user", "content": "investigate"},
    ]
    for i in range(steps):
        call = {"id": f"c{i}", "type": "function", "function": {"name": "lookup", "arguments": "{}"}}
        rows += [
            {"role": "assistant", "content": f"step {i}", "tool_calls": [call]},
            {"role": "tool", "tool_call_id": call["id"], "content": "0:" + "a" * 300},
        ]
    rows += [{"role": "assistant", "content": "done"}, {"role": "user", "content": "CURRENT"}]
    return rows


def test_anchored_cut_prices_stay_linear_in_a_long_tool_reply():
    cc = _compressor()
    rows = _transcript(1000)
    price = cc._tail_row_pricer(rows)
    calls: list[int] = []
    fact = plan_compaction_cut(rows, cc.policy, price=lambda i: calls.append(i) or price(i), head_end=3)
    assert fact.tail_start == 1503
    assert len(calls) <= 4 * len(rows)
