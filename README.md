# brother-label-wifi

A Linux command-line tool that sets up Wi-Fi and network settings on Brother label printers over
USB. It asks for the network name, security, password and IPv4 settings, writes them after you
confirm, and checks that the printer joined the network. Every write is preceded by a backup.

## Supported devices

Tested: PT-P750W.

Other Brother label printers (PT-, QL-, TD-, RJ-, PJ-) run in cautious mode. You confirm first
("Continue anyway?"). Only settings that mean the same on all models are offered, so there are no
Extended settings. Some series are refused. Other Brother devices, such as multifunction printers,
are ignored.

**Tried it on another model?** Please open an
[issue](https://github.com/FabianRig/brother-label-wifi/issues) with the model name and what
worked, so the model can be marked as tested. If something goes wrong, open an issue too: say what
you did and paste the tool's output, with the serial number, MAC address and network name removed.

## Requirements

- Linux
- Python 3.13 or newer
- libusb 1.0
- Permission to open the printer's USB device (see below)

## Running

```sh
uvx brother-label-wifi                        # or: pipx install brother-label-wifi
nix run github:FabianRig/brother-label-wifi
```

`nix run` takes the latest commit on main. To run a release, add its tag, for example
`nix run github:FabianRig/brother-label-wifi/v0.1.1`.

From a checkout, run `uv run brother-label-wifi` or `nix run .`. `nix develop` opens a
development shell with uv, Python and libusb.

## USB access

If access is missing, the tool says so and offers two ways. It shows each command and asks before
it runs anything.

- **Once:** `sudo chown` of the device to your user. This lasts until the printer is unplugged or
  restarted.
- **Permanently:** a udev rule. `brother-label-wifi udev` shows the rule and how to install it, and
  `udev --install` installs it as `/etc/udev/rules.d/70-brother-label-wifi.rules` (asks first, uses
  sudo).
- **NixOS:** `brother-label-wifi udev` prints a `services.udev.packages` snippet instead. Add it to
  your configuration, run `sudo nixos-rebuild switch` and plug the printer in again.

## Usage

`brother-label-wifi` without a command opens the main menu. Its items are Set up Wi-Fi, Show
settings, Ping printer, Read status (SNMP), Export settings, Restore a backup… and Quit. Ping and
status appear only while the printer has an address. With several printers, the menu, `setup`
and `restore` let you pick one; every command that uses USB takes `--device` (serial number or
`bus:address`, see `list`). If the printer cannot be reached over USB, the menu offers to try
again or quit.

| Command | Does |
| --- | --- |
| `setup` | Run the guided setup without the menu |
| `list` | List connected printers (needs no device access) |
| `show` | Show the current settings |
| `status [HOST]` | Show media and errors over SNMP; without a host, the address is read over USB |
| `export [FILE]` | Save the settings; without a file, to the backup folder. `--force` overwrites |
| `restore FILE` | Write a backup or export back to the printer |
| `udev [--install]` | Show or install the udev rule |
| `help [COMMAND]` | Show help for the tool or one command |

Exit codes: 0 done, 1 stopped (for example cancelled, or the printer did not join), 2 error.

Ctrl+C goes back one level:
- In the main menu it quits.
- In an action's questions it returns to the menu.
- In the setup questions it asks "Cancel setup?".
- In Extended settings it means Back.
- At "Write to printer?" it means no.

## Guided setup

1. When the setup starts, the current settings are saved to a backup file.
2. **Wi-Fi:** network name, security (only kinds the printer supports) and password. The password
   is asked twice, is not echoed, and has 8 to 63 printable ASCII characters. If the network stays
   the same, you are first asked "Change Wi-Fi password?".
3. **IPv4:** "Automatic (DHCP)" sets the address and the DNS servers to automatic. "Static address"
   asks for address, subnet mask, gateway and up to two DNS servers. Leave a DNS server empty for
   none.
4. **Extended settings** (tested models, optional): node name, IPv6, address method (also BOOTP and
   RARP), and DNS servers, which switches DNS between automatic and manual on its own.
5. **Review:** the changes are listed. Nothing is written until you confirm.

After writing, the tool shows "Checking the connection… N s left". It gives the printer 10 s to
settle and then up to 30 s to report an address, or up to 60 s after a restart. A printer with a
static address reports it whether or not it has joined. In that case the tool says joining could
not be confirmed and suggests a ping.

If no address appears, you can keep waiting, restart the printer, restore the backup (after a
setup) or leave it as is. This is expected when the new network is out of reach.

The printer fetches new DHCP values only when it restarts. After a change of the address method or
the DNS method, the tool therefore offers a restart once the printer has an address.
Changing the node name restarts the printer, because the printer saves a new node name only when it
restarts.

## Backups, restore, export

- A backup holds the network settings and device information (model, serial, addresses). It never
  holds the Wi-Fi password.
- Setup backs up when it starts. Restore backs up right before it writes.
- Backups are stored in `~/.local/state/brother-label-wifi/` (or under `$XDG_STATE_HOME`). A
  missing folder is created with mode 0700; the files get mode 0600.
- "Restore a backup…" lists the five newest backups of the model, or takes another file.
- `restore` checks a file first. Damaged files, files of a newer format and files with unknown
  keys are refused, and nothing is written.
- A file from another printer needs confirmation.
- Values the printer cannot take back are named and skipped.
- On untested models, only the settings the setup offers there are restored.
- In the menu, Export asks for a file and suggests `~/<model>-settings.json`. An existing file is
  replaced only after confirmation, or with `--force` on the command line.

## Reading the output

`show` prints the settings in sections:

```text
│ IP address          │ 192.168.1.50 (from DHCP)  │
│ DNS server 2        │ none                      │
```

"(from DHCP)" marks values the printer got automatically. "none" means the value is not set.
`status` shows the media, for example `Media: 24 mm tape` or `Media: 12 mm heat-shrink tube`,
and any errors, or "Ready".

## The Wi-Fi password

The password is never read from the printer and never shown, and neither is its length. It is not
stored in backups, exports or logs, and it does not appear in error messages. It is only sent to
the printer. A restore asks for it again when it is needed.

## Known limitations

- Only the PT-P750W has been tested.
- WPA3 is offered only if the printer reports support for it.
- WPA-Enterprise and Wireless Direct (hotspot) are not supported.
- There is no network scan, so you type the network name.
- Linux only.

## Disclaimer and license

Unofficial and not affiliated with Brother Industries. Use at your own risk. There is no warranty.

GPL-3.0-or-later, see `LICENSE`.
