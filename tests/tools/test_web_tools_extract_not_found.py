"""web_extract: 200-status English not-found pages must be errors, never cached; real docs stay accepted."""
from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest

from tools import web_tools_extract as wte

URL = "https://ai.google.dev/gemini-api/docs/no-such-page-hermes-test"

_FIRE_NOT_FOUND = (
    "Page Not Found\n\nWe couldn't find the page you were looking for. "
    "It may have been moved, removed, or the URL may be incorrect. "
    "Go to Google AI Studio home to continue exploring."
)
_PARALLEL_NOT_FOUND = (
    "Page Not Found\n\nThe page you requested could not be found. "
    "Check the URL or return to the documentation home page."
)

# Real pages that discuss 404/503, with enough body text that the short-page guard must spare them.
_REAL_PAGES = [
    ("MDN 404", "404 Not Found - HTTP | MDN",
     ("The HTTP 404 Not Found response status code indicates that the server cannot find the requested resource. "
      "Links that lead to a 404 page are often called broken or dead links and can be subject to link rot. ") * 5),
    ("MDN 503", "503 Service Unavailable - HTTP | MDN",
     ("The HTTP 503 Service Unavailable server error response code indicates that the server is not ready to handle "
      "the request. Common causes are a server that is down for maintenance or that is overloaded. ") * 5),
    ("Wikipedia HTTP 404", "HTTP 404 - Wikipedia",
     ("HTTP 404, 404 Not Found, 404, 404 Error, Page Not Found, File Not Found, or Server Not Found is a standard "
      "response code in the Hypertext Transfer Protocol indicating the server could not find the requested resource. ") * 5),
    ("Next.js not-found", "API Reference: not-found | Next.js",
     ("The not-found file allows you to render custom Not Found UI for a route segment. It is useful for catching "
      "errors thrown by the notFound function and rendering a fallback page with a 404 status code. ") * 5),
]


class _Provider:
    name = "stub"

    def __init__(self, entries):
        self._entries = entries

    async def extract(self, urls, format=None):
        return list(self._entries(urls))


@pytest.mark.parametrize(("provider", "text", "metadata"), [
    (
        "firecrawl",
        _FIRE_NOT_FOUND,
        {"statusCode": 200},
    ),
    (
        "parallel",
        _PARALLEL_NOT_FOUND,
        {},
    ),
])
def test_service_reported_not_found_page_is_error_and_not_cached(provider, text, metadata):
    def entries(urls):
        return [{
            "url": urls[0],
            "title": "Page Not Found | Google AI Studio",
            "content": text,
            "raw_content": text,
            "metadata": {"sourceURL": urls[0], "title": "Page Not Found | Google AI Studio", **metadata},
        }]

    with patch("tools.web_result_cache.extract_cache_put") as cache_put, \
            patch.object(wte, "_rescue_eligible", return_value=False):
        result = asyncio.run(wte._dispatch_extract(_Provider(entries), [URL], None))

    assert len(result) == 1
    assert result[0].get("error"), result[0]
    assert "not found" in result[0]["error"].lower()
    assert result[0]["content"] == "" and result[0]["raw_content"] == ""
    assert cache_put.called is False


@pytest.mark.parametrize(("name", "title", "body"), _REAL_PAGES, ids=[row[0] for row in _REAL_PAGES])
def test_real_pages_about_http_errors_are_not_rejected(name, title, body):
    assert len(body) > 600, (name, len(body))

    def entries(urls):
        return [{
            "url": urls[0],
            "title": title,
            "content": body,
            "raw_content": body,
            "metadata": {"sourceURL": urls[0], "title": title},
        }]

    with patch("tools.web_result_cache.extract_cache_put") as cache_put, \
            patch.object(wte, "_rescue_eligible", return_value=False):
        result = asyncio.run(wte._dispatch_extract(_Provider(entries), [URL], None))

    assert result[0].get("error") is None, (name, result[0].get("error"))
    assert result[0]["content"] == body
    assert cache_put.called is True


@pytest.mark.parametrize("title", [
    "Page not found | Example",
    "404 Not Found - Example",
    "Error 404: Page Not Found",
])
def test_english_not_found_title_variants_are_marked(title):
    result = {"url": URL, "title": title, "content": "Sorry, that page does not exist.", "error": None}

    wte._mark_challenge_pages([result])

    assert result["error"] and "not found" in result["error"].lower()
    assert result["content"] == "" and result["raw_content"] == ""
