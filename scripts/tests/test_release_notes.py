"""Tests for release_notes.py: which pull requests a release lists, and how.

The history mimics the repo's: squash commits on `dev`, a pull request merged with a
merge commit, and a release merge whose pull requests must be listed one by one.
"""

import itertools
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import release_notes
from release_notes import Entry, Layout

SHIPPED = ("libs/demo/src/", "libs/demo/pyproject.toml", "libs/demo/README")

# git orders the log by commit date, and commits made within one second tie.
_seconds = itertools.count(1_700_000_000, 60)


def _git(repo: Path, *args: str) -> str:
    date = f"{next(_seconds)} +0000"
    return subprocess.run(
        ["git", "-c", "user.name=test", "-c", "user.email=test@example.org", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date},
    ).stdout.strip()


def _commit(repo: Path, path: str, message: str, content: str | None = None) -> None:
    """Commits a change to `path`: `content`, or else one more line."""
    file = repo / path
    file.parent.mkdir(parents=True, exist_ok=True)
    if content is None:
        content = file.read_text() + "x\n" if file.exists() else "x\n"
    file.write_text(content)
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", message)


def _pyproject(name: str, version: str, markers: str = "") -> str:
    manifest = f'[project]\nname = "{name}"\nversion = "{version}"\n'
    return manifest + (f"[tool.ghga]\n{markers}\n" if markers else "")


@pytest.fixture(autouse=True)
def descriptions(monkeypatch):
    """No test reaches GitHub: a PR's description is looked up here, empty if absent."""
    found: dict[int, str] = {}
    monkeypatch.setattr(release_notes, "pr_description", lambda pr: found.get(pr, ""))
    return found


@pytest.fixture(autouse=True)
def deleted_releases(monkeypatch):
    """No test reaches GitHub: every tag has a release, except the ones added here."""
    deleted: set[str] = set()

    def release_tags():
        return frozenset(release_notes._git("tag", "--list").split()) - deleted

    monkeypatch.setattr(release_notes, "release_tags", release_tags)
    return deleted


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A repo with a platform and a library release, and a mixed history between."""
    _git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "libs/demo").mkdir(parents=True)
    (tmp_path / "libs/demo/pyproject.toml").write_text(_pyproject("demo", "1.0.0"))
    _commit(tmp_path, "libs/demo/src/demo.py", "initial")
    _git(tmp_path, "tag", "ghga/1.0.0")
    _git(tmp_path, "tag", "demo/1.0.0")

    _commit(tmp_path, "libs/demo/src/demo.py", "feat(demo): add a thing (#1)")
    _commit(tmp_path, "services/s/app.py", "fix(s): repair the service (#2)")
    _commit(tmp_path, "libs/demo/tests/test_demo.py", "docs: explain the tests (#3)")

    _git(tmp_path, "switch", "-q", "-c", "hotfix/crash")
    _commit(tmp_path, "libs/demo/src/demo.py", "wip")
    _commit(tmp_path, "libs/demo/src/demo.py", "more wip")
    _git(tmp_path, "switch", "-q", "main")
    _git(
        tmp_path,
        "merge", "-q", "--no-ff", "hotfix/crash",
        "-m", "Merge pull request #4 from ghga-de/hotfix/crash",
        "-m", "Fix the crash",
    )  # fmt: skip
    _git(tmp_path, "tag", "ghga/1.1.0-rc.1")

    _git(tmp_path, "switch", "-q", "-c", "dev")
    _commit(
        tmp_path,
        "libs/demo/pyproject.toml",
        "chore(demo): bump the version (#6)",
        _pyproject("demo", "1.1.0"),
    )
    _git(tmp_path, "switch", "-q", "main")
    _git(
        tmp_path,
        "merge", "-q", "--no-ff", "dev",
        "-m", "Merge pull request #5 from ghga-de/dev",
        "-m", "Release 1.1.0",
    )  # fmt: skip

    _commit(
        tmp_path,
        "libs/demo/src/demo.py",
        "feat(demo)!: drop the old API (#7)\n\nBREAKING CHANGE: `old` is gone",
    )

    # Types outside the grammar, as older history and hand-named branches have them.
    _git(tmp_path, "switch", "-q", "-c", "feature/old-style")
    _commit(tmp_path, "services/s/app.py", "Old style")
    _git(tmp_path, "switch", "-q", "main")
    _git(
        tmp_path,
        "merge", "-q", "--no-ff", "feature/old-style",
        "-m", "Merge pull request #8 from ghga-de/feature/old-style",
        "-m", "Add the old style",
    )  # fmt: skip
    _commit(tmp_path, "libs/demo/src/demo.py", "Feature/pypi publish (#9)")

    _git(tmp_path, "tag", "ghga/1.1.0")
    _git(tmp_path, "tag", "demo/1.1.0")
    monkeypatch.setattr(release_notes, "ROOT", tmp_path)
    return tmp_path


def _entry(kind="chore", text="x", pr=None, breaking=False, scope=None, upgrade=()):
    return Entry(kind, scope, text, pr, breaking, (), tuple(upgrade))


def test_final_release_compares_with_the_previous_final_release(repo):
    """Candidates in between are skipped, so a final release lists its whole cycle."""
    assert release_notes.previous_tag("ghga/1.1.0") == "ghga/1.0.0"


def test_candidate_compares_with_the_previous_candidate(repo):
    assert release_notes.previous_tag("ghga/1.1.0-rc.2") == "ghga/1.1.0-rc.1"


def test_first_platform_release_has_nothing_to_compare_with(repo):
    assert release_notes.previous_tag("ghga/1.0.0") is None


def test_first_member_release_compares_with_the_first_platform_tag(repo):
    """Not with nothing: that would list the history imported from the old repos."""
    _git(repo, "tag", "other/1.0.0", "ghga/1.1.0")
    assert release_notes.previous_tag("other/1.0.0") == "ghga/1.0.0"


def test_first_final_platform_release_compares_with_the_first_candidate(repo):
    _git(repo, "tag", "--delete", "ghga/1.0.0")
    assert release_notes.previous_tag("ghga/1.1.0") == "ghga/1.1.0-rc.1"


def test_final_release_skips_an_abandoned_release(repo):
    """A tag whose release was deleted stays, but its changes go to the next release."""
    _git(repo, "tag", "ghga/1.0.5", "ghga/1.1.0-rc.1")
    assert release_notes.previous_tag("ghga/1.1.0") == "ghga/1.0.5"
    released = frozenset({"ghga/1.0.0", "ghga/1.1.0"})
    assert release_notes.previous_tag("ghga/1.1.0", released) == "ghga/1.0.0"


def test_no_platform_tag_before_a_first_release(repo):
    """A platform tag at the same commit or later is no starting point."""
    _git(repo, "tag", "early/1.0.0", "ghga/1.0.0")
    assert release_notes.previous_tag("early/1.0.0") is None


def test_history_lists_every_pull_request_once(repo):
    """The merged branch's commits and the release merge are not entries of their own."""
    entries = release_notes.entries("ghga/1.0.0", "ghga/1.1.0")
    assert [e.pr for e in entries] == [1, 2, 3, 4, 6, 7, 8, 9]


def test_merged_pull_request_takes_title_and_kind_from_the_merge(repo):
    """A merge commit's PR title is in its body, and its type in the branch name."""
    merged = release_notes.entries("ghga/1.0.0", "ghga/1.1.0")[3]
    assert (merged.kind, merged.text, merged.pr) == ("fix", "Fix the crash", 4)
    assert merged.files == ("libs/demo/src/demo.py",)


def test_platform_lists_only_services_front_end_and_charts(repo):
    """Libraries and tools are dependencies of the platform, with notes of their own."""
    entries = release_notes.entries("ghga/1.0.0", "ghga/1.1.0")
    selected = release_notes.select(entries, release_notes.layout().platform)
    assert [e.pr for e in selected] == [2, 8]


def test_library_lists_only_what_changed_its_shipped_files(repo):
    """Tests and other members do not ship in the wheel, so they are left out."""
    entries = release_notes.entries("demo/1.0.0", "demo/1.1.0")
    selected = release_notes.select(entries, SHIPPED)
    assert [e.pr for e in selected] == [1, 4, 6, 7, 9]


def test_unknown_types_are_listed_as_chores(repo):
    """Neither the merged branch's `feature/` nor the squash's `Feature/` is a type."""
    entries = release_notes.entries("ghga/1.0.0", "ghga/1.1.0")
    unknown = [(e.kind, e.text, e.pr) for e in entries if e.pr in {8, 9}]
    assert unknown == [
        ("chore", "Add the old style", 8),
        ("chore", "Feature/pypi publish", 9),
    ]
    notes = release_notes.render("ghga/1.1.0", "ghga/1.0.0", entries)
    chores = notes.split("### Chores\n\n")[1]
    assert "- Add the old style (#8)\n- Feature/pypi publish (#9)" in chores


@pytest.mark.parametrize(
    ("subject", "body", "expected"),
    [
        (
            "feat(ucs): add endpoints (#9)",
            "",
            ("feat", "ucs", "add endpoints", 9, False),
        ),
        ("fix!: drop a field", "", ("fix", None, "drop a field", None, True)),
        (
            "refactor: tidy",
            "BREAKING CHANGE: x",
            ("refactor", None, "tidy", None, True),
        ),
        ("ci: pin an action (#3)", "", ("chore", None, "pin an action", 3, False)),
        ("Update the lock (#8)", "", ("chore", None, "Update the lock", 8, False)),
        ("note: not a type", "", ("chore", None, "note: not a type", None, False)),
        # Types outside the grammar keep their whole subject as the text.
        (
            "Feat: capital type (#10)",
            "",
            ("chore", None, "Feat: capital type", 10, False),
        ),
        (
            "feature(ucs): long form",
            "",
            ("chore", None, "feature(ucs): long form", None, False),
        ),
        ("fix(ucs) no colon", "", ("chore", None, "fix(ucs) no colon", None, False)),
        ("[adr] Fold ADRs (#206)", "", ("chore", None, "[adr] Fold ADRs", 206, False)),
        (
            "UCS: Allow locking (GSI-2445) (#69)",
            "",
            ("chore", None, "UCS: Allow locking (GSI-2445)", 69, False),
        ),
        ("wip", "", ("chore", None, "wip", None, False)),
    ],
)
def test_subject_parsing(subject, body, expected):
    entry = release_notes._entry(subject, body, [])
    assert (entry.kind, entry.scope, entry.text, entry.pr, entry.breaking) == expected


@pytest.mark.parametrize(
    ("branch", "kind"),
    [
        ("feat/GSI-1-add-x", "feat"),
        ("upload/fix/repair", "fix"),
        ("hotfix/crash", "fix"),
        ("renovate/minio-images", "chore"),
        ("feature/pypi-publish", "chore"),
        ("bugfix/crash", "chore"),
        ("fixes/typo", "chore"),
        ("fix_broken_links", "chore"),
        ("GSI-2596-release-notes", "chore"),
        ("dependabot/pip/requests-2.33.0", "chore"),
    ],
)
def test_branch_kind(branch, kind):
    assert release_notes._branch_kind(branch) == kind


def test_render_leaves_out_empty_headings():
    notes = release_notes.render("demo/1.1.0", "demo/1.0.0", [_entry("feat", pr=1)])
    assert "## New features" in notes
    assert "### Features\n\n- X (#1)" in notes
    for heading in ("## Changes", "## Bug fixes", "### Fixes", "### Chores"):
        assert heading not in notes


def test_render_lists_breaking_changes_first_and_drops_the_own_scope():
    entries = [
        _entry("feat", "add a", 1, scope="demo"),
        _entry("feat", "drop b", 2, breaking=True, scope="other"),
    ]
    notes = release_notes.render("demo/1.1.0", "demo/1.0.0", entries)
    assert "- **Breaking:** **other:** Drop b (#2)\n- Add a (#1)" in notes
    assert "## Changes" in notes  # a breaking change is a change users notice


def test_upgrade_lines_are_read_from_the_body():
    """Several `Upgrade:` lines each give a note; a folded one is joined back into one."""
    body = (
        "- Rename the flag\n\n"
        "Upgrade: rename `--db` to `--db-name`\n"
        "Upgrade: set `config.db_name` from\n"
        "  `mongodb.dbName` instead\n"
        "BREAKING CHANGE: `--db` is gone"
    )
    entry = release_notes._entry("feat(ucs)!: rename (#9)", body, [])
    assert entry.upgrade == (
        "rename `--db` to `--db-name`",
        "set `config.db_name` from `mongodb.dbName` instead",
    )


def test_upgrade_in_running_text_is_no_note():
    entry = release_notes._entry("fix: x", "- An Upgrade: in a bullet", [])
    assert entry.upgrade == ()


def test_render_lists_upgrade_notes_above_the_pull_requests():
    entries = [
        _entry("chore", "a", 1, scope="ucs", upgrade=["drop `x`"]),
        _entry("fix", "b", 2),
    ]
    notes = release_notes.render("ghga/1.1.0", "ghga/1.0.0", entries)
    section = notes.split("## Upgrade notes\n\n")[1].split("## Pull requests")[0]
    assert "- **ucs:** drop `x` (#1)" in section
    assert "(#2)" not in section


def test_render_without_upgrade_notes_has_no_section():
    notes = release_notes.render("ghga/1.1.0", "ghga/1.0.0", [_entry("fix", pr=1)])
    assert "## Upgrade notes" not in notes


@pytest.fixture
def renamed_flag(repo, monkeypatch):
    """A release `ghga/1.2.0` with one PR, #20, whose commit message has no note."""
    monkeypatch.setattr(release_notes, "shipped_prefixes", lambda path: SHIPPED)
    _commit(repo, "services/s/app.py", "chore(s): rename a flag (#20)\n\n- Rename it")
    _git(repo, "tag", "ghga/1.2.0")
    return repo


def test_upgrade_note_reaches_the_release_it_landed_in(renamed_flag, descriptions):
    """The version is not known when the note is written; the tag range decides it."""
    descriptions[20] = "Renames it.\r\n\r\nUpgrade: rename `--a` to `--b`\r\n"
    text, _ = release_notes.notes("ghga/1.2.0", github=True)
    assert "- **s:** rename `--a` to `--b` (#20)" in text
    earlier, _ = release_notes.notes("ghga/1.1.0", github=True)
    assert "## Upgrade notes" not in earlier


def test_description_wins_over_the_commit_message(descriptions):
    """Whoever merged may have copied the lines, dropped them or left them stale."""
    descriptions.update({1: "Upgrade: from the PR", 2: "Upgrade: none"})
    changes = [
        _entry(pr=1, upgrade=["from the commit"]),
        _entry(pr=2, upgrade=["copied, then the PR said none"]),
        _entry(pr=None, upgrade=["pushed without a PR"]),
    ]
    taken = release_notes.with_descriptions(changes, strict=True)
    assert [e.upgrade for e in taken] == [
        ("from the PR",),
        (),
        ("pushed without a PR",),
    ]


def test_unreachable_github_fails_a_draft(renamed_flag, monkeypatch):
    def offline(pr):
        raise OSError("no network")

    monkeypatch.setattr(release_notes, "pr_description", offline)
    with pytest.raises(SystemExit, match="description of #20"):
        release_notes.notes("ghga/1.2.0", github=True)


def test_unreachable_github_falls_back_to_the_commit_messages(capsys, monkeypatch):
    def offline(pr):
        raise OSError("no network")

    monkeypatch.setattr(release_notes, "pr_description", offline)
    changes = [_entry(pr=1, upgrade=["copied at merge"]), _entry(pr=2)]
    assert release_notes.with_descriptions(changes, strict=False) == changes
    assert capsys.readouterr().err.count("warning:") == 1


def _offline():
    raise OSError("no network")


def test_unlisted_releases_fail_a_draft(repo, monkeypatch):
    monkeypatch.setattr(release_notes, "release_tags", _offline)
    with pytest.raises(SystemExit, match="cannot list the GitHub releases"):
        release_notes.notes("ghga/1.1.0", github=True)


def test_unlisted_releases_count_every_tag(
    renamed_flag, capsys, monkeypatch, deleted_releases
):
    """Printed notes still come out offline; every tag then counts as a release."""
    _git(renamed_flag, "tag", "ghga/1.0.5", "ghga/1.1.0-rc.1")
    deleted_releases.add("ghga/1.0.5")
    skipping = release_notes.notes("ghga/1.1.0")
    counting = release_notes.notes("ghga/1.1.0", "ghga/1.0.5")
    assert skipping != counting
    monkeypatch.setattr(release_notes, "release_tags", _offline)
    assert release_notes.notes("ghga/1.1.0") == counting
    assert "cannot list the GitHub releases" in capsys.readouterr().err


def test_render_without_previous_release_offers_every_summary():
    notes = release_notes.render("ghga/1.0.0", None, [])
    for heading in ("## New features", "## Changes", "## Bug fixes"):
        assert heading in notes
    assert "No earlier `ghga/` release to compare with." in notes


@pytest.fixture
def companions(repo, monkeypatch):
    """Three companions: `demo` changed, `idle` did not, `fresh` was never released.

    `fresh` shares its files with `demo`, so it has changes since the first platform
    tag, which its first release compares with.
    """
    members = {"demo": "libs/demo", "idle": "libs/idle", "fresh": "libs/demo"}
    monkeypatch.setattr(
        release_notes,
        "layout",
        lambda: Layout(release_notes.PLATFORM_ROOTS, members, members),
    )
    monkeypatch.setattr(
        release_notes, "shipped_prefixes", lambda path: (f"{path}/src/",)
    )
    _git(repo, "tag", "--delete", "demo/1.1.0")
    _git(repo, "tag", "idle/1.0.0", "ghga/1.0.0")
    return repo


def test_companions_are_tagged_and_released_with_the_platform(companions):
    """A companion takes the platform version, unless it has nothing to release."""
    releases = release_notes.companion_releases("ghga/1.1.0")
    assert [(tag, created) for tag, _, created in releases] == [
        ("demo/1.1.0", True),
        ("fresh/1.1.0", True),
    ]
    assert "- Add a thing (#1)" in releases[0][1]
    assert "- **demo:** Add a thing (#1)" in releases[1][1]
    assert _git(companions, "rev-parse", "demo/1.1.0^{commit}") == _git(
        companions, "rev-parse", "ghga/1.1.0^{commit}"
    )


def test_unchanged_companion_keeps_no_tag(companions):
    release_notes.companion_releases("ghga/1.1.0")
    assert _git(companions, "tag", "--list", "idle/*") == "idle/1.0.0"


def test_companion_after_an_abandoned_release_is_released(companions, deleted_releases):
    """An abandoned release does not hide the changes made before it."""
    _git(companions, "tag", "demo/1.0.5", "ghga/1.1.0")
    deleted_releases.add("demo/1.0.5")
    releases = release_notes.companion_releases("ghga/1.1.0")
    assert "demo/1.1.0" in [tag for tag, _, _ in releases]


def test_existing_companion_tag_is_reused(companions):
    _git(companions, "tag", "demo/1.1.0", "ghga/1.1.0")
    releases = release_notes.companion_releases("ghga/1.1.0")
    assert ("demo/1.1.0", False) in [(tag, created) for tag, _, created in releases]


def test_platform_names_the_libraries_and_tools_that_changed(repo, monkeypatch):
    """Their changes are in their own notes; the platform's give version and link."""
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    monkeypatch.setattr(
        release_notes,
        "shipped_prefixes",
        lambda path: (f"{path}/src/", f"{path}/pyproject.toml"),
    )
    for path, name, version in [
        ("libs/idle", "idle", "2.0.0"),
        ("libs/other", "other", "3.0.0"),
    ]:
        (repo / path).mkdir(parents=True)
        (repo / path / "pyproject.toml").write_text(_pyproject(name, version))
    (repo / "tools/steward").mkdir(parents=True)
    (repo / "tools/steward/pyproject.toml").write_text(
        _pyproject("steward_kit", "0.0.0", 'release = "platform"\nnotes = true')
    )
    _commit(repo, "tools/steward/src/kit.py", "chore: add members (#10)")
    _git(repo, "tag", "ghga/1.2.0")

    _commit(repo, "libs/demo/src/demo.py", "fix(demo): no bump yet (#11)")
    _commit(
        repo,
        "libs/other/pyproject.toml",
        "chore: bump (#12)",
        _pyproject("other", "3.1.0"),
    )
    _commit(repo, "tools/steward/src/kit.py", "feat: kit thing (#13)")
    _commit(
        repo,
        "libs/newlib/pyproject.toml",
        "feat: newlib (#14)",
        _pyproject("newlib", "1.0.0"),
    )
    _commit(repo, "services/s/app.py", "fix(s): service only (#15)")
    _git(repo, "tag", "ghga/1.3.0")
    _git(repo, "tag", "other/3.1.0")

    assert release_notes.component_lines("ghga/1.2.0", "ghga/1.3.0") == [
        "- demo 1.1.0 (changed, same version)",
        "- newlib 1.0.0 (new)",
        "- [other 3.1.0](https://github.com/ghga-de/ghga/releases/tag/other/3.1.0)"
        " (was 3.0.0)",
        "- steward-kit 1.3.0",
    ]
    text, _ = release_notes.notes("ghga/1.3.0")
    assert text.index("## Libraries and tools") < text.index("## Pull requests")
    assert "fix(demo)" not in text and "No bump yet" not in text
    assert "Service only (#15)" in text


REVERSIBLE = ("MigrationDefinition", "Reversible")


def _migration(version: int, *bases: str) -> str:
    """The source of a migration class `V<version>Migration` with these bases."""
    return f"class V{version}Migration({', '.join(bases)}):\n    version = {version}\n"


def _service(repo: Path, path: str, db_version: int | None, *classes: str) -> None:
    """Writes a service's `main.py`, with `DB_VERSION` if given, and its migrations."""
    package = repo / "services" / path
    package.mkdir(parents=True, exist_ok=True)
    setting = f"DB_VERSION = {db_version}\n" if db_version else ""
    (package / "main.py").write_text(f'"""Entry point"""\n\n{setting}')
    if classes:
        (package / "migrations").mkdir(exist_ok=True)
        (package / "migrations/definitions.py").write_text("\n\n".join(classes))


def _release(repo: Path, tag: str, message: str) -> None:
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", message)
    _git(repo, "tag", tag)


@pytest.fixture
def services(repo, monkeypatch):
    """Platform releases 1.2.0 to 1.5.0 that change the database versions.

    - 1.3.0: wps from 2 to 3 and the new auth-service at 2, all reversible
    - 1.4.0: ifrs from 2 to 3, not reversible, and wps from 3 to 4 without a class
    - 1.5.0: no database version changed
    """
    monkeypatch.setattr(release_notes, "shipped_prefixes", lambda path: SHIPPED)
    wps = "work-package-service/src/wps"
    wps_classes = (_migration(2, *REVERSIBLE), _migration(3, *REVERSIBLE))

    # Two services at version 2, and one without a database
    _service(repo, wps, 2, wps_classes[0])
    _service(repo, "ifrs/src/ifrs", 2, _migration(2, *REVERSIBLE))
    _service(repo, "ucs/src/ucs", None)
    _release(repo, "ghga/1.2.0", "chore: add the services (#30)")

    # Reversible only; auth-service names `Reversible` through its module
    _service(repo, wps, 3, *wps_classes)
    auth_class = _migration(2, "MigrationDefinition", "migrations.Reversible")
    _service(repo, "auth-service/src/auth_service", 2, auth_class)
    _release(repo, "ghga/1.3.0", "feat: migrate wps and auth (#31)")

    # ifrs's V3 is not reversible, and wps's V4 has no class
    ifrs_classes = (_migration(2, *REVERSIBLE), _migration(3, "MigrationDefinition"))
    _service(repo, "ifrs/src/ifrs", 3, *ifrs_classes)
    _service(repo, wps, 4, *wps_classes)
    _release(repo, "ghga/1.4.0", "feat: migrate ifrs and wps (#32)")

    # No database version changes
    _commit(repo, "services/s/app.py", "fix(s): repair it again (#33)")
    _git(repo, "tag", "ghga/1.5.0")
    return repo


def test_reversible_migrations_need_no_restore(services):
    """A service without `DB_VERSION` before counts as version 1."""
    assert release_notes.migration_lines("ghga/1.2.0", "ghga/1.3.0") == [
        "- auth-service: from 1 to 2, reversible",
        "- wps: from 2 to 3, reversible",
    ]


def test_irreversible_migration_needs_a_restore(services):
    """A version whose class cannot be found counts as not reversible."""
    assert release_notes.migration_lines("ghga/1.3.0", "ghga/1.4.0") == [
        "- ifrs: from 2 to 3, not reversible (V3)",
        "- wps: from 3 to 4, not reversible (no V4Migration)",
        "",
        "Rolling back to 1.3.0 needs a backup restore for ifrs, wps.",
    ]

    # The section is in the notes, above the pull requests
    text, _ = release_notes.notes("ghga/1.4.0")
    section = text.split("## Database migrations\n\n")[1].split("## Pull requests")[0]
    assert section.startswith("- ifrs: from 2 to 3, not reversible (V3)\n")


def test_release_without_migrations_has_no_section(services):
    assert release_notes.migration_lines("ghga/1.4.0", "ghga/1.5.0") == []
    text, _ = release_notes.notes("ghga/1.5.0")
    assert "## Database migrations" not in text


def test_layout_follows_the_markers(tmp_path, monkeypatch):
    """ADR-0033's markers decide; the folder only supplies the default lane."""
    for path, markers in [
        ("libs/lib", ""),
        ("libs/embedded", 'release = "none"'),
        ("libs/companion_lib", 'release = "platform"\nnotes = true'),
        ("tools/job", 'release = "platform"'),
        ("tools/cli", ""),
    ]:
        (tmp_path / path).mkdir(parents=True)
        name = path.rpartition("/")[2]
        (tmp_path / path / "pyproject.toml").write_text(
            _pyproject(name, "1.0.0", markers)
        )
    monkeypatch.setattr(release_notes, "ROOT", tmp_path)

    parts = release_notes.layout()
    assert parts.platform == (*release_notes.PLATFORM_ROOTS, "tools/job/")
    assert parts.companions == {"companion-lib": "libs/companion_lib"}
    assert sorted(parts.components) == ["cli", "companion-lib", "embedded", "lib"]


@pytest.fixture
def gh(monkeypatch):
    """Stands in for `gh`, recording each call; no release exists yet."""
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs.get("input")))
        return subprocess.CompletedProcess(command, 1 if "view" in command else 0)

    monkeypatch.setattr(release_notes.subprocess, "run", run)
    return calls


def test_draft_sends_the_notes(gh):
    release_notes.draft("hexkit/8.7.0", "## New features\n")
    command, notes = gh[-1]
    assert notes == "## New features\n"
    assert command[:3] == ["gh", "release", "create"]
    assert command[command.index("--title") + 1] == "hexkit 8.7.0"
    assert "--draft" in command
    assert "--latest=false" in command  # a library never takes the badge
    assert "--prerelease" not in command


def test_draft_marks_a_platform_release_as_latest(gh):
    release_notes.draft("ghga/15.4.0", "notes")
    command, _ = gh[-1]
    assert command[command.index("--title") + 1] == "GHGA 15.4.0"
    assert "--latest=true" in command
    assert "--prerelease" not in command


@pytest.mark.parametrize("tag", ["ghga/15.5.0-rc.1", "hexkit/8.7.0rc1"])
def test_draft_refuses_a_prerelease(tag, gh):
    with pytest.raises(SystemExit, match="only final releases are drafted"):
        release_notes.main([tag, "--draft"])
    assert gh == []


def test_draft_leaves_an_existing_release_alone(gh, monkeypatch):
    def run(command, **kwargs):
        gh.append((command, kwargs.get("input")))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(release_notes.subprocess, "run", run)
    release_notes.draft("ghga/15.4.0", "notes")
    assert [command[:3] for command, _ in gh] == [["gh", "release", "view"]]
