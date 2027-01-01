"""Remove MiniMax's stream-boundary escape marker from assistant text.

The MiniMax Anthropic-messages endpoint ends streamed text with ``ESC[e~[`` (or a transport
that dropped the ESC leaves ``[e~[``). The marker is not reply text: it must not reach live
deltas, the persisted assistant row, or the next turn's replayed history. The stateful scrubber
holds only a possible marker prefix so a marker split across chunks is still removed.
"""

from __future__ import annotations

__all__ = ["StreamingMinimaxScrubber", "strip_minimax_markers"]

_MARKERS = ("\x1b[e~[", "[e~[")
_MAX_MARKER = max(len(marker) for marker in _MARKERS)


class StreamingMinimaxScrubber:
    """Feed reply text piece by piece; each call returns the part that may be shown."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._held = ""

    def feed(self, text: str) -> str:
        if not text:
            return ""
        buf = self._held + text
        self._held = ""
        out: list[str] = []
        while True:
            hits = [(buf.find(marker), marker) for marker in _MARKERS if marker in buf]
            if not hits:
                break
            pos, marker = min(hits, key=lambda hit: hit[0])
            out.append(buf[:pos])
            buf = buf[pos + len(marker):]
        hold = ""
        for size in range(min(len(buf), _MAX_MARKER - 1), 0, -1):
            suffix = buf[-size:]
            if any(marker.startswith(suffix) and size < len(marker) for marker in _MARKERS):
                hold = suffix
                break
        if hold:
            out.append(buf[:-len(hold)])
            self._held = hold
        else:
            out.append(buf)
        return "".join(out)

    def flush(self) -> str:
        """End the reply: drop a truncated escape-marker prefix, keep ordinary trailing text."""
        held, self._held = self._held, ""
        return "" if held.startswith("\x1b") else held


def strip_minimax_markers(text: str) -> str:
    """*text* without MiniMax's stream-boundary escape markers."""
    if not isinstance(text, str) or not any(marker in text for marker in _MARKERS):
        return text
    scrubber = StreamingMinimaxScrubber()
    return scrubber.feed(text) + scrubber.flush()
