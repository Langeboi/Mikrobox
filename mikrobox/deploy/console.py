"""Drive a network device's text console: log in, get past first-boot prompts, push
config, save, factory reset. The vendor differences live in platforms.py.

Works over any byte stream with read(timeout)/write/close, so serial ports, MAC-Telnet
and SSH shells all share the same logic.
"""

from __future__ import annotations

import re
import time
from typing import Callable, Optional, Protocol

from .models import Credentials, ResetOptions
from .platforms import (
    COMMON_DIALOGS, ENABLE_PASSWORD, LOGIN, LOGIN_FAILED, NEW_PASSWORD, NEW_PASSWORD_PROMPT,
    PASSWORD, PASSWORD_PROMPT, USERNAME, Answer, Platform, PlatformSpec, Step,
)

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b[=>()][0-9A-B]?|\x08|\r|\x00")
CONFIRM_RESET = re.compile(r"\[y/N\]: ?$")


class Stream(Protocol):
    def read(self, timeout: float) -> bytes: ...
    def write(self, data: bytes) -> None: ...
    def close(self) -> None: ...


class ConsoleError(RuntimeError):
    pass


class LoginError(ConsoleError):
    pass


class CommandFailed(ConsoleError):
    pass


class Console:
    def __init__(
        self,
        stream: Stream,
        platform: PlatformSpec,
        creds: Credentials,
        log: Callable[[str], None] = lambda s: None,
        command_timeout: float = 30.0,
        login_timeout: float = 60.0,
    ) -> None:
        self.stream = stream
        self.p = platform
        self.creds = creds
        self.log = log
        self.command_timeout = command_timeout
        self.login_timeout = login_timeout
        self.buf = ""
        self.last_line = ""

    # low level

    def _fill(self, response: str) -> str:
        c = self.creds
        return (
            response.replace(USERNAME, c.username + self.p.login_suffix)
            .replace(PASSWORD, c.password)
            .replace(NEW_PASSWORD, c.new_password or "")
            .replace(ENABLE_PASSWORD, c.enable_password or c.password)
        )

    def send(self, text: str, secret: bool = False, enter: bool = True) -> None:
        self.log(f"\n>>> {'********' if secret else text}\n")
        self.stream.write((text + ("\r" if enter else "")).encode())

    def _pump(self, timeout: float) -> bool:
        data = self.stream.read(timeout)
        if not data:
            return False
        text = ANSI.sub("", data.decode("utf-8", "replace"))
        self.log(text)
        self.buf += text
        return True

    def expect(
        self, patterns: list[re.Pattern], timeout: float, poke: Optional[float] = None
    ) -> tuple[int, str]:
        """Wait until the buffer's last line matches a pattern. Returns (index, all text before).
        The matched line itself is kept in self.last_line."""
        deadline = time.monotonic() + timeout
        last_data = time.monotonic()
        while True:
            tail = self.buf.rsplit("\n", 1)[-1]
            for i, pat in enumerate(patterns):
                if pat.search(tail):
                    before = self.buf[: len(self.buf) - len(tail)]
                    self.buf = ""
                    self.last_line = tail
                    return i, before
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ConsoleError(f"timed out waiting for the device; last output: {tail[-120:]!r}")
            if self._pump(min(remaining, 0.5)):
                last_data = time.monotonic()
            elif poke and time.monotonic() - last_data > poke:
                self.send("")
                last_data = time.monotonic()

    def _answer(self, ans: Answer) -> None:
        resp = self._fill(ans.response)
        self.send(resp, secret=resp != ans.response, enter=not ans.raw)

    # login

    def login(self, send_username: bool = True) -> None:
        """Get to a privileged prompt from whatever state the console is in."""
        dialogs = list(COMMON_DIALOGS) + list(self.p.dialogs)
        patterns = [self.p.prompt, NEW_PASSWORD_PROMPT, PASSWORD_PROMPT, LOGIN] + [
            d.pattern for d in dialogs
        ]
        self.send("")
        logins = passwords = 0
        deadline = time.monotonic() + self.login_timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise LoginError("no login prompt or shell prompt from the device")
            i, before = self.expect(patterns, remaining, poke=5.0)
            if LOGIN_FAILED.search(before):
                raise LoginError("login failed: wrong username or password")
            if i == 0:
                break
            if i == 1:
                if not self.creds.new_password:
                    raise LoginError("device wants a new password on first login; set new_password")
                self.send(self.creds.new_password, secret=True)
            elif i == 2:
                passwords += 1
                if passwords > 3:
                    raise LoginError("login failed: password not accepted")
                self.send(self.creds.password, secret=True)
            elif i == 3:
                logins += 1
                if logins > 1 or not send_username:
                    raise LoginError("login failed: wrong username or password")
                self.send(self.creds.username + self.p.login_suffix)
            else:
                self._answer(dialogs[i - 4])
        if self.p.enable:
            self._enable()
        for cmd in self.p.setup:
            self.run(cmd)

    def _enable(self) -> None:
        """Cisco-style user exec ('>') to privileged exec ('#')."""
        if not self.last_line.rstrip().endswith(">"):
            return
        self.send("enable")
        i, _ = self.expect([self.p.prompt, PASSWORD_PROMPT], self.command_timeout)
        if i == 1:
            self.send(self.creds.enable_password or self.creds.password, secret=True)
            self.expect([self.p.prompt], self.command_timeout)
        if not self.last_line.rstrip().endswith("#"):
            raise LoginError("could not enter privileged mode ('enable' was refused)")

    # commands

    def run(self, command: str, timeout: Optional[float] = None, check: bool = True) -> str:
        """Type one command and wait for the prompt. Raises CommandFailed on a device error."""
        self.send(command)
        pats = [self.p.prompt] + [d.pattern for d in COMMON_DIALOGS[:1]]
        while True:
            i, out = self.expect(pats, timeout or self.command_timeout)
            if i == 0:
                break
            self._answer(COMMON_DIALOGS[0])  # --More--
        out = out.split("\n", 1)[1] if "\n" in out else ""  # drop the echoed command
        if check and self.p.errors.search(out):
            raise CommandFailed(f"{command[:80]!r}: {out.strip()[:300]}")
        return out

    def run_step(self, step: Step) -> None:
        self.send(self._fill(step.command))
        pats = [self.p.prompt] + [a.pattern for a in step.answers]
        collected = ""
        while True:
            try:
                i, out = self.expect(pats, self.command_timeout)
            except (ConsoleError, OSError, EOFError):
                if step.reboots:
                    return  # the device went away, which is what a reboot looks like
                raise
            collected += out
            if i == 0:
                break
            self._answer(step.answers[i - 1])
            if step.reboots and i == len(pats) - 1:
                self._drain(5)
                return
        if not step.ignore_errors and self.p.errors.search(collected):
            raise CommandFailed(f"{step.command!r}: {collected.strip()[:300]}")

    def _drain(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        try:
            while time.monotonic() < end:
                self._pump(0.5)
        except (OSError, EOFError):
            pass

    def run_script(self, lines: list[str], continue_on_error: bool = False,
                   progress: Callable[[int, int], None] = lambda done, total: None) -> list[str]:
        errors = []
        for cmd in self.p.config_enter:
            self.run(cmd)
        for n, line in enumerate(lines, 1):
            try:
                self.run(line)
            except CommandFailed as e:
                if not continue_on_error:
                    raise CommandFailed(f"line {n}: {e}") from None
                errors.append(f"line {n}: {e}")
            progress(n, len(lines))
        for cmd in self.p.config_exit:
            self.run(cmd)
        return errors

    def save(self) -> None:
        for step in self.p.save:
            self.run_step(step)

    # RouterOS file and reset helpers

    def write_file(self, name: str, text: str) -> None:
        """Create a small text file on a RouterOS device from the console."""
        if len(text) > 4000:
            raise ConsoleError("file too large to create from the console (4000 characters max)")
        self.run(f'/file add name="{name}" contents="{routeros_escape(text)}"')

    def reset(self, opts: ResetOptions, after_file: Optional[str] = None) -> None:
        if self.p.name != Platform.routeros:
            if opts.run_after_reset:
                raise ConsoleError("run_after_reset only works on MikroTik")
            for step in self.p.reset:
                self.run_step(step)
            return
        cmd = "/system reset-configuration skip-backup=yes"
        cmd += " no-defaults=" + ("no" if opts.keep_defaults else "yes")
        cmd += " keep-users=" + ("yes" if opts.keep_users else "no")
        if after_file:
            cmd += f' run-after-reset="{after_file}"'
        self.run_step(Step(cmd, (Answer(CONFIRM_RESET, "y"),), reboots=True))


def routeros_escape(text: str) -> str:
    out = text.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("?", "\\?")
    return out.replace("\r", "").replace("\n", "\\n").replace("\t", "\\t")
