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

"""Tests for `instrument_installed_libraries`."""

import logging
import sys
from types import ModuleType

import pytest

# The module opts out of type checking with a file-level `# type: ignore`
from opentelemetry.instrumentation.instrumentor import (  # type: ignore[attr-defined]
    BaseInstrumentor,
)

from hexkit.opentelemetry import instrumentation

MODULE_NAME = "fake_instrumentation"


def make_instrumentor(dependency: str) -> type[BaseInstrumentor]:
    """Make an instrumentor class that records whether it instrumented anything."""

    class FakeInstrumentor(BaseInstrumentor):
        instrumented = False

        def instrumentation_dependencies(self):
            return (dependency,)

        def _instrument(self, **kwargs):
            type(self).instrumented = True

        def _uninstrument(self, **kwargs):
            type(self).instrumented = False

    return FakeInstrumentor


@pytest.fixture
def install(monkeypatch: pytest.MonkeyPatch):
    """Make the given instrumentor the only one hexkit looks for."""

    def _install(instrumentor_class: type[BaseInstrumentor]) -> None:
        module = ModuleType(MODULE_NAME)
        module.FakeInstrumentor = instrumentor_class  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, MODULE_NAME, module)
        monkeypatch.setattr(
            instrumentation,
            "_INSTRUMENTOR_MODULES",
            ((MODULE_NAME, "FakeInstrumentor"),),
        )

    return _install


def test_library_installed(install, caplog: pytest.LogCaptureFixture):
    """An instrumentor whose library is installed is run"""
    instrumentor_class = make_instrumentor("pydantic >= 2")
    install(instrumentor_class)

    with caplog.at_level(logging.DEBUG):
        instrumentation.instrument_installed_libraries()

    assert instrumentor_class.instrumented
    assert "Instrumented 'FakeInstrumentor'" in caplog.text


def test_library_missing(install, caplog: pytest.LogCaptureFixture):
    """An instrumentor whose library is missing is skipped without an error"""
    instrumentor_class = make_instrumentor("not-an-installed-package >= 1")
    install(instrumentor_class)

    with caplog.at_level(logging.DEBUG):
        instrumentation.instrument_installed_libraries()

    assert not instrumentor_class.instrumented
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert "skipping instrumentation" in caplog.text


def test_library_version_conflict(install, caplog: pytest.LogCaptureFixture):
    """An instrumentor whose library has an unsupported version is skipped with one
    error from hexkit
    """
    instrumentor_class = make_instrumentor("pydantic < 1")
    install(instrumentor_class)

    with caplog.at_level(logging.DEBUG):
        instrumentation.instrument_installed_libraries()

    assert not instrumentor_class.instrumented
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert errors[0].name == instrumentation.__name__
    assert "pydantic < 1" in errors[0].getMessage()
    assert "Instrumented 'FakeInstrumentor'" not in caplog.text
