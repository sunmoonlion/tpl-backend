import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from app.infrastructure.storage import redis


async def test_redis_retries_and_shares_only_healthy_connections(monkeypatch):
    failed, healthy = AsyncMock(), AsyncMock()
    failed.ping.side_effect = ConnectionError("unavailable")
    factory = Mock(side_effect=[failed, healthy])
    monkeypatch.setattr(redis, "Redis", factory)
    connection = redis.RedisClient()
    with pytest.raises(ConnectionError):
        await connection.init()
    failed.aclose.assert_awaited_once()
    with pytest.raises(RuntimeError):
        _ = connection.client
    await asyncio.gather(connection.init(), connection.init())
    healthy.ping.assert_awaited_once()
    assert connection.client is healthy
    await connection.shutdown()
    healthy.aclose.assert_awaited_once()
