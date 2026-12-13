"""Socio-technical congruence (ADR-010), after Cataldo, Herbsleb et al.

    M. Cataldo, J. Herbsleb, K. Carley.  "Socio-technical congruence: a framework for
    assessing the impact of technical and work dependencies on software development
    productivity."  ESEM 2008.

Coordination requirements are

    C_R = T_A · T_D · T_Aᵀ

with T_A the developer × file assignment (d changed f) and T_D the file × file
dependency matrix.  T_D comes from **co-change**: two files depend on each other when
at least ``min_cochange`` commits change both (logical coupling); every file depends
on itself, so two developers changing the same file must coordinate.  Commits that
touch more than ``max_commit_files`` paths (bulk renames, formatting, vendoring) are
skipped for co-change, as is usual in logical-coupling studies.

Congruence is the share of required pairs (i, j), i ≠ j, that are actually tied in
the affinity graph (ADR-009).  ``BLOCKS_TICKET_OF`` — a dependency, not an affinity
tie — is a second source of *requirements* (``ticket_pairs``).

This is a **diagnostic, not a guarantee**: a longitudinal replication
(arXiv:2105.08198) found weaker productivity effects than the original studies.

Pure: input is the commit log (paths only, ADR-016) and the graph.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Hashable, Iterable
from dataclasses import dataclass
from itertools import combinations

import networkx as nx

from simulation.truck_factor import DEFAULT_EXCLUDE, Commit, is_excluded

DEFAULT_MIN_COCHANGE = 2
DEFAULT_MAX_COMMIT_FILES = 30

Pair = tuple[str, str]


def _pair(a: str, b: str) -> Pair:
    return (a, b) if a <= b else (b, a)


@dataclass(frozen=True)
class Requirement:
    """A pair of developers who need to coordinate, and why."""

    pair: Pair
    strength: float  # C_R entry (file paths) + number of ticket dependencies
    via_files: bool
    via_tickets: bool


@dataclass(frozen=True)
class Congruence:
    value: float | None  # None when nothing requires coordination
    n_required: int
    n_covered: int
    gaps: list[Requirement]  # uncovered requirements, strongest first


def coordination_requirements(
    commits: Iterable[Commit],
    members: Iterable[str],
    *,
    ticket_pairs: Iterable[tuple[str, str]] = (),
    min_cochange: int = DEFAULT_MIN_COCHANGE,
    max_commit_files: int = DEFAULT_MAX_COMMIT_FILES,
    exclude: Iterable[str] = DEFAULT_EXCLUDE,
) -> dict[Pair, Requirement]:
    """Required coordination pairs among ``members`` (C_R plus ticket dependencies)."""
    team = set(members)
    patterns = tuple(exclude)
    assignment: dict[str, Counter[str]] = defaultdict(Counter)  # file → dev → commits
    cochange: Counter[Pair] = Counter()

    for c in commits:
        if c.author not in team:
            continue
        paths = sorted(
            {
                f"{c.repo}:{p}" if c.repo else p
                for p in (*c.files, *c.added, *c.modified, *(new for _, new in c.renamed))
                if not is_excluded(p, patterns)
            }
        )
        for p in paths:
            assignment[p][c.author] += 1
        if len(paths) <= max_commit_files:
            cochange.update(combinations(paths, 2))

    # T_D: the identity plus co-change edges at or above the support threshold.
    deps: dict[str, set[str]] = {f: {f} for f in assignment}
    for (f, g), n in cochange.items():
        if n >= min_cochange:
            deps[f].add(g)
            deps[g].add(f)

    # C_R[i, j] = Σ_f Σ_g T_A[i, f] T_D[f, g] T_A[j, g]   (binary T_A)
    strength: Counter[Pair] = Counter()
    for f, devs_f in assignment.items():
        for g in deps[f]:
            for i in devs_f:
                for j in assignment[g]:
                    if i < j:
                        strength[(i, j)] += 1
    reqs = {p: Requirement(p, float(s), True, False) for p, s in strength.items()}

    for a, b in ticket_pairs:
        if a == b or a not in team or b not in team:
            continue
        p = _pair(a, b)
        old = reqs.get(p)
        reqs[p] = Requirement(
            p, (old.strength if old else 0.0) + 1.0, bool(old and old.via_files), True
        )
    return reqs


def congruence(requirements: dict[Pair, Requirement], G: nx.Graph) -> Congruence:
    """Share of required pairs that are tied in G (the affinity graph)."""
    if not requirements:
        return Congruence(None, 0, 0, [])
    gaps = [r for p, r in requirements.items() if not G.has_edge(*p)]
    covered = len(requirements) - len(gaps)
    gaps.sort(key=lambda r: (-r.strength, r.pair))
    return Congruence(round(covered / len(requirements), 6), len(requirements), covered, gaps)


def brokered_coverage(gaps: Iterable[Requirement], G_with: nx.Graph, v: Hashable) -> float:
    """Share of uncovered requirements (i, j) the candidate v would broker.

    A gap counts as brokered when v is tied to both i and j — a coordination path of
    length two through the new hire.  0 when there are no gaps.
    """
    gaps = list(gaps)
    if not gaps or v not in G_with:
        return 0.0
    nbrs = set(G_with[v])
    return sum(1 for r in gaps if r.pair[0] in nbrs and r.pair[1] in nbrs) / len(gaps)
