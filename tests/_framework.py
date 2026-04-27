"""Minimal CPython + MicroPython test framework.

No pytest, no unittest. A test is any module-level function whose name starts
with ``test_``. Sync tests just run; ``async def`` tests are dispatched via
``asyncio.run`` (supported on MicroPython 1.21+).
"""


def _fmt(v):
    try:
        return repr(v)
    except Exception:
        return "<unrepr>"


def assert_equal(actual, expected, msg=None):
    if actual != expected:
        raise AssertionError(
            msg or "expected {}, got {}".format(_fmt(expected), _fmt(actual))
        )


def assert_not_equal(actual, expected, msg=None):
    if actual == expected:
        raise AssertionError(
            msg or "expected != {}, got {}".format(_fmt(expected), _fmt(actual))
        )


def assert_true(x, msg=None):
    if not x:
        raise AssertionError(msg or "expected truthy, got {}".format(_fmt(x)))


def assert_false(x, msg=None):
    if x:
        raise AssertionError(msg or "expected falsy, got {}".format(_fmt(x)))


def assert_is(a, b, msg=None):
    if a is not b:
        raise AssertionError(msg or "{} is not {}".format(_fmt(a), _fmt(b)))


def assert_is_none(x, msg=None):
    if x is not None:
        raise AssertionError(msg or "expected None, got {}".format(_fmt(x)))


def assert_in(needle, haystack, msg=None):
    if needle not in haystack:
        raise AssertionError(
            msg or "{} not in {}".format(_fmt(needle), _fmt(haystack))
        )


class _Raises:
    def __init__(self, exc_type):
        self.exc_type = exc_type
        self.exception = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            raise AssertionError(
                "expected {} to be raised".format(self.exc_type.__name__)
            )
        if not issubclass(exc_type, self.exc_type):
            return False
        self.exception = exc
        return True


def assert_raises(exc_type, fn=None, *args, **kwargs):
    """Function form: ``assert_raises(Err, fn, *args)``.
    Context-manager form: ``with assert_raises(Err):``.
    """
    if fn is None:
        return _Raises(exc_type)
    try:
        fn(*args, **kwargs)
    except exc_type:
        return
    except Exception as e:
        raise AssertionError(
            "expected {}, raised {}: {}".format(
                exc_type.__name__, type(e).__name__, e
            )
        ) from e
    raise AssertionError("expected {} to be raised".format(exc_type.__name__))


def _is_coro(obj):
    if obj is None:
        return False
    return type(obj).__name__ in ("coroutine", "generator")


def _run_one(fn):
    result = fn()
    if _is_coro(result):
        import asyncio
        asyncio.run(result)


def run(module):
    name = getattr(module, "__name__", "<module>")
    passed = 0
    failed = 0
    failures = []
    test_names = sorted(n for n in dir(module) if n.startswith("test_"))
    for tname in test_names:
        fn = getattr(module, tname)
        if not callable(fn):
            continue
        full = name + "." + tname
        try:
            _run_one(fn)
            passed += 1
            print("  pass", full)
        except AssertionError as e:
            failed += 1
            failures.append((full, "AssertionError: " + str(e)))
            print("  FAIL", full, "-", str(e))
        except Exception as e:
            failed += 1
            msg = "{}: {}".format(type(e).__name__, e)
            failures.append((full, msg))
            print("  ERROR", full, "-", msg)
    return passed, failed, failures


def run_modules(modules):
    total_p = 0
    total_f = 0
    all_failures = []
    for m in modules:
        print(getattr(m, "__name__", "<module>"))
        p, f, failures = run(m)
        total_p += p
        total_f += f
        all_failures.extend(failures)
    print("-" * 40)
    print("{} passed, {} failed".format(total_p, total_f))
    if all_failures:
        print("failures:")
        for full, msg in all_failures:
            print("  ", full, "-", msg)
    return 1 if total_f else 0
