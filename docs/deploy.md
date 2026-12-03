# Mikrobox Deploy

A small box (a USB stick running Alpine Linux from RAM) that logs onto network equipment
and pushes premade configs, one device or a whole pallet at a time. It can also back up
configs and factory reset devices. It has a web UI and a CLI (`mbdeploy`).

**Not tested on real hardware yet.** The login flows, config push, backup and reset logic
are covered by tests against scripted fake consoles for each vendor, and the web UI was
checked in a browser, but no real switch has been configured with it. The USB image is
boot-tested in QEMU by CI, not yet on real hardware. Expect to adjust prompts and timeouts
on first use.

## What it supports

| Vendor | Platform id | SSH | Serial | MAC-Telnet | Deploy | Backup | Factory reset |
|---|---|---|---|---|---|---|---|
| MikroTik RouterOS | `routeros` | yes | yes | yes | yes | `/export show-sensitive` | `/system reset-configuration` |
| Fortinet FortiGate | `fortios` | yes | yes | | yes | `show` | `execute factoryreset` |
| Cisco IOS / IOS-XE | `cisco_ios` | yes | yes | | yes | `show running-config` | `write erase` + `reload` |
| Aruba AOS-CX | `aruba_cx` | yes | yes | | yes | `show running-config` | `erase startup-config` + `boot system` |
| Aruba AOS-S (ProCurve) | `aruba_aoss` | yes | yes | | yes | `show running-config` | `erase startup-config` |
| Dell OS10 | `dell_os10` | yes | yes | | yes | `show running-configuration` | `delete startup-configuration` + `reload` |
| Dell N-series (DNOS 6) | `dell_dnos6` | yes | yes | | yes | `show running-config` | `delete startup-config` + `reload` |

Adding a vendor means adding one entry to `mikrobox/deploy/platforms.py`: its prompt,
error messages, first-boot questions, config mode commands, save and reset steps.

- **Login** handles first-boot prompts: forced password changes (set *New password*),
  RouterOS's license question, Cisco's setup dialog, `--More--` paging and `enable`.
- **MAC-Telnet** is how Winbox reaches a MikroTik by MAC address: no IP needed, only the
  same network segment. It uses the open-source `mactelnet` client, bundled on the stick.
  **Discover** finds MikroTiks on the cable (MNDP), like Winbox's Neighbors tab.
- **Serial** works on many USB-serial adapters at the same time.
- **SSH** to RouterOS uploads the script and runs `/import`; everything else types the
  config line by line and stops at the first error (or keeps going, if you ask it to).

## Templates

A template is the config text with `{{fields}}` filled per device, e.g.

```
hostname {{name}}
interface vlan 99
 ip address {{mgmt_ip}} 255.255.255.0
```

`name` is always the device name. Other values come from the device, or from the bulk job,
where they can use the device number: `mgmt_ip=10.20.99.{10+n}` gives `.11`, `.12`, ...

**Change** never edits a template in place: it makes a copy (`access-switch.edit1`) and
opens that, so the original stays clean. The CLI does the same with
`mbdeploy template edit NAME`.

### Importing Oxidized backups

Point it at the Oxidized output (a folder, the git repo, a git URL, or upload a .tar.gz or
.zip in the web UI). Each backup becomes a template named after the device. The vendor is
read from `router.db` (`name:model`); give a default for backups without one. By default the
hostname is replaced with `{{name}}` so a backup can be rolled onto replacement hardware.

```
mbdeploy import oxidized /media/usb/oxidized --prefix ox-
mbdeploy import oxidized https://git.example.net/oxidized.git --router-db /media/usb/router.db
```

Oxidized model names mapped: `routeros`, `fortios`, `ios`, `iosxe`, `aoscx`, `procurve`,
`os10`/`dellos10`/`dnos`, `powerconnect`/`dnos6`. Lines Oxidized hid (`<secret hidden>`)
are flagged on import.

## Jobs

A job is deploy, backup or factory reset, for many devices:

- **All at once**: every device on its own port in parallel.
- **One at a time**: in order.
- **One at a time, wait for me**: pauses before each device so you can move one console
  cable along a row of devices. Press *continue* in the UI or Enter in the CLI.

Every device gets its own log. **Retry failed** reruns only the ones that failed.
**Backup + factory reset** only resets a device after its config has been captured,
checked to look like a real config, saved, and read back from the stick.

After a job, **Console** opens a live terminal to the device in the browser (SSH, serial
or MAC-Telnet) so you can check it worked.

## CLI

```
mbdeploy ports                                  # USB-serial adapters
mbdeploy discover                               # MikroTiks by MAC
mbdeploy platforms
mbdeploy template add access-switch access.cfg --platform aruba_cx
mbdeploy device add fw-hq --platform fortios --ssh 192.168.1.99 --password '' --new-password 'S3cure!'
mbdeploy deploy fw-hq --template branch-fw
mbdeploy backup fw-hq core-1 --reset-after
mbdeploy bulk deploy --platform aruba_cx --count 8 --name 'acc-sw-{n:02}' \
    --template access-switch --serial /dev/ttyUSB0-7 --var 'mgmt_ip=10.20.99.{10+n}' --parallel
mbdeploy bulk reset --platform routeros --count 4 --mac auto --model 'hAP ax2'
mbdeploy bulk deploy --platform cisco_ios --count 5 --name 'edge-{n}' --template edge \
    --serial /dev/ttyUSB0 --one-at-a-time --wait-between
mbdeploy job list | job show 14 | job log 14 3 | job retry 14
mbdeploy serve --port 8080                      # the web UI
```

`--dry-run` renders everything and writes the logs without touching a device.

## The USB stick

The whole thing is one image you flash onto a USB stick (1.5 GB or bigger). It boots any
x86-64 PC (BIOS or UEFI) straight into Mikrobox Deploy, runs from RAM, needs no internet,
and keeps devices, templates, backups and logs on the stick.

**Download:** GitHub builds the image on every push and boot-tests it in a virtual machine.
Get `mbdeploy-usb.img.xz` from the
[Releases page](https://github.com/Langeboi/Mikrobox/releases) (`usb-main` once merged,
`usb-deploy-server` for this branch).

**Flash:** open it in [balenaEtcher](https://etcher.balena.io/) or Raspberry Pi Imager (both
take the `.xz` as is), pick the stick, flash. Or on Linux:

```
xz -dc mbdeploy-usb.img.xz | sudo dd of=/dev/sdX bs=4M conv=fsync status=progress
```

**Use:** boot a PC or laptop from the stick and plug it into your network or devices.
- Web UI on port 80: `http://10.99.99.1` (fixed address on eth0) or the DHCP address shown
  on the screen.
- Log in on the screen as `root` (no password at first) for the `mbdeploy` CLI. Set a
  password with `passwd`, then `lbu commit` to save it to the stick.
- Require a web UI password by setting `MBDEPLOY_PASSWORD` in `/etc/conf.d/mbdeploy`,
  then `lbu commit` and `rc-service mbdeploy restart`.

**Build it yourself** (needs Docker, no root):

```
./scripts/usb/build-image.sh                   # -> mbdeploy-usb.img
./scripts/usb/boot-test.sh mbdeploy-usb.img    # boots it in QEMU and checks the web UI
```

## Security notes

- Device passwords are stored in plain text on the stick (`mbdeploy/data/state.json`), and
  so are backups. Treat the stick like a password file.
- The web UI has no login unless you set a password, and its console window gives a shell
  on your devices. Keep it on a trusted network.
- SSH host keys are not pinned, because factory-fresh and reset devices get new keys.

## Development

```
pip install -e '.[dev]'
pytest tests/test_deploy.py
MIKROBOX_DEPLOY_DATA=/tmp/mbd python -m mikrobox.deploy serve --port 8099
```
