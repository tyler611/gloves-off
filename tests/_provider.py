"""One fake provider, shared by every surface that dispatches a whole review.

The CLI and the MCP server compose the same callables from the same configuration, so they
must be tested against the same provider or the shared claim is untested.
"""

import json

FINDING = {
    "claim": "off-by-one", "failure_scenario": "n=0 reads index -1",
    "severity": "HIGH", "confidence": "high",
    "anchor": {"kind": "code", "file": "app.py", "start": 1, "end": 2},
}


def body(model, content):
    """An OpenAI-compatible response that echoes the model it was asked for."""
    return {
        "model": model,
        "choices": [{"message": {"content": content}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.01},
    }


def provider(seen):
    """A whole discovery panel behind one request function."""
    async def request(url, payload, headers):
        messages = payload["messages"]
        first = messages[0]["content"]
        model = payload["model"]
        seen.append(first)

        return body(model, json.dumps({"findings": [FINDING]}))
    return request
