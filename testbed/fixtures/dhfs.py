# Copyright 2021 - 2026 Universität Tübingen, DKFZ, EMBL, and Universität zu Köln
# for the German Human Genome-Phenome Archive (GHGA)
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#

"""Fixture for running DHFS commands in the DHFS deployment of a data hub"""

import json
import subprocess

from pytest import fixture

from fixtures.config import Config

__all__ = ["DhfsFixture", "dhfs_fixture"]

# The Helm release is "ghga", which also names the container in each deployment
CONTAINER_NAME = "ghga"
CLEANUP_TIMEOUT = 120
FAILED_LEVELS = {"ERROR", "CRITICAL"}


def _decode_log(output: str) -> tuple[list[str], bool]:
    """Turn the JSON log lines of a DHFS run into readable lines.

    Returns the lines and whether any record is at level ERROR or above. Lines that
    aren't JSON records, such as a traceback, are kept as they are.
    """
    lines = []
    has_failed_record = False
    for line in output.splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            lines.append(line)
            continue
        if not isinstance(record, dict):
            lines.append(line)
            continue
        level = record.get("level", "")
        has_failed_record = has_failed_record or level in FAILED_LEVELS
        lines.append(f"{level} {record.get('message', '')}")
    return lines, has_failed_record


class DhfsFixture:
    """Runs DHFS commands with the image and config of a deployed DHFS"""

    def __init__(self, config: Config):
        self.config = config

    def run_cleanup(self, *, storage_name: str) -> None:
        """Run `dhfs cleanup` once in the DHFS deployment of the given storage.

        Fails on a non-zero exit, and on any log record at level ERROR or above,
        since the cleanup exits with 0 on most errors, such as an unreachable FIS.
        """
        command = [
            "kubectl",
            "--context",
            self.config.kube_context,
            "exec",
            f"deploy/ghga-dhfs-{storage_name}",
            "-c",
            CONTAINER_NAME,
            "--",
            "dhfs",
            "cleanup",
        ]
        # The command is fixed here, and the storage name comes from a feature file
        completed_cleanup = subprocess.run(  # noqa: S603
            command,
            capture_output=True,
            check=False,
            encoding="utf-8",
            timeout=CLEANUP_TIMEOUT,
        )
        log_lines, has_failed_record = _decode_log(
            "\n".join((completed_cleanup.stdout, completed_cleanup.stderr))
        )
        log_text = "\n".join(log_lines)
        assert completed_cleanup.returncode == 0, (
            f"dhfs cleanup for {storage_name} exited with"
            + f" {completed_cleanup.returncode}:\n{log_text}"
        )
        assert not has_failed_record, (
            f"dhfs cleanup for {storage_name} logged an error:\n{log_text}"
        )


@fixture(name="dhfs", scope="session")
def dhfs_fixture(config: Config) -> DhfsFixture:
    """Pytest fixture for running DHFS commands."""
    return DhfsFixture(config=config)
