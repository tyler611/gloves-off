from pathlib import Path

import pytest

from glovesoff import independence, registry, transport
from glovesoff import run as run_mod
from tests.conftest import run


def test_a_faithful_echo_from_a_trusted_endpoint_is_echoed():
    got = independence.assess_identity(
        "glm-5.3-flash", "glm-5.3-flash", trusted_echo=True
    )
    assert got == "echoed"


def test_a_provider_prefixed_echo_is_still_echoed():
    got = independence.assess_identity(
        "glm-5.3-flash", "zhipu/glm-5.3-flash", trusted_echo=True
    )
    assert got == "echoed"


def test_an_untrusted_endpoint_echoing_the_request_is_only_asserted():
    """An arbitrary endpoint can parrot the model it was asked for; that is not evidence."""
    got = independence.assess_identity("glm-5.3-flash", "zhipu/glm-5.3-flash")
    assert got == "asserted"


def test_a_trusted_header_makes_it_attested():
    got = independence.assess_identity(
        "glm-5.3-flash", "zhipu/glm-5.3-flash", attested=True
    )
    assert got == "attested"


def test_no_reported_model_is_asserted():
    assert independence.assess_identity("glm-5.3-flash", "") == "asserted"


def test_a_different_model_answering_is_refused():
    with pytest.raises(independence.IdentityError) as excinfo:
        independence.assess_identity("glm-5.3-flash", "claude-sonnet-5")
    assert "glm-5.3-flash" in str(excinfo.value)
    assert "claude-sonnet-5" in str(excinfo.value)





def test_canonicalisation_ignores_case_and_prefixes():
    assert independence.canonical("OpenRouter/Zhipu/GLM-5.3-Flash") == "glm-5.3-flash"


def lens(name, model):
    return registry.Lens(name=name, transport="api", model=model,
                         sight="blind", stance="adversarial")


PANEL = (
    lens("glm", "zhipu/glm-5.3-flash"),
    lens("minimax", "minimax/minimax-m3"),
    lens("deepseek", "deepseek/deepseek-v4-pro"),
)


def test_dropping_a_family_removes_its_lenses():
    kept = independence.apply_drops(PANEL, ["glm"])
    assert {lens_.name for lens_ in kept} == {"minimax", "deepseek"}


def test_dropping_every_family_refuses():
    with pytest.raises(independence.IndependenceError):
        independence.apply_drops(PANEL, ["glm", "minimax", "deepseek"])


def test_one_independent_rival_is_sufficient():
    kept = independence.apply_drops(PANEL, ["glm", "minimax"])
    assert [one.name for one in kept] == ["deepseek"]


async def test_no_production_path_claims_an_attested_identity(monkeypatch):
    """`attested` is reserved, not reachable (§9, §22c).

    No shipped transport exposes a provider-resolved upstream id, so nothing in this
    package may pass `attested=True`: plumbing a level no producer can establish would let
    an ordinary echo be recorded as the strongest identity this tool knows how to claim.
    The level stays in the ladder for the transport that will earn it — the roadmap's
    deferred list records that — and this pins the two call sites in the meantime.
    """
    seen: list[bool] = []
    honest = independence.assess_identity

    def spy(requested, reported, *, trusted_echo=False, attested=False, upstream_model=""):
        seen.append(attested)
        return honest(requested, reported, trusted_echo=trusted_echo, attested=attested,
                      upstream_model=upstream_model)

    monkeypatch.setattr(independence, "assess_identity", spy)

    async def lens_call(*, model, messages, token_cap, **options):
        return transport.RawResponse(text='{"findings": []}', reported_model=model,
                                     usage=transport.Usage())

    await run_mod.dispatch([lens("glm", "zhipu/glm-5.3-flash")], context_text="a diff",
                           call=lens_call, token_cap=100, watchdog_seconds=5,
                           trusted_echo=True)

    assert len(seen) == 1, "the discovery identity check must have been reached"
    assert not any(seen)


def test_no_module_hands_assess_identity_an_attestation():
    """The spy above pins two call sites; this one pins every module, including the next
    one somebody writes."""
    package = Path(independence.__file__).parent
    offenders = sorted(
        path.name for path in package.glob("*.py")
        if path.name != "independence.py" and "attested=" in path.read_text()
    )
    assert offenders == []


def test_authorship_is_read_from_commit_trailers(git_repo):
    (git_repo / "app.py").write_text("changed\n")
    run(["git", "commit", "-qam",
         "work\n\nCo-Authored-By: Claude <noreply@anthropic.invalid>"], git_repo)

    assert "anthropic" in independence.infer_authorship(git_repo, "HEAD~1..HEAD")


def test_a_glm_trailer_is_recognised(git_repo):
    """A shipped lens family whose trailer is unrecognised reviews its own work."""
    (git_repo / "app.py").write_text("changed\n")
    run(["git", "commit", "-qam", "work\n\nCo-Authored-By: GLM <bot@zhipu.invalid>"],
        git_repo)

    assert "glm" in independence.infer_authorship(git_repo, "HEAD~1..HEAD")


def test_authorship_is_empty_when_no_trailer_is_present(git_repo):
    (git_repo / "app.py").write_text("changed\n")
    run(["git", "commit", "-qam", "ordinary commit"], git_repo)

    assert independence.infer_authorship(git_repo, "HEAD~1..HEAD") == set()
