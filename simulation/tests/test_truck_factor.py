"""ADR-010 truck factor (Avelino et al. 2016): DOA rules, the greedy algorithm, and
reproduction of published values on two repositories of the paper's dataset."""

from __future__ import annotations

import gzip
import json
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from simulation.truck_factor import Commit, doa, file_authors, truck_factor

FIXTURES = Path(__file__).parent / "fixtures"
T0 = datetime(2024, 1, 1, tzinfo=UTC)


def _c(author: str, day: int, *files: str, **status: tuple) -> Commit:
    return Commit(author=author, ts=T0 + timedelta(days=day), files=files, sha=f"{day}", **status)


def _load(name: str) -> list[Commit]:
    rows = json.loads(gzip.decompress((FIXTURES / name).read_bytes()))
    return [
        Commit(
            author=r["a"],
            ts=datetime.fromisoformat(r["t"]),
            sha=r["s"],
            added=tuple(r["A"]),
            modified=tuple(r["M"]),
            deleted=tuple(r["D"]),
            renamed=tuple(tuple(p) for p in r["R"]),
        )
        for r in rows
    ]


class TestDoa:
    def test_formula(self) -> None:
        assert doa(True, 2, 3) == pytest.approx(3.293 + 1.098 + 0.328 - 0.321 * math.log(4))

    def test_creator_is_author(self) -> None:
        assert file_authors([_c("ana", 0, "a.py")]) == {"a.py": ["ana"]}

    def test_heavy_maintainer_displaces_creator(self) -> None:
        commits = [_c("ana", 0, "a.py")] + [_c("bo", d, "a.py") for d in range(1, 21)]
        # ana: 3.293 + 1.098 − 0.321·ln 21 = 3.414; bo: 3.293 + 3.28 = 6.573
        assert file_authors(commits) == {"a.py": ["bo"]}

    def test_shared_authorship(self) -> None:
        commits = [_c("ana", 0, "a.py"), _c("bo", 1, "a.py"), _c("bo", 2, "a.py")]
        # ana 4.391 − 0.321 ln 3 = 4.038; bo 3.293 + 0.328 = 3.621; 3.621/4.038 > 0.75
        assert file_authors(commits) == {"a.py": ["ana", "bo"]}

    def test_creation_is_not_a_delivery(self) -> None:
        # one creating commit: DL = 0, AC = 0 → DOA = 3.293 + 1.098
        commits = [_c("ana", 0, added=("a.py",)), _c("bo", 1, modified=("a.py",))]
        assert file_authors(commits) == {"a.py": ["ana", "bo"]}  # 4.391 vs 3.457 → 0.79

    def test_deleted_files_leave_the_file_set(self) -> None:
        commits = [_c("ana", 0, added=("a.py", "b.py")), _c("ana", 1, deleted=("b.py",))]
        assert set(file_authors(commits)) == {"a.py"}

    def test_rename_keeps_history(self) -> None:
        commits = [
            _c("ana", 0, added=("old.py",)),
            _c("bo", 1, renamed=(("old.py", "new.py"),)),
        ]
        assert file_authors(commits) == {"new.py": ["ana", "bo"]}

    def test_vendored_paths_are_excluded(self) -> None:
        commits = [_c("ana", 0, "src/a.py", "vendor/lib.js", "web/app.min.js")]
        assert set(file_authors(commits)) == {"src/a.py"}

    def test_repo_namespaces_paths(self) -> None:
        commits = [
            Commit("ana", T0, ("README.md",), repo="org/a"),
            Commit("bo", T0, ("README.md",), repo="org/b"),
        ]
        assert file_authors(commits) == {"org/a:README.md": ["ana"], "org/b:README.md": ["bo"]}


class TestTruckFactor:
    def test_single_owner(self) -> None:
        tf = truck_factor([_c("ana", d, f"f{d}.py") for d in range(5)])
        assert tf.value == 1 and tf.removed == ["ana"]

    def test_two_halves(self) -> None:
        # 4 files each; removing one owner leaves exactly 50 % covered (not < 50 %)
        commits = [_c("ana", d, f"a{d}.py") for d in range(4)]
        commits += [_c("bo", 10 + d, f"b{d}.py") for d in range(4)]
        tf = truck_factor(commits)
        assert tf.value == 2
        assert tf.coverage_curve == [1.0, 0.5, 0.0]

    def test_majority_owner(self) -> None:
        commits = [_c("ana", d, f"a{d}.py") for d in range(6)]
        commits += [_c("bo", 10 + d, f"b{d}.py") for d in range(2)]
        commits += [_c("cy", 20 + d, f"c{d}.py") for d in range(2)]
        tf = truck_factor(commits)
        assert tf.value == 1 and tf.removed == ["ana"]  # 4/10 left < 50 %

    def test_tie_broken_by_id(self) -> None:
        commits = [_c("zed", 0, "a.py"), _c("amy", 1, "b.py")]
        assert truck_factor(commits).removed[0] == "amy"

    def test_no_files(self) -> None:
        assert truck_factor([]).value == 0

    def test_order_of_input_does_not_matter(self) -> None:
        commits = [_c("ana", 0, "a.py"), _c("bo", 1, "a.py"), _c("bo", 2, "b.py")]
        assert truck_factor(commits) == truck_factor(list(reversed(commits)))


class TestPublishedValues:
    """Avelino et al. (ICPC 2016) report TF = 2 for jashkenas/backbone and TF = 1 for
    less/less.js.  Fixtures: their git logs up to 2015-07-15 (paths + statuses, author
    names pseudonymised), extracted with simulation/scripts/truck_factor_git.py."""

    def test_backbone(self) -> None:
        tf = truck_factor(_load("backbone_log_2015-07-15.json.gz"))
        assert tf.value == 2

    def test_lessjs(self) -> None:
        tf = truck_factor(_load("lessjs_log_2015-07-15.json.gz"))
        assert tf.value == 1
