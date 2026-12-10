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
"""Integration test: mock vector API and OpenAI, send a known query, assert response shape.

Uses the Flask test client so the full HTTP stack runs (schema validation,
auth, timeout wrapper, response serialisation). External dependencies are
replaced with deterministic stubs at two levels:

  - SearchService.get_documents_by_query — tests the HTTP layer in isolation
  - VectorSearchClient + LLMClientFactory — tests the service layer in isolation
"""
from concurrent.futures import TimeoutError as _FutureTimeout
from functools import wraps
from unittest.mock import MagicMock, patch

import flask
import pytest


# ---------------------------------------------------------------------------
# Auth bypass
# ---------------------------------------------------------------------------

_TOKEN_DATA = {
    "sub": "test-user",
    "resource_access": {
        # .env sets JWT_OIDC_AUDIENCE=epic-search; sample.env defaults to "account"
        "epic-search": {"roles": ["viewer", "admin"]},
        "account":     {"roles": ["viewer", "admin"]},
        "search-web":  {"roles": ["viewer", "admin"]},
    },
}


@pytest.fixture
def bypass_auth(monkeypatch, app):
    """Bypass Keycloak JWT validation for HTTP-layer integration tests.

    Two-pronged:
    1. Register a before_request hook to inject g.jwt_oidc_token_info and
       g.token_info before any auth decorator can read them.
    2. Patch jwt.requires_auth to a simple pass-through so the real
       JwtManager code doesn't overwrite or validate the injected g values.

    This combination is needed because Auth.require.decorated() applies
    @jwt.requires_auth at request time and the inner jwt_decorated function
    re-reads g.jwt_oidc_token_info.  The before_request hook sets the source
    attribute first; the pass-through just calls the wrapped function without
    doing its own token validation.
    """
    import search_api.auth as _auth_mod

    def _inject_g():
        flask.g.jwt_oidc_token_info = _TOKEN_DATA
        flask.g.token_info = _TOKEN_DATA
        flask.g.authorization_header = "Bearer test-token"

    def _noop_jwt(f):
        @wraps(f)
        def inner(*args, **kwargs):
            return f(*args, **kwargs)
        return inner

    monkeypatch.setattr(_auth_mod.jwt, "requires_auth", _noop_jwt)

    # Flask 3.x raises AssertionError if you call app.before_request() after the
    # first request has been handled.  Directly mutate the underlying dict instead.
    if None not in app.before_request_funcs:
        app.before_request_funcs[None] = []
    app.before_request_funcs[None].insert(0, _inject_g)

    yield

    funcs = app.before_request_funcs.get(None, [])
    if _inject_g in funcs:
        funcs.remove(_inject_g)


# ---------------------------------------------------------------------------
# Known stub responses
# ---------------------------------------------------------------------------

_STUB_RESPONSE = {
    "result": {
        "response": "Brucejack is a gold and silver mine in northwestern BC operated by Pretium Resources.",
        "documents": [
            {
                "document_id": "doc-001",
                "project_id": "brucejack-001",
                "project_name": "Brucejack Gold Mine",
                "document_name": "EA Certificate.pdf",
                "relevance_score": 0.92,
            }
        ],
        "document_chunks": [
            {
                "document_id": "doc-001",
                "content": "The Brucejack Project is a gold mine located in the Skeena region.",
                "relevance_score": 0.89,
            }
        ],
        "metrics": {"total_time_ms": 850},
        "query_type": "general",
    }
}

_SEARCH_PATCH = "search_api.services.search_service.SearchService.get_documents_by_query"
_FEEDBACK_PATCH = "search_api.resources.search.VectorSearchClient.create_feedback_session"


# ---------------------------------------------------------------------------
# HTTP layer tests (SearchService mocked — tests request/response shape)
# ---------------------------------------------------------------------------

class TestSearchEndpointShape:
    """The POST /api/search/query endpoint must return a well-formed JSON response."""

    def _post(self, client, payload):
        return client.post(
            "/api/search/query",
            json=payload,
            headers={"Authorization": "Bearer test-token"},
        )

    def test_200_for_valid_query(self, client, bypass_auth):
        with patch(_SEARCH_PATCH, return_value=_STUB_RESPONSE):
            with patch(_FEEDBACK_PATCH, return_value=None):
                resp = self._post(client, {"query": "what is the brucejack project"})
        assert resp.status_code == 200

    def test_result_key_present(self, client, bypass_auth):
        with patch(_SEARCH_PATCH, return_value=_STUB_RESPONSE):
            with patch(_FEEDBACK_PATCH, return_value=None):
                resp = self._post(client, {"query": "what is the brucejack project"})
        assert "result" in resp.get_json()

    def test_result_has_response_documents_chunks(self, client, bypass_auth):
        with patch(_SEARCH_PATCH, return_value=_STUB_RESPONSE):
            with patch(_FEEDBACK_PATCH, return_value=None):
                resp = self._post(client, {"query": "what is the brucejack project"})
        result = resp.get_json()["result"]
        assert "response" in result
        assert "documents" in result
        assert "document_chunks" in result

    def test_feedback_session_id_added_by_endpoint(self, client, bypass_auth):
        with patch(_SEARCH_PATCH, return_value=_STUB_RESPONSE):
            with patch(_FEEDBACK_PATCH, return_value=None):
                resp = self._post(client, {"query": "what is the brucejack project"})
        assert "feedback_session_id" in resp.get_json()

    def test_400_when_query_missing(self, client, bypass_auth):
        resp = self._post(client, {"projectIds": ["some-id"]})
        assert resp.status_code == 400

    def test_timeout_response_shape(self, client, bypass_auth):
        """When the search exceeds the wall-clock limit the response shape must still be valid."""
        with patch("search_api.resources.search.ThreadPoolExecutor") as mock_ex:
            mock_future = MagicMock()
            mock_future.result.side_effect = _FutureTimeout()
            mock_ex.return_value.__enter__.return_value.submit.return_value = mock_future

            resp = self._post(client, {"query": "slow query"})

        assert resp.status_code == 200
        data = resp.get_json()
        assert data["result"]["metrics"]["wall_timeout"] is True
        assert data["result"]["documents"] == []
        assert data["result"]["document_chunks"] == []
        assert "response" in data["result"]


# ---------------------------------------------------------------------------
# Service layer tests (VectorSearchClient + LLM mocked — tests AIHandler logic)
# ---------------------------------------------------------------------------

_VECTOR_SEARCH_PATCH = "search_api.clients.vector_search_client.VectorSearchClient.search"
_PROJECTS_PATCH     = "search_api.clients.vector_search_client.VectorSearchClient.get_projects_list"
_DOC_TYPES_PATCH    = "search_api.clients.vector_search_client.VectorSearchClient.get_document_types"
_STRATEGIES_PATCH   = "search_api.clients.vector_search_client.VectorSearchClient.get_search_strategies"
_LLM_FACTORY_PATCH  = "search_api.services.generation.factories.LLMClientFactory.create_client"

_MOCK_PROJECTS = [
    {
        "project_id": "brucejack-001",
        "project_name": "Brucejack Gold Mine",
        "project_metadata": {
            "type": "Mines",
            "region": "Skeena",
            "proponent": {"name": "Pretium Resources"},
            "description": "Gold and silver mine in the Skeena region of northwestern BC.",
        },
    }
]

_MOCK_CHUNKS = [
    {
        "document_id": "doc-001",
        "project_id": "brucejack-001",
        "project_name": "Brucejack Gold Mine",
        "document_name": "EA Certificate.pdf",
        "content": "The Brucejack Project EA Certificate was issued in 2015.",
        "relevance_score": 0.91,
    }
]


def _make_llm_mock(summary_text="Brucejack is a gold mine in Skeena, BC."):
    """Build a mock LLM client whose chat_completion returns a minimal valid response."""
    mock_client = MagicMock()

    def _chat_completion(messages, **kwargs):
        # Parameter extraction calls expect JSON; summarisation expects plain text.
        # Return an empty-parameters JSON for extraction and plain text for summarisation.
        last_msg = messages[-1].get("content", "")
        if "json" in last_msg.lower() or "extract" in last_msg.lower():
            content = '{"project_ids": [], "document_type_ids": [], "query_type": "general"}'
        elif "relevant" in last_msg.lower():
            # Relevance check — return "yes"
            content = "yes"
        else:
            content = summary_text
        return {"choices": [{"message": {"content": content}}]}

    mock_client.chat_completion.side_effect = _chat_completion
    return mock_client


class TestAIHandlerWithMockedDependencies:
    """AIHandler.handle() returns the correct structure when external services are mocked."""

    def test_response_shape(self, app):
        from search_api.services.search_service import SearchService

        mock_llm = _make_llm_mock()

        with app.app_context():
            with patch(_PROJECTS_PATCH, return_value=_MOCK_PROJECTS):
                with patch(_DOC_TYPES_PATCH, return_value=[]):
                    with patch(_STRATEGIES_PATCH, return_value={}):
                        with patch(_VECTOR_SEARCH_PATCH, return_value=(_MOCK_CHUNKS, _MOCK_CHUNKS, {"status": "ok"})):
                            with patch(_LLM_FACTORY_PATCH, return_value=mock_llm):
                                result = SearchService.get_documents_by_query(
                                    query="what is the brucejack project",
                                    project_ids=None,
                                    document_type_ids=None,
                                    inference=None,
                                    ranking=None,
                                    search_strategy=None,
                                    mode="ai",
                                    user_location=None,
                                    project_status=None,
                                    years=None,
                                )

        assert "result" in result
        r = result["result"]
        assert "response" in r
        assert "documents" in r
        assert "document_chunks" in r
        assert isinstance(r["documents"], list)
        assert isinstance(r["document_chunks"], list)

    def test_response_text_is_string(self, app):
        from search_api.services.search_service import SearchService

        mock_llm = _make_llm_mock("Brucejack is a gold mine.")

        with app.app_context():
            with patch(_PROJECTS_PATCH, return_value=_MOCK_PROJECTS):
                with patch(_DOC_TYPES_PATCH, return_value=[]):
                    with patch(_STRATEGIES_PATCH, return_value={}):
                        with patch(_VECTOR_SEARCH_PATCH, return_value=(_MOCK_CHUNKS, _MOCK_CHUNKS, {"status": "ok"})):
                            with patch(_LLM_FACTORY_PATCH, return_value=mock_llm):
                                result = SearchService.get_documents_by_query(
                                    query="what is the brucejack project",
                                    project_ids=None,
                                    document_type_ids=None,
                                    inference=None,
                                    ranking=None,
                                    search_strategy=None,
                                    mode="ai",
                                    user_location=None,
                                    project_status=None,
                                    years=None,
                                )

        assert isinstance(result["result"]["response"], str)
        assert len(result["result"]["response"]) > 0
