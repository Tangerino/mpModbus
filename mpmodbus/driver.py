"""Driver model: register maps, frames, and value decoding.

A *driver* is a declarative description of what a Modbus device exposes.
It groups its registers into one or more *frames* (each readable in a single
request) and each frame lists the *maps* (typed register definitions) inside
it. The driver layer is agnostic of the transport — it just turns raw register
words into Python values.
"""

import struct

from .expression import compile_expression, eval_expression, looks_like_expression

# ---------------------------------------------------------------------------
# Format codes. Enumeration is stable; additional aliases are accepted by
# ``parse_format`` so driver JSON written in several common conventions
# (e.g. ``"float32"`` vs ``"float"``) load unchanged.
# ---------------------------------------------------------------------------


class Format:
    INT16 = 1
    UINT16 = 2
    INT32 = 3
    UINT32 = 4
    INT32S = 5  # word-swapped int32 (low word first)
    UINT32S = 6  # word-swapped uint32
    INT64 = 7
    INT64S = 8  # word-swapped
    UINT64 = 9
    UINT64S = 10  # word-swapped
    FLOAT = 11  # IEEE-754 32-bit, big-endian word order
    FLOATS = 12  # IEEE-754 32-bit, swapped word order
    STRING = 13
    BOOL = 14
    DOUBLE = 15  # IEEE-754 64-bit
    EXPRESSION = 16  # virtual / computed
    STRING_C = 17  # C-string (null terminated)
    # KRON power-meter proprietary encodings. Parseable so driver JSON loads,
    # but decoding is not implemented -- raises NotImplementedError.
    KRON_3210 = 18  # (f2, f1, f0, exp)
    KRON_2301 = 19  # (f1, f2, exp, f0)
    KRON_0123 = 20  # (exp, f0, f1, f2)
    NATIVE = 21  # raw 16-bit register passthrough


_FORMAT_NAMES = {
    "int16": Format.INT16,
    "uint16": Format.UINT16,
    "int32": Format.INT32,
    "uint32": Format.UINT32,
    "int32s": Format.INT32S,
    "uint32s": Format.UINT32S,
    "int64": Format.INT64,
    "int64s": Format.INT64S,
    "uint64": Format.UINT64,
    "uint64s": Format.UINT64S,
    "float": Format.FLOAT,
    "float32": Format.FLOAT,
    "floats": Format.FLOATS,
    "float32s": Format.FLOATS,
    "string": Format.STRING,
    "bool": Format.BOOL,
    "double": Format.DOUBLE,
    "expression": Format.EXPRESSION,
    "virtual": Format.EXPRESSION,
    "string_c": Format.STRING_C,
    "kron_3210": Format.KRON_3210,
    "kron_2301": Format.KRON_2301,
    "kron_0123": Format.KRON_0123,
    "native": Format.NATIVE,
}


def parse_format(name):
    """Accept a string name or an int code, return the int code."""
    if isinstance(name, int):
        return name
    if not isinstance(name, str):
        raise TypeError("format must be str or int")
    key = name.lower()
    if key not in _FORMAT_NAMES:
        raise ValueError("unknown format: {}".format(name))
    return _FORMAT_NAMES[key]


def format_word_count(fmt, string_words=1):
    """Return how many 16-bit words a value of ``fmt`` occupies."""
    if fmt in (Format.INT16, Format.UINT16, Format.BOOL, Format.NATIVE):
        return 1
    if fmt in (
        Format.INT32,
        Format.UINT32,
        Format.INT32S,
        Format.UINT32S,
        Format.FLOAT,
        Format.FLOATS,
        Format.KRON_3210,
        Format.KRON_2301,
        Format.KRON_0123,
    ):
        return 2
    if fmt in (Format.INT64, Format.UINT64, Format.INT64S, Format.UINT64S, Format.DOUBLE):
        return 4
    if fmt in (Format.STRING, Format.STRING_C):
        return string_words
    if fmt == Format.EXPRESSION:
        return 0
    raise ValueError("unknown format code {}".format(fmt))


def _swap16(x):
    return ((x & 0xFF) << 8) | ((x >> 8) & 0xFF)


# ---------------------------------------------------------------------------
# Persistence policy — when/whether a value should be stored downstream.
# ---------------------------------------------------------------------------


class Persist:
    RESET = -6
    EXPRESSION = -5
    TOFF = -4
    TON = -3
    ON_CHANGE = -2
    ALWAYS = -1
    NEVER = 0
    # positive integers = period in minutes


_PERSIST_NAMES = {
    "reset": Persist.RESET,
    "expression": Persist.EXPRESSION,
    "virtual": Persist.EXPRESSION,
    "toff": Persist.TOFF,
    "ton": Persist.TON,
    "onchange": Persist.ON_CHANGE,
    "on_change": Persist.ON_CHANGE,
    "always": Persist.ALWAYS,
    "never": Persist.NEVER,
}


def parse_persist(value):
    """Parse a persist spec.

    Accepts: ``None`` / known names (``"never"``, ``"on_change"`` …) /
    periods (``"15m"``, ``"1h"``) / an int code / any other string.
    Unknown strings -- including full expressions such as
    ``"15m if var > 0 else 'never'"`` -- fall through to
    :attr:`Persist.EXPRESSION`. The collector evaluates them via the
    expression engine at poll time.
    """
    if value is None:
        return Persist.EXPRESSION
    if isinstance(value, int):
        return value
    if not isinstance(value, str):
        raise TypeError("persist must be str, int, or None")
    key = value.lower()
    if key in _PERSIST_NAMES:
        return _PERSIST_NAMES[key]
    if key.endswith("m") and key[:-1].isdigit():
        return int(key[:-1])
    if key.endswith("h") and key[:-1].isdigit():
        return int(key[:-1]) * 60
    return Persist.EXPRESSION


# ---------------------------------------------------------------------------
# Aggregation policy.
# ---------------------------------------------------------------------------


class Aggregation:
    CURRENT = 1
    MAX = 2
    MIN = 3
    COUNT = 4
    AVG = 5
    SUM = 6
    LAST = 7
    TON = 8
    DELTA = 9
    TOFF = 10
    EXPRESSION = 11


_AGG_NAMES = {
    "current": Aggregation.CURRENT,
    "max": Aggregation.MAX,
    "min": Aggregation.MIN,
    "count": Aggregation.COUNT,
    "avg": Aggregation.AVG,
    "sum": Aggregation.SUM,
    "last": Aggregation.LAST,
    "ton": Aggregation.TON,
    "delta": Aggregation.DELTA,
    "toff": Aggregation.TOFF,
}


def parse_aggregation(value):
    if value is None:
        return Aggregation.CURRENT
    if isinstance(value, int):
        return value
    if not isinstance(value, str):
        raise TypeError("agg must be str, int, or None")
    key = value.lower()
    if key in _AGG_NAMES:
        return _AGG_NAMES[key]
    return Aggregation.EXPRESSION  # arbitrary string -> expression


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def mask_to_bitmask(mask):
    """Convert a "msb..lsb" string mask to an integer bitmask. 0 if None."""
    if mask is None or mask == "":
        return 0
    if ".." not in mask:
        raise ValueError("mask must look like 'msb..lsb', got {!r}".format(mask))
    msb_s, lsb_s = mask.split("..", 1)
    msb = int(msb_s)
    lsb = int(lsb_s)
    if msb < lsb:
        raise ValueError("mask msb < lsb: {!r}".format(mask))
    width = msb - lsb + 1
    return ((1 << width) - 1) << lsb


# ---------------------------------------------------------------------------
# Value decoding
# ---------------------------------------------------------------------------


def _registers_to_bytes(registers):
    out = bytearray(2 * len(registers))
    for i, r in enumerate(registers):
        out[2 * i] = (r >> 8) & 0xFF
        out[2 * i + 1] = r & 0xFF
    return bytes(out)


def decode_registers(fmt, registers, scale=None):
    """Decode a sequence of 16-bit register words into a Python value.

    Applies ``scale`` (multiplicative) when set and the value is numeric.
    """
    fmt = parse_format(fmt)
    n = len(registers)

    if fmt == Format.UINT16:
        v = registers[0] & 0xFFFF
    elif fmt == Format.INT16:
        v = registers[0] & 0xFFFF
        if v & 0x8000:
            v -= 0x10000
    elif fmt == Format.UINT32:
        v = ((registers[0] & 0xFFFF) << 16) | (registers[1] & 0xFFFF)
    elif fmt == Format.INT32:
        v = ((registers[0] & 0xFFFF) << 16) | (registers[1] & 0xFFFF)
        if v & 0x80000000:
            v -= 0x100000000
    elif fmt == Format.UINT32S:
        v = ((registers[1] & 0xFFFF) << 16) | (registers[0] & 0xFFFF)
    elif fmt == Format.INT32S:
        v = ((registers[1] & 0xFFFF) << 16) | (registers[0] & 0xFFFF)
        if v & 0x80000000:
            v -= 0x100000000
    elif fmt == Format.UINT64:
        v = 0
        for i in range(4):
            v = (v << 16) | (registers[i] & 0xFFFF)
    elif fmt == Format.INT64:
        v = 0
        for i in range(4):
            v = (v << 16) | (registers[i] & 0xFFFF)
        if v & 0x8000000000000000:
            v -= 0x10000000000000000
    elif fmt == Format.UINT64S:
        v = 0
        for i in range(3, -1, -1):
            v = (v << 16) | (registers[i] & 0xFFFF)
    elif fmt == Format.INT64S:
        v = 0
        for i in range(3, -1, -1):
            v = (v << 16) | (registers[i] & 0xFFFF)
        if v & 0x8000000000000000:
            v -= 0x10000000000000000
    elif fmt == Format.FLOAT:
        v = struct.unpack(
            ">f",
            struct.pack(">HH", registers[0] & 0xFFFF, registers[1] & 0xFFFF),
        )[0]
    elif fmt == Format.FLOATS:
        v = struct.unpack(
            ">f",
            struct.pack(">HH", registers[1] & 0xFFFF, registers[0] & 0xFFFF),
        )[0]
    elif fmt == Format.DOUBLE:
        if n < 4:
            raise ValueError("DOUBLE needs 4 registers")
        v = struct.unpack(">d", _registers_to_bytes(registers[:4]))[0]
    elif fmt == Format.BOOL:
        v = bool(registers[0])
    elif fmt == Format.STRING:
        raw = _registers_to_bytes(registers)
        try:
            v = raw.rstrip(b"\x00 ").decode("ascii")
        except Exception:
            v = (
                raw.rstrip(b"\x00 ").decode("ascii", "replace")
                if hasattr(raw, "decode")
                else str(raw)
            )
    elif fmt == Format.STRING_C:
        # Per-register null detection, chr() on each byte so any uint16
        # byte value is accepted (not restricted to ASCII). Stops at the
        # first null byte seen -- high-or-low inside any register -- which
        # is what C-string fields expect.
        chars = []
        for word in registers:
            hi = (word >> 8) & 0xFF
            lo = word & 0xFF
            if hi == 0:
                break
            chars.append(chr(hi))
            if lo == 0:
                break
            chars.append(chr(lo))
        v = "".join(chars)
    elif fmt == Format.EXPRESSION:
        return None
    elif fmt == Format.NATIVE:
        # Returns ``[values[idx]]`` -- a 1-element list of the raw 16-bit
        # register value, unscaled. Callers receive the list so they can
        # do their own packing / post-processing.
        v = [registers[0] & 0xFFFF]
    elif fmt == Format.KRON_0123:
        # Same wire layout as FLOAT (big-endian word order).
        v = struct.unpack(
            ">f",
            struct.pack(">HH", registers[0] & 0xFFFF, registers[1] & 0xFFFF),
        )[0]
    elif fmt == Format.KRON_2301:
        # Same wire layout as FLOATS (swapped word order).
        v = struct.unpack(
            ">f",
            struct.pack(">HH", registers[1] & 0xFFFF, registers[0] & 0xFFFF),
        )[0]
    elif fmt == Format.KRON_3210:
        # Byte-swap within each word, then swap the words.
        v = struct.unpack(
            ">f",
            struct.pack(">HH", _swap16(registers[1]), _swap16(registers[0])),
        )[0]
    else:
        raise ValueError("decode_registers: unknown format {}".format(fmt))

    if scale is not None and isinstance(v, (int, float)) and not isinstance(v, bool):
        v = v * scale
    return v


def apply_mask(value, bitmask):
    """Extract the masked bits of ``value`` and right-shift to bit 0."""
    if bitmask == 0:
        return value
    masked = value & bitmask
    # shift down by the position of the lowest set bit in bitmask
    shift = 0
    m = bitmask
    while (m & 1) == 0:
        m >>= 1
        shift += 1
    return masked >> shift


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


class Map:
    """A single typed register entry within a frame."""

    def __init__(
        self,
        register,
        format,
        name,
        unit_symbol="",
        scale=None,
        agg="current",
        mask=None,
        minimum=None,
        maximum=None,
        precision=None,
        post_script=None,
        enum=None,
        persist="15m",
        word_count=None,
    ):
        self.register = register
        # Virtual-register: ``register`` may be a string expression (e.g.
        # ``"topo.get('tp', 1) * topo.get('tc', 1)"``). Pre-compile so the
        # decoder can cheaply evaluate per poll. If the string isn't shaped
        # like an expression (plain name, number, etc.) we leave it alone --
        # Frame.decode then skips the map so unrecognisable strings don't
        # become accidental virtual points.
        self.register_expr = None
        if isinstance(register, str) and looks_like_expression(register):
            try:
                self.register_expr = compile_expression(register)
            except Exception:
                self.register_expr = None
        self.format = parse_format(format)
        self.name = name
        self.unit_symbol = unit_symbol
        # scale may be:
        #   None / number -> simple multiplicative scale
        #   string "1.5"  -> coerced to number at construction
        #   expression    -> compiled; evaluated with context at decode time
        self.scale = scale
        self.scale_expr = None
        if isinstance(scale, str):
            if looks_like_expression(scale):
                try:
                    self.scale_expr = compile_expression(scale)
                except Exception:
                    self.scale_expr = None
            else:
                try:
                    self.scale = float(scale)
                except (TypeError, ValueError):
                    # Unparseable literal string -- leave as-is; apply_transforms
                    # will skip it silently.
                    pass
        self.agg = parse_aggregation(agg)
        self.mask = mask
        self.bitmask = mask_to_bitmask(mask)
        self.minimum = minimum
        self.maximum = maximum
        self.precision = precision
        # post_script is always an expression when present.
        self.post_script = post_script
        self.post_script_expr = None
        if isinstance(post_script, str) and post_script.strip():
            try:
                self.post_script_expr = compile_expression(post_script)
            except Exception:
                self.post_script_expr = None
        self.enum = enum
        # Pre-split and strip so decode() is cheap. None when the map has no enum.
        self.enum_parts = (
            [p.strip() for p in enum.split(",")] if isinstance(enum, str) and enum else None
        )
        self.persist = parse_persist(persist)
        # If the persist field is an expression (anything that parse_persist
        # couldn't classify as a named policy or period), pre-compile it so
        # the collector can cheaply evaluate it on every poll.
        self.persist_source = persist if isinstance(persist, str) else None
        self.persist_expr = None
        if (
            self.persist == Persist.EXPRESSION
            and isinstance(persist, str)
            and looks_like_expression(persist)
        ):
            try:
                self.persist_expr = compile_expression(persist)
            except Exception:
                self.persist_expr = None
        if word_count is None:
            word_count = format_word_count(self.format)
        self.word_count = word_count

    def __repr__(self):
        return "Map({}@{})".format(self.name, self.register)

    @classmethod
    def from_dict(cls, d):
        return cls(
            register=d.get("register"),
            format=d.get("format"),
            name=d.get("name"),
            unit_symbol=d.get("unit_symbol", ""),
            scale=d.get("scale"),
            agg=d.get("agg", "current"),
            mask=d.get("mask"),
            minimum=d.get("minimum"),
            maximum=d.get("maximum"),
            precision=d.get("precision"),
            post_script=d.get("post_script"),
            enum=d.get("enum"),
            persist=d.get("persist", "15m"),
            word_count=d.get("word_count"),
        )

    def decode_value(self, registers):
        """Decode just the raw format, no transforms.

        ``registers`` must already be sliced to this map's window.
        """
        return decode_registers(self.format, registers, scale=None)

    def apply_transforms(self, value, at_vars=None, topo=None):
        """Apply scale / mask / post_script / precision / enum to ``value``.

        Pipeline order:

            1. Scale   (numeric factor OR expression)
            2. Mask    (extract field, shift down to bit 0)
            3. Post-script  (arbitrary expression run over the value)
            4. Precision    (round floats to N decimals)
            5. Enum         (index lookup, numeric -> "<name> (<idx>)")

        Expressions receive the current ``value`` in their locals plus
        variable lookups against ``at_vars`` (lowercased keys -- both
        bare names and the legacy ``@name`` form resolve via this dict)
        and an optional ``topo`` dict. Errors in any expression leave
        the value unchanged (defensive evaluation -- a bad expression
        in one map never aborts the rest of the frame).
        """
        v = value

        # 1. Scale
        if self.scale_expr is not None:
            try:
                v = eval_expression(
                    self.scale_expr,
                    at_vars or {},
                    extras={"value": v, "topo": topo or {}},
                )
            except Exception:
                pass
        elif isinstance(self.scale, (int, float)) and not isinstance(self.scale, bool):
            if self.scale not in (0, 1):
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    v = v * self.scale

        # 2. Mask
        if self.bitmask and isinstance(v, (int, float)) and not isinstance(v, bool):
            v = apply_mask(v, self.bitmask)

        # 3. Post-script
        if self.post_script_expr is not None:
            try:
                v = eval_expression(
                    self.post_script_expr,
                    at_vars or {},
                    extras={"value": v, "topo": topo or {}},
                )
            except Exception:
                pass

        # 4. Precision
        if self.precision is not None and isinstance(v, float):
            try:
                v = round(v, int(self.precision))
            except Exception:
                pass

        # 5. Enum
        if self.enum_parts is not None and isinstance(v, (int, float)) and not isinstance(v, bool):
            idx = int(v)
            if 0 <= idx < len(self.enum_parts):
                v = "{} ({})".format(self.enum_parts[idx], idx)
            else:
                v = "ENUM out of range: {}".format(idx)
        return v

    def decode(self, registers, at_vars=None, topo=None):
        """Convenience: ``decode_value`` + ``apply_transforms`` in one call.

        With no expression context, expression-valued scale and post_script
        resolve to ``None`` / stay put. Still backward-compatible with callers
        that just pass the registers.
        """
        return self.apply_transforms(
            self.decode_value(registers),
            at_vars=at_vars,
            topo=topo,
        )


class Frame:
    """A contiguous register block readable in one Modbus request.

    ``disabled`` may be:

    * a bool -- static, evaluated once
    * a string expression -- compiled at construction, re-evaluated per poll
      by :meth:`is_disabled`
    * a non-expression truthy string -- coerced to True
    """

    def __init__(self, name, function, start_register, register_count, maps, disabled=False):
        self.name = name
        self.function = function
        self.start_register = start_register
        self.register_count = register_count
        self.maps = list(maps)
        self.disabled_source = disabled if isinstance(disabled, str) else None
        self.disabled_expr = None
        if isinstance(disabled, str):
            if looks_like_expression(disabled):
                try:
                    self.disabled_expr = compile_expression(disabled)
                    self.disabled = False
                except Exception:
                    self.disabled = False
            else:
                stripped = disabled.strip().lower()
                self.disabled = stripped not in ("", "0", "false", "no")
        else:
            self.disabled = bool(disabled)

    def __repr__(self):
        return "Frame({} fn={} @{}+{})".format(
            self.name, self.function, self.start_register, self.register_count
        )

    @classmethod
    def from_dict(cls, d):
        maps = [Map.from_dict(m) for m in (d.get("maps") or [])]
        return cls(
            name=d.get("name"),
            function=d.get("function"),
            start_register=d.get("start_register"),
            register_count=d.get("register_count"),
            maps=maps,
            disabled=d.get("disabled", False),
        )

    def is_disabled(self, at_vars=None, topo=None):
        """Return True if this frame should be skipped right now.

        If ``disabled`` was a bool (or a truthy non-expression string), the
        stored value is returned. If it was an expression, it is re-evaluated
        against the provided context. Any expression failure is treated as
        "not disabled" (fail-open -- a broken expression shouldn't silently
        stop a frame from being polled).
        """
        if self.disabled_expr is None:
            return self.disabled
        try:
            result = eval_expression(
                self.disabled_expr,
                at_vars or {},
                extras={"topo": topo or {}},
            )
        except Exception:
            return False
        if isinstance(result, bool):
            return result
        if isinstance(result, (int, float)):
            return result != 0
        # strings / None / other -> not disabled (fail-open)
        return False

    def decode(self, registers, at_vars=None, topo=None):
        """Decode the frame's full register block into ``{name: value}``.

        Three kinds of maps are handled:

        * **Real registers** (``m.register`` is an int): slice from
          ``registers`` and run the full ``decode_value`` + ``apply_transforms``
          pipeline.
        * **Virtual registers** (``m.register`` is a string expression): the
          raw value is the result of evaluating that expression against the
          context, then ``apply_transforms`` still runs so scale / mask /
          post_script / precision / enum all apply as normal.
        * **Plain string registers** that don't compile as an expression: skip.

        If ``at_vars`` is provided it is **mutated in place**: each decoded
        point is added under its lowercased name so subsequent maps in the
        same frame (and later frames of the same device) can reference it via
        ``@name`` in their scale / post_script / persist expressions.
        """
        results = {}
        for m in self.maps:
            raw = None
            got_raw = False
            if isinstance(m.register, int):
                offset = m.register - self.start_register
                if offset < 0 or offset + m.word_count > len(registers):
                    continue
                raw = m.decode_value(registers[offset : offset + m.word_count])
                got_raw = True
            elif m.register_expr is not None:
                try:
                    raw = eval_expression(
                        m.register_expr,
                        at_vars or {},
                        extras={"topo": topo or {}},
                    )
                except Exception:
                    continue
                got_raw = True
            if not got_raw:
                continue
            val = m.apply_transforms(raw, at_vars=at_vars, topo=topo)
            results[m.name] = val
            if at_vars is not None:
                at_vars[m.name.lower()] = val
        return results


class ModbusDriver:
    """A complete device profile: name, register-address offset, frames."""

    def __init__(self, name, offset=0, frames=None, attributes=None, vars=None, functions=None):
        self.name = name
        self.offset = offset
        self.frames = list(frames or [])
        self.attributes = dict(attributes or {})
        self.vars = dict(vars or {})
        self.functions = dict(functions or {})

    def __repr__(self):
        return "ModbusDriver({}, {} frames)".format(self.name, len(self.frames))

    @classmethod
    def from_dict(cls, d):
        return cls(
            name=d.get("name"),
            offset=d.get("offset", 0),
            frames=[Frame.from_dict(f) for f in (d.get("frames") or [])],
            attributes=d.get("attributes") or {},
            vars=d.get("vars") or {},
            functions=d.get("functions") or {},
        )
