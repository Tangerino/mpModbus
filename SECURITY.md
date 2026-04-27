# Security policy

## Reporting a vulnerability

If you believe you've found a security vulnerability in mpModbus,
please **don't open a public GitHub issue**. Instead, email the
maintainer directly at **carlos.tangerino@gmail.com** with:

- a description of the vulnerability and where in the code it lives,
- the steps to reproduce it,
- the impact you're concerned about (e.g., denial of service, code
  execution from crafted Modbus payloads, secrets leakage).

You'll get an acknowledgment within a few days. For accepted reports,
a fix and a coordinated disclosure timeline will be agreed before any
public mention.

## Threat model

`mpmodbus` is a Modbus client library, primarily for industrial /
embedded data collection. The realistic threat surface is:

- **Crafted Modbus responses** from a malicious or compromised slave
  device, exploiting a bug in our PDU decoders to crash or run code on
  the master.
- **Driver JSON files** — these are *trusted input* (you author them or
  pull from a known catalog). The expression engine sandbox is
  defence-in-depth, not a sandbox for hostile JSON.
- **Network exposure** — `TCPTransport` connects out to a Modbus slave;
  it doesn't accept incoming connections. The library does not
  implement a Modbus server.

If your use case puts mpModbus in a context where one of these
assumptions fails (e.g., reading driver JSON from untrusted users at
runtime), say so in your report — that scenario probably needs
hardening that hasn't been built yet.

## Out of scope

- Vulnerabilities in MicroPython itself, your firmware build, your
  Wi-Fi stack, or the kernel's TCP implementation -- report those to
  the upstream projects.
- Resource exhaustion from your own configuration (e.g.,
  `polling_interval=0.001` against a slow slave). Use the circuit
  breaker (`error_threshold`, `pause_after_error`).
