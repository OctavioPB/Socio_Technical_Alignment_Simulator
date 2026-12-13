"""Truck factor of a local git repository (ADR-010 validation tool).

    python -m simulation.scripts.truck_factor_git <repo> [--before 2015-07-15] [--rev HEAD]

Reads ``git log --name-status`` (paths and statuses only, never content) and runs
``simulation.truck_factor``.  Authors are identified by the lower-cased author name,
so trivial aliases (same name, different e-mail) merge; the reference tool also
merges aliases.  Used to check STAS against values published by Avelino et al.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from datetime import datetime

from simulation.truck_factor import Commit, truck_factor

_SEP = "\x1e"


def git_commits(repo: str, rev: str = "HEAD", before: str | None = None) -> list[Commit]:
    cmd = [
        "git", "-C", repo, "log", rev, "--no-merges", "--find-renames", "--name-status",
        f"--format={_SEP}%H%x09%an%x09%aI",
    ]
    if before:
        cmd.append(f"--before={before}")
    out = subprocess.run(cmd, check=True, capture_output=True).stdout.decode("utf-8", "replace")
    commits = []
    for block in out.split(_SEP)[1:]:
        lines = [ln for ln in block.splitlines() if ln.strip()]
        sha, author, ts = lines[0].split("\t")
        added, modified, deleted, renamed = [], [], [], []
        for ln in lines[1:]:
            parts = ln.split("\t")
            status = parts[0][0]
            if status == "A":
                added.append(parts[1])
            elif status in "MT":
                modified.append(parts[1])
            elif status == "D":
                deleted.append(parts[1])
            elif status == "R":
                renamed.append((parts[1], parts[2]))
            elif status == "C":
                added.append(parts[2])
        commits.append(
            Commit(
                author=author.strip().lower(), ts=datetime.fromisoformat(ts), sha=sha,
                added=tuple(added), modified=tuple(modified),
                deleted=tuple(deleted), renamed=tuple(renamed),
            )
        )
    return commits


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("repo")
    parser.add_argument("--rev", default="HEAD")
    parser.add_argument("--before", default=None)
    args = parser.parse_args(argv)
    tf = truck_factor(git_commits(args.repo, args.rev, args.before))
    print(f"truck_factor={tf.value} files={tf.n_files} authors={tf.n_authors}")
    print("removed:", ", ".join(tf.removed))
    print("coverage:", tf.coverage_curve)
    return 0


if __name__ == "__main__":
    sys.exit(main())
