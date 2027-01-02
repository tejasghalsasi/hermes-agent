"""#170111: the advertised memory schema must reject schema-legal-but-runtime-invalid patch ops."""
from __future__ import annotations

import json

import pytest
from jsonschema import Draft202012Validator

from tools import schema_sanitizer
from tools.memory_tool import MEMORY_SCHEMA


def _operations_items(schema=None):
    params = (schema or MEMORY_SCHEMA)["parameters"]
    return params["properties"]["operations"]["items"]


def _valid(op):
    return not list(Draft202012Validator(MEMORY_SCHEMA["parameters"]).iter_errors(
        {"target": "memory", "operations": [op]}))


@pytest.mark.parametrize("op", [
    {"action": "patch", "old_text": "alpha"},                  # issue's exact strict-mode payload
    {"action": "patch", "content": "beta"},                    # missing old_text
    {"action": "patch", "old_text": "alpha", "content": "   "},  # blank content
    {"action": "add"},                                         # missing content
    {"action": "remove"},                                      # missing old_text
    {"action": "remove", "old_text": "alpha", "content": "x"},  # meaningless content on remove
])
def test_schema_rejects_ops_the_runtime_validator_rejects(op):
    assert not _valid(op), f"runtime rejects but schema accepts: {op}"


@pytest.mark.parametrize("op", [
    {"action": "add", "content": "alpha fact"},
    {"action": "patch", "old_text": "alpha", "content": "beta"},
    {"action": "remove", "old_text": "alpha"},
])
def test_schema_accepts_every_documented_op(op):
    assert _valid(op), op


def test_schema_uses_nested_closed_branches_without_top_level_combinators():
    params = MEMORY_SCHEMA["parameters"]
    assert not ({"anyOf", "oneOf", "allOf", "enum", "not"} & set(params))
    items = _operations_items()
    branches = items.get("anyOf") or []
    assert len(branches) == 3
    assert all(branch.get("type") == "object" and branch.get("additionalProperties") is False for branch in branches)
    for branch in branches:
        assert branch["required"][0] == "action"
        assert len(branch["properties"]["action"]["enum"]) == 1


def test_schema_survives_sanitizer_with_branches_intact():
    tools = [{"type": "function", "function": {"name": "memory", "description": "m", "parameters": MEMORY_SCHEMA["parameters"]}}]
    sanitized = schema_sanitizer.sanitize_tool_schemas(tools)[0]["function"]["parameters"]
    assert not ({"anyOf", "oneOf", "allOf", "enum", "not"} & set(sanitized))
    items = sanitized["properties"]["operations"]["items"]
    assert len(items.get("anyOf") or []) == 3
    for bad in ({"action": "patch", "old_text": "alpha"}, {"action": "add"}, {"action": "remove"}):
        assert list(Draft202012Validator(sanitized).iter_errors({"target": "memory", "operations": [bad]}))
