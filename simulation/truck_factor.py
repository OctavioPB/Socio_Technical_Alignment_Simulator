"""Truck factor from code authorship (ADR-010), after Avelino et al. (2016).

    G. Avelino, L. Passos, A. Hora, M. T. Valente.  "A novel approach for estimating
    truck factors."  ICPC 2016, arXiv:1604.06766.  Reference tool:
    github.com/aserg-ufmg/Truck-Factor (DOACalculator, AuthorshipInfo,
    GreedyTruckFactor), whose counting rules this module follows.

1. **Degree of Authorship** (Fritz et al. 2014) of developer d on file f:

       DOA(d, f) = 3.293 + 1.098·FA + 0.164·DL − 0.321·ln(1 + AC)

   FA = 1 if d created f.  DL = d's later changes to f (modifications and renames;
   the creating commit is not a delivery).  AC = changes to f by everybody else
   (again excluding the creation).  d is an *author* of f when
   DOA / max_d' DOA > 0.75 and (DOA ≥ 3.293 or d created f).
2. **Truck factor**: while at least 50 % of the files have an author, remove the
   developer who authors the most files; the number removed is the truck factor.

Only files that exist at the end of the log count, renames carry a file's history
to its new path, and vendored / generated paths are dropped (the paper uses GitHub
Linguist; ``DEFAULT_EXCLUDE`` is the approximation here).

Pure: the input is the commit log (author, timestamp, paths with a status), never
file content (ADR-016).  STAS's own push events list added, modified and removed
paths together without a status, so for them "created" means first seen in STAS's
log and deleted files are not removed — documented in ADR-010.
"""

from __future__ import annotations

import fnmatch
import math
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime

DOA_INTERCEPT = 3.293
DOA_FA = 1.098
DOA_DL = 0.164
DOA_AC = 0.321
AUTHOR_NORMALISED_THRESHOLD = 0.75
ORPHAN_COVERAGE = 0.5

# Third-party and generated paths (Avelino et al. drop them with GitHub Linguist).
DEFAULT_EXCLUDE: tuple[str, ...] = (
    "vendor/*",
    "*/vendor/*",
    "node_modules/*",
    "*/node_modules/*",
    "third_party/*",
    "*/third_party/*",
    "*.min.js",
    "*.lock",
    "package-lock.json",
    "*/package-lock.json",
)


@dataclass(frozen=True)
class Commit:
    """One commit.

    ``files`` are touched paths without a status (STAS push events).  When the
    status is known (git ``--name-status``), use ``added`` / ``modified`` /
    ``deleted`` / ``renamed`` (old, new) instead; ``files`` is then treated as
    modified.  ``repo`` namespaces the paths.
    """

    author: str
    ts: datetime
    files: tuple[str, ...] = ()
    sha: str = ""
    repo: str = ""
    added: tuple[str, ...] = ()
    modified: tuple[str, ...] = ()
    deleted: tuple[str, ...] = ()
    renamed: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class TruckFactor:
    value: int
    removed: list[str]  # top authors removed, in order
    n_files: int
    n_authors: int
    coverage_curve: list[float]  # share of files with an author before each removal
    authors_by_file: dict[str, list[str]] = field(repr=False, default_factory=dict)


def doa(first_author: bool, deliveries: int, others: int) -> float:
    """Fritz et al. degree of authorship."""
    return (
        DOA_INTERCEPT
        + DOA_FA * (1.0 if first_author else 0.0)
        + DOA_DL * deliveries
        - DOA_AC * math.log1p(others)
    )


@dataclass
class _History:
    creator: str | None = None
    deliveries: Counter[str] = field(default_factory=Counter)

    def touch(self, author: str) -> None:
        if self.creator is None:
            self.creator = author  # first sighting = creation (no delivery)
        else:
            self.deliveries[author] += 1


def is_excluded(path: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatch(path, p) for p in patterns)


def file_histories(
    commits: Iterable[Commit], exclude: Iterable[str] = DEFAULT_EXCLUDE
) -> dict[str, _History]:
    """Per-file creator and delivery counts of the files alive at the end of the log."""
    patterns = tuple(exclude)
    live: dict[tuple[str, str], _History] = {}

    def key(c: Commit, path: str) -> tuple[str, str]:
        return (c.repo, path)

    for c in sorted(commits, key=lambda c: (c.ts, c.sha, c.author)):
        for old, new in c.renamed:
            hist = live.pop(key(c, old), None) or _History()
            hist.touch(c.author)  # a rename is a delivery of whoever renamed
            live[key(c, new)] = hist
        for path in c.added:
            hist = live.setdefault(key(c, path), _History())
            if hist.creator is None:
                hist.creator = c.author
        for path in {*c.files, *c.modified}:
            live.setdefault(key(c, path), _History()).touch(c.author)
        for path in c.deleted:
            live.pop(key(c, path), None)

    return {
        f"{repo}:{path}" if repo else path: h
        for (repo, path), h in live.items()
        if not is_excluded(path, patterns) and h.creator is not None
    }


def file_authors(
    commits: Iterable[Commit], exclude: Iterable[str] = DEFAULT_EXCLUDE
) -> dict[str, list[str]]:
    """file → its authors (sorted) by normalised degree of authorship."""
    authors: dict[str, list[str]] = {}
    for path, hist in file_histories(commits, exclude).items():
        devs = {hist.creator, *hist.deliveries} - {None}
        total = sum(hist.deliveries.values())
        scores = {
            d: doa(d == hist.creator, hist.deliveries[d], total - hist.deliveries[d])
            for d in devs
        }
        best = max(scores.values())
        authors[path] = sorted(
            d
            for d, s in scores.items()
            if best > 0
            and s / best > AUTHOR_NORMALISED_THRESHOLD
            and (s >= DOA_INTERCEPT or d == hist.creator)
        )
    return authors


def truck_factor(
    commits: Iterable[Commit], exclude: Iterable[str] = DEFAULT_EXCLUDE
) -> TruckFactor:
    """Avelino's greedy truck factor of the files alive at the end of ``commits``.

    Ties between equally prolific authors are broken by id (the reference tool
    takes whichever its hash map yields first), so the result is deterministic.
    No files → truck factor 0.
    """
    authors = file_authors(commits, exclude)
    files = sorted(authors)
    remaining = {d for ds in authors.values() for d in ds}
    removed: list[str] = []
    curve: list[float] = []
    while files:  # ends at the latest when nobody is left (coverage 0)
        covered = sum(1 for f in files if any(d in remaining for d in authors[f]))
        coverage = covered / len(files)
        curve.append(round(coverage, 6))
        if coverage < ORPHAN_COVERAGE:
            break
        load = Counter(d for f in files for d in authors[f] if d in remaining)
        top = min(remaining, key=lambda d: (-load[d], d))
        remaining.discard(top)
        removed.append(top)
    return TruckFactor(
        value=len(removed),
        removed=removed,
        n_files=len(files),
        n_authors=len({d for ds in authors.values() for d in ds}),
        coverage_curve=curve,
        authors_by_file=authors,
    )
