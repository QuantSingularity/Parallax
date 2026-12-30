"""
Write made up hourly bars for the last 40 days into DataSync.

DataSync's mock feed produces daily history and live ticks, but no past hourly
bars. Run this with DataSync's dependencies and DATABASE_URL set.
"""

import asyncio
import math
import os
import random
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

SERVICE = os.getenv("DATASYNC_HOME") or str(
    Path(__file__).resolve().parents[1] / "services" / "datasync"
)
sys.path.insert(0, SERVICE)
from normalize.src.models import (
    AssetClass,
    DataSource,  # noqa: E402
    NormalizedBar,
    Timeframe,
)
from store.src.timescale import write_bars_batch  # noqa: E402

DAYS = 40


def bars(symbol: str) -> list:
    """The same hour always gets the same price. Every seventh day is turbulent."""
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)

    def close(at: datetime) -> float:
        rng = random.Random(f"{symbol}:{int(at.timestamp())}")
        swing = 0.02 if at.toordinal() % 7 == 0 else 0.002
        return 60_000 * math.exp(rng.gauss(0, swing))

    result = []
    for offset in range(DAYS * 24, 0, -1):
        at = now - timedelta(hours=offset)
        first, last = close(at - timedelta(hours=1)), close(at)
        values = [first, max(first, last), min(first, last), last]
        open_, high, low, close_ = (Decimal(str(round(v, 2))) for v in values)
        result.append(
            NormalizedBar(
                time=at,
                symbol=symbol,
                asset_class=AssetClass.CRYPTO,
                timeframe=Timeframe.ONE_HOUR,
                source=DataSource.MOCK,
                open=open_,
                high=high,
                low=low,
                close=close_,
                volume=Decimal("100"),
            )
        )
    return result


async def main() -> None:
    symbol = os.getenv("PARALLAX_MARKET_SYMBOL", "BTC/USD")
    for attempt in range(60):
        try:
            count = await write_bars_batch(bars(symbol))
            break
        except OSError:
            await asyncio.sleep(1)
    else:
        sys.exit("The market database did not become reachable")
    print(f"Wrote {count} hourly bars for {symbol}")


if __name__ == "__main__":
    asyncio.run(main())
