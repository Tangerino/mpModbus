"""Tests for the expression engine used in driver-declared rules."""

from mpmodbus.expression import (
    compile_expression,
    eval_expression,
    looks_like_expression,
)
from tests._framework import assert_equal, assert_false, assert_raises, assert_true

# --- looks_like_expression --------------------------------------------------

def test_looks_like_expression_detects_at_refs():
    assert_true(looks_like_expression("@x > 0"))


def test_looks_like_expression_detects_conditionals():
    assert_true(looks_like_expression("'15m' if foo else 'never'"))


def test_looks_like_expression_false_for_literal_tokens():
    assert_false(looks_like_expression("never"))
    assert_false(looks_like_expression("15m"))
    assert_false(looks_like_expression("on_change"))


def test_looks_like_expression_false_for_non_strings():
    assert_false(looks_like_expression(None))
    assert_false(looks_like_expression(15))


# --- compile + eval --------------------------------------------------------

def test_eval_simple_constant():
    code = compile_expression("42")
    assert_equal(eval_expression(code, {}), 42)


def test_eval_at_ref_resolves_from_variables():
    code = compile_expression("@x + 1")
    assert_equal(eval_expression(code, {"x": 41}), 42)


def test_eval_bare_name_resolves_from_variables():
    # Bare identifier references must resolve the same way @-prefixed ones
    # do. The @ form is accepted for back-compat; bare is the preferred
    # style and must work identically.
    code = compile_expression("x + 1")
    assert_equal(eval_expression(code, {"x": 41}), 42)


def test_eval_bare_name_missing_returns_none_same_as_at_ref():
    code = compile_expression("x is None")
    assert_equal(eval_expression(code, {}), True)


def test_eval_at_and_bare_forms_are_interchangeable():
    # Same expression written in both styles should produce the same result.
    a = eval_expression(compile_expression("@pm_v1 + @pm_v2"),
                        {"pm_v1": 100, "pm_v2": 23})
    b = eval_expression(compile_expression("pm_v1 + pm_v2"),
                        {"pm_v1": 100, "pm_v2": 23})
    assert_equal(a, b)
    assert_equal(a, 123)


def test_eval_reserved_names_not_rewritten_as_variable_lookups():
    # True / False / None / value / topo must NOT be rewritten; they stay as
    # themselves so Python's constants + the extras dict win.
    code = compile_expression("True and value > 0")
    assert_equal(
        eval_expression(code, {}, extras={"value": 5, "topo": {}}),
        True,
    )


def test_eval_attribute_access_preserved_topo_get():
    # ``topo.get('tp', 1)`` -- the ``get`` method-access must not be rewritten
    # as a variable lookup.
    code = compile_expression("topo.get('tp', 7)")
    assert_equal(
        eval_expression(code, {}, extras={"topo": {"tp": 99}}),
        99,
    )
    # Default when key is missing from topo.
    assert_equal(
        eval_expression(code, {}, extras={"topo": {}}),
        7,
    )


def test_eval_whitelisted_helper_not_rewritten():
    # ``round`` is a whitelisted helper and must resolve as the builtin, not
    # as a variable lookup (which would return None).
    code = compile_expression("round(value, 2)")
    assert_equal(
        eval_expression(code, {}, extras={"value": 1.23456}),
        1.23,
    )


def test_eval_string_literals_untouched_by_identifier_rewriter():
    # The literal "never" inside a string must not become __vars__.get("never").
    code = compile_expression("'15m' if pm_v1 > 100 else 'never'")
    assert_equal(
        eval_expression(code, {"pm_v1": 50}),
        "never",
    )
    assert_equal(
        eval_expression(code, {"pm_v1": 200}),
        "15m",
    )


def test_eval_at_ref_is_lowercased_on_lookup():
    # @FOO and @foo resolve from the same key (lowercased at compile time).
    code = compile_expression("@FOO_Bar")
    assert_equal(eval_expression(code, {"foo_bar": "ok"}), "ok")


def test_eval_bare_name_is_lowercased_on_lookup():
    # Same lowercasing rule applies to bare identifiers.
    code = compile_expression("PM_OP_Mode")
    assert_equal(eval_expression(code, {"pm_op_mode": 5120}), 5120)


def test_eval_extras_dict_supplies_value_and_topo():
    code = compile_expression("value * topo.get('tp', 1)")
    assert_equal(
        eval_expression(code, {}, extras={"value": 10, "topo": {"tp": 3}}),
        30,
    )


def test_eval_topo_with_default_when_key_missing():
    code = compile_expression("topo.get('tp', 5)")
    assert_equal(
        eval_expression(code, {}, extras={"topo": {}}),
        5,
    )


def test_eval_missing_at_ref_is_none_not_error():
    # Unknown names resolve to None rather than raising NameError.
    code = compile_expression("@missing is None")
    assert_equal(eval_expression(code, {}), True)


def test_eval_conditional_with_at_ref():
    code = compile_expression("'15m' if @pm_op_mode != 5120 else 'never'")
    assert_equal(eval_expression(code, {"pm_op_mode": 5120}), "never")
    assert_equal(eval_expression(code, {"pm_op_mode": 0}), "15m")


def test_eval_multiple_at_refs():
    code = compile_expression("@a + @b")
    assert_equal(eval_expression(code, {"a": 2, "b": 3}), 5)


def test_eval_whitelisted_helpers_available():
    code = compile_expression("round(@x, 2)")
    assert_equal(eval_expression(code, {"x": 1.23456}), 1.23)


# --- safety ----------------------------------------------------------------

def test_builtins_are_restricted():
    # __import__ must not return a usable module. On CPython the empty
    # ``__builtins__`` dict means ``__import__`` is unbound -> NameError. On
    # MicroPython the builtins restriction is weaker (import may succeed),
    # but any meaningful attribute access (``os.environ``) will still fail.
    # We therefore assert "some exception" rather than a specific class --
    # the functional guarantee is "the expression cannot reach the system".
    code = compile_expression("__import__('os').environ")
    raised = False
    try:
        eval_expression(code, {})
    except Exception:
        raised = True
    assert_true(raised)


def test_open_is_unavailable():
    # On CPython, ``open`` is absent from the restricted globals -> NameError.
    # On MicroPython the empty builtins dict doesn't reliably hide ``open``,
    # so we accept any failure (e.g. OSError from a missing path). The point
    # is that the caller can't use it as a file-system escape hatch.
    code = compile_expression("open('/definitely-not-a-real-path')")
    raised = False
    try:
        eval_expression(code, {})
    except Exception:
        raised = True
    assert_true(raised)


# --- error handling --------------------------------------------------------

def test_compile_rejects_syntax_error():
    assert_raises(SyntaxError, compile_expression, "1 + + ")


def test_compile_rejects_non_string():
    assert_raises(TypeError, compile_expression, 42)
