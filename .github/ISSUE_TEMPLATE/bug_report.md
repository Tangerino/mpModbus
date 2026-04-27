---
name: Bug report
about: Something doesn't behave the way the docs / code lead you to expect.
title: ''
labels: bug
---

## What happened

<!-- Concrete observation. Paste log lines, expected vs actual. -->

## How to reproduce

<!-- Smallest possible recipe. If a topology JSON is involved, paste it. -->

```python
# Code (or shell commands) that triggers the bug.
```

## Expected behaviour

<!-- One or two sentences. -->

## Environment

- mpModbus version: <!-- `python -c "import mpmodbus; print(mpmodbus.version_string())"` -->
- Runtime: <!-- CPython 3.X / MicroPython 1.X -->
- Platform: <!-- macOS 14 / Ubuntu 22.04 / ESP32-WROVER + MP 1.22 / etc. -->
- Transport: <!-- modbus_tcp:// / modbus_rtu://... -->
- Real hardware or in-memory fakes: <!-- which meter, which transceiver -->

## Logs / traceback

<details>
<summary>Click to expand</summary>

```
<!-- Set VERBOSE=1 (board) or python main.py -v (CPython) for the
     EVENT lifecycle lines and paste those too. -->
```

</details>
