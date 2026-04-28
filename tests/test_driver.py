import struct

from mpmodbus.driver import (
    Aggregation,
    Format,
    Frame,
    Map,
    ModbusDriver,
    apply_mask,
    decode_registers,
    format_word_count,
    mask_to_bitmask,
    parse_aggregation,
    parse_format,
    parse_persist,
)
from tests._framework import assert_equal, assert_raises, assert_true

# --- format / persist / aggregation parsing ---------------------------------


def test_parse_format_known_names():
    assert_equal(parse_format("uint16"), Format.UINT16)
    assert_equal(parse_format("INT32"), Format.INT32)
    assert_equal(parse_format("float32"), Format.FLOAT)
    assert_equal(parse_format("float32s"), Format.FLOATS)


def test_parse_format_passes_int_through():
    assert_equal(parse_format(Format.INT16), Format.INT16)


def test_parse_format_rejects_unknown():
    assert_raises(ValueError, parse_format, "weirdformat")


def test_parse_persist_named_and_periodic():
    from mpmodbus.driver import Persist

    assert_equal(parse_persist("never"), Persist.NEVER)
    assert_equal(parse_persist("on_change"), Persist.ON_CHANGE)
    assert_equal(parse_persist("15m"), 15)
    assert_equal(parse_persist("1h"), 60)
    assert_equal(parse_persist(None), Persist.EXPRESSION)


def test_parse_persist_unknown_string_falls_through_to_expression():
    # Expressions like this one are evaluated at runtime by the collector;
    # the library must accept them without crashing during driver load.
    from mpmodbus.driver import Persist

    assert_equal(
        parse_persist("'15m' if @pm_op_mode != 5120 else 'never'"),
        Persist.EXPRESSION,
    )


def test_parse_format_includes_native_and_kron_codes():
    # These are referenced by real driver JSON files -- loading must succeed.
    assert_equal(parse_format("native"), Format.NATIVE)
    assert_equal(parse_format("kron_0123"), Format.KRON_0123)
    assert_equal(parse_format("kron_2301"), Format.KRON_2301)
    assert_equal(parse_format("kron_3210"), Format.KRON_3210)


def test_decode_native_returns_one_element_list():
    # NATIVE returns [value] (a 1-element list) not the bare scalar, so
    # downstream code that does indexing / .pop() / etc. works unchanged.
    assert_equal(decode_registers(Format.NATIVE, [0x1234]), [0x1234])


def test_decode_kron_0123_matches_float():
    # KRON_0123 uses the same word order as FLOAT (big-endian).
    assert_equal(decode_registers(Format.KRON_0123, [0x3F80, 0x0000]), 1.0)


def test_decode_kron_2301_matches_floats():
    # KRON_2301 is word-swapped (same as FLOATS).
    assert_equal(decode_registers(Format.KRON_2301, [0x0000, 0x3F80]), 1.0)


def test_decode_kron_3210_byte_and_word_swapped():
    # 1.0 as IEEE-754 = 0x3F800000 = bytes 0x3F 0x80 0x00 0x00.
    # KRON_3210 stores low word first with bytes swapped within each word:
    #   high_word 0x3F80 -> stored as 0x803F in register[1]
    #   low_word  0x0000 -> stored as 0x0000 in register[0]
    assert_equal(decode_registers(Format.KRON_3210, [0x0000, 0x803F]), 1.0)


def test_kron_formats_use_two_registers_not_four():
    from mpmodbus.driver import format_word_count

    assert_equal(format_word_count(Format.KRON_0123), 2)
    assert_equal(format_word_count(Format.KRON_2301), 2)
    assert_equal(format_word_count(Format.KRON_3210), 2)


def test_parse_aggregation():
    assert_equal(parse_aggregation("avg"), Aggregation.AVG)
    assert_equal(parse_aggregation("current"), Aggregation.CURRENT)
    assert_equal(parse_aggregation(None), Aggregation.CURRENT)
    # arbitrary string -> EXPRESSION
    assert_equal(parse_aggregation("custom_thing"), Aggregation.EXPRESSION)


# --- format_word_count -------------------------------------------------------


def test_format_word_count():
    assert_equal(format_word_count(Format.UINT16), 1)
    assert_equal(format_word_count(Format.UINT32), 2)
    assert_equal(format_word_count(Format.UINT64), 4)
    assert_equal(format_word_count(Format.FLOAT), 2)
    assert_equal(format_word_count(Format.DOUBLE), 4)
    assert_equal(format_word_count(Format.BOOL), 1)
    assert_equal(format_word_count(Format.STRING, string_words=8), 8)


# --- mask helpers ------------------------------------------------------------


def test_mask_to_bitmask_full_byte():
    assert_equal(mask_to_bitmask("7..0"), 0xFF)


def test_mask_to_bitmask_partial():
    # bits 4..2 -> 0b00011100 = 0x1C
    assert_equal(mask_to_bitmask("4..2"), 0x1C)


def test_mask_to_bitmask_none():
    assert_equal(mask_to_bitmask(None), 0)
    assert_equal(mask_to_bitmask(""), 0)


def test_mask_rejects_inverted():
    assert_raises(ValueError, mask_to_bitmask, "2..4")


def test_apply_mask_extracts_field():
    # value 0xAB (10101011), mask bits 5..2 = 0b00111100 -> field bits = 1010 = 10
    val = 0xAB
    mask = mask_to_bitmask("5..2")
    assert_equal(apply_mask(val, mask), 0b1010)


# --- decode_registers --------------------------------------------------------


def test_decode_uint16():
    assert_equal(decode_registers(Format.UINT16, [0x1234]), 0x1234)


def test_decode_int16_negative():
    assert_equal(decode_registers(Format.INT16, [0xFFFF]), -1)


def test_decode_uint32_big_endian_word_order():
    # 0x12345678 = high word 0x1234, low word 0x5678
    assert_equal(decode_registers(Format.UINT32, [0x1234, 0x5678]), 0x12345678)


def test_decode_uint32s_swapped_words():
    # value 0x12345678 stored low-word-first: regs = [0x5678, 0x1234]
    assert_equal(decode_registers(Format.UINT32S, [0x5678, 0x1234]), 0x12345678)


def test_decode_int32_negative():
    assert_equal(decode_registers(Format.INT32, [0xFFFF, 0xFFFF]), -1)


def test_decode_uint64():
    regs = [0x1122, 0x3344, 0x5566, 0x7788]
    assert_equal(decode_registers(Format.UINT64, regs), 0x1122334455667788)


def test_decode_float():
    # 1.0 in IEEE 754 single = 0x3F800000 -> regs [0x3F80, 0x0000]
    assert_equal(decode_registers(Format.FLOAT, [0x3F80, 0x0000]), 1.0)


def test_decode_float_swapped():
    # Same 1.0 with swapped words.
    assert_equal(decode_registers(Format.FLOATS, [0x0000, 0x3F80]), 1.0)


def test_decode_double_round_trip():
    val = 3.14159265358979
    packed = struct.pack(">d", val)
    regs = [
        (packed[0] << 8) | packed[1],
        (packed[2] << 8) | packed[3],
        (packed[4] << 8) | packed[5],
        (packed[6] << 8) | packed[7],
    ]
    decoded = decode_registers(Format.DOUBLE, regs)
    assert_true(abs(decoded - val) < 1e-12)


def test_decode_bool():
    assert_equal(decode_registers(Format.BOOL, [0]), False)
    assert_equal(decode_registers(Format.BOOL, [1]), True)
    assert_equal(decode_registers(Format.BOOL, [0xFFFF]), True)


def test_decode_string():
    # 'AB' = 0x4142, 'CD' = 0x4344
    assert_equal(decode_registers(Format.STRING, [0x4142, 0x4344]), "ABCD")


def test_decode_string_strips_nulls():
    # 'AB\x00\x00' = 0x4142, 0x0000
    assert_equal(decode_registers(Format.STRING, [0x4142, 0x0000]), "AB")


def test_decode_string_c_stops_at_first_null_byte():
    # 'AB' (0x4142) 'C\0' (0x4300) -> stops at the low byte null.
    # STRING_C semantics: per-register break on either byte being zero.
    from mpmodbus.driver import Format, decode_registers

    assert_equal(decode_registers(Format.STRING_C, [0x4142, 0x4300]), "ABC")


def test_decode_string_c_stops_on_high_byte_null():
    # 'AB' (0x4142) '\0X' (0x0058) -> stops at the high-byte null, X dropped.
    from mpmodbus.driver import Format, decode_registers

    assert_equal(decode_registers(Format.STRING_C, [0x4142, 0x0058]), "AB")


def test_decode_string_c_no_terminator_uses_all_bytes():
    from mpmodbus.driver import Format, decode_registers

    assert_equal(
        decode_registers(Format.STRING_C, [0x4142, 0x4344]),
        "ABCD",
    )


def test_decode_string_c_accepts_bytes_above_ascii():
    # chr() accepts any int; this confirms we didn't regress to strict ASCII
    # decoding which would have failed on e.g. 0xC3 (UTF-8 lead byte).
    from mpmodbus.driver import Format, decode_registers

    assert_equal(
        decode_registers(Format.STRING_C, [0x00C3]),
        "",  # high byte 0x00 -> break before emitting
    )
    assert_equal(
        decode_registers(Format.STRING_C, [0x4100, 0xC3C4]),
        "A",  # 'A' then low byte 0x00 -> break
    )


def test_decode_with_scale():
    assert_equal(decode_registers(Format.UINT16, [100], scale=0.1), 10.0)


# --- Map / Frame / Driver ----------------------------------------------------


def test_map_from_dict_minimum():
    m = Map.from_dict({"register": 0, "format": "uint16", "name": "x"})
    assert_equal(m.register, 0)
    assert_equal(m.format, Format.UINT16)
    assert_equal(m.name, "x")
    assert_equal(m.word_count, 1)


def test_map_decode_applies_scale_and_precision():
    m = Map(register=0, format="uint16", name="kw", scale=0.001, precision=3)
    assert_equal(m.decode([12345]), 12.345)


def test_map_decode_applies_mask():
    m = Map(register=0, format="uint16", name="bits", mask="5..2")
    assert_equal(m.decode([0xAB]), 0b1010)


def test_map_decode_applies_enum_lookup():
    # Typical Schneider ION volts_mode payload: the raw register
    # value is the index into a comma-separated list of names. The emitted
    # format puts "(<index>)" after the name.
    enum = (
        "4W-Wye or 9S 4 Wire Wye/Delta,Delta or 35S - 3 Wire,"
        "Single,Demo,3W-Wye or 36S - 4 Wire Wye,Direct-Delta,"
        "29S - 4 Wire Wye"
    )
    m = Map(register=4001, format="uint16", name="volts_mode", enum=enum)
    assert_equal(m.decode([3]), "Demo (3)")
    assert_equal(m.decode([0]), "4W-Wye or 9S 4 Wire Wye/Delta (0)")
    assert_equal(m.decode([6]), "29S - 4 Wire Wye (6)")


def test_map_decode_enum_out_of_range():
    m = Map(register=0, format="uint16", name="x", enum="A,B,C")
    assert_equal(m.decode([9]), "ENUM out of range: 9")


def test_map_decode_enum_strips_whitespace_around_names():
    m = Map(register=0, format="uint16", name="x", enum="  foo , bar,baz  ")
    assert_equal(m.decode([1]), "bar (1)")


def test_map_decode_enum_with_scale_uses_scaled_index():
    # Pipeline order: scale is applied first, then enum uses int(value). A scale
    # of 0.5 on raw 6 -> 3.0 -> enum index 3.
    m = Map(register=0, format="uint16", name="x", enum="a,b,c,d,e", scale=0.5)
    assert_equal(m.decode([6]), "d (3)")


def test_map_without_enum_keeps_numeric_value():
    m = Map(register=0, format="uint16", name="x")
    assert_equal(m.decode([7]), 7)


def test_map_enum_none_equivalent_to_no_enum():
    m = Map(register=0, format="uint16", name="x", enum=None)
    assert_equal(m.enum_parts, None)
    assert_equal(m.decode([5]), 5)


# ---------------------------------------------------------------------------
# post_script
# ---------------------------------------------------------------------------


def test_map_post_script_operates_on_value():
    m = Map(register=0, format="uint16", name="x", post_script="value + 1")
    assert_equal(m.decode([5]), 6)


def test_map_post_script_can_reference_other_points_via_at_refs():
    # post_script with no access to @other_point just sees None for it, so
    # the context-free Map.decode path can't test this. Go through the
    # context-aware path.
    m = Map(register=0, format="uint16", name="x", post_script="value + @other")
    assert_equal(
        m.decode([10], at_vars={"other": 32}),
        42,
    )


def test_map_post_script_is_case_insensitive_for_at_refs():
    m = Map(register=0, format="uint16", name="x", post_script="value + @FOO_BAR")
    # @FOO_BAR -> __vars__.get("foo_bar")
    assert_equal(
        m.decode([1], at_vars={"foo_bar": 99}),
        100,
    )


def test_map_post_script_failure_keeps_previous_value():
    # Division by zero: post_script raises; value should be preserved.
    m = Map(register=0, format="uint16", name="x", post_script="value / 0")
    assert_equal(m.decode([7]), 7)


# ---------------------------------------------------------------------------
# scale as expression
# ---------------------------------------------------------------------------


def test_scale_expression_can_reference_earlier_map_via_at_ref():
    # scale = "value * @factor" -- valid if `factor` was decoded earlier in
    # the same frame (maps processed in list order).
    f = Frame(
        name="f",
        function=3,
        start_register=0,
        register_count=2,
        maps=[
            Map(register=0, format="uint16", name="factor"),
            Map(register=1, format="uint16", name="scaled", scale="value * @factor"),
        ],
    )
    at_vars = {}
    result = f.decode([3, 10], at_vars=at_vars)
    # factor = 3 (decoded first, recorded in at_vars as "factor": 3)
    # scaled: raw = 10, scale expression = 10 * 3 = 30
    assert_equal(result, {"factor": 3, "scaled": 30})


def test_scale_expression_referencing_later_map_resolves_none():
    # Inverted order: the scale of the FIRST map references a point that
    # hasn't been decoded yet. @ref returns None -> expression errors ->
    # apply_transforms keeps the raw value unchanged.
    f = Frame(
        name="f",
        function=3,
        start_register=0,
        register_count=2,
        maps=[
            Map(register=0, format="uint16", name="scaled", scale="value * @factor"),
            Map(register=1, format="uint16", name="factor"),
        ],
    )
    at_vars = {}
    result = f.decode([10, 3], at_vars=at_vars)
    # scale expression failed (None * int raises TypeError) -> value kept raw.
    assert_equal(result, {"scaled": 10, "factor": 3})


def test_map_scale_as_expression_references_topo():
    m = Map(
        register=0,
        format="uint16",
        name="kwh",
        scale="value * topo.get('tp', 1) * topo.get('tc', 1)",
    )
    # raw=10, tp=2, tc=3 -> 10 * 2 * 3 = 60
    assert_equal(m.decode([10], topo={"tp": 2, "tc": 3}), 60)


def test_map_scale_expression_with_missing_topo_uses_defaults():
    m = Map(
        register=0, format="uint16", name="x", scale="value * topo.get('tp', 1) * topo.get('tc', 1)"
    )
    # No topo -> defaults kick in -> 10 * 1 * 1 = 10
    assert_equal(m.decode([10]), 10)


def test_map_scale_literal_string_number_is_coerced_to_float():
    m = Map(register=0, format="uint16", name="x", scale="0.1")
    assert_equal(m.decode([100]), 10.0)


def test_map_numeric_scale_unchanged_by_refactor():
    m = Map(register=0, format="uint16", name="x", scale=0.5)
    assert_equal(m.decode([10]), 5.0)


# ---------------------------------------------------------------------------
# Frame.disabled as expression, evaluated per poll
# ---------------------------------------------------------------------------


def test_frame_disabled_bool_false_runs_normally():
    f = Frame(
        name="f",
        function=3,
        start_register=0,
        register_count=1,
        maps=[Map(register=0, format="uint16", name="x")],
        disabled=False,
    )
    assert_equal(f.is_disabled(), False)


def test_frame_disabled_bool_true_is_disabled():
    f = Frame(
        name="f",
        function=3,
        start_register=0,
        register_count=1,
        maps=[Map(register=0, format="uint16", name="x")],
        disabled=True,
    )
    assert_equal(f.is_disabled(), True)


def test_frame_disabled_expression_is_evaluated_with_context():
    # disabled = "1 if @kwh_index > 0 else 0" -- classic ION backup-frame
    # pattern: skip once the primary frame has populated kwh_index.
    f = Frame(
        name="f",
        function=3,
        start_register=0,
        register_count=1,
        maps=[Map(register=0, format="uint16", name="x")],
        disabled="1 if @kwh_index > 0 else 0",
    )
    assert_equal(f.is_disabled(at_vars={"kwh_index": 0}), False)
    assert_equal(f.is_disabled(at_vars={"kwh_index": 10}), True)


def test_frame_disabled_expression_error_treated_as_not_disabled():
    # Expression with @-ref so it's recognized as an expression, and a
    # division by zero so evaluation raises.
    f = Frame(
        name="f",
        function=3,
        start_register=0,
        register_count=1,
        maps=[Map(register=0, format="uint16", name="x")],
        disabled="1 / @zero",
    )
    # @zero -> None; None / int -> TypeError -> fail-open "not disabled".
    assert_equal(f.is_disabled(at_vars={}), False)


# ---------------------------------------------------------------------------
# Frame.decode threads at_vars so later maps see earlier ones
# ---------------------------------------------------------------------------


def test_frame_decode_evaluates_virtual_register_expression():
    # Virtual map: register is a string expression using topo.
    f = Frame(
        name="f",
        function=3,
        start_register=0,
        register_count=1,
        maps=[
            Map(register=0, format="uint16", name="real"),
            Map(register="topo.get('tp', 1) * topo.get('tc', 1)", format="native", name="tp_tc"),
        ],
    )
    at_vars = {}
    result = f.decode([42], at_vars=at_vars, topo={"tp": 100, "tc": 5})
    assert_equal(result["real"], 42)
    assert_equal(result["tp_tc"], 500)
    # at_vars is lowercased for cross-map @refs
    assert_equal(at_vars["tp_tc"], 500)


def test_frame_decode_virtual_register_can_reference_earlier_points():
    # The 2nd map's virtual register formula sums two other points that were
    # decoded earlier in the same frame.
    f = Frame(
        name="f",
        function=3,
        start_register=0,
        register_count=2,
        maps=[
            Map(register=0, format="uint16", name="a"),
            Map(register=1, format="uint16", name="b"),
            Map(register="@a + @b", format="native", name="sum_ab"),
        ],
    )
    result = f.decode([10, 20], at_vars={})
    assert_equal(result["sum_ab"], 30)


def test_frame_decode_virtual_register_expression_apply_transforms_runs():
    # Virtual register + scale + post_script: make sure the full pipeline is
    # applied to the evaluated raw value.
    f = Frame(
        name="f",
        function=3,
        start_register=0,
        register_count=1,
        maps=[
            Map(
                register="topo.get('ke', 1)",
                format="native",
                name="k",
                scale=10,
                post_script="value + 1",
            ),
        ],
    )
    # raw = topo.ke = 7
    # after scale(10): 70
    # after post_script (value+1): 71
    result = f.decode([0], at_vars={}, topo={"ke": 7})
    assert_equal(result["k"], 71)


def test_frame_decode_virtual_register_evaluation_error_skips_map():
    f = Frame(
        name="f",
        function=3,
        start_register=0,
        register_count=1,
        maps=[
            Map(register=0, format="uint16", name="real"),
            # Division-by-zero: topo.x defaults to 0 -> 1/0.
            Map(register="1 / topo.get('x', 0)", format="native", name="bad"),
        ],
    )
    result = f.decode([5], at_vars={}, topo={})
    assert_equal(result.get("real"), 5)
    assert_true("bad" not in result)


def test_frame_decode_plain_string_register_without_expression_skipped():
    # A non-expression string like "abc" -- looks_like_expression is False, so
    # register_expr is None; Frame.decode skips it silently.
    f = Frame(
        name="f",
        function=3,
        start_register=0,
        register_count=1,
        maps=[
            Map(register="not_an_expression", format="native", name="x"),
        ],
    )
    result = f.decode([5], at_vars={})
    assert_equal(result, {})


def test_frame_decode_populates_at_vars_progressively():
    # Map B's post_script references Map A's value via @a.
    f = Frame(
        name="f",
        function=3,
        start_register=0,
        register_count=2,
        maps=[
            Map(register=0, format="uint16", name="a"),
            Map(register=1, format="uint16", name="b", post_script="value + @a"),
        ],
    )
    at_vars = {}
    result = f.decode([10, 5], at_vars=at_vars)
    # a decoded first; then b = 5 + a(10) = 15.
    assert_equal(result, {"a": 10, "b": 15})
    # at_vars lowercased.
    assert_equal(at_vars, {"a": 10, "b": 15})


def test_frame_from_dict_and_decode():
    frame = Frame.from_dict(
        {
            "name": "block_a",
            "function": 3,
            "start_register": 100,
            "register_count": 4,
            "maps": [
                {"register": 100, "format": "uint16", "name": "v"},
                {"register": 101, "format": "int16", "name": "i"},
                {"register": 102, "format": "uint32", "name": "p"},
            ],
        }
    )
    decoded = frame.decode([0x000A, 0xFFFF, 0x0001, 0x0002])
    assert_equal(decoded, {"v": 0x000A, "i": -1, "p": 0x00010002})


def test_frame_decode_skips_out_of_range_maps():
    frame = Frame(
        name="x",
        function=3,
        start_register=0,
        register_count=1,
        maps=[
            Map(register=0, format="uint16", name="ok"),
            Map(register=10, format="uint16", name="missing"),
        ],
    )
    decoded = frame.decode([0x55])
    assert_true("ok" in decoded)
    assert_true("missing" not in decoded)


def test_modbus_driver_from_dict():
    d = ModbusDriver.from_dict(
        {
            "name": "ION",
            "offset": 0,
            "frames": [
                {
                    "name": "f1",
                    "function": 3,
                    "start_register": 0,
                    "register_count": 1,
                    "maps": [
                        {"register": 0, "format": "uint16", "name": "x"},
                    ],
                }
            ],
            "attributes": {"vendor": "schneider"},
        }
    )
    assert_equal(d.name, "ION")
    assert_equal(len(d.frames), 1)
    assert_equal(d.attributes.get("vendor"), "schneider")
