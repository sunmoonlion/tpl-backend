"""Exercise distribution scripts using temporary configuration and inert DB commands."""

import os
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def run(script, *args, env=None):
    return subprocess.run(
        ["bash", str(script), *args],
        env={**os.environ, **(env or {})},
        capture_output=True,
        text=True,
        check=False,
    )


def config(path, **values):
    path.write_text(
        "".join(f"{key}={shlex.quote(str(value))}\n" for key, value in values.items())
    )


@pytest.fixture
def bootstrap(tmp_path):
    folder = tmp_path / "db-access-bootstrap"
    folder.mkdir()
    (folder / "config").mkdir()
    (tmp_path / "app").mkdir()
    for script in (ROOT / folder.name).glob("*.sh"):
        shutil.copy2(script, folder)
    return folder


def test_merge_replaces_optional_account_and_private_outputs(bootstrap):
    folder = bootstrap
    output = folder / "generated"
    app = folder.parent / "app/.env"
    ref = folder / ".env.reference"
    config(folder / "config/common.env", OUT_ENV=output)
    app.write_text("OTHER=retain\nREDIS_USER=old\nREDIS_USER=duplicate\n")
    ref.touch(mode=0o644)
    for line in ("REDIS_USER=\n", "REDIS_USER=new\n", ""):
        output.write_text(
            "MONGODB_URI=mongodb://example/db\nREDIS_PASSWORD=a&b#c\n" + line
        )
        result = run(folder / "merge-and-generate-app-env.sh", "merge-only")
        assert result.returncode == 0, result.stderr
        assert app.read_text().splitlines().count("OTHER=retain") == 1
        assert [
            s for s in app.read_text().splitlines() if s.startswith("REDIS_USER=")
        ] == line.splitlines()
        for path in (app, ref):
            assert "REDIS_PASSWORD=a&b#c" in path.read_text().splitlines()
            assert "MONGODB_URI=mongodb://example/db" in path.read_text().splitlines()
            assert path.stat().st_mode & 0o777 == 0o600


def test_setup_and_teardown_only_publish_complete_external_config(bootstrap):
    folder = bootstrap
    output, base = folder / "generated", folder / "template"
    redis = folder / "config/redis.external.env"
    config(
        folder / "config/common.env",
        OUT_ENV=output,
        BASE_ENV_TEMPLATE=base,
        DBCTL_BIN="/bin/true",
        ENABLE_REDIS="true",
    )
    base.write_text("APP_ENV=local\n")
    output.write_text("previous")
    setup = folder / "setup-external-db-access.sh"
    teardown = folder / "teardown-external-db-access.sh"
    for script in (setup, teardown):
        assert run(script).returncode != 0
        assert output.read_text() == "previous"
        assert not list(folder.glob("generated.tmp.*"))
    config(
        redis,
        DB_HOST="::1",
        DB_PORT="6379",
        REDIS_DB_INDEX="2",
        APP_DB_USER="fixture user",
        APP_DB_PASSWORD="fixture#&/",
    )
    result = run(setup)
    assert result.returncode == 0, result.stderr
    assert (
        "REDIS_URI=redis://fixture%20user:fixture%23%26%2F@[::1]:6379/2"
        in output.read_text().splitlines()
    )
    assert output.stat().st_mode & 0o777 == 0o600
    assert run(teardown).returncode == 0
    assert not output.exists()


def test_enabled_service_controls_validate_and_status(bootstrap):
    folder = bootstrap
    cluster = folder / "cluster/utils"
    cluster.mkdir(parents=True)
    (cluster / "unified-deployment-template.sh").write_text(
        "setup_kubectl_environment() { :; }\n"
    )
    pg = folder / "config/postgres"
    config(pg, OUTPUT_NAMESPACE="test", OUTPUT_SECRET_NAME="fixture")
    fake = folder / "kubectl"
    env = {"PATH": f"{folder}:{os.environ['PATH']}"}
    for command, expected in (("/bin/true", 0), ("/bin/false", 1)):
        if fake.exists():
            fake.unlink()
        fake.symlink_to(command)
        config(
            folder / "config/common.env",
            PG_K8S_CONFIG=pg,
            DBCTL_BIN=command,
            SUNMOONAI_K8S_ROOT=cluster.parent,
            ENABLE_POSTGRESQL="true",
        )
        for action in ("validate", "status"):
            assert (
                run(folder / "db-access-bootstrap.sh", action, env=env).returncode
                == expected
            )


def test_disabled_search_can_revoke(tmp_path):
    script = tmp_path / "search-access-bootstrap.sh"
    shutil.copy2(ROOT / "search-access-bootstrap" / script.name, script)
    (tmp_path / "config").mkdir()
    declaration = tmp_path / "declaration"
    declaration.touch()
    config(
        tmp_path / "config/common.env",
        ELASTICSEARCH_DECLARATION=declaration,
        ELASTICSEARCH_PROVISIONER_BIN="/bin/true",
        ELASTICSEARCH_CLUSTER="fixture",
        ENABLE_SEARCH_ACCESS="false",
    )
    assert run(script, "provision").returncode != 0
    assert run(script, "revoke").returncode == 0


def test_scaffold_preserves_existing_directory_and_service_values(tmp_path):
    dist = tmp_path / "dist"
    template = dist / "templates/db-access-bootstrap-template"
    template.mkdir(parents=True)
    for script in (ROOT / "db-provisioner/templates/db-access-bootstrap-template").glob(
        "*.sh"
    ):
        shutil.copy2(script, template)
    (template / "sample.env").write_text("PG_USER=__PG_DB_USER__\n")
    (dist / "bin").mkdir()
    script = dist / "bin/init-service-provision-template.sh"
    shutil.copy2(ROOT / "db-provisioner/bin" / script.name, script)
    args = [
        "--target-dir",
        str(tmp_path),
        "--service-name",
        "test",
        "--pg-db-name",
        "example",
        "--pg-db-user",
        "a & b",
        "--pg-db-password",
        "fixture",
    ]
    result = run(script, *args)
    assert result.returncode == 0, result.stderr
    out = tmp_path / "db-access-bootstrap/sample.env"
    assert shlex.split(out.read_text()) == ["PG_USER=a & b"]
    out.write_text("preserved\n")
    assert run(script, *args).returncode != 0
    assert out.read_text() == "preserved\n"
    assert not list(tmp_path.glob(".db-access-bootstrap.*"))


def test_k8s_revoke_cleans_only_after_enabled_service_succeeds(bootstrap):
    folder = bootstrap
    (folder / "kubectl").symlink_to("/bin/true")
    env = {"PATH": f"{folder}:{os.environ['PATH']}"}
    output = folder / ".env.local.k8s.db"
    output.write_text("generated")
    script = folder / "teardown-k8s-db-access.sh"
    config(folder / "config/common.env", DBCTL_BIN="/bin/true", ENABLE_MONGODB="true")
    assert run(script, env=env).returncode != 0
    assert output.read_text() == "generated"
    (folder / "config/mongodb.k8s.env").touch()
    assert run(script, env=env).returncode == 0
    assert not output.exists()


def test_driver_and_standalone_bootstrap_use_same_uri_encoding():
    for helper in (
        ROOT / "db-access-bootstrap/env-values.sh",
        ROOT / "db-provisioner/lib/env-values.sh",
    ):
        result = subprocess.run(
            [
                "bash",
                "-ec",
                'source "$1";'
                ' db_uri mongodb "test subject" "test#/" "::1" 27017 "a b" ""',
                "bash",
                str(helper),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        assert (
            result.stdout
            == "mongodb://test%20subject:test%23%2F@[::1]:27017/a%20b?authSource=a+b"
        )
