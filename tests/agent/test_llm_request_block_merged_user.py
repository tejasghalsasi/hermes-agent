"""llm_request BlockRequest after an unanswered user message must withhold the blocked stored row."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from agent.turn_context import PRE_LLM_BLOCK_WITHHELD_PROMPT
from persistence.conversation.messages import NewMessage
from persistence.conversation.sessions import NewSession
from persistence_assembly import open_persistence, profile_scope
from tests.fixtures.storage_read import conversation, transcript_rows

SECRET = "BLOCKED-SECRET-4242"
BLOCK_MSG = "Blocked by llm_request policy"


class _Provider(BaseHTTPRequestHandler):
    chat_requests: list = []

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))).decode())
        if "messages" in req:
            type(self).chat_requests.append(req)
        if req.get("stream") is True:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for delta, finish in (({"role": "assistant", "content": "MODEL-ANSWER"}, None), ({}, "stop")):
                chunk = {"id": "m", "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")
            return
        body = json.dumps({
            "id": "m", "usage": {"prompt_tokens": 10, "completion_tokens": 1, "total_tokens": 11},
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "MODEL-ANSWER"}, "finish_reason": "stop"}],
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a, **kw):
        pass


@pytest.fixture()
def provider_url():
    _Provider.chat_requests = []
    srv = HTTPServer(("127.0.0.1", 0), _Provider)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/v1"
    srv.shutdown()


def _agent(provider_url, store):
    from run_agent import AIAgent

    return AIAgent(
        api_key="test-key", base_url=provider_url, provider="openai-compat", model="test-model",
        max_iterations=4, enabled_toolsets=[], quiet_mode=True, skip_context_files=True,
        skip_memory=True, save_trajectories=False, platform="tui", session_db=store,
        persistence=store, session_id="s-block",
    )


def _middleware(blocked_contains=None):
    from hermes_cli.middleware import RequestBlocked

    def apply(payload, **ctx):
        if blocked_contains and blocked_contains in json.dumps(payload.get("messages", [])):
            raise RequestBlocked(BLOCK_MSG)
        return SimpleNamespace(payload=payload, original_payload=payload, trace=[])

    return apply


def test_llm_request_block_withholds_a_prompt_merged_with_an_unanswered_user(provider_url, tmp_path, monkeypatch):
    """A TUI/Desktop submit-time row merged into an earlier unanswered user row must still be
    rewritten to the withheld placeholder by message id, and the next provider request must never
    contain the blocked text."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    store = open_persistence(profile_scope(home=tmp_path), eager=True)
    try:
        store.sessions.create(NewSession(session_id="s-block", source="tui"))
        prior_id = store.messages.append("s-block", NewMessage(role="user", content="EARLIER-UNANSWERED"))
        history = conversation(store, "s-block")

        blocked_text = f"find {SECRET}"
        blocked_uid = "blocked-message-uid"
        blocked_id = store.messages.append(
            "s-block", NewMessage(role="user", content=blocked_text, message_uid=blocked_uid)
        )
        agent = _agent(provider_url, store)
        # TUI/Desktop write this row before the turn and stage the durable dict on the agent.
        agent._pending_cli_user_message = {
            "role": "user", "content": blocked_text, "_row_id": blocked_id,
            "message_uid": blocked_uid, "_db_persisted": True,
        }
        with patch("hermes_cli.middleware.apply_llm_request_middleware", side_effect=_middleware(SECRET)):
            result = agent.run_conversation(blocked_text, conversation_history=history, task_id="t")

        assert result["final_response"] == BLOCK_MSG and result["api_calls"] == 0
        assert _Provider.chat_requests == []

        rows = transcript_rows(store, "s-block")
        prior, blocked = [row for row in rows if row["role"] == "user"]
        assert prior["id"] == prior_id and prior["content"] == "EARLIER-UNANSWERED"
        assert blocked["id"] == blocked_id
        assert blocked["content"] == PRE_LLM_BLOCK_WITHHELD_PROMPT
        assert blocked["display_metadata"]["withheld_prompt"] == blocked_text

        follow_up = _agent(provider_url, store).run_conversation(
            "allowed follow up", conversation_history=conversation(store, "s-block"), task_id="t2"
        )
        assert follow_up["final_response"] == "MODEL-ANSWER"
        assert len(_Provider.chat_requests) == 1
        wire = json.dumps(_Provider.chat_requests[0]["messages"], ensure_ascii=False)
        assert SECRET not in wire
        assert PRE_LLM_BLOCK_WITHHELD_PROMPT in wire
        assert "EARLIER-UNANSWERED" in wire
    finally:
        store.close()
