# Copyright 2021 - 2023 Universität Tübingen, DKFZ, EMBL, and Universität zu Köln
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

"""Entrypoint of the package"""

import sys

from ghga_validator.cli import cli


def run():
    """Run the application (used in setup.cfg)."""
    cli()


def run_deprecated_alias():
    """Run the application under its old command name, warning that it goes away.

    The warning goes to stderr, so scripts that read the output keep working.
    """
    print(
        "Warning: 'ghga_validator' is deprecated and will be removed;"
        + " use 'ghga-validator' instead.",
        file=sys.stderr,
    )
    run()


if __name__ == "__main__":
    run()
