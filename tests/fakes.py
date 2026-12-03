"""Scripted stand-ins for device consoles, enough to exercise the login and push logic."""

from __future__ import annotations


class FakeConsole:
    """Line-based fake. Subclasses implement on_line(line) and may set raw_handler for
    single-key answers like (y/n)."""

    def __init__(self) -> None:
        self.out = bytearray()
        self.inbuf = ""
        self.lines: list[str] = []  # every line the device received
        self.raw_handler = None
        self.closed = False
        self.eof = False

    # Stream protocol
    def read(self, timeout: float) -> bytes:
        if self.out:
            data = bytes(self.out)
            self.out.clear()
            return data
        if self.eof:
            raise EOFError("device rebooted")
        return b""

    def write(self, data: bytes) -> None:
        for ch in data.decode():
            if self.raw_handler is not None:
                h, self.raw_handler = self.raw_handler, None
                h(ch)
                continue
            if ch == "\r":
                line, self.inbuf = self.inbuf, ""
                self.lines.append(line)
                self.on_line(line)
            else:
                self.inbuf += ch

    def close(self) -> None:
        self.closed = True

    def say(self, text: str) -> None:
        self.out += text.replace("\n", "\r\n").encode()

    def on_line(self, line: str) -> None:  # pragma: no cover - abstract
        raise NotImplementedError


class FakeRouterOS(FakeConsole):
    def __init__(self, password="", first_boot=True, identity="MikroTik") -> None:
        super().__init__()
        self.password, self.first_boot, self.identity = password, first_boot, identity
        self.state = "idle"
        self.new_password = None
        self.broken_export = False
        self.commands: list[str] = []

    @property
    def prompt(self) -> str:
        return f"[admin@{self.identity}] > "

    def on_line(self, line: str) -> None:
        s = self.state
        if s == "idle":
            self.state = "user"
            self.say("\nMikroTik Login: ")
        elif s == "user":
            self.username = line
            self.state = "pass"
            self.say("\nPassword: ")
        elif s == "pass":
            if line != self.password:
                self.state = "user"
                self.say("\nLogin failed, incorrect username or password\n\nMikroTik Login: ")
            elif self.first_boot:
                self.state = "license"
                self.say("\n\n  MMM      MMM       KKK\n\nDo you want to see the software license? [Y/n]: ")
            else:
                self.state = "shell"
                self.say("\n" + self.prompt)
        elif s == "license":
            self.state = "newpw"
            self.say("\nChange your password\n\nnew password> ")
        elif s == "newpw":
            self.new_password = line
            self.state = "repeat"
            self.say("\nrepeat new password> ")
        elif s == "repeat":
            self.state = "shell"
            self.say("\nPassword changed\n" + self.prompt)
        elif s == "shell":
            self.commands.append(line)
            self.say(line + "\n")
            if line.startswith("/bad"):
                self.say("bad command name bad (line 1 column 2)\n" + self.prompt)
            elif line.startswith("/export"):
                if self.broken_export:
                    self.say(self.prompt)
                    return
                self.say(f"# 2026-12-02 19:00:00 by RouterOS 7.20.4\n/system identity\nset name={self.identity}\n"
                         "/ip address\nadd address=10.0.0.1/24 interface=ether1\n" + self.prompt)
            elif line.startswith("/system reset-configuration"):
                self.say("Dangerous! Reset anyway? [y/N]: ")
                self.state = "confirm"
            else:
                if line.startswith("/system identity set name="):
                    self.identity = line.split("=", 1)[1].strip('"')
                self.say(self.prompt)
        elif s == "confirm":
            if line == "y":
                self.say("\nSystem configuration will be reset\n")
                self.eof = True


class FakeCisco(FakeConsole):
    def __init__(self, password="cisco", enable="secret", hostname="Switch") -> None:
        super().__init__()
        self.password, self.enable, self.hostname = password, enable, hostname
        self.state = "idle"
        self.mode = ">"
        self.commands: list[str] = []
        self.saved = False

    def prompt(self) -> str:
        return {">": f"{self.hostname}>", "#": f"{self.hostname}#",
                "config": f"{self.hostname}(config)#", "if": f"{self.hostname}(config-if)#"}[self.mode]

    def on_line(self, line: str) -> None:
        s = self.state
        if s == "idle":
            self.state = "user"
            self.say("\n\nUser Access Verification\n\nUsername: ")
        elif s == "user":
            self.state = "pass"
            self.say("\nPassword: ")
        elif s == "pass":
            if line != self.password:
                self.state = "user"
                self.say("\n% Login invalid\n\nUsername: ")
            else:
                self.state = "shell"
                self.say("\n" + self.prompt())
        elif s == "enable":
            self.state = "shell"
            if line == self.enable:
                self.mode = "#"
            else:
                self.say("\n% Access denied\n")
            self.say("\n" + self.prompt())
        elif s == "confirm_erase":
            self.state = "shell"
            self.say("[OK]\nErase of nvram: complete\n" + self.prompt())
        elif s == "reload_save":
            self.state = "reload_confirm"
            self.say("\nProceed with reload? [confirm]")
        elif s == "reload_confirm":
            self.eof = True
        else:
            self.shell(line)

    def shell(self, line: str) -> None:
        self.commands.append(line)
        self.say(line + "\n")
        cmd = line.strip()
        if cmd == "enable" and self.mode == ">":
            self.state = "enable"
            self.say("Password: ")
            return
        if "bogus" in cmd:
            self.say("                ^\n% Invalid input detected at '^' marker.\n\n")
        elif cmd == "configure terminal":
            self.mode = "config"
            self.say("Enter configuration commands, one per line.  End with CNTL/Z.\n")
        elif cmd.startswith("interface "):
            self.mode = "if"
        elif cmd.startswith("hostname "):
            self.hostname = cmd.split()[1]
        elif cmd == "end":
            self.mode = "#"
        elif cmd == "show running-config":
            self.say(f"Building configuration...\n\nCurrent configuration : 120 bytes\n!\nversion 15.2\n"
                     f"hostname {self.hostname}\n!\ninterface Gi0/1\n description uplink\n!\nend\n\n")
        elif cmd == "write memory":
            self.saved = True
            self.say("Building configuration...\n[OK]\n")
        elif cmd == "write erase":
            self.state = "confirm_erase"
            self.say("Erasing the nvram filesystem will remove all configuration files! Continue? [confirm]")
            return
        elif cmd.startswith("delete /force flash:vlan.dat"):
            self.say("%Error deleting flash:vlan.dat (No such file or directory)\n")
        elif cmd == "reload":
            self.state = "reload_save"
            self.say("\nSystem configuration has been modified. Save? [yes/no]: ")
            return
        self.say(self.prompt())


class FakeFortiGate(FakeConsole):
    def __init__(self) -> None:
        super().__init__()
        self.state = "idle"
        self.vdom = ""
        self.commands: list[str] = []
        self.new_password = None

    def prompt(self) -> str:
        return f"FGT60F{' (' + self.vdom + ')' if self.vdom else ''} # "

    def on_line(self, line: str) -> None:
        s = self.state
        if s == "idle":
            self.state = "user"
            self.say("\nFGT60F login: ")
        elif s == "user":
            self.state = "pass"
            self.say("\nPassword: ")
        elif s == "pass":
            self.state = "new"
            self.say("\nYou are forced to change your password. Please input a new password.\nNew Password: ")
        elif s == "new":
            self.new_password = line
            self.state = "confirm"
            self.say("\nConfirm Password: ")
        elif s == "confirm":
            self.state = "shell"
            self.say("\nWelcome!\n\n" + self.prompt())
        else:
            self.commands.append(line)
            self.say(line + "\n")
            if line.startswith("config "):
                self.vdom = line.split()[-1]
            elif line == "end":
                self.vdom = ""
            elif line == "execute factoryreset":
                self.say("This operation will reset the system to factory default!\nDo you want to continue? (y/n)")
                self.raw_handler = self._reset
                return
            elif "nonsense" in line:
                self.say("command parse error before 'nonsense'\nCommand fail. Return code -61\n")
            self.say(self.prompt())

    def _reset(self, ch: str) -> None:
        if ch == "y":
            self.say("y\n\nSystem is resetting to factory default...\n")
            self.eof = True
