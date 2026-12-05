# Instabox Parcel Tracker

<!-- ha-marketplace:exclude-start -->
[![Release](https://img.shields.io/github/v/release/ha-parcel-integrations/ha-instabox.svg)](https://github.com/ha-parcel-integrations/ha-instabox/releases)
[![Downloads](https://img.shields.io/github/downloads/ha-parcel-integrations/ha-instabox/total.svg)](https://github.com/ha-parcel-integrations/ha-instabox/releases)
[![Marketplace](https://img.shields.io/badge/Marketplace-Custom-41BDF5.svg)](https://hacs.xyz)
[![License](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
<!-- ha-marketplace:exclude-end -->

> 📦 Part of [**ha-parcel-integrations**](https://ha-parcel-integrations.github.io/), a family of package-tracking integrations for Home Assistant that all publish the same parcel format, statuses and events, so they plug into cross-carrier automations and the optional [Parcel Aggregator](https://github.com/ha-parcel-integrations/ha-parcel-aggregator). Browse the other carriers on the website.
>
> 💬 Questions or feedback? Join the discussion on the [Home Assistant community](https://community.home-assistant.io/t/packages-postnl-dhl-nl-dpd-and-gls-parcel-integration/112433/).

A custom Home Assistant integration that tracks your [Instabox](https://instabox.com) parcels. Two ways in, and you can use both:

- **Instabox account**: sign in with the e-mail address or phone number you use in the Instabox app and a one-time code. Your parcels show up by themselves, both the ones you receive and the ones you send.
- **Tracking codes**: no account. Paste the tracking link from Instabox's SMS or e-mail, or the code at its end.

> [!WARNING]
> **Beta (1.0.0b1), not yet confirmed on a real Instabox parcel.** The integration is built on the tracking service Instabox shares with its sister brands, where it works. Signing in to an Instabox account works, but no account with parcels in it and no Instabox tracking code has been tried with it yet. Wherever it meets something it has not seen, it writes a WARNING to the Home Assistant log with a link to report it. If you have Instabox parcels, please try it and tell us what you see in the [help wanted issues](https://github.com/ha-parcel-integrations/ha-instabox/issues?q=is%3Aissue+is%3Aopen+label%3A%22help+wanted%22).

## Contents

- [Features](#features)
- [Requirements](#requirements)
- [Installation](#installation)
- [Configuration](#configuration)
- [Options](#options)
- [Removal](#removal)
- [Sensors](#sensors)
- [Parcel status reference](#parcel-status-reference)
- [Events](#events)
- [Services](#services)
- [Examples](#examples)
- [Debugging](#debugging)
- [Troubleshooting](#troubleshooting)
- [Related integrations](#related-integrations)
- [Disclaimer](#disclaimer)
- [Contributing](#contributing)
- [License](#license)

## Features

- **Account**: your Instabox parcels are found automatically, incoming and outgoing; one entry per account, several accounts possible
- **Tracking codes**: track any parcel by its tracking link or code, without an account
- Per-parcel sensor with the canonical status (`registered` / `in_transit` / `at_pickup_point` / `delivered` / …), Instabox's own status code, the locker and a tracking link
- Summary sensors: incoming parcels, en route to a pickup point, awaiting pickup, next delivery, delivered parcels, outgoing parcels and outgoing delivered parcels
- Read-only **Deliveries** calendar with the expected delivery moments
- `instabox.track_parcel` / `instabox.untrack_parcel` services for the tracking codes, so a dashboard button can add a parcel
- A `contents` field on every parcel, set in your own words with the `instabox.update_contents` service; a change shows at once, without contacting Instabox
- Events + device triggers for no-code automations (parcel registered, status changed, delivered, delivery time changed, and the outgoing pair)
- Manual refresh button and a diagnostic last-update sensor

## Requirements

- Home Assistant 2025.12 or newer
- For the account: the e-mail address or phone number of your Instabox account, and access to it to receive the one-time code
- For tracking codes: the tracking link from Instabox's SMS or e-mail. The **Parcel ID** shown in the Instabox app is a different number and does not work

<!-- ha-marketplace:exclude-start -->
## Installation

### Marketplace (recommended)

Click the button below to open this repository in the Marketplace, then install **Instabox**:

[![Open your Home Assistant instance and open a repository inside the Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=ha-parcel-integrations&repository=ha-instabox&category=integration)

Or add it by hand: in the Marketplace, choose the three-dot menu → **Custom repositories**, add `https://github.com/ha-parcel-integrations/ha-instabox` as an **Integration** and install **Instabox**.

Restart Home Assistant if it asks you to.

### Manual

Copy `custom_components/instabox` into your `config/custom_components/` folder and restart Home Assistant.
<!-- ha-marketplace:exclude-end -->

## Configuration

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=instabox)

Add the integration via **Settings → Devices & Services → Add Integration → Instabox** and pick one:

- **Instabox account**: enter your e-mail address or phone number and your country. Instabox sends you a code; enter it in the next step. A phone number without a country code gets the code of the country you picked. A phone number only works for an existing Instabox account; to create one, sign in with your e-mail address. Home Assistant stays signed in; if Instabox ever ends the session, Home Assistant asks you to sign in again with a new code.
- **Tracking codes**: the entry is created straight away. Add parcels via its **Configure** dialog, the [`instabox.track_parcel`](#services) service or a [dashboard button](examples/dashboards/add_parcel_card.yaml). There is one tracking-codes entry per Home Assistant.

## Options

Open **Configure** on the entry:

| Entry | Option | Default | Description |
|---|---|---|---|
| Tracking codes | Parcels | — | The tracked links or codes. Changes apply immediately, no restart. |
| Both | Delivered parcels: filter by / amount | last 7 days | How long delivered parcels stay visible on the delivered sensors. |

There is no status-history option: Instabox does not report a history of a locker parcel's events.
Polling isn't one of these settings either: the integration polls on a dynamic,
status-driven schedule with nothing to configure.

## Dynamic polling

Polling isn't a setting here — the integration adjusts its own cadence to
what your tracked parcels are actually doing:

- **Quiet hours** — no polling between 00:00–06:00 local time, aside from one
  catch-up check at each end of that window (around midnight and around 6
  AM), so an overnight update is never missed.
- **Hot (every 15 minutes)** — while any tracked parcel is out for delivery
  today, starting an hour before its delivery window opens (or immediately if
  no window is known yet).
- **Normal (every 45 minutes)** — for anything else still on its way.
- **Fully paused (tracking codes only)** — once every tracked parcel has been
  delivered, or nothing is tracked at all, polling stops until you add a
  parcel back (adding one always triggers an immediate check). An account
  keeps the normal cadence even when it is empty, because that is how a new
  parcel on it is found.
- A small, fixed per-hub offset is added on top, so not every Instabox
  hub out there polls at exactly the same second.

Instabox reports an expected time only for a locker parcel on its way to the
locker, as one moment; a parcel out for delivery without one polls on the hot
cadence straight away.

## Removal

Standard HA removal applies: **Settings → Devices & Services → Instabox → ⋮ → Delete**. Removing an account entry does not sign you out of the Instabox app.

## Sensors

Each entry is its own device: **Instabox (tracking codes)**, or **Instabox (…)** with your masked e-mail address or phone number for an account. Entity ids follow the device name, for example:

| Entity | Description |
|---|---|
| `sensor.instabox_tracking_codes_incoming_parcels` | Number of active incoming parcels, full list under the `parcels` attribute |
| `sensor.instabox_tracking_codes_parcel_<code>` | One per active parcel; state is the canonical status, attributes carry the full normalised parcel |
| `sensor.instabox_tracking_codes_next_delivery` | Earliest expected delivery moment across the active parcels |
| `sensor.instabox_tracking_codes_en_route_to_pickup_point` | Incoming parcels on their way to an Instabox locker |
| `sensor.instabox_tracking_codes_awaiting_pickup` | Incoming parcels waiting in a locker |
| `sensor.instabox_tracking_codes_delivered_parcels` | Recently collected parcels (see the retention option) |
| `sensor.instabox_tracking_codes_outgoing_parcels` | Parcels you are sending |
| `sensor.instabox_tracking_codes_outgoing_delivered_parcels` | Parcels you sent that arrived |
| `calendar.instabox_tracking_codes_deliveries` | Read-only calendar of expected deliveries, no extra API calls |
| `sensor.instabox_tracking_codes_last_successful_update` | Diagnostic: when Instabox was last polled successfully |

A delivered parcel moves from its per-parcel sensor to the delivered sensor automatically. A parcel that is in the locker is `at_pickup_point`, not `delivered`: it becomes `delivered` when you collect it.

## Parcel status reference

The `status` field is the carrier-agnostic enum shared by the whole integration family:

| Status | Meaning |
|---|---|
| `registered` | Announced to Instabox, not handed over yet |
| `in_transit` | On its way, including the stop at an Instabox terminal |
| `out_for_delivery` | With the courier today (home delivery) |
| `at_pickup_point` | In the Instabox locker, waiting for you |
| `delivered` | Collected from the locker, or handed over at the door |
| `returning` | Going back to the sender |
| `problem` | Not collected in time, a failed delivery attempt, or held back by the shop |
| `unknown` | Not registered yet, a status we have not mapped yet, or an account parcel whose status could not be read |

Instabox's own status code is always available as `raw_status`.

## Events

The integration fires these on the event bus (also available as device triggers on the Instabox device):

| Event | When |
|---|---|
| `instabox_parcel_registered` | A new parcel appears in the active list |
| `instabox_parcel_status_changed` | A parcel's canonical status changes (`old_status` / `new_status` in the payload), except the final hop to delivered |
| `instabox_parcel_delivered` | A parcel is delivered |
| `instabox_outgoing_parcel_status_changed` | A parcel you send changes status |
| `instabox_outgoing_parcel_delivered` | A parcel you sent arrived |

Every payload is the full normalised parcel plus the hub's `device_id`. Events are suppressed on the first refresh after start-up.

## Services

| Service | Fields | Description |
|---|---|---|
| `instabox.track_parcel` | `tracking_code`, `contents` (optional) | Start tracking a parcel on the tracking-codes entry, optionally noting what is in it. Takes the tracking link or the code |
| `instabox.untrack_parcel` | `tracking_code` | Stop tracking a parcel on the tracking-codes entry |
| `instabox.update_contents` | `tracking_code`, `contents` | Set what is in a parcel, tracked or not; an empty `contents` clears it. With several entries it goes to every entry that lists the code; name one with the optional `config_entry_id` (needed for a code no entry lists yet) |

## Examples

Ready-to-paste automations and dashboard snippets live in [`examples/`](examples/), including tracking a new parcel straight from a dashboard.

### Community Lovelace cards

Third-party cards that work with this integration's sensors:

- [jonisnet/ha-parcel-card](https://github.com/jonisnet/ha-parcel-card)
- [klaptafel/ha-package-tracker-card](https://github.com/klaptafel/ha-package-tracker-card)

## Debugging

```yaml
logger:
  logs:
    custom_components.instabox: debug
```

## Troubleshooting

- **A tracked parcel shows `unknown`**: Instabox does not know the code yet, or it is not a tracking code. Use the link from Instabox's SMS or e-mail; the Parcel ID from the app is refused.
- **An account parcel shows `unknown`**: its status could not be read. The log has a WARNING about it; please report it in the help wanted issues.
- **A WARNING asks you to report something**: please [open an issue](https://github.com/ha-parcel-integrations/ha-instabox/issues/new?template=unrecognised_status.yml) with the logged lines. They contain field names and types, never your personal data.
- **Home Assistant asks you to sign in again**: Instabox ended the session. Open the repair and enter the new code Instabox sends you.

## Related integrations

This integration is part of [**ha-parcel-integrations**](https://ha-parcel-integrations.github.io/) — a family of
parcel-carrier integrations that all publish the same canonical parcel format,
statuses and events.

- [**Parcel Aggregator**](https://github.com/ha-parcel-integrations/ha-parcel-aggregator) rolls every installed carrier
  up into one set of sensors.
- Browse [the organisation](https://ha-parcel-integrations.github.io/) for the current list of supported carriers.

## Disclaimer

This is an independent, community-built project. It is not affiliated with, endorsed by, sponsored by, or supported by Instabox, Home Assistant, or any other third party referenced in this project. Please don't contact Instabox for support with this integration.

All third-party trademarks, trade names, product names, logos, and other brand assets are the property of their respective owners. References to them are solely to identify the relevant carrier or service and do not imply affiliation, sponsorship, or endorsement. Nothing in this project grants or implies any licence or right to use third-party brand assets.

This integration may rely on public, unofficial, or undocumented carrier interfaces, accessed with your own account or API key where required. These may change or be withdrawn without notice and may be subject to Instabox's terms. Data is sent only to Instabox's own services or those of its group; this project operates no servers of its own. You are responsible for ensuring that your use complies with applicable law and those terms. Use is at your own risk; see the [licence](LICENSE) for warranty limitations.

This integration uses the same tracking service as Instabox's own tracking page and the Instabox app. It only reads; it never changes a delivery.

## Contributing

Pull requests and issues are welcome. Please open an issue before
submitting a large change.

## License

[MIT](LICENSE)
