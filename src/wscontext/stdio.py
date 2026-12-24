"""UTF-8 on the standard streams, whatever code page the system uses. Stdlib only; safe in a hook."""

import io
import sys


def use_utf8() -> None:
    """Call once per process, before anything reads or prints. No byte and no character raises:
    a bad input byte becomes U+FFFD, and half a surrogate pair is printed as its `\\udXXX`
    escape, which in JSON output is the same character."""
    # Set here and not in the launcher's environment, which child processes would inherit.
    for stream, errors in ((sys.stdin, "replace"), (sys.stdout, "backslashreplace"),
                           (sys.stderr, "backslashreplace")):
        if isinstance(stream, io.TextIOWrapper):  # None without a console, a StringIO in a test
            stream.reconfigure(encoding="utf-8", errors=errors)
