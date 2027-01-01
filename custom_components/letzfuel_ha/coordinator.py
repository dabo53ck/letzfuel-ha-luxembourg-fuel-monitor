"""DataUpdateCoordinator for the LëtzFuel HA."""

from __future__ import annotations

import hashlib
import logging
import random
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, overload

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HomeAssistant,
    callback,
)
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import (
    async_track_point_in_time,
    async_track_state_change_event,
    async_track_time_change,
)
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .analytics import drops_in_a_row, refuel_recommendation
from .const import (
    ANNOUNCE_FALLBACK_FROM,
    ANNOUNCE_FEED_BROKEN_ISSUE_DAYS,
    CONF_CURRENT_LEVEL,
    CONF_LEVEL_ENTITY,
    CONF_LEVEL_SOURCE,
    CONF_PRIMARY_FUEL,
    CONF_PROVIDER,
    CONF_TANK_SIZE,
    CONF_TRACKED_FUELS,
    DEFAULT_EVENING_CHECK_TIME,
    DEFAULT_PRICE_DISPLAY,
    DEFAULT_PRIMARY_FUEL,
    DEFAULT_PROVIDER,
    DEFAULT_RECOMMENDATION_MIN_DELTA,
    DEFAULT_TRACKED_FUELS,
    DEFAULT_TREND_WINDOW_DAYS,
    DOMAIN,
    EVENING_RETRY_STEP_MINUTES,
    EVENING_RETRY_WINDOW_MINUTES,
    EVENT_PRICE_CHANGE_ANNOUNCED,
    EVENT_PRICE_CHANGE_CORRECTED,
    EVENT_PRICE_CHANGED,
    ISSUE_ANNOUNCEMENTS_UNAVAILABLE,
    ISSUE_PARSE_ERROR,
    ISSUE_SOURCE_OUTDATED,
    ISSUE_SOURCE_UNAVAILABLE,
    ISSUE_STALE_DATA,
    LATE_EVENING_POLL_MINUTES,
    LEVEL_SOURCE_ENTITY,
    LEVEL_SOURCE_MANUAL,
    MIDNIGHT_REFRESH_TIME,
    OPT_ANNOUNCEMENTS_ENABLED,
    OPT_EVENING_CHECK_TIME,
    OPT_PRICE_DISPLAY,
    OPT_RECOMMENDATION_MIN_DELTA,
    OPT_TREND_WINDOW_DAYS,
    PRICE_DISPLAY_EXCL,
    RECENT_HISTORY_DAYS,
    SCHEDULE_JITTER_MAX_SECONDS,
    SOURCE_UNAVAILABLE_ISSUE_HOURS,
    STALE_AFTER_DAYS,
    UPDATE_INTERVAL_HOURS,
    VAT_DIVISOR,
)
from .helpers import option_value
from .models import FuelPrices, FuelType, PricePoint, PriceSet
from .notifications import Notifier
from .providers import (
    FuelProvider,
    ProviderConnectionError,
    ProviderParseError,
    build_price_set,
    get_provider,
)
from .providers.announcements import (
    AnnouncementResult,
    AnnouncementSource,
    current_points,
    matches_provider,
    merge_announced,
    split_plausible,
)
from .providers.backup_feed import BackupFeedAnnouncements
from .providers.guichet_lu import GuichetLuProvider, GuichetSet
from .providers.live_sheet import LiveSheetAnnouncements

_LOGGER = logging.getLogger(__name__)
_STORE_VERSION = 1
#: Keys of the prices store that hold when a current problem started. Kept
#: there, next to the rows, so a restart or a reload doesn't start the count
#: for a repair issue again.
_SAVED_SOURCE_FAILING = "failing_since"
_SAVED_FEED_BROKEN = "announcement_feed_broken_since"
_SAVED_STARTS = (_SAVED_SOURCE_FAILING, _SAVED_FEED_BROKEN)

type LuxFuelConfigEntry = ConfigEntry[LuxFuelCoordinator]


class LuxFuelCoordinator(DataUpdateCoordinator[PriceSet | None]):
    """Polls the fuel price provider and drives change detection."""

    config_entry: LuxFuelConfigEntry

    def __init__(self, hass: HomeAssistant, entry: LuxFuelConfigEntry) -> None:
        """Set up the coordinator for a config entry."""
        session = async_get_clientsession(hass)
        self.provider = get_provider(
            entry.data.get(CONF_PROVIDER, DEFAULT_PROVIDER), session
        )
        #: Supplies the announced next-day price earlier than the provider does.
        self._primary_source: AnnouncementSource = LiveSheetAnnouncements(session)
        #: Only asked while the primary feed is unusable (error / inconsistent).
        self._fallback_source: AnnouncementSource = BackupFeedAnnouncements(session)
        #: Official prices from another page, asked while the provider fails
        #: or is outdated, and once a day to check that it is up to date.
        self.price_fallback = GuichetLuProvider(session)
        #: Name of the page the current prices came from while the provider
        #: fails or is outdated (None while it is fine, or when the saved rows
        #: are used).
        self.fallback_source: str | None = None
        self._price_fallback_warned = False
        #: Compare the provider with guichet.lu on the next refresh (set at
        #: start, after midnight and during an outage).
        self._check_due = True
        #: The provider's newest day while it misses newer prices, else None.
        self.provider_outdated_newest: date | None = None
        #: When the primary feed became unusable (None while it is healthy or
        #: not asked). Saved, so a restart doesn't start the count again.
        self.primary_broken_since: datetime | None = None
        #: The official prices by (fuel, effective date): the provider's,
        #: guichet.lu's while it stands in, and the saved ones. Announcements
        #: are later checked (and corrected) against them.
        self._official: dict[tuple[FuelType, date], Decimal] = {}
        self._source_warned: set[str] = set()
        self._conflicts_warned: set[tuple[str, str, str, str]] = set()
        #: Last outcome per announcement source (exposed in diagnostics).
        self.announcement_status: dict[str, dict[str, Any]] = {}
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(hours=UPDATE_INTERVAL_HOURS),
            config_entry=entry,
        )
        self._store: Store[dict[str, Any]] = Store(
            hass, _STORE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )
        self._last_seen: dict[str, Any] = {}
        #: The provider's last fetched rows, kept so an outage of the provider
        #: (or a restart during one) doesn't take the prices away. Also holds
        #: the starts of the current problems (see _SAVED_STARTS).
        self._prices_store: Store[dict[str, Any]] = Store(
            hass, _STORE_VERSION, f"{DOMAIN}.{entry.entry_id}.prices"
        )
        self._cache: tuple[datetime, list[PricePoint]] | None = None
        self._cache_saved: dict[str, Any] | None = None
        #: True while ``_cache`` holds only the last prices seen (see
        #: ``_cache_from_last_seen``): they may include announced prices, so
        #: they don't count as newer than the provider's.
        self._cache_from_seen = False
        #: When the provider started failing or being outdated (None while it
        #: is fine). Saved, so a restart doesn't start the count again.
        self.source_failing_since: datetime | None = None
        #: The repair issue the current problem was last logged for.
        self._source_problem_logged: str | None = None
        self._evening_unsub: CALLBACK_TYPE | None = None
        self._retry_unsubs: list[CALLBACK_TYPE] = []
        self._late_poll_unsub: CALLBACK_TYPE | None = None
        self._late_poll_deadline: datetime | None = None
        #: Fixed per-install offset for the evening and midnight refreshes.
        self.schedule_jitter = timedelta(
            seconds=_install_jitter_seconds(entry.entry_id)
        )
        self._midnight_unsub: CALLBACK_TYPE | None = None
        self._level_entity_unsub: CALLBACK_TYPE | None = None
        #: Live fuel level (%) set via the number entity; overrides the option.
        self.manual_fuel_level: float | None = None
        #: Sends the built-in notifications of every recipient.
        self.notifier = Notifier(hass, self)
        self._unsub_reminders: CALLBACK_TYPE | None = None
        #: (data, options) at setup; set in __init__.py, decides about reloads.
        self.settings_snapshot: tuple[dict[str, Any], dict[str, Any]] = ({}, {})

    # -- lifecycle ---------------------------------------------------------

    async def _async_setup(self) -> None:
        """Load persisted change-detection state before the first refresh."""
        self._last_seen = await self._store.async_load() or {}
        self._cache_saved = await self._prices_store.async_load()
        self._cache = _cache_from_store(self._cache_saved)
        if self._cache is None:
            self._cache = _cache_from_last_seen(self._last_seen)
            self._cache_from_seen = self._cache is not None
        saved = self._cache_saved or {}
        self.source_failing_since = _saved_time(saved, _SAVED_SOURCE_FAILING)
        self.primary_broken_since = _saved_time(saved, _SAVED_FEED_BROKEN)
        await self.notifier.async_load()

    async def async_shutdown(self) -> None:
        """Cancel scheduled callbacks on unload."""
        self._teardown_evening_schedule()
        self._teardown_midnight_schedule()
        self._teardown_level_entity_tracking()
        if self._unsub_reminders is not None:
            self._unsub_reminders()
            self._unsub_reminders = None
        await super().async_shutdown()

    @callback
    def async_setup_reminders(self) -> None:
        """Check the morning reminders of the recipients once a minute."""
        if self._unsub_reminders is None:
            self._unsub_reminders = self.notifier.async_start()

    # -- polling ---------------------------------------------------------------

    async def _async_update_data(self) -> PriceSet:
        """Fetch prices, fold in the announcement, and run change detection."""
        fetched, cached_at = await self._async_get_history()
        self._official = {(p.fuel, p.effective_date): p.price_incl_vat for p in fetched}
        history = await self._async_merge_announcements(fetched)
        price_set = build_price_set(history, self.tracked_fuels, self.price_source)
        if cached_at is None:
            await self._async_save_cache(fetched, price_set.fetched_at)
        else:
            price_set = replace(price_set, fetched_at=cached_at)
        self._async_check_stale(price_set)
        await self._async_detect_changes(price_set)
        await self.notifier.async_handle_update(price_set)
        return price_set

    @property
    def price_source(self) -> FuelProvider:
        """The source named for the current prices (``source`` attribute and
        events): guichet.lu while it stands in, else the provider, also while
        the saved prices are used."""
        return self.price_fallback if self.fallback_source else self.provider

    @property
    def using_cached_prices(self) -> bool:
        """True while the saved prices are used (the provider fails or is
        outdated, and guichet.lu fails as well)."""
        return self.source_failing_since is not None and self.fallback_source is None

    async def _async_get_history(self) -> tuple[list[PricePoint], datetime | None]:
        """The provider's rows; else guichet.lu's or the saved ones.

        While the provider fails, guichet.lu's current set is added to the
        saved rows and handled like a fresh fetch (and saved in turn). The
        same happens while the provider answers but misses newer prices
        (outdated), on top of its own rows. If guichet.lu fails too, the saved
        rows are used. While the provider is fine, a saved row for tomorrow
        that it doesn't list yet stays (see _with_saved_tomorrow). The
        second value is when the returned rows were fetched if they come from
        the cache, None for a fresh fetch. With neither source nor saved rows,
        setup retries.
        """
        try:
            history = await self.provider.async_get_history()
        except (ProviderParseError, ProviderConnectionError) as err:
            if isinstance(err, ProviderParseError):
                self._async_raise_issue(ISSUE_PARSE_ERROR, {"error": str(err)})
            return await self._async_use_fallback(err)

        self._async_clear_issue(ISSUE_PARSE_ERROR)
        found = await self._async_find_newer_prices(history)
        if found is not None:
            return await self._async_use_newer_prices(history, *found)

        self.fallback_source = None
        self.provider_outdated_newest = None
        if self.source_failing_since is not None:
            _LOGGER.info("%s answers with current prices again", self.provider.name)
            self.source_failing_since = None
            self._source_problem_logged = None
            self._price_fallback_warned = False
            await self._async_save_starts()
        self._async_clear_issue(ISSUE_SOURCE_UNAVAILABLE)
        self._async_clear_issue(ISSUE_SOURCE_OUTDATED)
        return self._with_saved_tomorrow(history), None

    def _with_saved_tomorrow(self, history: list[PricePoint]) -> list[PricePoint]:
        """The provider's rows plus the saved rows for tomorrow.

        guichet.lu shows tomorrow's prices from about noon, the provider
        usually only late in the evening. Saved from an outage (or while the
        provider was outdated), they stay until the provider lists that day,
        so tomorrow's price doesn't go away and isn't announced a second time.
        The provider's own rows win on the same day. Prices are published the
        day before, so a saved row further ahead has a wrong date and goes.
        """
        if self._cache is None or self._cache_from_seen:
            return history
        tomorrow = dt_util.now().date() + timedelta(days=1)
        ahead = [p for p in self._cache[1] if p.effective_date == tomorrow]
        return _with_fallback(ahead, history) if ahead else history

    async def _async_use_fallback(
        self, err: Exception
    ) -> tuple[list[PricePoint], datetime | None]:
        """While the provider fails: guichet.lu's set, or the saved rows."""
        # Once the provider answers again, check that it is up to date.
        self._check_due = True
        self.provider_outdated_newest = None
        found = await self._async_guichet_set()
        if found is None and self._cache is None:
            raise UpdateFailed(f"{self.provider.name}: {err}") from err
        await self._async_start_outage()
        self.fallback_source = self.price_fallback.name if found is not None else None
        self._async_source_problem(ISSUE_SOURCE_UNAVAILABLE, str(err), {})
        saved = self._cache[1] if self._cache else []
        if found is not None:
            today = dt_util.now().date()
            return _with_fallback(saved, _fallback_rows(saved, found, today)), None
        assert self._cache is not None
        return list(saved), self._cache[0]

    async def _async_find_newer_prices(
        self, history: list[PricePoint]
    ) -> tuple[date, GuichetSet | None] | None:
        """Whether the provider misses prices in force today; None if not.

        Two signs: the saved rows (guichet.lu's from an outage, or the
        provider's own from before) hold a newer price than the provider; or,
        once a day while the provider has no row for today, guichet.lu does.
        The same price on a later day is no sign: a new set can change other
        products only. Returns the provider's newest day and guichet.lu's set
        if it was fetched.
        """
        today = dt_util.now().date()
        newest = max((p.effective_date for p in history), default=today)
        check, self._check_due = self._check_due, False
        if (
            self._cache is not None
            and not self._cache_from_seen
            and _missed_changes(history, self._cache[1], today)
        ):
            return newest, None
        if not check or newest >= today:
            return None
        found = await self._async_guichet_set(checking=True)
        if found is None or not _guichet_is_newer(history, found, today):
            return None
        return newest, found

    async def _async_use_newer_prices(
        self, history: list[PricePoint], newest: date, found: GuichetSet | None
    ) -> tuple[list[PricePoint], datetime | None]:
        """While the provider is outdated: add the newer prices to its rows.

        Its own rows stay (they still give the prices before); the saved rows
        add the newer days, and guichet.lu's set, fetched here if needed, wins
        on its day. If guichet.lu fails, the result counts as saved prices.
        """
        self.provider_outdated_newest = newest
        if found is None:
            found = await self._async_guichet_set()
        await self._async_start_outage()
        self.fallback_source = self.price_fallback.name if found is not None else None
        self._async_source_problem(
            ISSUE_SOURCE_OUTDATED,
            f"its newest prices are from {newest.isoformat()}",
            {"newest": newest.isoformat()},
        )
        known = _with_fallback(self._cache[1] if self._cache else [], history)
        if found is not None:
            today = dt_util.now().date()
            return _with_fallback(known, _fallback_rows(known, found, today)), None
        # Without guichet.lu the newer prices come from the saved rows, so
        # there are some.
        assert self._cache is not None
        return known, self._cache[0]

    async def _async_start_outage(self) -> None:
        """Note when the provider stopped being usable (once per outage)."""
        if self.source_failing_since is None:
            self.source_failing_since = dt_util.utcnow()
            await self._async_save_starts()

    async def _async_guichet_set(self, *, checking: bool = False) -> GuichetSet | None:
        """guichet.lu's current set, or None if it can't be read.

        ``checking``: only asked to check the provider, which is fine
        meanwhile, so a failure is no news worth a warning.
        """
        try:
            return await self.price_fallback.async_get_set()
        except (ProviderParseError, ProviderConnectionError) as err:
            # guichet.lu's errors name the site themselves.
            if checking:
                _LOGGER.debug(
                    "%s; can't check whether %s is up to date",
                    err,
                    self.provider.name,
                )
            elif not self._price_fallback_warned:
                self._price_fallback_warned = True
                _LOGGER.warning("%s; no current prices from there either", err)
            return None

    @callback
    def _async_source_problem(
        self, issue_id: str, reason: str, placeholders: dict[str, str]
    ) -> None:
        """Log the problem once; raise its repair issue once it has lasted long.

        ``issue_id`` is ISSUE_SOURCE_UNAVAILABLE or ISSUE_SOURCE_OUTDATED;
        the other one is cleared, as it no longer says what is wrong.
        """
        assert self.source_failing_since is not None
        if self._source_problem_logged != issue_id:
            self._source_problem_logged = issue_id
            _LOGGER.warning(
                "%s%s: %s; using %s",
                self.provider.name,
                " is outdated" if issue_id == ISSUE_SOURCE_OUTDATED else "",
                reason,
                f"the prices from {self.fallback_source}"
                if self.fallback_source
                else "the prices fetched at "
                + (self._cache[0].isoformat() if self._cache else "an unknown time"),
            )
        self._async_clear_issue(
            ISSUE_SOURCE_UNAVAILABLE
            if issue_id == ISSUE_SOURCE_OUTDATED
            else ISSUE_SOURCE_OUTDATED
        )
        if dt_util.utcnow() - self.source_failing_since >= timedelta(
            hours=SOURCE_UNAVAILABLE_ISSUE_HOURS
        ):
            since = dt_util.as_local(self.source_failing_since)
            self._async_raise_issue(
                issue_id, {"since": since.strftime("%Y-%m-%d %H:%M"), **placeholders}
            )

    def _starts(self) -> dict[str, str]:
        """When the current problems started, as kept in the prices store."""
        starts = {
            _SAVED_SOURCE_FAILING: self.source_failing_since,
            _SAVED_FEED_BROKEN: self.primary_broken_since,
        }
        return {
            key: when.isoformat() for key, when in starts.items() if when is not None
        }

    async def _async_save_starts(self) -> None:
        """Keep the starts next to the saved rows; drop those that are over.

        Only written when one changed, so a call on every poll costs nothing.
        """
        before = self._cache_saved or {}
        saved = {k: v for k, v in before.items() if k not in _SAVED_STARTS}
        saved.update(self._starts())
        if saved == before:
            return
        self._cache_saved = saved or None
        if saved:
            await self._prices_store.async_save(saved)
        else:
            await self._prices_store.async_remove()

    async def _async_save_cache(
        self, history: list[PricePoint], fetched_at: datetime
    ) -> None:
        """Keep the recent rows; enough for the trend and the change sensors."""
        cutoff = dt_util.now().date() - timedelta(days=RECENT_HISTORY_DAYS)
        points = sorted(
            (p for p in history if p.effective_date >= cutoff),
            key=lambda p: (p.effective_date, p.fuel.value),
        )
        self._cache = (fetched_at, points)
        self._cache_from_seen = False
        rows = [
            [
                p.effective_date.isoformat(),
                p.fuel.value,
                str(p.price_incl_vat),
                str(p.price_excl_vat),
            ]
            for p in points
        ]
        # The evening polls run every few minutes: only write when the rows
        # change. The fetch time on disk is then that of the last change,
        # close enough for a fallback.
        if self._cache_saved and self._cache_saved.get("points") == rows:
            return
        # Rows from guichet.lu while the provider fails or is outdated, or
        # new rows while the announcement feed is down: keep the starts.
        self._cache_saved = {
            "fetched_at": fetched_at.isoformat(),
            "points": rows,
            **self._starts(),
        }
        await self._prices_store.async_save(self._cache_saved)

    async def _async_merge_announcements(
        self, history: list[PricePoint]
    ) -> list[PricePoint]:
        """Fold the announced next-day prices into ``history`` (best effort).

        The provider usually lists the next day's row only late in the evening,
        so without this the ``upcoming`` price -- and the pending-change binary
        sensor, the ``price_tomorrow`` sensor, the refuel recommendation and the
        announced event -- would come too late.

        Order of trust, highest first: the official rows (the provider's,
        guichet.lu's while it stands in, or the saved ones); a price already
        announced for that day (the "leader", so a later, different value from
        a feed can't flip it -- only an official row can, see the correction
        event); the primary feed; the fallback feed, which is only asked while
        the primary feed is unusable (unreachable, unreadable, or disagreeing
        with today's prices) or, from ANNOUNCE_FALLBACK_FROM, still has nothing
        for tomorrow; then always after the primary has answered.
        Implausible values are dropped, and so is a fallback set without any
        change: the fallback can list tomorrow's date before the new prices,
        so the evening polls go on until a change or midnight.
        """
        if not option_value(self.config_entry, OPT_ANNOUNCEMENTS_ENABLED, True):
            self.announcement_status = {}
            # The feed isn't asked, so there is no outage to count. A start
            # left on disk would raise the issue at once when announcements
            # are turned on again.
            await self._async_set_primary_healthy()
            return history

        today = dt_util.now().date()
        current = current_points(history, today)
        base = {fuel: point.price_incl_vat for fuel, point in current.items()}
        batches: list[tuple[str, list[PricePoint]]] = [
            ("announced", self._leader_points(today))
        ]

        primary = self._primary_source
        result = await self._async_fetch_announcements(primary, today)
        if result is not None and not matches_provider(result.rows, current):
            self._set_source_status(
                primary.key, "inconsistent", latest_date=result.latest_date
            )
            _LOGGER.debug(
                "Announcement source %s disagrees with %s on today's price",
                primary.key,
                "the saved prices"
                if self.using_cached_prices
                else self.price_source.name,
            )
            result = None

        fallback = self._fallback_source
        if result is not None:
            await self._async_set_primary_healthy()
            _, kept = self._accept(primary, result, base, today)
            batches.append((primary.key, kept))
            ask_fallback = (
                not kept
                and not batches[0][1]
                and not any(point.effective_date > today for point in history)
                and _fallback_due()
            )
            if not ask_fallback:
                self.announcement_status[fallback.key] = {"outcome": "standby"}
        else:
            await self._async_set_primary_broken()
            ask_fallback = True
        if ask_fallback:
            fb_result = await self._async_fetch_announcements(fallback, today)
            if fb_result is not None:
                fb_key, kept = self._accept(fallback, fb_result, base, today)
                if (
                    kept
                    and not batches[0][1]
                    and all(base.get(p.fuel) == p.price_incl_vat for p in kept)
                ):
                    self._set_source_status(
                        fb_key, "unchanged", latest_date=fb_result.latest_date
                    )
                    _LOGGER.debug(
                        "Announcement source %s has today's prices for tomorrow; "
                        "asking again later",
                        fb_key,
                    )
                    kept = []
                batches.append((fb_key, kept))

        merged, conflicts = merge_announced(history, batches)
        for conflict in conflicts:
            key = (
                conflict.fuel.value,
                conflict.effective_date.isoformat(),
                str(conflict.ignored),
                conflict.ignored_source,
            )
            if key in self._conflicts_warned:
                continue
            self._conflicts_warned.add(key)
            _LOGGER.warning(
                "Conflicting announced %s price for %s: kept %s, ignored %s from %s",
                conflict.fuel.value,
                conflict.effective_date,
                conflict.kept,
                conflict.ignored,
                conflict.ignored_source,
            )
        return merged

    def _accept(
        self,
        source: AnnouncementSource,
        result: AnnouncementResult,
        base: dict[FuelType, Decimal],
        today: date,
    ) -> tuple[str, list[PricePoint]]:
        """Filter a source's points, record its status, return its batch."""
        kept, rejected = split_plausible(result.points, base, today)
        if kept:
            outcome = "announced"
        elif rejected:
            outcome = "implausible"
        else:
            outcome = "nothing_future"
        self._set_source_status(
            source.key, outcome, latest_date=result.latest_date, rejected=rejected
        )
        _LOGGER.debug(
            "Announcement source %s: latest date %s, %d future price(s), %d rejected",
            source.key,
            result.latest_date,
            len(kept),
            len(rejected),
        )
        if rejected:
            _LOGGER.debug("Rejected as implausible (%s): %s", source.key, rejected)
        return source.key, kept

    def _leader_points(self, today: date) -> list[PricePoint]:
        """Prices already announced for a future day (they stay put)."""
        points: list[PricePoint] = []
        for key, seen in self._last_seen.items():
            raw_date, raw_price = (
                seen.get("announced_date"),
                seen.get("announced_price"),
            )
            if not raw_date or raw_price is None:
                continue
            try:
                day, fuel = date.fromisoformat(raw_date), FuelType(key)
                incl = Decimal(str(raw_price))
            except ValueError, ArithmeticError:
                continue
            if day > today:
                points.append(
                    PricePoint(
                        effective_date=day,
                        fuel=fuel,
                        price_incl_vat=incl,
                        price_excl_vat=(incl / VAT_DIVISOR).quantize(Decimal("0.0001")),
                    )
                )
        return points

    async def _async_set_primary_healthy(self) -> None:
        self.primary_broken_since = None
        self._async_clear_issue(ISSUE_ANNOUNCEMENTS_UNAVAILABLE)
        await self._async_save_starts()

    async def _async_set_primary_broken(self) -> None:
        now = dt_util.utcnow()
        if self.primary_broken_since is None:
            self.primary_broken_since = now
            await self._async_save_starts()
        days = (now - self.primary_broken_since).days
        if days >= ANNOUNCE_FEED_BROKEN_ISSUE_DAYS:
            self._async_raise_issue(
                ISSUE_ANNOUNCEMENTS_UNAVAILABLE, {"days": str(days)}
            )

    async def _async_fetch_announcements(
        self, source: AnnouncementSource, today: date
    ) -> AnnouncementResult | None:
        """Fetch one source; log a failure once, return None instead of raising."""
        try:
            result = await source.async_fetch(today)
        except Exception as err:  # optional source: must fail soft, whatever broke
            self._set_source_status(source.key, "error", error=str(err))
            if source.key not in self._source_warned:
                _LOGGER.warning(
                    "Announcement source %s unavailable: %s", source.key, err
                )
                self._source_warned.add(source.key)
            return None
        if source.key in self._source_warned:
            _LOGGER.info("Announcement source %s recovered", source.key)
            self._source_warned.discard(source.key)
        return result

    def _set_source_status(
        self,
        key: str,
        outcome: str,
        *,
        latest_date: date | None = None,
        rejected: list[PricePoint] | None = None,
        error: str | None = None,
    ) -> None:
        self.announcement_status[key] = {
            "fetched_at": dt_util.utcnow().isoformat(),
            "outcome": outcome,
            "latest_date": latest_date.isoformat() if latest_date else None,
            "rejected": len(rejected or []),
            "error": error,
        }

    # -- change detection & events ------------------------------------------

    async def _async_detect_changes(self, price_set: PriceSet) -> None:
        """Fire announced / changed / corrected events and persist a snapshot.

        An announced price is remembered per fuel until the official price for
        that day is known (from the provider or guichet.lu, also as a saved
        row). If the two differ, a *corrected* event
        tells whoever acted on the announcement -- whether the official price
        arrives the same evening or only after midnight.
        """
        today = dt_util.now().date()
        snapshot: dict[str, Any] = {}
        announced: list[dict[str, Any]] = []
        changed: list[dict[str, Any]] = []
        corrected: list[dict[str, Any]] = []

        for fuel, fp in price_set.prices.items():
            key = fuel.value
            prev = self._last_seen.get(key, {})
            cur_date = fp.current.effective_date.isoformat()
            up_date = fp.upcoming.effective_date.isoformat() if fp.upcoming else None
            up_price = str(fp.upcoming.price_incl_vat) if fp.upcoming else None

            old_price = _as_float(prev.get("current_price"))
            new_price = float(fp.current.price_incl_vat)
            if (
                prev.get("current_date")
                and prev["current_date"] != cur_date
                and old_price != new_price
            ):
                changed.append(
                    {
                        "fuel": key,
                        "old_price": old_price,
                        "new_price": new_price,
                        "effective_date": cur_date,
                    }
                )

            # -- resolve an earlier announcement against the official price --
            ann_date = prev.get("announced_date")
            ann_price = prev.get("announced_price")
            ann_base = prev.get("announced_base")
            resolved = None
            if ann_date and ann_price is not None:
                day = date.fromisoformat(ann_date)
                official = self._official.get((fuel, day))
                if official is not None:
                    if float(official) != float(ann_price):
                        base = _as_float(ann_base)
                        if base is None:
                            base = new_price
                        delta = round(float(official) - base, 4)
                        corrected.append(
                            {
                                "fuel": key,
                                "effective_date": ann_date,
                                "announced_price": float(ann_price),
                                "corrected_price": float(official),
                                "current_price": base,
                                "delta": delta,
                                "direction": "up"
                                if delta > 0
                                else "down"
                                if delta < 0
                                else "none",
                            }
                        )
                    resolved, ann_date, ann_price, ann_base = ann_date, None, None, None
                elif day < today - timedelta(days=2):
                    ann_date, ann_price, ann_base = None, None, None

            # -- announce a new next-day change (once per day and value) --
            if (
                fp.upcoming is not None
                and fp.has_pending_change
                and up_date not in (ann_date, resolved)
            ):
                seen_this = (
                    prev.get("upcoming_date") == up_date
                    and prev.get("upcoming_price") == up_price
                )
                if not seen_this:
                    change = fp.upcoming.price_incl_vat - fp.current.price_incl_vat
                    announced.append(
                        {
                            "fuel": key,
                            "current_price": float(fp.current.price_incl_vat),
                            "upcoming_price": float(fp.upcoming.price_incl_vat),
                            "delta": round(float(change), 4),
                            "direction": "up" if change > 0 else "down",
                            "effective_date": up_date,
                        }
                    )
                    ann_date = up_date
                    ann_price = up_price
                    ann_base = str(fp.current.price_incl_vat)

            snapshot[key] = {
                "current_date": cur_date,
                "current_price": str(fp.current.price_incl_vat),
                "upcoming_date": up_date,
                "upcoming_price": up_price,
                "announced_date": ann_date,
                "announced_price": ann_price,
                "announced_base": ann_base,
            }

        for event_type, changes in (
            (EVENT_PRICE_CHANGE_ANNOUNCED, announced),
            (EVENT_PRICE_CHANGED, changed),
            (EVENT_PRICE_CHANGE_CORRECTED, corrected),
        ):
            if changes:
                _LOGGER.debug("Firing %s: %s", event_type, changes)
                self.hass.bus.async_fire(
                    event_type,
                    {"provider": price_set.provider_name, "changes": changes},
                )

        if snapshot != self._last_seen:
            self._last_seen = snapshot
            await self._store.async_save(snapshot)

        if announced or changed or corrected:
            await self.notifier.async_handle_events(announced, changed, corrected)

    def _async_check_stale(self, price_set: PriceSet) -> None:
        """Raise/clear a repair issue when the newest price is very old."""
        if not price_set.prices:
            return
        newest = max(fp.current.effective_date for fp in price_set.prices.values())
        age_days = (dt_util.now().date() - newest).days
        if age_days > STALE_AFTER_DAYS:
            self._async_raise_issue(ISSUE_STALE_DATA, {"age_days": str(age_days)})
        else:
            self._async_clear_issue(ISSUE_STALE_DATA)

    # -- evening schedule --------------------------------------------------

    @callback
    def async_setup_evening_schedule(self) -> None:
        """(Re)arm the evening refresh that catches the government publication."""
        self._teardown_evening_schedule()
        parsed = dt_util.parse_time(
            option_value(
                self.config_entry, OPT_EVENING_CHECK_TIME, DEFAULT_EVENING_CHECK_TIME
            )
        ) or time(18, 0)
        at = _shift(parsed, self.schedule_jitter)
        self._evening_unsub = async_track_time_change(
            self.hass,
            self._async_evening_trigger,
            hour=at.hour,
            minute=at.minute,
            second=at.second,
        )
        # Set up (or restarted) after the evening check already ran today:
        # don't wait until tomorrow, keep polling for the rest of the evening.
        now = dt_util.now()
        if now.time() >= parsed and not self._has_upcoming():
            self._late_poll_deadline = _next_midnight(now)
            self._schedule_late_poll(now)

    @callback
    def _teardown_evening_schedule(self) -> None:
        if self._evening_unsub is not None:
            self._evening_unsub()
            self._evening_unsub = None
        for unsub in self._retry_unsubs:
            unsub()
        self._retry_unsubs.clear()
        self._cancel_late_poll()

    async def _async_evening_trigger(self, now: datetime) -> None:
        """Refresh at the configured time, then schedule the retry offsets."""
        # Yesterday's retries have all long since fired (safe one-shots) by
        # the time this runs again a day later -- reset instead of letting
        # fired-and-forgotten unsub refs pile up for the life of the entry.
        self._retry_unsubs.clear()
        self._cancel_late_poll()
        await self.async_refresh()
        if self._has_upcoming():
            return  # tomorrow's price is already known, changed or not
        offsets = self._evening_retry_offsets()
        for offset in offsets:
            self._retry_unsubs.append(
                async_track_point_in_time(
                    self.hass,
                    self._async_evening_retry,
                    now + timedelta(minutes=offset),
                )
            )
        self._late_poll_deadline = _next_midnight(now)
        self._schedule_late_poll(now + timedelta(minutes=offsets[-1]))

    @staticmethod
    def _evening_retry_offsets() -> list[float]:
        """Minutes after the evening check for each retry, drawn fresh at random.

        Consecutive gaps are 3-6 min; the last retry lands within the hour.
        """
        low, high = EVENING_RETRY_STEP_MINUTES
        offsets: list[float] = []
        total = random.uniform(low, high)
        while total <= EVENING_RETRY_WINDOW_MINUTES:
            offsets.append(total)
            total += random.uniform(low, high)
        return offsets

    async def _async_evening_retry(self, now: datetime) -> None:
        """Retry only while no next-day price has appeared yet."""
        if self._has_upcoming():
            return
        await self.async_refresh()

    @callback
    def _schedule_late_poll(self, after: datetime) -> None:
        """Arm the next late-evening poll a random 20-30 min after ``after``.

        Nothing is armed once that would land past the evening's midnight --
        the midnight refresh takes over from there.
        """
        self._cancel_late_poll()
        low, high = LATE_EVENING_POLL_MINUTES
        when = after + timedelta(minutes=random.uniform(low, high))
        if self._late_poll_deadline is None or when >= self._late_poll_deadline:
            return
        self._late_poll_unsub = async_track_point_in_time(
            self.hass, self._async_late_poll, when
        )

    async def _async_late_poll(self, now: datetime) -> None:
        """Poll again unless tomorrow's price is known by now; then re-arm."""
        self._late_poll_unsub = None
        if self._has_upcoming():
            return
        await self.async_refresh()
        if not self._has_upcoming():
            self._schedule_late_poll(now)

    @callback
    def _cancel_late_poll(self) -> None:
        if self._late_poll_unsub is not None:
            self._late_poll_unsub()
            self._late_poll_unsub = None

    @callback
    def async_setup_midnight_schedule(self) -> None:
        """Arm the just-after-midnight refresh (see MIDNIGHT_REFRESH_TIME).

        The regular poll interval isn't anchored to wall-clock time, so the
        current/upcoming rollover would otherwise only be caught whenever the
        next periodic poll happens to land -- which can be hours into the new
        day. This refresh re-evaluates it promptly; no new data is needed for
        that, since the announced price was already merged in the evening.
        """
        self._teardown_midnight_schedule()
        parsed = dt_util.parse_time(MIDNIGHT_REFRESH_TIME) or time(0, 5)
        at = _shift(parsed, self.schedule_jitter)
        self._midnight_unsub = async_track_time_change(
            self.hass,
            self._async_midnight_trigger,
            hour=at.hour,
            minute=at.minute,
            second=at.second,
        )

    @callback
    def _teardown_midnight_schedule(self) -> None:
        if self._midnight_unsub is not None:
            self._midnight_unsub()
            self._midnight_unsub = None

    async def _async_midnight_trigger(self, now: datetime) -> None:
        # A new day: check once that the provider has today's prices.
        self._check_due = True
        await self.async_refresh()

    # -- external fuel-level entity --------------------------------------------

    @callback
    def async_setup_level_entity_tracking(self) -> None:
        """Recompute the refill sensor whenever the chosen level entity changes.

        Only armed when the fuel level source is another entity. Options edits
        reload the whole entry, so this is re-armed automatically on change.
        """
        self._teardown_level_entity_tracking()
        if self.level_source != LEVEL_SOURCE_ENTITY or not self.level_entity_id:
            return
        self._level_entity_unsub = async_track_state_change_event(
            self.hass, [self.level_entity_id], self._async_level_entity_changed
        )

    @callback
    def _teardown_level_entity_tracking(self) -> None:
        if self._level_entity_unsub is not None:
            self._level_entity_unsub()
            self._level_entity_unsub = None

    @callback
    def _async_level_entity_changed(self, _event: Event[EventStateChangedData]) -> None:
        self.async_update_listeners()

    @callback
    def _has_upcoming(self) -> bool:
        """True once tomorrow's price is known -- changed or not."""
        return bool(self.data and any(fp.upcoming for fp in self.data.prices.values()))

    # -- repair issues ---------------------------------------------------------

    def _async_raise_issue(self, issue_id: str, placeholders: dict[str, str]) -> None:
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=issue_id,
            translation_placeholders=placeholders,
        )

    def _async_clear_issue(self, issue_id: str) -> None:
        ir.async_delete_issue(self.hass, DOMAIN, issue_id)

    # -- convenience accessors used by entities & services -----------------

    @property
    def tracked_fuels(self) -> list[FuelType]:
        raw = option_value(
            self.config_entry,
            CONF_TRACKED_FUELS,
            [f.value for f in DEFAULT_TRACKED_FUELS],
        )
        valid = {f.value for f in FuelType}
        resolved = [FuelType(value) for value in raw if value in valid]
        return resolved or list(DEFAULT_TRACKED_FUELS)

    @property
    def primary_fuel(self) -> FuelType:
        try:
            return FuelType(
                option_value(self.config_entry, CONF_PRIMARY_FUEL, DEFAULT_PRIMARY_FUEL)
            )
        except ValueError:
            return DEFAULT_PRIMARY_FUEL

    @property
    def tank_size(self) -> float | None:
        raw = option_value(self.config_entry, CONF_TANK_SIZE, None)
        return float(raw) if raw else None

    @property
    def level_source(self) -> str:
        """Whether the fuel level comes from the manual slider or an entity."""
        return str(
            option_value(self.config_entry, CONF_LEVEL_SOURCE, LEVEL_SOURCE_MANUAL)
        )

    @property
    def level_entity_id(self) -> str | None:
        """The entity the fuel level is read from, when ``level_source`` is entity."""
        return option_value(self.config_entry, CONF_LEVEL_ENTITY, None) or None

    @property
    def current_level_pct(self) -> float | None:
        """Live fuel level (%).

        From the chosen entity when the source is ``entity``; otherwise the
        number entity if set, else the configured value.
        """
        if self.level_source == LEVEL_SOURCE_ENTITY and self.level_entity_id:
            return self._entity_level_pct()
        if self.manual_fuel_level is not None:
            return self.manual_fuel_level
        raw = option_value(self.config_entry, CONF_CURRENT_LEVEL, None)
        return float(raw) if raw is not None else None

    def _entity_level_pct(self) -> float | None:
        """Read the chosen level entity as a percentage (0-100), or ``None``.

        Anything unusable -- entity missing, unknown/unavailable, non-numeric,
        or outside 0-100 -- yields ``None`` so the refill sensor degrades to
        "unknown" instead of showing a wrong figure.
        """
        entity_id = self.level_entity_id
        state = self.hass.states.get(entity_id) if entity_id else None
        if state is None or state.state in ("unknown", "unavailable", "", None):
            return None
        try:
            value = float(state.state)
        except TypeError, ValueError:
            return None
        return value if 0 <= value <= 100 else None

    @property
    def configured_level_pct(self) -> float | None:
        """The fuel level captured in the config/options (number entity default)."""
        raw = option_value(self.config_entry, CONF_CURRENT_LEVEL, None)
        return float(raw) if raw is not None else None

    @property
    def trend_window_days(self) -> int:
        return int(
            option_value(
                self.config_entry, OPT_TREND_WINDOW_DAYS, DEFAULT_TREND_WINDOW_DAYS
            )
        )

    @property
    def use_incl_vat(self) -> bool:
        return bool(
            option_value(self.config_entry, OPT_PRICE_DISPLAY, DEFAULT_PRICE_DISPLAY)
            != PRICE_DISPLAY_EXCL
        )

    @property
    def recommendation_min_delta(self) -> float:
        """Smallest change (EUR/L) the refuel recommendation acts on."""
        try:
            return float(
                option_value(
                    self.config_entry,
                    OPT_RECOMMENDATION_MIN_DELTA,
                    DEFAULT_RECOMMENDATION_MIN_DELTA,
                )
                or 0
            )
        except TypeError, ValueError:
            return DEFAULT_RECOMMENDATION_MIN_DELTA

    def recommendation(self, price_set: PriceSet | None = None) -> str:
        """The refuel recommendation for the primary fuel.

        ``price_set`` is the one being processed, before it becomes ``data``.
        """
        prices = price_set or self.data
        fp = prices.prices.get(self.primary_fuel) if prices else None
        return refuel_recommendation(fp, self.recommendation_min_delta)

    def drops_in_a_row(self, price_set: PriceSet | None = None) -> int:
        """Price drops in a row of the primary fuel, up to today's price."""
        prices = price_set or self.data
        if prices is None:
            return 0
        return drops_in_a_row(prices.recent_history.get(self.primary_fuel, []))

    def fuel_prices(self, fuel: FuelType) -> FuelPrices | None:
        if self.data is None:
            return None
        return self.data.prices.get(fuel)

    def recent_history(self, fuel: FuelType) -> list[PricePoint]:
        if self.data is None:
            return []
        return self.data.recent_history.get(fuel, [])

    @overload
    def display_price(self, point: PricePoint) -> float: ...

    @overload
    def display_price(self, point: PricePoint | None) -> float | None: ...

    def display_price(self, point: PricePoint | None) -> float | None:
        if point is None:
            return None
        value = point.price_incl_vat if self.use_incl_vat else point.price_excl_vat
        return float(value)

    def potential_saving_full_tank(
        self, price_set: PriceSet | None = None
    ) -> float | None:
        """What a full tank of the primary fuel saves (or costs) vs. tomorrow.

        ``price_set`` is the one being processed, before it becomes ``data``.
        """
        prices = price_set or self.data
        fp = prices.prices.get(self.primary_fuel) if prices else None
        if fp is None or fp.upcoming is None or not self.tank_size:
            return None
        today = self.display_price(fp.current)
        tomorrow = self.display_price(fp.upcoming)
        return round(abs(round(tomorrow - today, 4)) * self.tank_size, 2)


def _fallback_due() -> bool:
    """True from ANNOUNCE_FALLBACK_FROM until midnight (local time)."""
    start = dt_util.parse_time(ANNOUNCE_FALLBACK_FROM) or time(18, 15)
    return dt_util.now().time() >= start


def _install_jitter_seconds(entry_id: str) -> int:
    """Stable 0..SCHEDULE_JITTER_MAX_SECONDS offset for this config entry."""
    digest = hashlib.sha256(entry_id.encode()).digest()
    return int.from_bytes(digest[:4], "big") % (SCHEDULE_JITTER_MAX_SECONDS + 1)


def _shift(at: time, delta: timedelta) -> time:
    """Wall-clock time ``delta`` after ``at`` (wrapping past midnight)."""
    return (datetime.combine(date.min, at) + delta).time()


def _next_midnight(now: datetime) -> datetime:
    """Local midnight at the end of ``now``'s day."""
    return dt_util.start_of_local_day(dt_util.as_local(now).date() + timedelta(days=1))


def _as_float(value: Any) -> float | None:
    try:
        return float(value)
    except TypeError, ValueError:
        return None


def _cache_from_last_seen(
    last_seen: dict[str, Any],
) -> tuple[datetime, list[PricePoint]] | None:
    """The last prices seen, for an update from a version that saved no rows.

    Without it, updating while the provider and guichet.lu are down would
    leave the entry retrying its setup. These rows have no history, so change
    and trend wait for the provider. They are only written to the prices store
    together with guichet.lu's prices, as the rows before them.
    """
    points: list[PricePoint] = []
    for key, seen in last_seen.items():
        for date_key, price_key in (
            ("current_date", "current_price"),
            ("upcoming_date", "upcoming_price"),
        ):
            raw_date, raw_price = seen.get(date_key), seen.get(price_key)
            if not raw_date or raw_price is None:
                continue
            try:
                incl = Decimal(str(raw_price))
                points.append(
                    PricePoint(
                        effective_date=date.fromisoformat(raw_date),
                        fuel=FuelType(key),
                        price_incl_vat=incl,
                        price_excl_vat=(incl / VAT_DIVISOR).quantize(Decimal("0.0001")),
                    )
                )
            except TypeError, ValueError, ArithmeticError:
                continue
    today = dt_util.now().date()
    past = [p.effective_date for p in points if p.effective_date <= today]
    if not past:
        return None
    # No fetch time was saved; the day of the newest current price is the
    # closest honest value.
    return dt_util.as_utc(dt_util.start_of_local_day(max(past))), points


def _with_fallback(
    saved: list[PricePoint], fallback: list[PricePoint]
) -> list[PricePoint]:
    """``saved`` with the ``fallback`` rows added (they win on the same day)."""
    replaced = {(p.fuel, p.effective_date) for p in fallback}
    kept = [p for p in saved if (p.fuel, p.effective_date) not in replaced]
    return sorted([*kept, *fallback], key=lambda p: (p.effective_date, p.fuel.value))


def _missed_changes(
    rows: list[PricePoint], known: list[PricePoint], today: date
) -> bool:
    """True if ``known`` has a price in force today that ``rows`` miss.

    That is a fuel whose price in ``known`` is from a later day than in
    ``rows`` and differs from it.
    """
    ours = current_points(rows, today)
    for fuel, point in current_points(known, today).items():
        mine = ours.get(fuel)
        if (
            mine is not None
            and point.effective_date > mine.effective_date
            and point.price_incl_vat != mine.price_incl_vat
        ):
            return True
    return False


def _guichet_is_newer(rows: list[PricePoint], found: GuichetSet, today: date) -> bool:
    """True if guichet.lu's set shows that ``rows`` miss a price in force today.

    A set for tomorrow says nothing about today by itself; the set before it
    (from the "Différence" column) is in force today.
    """
    if found.day <= today:
        return _missed_changes(rows, found.points, today)
    ours = current_points(rows, today)
    return any(
        fuel in ours and ours[fuel].price_incl_vat != price
        for fuel, price in found.previous.items()
    )


def _fallback_rows(
    known: list[PricePoint], found: GuichetSet, today: date
) -> list[PricePoint]:
    """guichet.lu's set, plus today's prices where only its differences tell.

    While the page shows tomorrow's set, the set before it is in force today.
    Its day isn't on the page, so a price that differs from the one known is
    added as today's.
    """
    rows = list(found.points)
    if found.day <= today:
        return rows
    current = current_points(known, today)
    for fuel, price in found.previous.items():
        point = current.get(fuel)
        if point is None or point.price_incl_vat != price:
            rows.append(
                PricePoint(
                    effective_date=today,
                    fuel=fuel,
                    price_incl_vat=price,
                    price_excl_vat=(price / VAT_DIVISOR).quantize(Decimal("0.0001")),
                )
            )
    return rows


def _saved_time(saved: dict[str, Any], key: str) -> datetime | None:
    """A start kept by _async_save_starts; None if missing or unreadable."""
    raw = saved.get(key)
    if not isinstance(raw, str):
        return None
    try:
        when = dt_util.parse_datetime(raw)
    except ValueError:
        when = None
    # A time without a zone can't be compared with utcnow().
    if when is None or when.tzinfo is None:
        _LOGGER.debug("Ignoring unreadable saved %s: %s", key, raw)
        return None
    return when


def _cache_from_store(
    stored: dict[str, Any] | None,
) -> tuple[datetime, list[PricePoint]] | None:
    """The saved rows, or None if there are none or they can't be read."""
    if not stored or "points" not in stored:
        return None
    try:
        fetched_at = dt_util.parse_datetime(stored["fetched_at"])
        points = [
            PricePoint(
                effective_date=date.fromisoformat(day),
                fuel=FuelType(fuel),
                price_incl_vat=Decimal(incl),
                price_excl_vat=Decimal(excl),
            )
            for day, fuel, incl, excl in stored["points"]
        ]
    except KeyError, TypeError, ValueError, ArithmeticError:
        _LOGGER.debug("Ignoring unreadable saved prices")
        return None
    if fetched_at is None or not points:
        return None
    return fetched_at, points
