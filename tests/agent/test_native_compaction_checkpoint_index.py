"""Transferred native-compaction checkpoints must not collide with the assistant row's
response-local call positions during Responses replay. Issue #181546."""
from agent.codex_responses_adapter import _chat_messages_to_responses_input
from agent.compaction.modes.native import _build_compacted_messages


def _tool_rows():
    calls = [{"id": f"call_{n}", "type": "function", "_codex_output_index": n,
              "function": {"name": "lookup", "arguments": "{}"}} for n in range(2)]
    rows = [{"role": "user", "content": "Check both"},
            {"role": "assistant", "content": "", "tool_calls": calls},
            *({"role": "tool", "tool_call_id": c["id"], "content": "ok"} for c in calls)]
    return rows, calls


def _call_pairs(history):
    wire = _chat_messages_to_responses_input(
        history, current_issuer_kind="codex_backend", native_compaction_eligible=True)
    return [(item["type"], item.get("call_id")) for item in wire if "call_id" in item]


def test_transferred_checkpoint_clears_its_response_index_and_keeps_the_batch():
    rows, _ = _tool_rows()
    checkpoint = {"type": "compaction", "encrypted_content": "opaque",
                  "_issuer_kind": "codex_backend", "_issuer_model": "gpt-6.3-astra",
                  "_codex_output_index": 1}

    history = _build_compacted_messages(rows, [checkpoint])

    stored = history[1]["codex_reasoning_items"]
    assert len(stored) == 1
    assert stored[0]["type"] == "compaction"
    assert stored[0]["encrypted_content"] == "opaque"
    assert stored[0]["_issuer_kind"] == "codex_backend"
    assert stored[0]["_issuer_model"] == "gpt-6.3-astra"

    assert _call_pairs(history) == [
        ("function_call", "call_0"),
        ("function_call", "call_1"),
        ("function_call_output", "call_0"),
        ("function_call_output", "call_1"),
    ]
    assert "_codex_output_index" not in stored[0]
    # The original trigger-response item keeps its own response-local position.
    assert checkpoint["_codex_output_index"] == 1


def test_multiple_transferred_checkpoints_keep_order_and_provenance():
    rows, _ = _tool_rows()
    first = {"type": "compaction", "encrypted_content": "cp-first",
             "_issuer_kind": "codex_backend", "_issuer_model": "gpt-6.3-astra",
             "_codex_output_index": 3}
    second = {"type": "compaction", "encrypted_content": "cp-second",
              "_issuer_kind": "openai_api", "_issuer_model": "gpt-5.2",
              "_codex_output_index": 0}

    history = _build_compacted_messages(rows, [first, second])
    stored = history[1]["codex_reasoning_items"]

    assert [item["encrypted_content"] for item in stored] == ["cp-first", "cp-second"]
    assert [item["_issuer_kind"] for item in stored] == ["codex_backend", "openai_api"]
    assert [item["_issuer_model"] for item in stored] == ["gpt-6.3-astra", "gpt-5.2"]
    assert all("_codex_output_index" not in item for item in stored)
    assert first["_codex_output_index"] == 3 and second["_codex_output_index"] == 0


def test_ordinary_response_replay_still_orders_by_output_position():
    calls = [
        {"id": "call_a", "type": "function", "_codex_output_index": 0,
         "function": {"name": "lookup", "arguments": "{}"}},
        {"id": "call_b", "type": "function", "_codex_output_index": 2,
         "function": {"name": "lookup", "arguments": "{}"}},
    ]
    rows = [
        {"role": "user", "content": "Check both"},
        {"role": "assistant", "content": "", "tool_calls": calls,
         "codex_reasoning_items": [
             {"type": "reasoning", "encrypted_content": "reasoning",
              "_issuer_kind": "codex_backend", "_codex_output_index": 1}
         ]},
        {"role": "tool", "tool_call_id": "call_a", "content": "ok"},
        {"role": "tool", "tool_call_id": "call_b", "content": "ok"},
    ]
    wire = _chat_messages_to_responses_input(
        rows, current_issuer_kind="codex_backend", native_compaction_eligible=False)
    assert [(item["type"], item.get("call_id")) for item in wire if item["type"] != "message"] == [
        ("function_call", "call_a"),
        ("reasoning", None),
        ("function_call", "call_b"),
        ("function_call_output", "call_a"),
        ("function_call_output", "call_b"),
    ]
