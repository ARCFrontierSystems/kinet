"""Interactive bits: a pre-filled line editor and yes/no prompts.

Prompts only ever appear when stdin and stdout are both terminals and --json
is not set. The terminal is always restored, even after an error.

Python's `readline` on macOS is usually libedit, which cannot pre-fill a
line, so `edit_line` is a small editor of its own (standard library only).
"""

from __future__ import annotations

import codecs
import contextlib
import os
import shutil
import sys
from typing import Iterator, Optional

try:
    import termios
    import tty
except ImportError:  # pragma: no cover - not on Windows
    termios = None  # type: ignore
    tty = None  # type: ignore


def interactive(json_mode: bool = False) -> bool:
    if json_mode or termios is None:
        return False
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False


@contextlib.contextmanager
def raw_mode(fd: int) -> Iterator[None]:
    old = termios.tcgetattr(fd)
    try:
        tty.setraw(fd, termios.TCSANOW)  # keep keys typed ahead
        yield
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def ask_yes_no(question: str, default: bool = False) -> bool:
    """Line-based [y/N] question. EOF counts as the default."""
    hint = "[Y/n]" if default else "[y/N]"
    try:
        answer = input(f"{question} {hint} ")
    except EOFError:
        print()
        return default
    answer = answer.strip().lower()
    if not answer:
        return default
    return answer in ("y", "yes")


class _Editor:
    def __init__(self, prompt: str, initial: str, out):
        self.prompt = prompt
        self.buf = list(initial)
        self.pos = len(self.buf)
        self.out = out
        self.offset = 0

    def _width(self) -> int:
        cols = shutil.get_terminal_size((80, 24)).columns
        return max(10, cols - len(self.prompt) - 1)

    def draw(self) -> None:
        width = self._width()
        # Scroll horizontally so the cursor stays visible on one line.
        if self.pos < self.offset:
            self.offset = self.pos
        elif self.pos > self.offset + width:
            self.offset = self.pos - width
        visible = "".join(self.buf[self.offset:self.offset + width])
        back = len(visible) - (self.pos - self.offset)
        self.out.write("\r" + self.prompt + visible + "\x1b[K" + (f"\x1b[{back}D" if back > 0 else ""))
        self.out.flush()

    def word_left(self) -> int:
        i = self.pos
        while i > 0 and self.buf[i - 1] == " ":
            i -= 1
        while i > 0 and self.buf[i - 1] != " ":
            i -= 1
        return i

    def handle_escape(self, seq: str) -> None:
        if seq in ("[D", "OD"):
            self.pos = max(0, self.pos - 1)
        elif seq in ("[C", "OC"):
            self.pos = min(len(self.buf), self.pos + 1)
        elif seq in ("[H", "OH", "[1~", "[7~"):
            self.pos = 0
        elif seq in ("[F", "OF", "[4~", "[8~"):
            self.pos = len(self.buf)
        elif seq == "[3~" and self.pos < len(self.buf):
            del self.buf[self.pos]
        elif seq in ("b", "[1;3D", "[1;5D"):
            self.pos = self.word_left()
        elif seq in ("f", "[1;3C", "[1;5C"):
            i = self.pos
            while i < len(self.buf) and self.buf[i] == " ":
                i += 1
            while i < len(self.buf) and self.buf[i] != " ":
                i += 1
            self.pos = i


def edit_line(prompt: str, initial: str = "") -> Optional[str]:
    """Edit `initial` in place. Enter returns the text; Ctrl+C raises
    KeyboardInterrupt; Ctrl+D on an empty line returns None."""
    fd = sys.stdin.fileno()
    out = sys.stdout
    ed = _Editor(prompt, initial, out)
    decoder = codecs.getincrementaldecoder("utf-8")("replace")

    def read_char() -> str:
        while True:
            b = os.read(fd, 1)
            if not b:
                raise EOFError
            ch = decoder.decode(b)
            if ch:
                return ch

    with raw_mode(fd):
        ed.draw()
        try:
            while True:
                ch = read_char()
                if ch in ("\r", "\n"):
                    break
                if ch == "\x03":  # Ctrl+C
                    raise KeyboardInterrupt
                if ch == "\x04":  # Ctrl+D
                    if not ed.buf:
                        return None
                    if ed.pos < len(ed.buf):
                        del ed.buf[ed.pos]
                elif ch in ("\x7f", "\x08"):
                    if ed.pos > 0:
                        del ed.buf[ed.pos - 1]
                        ed.pos -= 1
                elif ch == "\x01":
                    ed.pos = 0
                elif ch == "\x05":
                    ed.pos = len(ed.buf)
                elif ch == "\x02":
                    ed.pos = max(0, ed.pos - 1)
                elif ch == "\x06":
                    ed.pos = min(len(ed.buf), ed.pos + 1)
                elif ch == "\x0b":  # Ctrl+K: delete to end
                    del ed.buf[ed.pos:]
                elif ch == "\x15":  # Ctrl+U: delete to start
                    del ed.buf[:ed.pos]
                    ed.pos = 0
                elif ch == "\x17":  # Ctrl+W: delete previous word
                    start = ed.word_left()
                    del ed.buf[start:ed.pos]
                    ed.pos = start
                elif ch == "\x1b":
                    seq = read_char()
                    if seq in ("[", "O"):
                        nxt = read_char()
                        seq += nxt
                        while nxt.isdigit() or nxt == ";":
                            nxt = read_char()
                            seq += nxt
                    ed.handle_escape(seq)
                elif ch == "\t":
                    ed.buf.insert(ed.pos, " ")
                    ed.pos += 1
                elif ch >= " ":
                    ed.buf.insert(ed.pos, ch)
                    ed.pos += 1
                ed.draw()
        finally:
            out.write("\r\n")
            out.flush()
    return "".join(ed.buf)


def read_key(prompt: str = "") -> str:
    """Read one key press in raw mode (terminal restored afterwards).

    Returns the lower-case character; Ctrl+C, Ctrl+D and Esc return "q".
    Arrow keys and other escape sequences are ignored.
    """
    fd = sys.stdin.fileno()
    if prompt:
        sys.stdout.write(prompt)
        sys.stdout.flush()
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    with raw_mode(fd):
        while True:
            b = os.read(fd, 1)
            if not b or b in (b"\x03", b"\x04"):
                ch = "q"
                break
            if b == b"\x1b":
                import select

                ready, _, _ = select.select([fd], [], [], 0.05)
                if not ready:
                    ch = "q"  # a lone Esc
                    break
                os.read(fd, 16)  # swallow the rest of an arrow-key sequence
                continue
            ch = decoder.decode(b)
            if ch and ch not in ("\r", "\n", " "):
                ch = ch.lower()
                break
    sys.stdout.write((ch if ch != "q" or prompt else "") + "\r\n")
    sys.stdout.flush()
    return ch
