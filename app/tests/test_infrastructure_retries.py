"""Shared component recovery boundaries with local filesystem and process doubles."""

import asyncio
import os
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from app.infrastructure.storage import redis

ROOT = Path(__file__).resolve().parents[2]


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


def shell(command, **env):
    return subprocess.run(
        ["bash", "-eu", "-o", "pipefail", "-c", command],
        cwd=ROOT,
        env=os.environ | env,
        capture_output=True,
        text=True,
    )


def test_external_env_is_private_and_dry_run_never_writes(tmp_path):
    target = tmp_path / "nested" / "conn.env"
    command = """
source db-provisioner/lib/common.sh
source db-provisioner/adapters/external.sh
external_write_output
"""
    env = {"DB_ENGINE": "postgresql", "OUTPUT_ENV_FILE": str(target)}
    assert shell(command, **env, DRY_RUN="true").returncode == 0
    assert not target.parent.exists()
    target.parent.mkdir()
    target.write_text("old")
    target.chmod(0o644)
    assert shell(command, **env, DRY_RUN="false").returncode == 0
    assert target.stat().st_mode & 0o777 == 0o600
    assert "DB_ENGINE=postgresql" in target.read_text()
    assert shell(command, **env, ACTION="deprovision", DRY_RUN="true").returncode == 0
    assert target.is_file()


def test_k8s_delete_reports_failure():
    command = """
source db-provisioner/lib/common.sh
source db-provisioner/adapters/k8s.sh
kubectl() { return 19; }
k8s_write_output
"""
    result = shell(
        command, ACTION="deprovision", DRY_RUN="false", DB_ENGINE="postgresql"
    )
    assert result.returncode != 0
    assert "Deleted k8s secret" not in result.stdout


def test_push_failure_retries_and_preserves_the_final_error():
    command = """
source mybuild/harbor-cluster.sh
attempts=0
runtime() { attempts=$((attempts + 1)); return 1; }
curl() { echo 200; }
if push_image_with_harbor_verify runtime registry.test/project/name:stable; then
    exit 9
fi
test "$attempts" -eq 2
"""
    assert shell(command, PUSH_RETRY_COUNT="2", PUSH_RETRY_DELAY="0").returncode == 0


@pytest.mark.parametrize("target", ["external", "k8s"])
def test_redis_delete_failure_reaches_dbctl(target):
    command = """
source db-provisioner/lib/common.sh
source db-provisioner/drivers/redis.sh
wait_k8s_pods_ready() { :; }
redis_precheck() { :; }
redis_admin_auth_args() { :; }
redis-cli() { return 1; }
redis_run_k8s_client() { cat >/dev/null; return 1; }
if redis_deprovision; then exit 9; fi
"""
    result = shell(
        command,
        TARGET=target,
        DRY_RUN="false",
        DB_HOST="fixture",
        DB_PORT="6379",
        REDIS_DB_INDEX="0",
        APP_DB_USER="fixture",
        REDIS_ADMIN_PASSWORD="fixture",
        REDIS_ADMIN_USER="admin",
    )
    assert result.returncode == 0
    assert "dropped ACL user" not in result.stdout
