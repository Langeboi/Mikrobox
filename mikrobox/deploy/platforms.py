"""What differs between vendors: prompts, first-boot dialogs, how to enter config, save and reset.

Each platform is plain data, so adding a vendor means adding one entry here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum


class Platform(str, Enum):
    routeros = "routeros"  # MikroTik
    fortios = "fortios"  # Fortinet FortiGate
    cisco_ios = "cisco_ios"  # Cisco IOS / IOS-XE
    aruba_cx = "aruba_cx"  # Aruba AOS-CX switches (6000/6100/6200/6300...)
    aruba_aoss = "aruba_aoss"  # Aruba/HPE AOS-S (ProCurve: 2530, 2930F...)
    dell_os10 = "dell_os10"  # Dell EMC SmartFabric OS10
    dell_dnos6 = "dell_dnos6"  # Dell EMC Networking N-series (DNOS 6)


# Responses in dialogs and reset steps. Tokens in <angle brackets> are filled from credentials.
USERNAME, PASSWORD, NEW_PASSWORD, ENABLE_PASSWORD = "<username>", "<password>", "<new_password>", "<enable_password>"


@dataclass(frozen=True)
class Answer:
    pattern: re.Pattern
    response: str  # sent followed by Enter unless raw=True
    raw: bool = False


@dataclass(frozen=True)
class Step:
    """One command of a multi-step sequence (reset, save), with answers to its questions."""

    command: str
    answers: tuple[Answer, ...] = ()
    ignore_errors: bool = False
    reboots: bool = False  # the device goes away after this; don't wait for the prompt


def _a(pattern: str, response: str, raw: bool = False, flags: int = re.I) -> Answer:
    return Answer(re.compile(pattern, flags), response, raw)


CISCO_PROMPT = re.compile(r"^[A-Za-z0-9._\-/:@]{1,64}(\([^)\n]{1,40}\))?[>#] ?$")
CISCO_ERRORS = re.compile(
    r"^\s*% ?(Invalid input|Incomplete command|Ambiguous command|Unknown command|"
    r"Unrecognized command|Error)|^\s*Invalid input:|^\s*Error:",
    re.I | re.M,
)

# Login handling shared by every platform.
LOGIN = re.compile(r"(?<!Last )([Ll]ogin|[Uu]sername|User Name|User): ?$")
PASSWORD_PROMPT = re.compile(
    r"(?<![Nn]ew )(?<![Rr]epeat )(?<![Cc]onfirm )(?<![Rr]e-enter )(?<![Rr]etype )"
    r"(?<!new )[Pp]assword: ?$"
)
NEW_PASSWORD_PROMPT = re.compile(
    r"((New|new|Enter new|Enter a new|Enter the new) [Pp]assword|"
    r"(Confirm|confirm|Re-enter|Retype|repeat new|Confirm new|Re-enter new) ?[Pp]assword)[:>] ?$"
)
LOGIN_FAILED = re.compile(
    r"Login failed|Login incorrect|incorrect username or password|Access denied|"
    r"Authentication failed|Invalid (username|login)",
    re.I,
)
COMMON_DIALOGS = (
    _a(r"--More--\s*$|-- ?MORE ?--.*$|<--- More --->\s*$", " ", raw=True),
    _a(r"Press any key to continue\s*$", " ", raw=True),
    _a(r"Press RETURN to get started", "", raw=False),
)


@dataclass(frozen=True)
class PlatformSpec:
    name: Platform
    label: str
    prompt: re.Pattern
    errors: re.Pattern
    comment_prefixes: tuple[str, ...]
    dialogs: tuple[Answer, ...] = ()  # first-boot questions to answer during login
    setup: tuple[str, ...] = ()  # commands after login (disable paging etc.)
    enable: bool = False  # user-exec prompt ends in '>' and needs 'enable'
    config_enter: tuple[str, ...] = ()
    config_exit: tuple[str, ...] = ()
    save: tuple[Step, ...] = ()
    reset: tuple[Step, ...] = ()
    show_config: str = "show running-config"  # prints the config for backups
    config_marker: re.Pattern = re.compile(r"^(hostname|interface|version|vlan) ", re.M)
    login_suffix: str = ""  # appended to the username (RouterOS console options)
    mac_telnet: bool = False


ROUTEROS = PlatformSpec(
    name=Platform.routeros,
    label="MikroTik RouterOS",
    prompt=re.compile(r"\[[^\[\]\n]+@[^\[\]\n]+\] [^\n]*> ?$"),
    errors=re.compile(
        r"bad command name|syntax error|expected end of command|expected command name|"
        r"invalid value|input does not match|no such item|failure:|ambiguous value|"
        r"missing value|not enough permissions|out of range|Script Error",
        re.I,
    ),
    comment_prefixes=("#",),
    dialogs=(_a(r"software license\? \[Y/n\]: ?$", "n"),),
    show_config="/export show-sensitive",
    config_marker=re.compile(r"^/[a-z]", re.M),
    # Reset is built in console.py from ResetOptions.
    # c = no colours, t = no terminal detection, e = dumb terminal, 512w = wide lines.
    login_suffix="+cte512w",
    mac_telnet=True,
)

FORTIOS = PlatformSpec(
    name=Platform.fortios,
    label="Fortinet FortiGate (FortiOS)",
    prompt=re.compile(r"^[A-Za-z0-9._\-]{1,64}( \([^)\n]{1,40}\))? [#$] ?$"),
    errors=re.compile(
        r"Command fail|command parse error|Unknown action|entry not found|"
        r"value parse error|invalid (input|value)|object check operator error",
        re.I,
    ),
    comment_prefixes=("#",),
    dialogs=(
        _a(r"Do you want to continue\? \(y/n\)\s*$", "y", raw=True),
    ),
    setup=("config system console", "set output standard", "end"),
    show_config="show",
    config_marker=re.compile(r"^config ", re.M),
    reset=(
        Step("execute factoryreset", (_a(r"\(y/n\)\s*$", "y", raw=True),), reboots=True),
    ),
)

CISCO_IOS = PlatformSpec(
    name=Platform.cisco_ios,
    label="Cisco IOS / IOS-XE",
    prompt=CISCO_PROMPT,
    errors=CISCO_ERRORS,
    comment_prefixes=("!",),
    dialogs=(
        _a(r"initial configuration dialog\? \[yes/no\]: ?$", "no"),
        _a(r"terminate autoinstall\? \[yes\]: ?$", "yes"),
    ),
    setup=("terminal length 0", "terminal width 0"),
    enable=True,
    config_enter=("configure terminal",),
    config_exit=("end",),
    save=(Step("write memory", (_a(r"\[confirm\]\s*$", ""),)),),
    reset=(
        Step("write erase", (_a(r"\[confirm\]\s*$", ""),)),
        Step("delete /force flash:vlan.dat", ignore_errors=True),
        Step(
            "reload",
            (
                _a(r"Save\? \[yes/no\]: ?$", "no"),
                _a(r"Proceed with reload\? \[confirm\]\s*$", ""),
            ),
            reboots=True,
        ),
    ),
)

ARUBA_CX = PlatformSpec(
    name=Platform.aruba_cx,
    label="Aruba AOS-CX",
    prompt=CISCO_PROMPT,
    errors=CISCO_ERRORS,
    comment_prefixes=("!",),
    setup=("no page",),
    config_enter=("configure terminal",),
    config_exit=("end",),
    save=(Step("write memory"),),
    reset=(
        Step("erase startup-config", (_a(r"\(y/n\)\??\s*$", "y"),)),
        Step(
            "boot system",
            (
                _a(r"save the current configuration.*\(y/n\)\??\s*$", "n"),
                _a(r"Continue \(y/n\)\??\s*$", "y"),
            ),
            reboots=True,
        ),
    ),
)

ARUBA_AOSS = PlatformSpec(
    name=Platform.aruba_aoss,
    label="Aruba AOS-S (ProCurve)",
    prompt=CISCO_PROMPT,
    errors=re.compile(r"Invalid input|Incomplete input|Ambiguous input|Unknown command|Error:", re.I),
    comment_prefixes=(";", "!"),
    setup=("no page",),
    enable=True,
    config_enter=("configure terminal",),
    config_exit=("end",),
    save=(Step("write memory"),),
    reset=(
        Step("erase startup-config", (_a(r"continue \[y/n\]\??\s*$", "y", raw=True),), reboots=True),
    ),
)

DELL_OS10 = PlatformSpec(
    name=Platform.dell_os10,
    label="Dell SmartFabric OS10",
    prompt=CISCO_PROMPT,
    show_config="show running-configuration",
    errors=CISCO_ERRORS,
    comment_prefixes=("!",),
    setup=("terminal length 0",),
    config_enter=("configure terminal",),
    config_exit=("end",),
    save=(Step("write memory"),),
    reset=(
        Step("delete startup-configuration", (_a(r"\[confirm yes/no.*\]: ?$", "yes"),)),
        Step(
            "reload",
            (
                _a(r"Save\? \[yes/no\]: ?$", "no"),
                _a(r"reboot the system\? \[confirm yes/no\]: ?$", "yes"),
            ),
            reboots=True,
        ),
    ),
)

DELL_DNOS6 = PlatformSpec(
    name=Platform.dell_dnos6,
    label="Dell N-series (DNOS 6)",
    prompt=CISCO_PROMPT,
    errors=CISCO_ERRORS,
    comment_prefixes=("!",),
    setup=("terminal length 0",),
    enable=True,
    config_enter=("configure",),
    config_exit=("end",),
    save=(Step("copy running-config startup-config", (_a(r"\(y/n\)\s*$", "y", raw=True),)),),
    reset=(
        Step("delete startup-config", (_a(r"\(y/n\)\s*$", "y", raw=True),)),
        Step(
            "reload",
            (
                _a(r"save them now\? \(y/n\)\s*$", "n", raw=True),
                _a(r"\(y/n\)\s*$", "y", raw=True),
            ),
            reboots=True,
        ),
    ),
)

PLATFORMS: dict[Platform, PlatformSpec] = {
    p.name: p for p in (ROUTEROS, FORTIOS, CISCO_IOS, ARUBA_CX, ARUBA_AOSS, DELL_OS10, DELL_DNOS6)
}


def spec(platform: Platform | str) -> PlatformSpec:
    return PLATFORMS[Platform(platform)]
