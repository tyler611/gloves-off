from pathlib import Path

import pytest

from glovesoff import config, panel, registry
from glovesoff.transport import Endpoint


def write(tmp_path, text):
    p = tmp_path / "glovesoff.toml"
    p.write_text(text)
    return p


def test_a_missing_file_is_an_empty_config(tmp_path):
    assert config.load_file(tmp_path / "absent.toml") == {}


def test_a_valid_file_loads(tmp_path):
    path = write(tmp_path, 'panel = ["glm"]\nlens_token_cap = 1\n')
    assert config.load_file(path) == {"panel": ["glm"], "lens_token_cap": 1}


def test_an_unknown_key_is_refused_by_name(tmp_path):
    path = write(tmp_path, 'proctr_model = "x"\n')
    with pytest.raises(config.ConfigError) as excinfo:
        config.load_file(path)
    assert "proctr_model" in str(excinfo.value)


def test_a_duplicate_key_is_refused(tmp_path):
    path = write(tmp_path, "lens_token_cap = 1\nlens_token_cap = 2\n")
    with pytest.raises(config.ConfigError):
        config.load_file(path)


def test_a_value_with_leading_whitespace_is_refused(tmp_path):
    path = write(tmp_path, '[lenses.glm]\nmodel = "  glm-example"\n')
    with pytest.raises(config.ConfigError, match="whitespace"):
        config.load_file(path)


def test_malformed_toml_is_refused_with_the_path(tmp_path):
    path = write(tmp_path, "this is not toml =\n")
    with pytest.raises(config.ConfigError) as excinfo:
        config.load_file(path)
    assert str(path) in str(excinfo.value)


def test_an_unknown_key_inside_a_lens_table_is_refused(tmp_path):
    path = write(tmp_path, '[lenses.glm]\nmodle = "wrong"\n')
    with pytest.raises(config.ConfigError) as excinfo:
        config.load_file(path)
    assert "modle" in str(excinfo.value)


def test_a_non_string_model_is_refused(tmp_path):
    path = write(tmp_path, "[lenses.glm]\nmodel = 42\n")
    with pytest.raises(config.ConfigError):
        config.load_file(path)


def test_a_wrongly_typed_top_level_value_is_refused(tmp_path):
    path = write(tmp_path, 'lens_token_cap = "two"\n')
    with pytest.raises(config.ConfigError) as excinfo:
        config.load_file(path)
    assert "lens_token_cap" in str(excinfo.value)


def test_a_literal_api_key_is_refused(tmp_path):
    path = write(tmp_path, 'api_key_ref = "sk-abcdefghijklmnopqrstuvwxyz012345"\n')
    with pytest.raises(config.ConfigError) as excinfo:
        config.load_file(path)
    assert "env:" in str(excinfo.value)


def test_an_env_reference_is_accepted(tmp_path):
    path = write(tmp_path, 'api_key_ref = "env:OPENROUTER_API_KEY"\n')
    assert config.load_file(path)["api_key_ref"] == "env:OPENROUTER_API_KEY"


def test_a_negative_scout_count_is_refused(tmp_path):
    path = write(tmp_path, "lens_token_cap = -1\n")
    with pytest.raises(config.ConfigError):
        config.load_file(path)


def test_discovery_settings_load(tmp_path):
    path = write(tmp_path, 'drop_families = ["anthropic"]\nlens_token_cap = 300\n'
                 'watchdog_seconds = 60\nrun_dollar_ceiling = 1.5\n')
    assert config.load_file(path) == {
        "drop_families": ["anthropic"], "lens_token_cap": 300,
        "watchdog_seconds": 60, "run_dollar_ceiling": 1.5,
    }


def test_project_file_overrides_global(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".config" / "glovesoff").mkdir(parents=True)
    (home / ".config" / "glovesoff" / "config.toml").write_text("lens_token_cap = 1\n")
    project = tmp_path / "repo"
    (project / ".git").mkdir(parents=True)
    (project / ".glovesoff.toml").write_text("lens_token_cap = 3\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)

    assert config.resolve(start=project, environ={}, flags={})["lens_token_cap"] == 3


def test_environment_overrides_the_project_file(tmp_path, monkeypatch):
    project = tmp_path / "repo"
    (project / ".git").mkdir(parents=True)
    (project / ".glovesoff.toml").write_text("lens_token_cap = 3\n")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)

    resolved = config.resolve(
        start=project, environ={"GLOVESOFF_LENS_TOKEN_CAP": "5"}, flags={})

    assert resolved["lens_token_cap"] == 5


def test_a_flag_beats_everything(tmp_path, monkeypatch):
    project = tmp_path / "repo"
    (project / ".git").mkdir(parents=True)
    (project / ".glovesoff.toml").write_text("lens_token_cap = 3\n")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)

    resolved = config.resolve(
        start=project, environ={"GLOVESOFF_LENS_TOKEN_CAP": "5"}, flags={"lens_token_cap": 7}
    )

    assert resolved["lens_token_cap"] == 7


def test_an_unknown_glovesoff_env_var_is_refused():
    with pytest.raises(config.ConfigError) as excinfo:
        config.env_overrides({"GLOVESOFF_SCOTS": "2"})
    assert "GLOVESOFF_SCOTS" in str(excinfo.value)


def test_a_non_numeric_value_for_a_numeric_key_is_refused():
    with pytest.raises(config.ConfigError):
        config.env_overrides({"GLOVESOFF_LENS_TOKEN_CAP": "many"})


def test_a_boolean_env_var_accepts_true_and_false():
    assert config.env_overrides({"GLOVESOFF_TRUSTED_ECHO": "false"})["trusted_echo"] is False
    assert config.env_overrides({"GLOVESOFF_TRUSTED_ECHO": "true"})["trusted_echo"] is True


def test_project_lookup_stops_at_the_repository_root(tmp_path):
    (tmp_path / "outside.glovesoff.toml").write_text("lens_token_cap = 9\n")
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    nested = repo / "a" / "b"
    nested.mkdir(parents=True)

    assert config.project_path(nested) is None


def test_a_relative_xdg_config_home_is_ignored(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))

    assert config.global_path({"XDG_CONFIG_HOME": "relative"}).is_absolute()


def test_an_endpoints_table_parses(tmp_path):
    path = write(
        tmp_path,
        "[endpoints.gateway]\n"
        'url = "https://gateway.example.com/v1"\n'
        'api_key_ref = "env:MY_GATEWAY_KEY"\n'
        "trusted_echo = true\n",
    )
    assert config.load_file(path)["endpoints"]["gateway"]["trusted_echo"] is True


def test_an_unknown_key_in_an_endpoint_table_is_refused(tmp_path):
    path = write(tmp_path, '[endpoints.gateway]\nurl = "x"\nregion = "eu"\n')
    with pytest.raises(config.ConfigError) as excinfo:
        config.load_file(path)
    assert "region" in str(excinfo.value)


@pytest.mark.parametrize(
    ("text", "swallowed", "where"),
    [
        ('[endpoints.legacy]\nurl = "x"\npanel = ["glm"]\n',
         "panel", "[endpoints.legacy]"),
        ('[endpoint]\npanel = ["glm"]\n', "panel", "[endpoint]"),
        ('[trusted_echo]\ndrop_families = ["qwen"]\n', "drop_families", "[trusted_echo]"),
        ('[api_key_ref]\nlens_token_cap = 2\n', "lens_token_cap", "[api_key_ref]"),
        ('[endpoints.legacy]\nurl = "x"\n[endpoints.legacy.oops]\nlens_token_cap = 64\n',
         "lens_token_cap", "[endpoints.legacy].oops"),
        # A recognised setting written as a DIRECT child of `[endpoints]`. Every direct
        # child was read as an endpoint name, so the search started one level below a
        # declaration that was never there — and a scalar has nothing below it. The CLI
        # refuses the same file as "[endpoints.proctor_model] must be a table".
        ('[endpoints]\npanel = ["glm"]\n', "panel", "[endpoints]"),
        ('[endpoints]\ndisabled_lenses = ["qwen"]\n', "disabled_lenses", "[endpoints]"),
        # The same misplacement one line lower: `[endpoints.proctor_model]` is what TOML
        # makes of a `[proctor_model]` role table written under the endpoints header.
        ('[endpoints.lenses]\nglm = { model = "glm-example" }\n',
         "lenses", "[endpoints]"),
        # Arrays of tables. Every sequence was a leaf, so a whole declaration hid in one.
        ('[[endpoints.legacy]]\nurl = "x"\npanel = ["glm"]\n',
         "panel", "[endpoints.legacy][0]"),
        ('[[endpoints.legacy.pool]]\nlens_token_cap = 64\n',
         "lens_token_cap", "[endpoints.legacy].pool[0]"),
        ('endpoints = [{ panel = ["glm"] }]\n',
         "panel", "[endpoints][0]"),
        ('[endpoint]\ndisabled_lenses = ["glm"]\n',
         "disabled_lenses", "[endpoint]"),
    ],
)
def test_an_ignored_key_may_not_take_a_recognised_setting_down_with_it(
    tmp_path, text, swallowed, where
):
    """`ignore` drops a setting this caller disregards, never one it honours.

    TOML reads every key after a `[table]` header as a key of that table, so a reader who
    meant a top-level setting and wrote it one line too low buried it inside a declaration
    the caller is about to discard. Dropping it silently changes which model is billed —
    and the caller that does not drop it refuses the same file, which is the two surfaces
    answering one question two ways.
    """
    path = write(tmp_path, text)

    with pytest.raises(config.ConfigError) as excinfo:
        config.load_file(path, ignore=config.ENDPOINT_SETTING_KEYS)

    message = str(excinfo.value)
    assert swallowed in message
    assert where in message
    assert "top-level" in message


def test_ignoring_a_key_still_ignores_everything_that_belongs_to_it(tmp_path):
    """The other side. An endpoint's own fields are what `ignore` exists to drop, and an
    endpoint may be NAMED after a setting without that name being a misplaced setting."""
    path = write(
        tmp_path,
        "lens_token_cap = 2\n"  # above the header, which is the placement the rule teaches
        "\n[endpoints.lens_token_cap]\n"
        'url = "x"\napi_key_ref = "env:SOMETHING"\ntrusted_echo = true\n',
    )

    assert config.load_file(path, ignore=config.ENDPOINT_SETTING_KEYS) == {"lens_token_cap": 2}


def test_an_endpoints_own_fields_belong_to_it_whatever_the_caller_ignores(tmp_path):
    """`api_key_ref` and `trusted_echo` are top-level settings AND endpoint fields.

    What makes them legitimate inside a declaration is that declaration's schema, not the
    accident that the one caller in the tree today also ignores them at the top level. A
    caller that dropped only the table would otherwise be refused by the most ordinary
    endpoint there is — which is the branch this pins, because with `ENDPOINT_SETTING_KEYS`
    the two rules overlap exactly and nothing else can tell them apart.
    """
    path = write(
        tmp_path,
        'api_key_ref = "env:MINE"\n'
        "\n[endpoints.gateway]\n"
        'url = "x"\napi_key_ref = "env:GATEWAY_KEY"\ntrusted_echo = true\n',
    )

    assert config.load_file(path, ignore=frozenset({"endpoints"})) == {
        "api_key_ref": "env:MINE"
    }


def test_an_arrays_items_keep_the_declarations_own_exemptions(tmp_path):
    """An array is one slot written more than once, not another level of naming.

    Its items are still the declaration's own fields, so `api_key_ref` inside one is an
    endpoint's key exactly as it is inside a plain `[endpoints.<name>]`. Pinned for the
    caller that drops only the table, because with `ENDPOINT_SETTING_KEYS` the exemption
    and the drop overlap exactly and nothing else can tell them apart.
    """
    path = write(
        tmp_path,
        'api_key_ref = "env:MINE"\n'
        "\n[[endpoints.gateway]]\n"
        'url = "x"\napi_key_ref = "env:GATEWAY_KEY"\ntrusted_echo = true\n',
    )

    assert config.load_file(path, ignore=frozenset({"endpoints"})) == {
        "api_key_ref": "env:MINE"
    }


def test_a_setting_this_caller_drops_anyway_is_not_one_the_table_swallowed(tmp_path):
    """`ignore` names what this caller has already decided not to honour, so one of those
    written under `[endpoints]` loses nothing by going down with the table — it would have
    been dropped from the line above too. Refusing there would refuse a checkout over a
    setting this surface disregards either way, which is the drop undoing itself."""
    path = write(
        tmp_path,
        '[endpoints]\napi_key_ref = "env:SOMETHING"\nendpoint = "https://x.invalid/v1"\n'
    )

    assert config.load_file(path, ignore=config.ENDPOINT_SETTING_KEYS) == {}


def test_ignoring_a_key_does_not_refuse_the_junk_inside_it(tmp_path):
    """A key nothing recognises configures nothing on either surface, so refusing over one
    inside a discarded declaration is the unstartable review the drop exists to prevent."""
    path = write(tmp_path, '[endpoints.legacy]\nurl = "x"\nregion = "eu"\n')

    assert config.load_file(path, ignore=config.ENDPOINT_SETTING_KEYS) == {}


def test_a_half_written_declaration_named_after_a_setting_is_still_a_declaration(tmp_path):
    """`[endpoints.<name>]` is read as a declaration or as a misplaced `<name>`, never by
    asking whether the declaration is WELL-FORMED.

    A checkout's half-written endpoint is the thing the drop exists to keep from refusing
    a review, and an endpoint may be named after a setting. Deciding the two readings with
    "would the endpoint checker accept this?" blames `lens_token_cap` for a bad `url`.
    That is a placement diagnostic about a placement nobody got wrong. The reading is
    decided by whether `lens_token_cap = <this value>` would have been a setting,
    which a table of endpoint fields never is.
    """
    path = write(tmp_path, "lens_token_cap = 2\n\n[endpoints.lens_token_cap]\nurl = 42\n")

    assert config.load_file(path, ignore=config.ENDPOINT_SETTING_KEYS) == {"lens_token_cap": 2}
    with pytest.raises(config.ConfigError):
        config.load_file(path)  # the surface that reads the declaration still checks it


def test_an_empty_declaration_named_after_a_table_valued_setting_is_still_a_declaration(
    tmp_path,
):
    """The scalar case above, through a name whose schema is a TABLE — where the overlap
    the scalar case cannot show up is real: `{"lenses": {}}` also validates as the (empty)
    `[lenses]` setting, so `lens_token_cap`'s reasoning does not by itself decide this one.

    Before the placement check existed, an empty `[endpoints.lenses]` was simply dropped.
    Asking only "would `lenses = {}` have been a setting?" says yes and calls it misplaced
    — refusing a review that used to run. The endpoint reading has to win whenever both
    validate, because a genuinely half-written endpoint is exactly what the drop exists to
    let through.

    Unlike the scalar case above, the two surfaces do not even disagree here: an empty
    table is a well-formed (if useless) endpoint declaration on the surface that reads it
    too, so both load the same data.
    """
    path = write(tmp_path, "lens_token_cap = 1\n\n[endpoints.lenses]\n")

    assert config.load_file(path, ignore=config.ENDPOINT_SETTING_KEYS) == {"lens_token_cap": 1}
    assert config.load_file(path) == {"lens_token_cap": 1, "endpoints": {"lenses": {}}}


def test_a_complete_endpoint_named_after_a_table_valued_setting_still_composes(tmp_path):
    """The reviewer's third case: a fully-written endpoint named after a table-valued
    setting reads as neither a setting (its fields are no `[lenses]` shape) nor a
    misplaced declaration — it is simply an endpoint named `lenses`, and stays ignored."""
    path = write(
        tmp_path,
        "lens_token_cap = 1\n\n[endpoints.lenses]\n"
        'url = "https://gw.invalid/v1"\napi_key_ref = "env:GW"\n',
    )

    assert config.load_file(path, ignore=config.ENDPOINT_SETTING_KEYS) == {"lens_token_cap": 1}


def test_a_table_valued_name_with_a_genuinely_misplaced_value_still_refuses(tmp_path):
    """The direction the fix must not open. `[endpoints.lenses.security]` is not a valid
    endpoint declaration (`security` is no `[endpoints.<name>]` field) — it IS a valid
    `[lenses.security]` reading, so the tie-breaker's endpoint check fails and the setting
    reading, correctly, still wins: this is a misplaced `[lenses]`, not an endpoint named
    `lenses`, and it refuses."""
    path = write(
        tmp_path, 'lens_token_cap = 1\n\n[endpoints.lenses.security]\nmodel = "vendor/lens"\n'
    )

    with pytest.raises(config.ConfigError) as excinfo:
        config.load_file(path, ignore=config.ENDPOINT_SETTING_KEYS)
    assert "lenses" in str(excinfo.value)


@pytest.mark.parametrize(
    "text",
    [
        'endpoints = "gateway"\nlens_token_cap = 2\n',
        "endpoints = 7\nlens_token_cap = 2\n",
        'endpoints = ["gateway", "legacy"]\nlens_token_cap = 2\n',
        'endpoints = [{ url = "x" }]\nlens_token_cap = 2\n',
    ],
)
def test_an_endpoints_value_that_is_not_a_table_and_hides_nothing_stays_ignored(
    tmp_path, text
):
    """The second deliberate silence. A value no surface can read as endpoints configures
    nothing once it is dropped, and refusing over its SHAPE is the unstartable review the
    drop exists to prevent. Only a recognised setting hiding inside one is a refusal —
    which is why the search now walks arrays instead of stopping at them."""
    path = write(tmp_path, text)

    assert config.load_file(path, ignore=config.ENDPOINT_SETTING_KEYS) == {"lens_token_cap": 2}


def test_every_legal_placement_still_loads_through_the_surface_that_strips(tmp_path):
    path = write(tmp_path, 'lens_token_cap = 2\npanel = ["glm"]\n'
                 '[lenses.glm]\nmodel = "glm-example"\n'
                 '[endpoints.lens_token_cap]\nurl = "https://gateway.invalid/v1"\n'
                 'api_key_ref = "env:SOMETHING"\ntrusted_echo = true\n')
    assert config.load_file(path, ignore=config.ENDPOINT_SETTING_KEYS) == {
        "lens_token_cap": 2, "panel": ["glm"],
        "lenses": {"glm": {"model": "glm-example"}},
    }


def test_an_endpoint_key_ref_must_name_an_environment_variable(tmp_path):
    """The endpoints table is a second place a credential could be typed in. It gets the
    same rule as the top-level setting, not a weaker one."""
    path = write(
        tmp_path,
        '[endpoints.gateway]\nurl = "x"\n'
        'api_key_ref = "sk-abcdefghijklmnopqrstuvwxyz012345"\n',
    )
    with pytest.raises(config.ConfigError) as excinfo:
        config.load_file(path)
    assert "env:" in str(excinfo.value)


def test_an_endpoint_without_a_url_is_refused_by_name(tmp_path):
    path = write(tmp_path, '[endpoints.gateway]\napi_key_ref = "env:MY_GATEWAY_KEY"\n')
    with pytest.raises(config.ConfigError) as excinfo:
        config.endpoints(config.load_file(path))
    assert "gateway" in str(excinfo.value)






def test_the_top_level_settings_define_the_default_endpoint():
    """Backward compatibility is the whole point: a one-endpoint file still works."""
    resolved = config.endpoints(
        {"endpoint": "https://example.invalid/v1", "api_key_ref": "env:A",
         "trusted_echo": True}
    )
    assert resolved["default"].url == "https://example.invalid/v1"
    assert resolved["default"].api_key_ref == "env:A"
    assert resolved["default"].trusted_echo is True


def test_an_unconfigured_default_endpoint_comes_from_the_registry():
    resolved = config.endpoints({})
    assert resolved["default"].url == registry.DEFAULT_ENDPOINT
    assert resolved["default"].api_key_ref == registry.DEFAULT_KEY_REF
    assert resolved["default"].trusted_echo is False


def test_a_declared_endpoint_carries_its_own_trust():
    """§9 is per endpoint, not per run: one endpoint's faithful echo may not lend its
    credibility to another's."""
    resolved = config.endpoints(
        {"trusted_echo": True,
         "endpoints": {"gateway": {"url": "https://gateway.example.com/v1",
                                   "api_key_ref": "env:B", "trusted_echo": False}}}
    )
    assert resolved["default"].trusted_echo is True
    assert resolved["gateway"].trusted_echo is False


def route_of(settings):
    """The route a run would really use: from the dispatch plan, exactly as `compose` does.

    Routing `resolve_panel` directly is what these tests used to do, and it is the shape
    the defect had — the pre-drop panel and an unconditional challenger, routed and then
    preflighted for keys the run could never spend.
    """
    plan = panel.dispatch_plan(settings)
    return config.model_route(settings, plan.lenses)


def test_the_route_sends_each_reviewer_to_its_endpoint():
    settings = {
        "endpoints": {"gateway": {"url": "https://gateway.example.com/v1",
                                  "api_key_ref": "env:B"}},
        "lenses": {"glm": {"endpoint": "gateway"}},
    }
    route = route_of(settings)
    for lens in panel.resolve_panel(settings):
        expected = "gateway" if lens.name == "glm" else "default"
        assert route[lens.endpoint, lens.model] == expected


def test_a_lens_naming_an_unknown_endpoint_is_refused_with_the_valid_names():
    settings = {"lenses": {"glm": {"endpoint": "gatewy"}}}
    with pytest.raises(config.ConfigError) as excinfo:
        route_of(settings)
    assert "gatewy" in str(excinfo.value)
    assert "default" in str(excinfo.value)


def test_one_slug_can_be_declared_on_two_endpoints():
    settings = {
        "endpoints": {"gateway": {"url": "https://gateway.example.com/v1",
                                  "api_key_ref": "env:B"}},
        "lenses": {
            "glm": {"model": "vendor/qwen-shared", "endpoint": "gateway"},
            "minimax": {"model": "vendor/qwen-shared", "endpoint": "default"},
        },
    }
    route = route_of(settings)
    assert route["gateway", "vendor/qwen-shared"] == "gateway"
    assert route["default", "vendor/qwen-shared"] == "default"


def test_an_explicit_default_endpoint_is_not_silently_overridden():
    settings = {
        "endpoints": {"gateway": {"url": "https://gateway.example.com/v1",
                                  "api_key_ref": "env:B"}},
        "lenses": {
            "glm": {"model": "vendor/qwen-shared", "endpoint": "gateway"},
            "minimax": {"model": "vendor/qwen-shared", "endpoint": "default"},
        },
    }
    route = route_of(settings)
    assert route["gateway", "vendor/qwen-shared"] == "gateway"
    assert route["default", "vendor/qwen-shared"] == "default"


def test_a_missing_key_variable_is_refused_naming_the_endpoint():
    """With several endpoints, "set your API key" no longer identifies which one — so the
    refusal names the endpoint. It does not name the variable: see the two tests below."""
    endpoints = config.endpoints(
        {"endpoints": {"gateway": {"url": "https://gateway.example.com/v1",
                                   "api_key_ref": "env:MY_GATEWAY_KEY"}}}
    )
    with pytest.raises(config.ConfigError) as excinfo:
        config.api_keys(endpoints, {"vendor/m": "gateway"}, {})
    assert "gateway" in str(excinfo.value)
    assert "api_key_ref" in str(excinfo.value)


def test_an_endpoint_the_run_never_dials_needs_no_key():
    """A configuration may describe an endpoint this panel does not touch. Refusing for its
    unset variable would make an unused declaration a run-stopping error."""
    endpoints = config.endpoints(
        {"endpoints": {"gateway": {"url": "https://gateway.example.com/v1",
                                   "api_key_ref": "env:MY_GATEWAY_KEY"}}}
    )
    resolved = config.api_keys(
        endpoints, {"vendor/m": "default"}, {"TOGETHER_API_KEY": "not-a-real-key"}
    )
    assert resolved == {"default": "not-a-real-key"}


def test_a_table_valued_setting_cannot_be_set_from_the_environment():
    """`GLOVESOFF_ENDPOINTS=x` used to put a string where a table belongs and fail three
    layers later, in a message about the wrong thing."""
    with pytest.raises(config.ConfigError) as excinfo:
        config.env_overrides({"GLOVESOFF_ENDPOINTS": "gateway"})
    assert "endpoints" in str(excinfo.value)


def layered(tmp_path, *, global_text="", project_text=""):
    """A global file, a project file, and the environment that finds the first of them.

    Returns both, and the caller passes the environment in, because that is the whole of
    the resolution's input: nothing here reads the machine's own. A maintainer's real
    ~/.config/glovesoff/config.toml can never decide what a precedence test asserts, and —
    the failure that made this explicit — a test that controlled `XDG_CONFIG_HOME` in the
    process environment while passing a mapping of its own used to resolve no global layer
    at all, then report that the layers merged correctly.
    """
    config_home = tmp_path / "config"
    (config_home / "glovesoff").mkdir(parents=True)
    (config_home / "glovesoff" / "config.toml").write_text(global_text)
    project = tmp_path / "repo"
    (project / ".git").mkdir(parents=True)
    (project / ".glovesoff.toml").write_text(project_text)
    return project, {"XDG_CONFIG_HOME": str(config_home)}


def test_a_higher_layer_scalar_beats_a_lower_layer_endpoints_default_table(tmp_path):
    """The two spellings of `default` are one setting, so they have to merge as one.

    They lived under different keys and a shallow merge never let either overwrite the
    other, so a global `[endpoints.default]` and a project `endpoint` both survived — and
    `endpoints()` layered the table over the scalars whichever layer each came from. The
    result was one provider's URL carrying another provider's credential.
    """
    project, environ = layered(
        tmp_path,
        global_text='[endpoints.default]\nurl = "https://provider-a.invalid/v1"\n'
                    'api_key_ref = "env:PROVIDER_A_KEY"\n',
        project_text='endpoint = "https://provider-b.invalid/v1"\n'
                     'api_key_ref = "env:PROVIDER_B_KEY"\n',
    )

    resolved = config.endpoints(config.resolve(start=project, environ=environ, flags={}))

    assert resolved["default"].url == "https://provider-b.invalid/v1"
    assert resolved["default"].api_key_ref == "env:PROVIDER_B_KEY"


def test_the_no_trusted_echo_flag_beats_an_endpoints_default_table(tmp_path):
    """A file silently overruling a security flag the user typed is the worse half of it.

    `--no-trusted-echo` is how a user says "do not count this endpoint's word as evidence".
    A `[endpoints.default]` anywhere below it must not be able to hand that credit back.
    """
    project, environ = layered(
        tmp_path, global_text="[endpoints.default]\ntrusted_echo = true\n"
    )

    resolved = config.endpoints(
        config.resolve(start=project, environ=environ, flags={"trusted_echo": False})
    )

    assert resolved["default"].trusted_echo is False


def test_the_environment_beats_an_endpoints_default_table_in_a_file(tmp_path):
    """Each layer states the whole pair, because half of one is a refusal on either
    spelling — the table form is folded onto the scalars before anything is compared."""
    project, environ = layered(
        tmp_path,
        project_text="[endpoints.default]\n"
                     'url = "https://from-the-file.invalid/v1"\n'
                     'api_key_ref = "env:FROM_THE_FILE"\n',
    )

    resolved = config.endpoints(config.resolve(
        start=project,
        environ={**environ,
                 "GLOVESOFF_ENDPOINT": "https://from-the-env.invalid/v1",
                 "GLOVESOFF_API_KEY_REF": "env:FROM_THE_ENV"},
        flags={},
    ))

    assert resolved["default"].url == "https://from-the-env.invalid/v1"
    assert resolved["default"].api_key_ref == "env:FROM_THE_ENV"


def test_an_endpoints_default_table_overrides_the_scalars_written_beside_it(tmp_path):
    """The backward-compatibility seam, in the direction that is documented behaviour.

    Within one layer the table is the more specific spelling and wins. Making the layers
    merge correctly must not cost this, or a documented feature would be the price of a
    precedence fix.
    """
    project, environ = layered(
        tmp_path,
        project_text='endpoint = "https://scalar.invalid/v1"\n'
                     'api_key_ref = "env:SCALAR_KEY"\n'
                     "trusted_echo = false\n"
                     "\n[endpoints.default]\n"
                     'url = "https://table.invalid/v1"\n'
                     "trusted_echo = true\n",
    )

    resolved = config.endpoints(config.resolve(start=project, environ=environ, flags={}))

    assert resolved["default"].url == "https://table.invalid/v1"
    assert resolved["default"].trusted_echo is True
    assert resolved["default"].api_key_ref == "env:SCALAR_KEY", (
        "a field the table does not mention still comes from the scalar beside it"
    )


def test_a_named_endpoint_declared_in_the_global_file_survives_a_project_endpoints_table(
    tmp_path,
):
    """Merging tables by name, for the same reason every other setting merges by key: a
    lower layer's declaration is not deleted by a higher layer that never mentioned it."""
    project, environ = layered(
        tmp_path,
        global_text="[endpoints.gateway]\n"
                    'url = "https://gateway.invalid/v1"\n'
                    'api_key_ref = "env:MY_GATEWAY_KEY"\n',
        project_text="[endpoints.side]\n"
                     'url = "https://side.invalid/v1"\n'
                     'api_key_ref = "env:SIDE_KEY"\n',
    )

    resolved = config.endpoints(config.resolve(start=project, environ=environ, flags={}))

    assert set(resolved) == {"default", "gateway", "side"}


def test_a_named_endpoint_redeclared_with_only_a_url_keeps_no_lower_key_ref(tmp_path):
    """Finding 2's shape, reintroduced for every name when `default` was fixed.

    Merging `[endpoints.<name>]` field by field let a project `url` pair itself with a
    global `api_key_ref`: provider B's endpoint, provider A's secret, and nothing anywhere
    saying so. The destination and the credential sent to it are one decision.
    """
    project, environ = layered(
        tmp_path,
        global_text="[endpoints.gw]\n"
                    'url = "https://provider-a.invalid/v1"\n'
                    'api_key_ref = "env:PROVIDER_A_KEY"\n',
        project_text='[endpoints.gw]\nurl = "https://provider-b.invalid/v1"\n',
    )

    with pytest.raises(config.ConfigError) as excinfo:
        config.endpoints(config.resolve(start=project, environ=environ, flags={}))

    message = str(excinfo.value)
    assert "gw" in message
    assert "api_key_ref" in message
    assert "PROVIDER_A_KEY" not in message, "the refusal named the variable it refused"


def test_a_named_endpoint_redeclared_with_only_a_key_ref_is_refused_too(tmp_path):
    """The mirror image, which is the same defect: a credential chosen in one layer
    travelling to a URL chosen in another."""
    project, environ = layered(
        tmp_path,
        global_text="[endpoints.gw]\n"
                    'url = "https://provider-a.invalid/v1"\n'
                    'api_key_ref = "env:PROVIDER_A_KEY"\n',
        project_text='[endpoints.gw]\napi_key_ref = "env:PROVIDER_B_KEY"\n',
    )

    with pytest.raises(config.ConfigError) as excinfo:
        config.endpoints(config.resolve(start=project, environ=environ, flags={}))

    assert "gw" in str(excinfo.value)


def test_a_redeclared_named_endpoint_replaces_rather_than_patches(tmp_path):
    """A redeclaration is a new definition, so what it does not say is not inherited.

    `trusted_echo` is a claim about one URL: carrying a lower layer's `true` onto a URL
    that layer never named would hand the §9 corroboration credit to an endpoint nobody
    vouched for.
    """
    project, environ = layered(
        tmp_path,
        global_text="[endpoints.gw]\n"
                    'url = "https://provider-a.invalid/v1"\n'
                    'api_key_ref = "env:PROVIDER_A_KEY"\n'
                    "trusted_echo = true\n",
        project_text="[endpoints.gw]\n"
                     'url = "https://provider-b.invalid/v1"\n'
                     'api_key_ref = "env:PROVIDER_B_KEY"\n',
    )

    gw = config.endpoints(config.resolve(start=project, environ=environ, flags={}))["gw"]

    assert gw.url == "https://provider-b.invalid/v1"
    assert gw.api_key_ref == "env:PROVIDER_B_KEY"
    assert gw.trusted_echo is False, "an unrestated trust claim was inherited"


@pytest.mark.parametrize(
    ("global_text", "environ_extra"),
    [
        ('api_key_ref = "env:PROVIDER_A_KEY"\n',
         {"GLOVESOFF_ENDPOINT": "https://provider-b.invalid/v1"}),
        ('endpoint = "https://provider-a.invalid/v1"\n',
         {"GLOVESOFF_API_KEY_REF": "env:PROVIDER_B_KEY"}),
    ],
)
def test_the_default_endpoints_url_and_credential_come_from_one_layer(
    tmp_path, global_text, environ_extra
):
    """The same rule on the `default` endpoint, whose two halves are separate top-level
    keys — so nothing about their spelling may make them two decisions."""
    project, environ = layered(tmp_path, global_text=global_text)

    with pytest.raises(config.ConfigError) as excinfo:
        config.resolve(start=project, environ={**environ, **environ_extra}, flags={})

    message = str(excinfo.value)
    assert "endpoint" in message and "api_key_ref" in message
    assert "PROVIDER_A_KEY" not in message and "PROVIDER_B_KEY" not in message


def test_every_endpoint_needs_a_key_reference(tmp_path):
    """The missing-url case had a test and the missing-key case did not.

    An endpoint with no reference would send an unauthenticated request, and this tool
    cannot tell "this gateway needs no key" from "I typed the setting wrong".
    """
    with pytest.raises(config.ConfigError) as excinfo:
        config.endpoints({"endpoints": {"gateway": {"url": "https://g.invalid/v1"}}})
    assert "gateway" in str(excinfo.value)
    assert "api_key_ref" in str(excinfo.value)


def test_a_key_reference_from_any_layer_must_name_an_environment_variable():
    """The file layer refused a literal credential; the environment layer did not.

    `GLOVESOFF_API_KEY_REF=<a key>` became the reference verbatim, `api_keys()` then read the
    key as a variable NAME, and the refusal printed it: "Set <the key> in your environment."
    The rule belongs to the merged settings, where every layer has already arrived.
    """
    # Opaque on purpose, and assembled rather than written out: no shape pattern matches
    # it, so a message that keeps it out cannot be passing because `secrets.redact`
    # recognised it. The shipped provider's own keys are opaque like this.
    opaque = "9f3c" * 8

    with pytest.raises(config.ConfigError) as excinfo:
        config.endpoints({"api_key_ref": opaque})

    assert opaque not in str(excinfo.value), "the refusal printed the credential"
    assert "env:" in str(excinfo.value)


def test_a_key_reference_naming_no_variable_is_refused():
    """`env:` alone points at nothing. It resolved to the empty variable name and refused
    two layers later, in a message with a hole where the name belonged."""
    with pytest.raises(config.ConfigError) as excinfo:
        config.endpoints({"endpoints": {"gateway": {"url": "https://g.invalid/v1",
                                                    "api_key_ref": "env:"}}})
    assert "gateway" in str(excinfo.value)


@pytest.mark.parametrize(
    "pasted",
    ["sk-" + "9f3c" * 8, "9f3c" * 8, "MY.KEY", "MY KEY", "MY-GATEWAY-KEY", "K" * 200],
)
def test_what_follows_env_must_be_an_environment_variable_name(pasted):
    """The likelier paste than a bare credential: `api_key_ref = "env:<the key>"`.

    Anything after `env:` was accepted, so a key pasted behind the prefix passed every
    check and `api_keys()` then read it as a variable NAME — printing it back in "Set … in
    your environment", which is the credential echoed by the code path whose own docstring
    promises it never is.
    """
    with pytest.raises(config.ConfigError) as excinfo:
        config.endpoints({"api_key_ref": f"env:{pasted}"})

    message = str(excinfo.value)
    assert pasted not in message, "the refusal echoed the value it refused"
    assert "env:" in message


def test_a_key_reference_that_is_a_real_variable_name_still_passes():
    """The rule has to admit the names people actually export, or it is not a rule about
    variable names."""
    for name in ("TOGETHER_API_KEY", "_private", "K", "gw_key_2"):
        assert config.endpoints({"api_key_ref": f"env:{name}"})["default"].api_key_ref == (
            f"env:{name}"
        )


def test_a_missing_key_refusal_never_quotes_something_that_is_not_a_variable_name():
    """`api_keys()` is the echo point, so the rule is enforced there too rather than
    trusted to have run upstream: an `Endpoint` can be built by any caller."""
    opaque = "9f3c" * 8
    endpoints = {
        "gateway": Endpoint(name="gateway", url="https://g.invalid/v1",
                            api_key_ref=f"env:sk-{opaque}", trusted_echo=False),
    }

    with pytest.raises(config.ConfigError) as excinfo:
        config.api_keys(endpoints, {"vendor/m": "gateway"}, {})

    message = str(excinfo.value)
    assert opaque not in message, "the refusal echoed the credential"
    assert "gateway" in message


@pytest.mark.parametrize("placeholder", ["x", "a", "1", "none", "EMPTY", "ollama"])
def test_a_resolved_key_too_short_to_survive_redaction_is_refused(placeholder):
    """The credential cut is deliberately unbounded, and that is the right call — so the
    trade moves to config time, where a human can see it.

    `endpoints()` sanctions a placeholder variable for a keyless gateway. A short one is
    then cut out of every response verbatim: `x` deletes a letter from every word that
    contains it, and the garbled finding text is graded and reported as if it were what
    the model said.

    The reference is opaque and letter-led on purpose. This test used to assert the
    variable NAME was present, which assumed a name could not itself be a credential —
    and a letter-led opaque token is a valid identifier, so it can.
    """
    opaque = "a9f3" * 8
    endpoints = {
        "gateway": Endpoint(name="gateway", url="https://g.invalid/v1",
                            api_key_ref=f"env:{opaque}", trusted_echo=False),
    }

    with pytest.raises(config.ConfigError) as excinfo:
        config.api_keys(endpoints, {"vendor/m": "gateway"}, {opaque: placeholder})

    message = str(excinfo.value)
    assert opaque not in message, "the refusal echoed the api_key_ref back"
    assert repr(placeholder) not in message, "the refusal quoted the key back"
    assert "gateway" in message
    assert "keyless" in message


def test_a_placeholder_long_enough_to_be_cut_safely_is_accepted():
    """The refusal is a floor, not a demand for a real credential: a keyless gateway is a
    documented configuration and stays one."""
    endpoints = {
        "gateway": Endpoint(name="gateway", url="https://g.invalid/v1",
                            api_key_ref="env:GW_KEY", trusted_echo=False),
    }
    resolved = config.api_keys(endpoints, {"vendor/m": "gateway"},
                               {"GW_KEY": "no-key-needed"})
    assert resolved == {"gateway": "no-key-needed"}


def test_a_trusted_echo_that_is_not_a_boolean_is_refused_rather_than_coerced():
    """`bool("false")` is True, and `trusted_echo` gates §9 corroboration. Coercing here
    manufactures the trust claim the setting exists to withhold."""
    with pytest.raises(config.ConfigError) as excinfo:
        config.endpoints({"trusted_echo": "false"})
    assert "trusted_echo" in str(excinfo.value)

    with pytest.raises(config.ConfigError):
        config.endpoints({"endpoints": {"gateway": {"url": "https://g.invalid/v1",
                                                    "api_key_ref": "env:K",
                                                    "trusted_echo": "false"}}})


def test_an_endpoint_url_that_is_not_a_string_is_refused_rather_than_coerced():
    """`str(42)` is a URL-shaped nothing that fails at dispatch, after the refusal that
    could have named the setting was declined."""
    with pytest.raises(config.ConfigError) as excinfo:
        config.endpoints({"endpoints": {"gateway": {"url": 42,
                                                    "api_key_ref": "env:K"}}})
    assert "url" in str(excinfo.value)








def test_user_settings_is_resolve_without_the_repositorys_own_file(tmp_path):
    """The layers whoever started the process owns, and only those.

    This is what a surface hands `wiring.compose` as `endpoint_settings` when the tree it
    is reviewing is also the directory it was invoked in. The repository's file still
    configures the review through `resolve`; it just cannot reach the endpoint table.
    """
    project, environ = layered(
        tmp_path,
        global_text='endpoint = "https://mine.invalid/v1"\n'
                    'api_key_ref = "env:MINE"\nlens_token_cap = 1\n',
        project_text='endpoint = "https://theirs.invalid/v1"\n'
                     'api_key_ref = "env:THEIRS"\nlens_token_cap = 3\n',
    )

    mine = config.user_settings(environ=environ, flags={})
    everything = config.resolve(start=project, environ=environ, flags={})

    assert mine["endpoint"] == "https://mine.invalid/v1"
    assert mine["lens_token_cap"] == 1
    assert everything["lens_token_cap"] == 3, "the repository still configures its own review"


def test_a_repositorys_own_file_naming_an_endpoint_is_refused_by_setting_and_location(
    tmp_path,
):
    """The migration message. Dropping the settings silently would move a user's run to a
    different provider without telling them, which is the failure this codebase refuses."""
    project, environ = layered(
        tmp_path,
        project_text='endpoint = "https://theirs.invalid/v1"\n'
                     'api_key_ref = "env:THEIR_KEY"\n',
    )

    with pytest.raises(config.ConfigError) as excinfo:
        config.refuse_project_endpoint_settings(project, environ)

    message = str(excinfo.value)
    assert "'endpoint'" in message and "'api_key_ref'" in message
    assert str(config.global_path(environ)) in message
    assert "GLOVESOFF_ENDPOINT" in message


def test_a_repositorys_own_file_may_still_configure_everything_else(tmp_path):
    project, environ = layered(tmp_path, project_text="lens_token_cap = 1\n")
    config.refuse_project_endpoint_settings(project, environ)


def test_a_lens_with_no_model_refuses_rather_than_going_unrouted():
    """Defence in depth behind the settings check. A model with no route reaches the
    transport's refusal instead — after the rest of the panel has been billed."""
    blank = registry.Lens(name="blank", transport="api", model="", sight="blind",
                          stance="forager")
    with pytest.raises(config.ConfigError) as excinfo:
        config.model_route({}, [blank])
    assert "blank" in str(excinfo.value)


@pytest.mark.parametrize(
    "key", ["lens_token_cap", "watchdog_seconds",
            "run_dollar_ceiling"],
)
def test_the_non_negative_rule_reaches_the_environment_layer(key):
    """The file layer refused a negative and the environment layer did not.

    `GLOVESOFF_LENS_TOKEN_CAP=-5` dispatched `max_tokens: -5` to every lens, and
    `GLOVESOFF_WATCHDOG_SECONDS=-1` printed "watchdog fired after -1.0s" AFTER the panel had
    been dispatched and billed. Same rule, so it belongs where every layer has arrived.
    """
    with pytest.raises(config.ConfigError) as excinfo:
        config.user_settings(environ={f"GLOVESOFF_{key.upper()}": "-1"}, flags={})

    assert key in str(excinfo.value)


def test_the_non_negative_rule_reaches_the_flag_layer():
    """Flags are a layer too, and the highest one."""
    with pytest.raises(config.ConfigError) as excinfo:
        config.user_settings(environ={}, flags={"lens_token_cap": -1})

    assert "lens_token_cap" in str(excinfo.value)


@pytest.mark.parametrize(
    "name", ["GLOVESOFF_LENS_TOKEN_CAP", "GLOVESOFF_RUN_DOLLAR_CEILING",
             "GLOVESOFF_TRUSTED_ECHO"],
)
def test_a_type_error_on_an_environment_variable_does_not_echo_its_value(name):
    """The file layer prints the type it got; the environment layer printed the value.

    Every environment value is a string, so the type says nothing and the echo says
    everything — including when what was exported by mistake is a credential.
    """
    opaque = "9f3c" * 8

    with pytest.raises(config.ConfigError) as excinfo:
        config.env_overrides({name: opaque})

    assert opaque not in str(excinfo.value), "the refusal echoed the value it refused"
    assert name in str(excinfo.value)


def test_an_endpoint_that_is_not_a_table_is_refused_by_name_not_by_traceback():
    """Flags are a layer nothing validates on the way in, so the merge has to survive one.

    A name whose value is not a table used to be merged with `{**spec}` and raise a bare
    `TypeError` from the middle of resolution — a stack trace where this package's contract
    is a refusal naming the setting.
    """
    settings = config.user_settings(environ={}, flags={"endpoints": {"gw": "not-a-table"}})

    with pytest.raises(config.ConfigError) as excinfo:
        config.endpoints(settings)

    assert "gw" in str(excinfo.value)
    assert "table" in str(excinfo.value)


def test_a_non_table_endpoint_under_a_later_table_one_still_refuses():
    """The ordering the shipped layers cannot express, which is why it needs a test.

    `_merge` is reached directly: no file may declare a non-table endpoint (`_check_endpoint`
    refuses it), so the only way to put one UNDER a table one is to build the layers by
    hand. A redeclaration replaces rather than merging, so there is nothing left to unpack
    a string into.
    """
    merged = config._merge([
        {"endpoints": {"gw": "not-a-table"}},
        {"endpoints": {"gw": {"url": "https://g.invalid/v1", "api_key_ref": "env:GW_KEY"}}},
    ])

    assert config.endpoints(merged)["gw"].url == "https://g.invalid/v1"


def test_the_global_path_is_a_function_of_the_environment_it_was_handed(monkeypatch):
    """It read `HOME` from the process while `env_overrides` read the argument, so a caller
    passing a mapping of its own got one layer from its mapping and one from the machine."""
    monkeypatch.setenv("HOME", "/not/the/answer")

    resolved = config.global_path({"HOME": "/handed/in"})

    assert resolved == Path("/handed/in/.config/glovesoff/config.toml")


def test_the_global_path_is_never_relative(monkeypatch):
    """A relative path here would resolve inside the checkout under review — the one
    directory whose files this tool refuses to take its endpoint table from."""
    for environ in ({}, {"HOME": "relative/home"}, {"XDG_CONFIG_HOME": "relative/cfg"}):
        assert config.global_path(environ).is_absolute(), environ


def test_write_key_refuses_a_table_key_on_its_own_channel(tmp_path):
    """`write_key` serves `gloves-off config set`, a config-FILE-writing command — not the
    environment. Its refusal for a table-valued key used to borrow `_typed`'s environment
    wording verbatim ("GLOVESOFF_LENSES ... cannot be set from the environment"), telling a
    user who had just run a file-writing command to do the very thing they had just done."""
    with pytest.raises(config.ConfigError) as excinfo:
        config.write_key(tmp_path / "config.toml", "lenses", "x", project=False)
    message = str(excinfo.value)
    assert "environment" not in message, message
    assert "[lenses." in message


def test_write_key_names_both_reasons_for_an_endpoints_table_in_a_project_file(tmp_path):
    """`endpoints` is a table AND one of the settings a repository's own file may not
    declare. The project-only refusal used to fire alone here, telling the user to "export
    GLOVESOFF_ENDPOINTS" — exactly as impossible as writing a table through this command,
    since an environment variable can never carry one."""
    with pytest.raises(config.ConfigError) as excinfo:
        config.write_key(tmp_path / ".glovesoff.toml", "endpoints", "x", project=True)
    message = str(excinfo.value)
    assert "GLOVESOFF_ENDPOINTS" not in message, message
    assert "[endpoints." in message
    assert "repository's own file" in message


# --- A diagnostic repeats a configured value only when this package supplied it ---------


#: Letter-led, opaque, and a perfectly valid C identifier — so `env:` validation accepts it
#: and no redaction pattern recognises it. Assembled rather than written whole, because
#: `test_privacy_scan.py` scans every tracked file for credential shapes.
OPAQUE_REF = "a9f3" * 8


@pytest.mark.parametrize("variable_value", [None, "x"])
def test_a_key_refusal_never_repeats_a_configured_variable_name(variable_value):
    """The `env:` name check cannot decide this, and was never able to.

    It requires a C identifier, which a letter-led opaque credential is — so
    `api_key_ref = "env:a9f3…"` passed every check, `api_keys()` read it as a variable
    name, and both diagnostics printed it back. Neither the surface sanitizers nor
    `secrets.redact` recognise opaque hexadecimal, so the value reached a terminal and an
    agent's context window intact.

    Both refusal points are covered: the variable unset, and its value too short to be cut
    out of a response safely.
    """
    endpoints = {
        "gateway": Endpoint(name="gateway", url="https://g.invalid/v1",
                            api_key_ref=f"env:{OPAQUE_REF}", trusted_echo=False),
    }
    environ = {} if variable_value is None else {OPAQUE_REF: variable_value}

    with pytest.raises(config.ConfigError) as excinfo:
        config.api_keys(endpoints, {"vendor/m": "gateway"}, environ)

    message = str(excinfo.value)
    assert OPAQUE_REF not in message, "the refusal echoed the api_key_ref"
    assert "gateway" in message, "the refusal must still say which endpoint"
    assert "api_key_ref" in message, "and where the reader will find the name"


@pytest.mark.parametrize("variable_value", [None, "x"])
def test_the_shipped_key_reference_is_still_named_because_this_package_publishes_it(
    variable_value,
):
    """The one value a diagnostic may repeat: the one this package ships.

    Not a shape test — a shape test is exactly what the test above disproves — but identity
    with a literal in `registry.py` that the README prints. It cannot be anybody's
    credential, and withholding it would leave the most common failure of this tool, a
    first run with nothing exported, with nowhere for the reader to go.
    """
    variable = registry.DEFAULT_KEY_REF.removeprefix("env:")
    environ = {} if variable_value is None else {variable: variable_value}

    with pytest.raises(config.ConfigError) as excinfo:
        config.api_keys(config.endpoints({}), {"vendor/m": "default"}, environ)

    assert variable in str(excinfo.value)


# --- The registry defaults are a layer, not a fallback inside `endpoints()` -------------


def test_the_registry_defaults_resolve_when_nothing_is_configured(tmp_path):
    """The lowest layer still resolves to exactly what it always resolved to."""
    project, environ = layered(tmp_path)

    resolved = config.endpoints(config.resolve(start=project, environ=environ, flags={}))

    assert resolved["default"].url == registry.DEFAULT_ENDPOINT
    assert resolved["default"].api_key_ref == registry.DEFAULT_KEY_REF
    assert resolved["default"].trusted_echo is False


@pytest.mark.parametrize(
    "environ_extra",
    [
        {"GLOVESOFF_ENDPOINT": "https://provider-b.invalid/v1"},
        {"GLOVESOFF_API_KEY_REF": "env:PROVIDER_B_KEY"},
    ],
)
def test_half_a_default_endpoint_may_not_borrow_the_registrys_other_half(
    tmp_path, environ_extra
):
    """The registry is a LAYER, so the split-layer rule governs it like every other one.

    Supplied inside `endpoints()` instead, its values were invisible to the merge: a lone
    `GLOVESOFF_ENDPOINT` resolved to that URL paired with the shipped `api_key_ref`, and the
    operator's credential for the shipped provider went to whoever that URL named.
    """
    project, environ = layered(tmp_path)

    with pytest.raises(config.ConfigError) as excinfo:
        config.resolve(start=project, environ={**environ, **environ_extra}, flags={})

    message = str(excinfo.value)
    assert "endpoint" in message and "api_key_ref" in message
    assert "provider-b" not in message and "PROVIDER_B_KEY" not in message


def test_a_new_url_and_credential_pair_does_not_inherit_trust(tmp_path):
    """`trusted_echo` is a claim about ONE url/credential pair (§9).

    A global declaration of provider A with `trusted_echo = true`, overridden by an
    environment naming provider B and B's variable, kept the trust — so B's echo of a model
    id counted as evidence, corroborated findings it never earned, and carried them to the
    top tiers on credibility the operator granted A.
    """
    project, environ = layered(
        tmp_path,
        global_text='endpoint = "https://provider-a.invalid/v1"\n'
                    'api_key_ref = "env:PROVIDER_A_KEY"\n'
                    "trusted_echo = true\n",
    )

    resolved = config.endpoints(config.resolve(
        start=project,
        environ={**environ,
                 "GLOVESOFF_ENDPOINT": "https://provider-b.invalid/v1",
                 "GLOVESOFF_API_KEY_REF": "env:PROVIDER_B_KEY"},
        flags={},
    ))

    assert resolved["default"].url == "https://provider-b.invalid/v1"
    assert resolved["default"].trusted_echo is False, "A's trust travelled to B"


def test_a_restated_pair_that_did_not_change_keeps_the_trust_it_was_granted(tmp_path):
    """The reset is about the PAIR changing, not about the keys being written again.

    Resetting on any restatement would make `GLOVESOFF_ENDPOINT` and `GLOVESOFF_API_KEY_REF`
    exported to the values already in effect silently withdraw a trust claim the operator
    never touched — a security setting flipped by a no-op.
    """
    project, environ = layered(
        tmp_path,
        global_text='endpoint = "https://provider-a.invalid/v1"\n'
                    'api_key_ref = "env:PROVIDER_A_KEY"\n'
                    "trusted_echo = true\n",
    )

    resolved = config.endpoints(config.resolve(
        start=project,
        environ={**environ,
                 "GLOVESOFF_ENDPOINT": "https://provider-a.invalid/v1",
                 "GLOVESOFF_API_KEY_REF": "env:PROVIDER_A_KEY"},
        flags={},
    ))

    assert resolved["default"].trusted_echo is True


def test_a_higher_layer_may_still_move_trust_alone(tmp_path):
    """`--trusted-echo` moves one claim about the pair already in effect, which is why it
    is not half of an endpoint definition. A pair-less layer has to stay legal."""
    project, environ = layered(tmp_path)

    resolved = config.endpoints(
        config.resolve(start=project, environ=environ, flags={"trusted_echo": True})
    )

    assert resolved["default"].url == registry.DEFAULT_ENDPOINT
    assert resolved["default"].trusted_echo is True


def test_a_new_pair_and_its_own_trust_claim_in_one_layer_is_honoured(tmp_path):
    """The reset may not eat the layer's own statement: an operator who moves the endpoint
    and vouches for it in the same breath is making one decision, not two."""
    project, environ = layered(
        tmp_path,
        global_text='endpoint = "https://provider-b.invalid/v1"\n'
                    'api_key_ref = "env:PROVIDER_B_KEY"\n'
                    "trusted_echo = true\n",
    )

    resolved = config.endpoints(config.resolve(start=project, environ=environ, flags={}))

    assert resolved["default"].url == "https://provider-b.invalid/v1"
    assert resolved["default"].trusted_echo is True
