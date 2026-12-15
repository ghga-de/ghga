"""Unit tests for the image reference the chart generator derives per member."""

import json
import shutil
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import create_charts
from create_charts import (
    MONO_IMAGE,
    _parameter_rows,
    chart_readme_text,
    chart_values_schema,
    compose_member_values,
    deployed_config,
    derived_values,
    image_name,
)

PYTHON_MEMBER = {"package": "wps", "kind": "python"}
FRONTEND_MEMBER = {"package": "data-portal", "kind": "frontend"}


@pytest.mark.parametrize(
    "member, mono, expected",
    [
        (PYTHON_MEMBER, False, "wps"),
        (PYTHON_MEMBER, True, MONO_IMAGE),
        (FRONTEND_MEMBER, False, "data-portal"),
        (FRONTEND_MEMBER, True, "data-portal"),
    ],
)
def test_image_name(member, mono, expected):
    """Only Python members move to the mono image; the front end keeps its own."""
    assert image_name(member, mono) == expected


def test_mono_keeps_the_member_executable():
    """The mono image starts each service by its own console script."""
    values = derived_values(PYTHON_MEMBER, "ghcr.io/ghga-de/ghga", mono=True)
    assert values["image"] == {
        "registry": "ghcr.io",
        "repository": f"ghga-de/ghga/{MONO_IMAGE}",
    }
    assert values["executable"] == "wps"


MIGRATION_COMMAND = (
    "migrationInitContainer:\n  executable: wps\n  executableArgs:\n  - migrate-db\n"
)


@pytest.mark.parametrize(
    "chart_values, enabled",
    [
        (MIGRATION_COMMAND, True),
        (MIGRATION_COMMAND + "  enabled: false\n", False),
        ("apiBasePath: /wps/\n", False),
    ],
)
def test_migration_command_enables_the_init_container(
    tmp_path, monkeypatch, chart_values, enabled
):
    """A member naming its migration command runs it unless it opts out."""
    monkeypatch.setattr(create_charts, "REPO_ROOT", tmp_path)
    (tmp_path / "wps").mkdir()
    (tmp_path / "wps" / "chart-values.yaml").write_text(chart_values)
    defaults = {"migrationInitContainer": {"enabled": False, "executableArgs": []}}

    values, _ = compose_member_values(
        {**PYTHON_MEMBER, "path": "wps"}, "ghcr.io/ghga-de/ghga", defaults
    )
    assert values["migrationInitContainer"]["enabled"] is enabled


def _dev_run(tmp_path, monkeypatch, digests: dict) -> None:
    """Generate the charts into tmp_path the way dev-images.yaml does."""
    demo = tmp_path / "ghga-demo"
    demo.mkdir()
    for name in ("Chart.yaml", "values.yaml"):
        shutil.copy(create_charts.DEMO_CHART / name, demo / name)
    digests_file = tmp_path / "digests.json"
    digests_file.write_text(json.dumps(digests))
    monkeypatch.setattr(create_charts, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(create_charts, "DEMO_CHART", demo)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            *("create_charts.py", "--version", "0.0.0-dev.101", "--mono"),
            *("--chart-registry", "ghcr.io/ghga-de/ghga/charts", "--chart-suffix", ""),
            *("--digests", str(digests_file), "--require-digests"),
        ],
    )
    create_charts.main()


def test_mono_run_pins_the_mono_digest(tmp_path, monkeypatch):
    """A --mono run pins Python members to the mono digest, the front end to its own."""
    _dev_run(
        tmp_path,
        monkeypatch,
        {MONO_IMAGE: "sha256:mono", "data-portal": "sha256:portal"},
    )

    def image(chart: str) -> dict:
        return yaml.safe_load((tmp_path / chart / "values.yaml").read_text())["image"]

    assert image("wps")["digest"] == "sha256:mono"
    assert image("data-portal")["digest"] == "sha256:portal"
    readme = (tmp_path / "wps" / "README.md").read_text()
    assert "oci://ghcr.io/ghga-de/ghga/charts/wps\n" in readme


def test_require_digests_fails_on_a_missing_one(tmp_path, monkeypatch):
    """A member whose image was not built stops the run instead of getting a tag."""
    with pytest.raises(SystemExit, match="no digest for data-portal"):
        _dev_run(tmp_path, monkeypatch, {MONO_IMAGE: "sha256:mono"})


def test_config_default_prefers_the_chart_value():
    """A chart value overrides the Config default; a null one keeps it."""
    values = {"config": {"wait_sec": 10, "max_wait_sec": None, "name": None}}
    config_fields = {
        # already nullable, so _allow_null returns it as it is, uncopied
        "wait_sec": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        "max_wait_sec": {"type": "integer", "default": 60},
        "name": {"type": "string"},
    }

    config = chart_values_schema(values, {}, config_fields)["properties"]["config"]
    defaults = {key: prop.get("default") for key, prop in config["properties"].items()}

    assert defaults == {"wait_sec": 10, "max_wait_sec": 60, "name": None}
    assert "default" not in config_fields["wait_sec"]  # input left untouched


def test_deployed_config_fills_what_the_configmap_computes():
    """Topics fill empty fields, and the three overridden fields are recomputed."""
    values = {
        "config": {
            "own_topic": "kept",
            "other_topic": None,
            "db_name": "discarded",
            "service_name": "discarded",
        },
        "kafkaTopicsParameters": True,
        "topicPrefix": "",
        "_topics": {
            "own": {"topic": {"name": "own_topic", "value": "ignored"}},
            "other": {
                "topic": {"name": "other_topic", "value": "others"},
                "type": {"name": "other_type", "value": "other_created"},
                "types": [{"name": "gone_type", "value": "other_deleted"}],
            },
            "unnamed": {"topic": {"name": None, "value": "retry-"}},
            "any": {"topic": {"name": "wildcard", "value": "*"}},
        },
        "mongodb": {"dbName": "store"},
        "apiBasePath": "/svc/",
        "serviceName": "",
    }

    assert deployed_config(values) == {
        "own_topic": "kept",
        "other_topic": "others",
        "other_type": "other_created",
        "gone_type": "other_deleted",
        "db_name": "store",
        "api_root_path": "/svc",
    }


def test_deployed_config_leaves_out_what_a_deployment_sets():
    """Prefixes and kafkaUser are only known at deploy time, so they are ignored."""
    values = {
        "kafkaTopicsParameters": True,
        "topicPrefix": "test",
        "_topics": {"t": {"topic": {"name": "a_topic", "value": "events"}}},
        "mongodb": {"dbName": "store"},
        "dbNamePrefix": "test",
        "serviceName": "svc",
        "serviceNamePrefix": "test",
        "kafkaUser": {"enabled": True},
    }

    assert deployed_config(values) == {
        "a_topic": "events",
        "db_name": "store",
        "service_name": "svc",
    }


def test_readme_hides_the_overridden_config_fields():
    """config.db_name and the like are left out of the README, but not the schema."""
    values = {"config": {"db_name": None, "timeout": 5}, "mongodb": {"dbName": "x"}}
    config_fields = {"db_name": {"type": "string"}, "timeout": {"type": "integer"}}

    schema = chart_values_schema(values, {}, config_fields)
    names = [name for name, _, _ in _parameter_rows(schema)]

    assert "db_name" in schema["properties"]["config"]["properties"]
    assert names == ["config.timeout", "mongodb.dbName"]


def test_overridden_fields_name_the_prefix():
    """The schema tells which prefix a deployment puts in front of db_name."""
    config_fields = {"db_name": {"type": "string", "description": "The database"}}

    schema = chart_values_schema({"config": {}}, {}, config_fields)
    description = schema["properties"]["config"]["properties"]["db_name"]["description"]

    assert description.startswith("The database. NOTE:")
    assert "`dbNamePrefix`" in description


def test_readme_groups_the_kafka_user_fields():
    """The fields kafkaUser.enabled sets get their own section, with its values."""
    config_fields = {
        "kafka_ssl_cafile": {"type": "string", "description": "The CA file"},
        "timeout": {"type": "integer"},
    }
    schema = chart_values_schema({"config": {"timeout": 5}}, {}, config_fields)

    readme = chart_readme_text("svc", "Svc", "services/svc", "reg/svc", schema)
    config_section, rest = readme.split("## Kafka TLS")

    assert "`config.timeout`" in config_section
    assert "kafka_ssl_cafile" not in config_section
    assert (
        '| `config.kafka_ssl_cafile` | The CA file | `null` | `"/cluster-ca-cert/ca.crt"` |'
        in rest
    )


@pytest.mark.parametrize("api_base_path", ["/", "", None])
def test_deployed_config_leaves_out_an_empty_api_root_path(api_base_path):
    """An API base path that trims to nothing leaves the Config default in place."""
    values = {"config": {"api_root_path": "/x"}, "apiBasePath": api_base_path}

    assert deployed_config(values) == {}


def test_deployed_config_skips_topics_when_switched_off():
    """Without kafkaTopicsParameters, _topics leaves the config alone."""
    values = {
        "config": {"a_topic": None},
        "kafkaTopicsParameters": False,
        "_topics": {"t": {"topic": {"name": "a_topic", "value": "events"}}},
    }

    assert deployed_config(values) == {"a_topic": None}
