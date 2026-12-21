#!/usr/bin/env python3
# Imports pypi_drift, whose idea of a member's shipped files decides which pull requests a
# library's notes list, and through it pypi_members, which needs `packaging` — so this
# script declares the same PEP 723 dependency and runs the same way, `uv run --script`.
# /// script
# requires-python = ">=3.11"
# dependencies = ["packaging>=25"]
# ///
"""Draft the release notes for a release tag (ADR-0043).

The notes have two parts. The summaries at the top, new features, changes and bug fixes,
are written by hand, so this script gives only their headings and a hint on what goes
under each. Below them it lists the pull requests merged since the previous release,
grouped by the commit type the commit grammar puts in front of each squash commit.
Between the two, it collects the `Upgrade:` lines of those pull requests, what users
and deployments must do to upgrade. The authors write them in the descriptions while the
release a change lands in is still unknown; the tag range decides it.

Each release lists only the pull requests that touched its own files. For the platform,
`ghga/X.Y.Z`, those are the services, the front end, the charts and the lock file. The
libraries and tools have notes of their own, so the platform's notes only name the ones
that changed, with their new version and a link to their release. A library or tool
lists the pull requests that changed what it ships, the files the drift gate checks.

The platform's notes also list each service whose `DB_VERSION` changed, and whether
every migration in between can be unapplied, so that a rollback knows when it needs a
backup restore vs a backward migration.

Most of them have a `name/x.y.z` tag on the PyPI lane. The companions have none: they
are released with the platform, so drafting a platform release also tags each companion
with the platform version and drafts its release, unless nothing it ships has changed.

The previous release is the highest tag of the same name below this one. A final
release compares with the previous final release, a candidate with any earlier tag. A
final tag without a GitHub release does not count: deleting the draft abandons the
release, and its changes then go to the next one. A first release compares with the
first platform tag before it.

Only final releases are drafted. The notes of a candidate can still be printed, to see
what changed since the previous one.

Usage (`uv run --script`, so the PEP 723 block above resolves):
    uv run --script scripts/release_notes.py ghga/15.4.0
    uv run --script scripts/release_notes.py hexkit/8.7.0 --previous hexkit/8.6.0
    uv run --script scripts/release_notes.py ghga/15.4.0 --draft   # companions too; `gh`
"""

from __future__ import annotations

import argparse
import ast
import dataclasses
import functools
import os
import pathlib
import re
import subprocess
import sys
import tomllib
from collections.abc import Callable
from dataclasses import dataclass

from packaging.version import InvalidVersion, Version

from affected_targets import _canonical
from check_upgrade_note import upgrade_notes
from pypi_drift import shipped_prefixes
from pypi_members import _find_member, _lane, pypi_members

ROOT = pathlib.Path(__file__).resolve().parents[1]

PLATFORM = "ghga"

# What the platform release consists of besides its lane's members in libs/ and tools/.
# The lock file counts because a dependency update changes the images.
PLATFORM_ROOTS = ("services/", "frontend/", "deploy/", "uv.lock")

# A service's entry point, which sets its `DB_VERSION`, with its migrations beside it.
SERVICE_MAIN = re.compile(r"^services/[^/]+/src/(?P<package>[^/]+)/main\.py$")

# The class that migrates a service's database to version n.
MIGRATION_CLASS = re.compile(r"^V(?P<version>\d+)Migration$")

# The commit types of the commit grammar (docs/conventions.md), in the order their
# pull requests are listed, each with its subheading.
PR_HEADINGS = {
    "feat": "Features",
    "fix": "Fixes",
    "docs": "Documentation",
    "refactor": "Refactoring",
    "test": "Tests",
    "chore": "Chores",
}

# Conventional Commits types the grammar does not use; it counts them as `chore`.
CHORE_ALIASES = {"perf", "ci", "build", "style"}

CONVENTIONAL = re.compile(
    r"^(?P<type>[a-z]+)(?:\((?P<scope>[^)]*)\))?(?P<breaking>!)?:\s*(?P<text>.+)$"
)
PR_SUFFIX = re.compile(r"\s*\(#(?P<pr>\d+)\)$")
BREAKING_FOOTER = re.compile(r"^BREAKING[ -]CHANGE:", re.MULTILINE)

# The subject GitHub gives a merge commit. Squashing is the rule on `dev`, but hotfixes
# into `main` and some Renovate pull requests are merged this way.
MERGED_PR = re.compile(
    r"^Merge pull request #(?P<pr>\d+) from [^/\s]+/(?P<branch>\S+)$"
)

# A merge from one of these is a release merge or a back-merge, not a change of its own:
# the pull requests it brings in are listed one by one.
INTEGRATION_BRANCHES = {"dev", "main"}

UPGRADE_HINT = (
    "<!-- Collected from the `Upgrade:` lines of the pull requests. Check each against"
    " the charts, the config and the CLI before publishing. -->"
)

INTRO = (
    "<!-- Summarise each section in a few short sentences for users: no pull request"
    " numbers, no minor changes or refactorings, and one item for a feature that spans"
    " several services or pull requests. Delete a section with nothing worth saying,"
    " and these comments. -->"
)


@dataclass(frozen=True)
class Entry:
    """One pull request, or one commit that came in without one."""

    kind: str
    scope: str | None
    text: str
    pr: int | None
    breaking: bool
    files: tuple[str, ...]
    # What an upgrade requires, from the `Upgrade:` lines of the commit message; see
    # with_descriptions for those of the pull request.
    upgrade: tuple[str, ...] = ()


@dataclass(frozen=True)
class Layout:
    """How the libraries and tools divide between the releases, as their markers say."""

    # Path prefixes of the platform release.
    platform: tuple[str, ...]
    # Tag name to path, for each platform-lane member with notes of its own.
    companions: dict[str, str]
    # Tag name to path, for each library and tool that is not part of the platform.
    components: dict[str, str]


@dataclass(frozen=True)
class Summary:
    """One hand-written section at the top of the notes."""

    heading: str
    hint: str
    applies: Callable[[list[Entry]], bool]


SUMMARIES = (
    Summary(
        "New features",
        "<!-- What users can do now that they could not before. -->",
        lambda entries: any(e.kind == "feat" for e in entries),
    ),
    Summary(
        "Changes",
        "<!-- Changes in behaviour users will notice, breaking ones first. -->",
        lambda entries: any(
            e.kind not in {"feat", "fix"} or e.breaking for e in entries
        ),
    ),
    Summary(
        "Bug fixes",
        "<!-- The fixes users will notice. -->",
        lambda entries: any(e.kind == "fix" for e in entries),
    ),
)


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=ROOT, check=True, capture_output=True, text=True
    ).stdout


def _parse_version(text: str) -> Version | None:
    try:
        return Version(text)
    except InvalidVersion:
        return None


def previous_tag(tag: str, released: frozenset[str] | None = None) -> str | None:
    """Finds the release a tag's notes compare with.

    Args:
        tag: The release tag, e.g. `ghga/15.4.0` or `hexkit/8.7.0`.
        released: The tags that have a GitHub release, drafts included. A final tag
            missing from it was abandoned and is skipped. None counts every tag.

    Returns:
        The highest tag of the same name below `tag`, skipping release candidates
        unless `tag` is one itself, and abandoned final releases. Without one, the
        first platform tag before `tag`,
        so that a first release lists what was merged since the monorepo's first
        release rather than the history imported from the old repositories. None when
        there is neither.
    """
    name, _, text = tag.rpartition("/")
    current = Version(text)
    earlier = {}
    for version, other in _tags(name):
        if version >= current:
            continue
        if version.is_prerelease and not current.is_prerelease:
            continue
        if released is not None and not version.is_prerelease and other not in released:
            continue
        earlier[version] = other
    if earlier:
        return earlier[max(earlier)]
    return next((other for _, other in _tags(PLATFORM) if _precedes(other, tag)), None)


def _tags(name: str) -> list[tuple[Version, str]]:
    """Lists the tags `name/<version>`, lowest version first."""
    tags = []
    for other in _git("tag", "--list", f"{name}/*").split():
        version = _parse_version(other.removeprefix(f"{name}/"))
        if version is not None:
            tags.append((version, other))
    return sorted(tags)


def _precedes(ref: str, tag: str) -> bool:
    """Tells whether `ref` is in the history of `tag`, at an earlier commit."""
    if _git("rev-parse", f"{ref}^{{commit}}") == _git("rev-parse", f"{tag}^{{commit}}"):
        return False
    try:
        _git("merge-base", "--is-ancestor", ref, tag)
    except subprocess.CalledProcessError:
        return False
    return True


def _branch_kind(branch: str) -> str:
    """Reads the commit type from a branch name such as `upload/feat/add-endpoints`."""
    for part in branch.split("/"):
        if part in PR_HEADINGS:
            return part
        if part == "hotfix":
            return "fix"
    return "chore"


def _entry(subject: str, body: str, files: list[str], kind: str = "chore") -> Entry:
    """Makes an entry from a commit subject or pull request title in the commit grammar.

    Args:
        subject: E.g. `feat(ucs)!: add UCS endpoints (#207)`.
        body: The rest of the message, searched for a `BREAKING CHANGE:` footer and
            `Upgrade:` lines.
        files: The files the change touched.
        kind: The commit type to use when `subject` does not name one.
    """
    pr = None
    if match := PR_SUFFIX.search(subject):
        pr = int(match["pr"])
        subject = subject[: match.start()]
    scope, breaking, text = None, False, subject
    match = CONVENTIONAL.match(subject)
    if match and (match["type"] in PR_HEADINGS or match["type"] in CHORE_ALIASES):
        kind = match["type"] if match["type"] in PR_HEADINGS else "chore"
        scope, breaking, text = (
            match["scope"] or None,
            bool(match["breaking"]),
            match["text"],
        )
    breaking = breaking or bool(BREAKING_FOOTER.search(body))
    upgrade = tuple(upgrade_notes(body))
    return Entry(kind, scope, text, pr, breaking, tuple(files), upgrade)


def _merged_entry(
    match: re.Match[str], subject: str, body: str, files: list[str]
) -> Entry:
    """Makes an entry from a commit with GitHub's merge subject, using the PR title."""
    title = next((line for line in body.splitlines() if line.strip()), subject)
    return _entry(
        f"{title} (#{match['pr']})", body, files, _branch_kind(match["branch"])
    )


def entries(previous: str, tag: str) -> list[Entry]:
    """Lists the changes between two refs, oldest first.

    A pull request merged with a merge commit is one entry, and the commits it brought
    in are not listed again. Release merges and back-merges between `dev` and `main`
    are skipped, while the pull requests they bring in are listed.
    """
    log = _git(
        "log",
        "--reverse",
        "--name-only",
        "--format=%x1e%H%x1f%P%x1f%s%x1f%b%x1f",
        f"{previous}..{tag}",
    )
    commits: list[tuple[str, list[str], str, str, list[str]]] = []
    for record in log.split("\x1e")[1:]:
        sha, parent_list, subject, body, file_list = record.split("\x1f")
        commits.append((sha, parent_list.split(), subject, body, file_list.split()))

    merged: dict[str, Entry] = {}
    absorbed: set[str] = set()
    for sha, parents, subject, body, _ in commits:
        match = MERGED_PR.match(subject)
        if len(parents) != 2 or not match or match["branch"] in INTEGRATION_BRANCHES:
            continue
        absorbed.update(_git("rev-list", f"{parents[0]}..{parents[1]}").split())
        brought_in = _git("diff", "--name-only", parents[0], sha).split()
        merged[sha] = _merged_entry(match, subject, body, brought_in)

    result = []
    for sha, parents, subject, body, files in commits:
        if sha in merged:
            result.append(merged[sha])
        elif len(parents) == 1 and sha not in absorbed:
            # A squash that kept GitHub's merge subject still names its pull request.
            match = MERGED_PR.match(subject)
            if match:
                result.append(_merged_entry(match, subject, body, files))
            else:
                result.append(_entry(subject, body, files))
    return result


@functools.cache
def pr_description(pr: int) -> str:
    """Fetches the description of pull request `pr` through `gh`."""
    repo = os.environ.get("GITHUB_REPOSITORY", "ghga-de/ghga")
    return subprocess.run(
        ["gh", "api", f"repos/{repo}/pulls/{pr}", "--jq", '.body // ""'],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


@functools.cache
def release_tags() -> frozenset[str]:
    """Lists the tags that have a GitHub release, drafts included, through `gh`."""
    repo = os.environ.get("GITHUB_REPOSITORY", "ghga-de/ghga")
    return frozenset(
        subprocess.run(
            ["gh", "release", "list", "--repo", repo, "--limit", "10000",
             "--json", "tagName", "--jq", ".[].tagName"],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.split()
    )  # fmt: skip


def _released(strict: bool) -> frozenset[str] | None:
    """Fetches `release_tags`, or None when GitHub cannot be reached and not `strict`.

    Raises:
        SystemExit: if `strict` and the releases cannot be listed.
    """
    try:
        return release_tags()
    except (OSError, subprocess.CalledProcessError) as error:
        reason = getattr(error, "stderr", None) or error
        if strict:
            sys.exit(f"error: cannot list the GitHub releases: {reason}")
        print(
            f"warning: cannot list the GitHub releases ({reason}); the previous"
            " release may be one that was abandoned",
            file=sys.stderr,
        )
        return None


def with_descriptions(changes: list[Entry], strict: bool) -> list[Entry]:
    """Takes the upgrade notes of each pull request from its description.

    The author writes them there, and a commit message has them only if whoever merged
    copied them over. So the commit message counts only for a commit without a pull
    request, and when GitHub cannot be reached while the notes are just printed.

    Raises:
        SystemExit: if `strict` and a description cannot be fetched.
    """
    result = []
    for index, entry in enumerate(changes):
        if entry.pr is None:
            result.append(entry)
            continue
        try:
            body = pr_description(entry.pr)
        except (OSError, subprocess.CalledProcessError) as error:
            reason = getattr(error, "stderr", None) or error
            if strict:
                sys.exit(
                    f"error: cannot fetch the description of #{entry.pr}: {reason}"
                )
            print(
                f"warning: cannot fetch pull request descriptions ({reason}); the"
                " upgrade notes come from the commit messages only",
                file=sys.stderr,
            )
            return result + changes[index:]
        result.append(dataclasses.replace(entry, upgrade=tuple(upgrade_notes(body))))
    return result


def select(changes: list[Entry], prefixes: tuple[str, ...]) -> list[Entry]:
    """Keeps the changes that touched a file under one of `prefixes`."""
    return [e for e in changes if any(f.startswith(prefixes) for f in e.files)]


def layout() -> Layout:
    """Reads the `[tool.ghga]` markers of the libraries and tools (ADR-0033).

    A platform-lane member is part of the platform, unless it declares `notes = true`:
    then it is a companion, released with the platform but with notes of its own.
    """
    platform, companions, components = list(PLATFORM_ROOTS), {}, {}
    for root in ("libs", "tools"):
        for manifest in sorted((ROOT / root).glob("*/pyproject.toml")):
            path = str(manifest.parent.relative_to(ROOT))
            data = tomllib.loads(manifest.read_text())
            markers = data.get("tool", {}).get("ghga", {})
            name = _canonical(data["project"]["name"])
            if _lane(root, markers) != "platform":
                components[name] = path
            elif markers.get("notes"):
                companions[name] = path
                components[name] = path
            else:
                platform.append(f"{path}/")
    return Layout(tuple(platform), companions, components)


def release_prefixes(name: str) -> tuple[str, ...]:
    """Finds the files a release of `name` consists of, e.g. `hexkit` or `ghga`.

    Raises:
        SystemExit: if `name` is neither the platform, a companion nor a PyPI-lane
            member, or what the member ships cannot be established.
    """
    parts = layout()
    if name == PLATFORM:
        return parts.platform
    path = parts.companions.get(name)
    if path is None:
        member = _find_member(name, pypi_members())
        if member is None:
            sys.exit(f"error: {name} is not the platform or a member with releases")
        path = member.path
    prefixes = shipped_prefixes(path)
    if not prefixes:
        sys.exit(f"error: cannot establish what {path} ships")
    return prefixes


def _member_version(ref: str, path: str) -> str | None:
    """Reads the version a member declares at `ref`, None if it did not exist there."""
    try:
        manifest = _git("show", f"{ref}:{path}/pyproject.toml")
    except subprocess.CalledProcessError:
        return None
    return tomllib.loads(manifest).get("project", {}).get("version")


def component_lines(previous: str, tag: str) -> list[str]:
    """Lists the libraries and tools whose shipped files changed for a platform release.

    Each shows its version at `tag`, linked to its release when that is tagged and the
    version is new. A companion takes the platform version, so it shows no earlier one.
    """
    changed = _git("diff", "--name-only", previous, tag).split()
    repo = os.environ.get("GITHUB_REPOSITORY", "ghga-de/ghga")
    platform_version = tag.rpartition("/")[2]
    parts = layout()
    lines = []
    for name, path in parts.components.items():
        prefixes = shipped_prefixes(path) or (f"{path}/",)
        if not any(f.startswith(prefixes) for f in changed):
            continue
        if name in parts.companions:
            now, before, note = platform_version, None, ""
        else:
            now = _member_version(tag, path) or "?"
            before = _member_version(previous, path)
            if before is None:
                note = " (new)"
            elif before == now:
                note = " (changed, same version)"
            else:
                note = f" (was {before})"
        label = f"{name} {now}"
        # Unbumped, the version's release predates these changes, so it is not linked.
        if before != now and _has_tag(f"{name}/{now}"):
            label = f"[{label}](https://github.com/{repo}/releases/tag/{name}/{now})"
        lines.append(f"- {label}{note}")
    return lines


def _show(ref: str, path: str) -> str | None:
    """Reads a file at `ref`, None if it did not exist there."""
    try:
        return _git("show", f"{ref}:{path}")
    except subprocess.CalledProcessError:
        return None


def _db_version(ref: str, path: str) -> int | None:
    """Reads the `DB_VERSION` a service's `main.py` sets at `ref`, None if it sets none."""
    source = _show(ref, path)
    if source is None:
        return None
    for node in ast.parse(source, filename=path).body:
        if not isinstance(node, ast.Assign | ast.AnnAssign):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        named = any(isinstance(t, ast.Name) and t.id == "DB_VERSION" for t in targets)
        value = node.value
        if named and isinstance(value, ast.Constant) and isinstance(value.value, int):
            return value.value
    return None


def _reversible(node: ast.ClassDef) -> bool:
    """Tells whether a class lists `Reversible` among its bases.

    Only the direct bases count, which is enough while every migration names
    `Reversible` itself rather than inheriting it from a base of its own.
    """
    names = (
        base.id if isinstance(base, ast.Name) else getattr(base, "attr", None)
        for base in node.bases
    )
    return "Reversible" in names


def _migrations(ref: str, package: str) -> dict[int, bool]:
    """Finds the `V<n>Migration` classes in a service's `migrations/` package at `ref`.

    The source is parsed, not imported, so the service's dependencies are not needed.

    Returns:
        For each version with a class, whether that class can be unapplied.
    """
    found = {}
    listing = _git("ls-tree", "-r", "--name-only", ref, "--", f"{package}/migrations/")
    for path in listing.splitlines():
        if not path.endswith(".py"):
            continue
        for node in ast.parse(_git("show", f"{ref}:{path}"), filename=path).body:
            if isinstance(node, ast.ClassDef) and (
                match := MIGRATION_CLASS.match(node.name)
            ):
                found[int(match["version"])] = _reversible(node)
    return found


def migration_lines(previous: str, tag: str) -> list[str]:
    """Lists the services whose `DB_VERSION` changed for a platform release.

    Each shows both versions and, for an upgrade, whether every migration in between
    can be unapplied, naming those that cannot. A service without `DB_VERSION` at
    `previous` counts as version 1, which hexkit records before the first migration.
    A last line names the services whose rollback to `previous` needs a backup restore.
    """
    services = {}
    listing = _git("ls-tree", "-r", "--name-only", tag, "--", "services/")
    for path in listing.splitlines():
        if match := SERVICE_MAIN.match(path):
            services[_canonical(match["package"])] = path
    lines, restore = [], []
    for name, main in sorted(services.items()):
        now = _db_version(tag, main)
        before = _db_version(previous, main) or 1
        if now is None or now == before:
            continue
        line = f"- {name}: from {before} to {now}"
        if now > before:
            classes = _migrations(tag, main.rpartition("/")[0])
            blocking = [
                f"V{version}" if version in classes else f"no V{version}Migration"
                for version in range(before + 1, now + 1)
                if not classes.get(version)
            ]
            if blocking:
                line += f", not reversible ({', '.join(blocking)})"
                restore.append(name)
            else:
                line += ", reversible"
        lines.append(line)
    if restore:
        version = previous.removeprefix(f"{PLATFORM}/")
        lines += [
            "",
            f"Rolling back to {version} needs a backup restore for {', '.join(restore)}.",
        ]
    return lines


def notes(
    tag: str, previous: str | None = None, github: bool | None = None
) -> tuple[str, bool]:
    """Writes the notes for `tag`, compared with `previous` or the previous tag.

    `github` says whether the notes consult GitHub, for the upgrade notes in the pull
    request descriptions and for the releases that tell an abandoned tag: True requires
    it, False reads only the commit messages and the tags, and None tries GitHub and
    falls back to them.

    Returns:
        The notes, and whether there is anything to release: False only when there is
        a previous release and no pull request since changed what `tag` ships.
    """
    if previous is None:
        released = None if github is False else _released(strict=bool(github))
        previous = previous_tag(tag, released)
    if previous is None:
        return render(tag, None, []), True
    name = tag.rpartition("/")[0]
    changes = select(entries(previous, tag), release_prefixes(name))
    if github is not False:
        changes = with_descriptions(changes, strict=bool(github))
    components = component_lines(previous, tag) if name == PLATFORM else []
    migrations = migration_lines(previous, tag) if name == PLATFORM else []
    return render(tag, previous, changes, components, migrations), bool(changes)


def companion_releases(
    platform_tag: str, github: bool | None = None
) -> list[tuple[str, str, bool]]:
    """Tags the companions at a platform tag, locally, and writes their notes.

    A companion with nothing changed since its previous release is left out, and a tag
    made for it here is removed again.

    Returns:
        For each companion to release, its tag, its notes, and whether the tag was made
        here and so still has to be pushed.
    """
    version = platform_tag.rpartition("/")[2]
    releases = []
    for name in layout().companions:
        tag = f"{name}/{version}"
        created = not _has_tag(tag)
        if created:
            _git("tag", tag, f"{platform_tag}^{{commit}}")
        text, changed = notes(tag, github=github)
        if changed:
            releases.append((tag, text, created))
        elif created:
            _git("tag", "--delete", tag)
    return releases


def _has_tag(tag: str) -> bool:
    try:
        _git("rev-parse", "--verify", "--quiet", f"refs/tags/{tag}")
    except subprocess.CalledProcessError:
        return False
    return True


def _line(entry: Entry, name: str, note: str | None = None) -> str:
    """Return the list line of `entry`, or of its upgrade note `note`, as written."""
    # A library's own name as scope says nothing in that library's notes.
    scope = f"**{entry.scope}:** " if entry.scope and entry.scope != name else ""
    pr = f" (#{entry.pr})" if entry.pr else ""
    if note is not None:
        return f"- {scope}{note}{pr}"
    breaking = "**Breaking:** " if entry.breaking else ""
    text = entry.text[:1].upper() + entry.text[1:]
    return f"- {breaking}{scope}{text}{pr}"


def render(
    tag: str,
    previous: str | None,
    changes: list[Entry],
    components: list[str] | None = None,
    migrations: list[str] | None = None,
) -> str:
    """Writes the notes: summary headings to fill in, the upgrade notes, the database
    migrations and the libraries and tools that changed, if given, then the pull
    requests by type."""
    name = tag.rpartition("/")[0]
    lines = [INTRO, ""]
    for summary in SUMMARIES:
        if previous is None or summary.applies(changes):
            lines += [f"## {summary.heading}", "", summary.hint, ""]
    upgrade = [_line(e, name, note) for e in changes for note in e.upgrade]
    if upgrade:
        lines += ["## Upgrade notes", "", UPGRADE_HINT, "", *upgrade, ""]
    if migrations:
        lines += ["## Database migrations", "", *migrations, ""]
    if components:
        lines += ["## Libraries and tools", "", *components, ""]

    lines += ["## Pull requests", ""]
    if previous is None:
        lines += [f"No earlier `{name}/` release to compare with.", ""]
    elif not changes:
        lines += ["No pull request changed what this release ships.", ""]
    for kind, heading in PR_HEADINGS.items():
        # Stable, so the entries stay in merge order behind the breaking ones.
        group = sorted(
            (e for e in changes if e.kind == kind), key=lambda e: not e.breaking
        )
        if group:
            lines += [f"### {heading}", "", *(_line(e, name) for e in group), ""]
    return "\n".join(lines)


def draft(tag: str, text: str) -> None:
    """Creates the draft release for a final `tag`, leaving an existing one untouched.

    Only the platform's releases may become the repository's latest release; otherwise
    a library release would take that badge from the platform.
    """
    exists = (
        subprocess.run(
            ["gh", "release", "view", tag], cwd=ROOT, capture_output=True
        ).returncode
        == 0
    )
    if exists:
        print(f"{tag} already has a release, left as it is")
        return
    name, _, version = tag.rpartition("/")
    title = f"GHGA {version}" if name == PLATFORM else f"{name} {version}"
    latest = name == PLATFORM
    command = [
        "gh", "release", "create", tag,
        "--draft", "--verify-tag",
        "--title", title,
        "--notes-file", "-",
        f"--latest={str(latest).lower()}",
    ]  # fmt: skip
    subprocess.run(command, cwd=ROOT, input=text, text=True, check=True)
    print(f"drafted the release {title} for {tag}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("tag", help="the release tag, e.g. ghga/15.4.0 or hexkit/8.7.0")
    parser.add_argument(
        "--previous",
        help="the ref to compare with, instead of the previous tag of the same name",
    )
    parser.add_argument(
        "--draft",
        action="store_true",
        help="create the draft GitHub release instead of printing the notes; for a"
        " platform tag, also tag and draft the companions; final releases only",
    )
    args = parser.parse_args(argv)

    name, _, text = args.tag.rpartition("/")
    version = _parse_version(text)
    if not name or name == "packages" or version is None:
        sys.exit(f"error: {args.tag} is not a release tag of the platform or a member")
    if args.draft and version.is_prerelease:
        sys.exit(f"error: {args.tag} is a prerelease; only final releases are drafted")
    release_prefixes(name)
    if not _has_tag(args.tag):
        sys.exit(f"error: no tag {args.tag} in this clone")

    if not args.draft:
        print(notes(args.tag, args.previous)[0], end="")
        return 0
    # A draft must not lose an upgrade note because GitHub was briefly unreachable.
    # The companions are tagged first, so that the platform's notes can link them.
    companions = companion_releases(args.tag, True) if name == PLATFORM else []
    draft(args.tag, notes(args.tag, args.previous, github=True)[0])
    for tag, companion_text, created in companions:
        if created:
            # Pushed with the workflow token, the tag starts no release run.
            _git("push", "origin", f"refs/tags/{tag}")
        draft(tag, companion_text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
