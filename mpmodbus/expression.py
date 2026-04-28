"""Safe expression evaluation for driver-declared rules.

Driver JSON ships Python-flavored conditional expressions. Point names may
be referenced either as **bare identifiers** (preferred) or **with a
``@`` prefix** (legacy, kept for back-compat). Both forms resolve to the
same variable lookup:

    "persist":     "'15m' if pm_op_mode  != 5120 else 'never'"      # bare
    "persist":     "'15m' if @pm_op_mode != 5120 else 'never'"      # legacy
    "scale":       "value * topo.get('tp', 1) * topo.get('tc', 1)"
    "post_script": "value + 1"

We pre-compile each expression once at driver load with the built-in
``compile()`` and later evaluate it with the built-in ``eval()`` against a
locked-down globals dict plus per-call locals carrying variable values,
the current ``value`` being transformed, and the device-scoped ``topo``
dict.

**Rewriting rules** (applied at compile time by a small hand-rolled
tokenizer -- no regex, so MicroPython ports with a minimal ``re`` module
still work):

* ``@name``  -> ``__vars__.get("name")``
* Bare identifiers *not* in the reserved set (``True`` / ``False`` /
  ``None`` / Python keywords / whitelisted helpers / ``value`` / ``topo``
  / ``__vars__``) and not appearing after ``.`` (attribute access) are
  also rewritten to ``__vars__.get("name")``.
* Identifiers are lowercased on rewrite so both ``@pm_v1`` and ``@PM_V1``
  (and bare ``pm_v1`` / ``PM_V1``) all resolve from the same key.
* Missing names return ``None`` rather than raising ``NameError`` --
  defensive evaluation keeps a single missing variable from aborting
  the whole decode pipeline.
* String literals, number literals (incl. scientific notation), and
  attribute method names (``topo.get``, ``"s".upper``) are preserved
  untouched.

Safety: ``__builtins__`` is replaced with an empty dict so expressions
cannot reach ``__import__``, ``open``, ``exec``, etc. A small whitelist
(``abs``, ``round``, ``min``, ``max``, ``int``, ``float``, ``str``,
``bool``, ``len``, ``sum``) plus ``True`` / ``False`` / ``None`` is made
available. Driver JSON is trusted input; treat this as defence-in-depth,
not a sandbox for hostile sources.
"""

# Identifiers that must NOT be rewritten to variable lookups.
_RESERVED_NAMES = {
    # Python constants / keywords valid in expressions
    "True",
    "False",
    "None",
    "and",
    "or",
    "not",
    "in",
    "is",
    "if",
    "else",
    "elif",
    "for",
    "while",
    "lambda",
    # Whitelisted helpers present in _SAFE_GLOBALS
    "abs",
    "round",
    "min",
    "max",
    "int",
    "float",
    "str",
    "bool",
    "len",
    "sum",
    # Reserved context locals supplied via extras at eval time
    "value",
    "topo",
    # Our rewriter target
    "__vars__",
}


_SAFE_GLOBALS = {
    "__builtins__": {},
    "abs": abs,
    "round": round,
    "min": min,
    "max": max,
    "int": int,
    "float": float,
    "str": str,
    "bool": bool,
    "len": len,
    "sum": sum,
    "True": True,
    "False": False,
    "None": None,
}


def looks_like_expression(value):
    """Rough heuristic: true if ``value`` needs eval, false if it's a literal.

    Returns False for plain strings like ``"never"`` or ``"15m"``. Returns
    True for strings with ``@``, ``topo``, or a conditional.
    """
    if not isinstance(value, str):
        return False
    if "@" in value or "topo" in value:
        return True
    return " if " in value and " else " in value


# ---------------------------------------------------------------------------
# Tokenizer helpers (regex-free so MicroPython's minimal ``re`` isn't needed)
# ---------------------------------------------------------------------------


def _is_ident_start(c):
    # ASCII letters + underscore. Driver JSON doesn't use Unicode identifiers.
    return c == "_" or ("A" <= c <= "Z") or ("a" <= c <= "z")


def _is_ident_cont(c):
    return _is_ident_start(c) or ("0" <= c <= "9")


def _end_of_ident(source, start):
    j = start
    n = len(source)
    while j < n and _is_ident_cont(source[j]):
        j += 1
    return j


def _end_of_number(source, start):
    """Return the index past a numeric literal starting at ``start``.

    Handles integers, decimals, and scientific notation (``1.5e-10``).
    """
    j = start
    n = len(source)
    while j < n and (source[j].isdigit() or source[j] == "."):
        j += 1
    if j < n and (source[j] == "e" or source[j] == "E"):
        j += 1
        if j < n and (source[j] == "+" or source[j] == "-"):
            j += 1
        while j < n and source[j].isdigit():
            j += 1
    return j


def _end_of_string(source, start):
    """Return the index past a quoted string starting at ``start``.

    ``source[start]`` is the opening quote (``'`` or ``"``). Handles
    backslash escapes. On an unterminated string, returns ``len(source)``
    so the caller consumes the rest rather than looping forever.
    """
    quote = source[start]
    n = len(source)
    j = start + 1
    while j < n:
        ch = source[j]
        if ch == "\\" and j + 1 < n:
            j += 2
            continue
        if ch == quote:
            return j + 1
        j += 1
    return n


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def compile_expression(source):
    """Compile an expression string to a code object.

    Both ``@name`` and bare ``name`` identifier forms are rewritten to
    ``__vars__.get("name")`` (lowercased) so either syntax works equally.
    Reserved names (``True`` / ``False`` / ``None`` / Python keywords /
    whitelisted helpers / ``value`` / ``topo``) and attribute accesses
    (``x.y``) are preserved. Raises ``SyntaxError`` on an unparseable
    expression.
    """
    if not isinstance(source, str):
        raise TypeError("expression source must be str")

    out = []
    i = 0
    n = len(source)

    while i < n:
        c = source[i]

        # String literal -- copy verbatim (including contents).
        if c == "'" or c == '"':
            j = _end_of_string(source, i)
            out.append(source[i:j])
            i = j
            continue

        # Number literal (incl. leading ``.5`` and scientific notation ``1e-10``).
        # Must be handled so identifiers like ``e`` in ``1.5e10`` aren't picked up.
        if c.isdigit() or (c == "." and i + 1 < n and source[i + 1].isdigit()):
            j = _end_of_number(source, i)
            out.append(source[i:j])
            i = j
            continue

        # ``@name`` -- explicit variable reference.
        if c == "@" and i + 1 < n and _is_ident_start(source[i + 1]):
            j = _end_of_ident(source, i + 1)
            name = source[i + 1 : j]
            out.append('__vars__.get("{}")'.format(name.lower()))
            i = j
            continue

        # ``.name`` -- attribute access. Emit the dot and the identifier
        # verbatim; do NOT rewrite the identifier as a variable lookup.
        if c == "." and i + 1 < n and _is_ident_start(source[i + 1]):
            out.append(".")
            j = _end_of_ident(source, i + 1)
            out.append(source[i + 1 : j])
            i = j
            continue

        # Bare identifier -- rewrite unless it's reserved or dunder-prefixed.
        if _is_ident_start(c):
            j = _end_of_ident(source, i)
            name = source[i:j]
            if name in _RESERVED_NAMES or name.startswith("__"):
                out.append(name)
            else:
                out.append('__vars__.get("{}")'.format(name.lower()))
            i = j
            continue

        # Anything else (operators, whitespace, punctuation): passthrough.
        out.append(c)
        i += 1

    rewritten = "".join(out)
    return compile(rewritten, "<mpmodbus-expr>", "eval")


def eval_expression(code_obj, variables, extras=None):
    """Evaluate ``code_obj`` against a context.

    ``variables`` is the variable-lookup dict (expected lowercased keys).
    Both ``@name`` and bare ``name`` in the source resolve via this dict.
    ``extras`` may provide additional locals such as ``value`` (the number
    being transformed) and ``topo`` (device-scoped variable dict). Any
    exception raised by the expression body propagates to the caller.
    """
    locals_dict = {"__vars__": variables or {}}
    if extras:
        locals_dict.update(extras)
    return eval(code_obj, _SAFE_GLOBALS, locals_dict)
