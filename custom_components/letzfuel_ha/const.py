"""Constants for the LëtzFuel HA integration."""

from __future__ import annotations

from decimal import Decimal
from typing import Final

from .models import FuelType

DOMAIN: Final = "letzfuel_ha"
#: Static path the brand icon is served at (see __init__.py's async_setup);
#: the built-in notifications use it as their icon_url.
BRAND_ICON_URL: Final = "/letzfuel_ha/icon.png"

# --- Providers -------------------------------------------------------------
DEFAULT_PROVIDER: Final = "petrol_lu"
#: Single source of truth for the version number every price request puts in its
#: User-Agent string (manifest.json's "version" is HA's own source of truth
#: for the integration as a whole; keep this in sync by hand at release time).
USER_AGENT_VERSION: Final = "0.3.1"
#: Sent with every request to the price sources.
USER_AGENT: Final = (
    f"HomeAssistant-LetzFuelHA/{USER_AGENT_VERSION} "
    "(+https://github.com/dabo53ck/letzfuel-ha-luxembourg-fuel-monitor)"
)

# --- Config entry keys ---------------------------------------------------------
CONF_PROVIDER: Final = "provider"
CONF_TRACKED_FUELS: Final = "tracked_fuels"
CONF_PRIMARY_FUEL: Final = "primary_fuel"
CONF_TANK_SIZE: Final = "tank_size"
CONF_CURRENT_LEVEL: Final = "current_level_pct"
#: Where the current fuel level comes from: the manual slider or another entity.
CONF_LEVEL_SOURCE: Final = "level_source"
#: The entity whose state (a 0-100 %) is the fuel level, when source == entity.
CONF_LEVEL_ENTITY: Final = "level_entity_id"

LEVEL_SOURCE_MANUAL: Final = "manual"
LEVEL_SOURCE_ENTITY: Final = "entity"
LEVEL_SOURCES: Final = [LEVEL_SOURCE_MANUAL, LEVEL_SOURCE_ENTITY]
#: Domains offered in the fuel-level entity picker.
LEVEL_ENTITY_DOMAINS: Final = ["sensor", "number", "input_number"]

# --- Options keys ------------------------------------------------------------
OPT_EVENING_CHECK_TIME: Final = "evening_check_time"
OPT_TREND_WINDOW_DAYS: Final = "trend_window_days"
OPT_PRICE_DISPLAY: Final = "price_display"
OPT_HISTORY_IMPORT_ENABLED: Final = "history_import_enabled"
OPT_HISTORY_IMPORT_MONTHS: Final = "history_import_months"
#: Also ask the announcement feed (and its fallback) for the next-day price
#: (petrol.lu usually lists it only late in the evening).
OPT_ANNOUNCEMENTS_ENABLED: Final = "announcements_enabled"
OPT_RECOMMENDATION_MIN_DELTA: Final = "recommendation_min_delta"

PRICE_DISPLAY_INCL: Final = "incl_vat"
PRICE_DISPLAY_EXCL: Final = "excl_vat"

# --- Defaults --------------------------------------------------------------
DEFAULT_TRACKED_FUELS: Final = [FuelType.DIESEL, FuelType.SP95, FuelType.SP98]
DEFAULT_PRIMARY_FUEL: Final = FuelType.DIESEL
#: Regular polling cadence (the evening and midnight refreshes are separate).
UPDATE_INTERVAL_HOURS: Final = 6
DEFAULT_EVENING_CHECK_TIME: Final = "18:00:00"
#: Option key of the removed update-interval setting (dropped by the migration).
LEGACY_OPT_UPDATE_INTERVAL_HOURS: Final = "update_interval_hours"
#: Extra refreshes fired while tomorrow's price is still unknown: the gap
#: between two retries is drawn at random from this range (minutes), for up to
#: the window below after the evening check. A retry is a no-op once tomorrow's
#: price is known.
EVENING_RETRY_STEP_MINUTES: Final = (3, 6)
EVENING_RETRY_WINDOW_MINUTES: Final = 60
#: From this local time on, a healthy announcement feed that still has nothing
#: for tomorrow no longer keeps the backup feed on standby: each refresh asks
#: the feed first, then the backup. Fixed, not relative to the evening check.
ANNOUNCE_FALLBACK_FROM: Final = "18:15:00"
#: After the last retry, keep polling until midnight while nothing has been
#: announced yet -- each gap drawn at random from this range (minutes) so
#: installs don't hit the sources in lockstep.
LATE_EVENING_POLL_MINUTES: Final = (20, 30)
#: Each install shifts its evening and midnight refreshes by a fixed offset of
#: up to this many seconds (derived from the config entry id, so it survives
#: restarts), so installs don't all hit the sources at the same second.
SCHEDULE_JITTER_MAX_SECONDS: Final = 60
#: Fixed time for the just-after-midnight refresh that promptly re-evaluates
#: the current/upcoming rollover, instead of waiting for the next periodic
#: poll (which can land hours later depending on when the last one ran).
#: Not a user option: unlike the evening check there's no external
#: publish schedule to chase, so no retries are needed either.
MIDNIGHT_REFRESH_TIME: Final = "00:05:00"
DEFAULT_TREND_WINDOW_DAYS: Final = 14
DEFAULT_HISTORY_IMPORT_MONTHS: Final = 12
DEFAULT_PRICE_DISPLAY: Final = PRICE_DISPLAY_INCL

MIN_TREND_WINDOW_DAYS: Final = 3
MAX_TREND_WINDOW_DAYS: Final = 90

#: How many days of history the coordinator keeps in memory for trend maths.
RECENT_HISTORY_DAYS: Final = 120
#: A newest price older than this many days raises a repair issue.
STALE_AFTER_DAYS: Final = 14
#: Raise a repair issue once the price source has failed (or been outdated)
#: for this many hours (other prices are used meanwhile).
SOURCE_UNAVAILABLE_ISSUE_HOURS: Final = 12

# --- Announcement plausibility ---------------------------------------------
#: Announced prices further ahead than this (days) are ignored.
ANNOUNCE_MAX_DAYS_AHEAD: Final = 7
#: Announced prices further than this fraction from today's price are ignored.
ANNOUNCE_MAX_DEVIATION: Final = 0.15
#: Raise a repair issue once the announcement feed has been unusable (and the
#: fallback in use) for this many days in a row.
ANNOUNCE_FEED_BROKEN_ISSUE_DAYS: Final = 3

# --- Trend classification -------------------------------------------------
TREND_RISING: Final = "rising"
TREND_FALLING: Final = "falling"
TREND_STABLE: Final = "stable"
TREND_STATES: Final = [TREND_RISING, TREND_FALLING, TREND_STABLE]
#: Projected absolute move over the window below this (EUR/L) counts as "stable".
TREND_STABLE_THRESHOLD_EUR: Final = 0.005

# --- Refuel recommendation ---------------------------------------------------
RECOMMENDATION_REFUEL_TODAY: Final = "refuel_today"
RECOMMENDATION_WAIT: Final = "wait"
RECOMMENDATION_NO_CHANGE: Final = "no_change"
#: From midnight until tomorrow's price is known, when today's price dropped.
RECOMMENDATION_PRICE_DROPPED: Final = "price_dropped"
#: NOT "unknown" -- Home Assistant's frontend hard-codes that literal string
#: (and "unavailable") to always render the generic core "Unknown" label,
#: short-circuiting before any entity/enum-specific translation is even
#: considered. Any of our own translations for that key are unreachable.
RECOMMENDATION_AWAITING_PRICE: Final = "awaiting_price"
RECOMMENDATION_STATES: Final = [
    RECOMMENDATION_REFUEL_TODAY,
    RECOMMENDATION_WAIT,
    RECOMMENDATION_NO_CHANGE,
    RECOMMENDATION_PRICE_DROPPED,
    RECOMMENDATION_AWAITING_PRICE,
]
#: Smallest change (EUR/L, incl. VAT) the recommendation acts on; below it
#: the advice is "no change". 0 = every change counts.
DEFAULT_RECOMMENDATION_MIN_DELTA: Final = 0.0
#: Pushes mention a run of price drops from this many drops in a row.
DROP_STREAK_HINT_FROM: Final = 3
#: Default time of the reminder on the morning after a price drop.
DEFAULT_REMINDER_TIME: Final = "07:30:00"

# --- Events --------------------------------------------------------------------
EVENT_PRICE_CHANGE_ANNOUNCED: Final = f"{DOMAIN}_price_change_announced"
EVENT_PRICE_CHANGED: Final = f"{DOMAIN}_price_changed"
#: An announced price turned out different once the official price was known.
EVENT_PRICE_CHANGE_CORRECTED: Final = f"{DOMAIN}_price_change_corrected"

# --- Repair issues ---------------------------------------------------------
ISSUE_STALE_DATA: Final = "stale_data"
ISSUE_PARSE_ERROR: Final = "parse_error"
ISSUE_ANNOUNCEMENTS_UNAVAILABLE: Final = "announcements_unavailable"
ISSUE_SOURCE_UNAVAILABLE: Final = "source_unavailable"
#: The provider answers, but misses prices that are in force (newer prices are
#: known from guichet.lu or from before).
ISSUE_SOURCE_OUTDATED: Final = "source_outdated"
#: A recipient exists while an automation from one of the
#: notifications blueprints is still on, so every notification comes twice.
ISSUE_DUPLICATE_NOTIFICATIONS: Final = "duplicate_notifications"

# --- Notifications -----------------------------------------------------------
#: Fired by the automation integration after its configuration is reloaded.
EVENT_AUTOMATION_RELOADED: Final = "automation_reloaded"
SUBENTRY_NOTIFICATION: Final = "notification"
#: Keys of a notification subentry's data.
NOTIFY_DEVICES: Final = "devices"
NOTIFY_LANGUAGE: Final = "language"
NOTIFY_TAP_PATH: Final = "tap_dashboard_path"
NOTIFY_PRESENCE: Final = "presence"
NOTIFY_PERSON: Final = "person"
NOTIFY_ANNOUNCED: Final = "announced"
NOTIFY_EFFECTIVE: Final = "effective"
NOTIFY_RECOMMENDATION: Final = "recommendation"
NOTIFY_COUNTDOWN: Final = "countdown"
NOTIFY_THRESHOLD: Final = "threshold"
#: "Primary fuel" in a fuel choice follows the integration's primary fuel.
FUEL_CHOICE_PRIMARY: Final = "primary"
PRIORITY_NORMAL: Final = "normal"
PRIORITY_ELEVATED: Final = "elevated"
PRIORITY_CRITICAL: Final = "critical"
#: Served by the integration itself (see __init__.py).
NOTIFY_GROUP: Final = "letzfuel_ha"
#: The blueprint for refuel reminders and own actions (not a duplicate source).
NEW_BLUEPRINT_URL: Final = "https://github.com/dabo53ck/letzfuel-ha-blueprint"
#: Automations built from these blueprints send the same notifications; a
#: blueprint counts when its source_url contains one of these.
NOTIFICATION_BLUEPRINT_SOURCES: Final = (
    "dabo53ck/letzfuel-ha-notifications-blueprint",
    "dabo53ck/letzfuel-ha-luxembourg-fuel-monitor/blob/main/blueprints/automation/letzfuel_ha/notifications.yaml",
    "dabo53ck/letzfuel-ha-luxembourg-fuel-monitor/blob/dev/blueprints/automation/letzfuel_ha/notifications.yaml",
)

# --- Services --------------------------------------------------------------
SERVICE_CALCULATE_FILL_COST: Final = "calculate_fill_cost"
SERVICE_CALCULATE_TRIP_COST: Final = "calculate_trip_cost"
SERVICE_SEND_NOTIFICATION: Final = "send_notification"

ATTR_LITERS: Final = "liters"
ATTR_FUEL_TYPE: Final = "fuel_type"
ATTR_USE_TOMORROW_PRICE: Final = "use_tomorrow_price"
ATTR_DISTANCE_KM: Final = "distance_km"
ATTR_CONSUMPTION: Final = "consumption_l_100km"
ATTR_TYPE: Final = "type"
ATTR_TARGET: Final = "target"
ATTR_PREVIEW: Final = "preview"

#: Notification types the send_notification action can send.
SEND_COUNTDOWN_END: Final = "countdown_end"
SEND_TYPES: Final = (
    NOTIFY_ANNOUNCED,
    NOTIFY_EFFECTIVE,
    NOTIFY_RECOMMENDATION,
    NOTIFY_THRESHOLD,
    NOTIFY_COUNTDOWN,
    SEND_COUNTDOWN_END,
)

# --- Misc ----------------------------------------------------------------------
CURRENCY_EURO: Final = "EUR"
UNIT_EUR_PER_LITER: Final = "€/L"
#: Luxembourg standard VAT rate (informational attribute only; the source
#: publishes both incl. and excl. VAT figures directly).
VAT_RATE_LU: Final = 0.17
#: Divisor that turns a VAT-inclusive price into the VAT-exclusive one.
VAT_DIVISOR: Final = Decimal("1") + Decimal(str(VAT_RATE_LU))
#: Effective dates are Luxembourg calendar days.
LU_TIME_ZONE: Final = "Europe/Luxembourg"
