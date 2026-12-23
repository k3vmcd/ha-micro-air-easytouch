# Instructions for AI tools and contributors

A Home Assistant custom integration for the Micro-Air EasyTouch RV thermostat over Bluetooth Low Energy. The maintainer isn't the manufacturer and owns one single-zone unit with an air conditioner, so a change to anything else can't be tried here. Say in the pull request what was only simulated.

## Never break

- An entity's `unique_id`, or the device identifiers. Dashboards, history, and automations depend on them. Single-zone units keep the IDs from before 0.3.0.
- Existing states and action names, without calling it a breaking change in the pull request.
- The minimum Home Assistant version in `hacs.json`. The tests run on it and on the newest release.

## The protocol

- Commands are JSON, written to one characteristic. The reply is read from another.
- The thermostat accepts one Bluetooth connection at a time. Every exchange holds the lock in `parser.py`. Reading a status leaves the connection open, so call `disconnect` on a parser that you stop using.
- `power` is system-wide. Sending `power: 0` stops every zone. To turn one zone off, send that zone's `mode: 0`.
- `Z_sts` in the status holds 16 values for each zone. Value 10 is the mode that is set, 12 is the room temperature, and 15 holds flags for what is running now.
- `PRM[1]` holds system-wide flags: 8 is power, 16 is schedule, and 64 is away.
- Modes: 0 off, 1 fan, 2 cool, 3 heat, 4 furnace, 5 heat pump, 6 dry, 7 heat strip, 8 auto, 9 auto with heat strip, 10 auto with heat pump, 11 auto with furnace, 12 electric, 13 gas.
- The thermostat doesn't report a wrong password. It just doesn't answer.
- Firmware can add fields. Unknown modes and missing values must not raise an error or show as Off.

These come from observing the thermostat and its app. The simulated thermostat in `tests/conftest.py` repeats the same understanding, so passing tests don't prove what a real unit does.

## Conventions

- Follow the [Home Assistant developer documentation](https://developers.home-assistant.io/) and its integration quality scale. Check them, and home-assistant/brands, before saying that something is required or missing.
- User-facing text goes in `translations/en.json`. Custom integrations don't use `strings.json`.
- An action that fails raises `HomeAssistantError`, or `ServiceValidationError` for wrong input. Don't only log it.
- `diagnostics.py` lists the status fields that are safe to share. Add a field only when it can't identify a person or place.
- Never put emails, passwords, serial numbers, or Bluetooth addresses in code, tests, or logs, and never copy code or keys from the manufacturer's app.
- Fix one thing in each pull request, with a test that fails without the fix.

## Checks and releases

- `scripts/test` runs the tests on the newest Home Assistant, and `scripts/test oldest` on the minimum version.
- `uvx ruff check .` must pass. Don't reformat code that you aren't changing.
- hassfest and the HACS action must pass with nothing ignored. The Marketplace catalog requires both.
- Leave the version in `manifest.json` at 0.0.0. The "Prepare a release" workflow sets it.
