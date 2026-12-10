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
"""Smoke tests: verify that the three services can reach each other.

These tests are designed to run on every deploy and catch misconfiguration
before users encounter errors.

  Group 1 — search-api internal health  (always run, no external deps)
    Calls /healthz and /readyz through the Flask test client.

  Group 2 — cross-service connectivity  (marked @pytest.mark.smoke)
    Makes real HTTP calls to the vector API and a real LLM completion call.
    Skipped automatically when environment variables are missing or point at
    the placeholder URL used in local unit testing.

Run the live connectivity tests with:
    pytest -m smoke

Skip them in unit-only CI runs with:
    pytest -m "not smoke"
"""
import os

import pytest


# ---------------------------------------------------------------------------
# Group 1 — search-api internal health (always run)
# ---------------------------------------------------------------------------

class TestSearchApiHealth:
    """Verify the search-api process itself is alive and ready."""

    def test_healthz_returns_200(self, client):
        resp = client.get("/healthz")
        assert resp.status_code == 200

    def test_healthz_body(self, client):
        resp = client.get("/healthz")
        assert resp.get_json() == {"message": "api is healthy"}

    def test_readyz_returns_200(self, client):
        resp = client.get("/readyz")
        assert resp.status_code == 200

    def test_unknown_route_returns_404(self, client):
        resp = client.get("/this-route-does-not-exist")
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Group 2 — cross-service connectivity (live, skipped unless configured)
# ---------------------------------------------------------------------------

def _live_vector_url():
    """Return the configured vector API base URL, or None if it's a local placeholder."""
    url = os.getenv("VECTOR_SEARCH_API_URL", "")
    if not url or "localhost" in url or "127.0.0.1" in url:
        return None
    return url.rstrip("/")


@pytest.mark.smoke
class TestCrossServiceConnectivity:
    """Verify that the three Azure services can reach each other.

    All tests in this class skip automatically when the environment is not
    configured for live testing (i.e. localhost placeholder URL or missing key).
    """

    @pytest.fixture(autouse=True)
    def _require_live_vector_api(self):
        if not _live_vector_url():
            pytest.skip("VECTOR_SEARCH_API_URL not set or is a test placeholder")

    def test_vector_api_healthz(self):
        """search-api → vector-api: health endpoint must respond 200."""
        import requests
        resp = requests.get(f"{_live_vector_url()}/healthz", timeout=10)
        assert resp.status_code == 200, (
            f"Vector API /healthz returned {resp.status_code}. "
            "Check that search-vector-api is running and VECTOR_SEARCH_API_URL is correct."
        )

    def test_vector_api_returns_project_list(self, app):
        """search-api can fetch the project list from vector-api via VectorSearchClient."""
        from search_api.clients.vector_search_client import VectorSearchClient
        with app.app_context():
            projects = VectorSearchClient.get_projects_list()
        assert isinstance(projects, list), "Expected a list from VectorSearchClient.get_projects_list()"
        # A healthy deployment should have at least one project indexed
        assert len(projects) > 0, "Project list is empty — check that the embedder has run"

    def test_vector_api_returns_document_types(self, app):
        """search-api can fetch document type definitions from vector-api."""
        from search_api.clients.vector_search_client import VectorSearchClient
        with app.app_context():
            doc_types = VectorSearchClient.get_document_types()
        assert isinstance(doc_types, list), "Expected a list from VectorSearchClient.get_document_types()"

    def test_openai_reachable(self, app):
        """search-api can complete a minimal LLM call (verifies API key and endpoint)."""
        openai_key = os.getenv("AZURE_OPENAI_API_KEY") or os.getenv("OPENAI_API_KEY")
        if not openai_key:
            pytest.skip("No OpenAI / Azure OpenAI API key configured")

        from search_api.services.generation.factories import LLMClientFactory
        with app.app_context():
            llm = LLMClientFactory.create_client()
            resp = llm.chat_completion(
                messages=[{"role": "user", "content": "Reply with the single word: ok"}],
                max_tokens=5,
                temperature=0.0,
            )
        assert "choices" in resp, "Expected 'choices' key in LLM response"
        assert len(resp["choices"]) > 0
