# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), versions follow
[SemVer](https://semver.org/) with release candidates such as `v0.1.0-rc.1`.

## [Unreleased]

## [v0.3.3] - 2027-01-02

### Changed

- Tests and CI: the tests use the habluetooth version that Home Assistant
  pins, and their result no longer depends on the time of day.

### Fixed

- **A price change is no longer missed when the backup feed is late** (#44). On
  31 December 2026 the backup feed already listed the next day, but still with
  the old prices. The integration took that as "no change", showed `no_change`
  as the refuel recommendation and stopped asking for the evening, so it would
  have missed the new prices even if the feed had added them before midnight.
  When only the backup feed says that the prices stay the same, the integration
  now keeps asking until midnight. Tomorrow's price stays unknown until then,
  and the recommendation no longer says `no_change`.

## [v0.3.2] - 2026-12-14

### Added

- **The debug log shows what happens to each notification** (#37). For each
  recipient it says whether a notification was sent and through which notify
  service, held back by **Only when home / away**, or skipped and why, for
  example because its type is switched off. Recipients appear by an ID, which
  the diagnostics now list too. Their names and the text of the notifications
  are not logged.

### Fixed

- **The live countdown follows Only when home / away** (#35). While the
  person isn't where the setting asks, the countdown isn't sent, and it
  doesn't come later when they get there. It has no priority of its own, so a
  critical "Refuel today" doesn't bring it along. Before, it always ignored
  the setting.
- A running live countdown is now removed once the new price applies, also
  when **Live countdown to midnight** was switched off in the meantime.
- **The repair issue "Tomorrow's price is only shown late" no longer goes away
  after a restart** (#36). The integration now saves when the announcement
  feed stopped working, so a restart or a reload no longer starts the 3 days
  again. Time while Home Assistant is off counts as well. Turning off **Fetch
  tomorrow's announced price** ends the count and removes the issue.
- A damaged outage start in the saved data no longer makes the setup retry
  over and over. The count for that outage starts again.
- **Starting Home Assistant no longer makes the recorder drop an hour of
  statistics for all sensors** (#39). This happened when Home Assistant
  started, or the integration was reloaded, before the recorder had compiled
  the first hour of the day: between midnight and about 01:00, or later after
  Home Assistant had been off at that time. The history import had already
  written a row for that hour, so the recorder's compile failed with "Blocked
  attempt to insert duplicated statistic rows" and "Error executing query" in
  the log. The recorder then dropped what it had compiled for that hour, for
  all sensors, and after a downtime the hours Home Assistant missed while off
  could be lost as well. The import now stops at yesterday and leaves the
  hours the recorder still has to compile to it.
- **Hours with a wrong price are corrected in the statistics** (#38). The
  history import wrote one row per day, at midnight, so the other hours kept
  what the sensor had shown, for example an old price while petrol.lu was
  down. At each start or reload, every hour the recorder holds for a past day
  now gets that day's official price, up to the newest day petrol.lu lists.
  After a switch of **Price display**, these hours move to the new basis as
  well. The 5-minute statistics, the state history and the statistics of the
  change sensors are not corrected.
- Deleting the integration now also removes its repair issues (#40). Before,
  they stayed under **Settings → Repairs** until Home Assistant restarted.

## [v0.3.1] - 2026-12-10

### Changed

- The repair issue for a long petrol.lu outage is now called "petrol.lu can't
  be reached" and says where the prices come from in the meantime. The last
  price update sensor has a new attribute, `fallback_source`, which shows
  `guichet.lu` while the fallback is in use.
- `hacs.json` now names Luxembourg as the country, so the Marketplace (HACS)
  can filter by it.
- Tests and CI: the code is now type-checked with mypy in strict mode.

### Fixed

- **Prices update again while petrol.lu is down** (#32).
  Until petrol.lu answers again, the current maximum prices come from
  guichet.lu, the government portal. Before, a price announced for the next day
  was dropped at midnight, and the current price stayed on petrol.lu's last
  value. While guichet.lu stands in, the `source`, `source_url` and
  `attribution` attributes and the `provider` field of the price events name
  it. When its page already shows tomorrow's prices, today's come from its
  "Différence" column. A fresh install made during an outage starts with
  guichet.lu's prices instead of waiting.
- Setting up the integration while petrol.lu is down no longer fails with
  "Could not reach the fuel price source". The setup checked only petrol.lu;
  it now goes on when guichet.lu answers (#32).
- **Old prices from petrol.lu no longer count as current.** After its outage,
  petrol.lu showed the prices of 2026-12-02 for almost a day. The integration
  took them as current, and at the next start they went into the statistics.
  Now petrol.lu is compared with the prices the integration already knows
  and, while it has no price for today, once a day with guichet.lu. While it
  is behind, the newer prices stay, the statistics are not imported, and after
  12 hours the repair issue "petrol.lu shows old prices" says so.
- When petrol.lu works again on the eve of a change, tomorrow's price from
  guichet.lu stays until petrol.lu lists it, so the change isn't announced a
  second time.
- While guichet.lu or the saved prices are in use, the debug log no longer
  says that the announcement feed disagrees with petrol.lu. It names the
  source it compared with.

## [v0.3.0] - 2026-12-04

### Added

- **Price dropped.** On a day the price of your primary fuel dropped, the
  refuel recommendation shows `price_dropped` ("Price dropped today") from just after
  midnight until tomorrow's price is known, instead of `awaiting_price`. New
  attributes: `previous_price`, `price_drop` and `drops_in_a_row`.
- **Morning reminder.** The recommendation section of a recipient has a
  reminder for the morning after a price drop, at a time you pick (default
  07:30), once a day. It shows today's price, the drop and what a full tank
  saves compared with the old price. "Wait" then says when the reminder comes.
- **Drops in a row.** From three price drops in a row, "Wait" and the reminder
  say how many.
- **Minimum difference for the refuel recommendation** (Options, General):
  smaller differences count as `no_change`, in both directions. Default 0,
  which keeps the previous behaviour.

### Changed

- **Action needed:** if your own automations wait for `awaiting_price` after
  midnight, also allow `price_dropped`: on a day the price dropped the
  recommendation now shows that instead.
- The README no longer explains the move from the old notifications blueprint
  (0.1.x). It stays in the
  [README of 0.2.5](https://github.com/dabo53ck/letzfuel-ha-luxembourg-fuel-monitor/blob/v0.2.5/README.md#coming-from-the-blueprint).
- The README has new Setup, Troubleshooting, Known limitations and Removal
  sections and uses the new name Marketplace (HACS), with install and removal
  steps for its new place under **Settings → Marketplace**. The issue forms
  ask which part is affected and label new issues by it.
- Recipient form: the priority of the refuel recommendation sits above the
  reminder and says it applies to both.
- Tests and CI: the tests also run weekly and use Home Assistant's own test
  package.

### Fixed

- **petrol.lu outages.** While petrol.lu can't be reached or read, the
  integration keeps the last known prices instead of making the sensors
  unavailable, also right after updating from an earlier version, and a
  restart during the outage no longer leaves it stuck retrying its setup
  (#30). The last price update sensor has a new attribute `data_from_cache`,
  `last_fetch_success` turns `false`, and 12 hours after the outage began a
  repair issue appears, even if Home Assistant restarts in between. Change
  and trend follow once petrol.lu answers again.
- Deleting the integration entry now also deletes its stored state, last
  known prices and notification state.

## [v0.2.5] - 2026-11-24

### Changed

- README: install by searching for LëtzFuel HA in HACS or the Marketplace; the
  HACS badge shows the default list.

### Removed

- **The old notifications blueprint.** It was replaced by the built-in
  notifications in 0.2.0 and is no longer in this repository. A copy you
  imported keeps running until you turn it off, but gets no more fixes; the
  repair issue still finds it. See
  [Coming from the blueprint](https://github.com/dabo53ck/letzfuel-ha-luxembourg-fuel-monitor/blob/v0.2.5/README.md#coming-from-the-blueprint).

## [v0.2.4] - 2026-11-04

### Added

- **Marketplace category.** The integration is listed under "Local services"
  in the Marketplace that comes with Home Assistant 2026.11.

### Changed

- README: the values of `direction` on the `price_tomorrow` sensor, the range
  of the trend window (3 to 90 days) and that only one instance can be added.

## [v0.2.3] - 2026-11-01

### Fixed

- **Notifications reach renamed Companion app devices.** The notify service
  is now found through the device name the app registered with, not the entity
  ID, so renaming a device or its notify entity no longer stops notifications.
  Thanks to @Gilles198705 for finding this.

## [v0.2.2] - 2026-10-27

### Changed

- **Backup feed from 18:15.** If the announcement feed works but still has
  nothing for tomorrow from 18:15, the backup feed is asked too, so a late
  feed no longer delays tomorrow's price. The feed is always asked first; the
  backup only after it has answered.

## [v0.2.1] - 2026-10-19

### Fixed

- **Diagnostics no longer show a recipient's name or tap target.** The name
  is usually a person's name, so it is redacted along with the dashboard path,
  like the person, devices and presence entity already were.

## [v0.2.0] - 2026-10-18

> [!WARNING]
> **Breaking change for notifications.** Notifications are now built into the
> integration. If you used the notifications blueprint, add a recipient and
> turn the blueprint automation off, otherwise every notification arrives
> twice. For refuel reminders or your own actions there is the new
> [LëtzFuel HA Blueprint](https://github.com/dabo53ck/letzfuel-ha-blueprint).
> See [Coming from the blueprint](https://github.com/dabo53ck/letzfuel-ha-luxembourg-fuel-monitor/blob/v0.2.5/README.md#coming-from-the-blueprint).

### Added

- **Built-in notifications.** Add one recipient per person or
  device (Settings → Devices and services → LëtzFuel HA → Add recipient): a
  Home Assistant person, whose Companion app devices are used, and/or picked
  devices, language (Home Assistant's by default), tap target, presence gate
  and one section per type, with the same texts and options as the
  blueprint. A restart doesn't repeat a notification, and the price threshold
  notifies once per crossing.
- **Repair issue for double notifications** when a recipient exists
  while an automation from a notifications blueprint is still on. Its fix
  button turns the automation off.
- **Action `letzfuel_ha.send_notification`** sends one notification type now,
  with the current prices, to all recipients or one. With
  `preview` it only returns what would be sent.
- The "Refuel today" and "Wait" notifications also say what a full tank
  saves (today or tomorrow), when a tank size is set (the same value as the
  recommendation's `potential_saving_full_tank`). Tapping a price announced
  for tomorrow opens tomorrow's price.
- When the new price applies, the notifications about the old one (the
  announcement and the refuel recommendation) are removed, along with the
  live countdown.

### Changed

- The options are split into two pages, **General** and **Vehicle**.
- Requires Home Assistant **2026.7** or newer.
- Luxembourgish: consistent terms for the primary fuel, the tracked fuels and
  the refuel recommendation.
- The notifications blueprint is replaced: the standard notifications are
  built in, and the new
  [LëtzFuel HA Blueprint](https://github.com/dabo53ck/letzfuel-ha-blueprint)
  adds refuel reminders and your own actions on the integration's events. The old blueprint in this
  repository is kept for now, marked deprecated, and removed in a later release.

### Removed

- The one-off move of earlier evening check defaults to 18:00 (0.1.1) is
  gone, so a time you set yourself is never changed again.

## [v0.1.2] - 2026-10-02

### Fixed

- **Correction notifications are sent again.** The notifications blueprint
  also read a correction event as a normal price change, failed on its
  different content and stopped, so no correction was sent. Re-import the
  blueprint.

## [v0.1.1] - 2026-10-02

### Added

- **Corrections.** Once a price has been announced for a day, it stays until
  petrol.lu publishes the official price for that day. If the two differ, the
  new `letzfuel_ha_price_change_corrected` event fires, the same evening or
  after midnight. The notifications blueprint sends it as a correction that
  replaces the earlier notification on the phone, e.g.
  `DIESEL: 2.095 €/L (no change) instead of 2.055 €/L`.
- **Plausibility check** for announced prices: values more than 15 % away
  from today's price, or dated more than a week ahead, are ignored.
- **Repair issue** when the announcement feed has been unusable for 3 days in
  a row, so a silent loss of the evening announcement gets noticed.
- **Load spread across installs.** Each install shifts its evening and
  midnight refreshes by a fixed offset of up to one minute, so installs
  don't all query the sources at the same second.
- **Diagnostics** show, per announcement source, when it was last checked,
  the newest date it listed and the outcome (`announced`, `nothing_future`,
  `implausible`, `inconsistent`, `error`, or `standby` for the backup while
  it isn't needed), plus since when the feed has been unusable.

### Changed

- The update interval is no longer an option: the regular refresh runs every
  6 hours, next to the evening and midnight checks. A stored value is
  dropped.

### Fixed

- **Evening price announcement no longer missed when a source skips it.**
  On 2026-09-24 a Diesel increase for the next day was announced around
  17:40, but the only announcement source never published it, so the change
  only showed up at midnight as "New price in effect". Tomorrow's price now
  comes from a more reliable announcement feed, which is only trusted while it
  agrees with petrol.lu on today's price. If it is unreachable, unreadable or
  disagrees, a backup feed stands in. petrol.lu's own next-day row always
  wins. Closes #17.
- **Longer evening checks.** The evening check starts at **18:00** by
  default (was 18:01) and, while nothing is announced yet, retries every
  3-6 minutes (random) for up to an hour, then every 20-30 minutes
  (randomised) until midnight. The checks stop as soon as tomorrow's price is
  known, changed or not. A restart during the evening keeps the late polling
  going instead of waiting for the next day. Installs still on an earlier default
  move to 18:00; a custom time is kept.
- A half-filled row in the announcement feed (prices still being entered)
  is ignored until every fuel is filled in, so a partial update can't
  trigger a premature or split announcement.
- Announced dates are read as Luxembourg calendar days, whatever time zone
  Home Assistant runs in.
- **No repeated "Refuel today" notification** after a failed refresh: the
  blueprint ignores the recommendation sensor going `unavailable` and coming
  back. The notification text is now consistent across all types: a plain `-`
  as the minus sign, a colon after the fuel name in the announcement
  (`DIESEL: -3.8 ct/L → 1.865 €/L (30/09/2026)`), prices always with three
  decimals, and no trailing period on the recommendation. Re-import the
  blueprint.
- **Tank size can be cleared again** in the Options; it used to come back from
  the value entered during setup.
- **The primary fuel must be one of the tracked fuels**, both in the setup and
  in the Options. Before, a primary fuel that wasn't tracked left the
  recommendation and vehicle sensors without a value.
- **Imported price history follows the price display setting.** With prices
  shown without VAT the imported history used the VAT-inclusive values, which
  made the graph jump where it met the live values.
- The "prices are out of date" repair issue no longer claims the source cannot
  be refreshed.

## [v0.1.0] - 2026-09-24

### Added

- **Portuguese and Italian support**, both for the integration's own UI
  (config flow, options) and for the notifications blueprint (notification
  titles/messages, comma decimal separator). Pick them like any other
  language: Notification language on the blueprint side, Home Assistant's
  own language setting on the integration side.

### Changed

- **Live countdown to midnight is no longer marked experimental**, confirmed
  working on both iOS (Live Activity) and Android (Live Update).

## [v0.0.3-beta] - 2026-09-20

### Added

- **Tapping a notification now opens something useful.** By default it opens
  the details of the relevant entity (the fuel's price and history, or the
  refuel recommendation). A new optional input, *Dashboard opened when you tap
  a notification*, lets you send every notification to your own dashboard
  instead. Applies to all notification types and the Live countdown. Closes #11.

### Changed

- **Shorter notification titles** so they no longer get cut off on the
  device: the "price change announced" and "price below your target" titles
  are shorter in all four languages.
- README: added a release-version badge, first in the badge row at the top.

## [v0.0.2-beta] - 2026-09-16

### Added

- **Local brand icon for notifications** (integration + blueprint). The
  integration now serves `brand/icon.png` locally
  (`hass.http.async_register_static_paths`, at `/letzfuel_ha/icon.png`) and
  the notifications blueprint points the announced/effective/recommendation/
  threshold notifications' `icon_url` at it, so those pushes show the
  LëtzFuel droplet instead of the generic Home Assistant icon. Nothing to
  configure. Closes #7. Doesn't apply to the *Live countdown*, because iOS Live
  Activities only support a Material Design Icon, not a custom image.

### Changed

- **Blueprint title no longer carries a version number.** The version marker
  now lives only in the blueprint's `description` (which is where you'd
  check anyway); the title (`LëtzFuel HA - Notifications`) stays stable
  across versions.

### Fixed

- **Blueprint: Price threshold no longer errors when a fuel isn't tracked.**
  The three price-threshold triggers (diesel/SP95/SP98) are now `template`
  triggers (`has_value(...) and states(...) < below`) instead of
  `numeric_state`, which used to error at load time ("unknown entity
  sensor.letzfuel_ha_sp95_e10_price") when that fuel's sensor doesn't
  exist. Starts working on its own once that fuel is tracked, no re-import
  needed. Closes #9.
- **No more false "price changed" notifications at the midnight rollover.**
  A tracked fuel's price record gets a fresh entry dated "today" every day
  regardless of whether its price actually moved; the coordinator now only
  fires `letzfuel_ha_price_changed` (and the "New price in effect" push)
  when the price itself differs from the previous value, not just because
  the effective date advanced. Confirmed via a real trace where Diesel sent
  a "-0.0 ct/L" notification on a day only SP95/SP98 actually changed.
  Closes #10.

## [v0.0.1-beta] - 2026-09-12

### Added

- **Fuel level from another entity.** Step 2 / Options now has a *Fuel level
  source* choice: **Manual** (the `number.*_current_fuel_level` slider, as
  before) or **From another entity**: pick a `sensor`, `number` or
  `input_number` whose state is the tank fill level in percent (0-100) and
  `sensor.*_refill_cost` tracks it live. In entity mode the slider entity is
  not created; an unusable value (missing, `unknown`/`unavailable`,
  non-numeric, outside 0-100) leaves the refill sensor at *unknown*.
  `sensor.*_refill_cost` gains `level_source` (+ `level_entity_id`) attributes.
- **Live countdown to midnight** (blueprint v7, experimental, off by
  default). New *Live countdown to midnight* section starts an iOS Live
  Activity / Android Live Update the moment `sensor.*_refuel_recommendation`
  becomes `refuel_today`, counting down to the midnight price rise; ends
  automatically once the recommendation moves on (normally via the
  just-after-midnight refresh). Purely additive to the existing *Refuel
  recommendation* push, not a replacement. Needs a Companion App with Live
  Activity / Live Update support (iOS 17.2+, Android 16+); fallback
  behaviour on older app versions hasn't been broadly verified yet.
- **Notification blueprint** (`blueprint version 0.0.1-beta`,
  `blueprints/automation/letzfuel_ha/notifications.yaml`), one import covering
  next-day price alerts, "new price in effect", refuel recommendation and a
  price-threshold watch. Every type is opt-in with its own priority (normal /
  elevated / critical) and a presence gate. Delivery is a device picker
  (paired Companion App devices), no notify service to configure, and no
  message text to write; every type's title/message is fixed, in one of four
  languages (English, German, French, Lëtzebuergesch) picked via a
  **Language** input, because Home Assistant has no mechanism to translate a
  blueprint's own input UI, so the text sets are hardcoded per language
  instead. Refuel recommendation always watches
  `sensor.letzfuel_ha_refuel_recommendation` (no entity to pick); Price
  threshold uses the same Fuels picker as the other types instead of a raw
  sensor picker. All notifications are forced into one `letzfuel_ha` phone
  group. See [`docs/notifications-blueprint.md`](docs/notifications-blueprint.md).
- **Just-after-midnight refresh** (coordinator) so a next-day price becomes
  "in effect" (and the `letzfuel_ha_price_changed` event/notification fires)
  promptly, instead of waiting for the next periodic poll, which isn't
  anchored to wall-clock time and can land hours into the new day depending
  on when the previous poll happened to run.
- `scripts/validate_blueprints.py` and a CI job that structurally checks the
  shipped blueprints.
- Option **"Fetch tomorrow's announced price"** (default on) to disable the
  announced-price lookup and rely on petrol.lu alone. A failure of the
  announcement feed is logged once and otherwise ignored; it never breaks the petrol.lu update.

### Changed

- **Blueprint versioning now follows the integration's release number**
  instead of its own v1/v2/.../v7 counter, so both stay in sync going
  forward. Purely a naming change: v0.0.1-beta is the same content as v7.
- **Evening check retries more often.** After the configured
  `evening_check_time` (default 18:01), the coordinator now rechecks every
  2 minutes for 14 minutes, then every 5 minutes up to 29 minutes after
  that (10 retries total instead of 2 at +10/+20 min); a real-world price
  change had appeared later than the old +20 min cutoff caught. Stops
  doing any real work as soon as the price is found; the extra checks are
  once-a-day and lightweight.
- **Blueprint v5 → v6: Luxembourg date format.** The date shown in the
  "Evening: next-day price announced" message (e.g. `SP95 -2,8 ct/L →
  1,84 €/L (10/09/2026)`) is now `DD/MM/YYYY` instead of the raw
  `YYYY-MM-DD` the integration emits internally. No inputs changed; a
  re-import is enough, nothing to re-pick.
- **Blueprint v4 → v5: refuel-recommendation notifications.** The *Notify
  when it becomes* multi-select no longer offers `no_change`; a separate
  *Also notify when there is no recommendation* toggle (default **off**)
  covers that state instead, so the default is "only notify when there is
  an actual recommendation". Re-import the blueprint; if you had *No change*
  ticked under v4, open the automation and re-save it once so the stale
  value is dropped. `awaiting_price` remains a non-notifying state.
- **Blueprint: the *Notification tag prefix* input is removed** (v5). The
  per-type notification tags are now hardcoded (`letzfuel_announced`,
  `letzfuel_effective`, `letzfuel_recommendation`, `letzfuel_threshold`):
  same values as the old `letzfuel` default, so a re-import changes nothing
  unless you had customised the prefix.
- Entity IDs are now pinned to a stable, language-independent form
  (`sensor.letzfuel_ha_diesel_price`,
  `sensor.letzfuel_ha_refuel_recommendation`, …) on first creation, instead of
  being derived from the translated entity name. This lets the blueprint and
  the docs reference entities by a fixed id in any language. Existing
  installations keep the entity IDs already stored in their registry.
- petrol.lu remains the source of truth for the current price, the full history
  and the statistics backfill. The announcement feed is used only for the
  announced next-day price, which it publishes incl. VAT only (the excl.-VAT figure for that one
  point is derived at the 17 % LU rate).

### Removed

- **Quiet hours** (blueprint v4): the whole section and every type's "Ignore
  quiet hours" toggle. Re-importing over an earlier version just drops
  whatever you had set there; use Home Assistant's own automation
  conditions if you need time-window suppression.

### Fixed

- **`sensor.*_refuel_recommendation`'s "no data yet" state is no longer stuck
  showing "Unknown".** It used the literal string `"unknown"` as one of its
  enum options, but Home Assistant's frontend hard-codes that exact string
  (and `"unavailable"`) to always render the generic core "Unknown"/"Unbekannt"
  label, short-circuiting before any entity-specific translation is even
  considered, no matter what the integration's own translation files say.
  Renamed the state to `awaiting_price` (translated properly in all four
  languages) so it actually reaches the custom label. **Breaking**: any
  existing automation/dashboard matching the literal state `unknown` on this
  sensor needs updating to `awaiting_price`.
- **The announced next-day price is picked up again.** petrol.lu only shows a
  price once it is in effect, so the pre-announcement (`price_change_pending`,
  `price_tomorrow`, the refuel recommendation, `letzfuel_ha_price_change_announced`)
  never fired. The integration now also reads an announcement feed, which
  carries the next-day price from ~18:00 the evening before, and folds it into petrol.lu's history.
