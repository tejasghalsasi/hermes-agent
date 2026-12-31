"""A prompt attachment block that omits ``ResourceLink.name`` reaches the agent instead of failing
the whole ``session/prompt`` request with ``Invalid params`` (#181008)."""

from __future__ import annotations

import pytest

from acp import schema
from acp.agent.router import build_agent_router

PARAMS = {
    "sessionId": "s1",
    "prompt": [
        {"type": "text", "text": "hello"},
        {"type": "resource_link", "uri": r"C:\tmp\attachment-001.zip"},
    ],
}


class _StubAgent:
    def __init__(self):
        self.prompts = []

    async def prompt(self, prompt, session_id, **kwargs):
        self.prompts.append((prompt, session_id))
        return schema.PromptResponse(stop_reason="end_turn")


@pytest.mark.asyncio
async def test_prompt_with_unnamed_resource_link_reaches_the_agent():
    from acp_adapter.prompt_tolerance import install_lenient_prompt_blocks

    install_lenient_prompt_blocks()
    agent = _StubAgent()
    router = build_agent_router(agent)
    response = await router("session/prompt", PARAMS, False)
    assert response.stop_reason == "end_turn"
    ((prompt, session_id),) = agent.prompts
    assert session_id == "s1"
    block = prompt[1]
    assert isinstance(block, schema.ResourceContentBlock)
    assert block.name is None
    assert block.uri == r"C:\tmp\attachment-001.zip"


def test_unnamed_resource_link_renders_from_its_uri(tmp_path):
    from acp_adapter.content import _content_blocks_to_openai_user_content
    from acp_adapter.prompt_tolerance import install_lenient_prompt_blocks

    install_lenient_prompt_blocks()
    notes = tmp_path / "notes.txt"
    notes.write_text("hello", encoding="utf-8")
    content = _content_blocks_to_openai_user_content([
        schema.TextContentBlock(type="text", text="look"),
        schema.ResourceContentBlock(type="resource_link", uri=notes.as_uri()),
    ])
    assert isinstance(content, str)
    assert "[Attached file: notes.txt]" in content
    assert f"URI: {notes.as_uri()}" in content
    assert content.endswith("hello")
