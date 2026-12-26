"""Command line: run the server over stdio, print a profile digest for pinning, or start
and check a radio definition."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import ConfigError, load_config
from .contest import ContestError
from .cty import CtyError
from .licence import ProfileError, file_sha256
from .memory.definition import BUILTIN_DIR as RADIO_DIR
from .memory.definition import DefinitionError, load_definitions, parse_definition, roundtrip
from .memory.firmware import BAUD, BOOTLOADERS, FLASH_SIZE, Bootloader, FirmwareError, parse_firmware
from .memory.protocols import ProtocolError, open_radio, protocol_for
from .memory.store import chirp_file, strip_chirp_metadata
from .n1mm import N1mmListener
from .server import Station, build_server
from .wizard import Wizard
from .wsjtx import WsjtxListener


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rigwarden")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("serve", help="run the MCP server over stdio")
    run.add_argument("config", type=Path)
    setup = sub.add_parser("setup", help="answer questions to write or change the station config")
    setup.add_argument("config", type=Path, nargs="?", default=Path("station.json"))
    digest = sub.add_parser("profile-digest", help="print the SHA-256 of a licence profile")
    digest.add_argument("profile", type=Path)
    new = sub.add_parser("radio-new", help="start a radio definition from a built-in one")
    new.add_argument("--like", required=True, help="id of the built-in definition to start from")
    new.add_argument("--id", required=True)
    new.add_argument("--vendor", required=True)
    new.add_argument("--model", required=True)
    new.add_argument("output", type=Path)
    check = sub.add_parser("radio-check", help="check a radio definition, optionally against an image")
    check.add_argument("definition", type=Path)
    check.add_argument("image", type=Path, nargs="?", help="a backup or CHIRP .img of the radio")
    read = sub.add_parser("radio-read", help="read a radio's memory into a CHIRP .img file (reads only)")
    read.add_argument("radio", help="a built-in definition id, or the path of a definition file")
    read.add_argument("port", help="the programming cable's port, e.g. /dev/ttyACM0, /dev/usb/lp0, usb:0483:5780 or COM3")
    read.add_argument("output", type=Path)
    fw_check = sub.add_parser("firmware-check", help="check a packed firmware file for the UV-K5 family")
    fw_check.add_argument("file", type=Path)
    listen = sub.add_parser("firmware-listen", help="name the bootloader of a UV-K5 in update mode (sends nothing)")
    listen.add_argument("port")
    flash = sub.add_parser("firmware-flash", help="replace the firmware of a UV-K5 in update mode")
    flash.add_argument("file", type=Path)
    flash.add_argument("port")
    flash.add_argument("--backup", type=Path, required=True,
                       help="a radio-read file of this radio, taken before (its settings and calibration)")
    flash.add_argument("--way-back", type=Path, required=True,
                       help="the packed stock firmware that puts the radio back")
    args = parser.parse_args(argv)

    if args.command == "setup":
        return Wizard(args.config).run()
    if args.command == "profile-digest":
        print(file_sha256(args.profile))
        return 0
    if args.command == "radio-new":
        return radio_new(args)
    if args.command == "radio-check":
        return radio_check(args.definition, args.image)
    if args.command == "radio-read":
        return radio_read(args.radio, args.port, args.output)
    if args.command == "firmware-check":
        return firmware_check(args.file)
    if args.command == "firmware-listen":
        return firmware_listen(args.port)
    if args.command == "firmware-flash":
        return firmware_flash(args.file, args.port, args.backup, args.way_back)
    try:
        config = load_config(args.config)
        listener = WsjtxListener(config.wsjtx_host, config.wsjtx_port)
        n1mm = (N1mmListener(config.n1mm_host, config.n1mm_port, config.n1mm_senders)
                if config.n1mm_host else None)
        station = Station(config, listener, n1mm=n1mm)
    except (ConfigError, ProfileError, ContestError, CtyError) as exc:
        print(f"rigwarden: {exc}", file=sys.stderr)
        return 2
    listeners = [listener] + ([n1mm] if n1mm else [])
    for item in listeners:
        item.start()
    try:
        build_server(station).run("stdio")
    finally:
        for item in listeners:
            item.stop()
    return 0


def radio_new(args) -> int:
    builtin = load_definitions((RADIO_DIR,))
    if args.like not in builtin:
        print(f"rigwarden: no built-in definition {args.like!r}; known: {', '.join(sorted(builtin))}",
              file=sys.stderr)
        return 2
    if args.output.exists():
        print(f"rigwarden: {args.output} exists", file=sys.stderr)
        return 2
    raw = json.loads(builtin[args.like].path.read_text(encoding="utf-8"))
    raw.pop("firmware_update", None)   # what holds for this radio may ruin a relabelled one
    raw.update(id=args.id, vendor=args.vendor, model=args.model,
               notes=[f"Started from {args.like}; check every field against the radio before writing."],
               sources=[])
    raw["chirp"] = {**raw.get("chirp", {}), "vendor": args.vendor, "model": args.model}
    args.output.write_text(json.dumps(raw, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {args.output}; next: rigwarden radio-check {args.output} <backup.img>")
    return 0


def radio_check(path: Path, image_path: Path | None) -> int:
    try:
        definition = parse_definition(json.loads(path.read_text(encoding="utf-8")), path)
        protocol_for(definition.protocol, definition.image_size)
    except (OSError, json.JSONDecodeError, DefinitionError, ProtocolError) as exc:
        print(f"rigwarden: {exc}", file=sys.stderr)
        return 1
    print(f"{definition.vendor} {definition.model}: protocol {definition.protocol['name']}, "
          f"channels {definition.first}-{definition.first + definition.count - 1}, "
          f"modes {', '.join(definition.modes)}")
    if image_path is None:
        return 0
    image = strip_chirp_metadata(image_path.read_bytes())
    try:
        definition.check_image(image)
    except DefinitionError as exc:
        print(f"rigwarden: {exc}", file=sys.stderr)
        return 1
    if definition.checksums and not definition.checksums_ok(image):
        print("checksum: does not match")
    print_channels(definition, image)
    for item in definition.list_settings(image):
        shown = f"stored {item['stored']}" if "stored" in item else item["value"]
        print(f"     {item['name']:<28} {shown!r:<18} {item['label']}{' (read only)' if 'read_only' in item else ''}")
    for name in definition.lists:
        for number, entry in definition.list_entries(image, name).items():
            print(f"     {name} {number}: {entry}")
    result = roundtrip(definition, image)
    print(f"{result['channels']} channels; {len(result['problems'])} problems; "
          f"{len(result['changed_offsets'])} bytes differ when every channel, setting and list entry is rewritten as new")
    for problem in result["problems"]:
        print(f"  problem: {problem}")
    if result["changed_offsets"]:
        print("  first differing offsets: " + ", ".join(f"{o:#06x}" for o in result["changed_offsets"][:8]))
    for item in result["unreadable_settings"]:
        print(f"  not a known value: {item}")
    unknown = definition.undocumented(image)
    print(f"{sum(stop - start for start, stop in unknown)} bytes are not described by the definition")
    for start, stop in unknown:
        blank = set(image[start:stop]) <= {0x00} or set(image[start:stop]) <= {0xFF}
        print(f"  {start:#07x}-{stop - 1:#07x}{' (blank)' if blank else ''}")
    return 1 if result["problems"] else 0


def print_channels(definition, image: bytes) -> None:
    channels, problems = definition.channels(image)
    special, special_problems = definition.special_channels(image)
    for ch in channels + special:
        tx = ch.tx_hz()
        print(f"{ch.number:>4} {ch.freq_hz / 1e6:>11.5f} {ch.duplex or '=':>5} "
              f"{'-' if tx is None else f'{tx / 1e6:.5f}':>11} {ch.mode:<4} "
              f"{ch.tx_tone or '-':>6}/{ch.rx_tone or '-':<6} {ch.power:<5} {'S' if ch.skip else ' '} {ch.name}")
    for problem in problems + special_problems:
        print(f"{problem['number']:>4} cannot be read: {problem['problem']}")


READ_ATTEMPTS = 2  # a read that fails its checksum is taken once more before giving up


def radio_read(radio: str, port_name: str, output: Path, open_port=open_radio) -> int:
    try:
        if radio.endswith(".json"):
            path = Path(radio)
            definition = parse_definition(json.loads(path.read_text(encoding="utf-8")), path)
        else:
            builtin = load_definitions((RADIO_DIR,))
            if radio not in builtin:
                print(f"rigwarden: no built-in definition {radio!r}; known: {', '.join(sorted(builtin))}",
                      file=sys.stderr)
                return 2
            definition = builtin[radio]
        protocol = protocol_for(definition.protocol, definition.image_size)
        for attempt in range(1, READ_ATTEMPTS + 1):
            if not protocol.random_access:
                print("waiting for the radio: start sending on it now (on the FT-70D, press BAND in ADMS mode)",
                      flush=True)
            port = open_port(port_name, protocol.baud, protocol.timeout)
            try:
                result = protocol.download(port)
            finally:
                port.close()
            definition.check_image(result.image)
            if not definition.checksums or definition.checksums_ok(result.image):
                break
            if attempt == READ_ATTEMPTS:
                print(f"rigwarden: the image fails its checksum on {READ_ATTEMPTS} reads; nothing was saved",
                      file=sys.stderr)
                return 1
            print("rigwarden: the image fails its checksum (a transfer error); reading it again",
                  file=sys.stderr, flush=True)
    except (OSError, json.JSONDecodeError, DefinitionError, ProtocolError) as exc:
        print(f"rigwarden: {exc}", file=sys.stderr)
        return 1
    output.write_bytes(chirp_file(result.image, definition.chirp, result.info))
    print_channels(definition, result.image)
    print(f"wrote {output} ({len(result.image)} bytes){'; ' + json.dumps(result.info) if result.info else ''}")
    return 0


LISTEN_S = 60


def firmware_check(path: Path) -> int:
    try:
        firmware = parse_firmware(path.read_bytes())
    except (OSError, FirmwareError) as exc:
        print(f"rigwarden: {exc}", file=sys.stderr)
        return 1
    print(f"{path.name}: version {firmware.version}, {len(firmware.data)} of {FLASH_SIZE} bytes, "
          f"SHA-256 {firmware.sha256}")
    return 0


def firmware_listen(port_name: str, open_port=open_radio) -> int:
    try:
        port = open_port(port_name, BAUD, 0.1)
        try:
            print(f"bootloader {Bootloader(port).connect(LISTEN_S)}")
        finally:
            port.close()
    except (OSError, ProtocolError) as exc:
        print(f"rigwarden: {exc}", file=sys.stderr)
        return 1
    return 0


def firmware_flash(path: Path, port_name: str, backup: Path, way_back: Path, open_port=open_radio,
                   ask=input) -> int:
    """Everything that can be checked is checked before the first byte is sent."""
    sent = False
    try:
        firmware, stock = parse_firmware(path.read_bytes()), parse_firmware(way_back.read_bytes())
        definition = load_definitions((RADIO_DIR,))["quansheng-uv-k5"]
        memory = strip_chirp_metadata(backup.read_bytes())
        definition.check_image(memory)
        if len(set(memory)) < 3:
            raise FirmwareError(f"{backup} is blank; read the radio again")
        port = open_port(port_name, BAUD, 0.1)
        try:
            print("waiting for the radio: turn it off, hold PTT and turn it on", flush=True)
            radio = Bootloader(port)
            version = radio.connect(LISTEN_S)
            if version not in BOOTLOADERS:
                raise ProtocolError(f"bootloader {version} is not known here ({', '.join(BOOTLOADERS)} is); "
                                    "nothing was written")
            print(f"bootloader {version}\nThe firmware in the radio is erased and replaced by "
                  f"{firmware.version} ({len(firmware.data)} bytes, {path.name}).\n"
                  f"The way back is {stock.version} ({way_back.name}).")
            if ask(f"Type {firmware.code} to write, anything else to stop: ").strip().upper() != firmware.code:
                print("stopped; nothing was written")
                return 1
            sent = True
            blocks = radio.flash(firmware, lambda done, count: done % 40 and done != count
                                 or print(f"{done} of {count} blocks", flush=True))
        finally:
            port.close()
    except (OSError, FirmwareError, DefinitionError, ProtocolError) as exc:
        print(f"rigwarden: {exc}", file=sys.stderr)
        if sent and "nothing was written" not in str(exc):
            print("The radio may be without firmware now. Its bootloader is not touched: turn it off, hold PTT, "
                  "turn it on and run this command again.", file=sys.stderr)
        return 1
    print(f"{blocks} blocks written and acknowledged; the radio starts {firmware.version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
