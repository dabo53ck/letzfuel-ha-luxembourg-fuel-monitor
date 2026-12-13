"""Built-in phone notifications, one set of settings per recipient.

Each target is a config subentry (see config_flow.py). The coordinator hands
over the price events it fires and every successful update; this module turns
them into Companion app notifications, with the same texts, tags and payload
the old notifications blueprint used.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import datetime, time, timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import STATE_HOME, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util import slugify

from .const import (
    BRAND_ICON_URL,
    DEFAULT_REMINDER_TIME,
    DOMAIN,
    DROP_STREAK_HINT_FROM,
    FUEL_CHOICE_PRIMARY,
    NOTIFY_ANNOUNCED,
    NOTIFY_COUNTDOWN,
    NOTIFY_DEVICES,
    NOTIFY_EFFECTIVE,
    NOTIFY_GROUP,
    NOTIFY_LANGUAGE,
    NOTIFY_PERSON,
    NOTIFY_PRESENCE,
    NOTIFY_RECOMMENDATION,
    NOTIFY_TAP_PATH,
    NOTIFY_THRESHOLD,
    PRIORITY_CRITICAL,
    PRIORITY_ELEVATED,
    PRIORITY_NORMAL,
    RECOMMENDATION_AWAITING_PRICE,
    RECOMMENDATION_NO_CHANGE,
    RECOMMENDATION_PRICE_DROPPED,
    RECOMMENDATION_REFUEL_TODAY,
    RECOMMENDATION_WAIT,
    SEND_COUNTDOWN_END,
    SUBENTRY_NOTIFICATION,
)
from .models import FUEL_LABELS, FuelType, PriceSet
from .notification_texts import SUPPORTED_LANGUAGES, TEXTS

if TYPE_CHECKING:
    from .coordinator import LuxFuelCoordinator

_LOGGER = logging.getLogger(__name__)
_STORE_VERSION = 1

TAG_ANNOUNCED = "letzfuel_announced"
TAG_EFFECTIVE = "letzfuel_effective"
TAG_RECOMMENDATION = "letzfuel_recommendation"
TAG_THRESHOLD = "letzfuel_threshold"
TAG_COUNTDOWN = "letzfuel_countdown"
#: Why the send_notification action sent nothing to a recipient.
REASON_PREVIEW = "preview"
REASON_NO_DEVICES = "no_devices"
REASON_NO_PRICES = "no_prices"
REASON_NO_ANNOUNCEMENT = "no_announcement"
REASON_NO_PRICE_CHANGE = "no_price_change"
REASON_NO_THRESHOLD = "no_threshold"

# What the debug log says about a notification: the kinds without a section of
# their own, the outcomes and the most common reasons.
_KIND_CORRECTION = "correction"
_KIND_REMINDER = "reminder"
_SENT = "sent"
_CLEAR_SENT = "clear sent"
_HELD_BACK = "held back"
_SKIPPED = "skipped"
_SWITCHED_OFF = "switched off"
_NO_MATCH = "no change matches its fuels, direction and minimum change"
_CLEAR = "clear_notification"


def clear(tag: str) -> dict[str, Any]:
    """`notify` service data that removes the notification with ``tag``."""
    return {"message": _CLEAR, "data": {"tag": tag}}


def _log_decision(target: ConfigSubentry, kind: str, outcome: str, why: str) -> None:
    """One debug line about what happened to a recipient's notification.

    The recipient is named by its ID, which the diagnostics list too. Its
    title is usually a person's name, so it stays out, as do the person and
    presence entity, the device IDs, the tap target and the text. A sent line
    names the notify service, which contains the device name.
    """
    _LOGGER.debug(
        "Notification %s for recipient %s: %s (%s)",
        kind,
        target.subentry_id,
        outcome,
        why,
    )


COUNTDOWN_END: Mapping[str, Any] = clear(TAG_COUNTDOWN)


def default_language(hass: HomeAssistant) -> str:
    """Home Assistant's language if there are texts for it, else English."""
    code = (hass.config.language or "en").split("-")[0].lower()
    return code if code in SUPPORTED_LANGUAGES else "en"


def texts(language: str) -> Mapping[str, Any]:
    return TEXTS.get(language, TEXTS["en"])


# -- formatting (pure) --------------------------------------------------------


#: The recommendation states of a new day, before tomorrow's price is known.
_NEW_DAY = (RECOMMENDATION_AWAITING_PRICE, RECOMMENDATION_PRICE_DROPPED)


def reminder_time(section: Mapping[str, Any]) -> time:
    """When the morning reminder of a recommendation section is due."""
    return dt_util.parse_time(
        section.get("reminder_time") or DEFAULT_REMINDER_TIME
    ) or time.fromisoformat(DEFAULT_REMINDER_TIME)


def _money(value: float, t: Mapping[str, Any]) -> str:
    return f"{value:.2f}".replace(".", t["decimal"])


def _price(value: float, decimal: str) -> str:
    return f"{value:.3f}".replace(".", decimal)


def _cents(delta: float, decimal: str) -> str:
    return str(round(abs(delta) * 100, 1)).replace(".", decimal)


def _sign(delta: float) -> str:
    return "+" if delta > 0 else "-"


def _date(iso: str) -> str:
    """YYYY-MM-DD to Luxembourg's DD/MM/YYYY."""
    year, month, day = iso.split("-")
    return f"{day}/{month}/{year}"


def _fuel_name(fuel: str) -> str:
    return fuel.upper()


def _wanted(choice: list[str], primary: FuelType) -> set[str]:
    return {primary.value if f == FUEL_CHOICE_PRIMARY else f for f in choice}


def _passes(section: Mapping[str, Any], delta: float) -> bool:
    direction = section.get("direction", "both")
    if direction == "up" and delta <= 0:
        return False
    if direction == "down" and delta >= 0:
        return False
    return abs(delta) >= float(section.get("min_delta", 0) or 0)


def announced_lines(
    changes: Sequence[Mapping[str, Any]],
    section: Mapping[str, Any],
    primary: FuelType,
    language: str,
) -> list[str]:
    """One line per announced change the target wants to hear about."""
    t = texts(language)
    want = _wanted(section.get("fuels", [FUEL_CHOICE_PRIMARY]), primary)
    lines = []
    for c in changes:
        delta = float(c["delta"])
        if c["fuel"] in want and _passes(section, delta):
            lines.append(
                f"{_fuel_name(c['fuel'])}: {_sign(delta)}{_cents(delta, t['decimal'])}"
                f" ct/L → {_price(float(c['upcoming_price']), t['decimal'])} €/L"
                f" ({_date(c['effective_date'])})"
            )
    return lines


def effective_lines(
    changes: Sequence[Mapping[str, Any]],
    section: Mapping[str, Any],
    primary: FuelType,
    language: str,
) -> list[str]:
    t = texts(language)
    want = _wanted(section.get("fuels", [FUEL_CHOICE_PRIMARY]), primary)
    lines = []
    for c in changes:
        delta = float(c["new_price"]) - float(c["old_price"])
        if c["fuel"] in want and _passes(section, delta):
            lines.append(
                f"{_fuel_name(c['fuel'])}: {_price(float(c['new_price']), t['decimal'])}"
                f" €/L ({_sign(delta)}{_cents(delta, t['decimal'])} ct/L)"
            )
    return lines


def corrected_lines(
    changes: Sequence[Mapping[str, Any]],
    section: Mapping[str, Any],
    primary: FuelType,
    language: str,
) -> list[str]:
    """Corrections only for announcements this target was actually sent."""
    t = texts(language)
    want = _wanted(section.get("fuels", [FUEL_CHOICE_PRIMARY]), primary)
    lines = []
    for c in changes:
        base = float(c["current_price"])
        announced = float(c["announced_price"])
        corrected = float(c["corrected_price"])
        if c["fuel"] not in want or not _passes(section, announced - base):
            continue
        delta = corrected - base
        change = (
            t["no_change"]
            if abs(delta) < 0.0005
            else f"{_sign(delta)}{_cents(delta, t['decimal'])} ct/L"
        )
        lines.append(
            f"{_fuel_name(c['fuel'])}: {_price(corrected, t['decimal'])} €/L ({change})"
            f" {t['instead_of']} {_price(announced, t['decimal'])} €/L"
            f" ({_date(c['effective_date'])})"
        )
    return lines


def payload(tag: str, priority: str, tap: Mapping[str, Any]) -> dict[str, Any]:
    """Companion app `data` for a notification, like the old blueprint's."""
    data: dict[str, Any] = {
        "tag": tag,
        "group": NOTIFY_GROUP,
        "icon_url": BRAND_ICON_URL,
        "push": {"thread-id": NOTIFY_GROUP},
        **tap,
    }
    if priority == PRIORITY_ELEVATED:
        data.update(importance="high", priority="high", ttl=0)
        data["push"]["interruption-level"] = "time-sensitive"
    elif priority == PRIORITY_CRITICAL:
        data.update(channel="alarm_stream", importance="high", priority="high", ttl=0)
        data["push"]["interruption-level"] = "critical"
        data["push"]["sound"] = {"name": "default", "critical": 1, "volume": 1.0}
    return data


def message(
    title: str, lines: list[str], tag: str, priority: str, tap: Mapping[str, Any]
) -> dict[str, Any]:
    """`notify` service data for one notification."""
    return {
        "title": title,
        "message": "\n".join(lines),
        "data": payload(tag, priority, tap),
    }


def threshold_line(fuel: str, price: float, limit: float, t: Mapping[str, Any]) -> str:
    return str(
        t["threshold_message"].format(
            name=FUEL_LABELS[FuelType(fuel)],
            price=_price(price, t["decimal"]),
            target=_price(limit, t["decimal"]),
        )
    )


# -- the notifier ----------------------------------------------------------------


class Notifier:
    """Sends the notifications of every recipient of an entry."""

    def __init__(self, hass: HomeAssistant, coordinator: LuxFuelCoordinator) -> None:
        self.hass = hass
        self.coordinator = coordinator
        entry_id = coordinator.config_entry.entry_id
        self._store: Store[dict[str, Any]] = Store(
            hass, _STORE_VERSION, f"{DOMAIN}.{entry_id}.notifications"
        )
        #: Per target: last recommendation seen, the day of the last morning
        #: reminder, and per fuel whether the price was below the threshold,
        #: with that threshold.
        self._state: dict[str, dict[str, Any]] = {}

    async def async_load(self) -> None:
        self._state = await self._store.async_load() or {}

    @property
    def targets(self) -> list[ConfigSubentry]:
        return [
            sub
            for sub in self.coordinator.config_entry.subentries.values()
            if sub.subentry_type == SUBENTRY_NOTIFICATION
        ]

    # -- entry points --------------------------------------------------------

    async def async_handle_events(
        self,
        announced: list[dict[str, Any]],
        changed: list[dict[str, Any]],
        corrected: list[dict[str, Any]],
    ) -> None:
        """Notify about the price events the coordinator just fired."""
        primary = self.coordinator.primary_fuel
        for target in self.targets:
            data = target.data
            lang = data.get(NOTIFY_LANGUAGE, "en")
            t = texts(lang)
            ann = data.get(NOTIFY_ANNOUNCED, {})
            eff = data.get(NOTIFY_EFFECTIVE, {})
            if changed:
                # The announced price now applies: its notification is stale.
                await self._deliver(target, NOTIFY_ANNOUNCED, clear(TAG_ANNOUNCED))
            # The lines are only built for a type that is on, so an event for
            # a type that is off can't fail the update.
            if announced:
                if not ann.get("enabled"):
                    _log_decision(target, NOTIFY_ANNOUNCED, _SKIPPED, _SWITCHED_OFF)
                elif lines := announced_lines(announced, ann, primary, lang):
                    await self._send(
                        target,
                        NOTIFY_ANNOUNCED,
                        t["announced_title"],
                        lines,
                        TAG_ANNOUNCED,
                        ann,
                        self._fuel_tap(
                            target, lines_fuel(announced, ann, primary), tomorrow=True
                        ),
                    )
                else:
                    _log_decision(target, NOTIFY_ANNOUNCED, _SKIPPED, _NO_MATCH)
            if corrected:
                if not ann.get("enabled"):
                    # Corrections follow the settings of the announced price.
                    why = "announced price is switched off"
                    _log_decision(target, _KIND_CORRECTION, _SKIPPED, why)
                elif lines := corrected_lines(corrected, ann, primary, lang):
                    await self._send(
                        target,
                        _KIND_CORRECTION,
                        t["corrected_title"],
                        lines,
                        TAG_ANNOUNCED,
                        ann,
                        self._fuel_tap(
                            target,
                            lines_fuel(corrected, ann, primary),
                            tomorrow=_is_future(corrected),
                        ),
                    )
                else:
                    _log_decision(target, _KIND_CORRECTION, _SKIPPED, _NO_MATCH)
            if changed:
                if not eff.get("enabled"):
                    _log_decision(target, NOTIFY_EFFECTIVE, _SKIPPED, _SWITCHED_OFF)
                elif lines := effective_lines(changed, eff, primary, lang):
                    await self._send(
                        target,
                        NOTIFY_EFFECTIVE,
                        t["effective_title"],
                        lines,
                        TAG_EFFECTIVE,
                        eff,
                        self._fuel_tap(target, lines_fuel(changed, eff, primary)),
                    )
                else:
                    _log_decision(target, NOTIFY_EFFECTIVE, _SKIPPED, _NO_MATCH)

    async def async_handle_update(self, price_set: PriceSet) -> None:
        """Recommendation, live countdown and threshold after each update."""
        coordinator = self.coordinator
        primary = coordinator.primary_fuel
        recommendation = coordinator.recommendation(price_set)
        known = {target.subentry_id for target in self.targets}
        changed = False
        for stale in set(self._state) - known:
            del self._state[stale]
            changed = True

        for target in self.targets:
            state = self._state.setdefault(target.subentry_id, {})
            previous = state.get("recommendation")
            if previous is None:
                state["recommendation"] = recommendation  # first sight: no alert
                why = "first check, nothing to compare with"
                _log_decision(target, NOTIFY_RECOMMENDATION, _SKIPPED, why)
                changed = True
            elif previous != recommendation:
                await self._recommendation(target, previous, recommendation, price_set)
                state["recommendation"] = recommendation
                changed = True
            changed |= await self._threshold(target, state, price_set, primary)

        if changed:
            await self._store.async_save(self._state)

    @callback
    def async_start(self) -> CALLBACK_TYPE:
        """Check the morning reminders once a minute; returns the unsubscribe."""
        return async_track_time_change(self.hass, self.async_check_reminders, second=0)

    async def async_check_reminders(self, now: datetime | None = None) -> None:
        """Remind once a day, from the set time on, while the price dropped today.

        Only while the recommendation is "price dropped", i.e. until tomorrow's
        price is announced. A time that already passed (restart, new setting)
        still sends that day.
        """
        price_set = self.coordinator.data
        if price_set is None:
            return
        if self.coordinator.recommendation(price_set) != RECOMMENDATION_PRICE_DROPPED:
            return
        local = dt_util.as_local(now or dt_util.now())
        today = local.date().isoformat()
        changed = False
        for target in self.targets:
            rec = target.data.get(NOTIFY_RECOMMENDATION, {})
            if not (rec.get("enabled") and rec.get("reminder")):
                continue
            at = reminder_time(rec)
            if local.time() < at:
                continue
            state = self._state.setdefault(target.subentry_id, {})
            if state.get("reminded") == today:
                continue
            state["reminded"] = today
            changed = True
            t = texts(target.data.get(NOTIFY_LANGUAGE, "en"))
            await self._send(
                target,
                _KIND_REMINDER,
                t["rec_title"],
                self._rec_lines(t, RECOMMENDATION_PRICE_DROPPED, price_set, target),
                TAG_RECOMMENDATION,
                rec,
                self._entity_tap(target, self._rec_entity()),
            )
        if changed:
            await self._store.async_save(self._state)

    async def async_send_now(
        self, kind: str, targets: list[ConfigSubentry], *, preview: bool
    ) -> list[dict[str, Any]]:
        """Send one notification type now, from the current prices.

        Used by the send_notification action. The recipient's language, fuels,
        priority and tap target apply; whether the type is switched on, its
        direction and minimum change, and presence do not. The stored state
        stays untouched, so the regular notifications are not affected.

        Each result says why nothing was sent, if so: ``preview``,
        ``no_devices``, or one of the reasons of :meth:`_compose`. The debug
        log marks these lines as coming from the action.
        """
        results = []
        logged_kind = f"{kind} (action)"
        for target in targets:
            service_data, reason = self._compose(target, kind)
            services = self._services(target)
            if reason is None and not services:
                reason = REASON_NO_DEVICES
            if reason is None and preview:
                reason = REASON_PREVIEW
            if reason is not None:
                _log_decision(target, logged_kind, _SKIPPED, reason)
            elif service_data is not None:
                await self._deliver(target, logged_kind, service_data)
            results.append(
                {
                    "target": target.title,
                    "services": [f"notify.{service}" for service in services],
                    "notification": service_data,
                    "sent": reason is None,
                    "reason": reason,
                }
            )
        return results

    def _compose(
        self, target: ConfigSubentry, kind: str
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Service data of ``kind`` for ``target``, or None and the reason why.

        ``no_prices``: no price data yet; ``no_announcement``: no price
        announced for tomorrow; ``no_price_change``: no previous price to
        compare with; ``no_threshold``: the recipient has no price threshold.
        """
        if kind == SEND_COUNTDOWN_END:
            return dict(COUNTDOWN_END), None
        if kind == NOTIFY_COUNTDOWN:
            return self._countdown(target), None
        price_set = self.coordinator.data
        if price_set is None:
            return None, REASON_NO_PRICES
        data = target.data
        lang = data.get(NOTIFY_LANGUAGE, "en")
        t = texts(lang)
        primary = self.coordinator.primary_fuel
        section = data.get(kind, {})
        priority = section.get("priority", "normal")
        fuels = {"fuels": section.get("fuels", [FUEL_CHOICE_PRIMARY])}

        if kind == NOTIFY_RECOMMENDATION:
            current = self.coordinator.recommendation(price_set)
            return message(
                t["rec_title"],
                self._rec_lines(t, current, price_set, target),
                TAG_RECOMMENDATION,
                priority,
                self._entity_tap(target, self._rec_entity()),
            ), None

        if kind == NOTIFY_THRESHOLD:
            limit = float(section.get("below", 0) or 0)
            if limit <= 0:
                return None, REASON_NO_THRESHOLD
            lines, first = [], None
            for fuel in sorted(_wanted(fuels["fuels"], primary)):
                fp = price_set.prices.get(FuelType(fuel))
                price = self.coordinator.display_price(fp.current) if fp else None
                if price is not None:
                    lines.append(threshold_line(fuel, price, limit, t))
                    first = first or fuel
            if not lines:
                return None, REASON_NO_PRICES
            return message(
                t["threshold_title"],
                lines,
                TAG_THRESHOLD,
                priority,
                self._fuel_tap(target, first),
            ), None

        if kind == NOTIFY_ANNOUNCED:
            changes = [
                {
                    "fuel": fuel.value,
                    "upcoming_price": float(fp.upcoming.price_incl_vat),
                    "delta": float(
                        fp.upcoming.price_incl_vat - fp.current.price_incl_vat
                    ),
                    "effective_date": fp.upcoming.effective_date.isoformat(),
                }
                for fuel, fp in price_set.prices.items()
                if fp.upcoming is not None and fp.has_pending_change
            ]
            lines = announced_lines(changes, fuels, primary, lang)
            title, tag = t["announced_title"], TAG_ANNOUNCED
            empty = REASON_NO_ANNOUNCEMENT
        else:  # NOTIFY_EFFECTIVE
            changes = [
                {
                    "fuel": fuel.value,
                    "old_price": float(fp.previous.price_incl_vat),
                    "new_price": float(fp.current.price_incl_vat),
                }
                for fuel, fp in price_set.prices.items()
                if fp.previous is not None
            ]
            lines = effective_lines(changes, fuels, primary, lang)
            title, tag = t["effective_title"], TAG_EFFECTIVE
            empty = REASON_NO_PRICE_CHANGE
        if not lines:
            return None, empty
        return message(
            title,
            lines,
            tag,
            priority,
            self._fuel_tap(
                target,
                lines_fuel(changes, fuels, primary),
                tomorrow=kind == NOTIFY_ANNOUNCED,
            ),
        ), None

    # -- types -----------------------------------------------------------------

    async def _recommendation(
        self,
        target: ConfigSubentry,
        previous: str,
        current: str,
        price_set: PriceSet | None = None,
    ) -> None:
        data = target.data
        t = texts(data.get(NOTIFY_LANGUAGE, "en"))
        rec = data.get(NOTIFY_RECOMMENDATION, {})
        wanted = current in rec.get("states", [RECOMMENDATION_REFUEL_TODAY]) or (
            rec.get("no_change") and current == RECOMMENDATION_NO_CHANGE
        )
        if not rec.get("enabled"):
            _log_decision(target, NOTIFY_RECOMMENDATION, _SKIPPED, _SWITCHED_OFF)
        elif not wanted:
            why = f"{current} is not selected"
            _log_decision(target, NOTIFY_RECOMMENDATION, _SKIPPED, why)
        else:
            await self._send(
                target,
                NOTIFY_RECOMMENDATION,
                t["rec_title"],
                self._rec_lines(t, current, price_set, target),
                TAG_RECOMMENDATION,
                rec,
                self._entity_tap(target, self._rec_entity()),
            )
        if current in _NEW_DAY and previous not in _NEW_DAY:
            # The new price applies (normally just after midnight): the
            # recommendation for the old one is stale.
            await self._deliver(
                target, NOTIFY_RECOMMENDATION, clear(TAG_RECOMMENDATION)
            )
        if current == RECOMMENDATION_REFUEL_TODAY:
            if not data.get(NOTIFY_COUNTDOWN, {}).get("enabled"):
                _log_decision(target, NOTIFY_COUNTDOWN, _SKIPPED, _SWITCHED_OFF)
            else:
                # The countdown has no priority of its own, so a critical
                # "Refuel today" doesn't take it past Only when home / away.
                await self._send_data(
                    target, NOTIFY_COUNTDOWN, self._countdown(target), PRIORITY_NORMAL
                )
        elif previous == RECOMMENDATION_REFUEL_TODAY:
            # Sent while away too, and after the countdown was switched off:
            # a countdown sent earlier must not stay on the phone.
            await self._deliver(target, NOTIFY_COUNTDOWN, COUNTDOWN_END)

    def _countdown(self, target: ConfigSubentry) -> dict[str, Any]:
        """Live notification counting down to midnight, when today's price ends."""
        t = texts(target.data.get(NOTIFY_LANGUAGE, "en"))
        now = dt_util.now()
        midnight = dt_util.start_of_local_day(now + timedelta(days=1))
        entity_id = self._rec_entity()
        tap = self._entity_tap(target, entity_id)
        if "url" not in tap and entity_id is not None:
            # An iOS Live Activity only follows `url` when tapped, not
            # `entity_id`; this link opens the entity's more-info dialog.
            tap["url"] = f"/?more-info-entity-id={entity_id}"
        return {
            "title": t["rec_title"],
            "message": t["rec_states"][RECOMMENDATION_REFUEL_TODAY],
            "data": {
                "tag": TAG_COUNTDOWN,
                "live_update": True,
                "chronometer": True,
                "when_relative": True,
                "when": int((midnight - now).total_seconds()),
                "notification_icon": "mdi:gas-station",
                **tap,
            },
        }

    async def _threshold(
        self,
        target: ConfigSubentry,
        state: dict[str, Any],
        price_set: PriceSet,
        primary: FuelType,
    ) -> bool:
        """Notify once when a price drops below the target; True if state changed."""
        section = target.data.get(NOTIFY_THRESHOLD, {})
        limit = float(section.get("below", 0) or 0)
        if not section.get("enabled") or limit <= 0:
            if "below" in state:
                state.pop("below")
                state.pop("limit", None)
                return True
            return False
        if state.get("limit") != limit:
            state["limit"], state["below"] = limit, {}
        below_state: dict[str, bool] = state.setdefault("below", {})
        t = texts(target.data.get(NOTIFY_LANGUAGE, "en"))
        changed = False
        for fuel in sorted(
            _wanted(section.get("fuels", [FUEL_CHOICE_PRIMARY]), primary)
        ):
            fp = price_set.prices.get(FuelType(fuel))
            price = self.coordinator.display_price(fp.current) if fp else None
            if price is None:
                continue
            below = price < limit
            was = below_state.get(fuel)
            if was is None or was != below:
                below_state[fuel] = below
                changed = True
            if not below or was is True:
                # Only a crossing notifies. This runs after every fetch, so
                # staying above or below isn't logged.
                continue
            kind = f"{NOTIFY_THRESHOLD} {fuel}"
            if was is None:
                # A new recipient or target the price is already below gets
                # nothing until the price crosses it.
                why = "already below the target at the first check"
                _log_decision(target, kind, _SKIPPED, why)
            else:
                await self._send(
                    target,
                    kind,
                    t["threshold_title"],
                    [threshold_line(fuel, price, limit, t)],
                    TAG_THRESHOLD,
                    section,
                    self._fuel_tap(target, fuel),
                )
        return changed

    def _rec_lines(
        self,
        t: Mapping[str, Any],
        current: str,
        price_set: PriceSet | None = None,
        target: ConfigSubentry | None = None,
    ) -> list[str]:
        """The recommendation and what goes with it.

        What a full tank saves; for "price dropped" today's price and the
        drop; a run of drops; for "wait" when the reminder comes.
        """
        coordinator = self.coordinator
        lines = [t["rec_states"].get(current, current)]
        streak = coordinator.drops_in_a_row(price_set)
        if current == RECOMMENDATION_PRICE_DROPPED:
            prices = price_set or coordinator.data
            primary = coordinator.primary_fuel
            fp = prices.prices.get(primary) if prices else None
            new = coordinator.display_price(fp.current) if fp else None
            old = coordinator.display_price(fp.previous) if fp else None
            if new is not None and old is not None:
                delta = new - old
                lines.append(
                    f"{_fuel_name(primary.value)}: {_price(new, t['decimal'])}"
                    f" €/L ({_sign(delta)}{_cents(delta, t['decimal'])} ct/L)"
                )
                if coordinator.tank_size:
                    saving = round((old - new) * coordinator.tank_size, 2)
                    lines.append(
                        t["rec_saving_dropped"].format(saving=_money(saving, t))
                    )
        else:
            potential = coordinator.potential_saving_full_tank(price_set)
            if potential and current in (
                RECOMMENDATION_REFUEL_TODAY,
                RECOMMENDATION_WAIT,
            ):
                key = (
                    "rec_saving"
                    if current == RECOMMENDATION_REFUEL_TODAY
                    else "rec_saving_wait"
                )
                lines.append(t[key].format(saving=_money(potential, t)))
        if current == RECOMMENDATION_WAIT:
            streak += 1  # tomorrow's drop counts too
        if current in (RECOMMENDATION_WAIT, RECOMMENDATION_PRICE_DROPPED) and (
            streak >= DROP_STREAK_HINT_FROM
        ):
            lines.append(t["rec_streak"].format(count=streak))
        if current == RECOMMENDATION_WAIT and target is not None:
            rec = target.data.get(NOTIFY_RECOMMENDATION, {})
            if rec.get("enabled") and rec.get("reminder"):
                at = reminder_time(rec)
                lines.append(
                    t["rec_remind"].format(time=f"{at.hour:02d}:{at.minute:02d}")
                )
        return lines

    # -- delivery --------------------------------------------------------------

    async def _send(
        self,
        target: ConfigSubentry,
        kind: str,
        title: str,
        lines: list[str],
        tag: str,
        section: Mapping[str, Any],
        tap: Mapping[str, Any],
    ) -> None:
        """Send a notification; ``kind`` names it in the debug log."""
        priority = section.get("priority", "normal")
        await self._send_data(
            target, kind, message(title, lines, tag, priority, tap), priority
        )

    async def _send_data(
        self,
        target: ConfigSubentry,
        kind: str,
        service_data: Mapping[str, Any],
        priority: str,
    ) -> None:
        """Deliver unless Only when home / away holds it back.

        Every notification except the clears goes through this check; the
        send_notification action skips it on purpose.
        """
        if why := self._held_back(target, priority):
            _log_decision(target, kind, _HELD_BACK, why)
            return
        await self._deliver(target, kind, service_data)

    async def _deliver(
        self, target: ConfigSubentry, kind: str, service_data: Mapping[str, Any]
    ) -> None:
        """Send to every device of the recipient; ``kind`` names it in the log."""
        services = self._services(target)
        if not services:
            _log_decision(target, kind, _SKIPPED, "no notify service")
        outcome = _CLEAR_SENT if service_data.get("message") == _CLEAR else _SENT
        for service in services:
            try:
                await self.hass.services.async_call(
                    "notify", service, dict(service_data), blocking=True
                )
            except Exception:  # one phone must not stop the others
                _LOGGER.warning(
                    "Could not send a notification via notify.%s",
                    service,
                    exc_info=True,
                )
            else:
                # The call went through. If the push fails later, the Mobile
                # App integration logs that itself.
                _log_decision(target, kind, outcome, f"notify.{service}")

    def _held_back(self, target: ConfigSubentry, priority: str) -> str | None:
        """Why Only when home / away holds a notification back, or None.

        The reason never names the entity or a zone. It adds that the entity
        is unavailable, unknown or missing, which is the likely cause when
        every notification is held back.
        """
        presence = target.data.get(NOTIFY_PRESENCE, {})
        # Recipients from before the switch had no "enabled": an entity was it.
        if not presence.get("enabled", bool(presence.get("entity"))):
            return None
        entity_id = presence.get("entity") or target.data.get(NOTIFY_PERSON)
        if not entity_id:
            return None
        if priority == PRIORITY_CRITICAL and presence.get("critical_overrides", True):
            return None
        state = self.hass.states.get(entity_id)
        home = state is not None and state.state == STATE_HOME
        only_home = presence.get("mode", "home") == "home"
        if home == only_home:
            return None
        why = "Only when home" if only_home else "Only when away"
        if state is None:
            return f"{why}, presence entity not found"
        if state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return f"{why}, presence entity {state.state}"
        return why

    def _services(self, target: ConfigSubentry) -> list[str]:
        """notify.mobile_app_<slug> for each Companion app device of the recipient.

        The picked devices plus, with a person set, the devices of that
        person's device trackers.
        """
        registry = er.async_get(self.hass)
        services: list[str] = []
        device_ids = list(target.data.get(NOTIFY_DEVICES, []))
        person = self.hass.states.get(target.data.get(NOTIFY_PERSON) or "")
        for tracker in person.attributes.get("device_trackers", []) if person else []:
            if (entry := registry.async_get(tracker)) and entry.device_id:
                device_ids.append(entry.device_id)
        for device_id in dict.fromkeys(device_ids):
            for entry in er.async_entries_for_device(registry, device_id):
                if entry.domain != "notify" or entry.platform != "mobile_app":
                    continue
                if service := self._legacy_service(entry):
                    services.append(service)
        return list(dict.fromkeys(services))

    def _legacy_service(self, entry: er.RegistryEntry) -> str | None:
        """The notify.mobile_app_<slug> service behind a Companion app notify entity.

        mobile_app names that service after the device name the app registered
        with (its config entry data), not after the entity ID: once the device
        or the entity is renamed in Home Assistant, the two no longer match.
        """
        app = self.hass.config_entries.async_get_entry(entry.config_entry_id or "")
        if app is None or not (name := app.data.get("device_name")):
            _LOGGER.warning("No device name found for %s", entry.entity_id)
            return None
        service = slugify(f"mobile_app_{name}")
        if self.hass.services.has_service("notify", service):
            return service
        _LOGGER.warning("notify.%s does not exist", service)
        return None

    # -- tap targets -------------------------------------------------------------

    def _entity_id(self, suffix: str) -> str | None:
        unique_id = f"{self.coordinator.config_entry.entry_id}_{suffix}"
        return er.async_get(self.hass).async_get_entity_id("sensor", DOMAIN, unique_id)

    def _rec_entity(self) -> str | None:
        return self._entity_id("refuel_recommendation")

    def _entity_tap(
        self, target: ConfigSubentry, entity_id: str | None
    ) -> dict[str, str]:
        path = (target.data.get(NOTIFY_TAP_PATH) or "").strip()
        if path:
            return {"url": path, "clickAction": path}
        if entity_id is None:
            return {}
        return {"entity_id": entity_id, "clickAction": f"entityId:{entity_id}"}

    def _fuel_tap(
        self, target: ConfigSubentry, fuel: str | None, *, tomorrow: bool = False
    ) -> dict[str, str]:
        """The fuel's price sensor; tomorrow's price for an announced price."""
        entity_id = None
        if fuel and tomorrow:
            entity_id = self._entity_id(f"{fuel}_price_tomorrow")
        if fuel and entity_id is None:
            entity_id = self._entity_id(f"{fuel}_price")
        return self._entity_tap(target, entity_id or self._rec_entity())


def _is_future(changes: Sequence[Mapping[str, Any]]) -> bool:
    """Whether the changes are about a day after today (still "tomorrow")."""
    today = dt_util.now().date().isoformat()
    return any(str(c.get("effective_date", "")) > today for c in changes)


def lines_fuel(
    changes: Sequence[Mapping[str, Any]], section: Mapping[str, Any], primary: FuelType
) -> str | None:
    """The first fuel of ``changes`` the section selects (for the tap target)."""
    want = _wanted(section.get("fuels", [FUEL_CHOICE_PRIMARY]), primary)
    return next((c["fuel"] for c in changes if c["fuel"] in want), None)
