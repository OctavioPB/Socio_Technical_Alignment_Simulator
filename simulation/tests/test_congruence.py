"""ADR-010 socio-technical congruence (C_R = T_A·T_D·T_Aᵀ)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import networkx as nx
import pytest

from simulation.congruence import brokered_coverage, congruence, coordination_requirements
from simulation.truck_factor import Commit

T0 = datetime(2024, 1, 1, tzinfo=UTC)
TEAM = ["ana", "bo", "cy", "di"]


def _c(author: str, day: int, *files: str) -> Commit:
    return Commit(author=author, ts=T0 + timedelta(days=day), files=files, sha=str(day))


def _commits() -> list[Commit]:
    """ana & bo share api.py; cy & di share db.py; api.py and db.py co-change twice."""
    return [
        _c("ana", 0, "api.py"),
        _c("bo", 1, "api.py"),
        _c("cy", 2, "db.py"),
        _c("di", 3, "db.py"),
        _c("ana", 4, "api.py", "db.py"),
        _c("cy", 5, "api.py", "db.py"),
    ]


class TestRequirements:
    def test_same_file_requires_coordination(self) -> None:
        reqs = coordination_requirements([_c("ana", 0, "a.py"), _c("bo", 1, "a.py")], TEAM)
        assert set(reqs) == {("ana", "bo")}
        assert reqs[("ana", "bo")].via_files and not reqs[("ana", "bo")].via_tickets

    def test_cochange_links_developers_of_coupled_files(self) -> None:
        reqs = coordination_requirements(_commits(), TEAM)
        # api.py ~ db.py (2 co-changes) → everybody depends on everybody
        assert set(reqs) == {
            ("ana", "bo"), ("ana", "cy"), ("ana", "di"),
            ("bo", "cy"), ("bo", "di"), ("cy", "di"),
        }

    def test_cochange_below_support_is_ignored(self) -> None:
        reqs = coordination_requirements(_commits(), TEAM, min_cochange=3)
        # ana and cy touched both files, so they still meet everyone directly
        assert ("bo", "di") not in reqs
        assert ("ana", "bo") in reqs and ("cy", "di") in reqs

    def test_bulk_commits_do_not_create_coupling(self) -> None:
        bulk = [_c("ana", d, *[f"f{i}.py" for i in range(40)]) for d in range(3)]
        bulk += [_c("bo", 10, "f0.py"), _c("cy", 11, "f1.py")]
        reqs = coordination_requirements(bulk, TEAM, max_commit_files=30)
        assert ("bo", "cy") not in reqs  # f0 ~ f1 only through 40-file commits

    def test_strength_is_the_cr_entry(self) -> None:
        reqs = coordination_requirements(
            [_c("ana", 0, "a.py", "b.py"), _c("bo", 1, "a.py", "b.py")], TEAM, min_cochange=2
        )
        # T_A rows (1,1), T_D = [[1,1],[1,1]] → C_R[ana, bo] = 4
        assert reqs[("ana", "bo")].strength == 4.0

    def test_ticket_dependencies_are_requirements(self) -> None:
        reqs = coordination_requirements([], TEAM, ticket_pairs=[("di", "ana")])
        assert set(reqs) == {("ana", "di")}
        assert reqs[("ana", "di")].via_tickets and not reqs[("ana", "di")].via_files

    def test_non_members_are_ignored(self) -> None:
        reqs = coordination_requirements(
            [_c("ana", 0, "a.py"), _c("zoe", 1, "a.py")], TEAM, ticket_pairs=[("ana", "zoe")]
        )
        assert reqs == {}


class TestCongruence:
    def test_full_congruence_when_every_required_pair_communicates(self) -> None:
        reqs = coordination_requirements(_commits(), TEAM)
        result = congruence(reqs, nx.complete_graph(TEAM))
        assert result.value == 1.0 and result.gaps == []

    def test_partial(self) -> None:
        reqs = coordination_requirements(_commits(), TEAM)
        G = nx.Graph([("ana", "bo"), ("cy", "di"), ("ana", "cy")])
        result = congruence(reqs, G)
        assert result.value == pytest.approx(0.5)
        assert {g.pair for g in result.gaps} == {("ana", "di"), ("bo", "cy"), ("bo", "di")}

    def test_no_requirements_is_undefined(self) -> None:
        assert congruence({}, nx.complete_graph(TEAM)).value is None

    def test_gaps_sorted_strongest_first(self) -> None:
        reqs = coordination_requirements(_commits(), TEAM, ticket_pairs=[("bo", "di")])
        gaps = congruence(reqs, nx.Graph()).gaps
        assert gaps[0].pair == ("bo", "di") or gaps[0].strength >= gaps[-1].strength
        assert [g.strength for g in gaps] == sorted((g.strength for g in gaps), reverse=True)


class TestBrokeredCoverage:
    def test_candidate_tied_to_both_ends_covers_the_gap(self) -> None:
        reqs = coordination_requirements(_commits(), TEAM)
        G = nx.Graph([("ana", "bo"), ("cy", "di"), ("ana", "cy")])
        gaps = congruence(reqs, G).gaps  # (ana,di), (bo,cy), (bo,di)
        G.add_edges_from([("x", "bo"), ("x", "di")])
        assert brokered_coverage(gaps, G, "x") == pytest.approx(1 / 3)

    def test_no_gaps(self) -> None:
        assert brokered_coverage([], nx.Graph([("x", "a")]), "x") == 0.0
