# Copyright © 2024 Province of British Columbia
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
"""Lightweight fixtures for unit tests.

Shadows the root-level conftest.py fixtures that require Docker, Keycloak,
and PostgreSQL so that unit tests run without any external services.
"""
import os
import pytest


@pytest.fixture(scope="session", autouse=True)
def auto():
    """No-op override of root-level auto fixture — unit tests need no Docker or Keycloak."""
    pass


@pytest.fixture(scope="session")
def app():
    """Minimal Flask app in testing mode (no DB, no JWT validation)."""
    os.environ["FLASK_ENV"] = "testing"  # must be set before create_app reads it
    os.environ.setdefault("VECTOR_SEARCH_API_URL", "http://localhost:9999")
    from search_api import create_app
    return create_app("testing")


@pytest.fixture(scope="session")
def client(app):  # pylint: disable=redefined-outer-name
    """Flask test client backed by the minimal testing app."""
    return app.test_client()
