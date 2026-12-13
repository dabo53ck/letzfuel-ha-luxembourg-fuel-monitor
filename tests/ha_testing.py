"""The parts of Home Assistant's test package that the tests use.

Home Assistant ships its own test package from 2026.11 on. The declared
minimum (2026.7, see hacs.json) is only covered by the older community
package, so CI installs one or the other (tests.yml) and the tests import
from here. Drop the fallback once the minimum reaches 2026.11.
"""

from __future__ import annotations

try:
    from pytest_homeassistant.common import MockConfigEntry, async_mock_service
    from pytest_homeassistant.components.recorder.common import (
        async_wait_recording_done,
        do_adhoc_statistics,
    )
    from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
except ImportError:
    from pytest_homeassistant_custom_component.common import (
        MockConfigEntry,
        async_mock_service,
    )
    from pytest_homeassistant_custom_component.components.recorder.common import (
        async_wait_recording_done,
        do_adhoc_statistics,
    )
    from pytest_homeassistant_custom_component.test_util.aiohttp import (
        AiohttpClientMocker,
    )

__all__ = [
    "AiohttpClientMocker",
    "MockConfigEntry",
    "async_mock_service",
    "async_wait_recording_done",
    "do_adhoc_statistics",
]
