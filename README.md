<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="custom_components/letzfuel_ha/brand/dark_logo.png">
  <img src="custom_components/letzfuel_ha/brand/logo.png" alt="LëtzFuel HA: Luxembourg Fuel Monitor" width="640">
</picture>

**Luxembourg's regulated maximum fuel prices, trends and refuelling insights for Home Assistant.**

[![Release](https://img.shields.io/github/v/release/dabo53ck/letzfuel-ha-luxembourg-fuel-monitor?label=release)](https://github.com/dabo53ck/letzfuel-ha-luxembourg-fuel-monitor/releases)
[![Marketplace (HACS)](https://img.shields.io/badge/Marketplace%20%28HACS%29-Catalog-41BDF5.svg)](https://www.home-assistant.io/integrations/marketplace/)
[![Validate](https://github.com/dabo53ck/letzfuel-ha-luxembourg-fuel-monitor/actions/workflows/validate.yml/badge.svg)](https://github.com/dabo53ck/letzfuel-ha-luxembourg-fuel-monitor/actions/workflows/validate.yml)
[![Tests](https://github.com/dabo53ck/letzfuel-ha-luxembourg-fuel-monitor/actions/workflows/tests.yml/badge.svg)](https://github.com/dabo53ck/letzfuel-ha-luxembourg-fuel-monitor/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

</div>

Luxembourg sets a **single national maximum price** for each road fuel by ministerial
regulation. When the price changes, the new figure is published the evening before it
takes effect (typically around **18:00**). This integration turns that feed into
answers:

- What is the current diesel / SP95 / SP98 price?
- Did the price change today, and by how much?
- Is the price going up or down?
- **A new price was published for tomorrow: should I refuel tonight or wait?**
- What would a full tank cost me right now? What about just topping up?
- How much did the latest price change add to the cost of a full tank?

> [!NOTE]
> **Not affiliated** with the GPL, petrol.lu, any other data source or the
> Luxembourg government. Always verify the price at the pump.
>
> This integration was written with [Claude](https://claude.ai) (AI-assisted)
> and is reviewed and tested by the maintainer on a live Home Assistant instance.
> See [AI-DECLARATION.md](AI-DECLARATION.md) for details.

---

## Features

| Area | What you get |
| --- | --- |
| **Current prices** | `sensor.*_price` for each tracked fuel (€/L, incl. or excl. VAT), with rich attributes |
| **Daily change** | `sensor.*_change`: signed €/L move at the last price change, with percentage and dates |
| **Trend** | `sensor.*_trend`: `rising` / `falling` / `stable` over a rolling window (see Options) |
| **Next-day awareness** | `binary_sensor.*_price_change_pending`, `sensor.*_price_tomorrow`, `sensor.*_refuel_recommendation` |
| **Events** | `letzfuel_ha_price_change_announced`, `letzfuel_ha_price_change_corrected` and `letzfuel_ha_price_changed` for automations |
| **Notifications** | built in: one recipient per person or device, a priority per type, a morning reminder after a price drop, 6 languages, presence gate; a separate [LëtzFuel HA Blueprint](https://github.com/dabo53ck/letzfuel-ha-blueprint) for refuel reminders and your own actions and texts |
| **Vehicle analytics** | full-tank / refill / cost-change sensors (when a tank size is set); fuel level from a live `number` slider or read from another entity |
| **Actions** | `calculate_fill_cost`, `calculate_trip_cost` (with a response), `send_notification` |
| **History** | On setup, past prices are imported into Home Assistant long-term statistics |
| **Robustness** | While petrol.lu is down or shows old prices, takes the current prices from guichet.lu, or keeps the last known prices, also across a restart; diagnostics; repair issues when the source is down or behind for 12 hours, stale or unparseable, the announcement feed is unusable, or notifications would arrive twice |
| **i18n** | English, French, German, Luxembourgish, Portuguese, Italian |

---

## Requirements

- Home Assistant **2026.7** or newer
- Internet access to petrol.lu and guichet.lu (asked while petrol.lu is down or
  shows old prices, and to check that petrol.lu is up to date)

Only one instance can be added.

## Installation

### Marketplace (HACS), recommended

[![Open in the Marketplace (HACS)](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=dabo53ck&repository=letzfuel-ha-luxembourg-fuel-monitor&category=integration)

1. Open the link above, or go to **Settings → Marketplace** and search for **LëtzFuel HA**.
2. Select **Install**. If Home Assistant asks for a restart, restart it, then
   continue with [Setup](#setup).

On Home Assistant before 2026.11, the link opens the older Marketplace (HACS)
from the sidebar: select **Download**, then restart Home Assistant.

### Manual

Copy `custom_components/letzfuel_ha` into your Home Assistant `config/custom_components`
directory and restart.

---

## Setup

[![Open your Home Assistant instance and start setting up LëtzFuel HA.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=letzfuel_ha)

1. **Settings → Devices & services → Add integration → LëtzFuel HA**, or click
   the button above.
2. **Fuels**: choose which fuels to track (Diesel, SP95/E10, SP98) and which
   one is your *primary* fuel (used by the recommendation and vehicle sensors).
   The primary fuel must be one of the tracked fuels.
3. **Vehicle (optional)**: set your tank size to unlock the cost sensors, then
   choose where the current fuel level comes from:
   - **Manual**: a starting level here, then adjust it live from the
     `number.*_current_fuel_level` slider (put it on a dashboard). The level
     survives restarts, so you only nudge it after driving or refuelling.
   - **From another entity**: pick an entity whose state is the tank fill level
     as a percentage (0-100). The slider is not created in this mode.
     See [Reading the fuel level from another entity](#reading-the-fuel-level-from-another-entity).
4. Optional: add recipients for the notifications (see [Notifications](#notifications)).

---

## Configuration

All configuration is through the UI.

> [!NOTE]
> Prices refresh every 6 hours, plus the evening check and a refresh just after
> midnight.

**Options** (⚙️ on the integration card) let you change everything below without
re-adding the integration. Tank size and fuel level source are on the **Vehicle**
page, everything else on **General**:

| Setting | Default | Notes |
| --- | --- | --- |
| Evening check time | 18:00 | Extra refresh to catch the publication; while nothing has been announced yet it retries every **3-6 min** (random) for up to an hour, then every **20-30 min** (random) until midnight |
| Fetch tomorrow's announced price | on | Also ask the announcement feed (or its backup) for the next-day price, so it shows up in the evening. Implausible values are ignored. Turn off to rely on petrol.lu alone. |
| Minimum difference for the refuel recommendation | 0 €/L | Smaller differences between today's and tomorrow's price count as `no_change`, in both directions; a smaller drop does not show as `price_dropped`. 0 = any change |
| Trend window | 14 days | Sample window for the trend sensors, 3 to 90 days |
| Price display | Incl. VAT | Show prices with or without VAT; also used for the imported price history |
| Tracked fuels / primary fuel | all / Diesel | The primary fuel must be one of the tracked fuels |
| Tank size | - | Enables the vehicle sensors |
| Fuel level source | Manual | *Manual* = the `number.*_current_fuel_level` slider; *From another entity* = read it live from the entity below |
| Fuel level entity | - | The entity whose state is the fill level in **percent (0-100)**. Only used when the source is *From another entity* |
| Import price history | on | Backfill long-term statistics |
| History import depth | 12 months | How far back to import |

---

## Data sources

Prices come from the official maximum-price table published by
[petrol.lu](https://www.petrol.lu/en/official-prices/) (Groupement Pétrolier
Luxembourgeois, GPL): today's price,
the full history and the statistics backfill.

petrol.lu usually adds the next day's price only late in the evening. To tell
you about a change in time, the integration also checks a public announcement
feed for **tomorrow's price** (nothing else is taken from it). The feed is only
trusted while it agrees with petrol.lu on today's price; if it is unusable, or
still has nothing for tomorrow from 18:15, a backup feed is asked too (always
after the feed has answered). Implausible values are ignored, and petrol.lu
always has the final say: if its official price turns out different from what
was announced, a correction follows. You can turn this off in the options.

While petrol.lu can't be reached or read, the current maximum prices come from
[guichet.lu](https://guichet.public.lu/fr/citoyens/outils/prix-prod-petrol.html),
the government portal, which publishes the same prices, usually around noon
the day before they apply. It only shows the current set; the earlier prices
are the ones petrol.lu showed before it went down. Like petrol.lu, guichet.lu
has the final say over an announced price. When guichet.lu already shows
tomorrow's prices, today's are worked out from its "Différence" column. If one
of them differs from the last price known, it counts from today, as guichet.lu
doesn't say when it began.

To check that petrol.lu is up to date, guichet.lu is also asked at startup,
just after midnight and when petrol.lu answers again after an outage, unless
petrol.lu already has a price for that day. petrol.lu is behind if guichet.lu,
or the prices the integration already knows, show a newer price. Its prices
then stay for the days it has, and the newer ones come from guichet.lu until
petrol.lu catches up.

---

## Notifications

LëtzFuel HA sends the notifications itself: next-day price announcements (with
corrections), "new price in effect", the refuel recommendation with an optional
morning reminder after a price drop, a live countdown to midnight and a price
threshold. Every type except the live countdown has its own priority
(including *critical* to bypass Do Not Disturb); all but the evening
announcement start switched off. Six languages, and an optional presence gate.

**Set it up:** Settings → Devices & services → LëtzFuel HA → **Add
recipient**. Give the recipient a name and pick a Home Assistant person: the
notifications then go to that person's phones and tablets with the Home
Assistant Companion app. Add other devices, for example a shared tablet, or pick
devices only, without a person; a person or at least one device is required.
Check the language (Home Assistant's own is preselected) and open the sections
of the types you want. Add one recipient per person or device if they want
different notifications; each can be edited or deleted on its own. See the
[screenshot](#add-a-recipient).

| Type | When |
| --- | --- |
| Evening: price announced for tomorrow | a new price is published (around 18:00); a correction replaces it if the official price turns out different |
| New price in effect | the day a new price applies, just after midnight |
| Refuel recommendation | the recommendation changes to a state you picked; optionally a reminder on the morning after the price dropped |
| Live countdown to midnight | a live countdown (iOS Live Activity, Android Live Update) while the recommendation is "Refuel today" |
| Price threshold | a price drops below your target (once, until it goes above again) |

- **Saving:** with a tank size set, "Refuel today" adds what a full tank saves
  (*A full tank saves about 3.15 €*), and "Wait" what it saves tomorrow.
- **Morning reminder:** switch on *Morning reminder after a price drop* in the
  recommendation section and pick a time (default 07:30). On a day the price
  dropped you get one reminder at that time with today's price, the drop and
  what a full tank saves compared with the old price, as long as tomorrow's
  price is not known yet. A "Wait" notification then says when the reminder
  comes. After a restart past that time it still comes that day.
- **Drops in a row:** from three price drops in a row, "Wait" and the
  reminder also say how many.
- **Tapping** a notification opens the fuel's price (tomorrow's price for an
  announcement) or the refuel recommendation, or the dashboard you entered.
- **Only when home / away:** switch it on to send only while a person (or
  group) is home, or away. Without an entity of its own it uses the recipient's
  person; with neither, it has no effect. Critical notifications ignore it
  unless you turn that off.
- **Cleaning up:** once the new price applies, the announcement, the refuel
  recommendation and the live countdown about the old price are removed;
  "New price in effect" stays.

<img src="docs/images/live-activity.jpg" alt="iOS Lock Screen: a Live Activity counting down to midnight above the critical refuel recommendation with the full-tank saving and the price announced for tomorrow" width="320">

For refuel reminders or your own actions (Telegram, scripts, lights), import the
[LëtzFuel HA Blueprint](https://github.com/dabo53ck/letzfuel-ha-blueprint). It
doesn't send the standard notifications, so nothing arrives twice.

<details>
<summary>Roll your own instead</summary>

Every entity_id is stable and language-independent (e.g.
`sensor.letzfuel_ha_diesel_price`, `sensor.letzfuel_ha_refuel_recommendation`),
so a hand-written automation is straightforward:

```yaml
automation:
  - alias: "Fuel: refuel tonight?"
    triggers:
      - trigger: event
        event_type: letzfuel_ha_price_change_announced
    conditions:
      - condition: template
        value_template: >
          {{ trigger.event.data.changes
             | selectattr('fuel', 'eq', 'diesel')
             | selectattr('direction', 'eq', 'up') | list | count > 0 }}
    actions:
      - action: notify.mobile_app_my_phone
        data:
          title: "Diesel goes up tomorrow"
          message: >
            {% set c = trigger.event.data.changes
               | selectattr('fuel','eq','diesel') | first %}
            +{{ '%.3f' | format(c.delta) }} €/L from {{ c.effective_date }}.
            Refuel today.
```

</details>

---

## Entity reference

Entity IDs are prefixed with `letzfuel_ha_`, e.g. `sensor.letzfuel_ha_diesel_price`.
Sensors marked *disabled by default* can be enabled from the entity settings.
`*_trend` and `*_price_tomorrow` are enabled by default **only for the primary
fuel**; the other tracked fuels' copies start disabled.

> [!NOTE]
> Entity names are translated, but entity IDs are always English, whatever
> language Home Assistant runs in, e.g. the diesel price sensor is
> `sensor.letzfuel_ha_diesel_price` everywhere. Entities that already exist keep
> the ID they were created with.

### Per fuel (`diesel`, `sp95_e10`, `sp98`)

These are the entity ID slugs; the services take `diesel` / `sp95` / `sp98`.

| Entity | State | Key attributes |
| --- | --- | --- |
| `sensor.*_<fuel>_price` | current max price, €/L | `currency`, `fuel_type`, `effective_date`, `price_incl_vat`, `price_excl_vat`, `vat_rate`, `previous_price`, `previous_effective_date`, `price_since`, `next_price`, `next_effective_date`, `source`, `source_url` |
| `sensor.*_<fuel>_change` | signed €/L move at last change | `current_price`, `previous_price`, `percentage_change`, `change_date`, `days_at_current_price` |
| `sensor.*_<fuel>_trend` *(primary fuel on by default)* | `rising` / `falling` / `stable` | `trend_strength` (€/L per week), `trend_window_days`, `samples_used`, `window_start`, `window_end` |
| `sensor.*_<fuel>_price_tomorrow` *(primary fuel on by default)* | announced next-day price or *unknown* | `effective_date`, `change_vs_today`, `direction` (`up` / `down` / `unchanged`) |

### Global

| Entity | State | Key attributes |
| --- | --- | --- |
| `binary_sensor.*_price_change_pending` | `on` when a differing next-day price is published | `affected_fuels`, `deltas`, `effective_date` |
| `sensor.*_refuel_recommendation` | `refuel_today` / `wait` / `no_change` / `price_dropped` / `awaiting_price` | `primary_fuel`, `today_price`, `tomorrow_price`, `delta`, `potential_saving_full_tank`, `previous_price`, `price_drop`, `drops_in_a_row` |
| `sensor.*_last_price_update` | timestamp the current price took effect | `last_fetch_success`, `data_from_cache`, `fallback_source`, `fetched_at`, `source`, `source_url` |
| `sensor.*_days_since_last_change` *(disabled by default)* | integer days | - |

`price_dropped` replaces `awaiting_price` on a day the price dropped (by at
least the minimum difference), from just after midnight until tomorrow's price
is known. `previous_price` is the price before today's, `price_drop` how much
cheaper today's price is (only on the day it dropped), `drops_in_a_row` how
many price changes in a row, up to today, were drops.

If petrol.lu can't be reached or read, the current prices come from
guichet.lu (see [Data sources](#data-sources)) and `fallback_source` is
`guichet.lu`. If guichet.lu fails as well, the integration keeps showing the
last known prices, also after a restart: `last_fetch_success` is then `false`,
`data_from_cache` is `true` and `fetched_at` says when those prices were
fetched. Both try again on the usual schedule. The same happens while
petrol.lu answers but shows old prices (see [Data sources](#data-sources)); the
past prices are then not imported into the statistics at startup. After 12
hours a repair issue appears; it goes away once petrol.lu answers again and is
up to date. A fresh install only waits if neither petrol.lu nor guichet.lu
answers.

`potential_saving_full_tank` is the difference between today's and tomorrow's
announced price, as an absolute value, times the tank size; empty without a
tank size or an announcement.

### Vehicle (created when a tank size is configured)

| Entity | State | Key attributes |
| --- | --- | --- |
| `number.*_current_fuel_level` | current fuel level, %: a slider you set from a dashboard *(only in **Manual** fuel-level mode)* | - |
| `sensor.*_full_tank_cost` | `tank_size × price`, € | `tank_size`, `fuel_type`, `price_per_liter` |
| `sensor.*_refill_cost` | cost to fill from the current level, € | `current_level_pct`, `tank_size`, `liters_needed`, `price_per_liter`, `level_source`, `level_entity_id` |
| `sensor.*_full_tank_cost_change` | change in full-tank cost from the last price move, € | `old_full_tank_cost`, `new_full_tank_cost`, `difference`, `per_litre_change`, `change_date` |

### Reading the fuel level from another entity

Set **Fuel level source** to *From another entity* (in Step 2 or in Options) and
pick an entity whose **state is the fill level in percent, 0-100**. The refill
sensor then tracks it live, and the `number.*_current_fuel_level` slider is not
created. Anything unusable (the entity missing, `unknown`/`unavailable`, a
non-number, or a value outside 0-100) leaves `sensor.*_refill_cost` at
*unknown* until a good value arrives.

Typical sources (`sensor`, `number` and `input_number` entities are offered):

- **A connected-car integration's tank sensor**: most of them expose the
  fill level as a percentage (e.g. `sensor.<car>_fuel_level`).
- **An `input_number` helper** you keep up to date yourself or from an
  automation (Settings → Devices & services → Helpers → *Number*).
- **A template sensor** converting an absolute-litres reading to a percentage:

  ```yaml
  template:
    - sensor:
        - name: Tank level percent
          unit_of_measurement: "%"
          state: "{{ (states('sensor.car_fuel_litres') | float(0) / 55 * 100) | round(0) }}"
  ```

  (replace `55` with your tank size in litres).

> If that entity is later renamed or removed, the stored reference is **not**
> updated automatically; re-pick it in Options.

---

## Actions

### `letzfuel_ha.calculate_fill_cost`

| Field | Required | Description |
| --- | --- | --- |
| `liters` | yes | Litres to add |
| `fuel_type` | no | `diesel` / `sp95` / `sp98` (default: primary fuel) |
| `use_tomorrow_price` | no | Use the announced next-day price if available |

Returns `{ cost, liters, price_per_liter, fuel_type, effective_date, currency }`.

### `letzfuel_ha.calculate_trip_cost`

| Field | Required | Description |
| --- | --- | --- |
| `distance_km` | yes | Trip distance |
| `consumption_l_100km` | yes | Average consumption |
| `fuel_type` | no | default: primary fuel |

Returns `{ liters_needed, cost, price_per_liter, fuel_type, currency }`.

### `letzfuel_ha.send_notification`

Sends one notification type now, with the current prices, for example to try
out a recipient or from your own automation. Each recipient's
language, fuels, priority and tap target apply; whether the type is switched
on, its direction and minimum change, and presence are ignored. The regular
notifications are not affected.

| Field | Required | Description |
| --- | --- | --- |
| `type` | yes | `announced` / `effective` / `recommendation` / `threshold` / `countdown` / `countdown_end` |
| `target` | no | Name of a recipient (default: all) |
| `preview` | no | Send nothing, only return what would be sent |

`countdown_end` only removes the live countdown. `announced` lists only the
fuels whose price changes tomorrow. `recommendation` sends the current
recommendation; on a day the price dropped, that is the morning reminder.
Recipient names are not case-sensitive; an unknown name, or no recipient at
all, raises an error.

Returns `{ results: [{ target, services, notification, sent, reason }] }`.
When `sent` is false, `reason` says why: `preview`, `no_devices`,
`no_prices`, `no_announcement` (no price announced for tomorrow),
`no_price_change` (no previous price to compare with) or `no_threshold` (the
recipient has no price threshold). `notification` is then empty, except for
`preview` and `no_devices`, where it shows what would have been sent.

---

## Events

`letzfuel_ha_price_change_announced` fires when a next-day price is published that
differs from today (for a given fuel and day, once):

```yaml
event_type: letzfuel_ha_price_change_announced
data:
  provider: "petrol.lu (Groupement Pétrolier Luxembourgeois)"
  changes:
    - fuel: diesel
      current_price: 1.865
      upcoming_price: 1.889
      delta: 0.024
      direction: up
      effective_date: "2026-09-02"
```

`letzfuel_ha_price_change_corrected` fires when petrol.lu's official price for a
day turns out different from what was announced for it, the same evening or
after midnight. `current_price` is the price before that day, so `delta` and
`direction` (`up` / `down` / `none`) describe the *real* change:

```yaml
event_type: letzfuel_ha_price_change_corrected
data:
  provider: "petrol.lu (Groupement Pétrolier Luxembourgeois)"
  changes:
    - fuel: diesel
      effective_date: "2026-09-26"
      announced_price: 2.055
      corrected_price: 2.095
      current_price: 2.095
      delta: 0.0
      direction: none
```

`letzfuel_ha_price_changed` fires the day a new price actually takes effect:

```yaml
event_type: letzfuel_ha_price_changed
data:
  provider: "petrol.lu (Groupement Pétrolier Luxembourgeois)"
  changes:
    - fuel: diesel
      old_price: 2.055
      new_price: 2.095
      effective_date: "2026-09-26"
```

---

## 30-day average, month high / low, and derivative trend

The integration deliberately does **not** keep its own price database. Home Assistant's
built-in helpers already do this well. On setup the published price history is
backfilled into each `sensor.*_price` entity's own long-term statistics, so its
history graph has data from before you installed it; the helpers below read the
recorded states and fill up from then on:

**30-day average**: add a [Statistics helper](https://www.home-assistant.io/integrations/statistics/):

```yaml
sensor:
  - platform: statistics
    name: "Diesel 30-day average"
    entity_id: sensor.letzfuel_ha_diesel_price
    state_characteristic: mean
    max_age:
      days: 30
```

**Month high / low**: same helper with `state_characteristic: value_max` / `value_min`
and `max_age: { days: 31 }` (or limit by `sampling_size`).

**Smoothed trend**: the [Trend helper](https://www.home-assistant.io/integrations/trend/)
or [Derivative helper](https://www.home-assistant.io/integrations/derivative/) on the
`*_price` sensor.

---

## Screenshots

### Dashboard

Current price, refuel advice and trend at a glance, with a price-history graph.
See the [dashboard card YAML](#dashboard-card-yaml) below to build this.

![Dashboard: Diesel price, refuel advice, trend, and a price history graph](docs/images/dashboard.png)

### Options

The options have two pages, **General** and **Vehicle**.

<img src="docs/images/options-menu.png" alt="Options: choose General or Vehicle" width="460">

<img src="docs/images/options-general.png" alt="General options: evening check time, announcements, minimum difference for the refuel recommendation, trend window, price display, tracked fuels, primary fuel, history import" width="460">

<img src="docs/images/options-vehicle.png" alt="Vehicle options: tank size, fuel level source, fuel level entity" width="460">

### Add a recipient

One recipient per person or device, with one collapsible section per notification type.

<img src="docs/images/recipient.png" alt="Add recipient: name, person, devices, notification language, tap target and one section per notification type" width="460">

### Dashboard card YAML

```yaml
type: vertical-stack
cards:
  - type: grid
    columns: 3
    square: false
    cards:
      - type: tile
        entity: sensor.letzfuel_ha_diesel_price
        name: Diesel
        icon: mdi:gas-station
      - type: tile
        entity: sensor.letzfuel_ha_refuel_recommendation
        name: Advice
        icon: mdi:thumb-up-outline
      - type: tile
        entity: sensor.letzfuel_ha_diesel_trend
        name: Trend
        icon: mdi:chart-line
  - type: history-graph
    title: Diesel price history
    hours_to_show: 4320
    entities:
      - entity: sensor.letzfuel_ha_diesel_price
```

---

## Troubleshooting

- **Repair issue "petrol.lu can't be reached":** petrol.lu doesn't answer and
  has been down or behind for 12 hours. The prices come from guichet.lu
  meanwhile (`fallback_source` is `guichet.lu`); nothing to do. Check whether
  [petrol.lu](https://www.petrol.lu/en/official-prices/) opens in a browser.
- **Repair issue "petrol.lu shows old prices":** petrol.lu answers, but misses
  a price that is already in force, and has been down or behind for 12 hours.
  The prices come from guichet.lu meanwhile; nothing to do. The past prices
  are imported into the statistics again at the first start after petrol.lu
  has caught up.
- **Prices don't change and `last_fetch_success` is `false`:** petrol.lu
  can't be reached or shows old prices, and guichet.lu can't be reached or
  read either. The last known prices stay
  (`data_from_cache` is `true`) and the integration tries again on its own.
- **Setup keeps retrying right after installing:** a fresh install has no
  saved prices yet and waits until petrol.lu or guichet.lu answers. Nothing to
  do; it finishes by itself.
- **Tomorrow's price only shows up late in the evening:** the announcement
  feed was unusable, or *Fetch tomorrow's announced price* is off (see
  [Configuration](#configuration)). After 3 days a repair issue says so.
- **A notification arrives twice:** an automation from the old notifications
  blueprint (0.1.x) still runs. A repair issue under **Settings → Repairs**
  names it and turns it off.
- **Diagnostics:** **Settings → Devices & services → LëtzFuel HA**, three-dot
  menu → **Download diagnostics**. Recipient names, their devices and persons,
  the fuel level entity and the tap target are removed from the file.
- **Debug logging:** enable it on the integration entry, or add
  `custom_components.letzfuel_ha: debug` under `logger:` → `logs:` in
  `configuration.yaml`. The log shows each fetch, the announcement feeds and
  the notifications sent; it names your notify services and devices.

## Known limitations

- The prices are the official **maximum** prices. Many stations charge exactly
  that, some less; always check the price at the pump.
- Only one instance can be added.

## Removal

1. **Settings → Devices & services → LëtzFuel HA**, three-dot menu →
   **Delete**. The recipients and the stored state of the entry go with it.
2. Optional: **Settings → Marketplace** → **LëtzFuel HA** → three-dot menu →
   **Uninstall**, then restart Home Assistant.
3. Optional: the imported price history stays in long-term statistics;
   **Developer tools → Statistics** offers to delete it once the sensors are
   gone.

## License

[MIT](LICENSE)
