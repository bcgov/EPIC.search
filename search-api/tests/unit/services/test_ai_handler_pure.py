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
"""Unit tests for pure AIHandler class methods.

Three functions under test — all are @classmethods with no network or DB I/O:
  _is_followup_query          — truly pure, no mocks needed
  _match_project_by_query_text — logs via current_app.logger (mocked)
  _match_projects_by_metadata  — logs via current_app.logger (mocked)
"""
from unittest.mock import MagicMock, patch

import pytest

from search_api.services.search_handlers.ai_handler import AIHandler

# Path to mock so logger calls don't require a real Flask app context.
# Always pass new=MagicMock() to patch() — current_app is a Flask proxy that raises
# RuntimeError when introspected outside an application context.
_PATCH_APP = "search_api.services.search_handlers.ai_handler.current_app"


def _mock_app():
    """Return a fresh MagicMock that stands in for current_app."""
    return MagicMock()

# ---------------------------------------------------------------------------
# Shared test data
# ---------------------------------------------------------------------------

_PROJECTS = [
    {"project_id": "p-001", "project_name": "Site C Dam", "project_metadata": {}},
    {"project_id": "p-002", "project_name": "Brucejack Gold Mine", "project_metadata": {}},
    {"project_id": "p-003", "project_name": "Coastal GasLink Pipeline", "project_metadata": {}},
]

_META_PROJECTS = [
    {
        "project_id": "mine-001",
        "project_name": "Red Chris Mine",
        "project_metadata": {
            "type": "Mines",
            "region": "Skeena",
            "proponent": {"name": "Imperial Metals"},
            "currentPhaseName": {"name": "Application Review"},
        },
    },
    {
        "project_id": "energy-001",
        "project_name": "Site C Clean Energy Project",
        "project_metadata": {
            "type": "Energy-Electricity",
            "region": "Peace",
            "proponent": {"name": "BC Hydro"},
            "currentPhaseName": {"name": "Post-Certificate"},
            "eacDecision": {"name": "Certificate Issued"},
        },
    },
    {
        "project_id": "mine-002",
        "project_name": "Kootenay Coal Project",
        "project_metadata": {
            "type": "Mines",
            "region": "Kootenay",
            "proponent": "Teck Resources",
        },
    },
]


# ---------------------------------------------------------------------------
# _is_followup_query
# ---------------------------------------------------------------------------

class TestIsFollowupQuery:
    """Pronoun/prefix detection for conversational follow-up queries."""

    def test_short_pronoun_those(self):
        assert AIHandler._is_followup_query("what are those conditions") is True

    def test_short_pronoun_this(self):
        assert AIHandler._is_followup_query("show me this document") is True

    def test_short_pronoun_they(self):
        assert AIHandler._is_followup_query("when were they submitted") is True

    def test_long_query_pronoun_not_followup(self):
        # > 8 words — the pronoun alone must not trigger
        q = "what environmental conditions relate to those assessment projects in the bc peace region"
        assert AIHandler._is_followup_query(q) is False

    def test_prefix_tell_me_more(self):
        assert AIHandler._is_followup_query("tell me more about the certificate") is True

    def test_prefix_what_about(self):
        assert AIHandler._is_followup_query("what about the approval conditions") is True

    def test_prefix_explain(self):
        assert AIHandler._is_followup_query("explain the process further") is True

    def test_independent_project_query(self):
        assert AIHandler._is_followup_query("what are the conditions for Site C dam") is False

    def test_empty_string(self):
        assert AIHandler._is_followup_query("") is False

    def test_count_query_not_followup(self):
        assert AIHandler._is_followup_query("how many mine projects are active in BC") is False


# ---------------------------------------------------------------------------
# _match_project_by_query_text
# ---------------------------------------------------------------------------

class TestMatchProjectByQueryText:
    """Name-based project matching against the query string."""

    def test_matches_brucejack_by_distinctive_word(self):
        with patch(_PATCH_APP, new=_mock_app()):
            result = AIHandler._match_project_by_query_text(
                "what are the conditions for brucejack mine", _PROJECTS
            )
        assert result == "p-002"

    def test_matches_site_c_via_bigram(self):
        # "site c" is a two-word phrase; single-word matching alone won't work
        # because "c" is too short and "site" is generic — bigram detection handles it
        with patch(_PATCH_APP, new=_mock_app()):
            result = AIHandler._match_project_by_query_text(
                "site c dam environmental impact assessment", _PROJECTS
            )
        assert result == "p-001"

    def test_matches_coastal_gaslink(self):
        with patch(_PATCH_APP, new=_mock_app()):
            result = AIHandler._match_project_by_query_text(
                "documents for coastal gaslink", _PROJECTS
            )
        assert result == "p-003"

    def test_generic_query_returns_none(self):
        with patch(_PATCH_APP, new=_mock_app()):
            result = AIHandler._match_project_by_query_text(
                "how many mine projects are active in bc", _PROJECTS
            )
        assert result is None

    def test_return_score_true_gives_score_above_threshold(self):
        with patch(_PATCH_APP, new=_mock_app()):
            pid, score = AIHandler._match_project_by_query_text(
                "brucejack project overview", _PROJECTS, return_score=True
            )
        assert pid == "p-002"
        assert score >= 0.33

    def test_return_score_no_match_gives_none_and_zero(self):
        with patch(_PATCH_APP, new=_mock_app()):
            pid, score = AIHandler._match_project_by_query_text(
                "mines in the lower mainland", _PROJECTS, return_score=True
            )
        assert pid is None
        assert score == 0.0

    def test_empty_project_list_returns_none(self):
        with patch(_PATCH_APP, new=_mock_app()):
            result = AIHandler._match_project_by_query_text("brucejack conditions", [])
        assert result is None

    def test_returns_string_project_id(self):
        with patch(_PATCH_APP, new=_mock_app()):
            result = AIHandler._match_project_by_query_text(
                "brucejack project overview", _PROJECTS
            )
        assert isinstance(result, str)


# ---------------------------------------------------------------------------
# _match_projects_by_metadata
# ---------------------------------------------------------------------------

class TestMatchProjectsByMetadata:
    """Multi-dimensional metadata scoring (type, region, proponent, status, decision)."""

    def test_mine_type_in_skeena(self):
        with patch(_PATCH_APP, new=_mock_app()):
            result = AIHandler._match_projects_by_metadata(
                "mine projects in skeena", _META_PROJECTS
            )
        assert "mine-001" in result
        assert "energy-001" not in result

    def test_energy_type_in_peace(self):
        with patch(_PATCH_APP, new=_mock_app()):
            result = AIHandler._match_projects_by_metadata(
                "energy projects in the peace region", _META_PROJECTS
            )
        assert "energy-001" in result
        assert "mine-001" not in result

    def test_proponent_keyword_match(self):
        with patch(_PATCH_APP, new=_mock_app()):
            result = AIHandler._match_projects_by_metadata(
                "projects by bc hydro", _META_PROJECTS
            )
        assert "energy-001" in result

    def test_mine_in_kootenay(self):
        with patch(_PATCH_APP, new=_mock_app()):
            result = AIHandler._match_projects_by_metadata(
                "mines in kootenay", _META_PROJECTS
            )
        assert "mine-002" in result
        assert "energy-001" not in result

    def test_proponent_as_string_not_dict(self):
        # Teck Resources is stored as a plain string, not {"name": "..."} — both forms must work
        with patch(_PATCH_APP, new=_mock_app()):
            result = AIHandler._match_projects_by_metadata(
                "proponent teck resources", _META_PROJECTS
            )
        assert "mine-002" in result

    def test_no_detectable_dimension_returns_empty(self):
        with patch(_PATCH_APP, new=_mock_app()):
            result = AIHandler._match_projects_by_metadata(
                "what is this project about", _META_PROJECTS
            )
        assert result == []

    def test_result_is_list_of_string_ids(self):
        with patch(_PATCH_APP, new=_mock_app()):
            result = AIHandler._match_projects_by_metadata(
                "mine projects in skeena", _META_PROJECTS
            )
        assert isinstance(result, list)
        assert all(isinstance(pid, str) for pid in result)

    def test_result_capped_at_15(self):
        # 20 mine projects all in Skeena — only the top 15 should be returned
        big_pool = [
            {
                "project_id": f"mine-{i:03d}",
                "project_name": f"Skeena Mine Project {i}",
                "project_metadata": {"type": "Mines", "region": "Skeena"},
            }
            for i in range(20)
        ]
        with patch(_PATCH_APP, new=_mock_app()):
            result = AIHandler._match_projects_by_metadata("mines in skeena", big_pool)
        assert len(result) <= 15
