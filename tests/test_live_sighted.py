"""Opt-in exact-default-model integration over synthetic source, never private project code.

This exercises the production conversation and receipts. It proves native continuation
works for a configured deployment; it does not measure review quality.
"""

import json
import os

import pytest

from glovesoff import config, registry, review, wiring
from glovesoff.http import post_json
from tests.test_live_smoke import live_only


@live_only
@pytest.mark.parametrize("lens", registry.DEFAULT_LENSES, ids=lambda lens: lens.name)
async def test_live_native_source_reads_and_finalization(lens, git_repo, tmp_path):
    operator = config.user_settings(environ=os.environ, flags={})
    # Pin the exact shipped slug under test, while preserving operator-owned destinations
    # and credentials. No provider switch or auth setting is inferred from the fixture.
    composed = wiring.compose(
        git_repo,
        environ=os.environ,
        flags={
            "panel": [lens.name],
            "disabled_lenses": [],
            "drop_families": [],
            "lenses": {lens.name: {"model": lens.model, "enabled": True}},
        },
        endpoint_settings=operator,
        request=post_json,
    )
    outcome = await review.review(
        git_repo,
        kind="code",
        settings=composed.settings,
        lens_call=composed.lens_call,
        focus="Read app.py with read_file, inspect its arithmetic, then return your findings. "
        "The file contents are available only through the source tools.",
        run_root=tmp_path / "runs",
    )
    payload = json.loads((outcome.run_dir / "report.json").read_text())
    result = payload["panel"][0]
    assert result["model"] == lens.model
    assert result["requests"] >= 2, result
    assert result["status"] == "completed", result
    events = [
        json.loads(line)
        for line in (outcome.run_dir / result["evidence"]).read_text().splitlines()
    ]
    reads = [
        event
        for event in events
        if event["event"] == "tool"
        and event["ok"]
        and event["path"] == "app.py"
        and event["lines_read"] > 0
    ]
    assert reads and "return a + b" in reads[0]["text"]
    assert reads[0]["digest"] and reads[0]["ranges"] == [[1, 2]]
