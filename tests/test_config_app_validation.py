"""Characterization tests for app-format config validation.

They pin what `validate_config` returns for a config whose root key is `app`:
the ordered list of error strings, each text included, and the exception a
malformed config raises. Nothing here says the behaviour is ideal; it says a
change to it must be deliberate.
"""

import copy

import pytest

from composeio import config as config_module
from composeio.config import _validate_app_config, validate_config

MODES = config_module._VALID_NAMESPACE_MODES


def app(*namespaces, **extra):
    cfg = {"app": {"id": "demo"}, "namespaces": list(namespaces)}
    cfg.update(extra)
    return cfg


def errors_for(*namespaces, **extra):
    return _validate_app_config(app(*namespaces, **extra))


def message_of(operation):
    """The text Python itself gives for a failing primitive operation."""
    with pytest.raises(Exception) as caught:
        operation()
    return type(caught.value), str(caught.value)


def raised_by(cfg):
    with pytest.raises(Exception) as caught:
        _validate_app_config(cfg)
    return type(caught.value), str(caught.value)


# --- the app block -----------------------------------------------------------

class TestAppBlock:
    def test_minimal_valid(self):
        assert _validate_app_config({"app": {"id": "demo"}}) == []

    def test_missing_id(self):
        assert _validate_app_config({"app": {}}) == ["Missing required field: app.id"]

    def test_id_is_checked_by_presence_not_value(self):
        for value in (None, "", 0, [], {}):
            assert _validate_app_config({"app": {"id": value}}) == []

    def test_no_app_key_is_treated_as_empty_block(self):
        assert _validate_app_config({}) == ["Missing required field: app.id"]

    @pytest.mark.parametrize("block", [None, "demo", ["id"], 0, 1.5, True, ("id",)])
    def test_app_not_a_dict_stops_validation(self, block):
        # Nothing after the app block is looked at, not even a broken list.
        cfg = {"app": block, "namespaces": None, "bindings": None}
        assert _validate_app_config(cfg) == [
            "'app' must be a dict with at least 'id' field"
        ]

    def test_missing_id_does_not_stop_validation(self):
        cfg = {"app": {}, "namespaces": [{}], "bindings": [{}]}
        assert _validate_app_config(cfg) == [
            "Missing required field: app.id",
            "namespaces[0]: missing 'name'",
            "bindings[0]: missing 'source'",
            "bindings[0]: missing 'target'",
        ]

    def test_unknown_keys_are_ignored(self):
        cfg = {"app": {"id": "demo", "colour": "red", 7: 8}, "extra": 1, 3: 4, None: 5}
        assert _validate_app_config(cfg) == []

    def test_validate_config_dispatches_on_app_key(self):
        cfg = {"app": {}, "module": "m", "role": "nonsense"}
        assert validate_config(cfg) == ["Missing required field: app.id"]

    def test_validate_config_dispatches_even_when_app_is_none(self):
        assert validate_config({"app": None}) == [
            "'app' must be a dict with at least 'id' field"
        ]

    @pytest.mark.parametrize("cfg", [None, [], "app", 5])
    def test_config_not_a_dict_raises(self, cfg):
        assert raised_by(cfg) == message_of(lambda: cfg.get)

    def test_returns_a_new_list_each_call(self):
        cfg = {"app": {"id": "demo"}}
        first = _validate_app_config(cfg)
        first.append("mine")
        assert _validate_app_config(cfg) == []

    def test_input_is_not_changed(self):
        cfg = app(
            {"name": "_app/a", "export": True, "route_external": True,
             "access": {"publish": "x", "subscribe": [1]}, "retention": -1,
             "mode": "nope", "state_engine": {"values": []}},
            {"name": ""},
            bindings=[{"source": "a"}, {}],
        )
        before = copy.deepcopy(cfg)
        _validate_app_config(cfg)
        assert cfg == before


# --- the namespaces list -------------------------------------------------------

class TestNamespaceList:
    def test_missing_or_empty_list(self):
        assert _validate_app_config({"app": {"id": "d"}, "namespaces": []}) == []
        assert _validate_app_config({"app": {"id": "d"}, "namespaces": ()}) == []

    @pytest.mark.parametrize("value", [None, 5, 1.5, True])
    def test_not_iterable_raises(self, value):
        cfg = {"app": {"id": "d"}, "namespaces": value}
        assert raised_by(cfg) == message_of(lambda: enumerate(value))

    def test_a_string_or_dict_is_walked_item_by_item(self):
        # Each character, or each key, is a non-dict entry and is skipped.
        assert _validate_app_config({"app": {"id": "d"}, "namespaces": "abc"}) == []
        cfg = {"app": {"id": "d"}, "namespaces": {"name": "", "export": True}}
        assert _validate_app_config(cfg) == []

    def test_non_dict_entries_are_skipped_but_counted(self):
        assert errors_for(None, "text", 5, ["name"], {"name": ""}, {}) == [
            "namespaces[4]: missing 'name'",
            "namespaces[5]: missing 'name'",
        ]

    @pytest.mark.parametrize("name", ["", None, 0, [], {}, False, 0.0])
    def test_falsy_name_reports_once_and_skips_the_rest(self, name):
        ns = {"name": name, "export": True, "mode": "nope", "retention": -1,
              "route_as": None, "state_engine": "nope", "access": {"publish": 1}}
        assert errors_for(ns) == ["namespaces[0]: missing 'name'"]

    @pytest.mark.parametrize("name", [5, 1.5, True, ["a"], {"a": 1}, ("a",)])
    def test_truthy_non_string_name_raises(self, name):
        cfg = app({"name": name})
        assert raised_by(cfg) == message_of(lambda: name.startswith)

    def test_errors_follow_list_order(self):
        result = errors_for(
            {"name": "b", "export": True},
            {},
            {"name": "a", "import": True},
        )
        assert result == [
            "namespaces[0] ('b'): exported namespace must have a state_engine defined",
            "namespaces[1]: missing 'name'",
            "namespaces[2] ('a'): imported namespace must have a state_engine defined",
        ]

    def test_duplicate_names_are_not_reported(self):
        ns = {"name": "same", "state_engine": "binary"}
        assert errors_for(ns, dict(ns), dict(ns)) == []

    def test_non_string_and_unknown_keys_are_ignored(self):
        ns = {"name": "a", 1: 2, None: 3, ("t",): 4, "colour": "red"}
        assert errors_for(ns) == []

    def test_a_raise_in_a_later_entry_discards_earlier_errors(self):
        cfg = app({"name": ""}, {"name": 5})
        with pytest.raises(AttributeError):
            _validate_app_config(cfg)


# --- export and import ---------------------------------------------------------

P = "namespaces[0] ('n')"
PA = "namespaces[0] ('_app/n')"
V1 = f"{P}: exported namespace must have a state_engine defined"
V2 = f"{P}: imported namespace must have a state_engine defined"
V3 = f"{P}: export_as is only valid when export is true"
V4 = f"{P}: import_from is only valid when import is true"
V5 = (f"{P}: bidirectional namespace cannot have "
      "different export_as and import_from values")
V6 = (f"{PA}: _app/ namespaces cannot be exported directly. "
      "Use route_external with route_as to bridge explicitly.")
V7 = (f"{PA}: route_as is required when routing an "
      "_app/ namespace to external bus.")
V8 = ("{}: route_as must not start with _app/ "
      "— the external name must be outside the private boundary.")
V9 = (f"{P}: route_external is only valid on _app/ namespaces. "
      "Use export instead.")

TRUTHY = [True, 1, "yes", "false", [0], {"a": 1}, 0.5]
FALSY = [False, 0, "", None, [], {}, 0.0]


class TestExportImport:
    @pytest.mark.parametrize("flag", TRUTHY)
    def test_export_needs_state_engine(self, flag):
        assert errors_for({"name": "n", "export": flag}) == [V1]

    @pytest.mark.parametrize("flag", TRUTHY)
    def test_import_needs_state_engine(self, flag):
        assert errors_for({"name": "n", "import": flag}) == [V2]

    @pytest.mark.parametrize("flag", FALSY)
    def test_falsy_flags_are_off(self, flag):
        assert errors_for({"name": "n", "export": flag, "import": flag}) == []

    def test_both_without_state_engine(self):
        assert errors_for({"name": "n", "export": True, "import": True}) == [V1, V2]

    @pytest.mark.parametrize("engine", ["binary", None, 0, [], {"type": "x"}])
    def test_state_engine_key_present_is_enough(self, engine):
        ns = {"name": "n", "export": True, "import": True, "state_engine": engine}
        assert errors_for(ns) == []

    @pytest.mark.parametrize("value", ["x", None, "", 0])
    def test_export_as_without_export(self, value):
        assert errors_for({"name": "n", "export_as": value}) == [V3]
        assert errors_for({"name": "n", "export_as": value, "export": False}) == [V3]

    @pytest.mark.parametrize("value", ["x", None, "", 0])
    def test_import_from_without_import(self, value):
        assert errors_for({"name": "n", "import_from": value}) == [V4]
        assert errors_for({"name": "n", "import_from": value, "import": 0}) == [V4]

    def test_both_aliases_without_flags(self):
        ns = {"name": "n", "export_as": "x", "import_from": "y"}
        assert errors_for(ns) == [V3, V4]

    def test_bidirectional_with_different_aliases(self):
        ns = {"name": "n", "export": True, "import": True, "state_engine": "binary",
              "export_as": "x", "import_from": "y"}
        assert errors_for(ns) == [V5]

    def test_bidirectional_with_equal_aliases(self):
        ns = {"name": "n", "export": True, "import": True, "state_engine": "binary",
              "export_as": "x", "import_from": "x"}
        assert errors_for(ns) == []
        ns.update(export_as=None, import_from=None)
        assert errors_for(ns) == []

    def test_bidirectional_none_alias_differs_from_a_value(self):
        ns = {"name": "n", "export": True, "import": True, "state_engine": "binary",
              "export_as": None, "import_from": "x"}
        assert errors_for(ns) == [V5]

    @pytest.mark.parametrize("left,right", [(None, ""), ("", None), (0, ""), ("", []), (None, 0)])
    def test_bidirectional_empty_aliases_of_different_kinds_differ(self, left, right):
        ns = {"name": "n", "export": True, "import": True, "state_engine": "binary",
              "export_as": left, "import_from": right}
        assert errors_for(ns) == [V5]

    @pytest.mark.parametrize("dropped,expected", [
        ("export", [V3]),
        ("import", [V4]),
        ("export_as", []),
        ("import_from", []),
    ])
    def test_alias_clash_needs_all_four(self, dropped, expected):
        ns = {"name": "n", "export": True, "import": True, "state_engine": "binary",
              "export_as": "x", "import_from": "y"}
        del ns[dropped]
        assert errors_for(ns) == expected

    def test_all_export_import_faults_in_order(self):
        ns = {"name": "n", "export": True, "import": True,
              "export_as": "x", "import_from": "y"}
        assert errors_for(ns) == [V1, V2, V5]


# --- the private _app/ boundary --------------------------------------------------

class TestAppBoundary:
    @pytest.mark.parametrize("name,private", [
        ("_app/n", True), ("_app/", True), ("_app/a/b", True),
        ("_app", False), ("app/n", False), ("x/_app/n", False), ("_APP/n", False),
        (" _app/n", False),
    ])
    def test_which_names_are_private(self, name, private):
        result = errors_for({"name": name, "route_external": True, "route_as": "out"})
        expected = [] if private else [
            f"namespaces[0] ('{name}'): route_external is only valid on _app/ "
            "namespaces. Use export instead."
        ]
        assert result == expected

    def test_private_namespace_cannot_export(self):
        ns = {"name": "_app/n", "export": True, "state_engine": "binary"}
        assert errors_for(ns) == [V6]

    @pytest.mark.parametrize("flag", TRUTHY)
    def test_private_namespace_cannot_export_with_any_truthy_flag(self, flag):
        ns = {"name": "_app/n", "export": flag, "state_engine": "binary"}
        assert errors_for(ns) == [V6]

    def test_private_export_without_state_engine(self):
        assert errors_for({"name": "_app/n", "export": True}) == [
            f"{PA}: exported namespace must have a state_engine defined", V6]

    def test_private_import_is_allowed(self):
        ns = {"name": "_app/n", "import": True, "state_engine": "binary"}
        assert errors_for(ns) == []

    @pytest.mark.parametrize("flag", TRUTHY)
    def test_route_external_needs_route_as(self, flag):
        assert errors_for({"name": "_app/n", "route_external": flag}) == [V7]

    @pytest.mark.parametrize("flag", FALSY)
    def test_falsy_route_external_is_off(self, flag):
        assert errors_for({"name": "_app/n", "route_external": flag}) == []
        assert errors_for({"name": "n", "route_external": flag}) == []

    def test_route_as_alone_is_fine_on_private(self):
        assert errors_for({"name": "_app/n", "route_as": "out"}) == []
        assert errors_for({"name": "_app/n", "route_as": ""}) == []

    @pytest.mark.parametrize("target", ["_app/x", "_app/"])
    def test_route_as_must_leave_the_boundary(self, target):
        ns = {"name": "_app/n", "route_external": True, "route_as": target}
        assert errors_for(ns) == [V8.format(PA)]

    def test_route_as_only_checks_the_start(self):
        ns = {"name": "_app/n", "route_external": True, "route_as": "x/_app/y"}
        assert errors_for(ns) == []
        ns["route_as"] = "_app"
        assert errors_for(ns) == []

    @pytest.mark.parametrize("target", [None, 5, ["_app/x"], {"a": 1}, True])
    @pytest.mark.parametrize("name", ["n", "_app/n"])
    def test_route_as_not_a_string_raises(self, name, target):
        cfg = app({"name": name, "route_as": target})
        assert raised_by(cfg) == message_of(lambda: target.startswith)

    def test_public_namespace_cannot_route(self):
        assert errors_for({"name": "n", "route_external": True}) == [V9]
        assert errors_for({"name": "n", "route_as": "out"}) == [V9]
        assert errors_for({"name": "n", "route_as": "out", "route_external": False}) == [V9]
        assert errors_for({"name": "n", "route_as": "out", "route_external": True}) == [V9]

    def test_public_namespace_routing_into_boundary(self):
        assert errors_for({"name": "n", "route_as": "_app/x"}) == [V8.format(P), V9]

    def test_all_private_faults_in_order(self):
        ns = {"name": "_app/n", "export": True, "import": True,
              "export_as": "a", "import_from": "b",
              "route_external": True, "route_as": "_app/x"}
        assert errors_for(ns) == [
            f"{PA}: exported namespace must have a state_engine defined",
            f"{PA}: imported namespace must have a state_engine defined",
            f"{PA}: bidirectional namespace cannot have "
            "different export_as and import_from values",
            V6,
            V8.format(PA),
        ]
        del ns["route_as"]
        assert errors_for(ns)[3:] == [V6, V7]


# --- state engine --------------------------------------------------------------

class TestStateEngine:
    def test_every_builtin_engine_is_accepted(self):
        for engine in sorted(config_module._VALID_BUILTIN_ENGINES):
            assert errors_for({"name": "n", "state_engine": engine}) == []

    def test_builtin_engine_names(self):
        assert config_module._VALID_BUILTIN_ENGINES == {
            "binary", "tri_level", "stop_light", "continuous_0_255",
            "continuous_0_100", "json"}

    @pytest.mark.parametrize("engine", ["nope", "", "Binary", "binary ", "enum"])
    def test_unknown_engine_name(self, engine):
        assert errors_for({"name": "n", "state_engine": engine}) == [
            f"{P}: unknown state engine '{engine}'"]

    @pytest.mark.parametrize("engine", [{}, {"values": ["a"]}, {"Type": "enum"}])
    def test_dict_without_type(self, engine):
        assert errors_for({"name": "n", "state_engine": engine}) == [
            f"{P}: state_engine dict missing 'type'"]

    def test_enum_without_values(self):
        assert errors_for({"name": "n", "state_engine": {"type": "enum"}}) == [
            f"{P}: enum state engine missing 'values'"]

    @pytest.mark.parametrize("engine", [
        {"type": "enum", "values": ["a", "b"]},
        {"type": "enum", "values": None},
        {"type": "enum", "values": []},
        {"type": "other"},
        {"type": None},
        {"type": "Enum"},
        {"type": ["enum"]},
    ])
    def test_accepted_dict_engines(self, engine):
        assert errors_for({"name": "n", "state_engine": engine}) == []

    @pytest.mark.parametrize("engine", [None, 5, 1.5, True, ["binary"], ("nope",)])
    def test_other_types_are_not_checked(self, engine):
        assert errors_for({"name": "n", "state_engine": engine}) == []


# --- mode and retention ----------------------------------------------------------

def bad_mode(value):
    return f"{P}: invalid mode '{value}'. Valid: {MODES}"


RET_INT = f"{P}: retention must be int >= 0"
RET_LOG = f"{P}: retention is only valid when mode='log'"


class TestModeAndRetention:
    def test_mode_names(self):
        assert MODES == {"state", "event_only", "log"}

    @pytest.mark.parametrize("mode", ["state", "event_only", "log"])
    def test_valid_modes(self, mode):
        assert errors_for({"name": "n", "mode": mode}) == []

    @pytest.mark.parametrize("mode", ["nope", "", "State", None, 5, 0, False, ("log",), frozenset({"log"})])
    def test_invalid_mode(self, mode):
        assert errors_for({"name": "n", "mode": mode}) == [bad_mode(mode)]

    @pytest.mark.parametrize("mode", [["log"], {"log": 1}, [], {}])
    def test_unhashable_mode_raises(self, mode):
        cfg = app({"name": "n", "mode": mode})
        assert raised_by(cfg) == message_of(lambda: mode in MODES)

    @pytest.mark.parametrize("retention", [0, 1, 10**9, True, False])
    def test_valid_retention_on_log(self, retention):
        assert errors_for({"name": "n", "mode": "log", "retention": retention}) == []

    @pytest.mark.parametrize("retention", [-1, "5", 1.5, None, [1], {}, 0.0, -0.5])
    def test_retention_must_be_a_non_negative_int(self, retention):
        ns = {"name": "n", "mode": "log", "retention": retention}
        assert errors_for(ns) == [RET_INT]

    @pytest.mark.parametrize("mode", ["state", "event_only"])
    def test_retention_only_on_log(self, mode):
        assert errors_for({"name": "n", "mode": mode, "retention": 5}) == [RET_LOG]

    def test_retention_without_mode_uses_the_default_mode(self):
        assert errors_for({"name": "n", "retention": 5}) == [RET_LOG]
        assert errors_for({"name": "n", "retention": -5}) == [RET_INT, RET_LOG]

    def test_retention_with_invalid_mode(self):
        ns = {"name": "n", "mode": None, "retention": "x"}
        assert errors_for(ns) == [bad_mode(None), RET_INT, RET_LOG]


# --- access policy -------------------------------------------------------------

PUB = f"{P}: access.publish must be a list of strings"
SUB = f"{P}: access.subscribe must be 'any' or a list of strings"


class TestAccess:
    @pytest.mark.parametrize("access", [None, "any", ["publish"], 5, {}, {"other": 1}])
    def test_nothing_to_check(self, access):
        assert errors_for({"name": "n", "access": access}) == []

    @pytest.mark.parametrize("publish", [[], ["a"], ["a", "b", ""]])
    def test_valid_publish(self, publish):
        assert errors_for({"name": "n", "access": {"publish": publish}}) == []

    @pytest.mark.parametrize("publish", [
        "any", "abc", None, 5, ("a",), {"a": 1}, [1], ["a", None], [["a"]], ["a", 2, "b"]])
    def test_invalid_publish(self, publish):
        assert errors_for({"name": "n", "access": {"publish": publish}}) == [PUB]

    @pytest.mark.parametrize("subscribe", ["any", [], ["a"], ["a", "b"]])
    def test_valid_subscribe(self, subscribe):
        assert errors_for({"name": "n", "access": {"subscribe": subscribe}}) == []

    @pytest.mark.parametrize("subscribe", [
        "all", "", "ANY", None, 5, ("a",), {"a": 1}, [1], ["a", None], ["any", 2]])
    def test_invalid_subscribe(self, subscribe):
        assert errors_for({"name": "n", "access": {"subscribe": subscribe}}) == [SUB]

    def test_both_invalid_in_order(self):
        ns = {"name": "n", "access": {"subscribe": "all", "publish": "any"}}
        assert errors_for(ns) == [PUB, SUB]


# --- every namespace fault at once ---------------------------------------------

def test_every_namespace_fault_in_order():
    ns = {
        "name": "n",
        "export": True, "import": True, "export_as": "a", "import_from": "b",
        "route_external": True, "route_as": "_app/x",
        "mode": "nope", "retention": -1,
        "access": {"publish": "x", "subscribe": "x"},
    }
    assert errors_for(ns) == [
        V1, V2, V5, V8.format(P), V9, bad_mode("nope"), RET_INT, RET_LOG, PUB, SUB]
    ns["state_engine"] = "nope"
    assert errors_for(ns) == [
        V5, V8.format(P), V9, f"{P}: unknown state engine 'nope'",
        bad_mode("nope"), RET_INT, RET_LOG, PUB, SUB]


def test_name_is_quoted_as_written():
    result = errors_for({"name": "it's \"odd\" é", "export": True})
    assert result == [
        "namespaces[0] ('it's \"odd\" é'): "
        "exported namespace must have a state_engine defined"]


def test_index_is_the_position_in_the_list():
    namespaces = [{"name": f"n{i}", "state_engine": "binary"} for i in range(11)]
    namespaces.append({"name": "last", "export_as": "x"})
    assert errors_for(*namespaces) == [
        "namespaces[11] ('last'): export_as is only valid when export is true"]


# --- bindings --------------------------------------------------------------------

class TestBindings:
    def test_missing_or_empty(self):
        assert errors_for() == []
        assert errors_for(bindings=[]) == []
        assert errors_for(bindings=()) == []

    def test_complete_binding(self):
        assert errors_for(bindings=[{"source": "a", "target": "b", "other": 1}]) == []

    def test_presence_not_value(self):
        assert errors_for(bindings=[{"source": None, "target": ""}]) == []

    def test_missing_fields_in_order(self):
        assert errors_for(bindings=[{"target": "b"}, {"source": "a"}, {}, {"source": 1, "target": 2}]) == [
            "bindings[0]: missing 'source'",
            "bindings[1]: missing 'target'",
            "bindings[2]: missing 'source'",
            "bindings[2]: missing 'target'",
        ]

    def test_bindings_come_after_namespaces(self):
        assert errors_for({"name": ""}, bindings=[{}]) == [
            "namespaces[0]: missing 'name'",
            "bindings[0]: missing 'source'",
            "bindings[0]: missing 'target'",
        ]

    @pytest.mark.parametrize("value", [None, 5, 1.5, True])
    def test_not_iterable_raises(self, value):
        cfg = app(bindings=value)
        assert raised_by(cfg) == message_of(lambda: enumerate(value))

    @pytest.mark.parametrize("binding", [None, 5, 1.5, True])
    def test_binding_without_membership_raises(self, binding):
        cfg = app(bindings=[{}, binding])
        assert raised_by(cfg) == message_of(lambda: "source" in binding)

    def test_any_container_is_asked_for_membership(self):
        # A list, a set or a string answers `in` its own way; none is refused.
        assert errors_for(bindings=[["source", "target"]]) == []
        assert errors_for(bindings=[{"source"}]) == ["bindings[0]: missing 'target'"]
        assert errors_for(bindings=["source to target", "target"]) == [
            "bindings[1]: missing 'source'"]

    def test_a_dict_of_bindings_is_walked_by_key(self):
        assert errors_for(bindings={"source": 1, "x": 2}) == [
            "bindings[0]: missing 'target'",
            "bindings[1]: missing 'source'",
            "bindings[1]: missing 'target'",
        ]

    def test_a_raise_in_namespaces_comes_before_bindings(self):
        cfg = app({"name": 5}, bindings=None)
        with pytest.raises(AttributeError):
            _validate_app_config(cfg)


# --- through the public entry point ----------------------------------------------

def test_validate_config_returns_the_same_list():
    cfg = app(
        {"name": "_app/n", "export": True, "route_external": True},
        {"name": "pub", "import": True, "state_engine": {"type": "enum"},
         "mode": "log", "retention": 3,
         "access": {"publish": ["a"], "subscribe": "any"}},
        bindings=[{"source": "pub"}],
    )
    expected = [
        "namespaces[0] ('_app/n'): exported namespace must have a state_engine defined",
        "namespaces[0] ('_app/n'): _app/ namespaces cannot be exported directly. "
        "Use route_external with route_as to bridge explicitly.",
        "namespaces[0] ('_app/n'): route_as is required when routing an "
        "_app/ namespace to external bus.",
        "namespaces[1] ('pub'): enum state engine missing 'values'",
        "bindings[0]: missing 'target'",
    ]
    assert validate_config(cfg) == expected
    assert _validate_app_config(cfg) == expected
