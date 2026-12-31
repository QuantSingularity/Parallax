"""The work that goes on beside requests. A failure is logged and tried again."""

import asyncio
import logging
from contextlib import suppress

from .bank import work
from .clients import Registry, UpstreamError
from .drift import NotReady, check
from .service import Parallax

logger = logging.getLogger("parallax")

RETAIN_RETRY_SECONDS = 30


async def every(seconds: float, job, wake: asyncio.Event = None) -> None:
    """Run job on a timer, or sooner when woken."""
    while True:
        if wake is None:
            await asyncio.sleep(seconds)
        else:
            with suppress(TimeoutError):
                await asyncio.wait_for(wake.wait(), seconds)
            wake.clear()
        try:
            await job()
        except NotReady as waiting:
            logger.debug("%s", waiting)
        except Exception:
            logger.exception("Background work failed")


async def retain(registry: Registry, model: str) -> None:
    """Ask Cortex not to delete the model: replay needs every version used."""
    while True:
        try:
            await registry.retain(model)
            return
        except UpstreamError as error:
            logger.warning("Could not protect model %s yet: %s", model, error)
            await asyncio.sleep(RETAIN_RETRY_SECONDS)


def start(
    service: Parallax, bridgex, drift, registry, wake: asyncio.Event
) -> list[asyncio.Task]:
    settings = service.settings
    jobs = []
    if drift and settings.drift_check_seconds > 0:
        jobs.append(every(settings.drift_check_seconds, lambda: check(service, drift)))
    if settings.seal_retry_seconds > 0:
        jobs.append(every(settings.seal_retry_seconds, service.seal_pending))
    if bridgex:
        jobs.append(every(settings.inbox_seconds, lambda: work(service, bridgex), wake))
    if registry:
        jobs.append(retain(registry, settings.model_name))
    return [asyncio.create_task(job) for job in jobs]


async def stop(tasks: list[asyncio.Task]) -> None:
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
