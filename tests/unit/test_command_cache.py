import os
from datetime import datetime
from datetime import timedelta
from datetime import timezone

import pytest

from support import make_source
from golemcpp.golem import build_manifest
from golemcpp.golem import cache_configuration
from golemcpp.golem import resource_manifest
from golemcpp.golem import command_cache
from golemcpp.golem import helpers
from golemcpp.golem.build_profile import BuildProfile


def days_ago(days) -> str:
    """The timestamp a resource last used that long ago carries."""
    return (
        (datetime.now(timezone.utc) - timedelta(days=days))
        .replace(microsecond=0)
        .isoformat()
    )


def seed_resource(
    cache_root,
    subdir,
    name,
    *,
    kind=None,
    source=None,
    size=64,
    fetched=None,
    cache_key=None,
    last_used=None,
):
    resource_root = os.path.join(cache_root, subdir, name)
    # Under the root the way an installed resource holds it, so a seeded resource
    # is not reported as an install that never finished.
    source_dir = cache_configuration.source_path(resource_root)
    os.makedirs(source_dir, exist_ok=True)
    with open(os.path.join(source_dir, "payload"), "w", encoding="utf-8") as fp:
        fp.write("x" * size)
    if kind is not None:
        resource_manifest.write_manifest(
            resource_root=resource_root,
            kind=kind,
            cache_key=cache_key or name,
            source=source or make_source(),
            fetched=fetched,
        )
    if last_used is not None:
        manifest = resource_manifest.ResourceManifest.read_from_root(resource_root)
        manifest.last_used_at = last_used
        manifest.write_to_root(resource_root)
    return resource_root


def run(cache_root, *args):
    return command_cache.handle_cache_command(
        project_dir="", args=list(args) + ["--cache-directory=" + str(cache_root)]
    )


def test_help(capsys):
    result = command_cache.handle_cache_command(project_dir="", args=["--help"])
    assert result == 0
    out = capsys.readouterr().out
    assert "Usage: golem cache list" in out
    assert "golem cache purge" in out
    assert "unidentified" in out


def test_no_action_prints_help(capsys):
    result = command_cache.handle_cache_command(project_dir="", args=[])
    assert result == 0
    assert "Usage: golem cache list" in capsys.readouterr().out


def test_unknown_action_is_error(capsys, tmp_path):
    result = run(tmp_path, "frobnicate")
    assert result == 1
    assert "unsupported cache command" in capsys.readouterr().out


def test_list_reports_resources(capsys, tmp_path):
    seed_resource(
        str(tmp_path),
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@json@nlohmann@github.com#abc",
        kind=resource_manifest.ResourceKind.DEPENDENCY,
        source=make_source(
            locator="https://github.com/nlohmann/json.git",
            reference="v3.12.0",
            revision="cafebabe" * 5,
        ),
        fetched={"head": "cafebabe" * 5, "mode": "blobless"},
    )

    result = run(tmp_path, "list")
    assert result == 0
    out = capsys.readouterr().out

    # One line per resource: what it is, which one, which version of it, how it
    # was obtained, how big it is and how long ago it was used.
    assert "dependency  @json@nlohmann@github.com#abc  v3.12.0 cafebab  blobless" in out
    assert "1 resource(s)," in out


def test_list_tells_the_versions_of_one_dependency_apart(capsys, tmp_path):
    # Two entries of the same dependency differ by the commit they hold, which is
    # the whole reason both are in the cache.
    for revision in ("9cca280a" * 5, "65ee6845" * 5):
        seed_resource(
            str(tmp_path),
            cache_configuration.DEPENDENCIES_SUBDIR,
            "@json@nlohmann@github.com#" + revision[:7],
            kind=resource_manifest.ResourceKind.DEPENDENCY,
            source=make_source(reference="main", revision=revision),
        )

    assert run(tmp_path, "list") == 0
    out = capsys.readouterr().out
    assert "main 9cca280" in out
    assert "main 65ee684" in out


def test_list_says_how_a_resource_was_obtained(capsys, tmp_path):
    seed_resource(
        str(tmp_path),
        cache_configuration.OVERLAYS_SUBDIR,
        "@overlay-a@tmp@_local_",
        kind=resource_manifest.ResourceKind.OVERLAY,
        source=make_source(
            locator="file:///tmp/overlay-a",
            reference="",
            revision="",
            source_type="directory",
        ),
    )
    seed_resource(
        str(tmp_path),
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@heavy@@h#abc",
        kind=resource_manifest.ResourceKind.DEPENDENCY,
        fetched={"head": "cafebabe" * 5, "mode": "shallow"},
    )

    assert run(tmp_path, "list") == 0
    out = capsys.readouterr().out

    # A copied directory has no version and no history to obtain part of; a
    # repository says how much of it was fetched.
    assert "@overlay-a@tmp@_local_  -               directory" in out
    assert "@heavy@@h#abc           v1.0.0 cafebab  shallow" in out


def test_list_flags_an_install_that_never_finished(capsys, tmp_path):
    resource_root = seed_resource(
        str(tmp_path),
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@json@@h#abc",
        kind=resource_manifest.ResourceKind.DEPENDENCY,
    )
    helpers.remove_tree(cache_configuration.source_path(resource_root))

    assert run(tmp_path, "list") == 0
    assert "incomplete" in capsys.readouterr().out


def test_list_shows_the_most_recently_used_first(capsys, tmp_path):
    for name, last_used in (
        ("@old@@h#abc", days_ago(400)),
        ("@recent@@h#abc", days_ago(1)),
    ):
        seed_resource(
            str(tmp_path),
            cache_configuration.DEPENDENCIES_SUBDIR,
            name,
            kind=resource_manifest.ResourceKind.DEPENDENCY,
            last_used=last_used,
        )
    # An unidentified resource has no timestamp at all.
    seed_resource(
        str(tmp_path), cache_configuration.DEPENDENCIES_SUBDIR, "@mystery@@h#abc"
    )

    assert run(tmp_path, "list") == 0
    out = capsys.readouterr().out
    assert (
        out.index("@recent@@h#abc")
        < out.index("@old@@h#abc")
        < out.index("@mystery@@h#abc")
    )


def test_list_long_details_every_resource(capsys, tmp_path):
    resource_root = seed_resource(
        str(tmp_path),
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@json@nlohmann@github.com#abc",
        kind=resource_manifest.ResourceKind.DEPENDENCY,
        source=make_source(
            locator="https://github.com/nlohmann/json.git",
            reference="v3.12.0",
            revision="cafebabe" * 5,
        ),
        fetched={"head": "deadbeef" * 5, "mode": "blobless"},
    )

    assert run(tmp_path, "list", "--long") == 0
    out = capsys.readouterr().out

    assert "source    git https://github.com/nlohmann/json.git" in out
    # The commit is abbreviated in the listing line and whole in the details.
    assert "version   v3.12.0 {}".format("cafebabe" * 5) in out
    assert "fetched   {}, blobless".format("deadbeef" * 5) in out
    assert "manifest  version {}".format(resource_manifest.MANIFEST_VERSION) in out
    assert "path      {}".format(resource_root) in out


def test_list_empty(capsys, tmp_path):
    assert run(tmp_path, "list") == 0
    assert "No cached resources found." in capsys.readouterr().out


def test_list_shows_the_path_under_long(capsys, tmp_path):
    resource_root = seed_resource(
        str(tmp_path),
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@json@nlohmann@github.com#abc",
        kind=resource_manifest.ResourceKind.DEPENDENCY,
    )

    assert run(tmp_path, "list") == 0
    out = capsys.readouterr().out

    # The listing names a resource by its cache key, which is also what `remove`
    # matches. The path is a detail, therefore it waits for --long.
    assert "@json@nlohmann@github.com#abc" in out
    assert resource_root not in out
    # The resource is listed under a per-cache header (the cache location).
    assert "{}:".format(str(tmp_path)) in out

    assert run(tmp_path, "list", "-l") == 0
    assert resource_root in capsys.readouterr().out


def test_list_separates_resources_per_cache(capsys, tmp_path, monkeypatch):
    primary = tmp_path / "primary"
    secondary = tmp_path / "secondary"

    seed_resource(
        str(primary),
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@json@nlohmann@github.com#abc",
        kind=resource_manifest.ResourceKind.DEPENDENCY,
        size=100,
    )
    seed_resource(
        str(secondary),
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@fmt@fmtlib@github.com#def",
        kind=resource_manifest.ResourceKind.DEPENDENCY,
        size=100,
    )

    monkeypatch.setenv("GOLEM_ADDITIONAL_CACHE_DIRECTORIES", str(secondary))

    assert run(primary, "list") == 0
    out = capsys.readouterr().out

    # Each cache is a header of its own, saying what it holds, and the listing
    # closes on what every cache holds together.
    assert "{}: 1 resource(s),".format(str(primary)) in out
    assert "{}: 1 resource(s),".format(str(secondary)) in out
    assert "Total: 2 resource(s)," in out
    assert out.index(str(primary)) < out.index("@json@nlohmann@github.com#abc")
    assert out.index(str(secondary)) < out.index("@fmt@fmtlib@github.com#def")


def test_caches_lists_configured_location(capsys, tmp_path):
    assert run(tmp_path, "caches") == 0
    out = capsys.readouterr().out
    assert "Configured caches:" in out
    assert str(tmp_path) in out
    assert "writable" in out


def test_size_totals(capsys, tmp_path):
    seed_resource(
        str(tmp_path),
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@a@@h#1",
        kind=resource_manifest.ResourceKind.DEPENDENCY,
        size=100,
    )
    assert run(tmp_path, "size") == 0
    out = capsys.readouterr().out
    assert "Cache storage usage:" in out
    assert "By kind:" in out
    assert "dependency:" in out


def test_unidentified_lists_and_removes(monkeypatch, capsys, tmp_path):
    seed_resource(
        str(tmp_path), cache_configuration.COOKBOOKS_SUBDIR, "@mystery@@host#main"
    )  # no manifest
    seed_resource(
        str(tmp_path),
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@json@@h#abc",
        kind=resource_manifest.ResourceKind.DEPENDENCY,
    )

    assert run(tmp_path, "unidentified") == 0
    out = capsys.readouterr().out
    assert "@mystery@@host#main" in out
    assert "@json@@h#abc" not in out

    monkeypatch.setattr(helpers, "confirm", lambda prompt, assume_yes=False: True)
    assert run(tmp_path, "unidentified", "--remove") == 0
    assert not os.path.exists(
        os.path.join(
            str(tmp_path), cache_configuration.COOKBOOKS_SUBDIR, "@mystery@@host#main"
        )
    )
    # Identified resource is untouched.
    assert os.path.exists(
        os.path.join(
            str(tmp_path), cache_configuration.DEPENDENCIES_SUBDIR, "@json@@h#abc"
        )
    )


def test_a_duration_is_read_the_way_an_age_is_printed():
    assert command_cache.parse_duration("45s") == timedelta(seconds=45)
    # `m` is minutes, as it is in the age the listing prints.
    assert command_cache.parse_duration("30m") == timedelta(minutes=30)
    assert command_cache.parse_duration("6h") == timedelta(hours=6)
    assert command_cache.parse_duration("90d") == timedelta(days=90)
    assert command_cache.parse_duration("2w") == timedelta(weeks=2)

    for written_wrong in ("30", "", "d", "30y", "-1d", "1.5d", "30 d", "yesterday"):
        with pytest.raises(ValueError):
            command_cache.parse_duration(written_wrong)


def test_a_duration_written_wrong_is_an_error(capsys, tmp_path):
    assert run(tmp_path, "list", "--older-than=30") == 1
    assert "'30' is not a duration" in capsys.readouterr().out


def test_older_than_selects_on_when_a_resource_was_last_used(capsys, tmp_path):
    seed_resource(
        str(tmp_path),
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@fresh@@h#abc",
        kind=resource_manifest.ResourceKind.DEPENDENCY,
        last_used=days_ago(3),
    )
    seed_resource(
        str(tmp_path),
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@stale@@h#abc",
        kind=resource_manifest.ResourceKind.DEPENDENCY,
        last_used=days_ago(120),
    )

    assert run(tmp_path, "list", "--older-than=90d") == 0
    out = capsys.readouterr().out
    assert "@stale@@h#abc" in out
    assert "@fresh@@h#abc" not in out


def test_older_than_never_selects_an_undated_resource(capsys, tmp_path):
    # Nothing identifies it, so nothing says how old it is: `cache unidentified`
    # is what clears those.
    seed_resource(
        str(tmp_path), cache_configuration.COOKBOOKS_SUBDIR, "@mystery@@host#main"
    )
    seed_resource(
        str(tmp_path),
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@stale@@h#abc",
        kind=resource_manifest.ResourceKind.DEPENDENCY,
        last_used=days_ago(120),
    )

    assert run(tmp_path, "list", "--older-than=1d") == 0
    out = capsys.readouterr().out
    assert "@stale@@h#abc" in out
    assert "@mystery@@host#main" not in out


def test_purge_older_than_leaves_the_rest_alone(capsys, tmp_path):
    fresh = seed_resource(
        str(tmp_path),
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@fresh@@h#abc",
        kind=resource_manifest.ResourceKind.DEPENDENCY,
        last_used=days_ago(1),
    )
    stale = seed_resource(
        str(tmp_path),
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@stale@@h#abc",
        kind=resource_manifest.ResourceKind.DEPENDENCY,
        last_used=days_ago(200),
    )

    assert run(tmp_path, "purge", "--older-than=30d", "--yes") == 0
    assert "Removed 1 resource(s)" in capsys.readouterr().out
    assert not os.path.exists(stale)
    assert os.path.exists(fresh)


def test_remove_older_than_narrows_the_pattern(capsys, tmp_path):
    old_json = seed_resource(
        str(tmp_path),
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@json@@h#old",
        kind=resource_manifest.ResourceKind.DEPENDENCY,
        last_used=days_ago(200),
    )
    new_json = seed_resource(
        str(tmp_path),
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@json@@h#new",
        kind=resource_manifest.ResourceKind.DEPENDENCY,
        last_used=days_ago(1),
    )
    old_fmt = seed_resource(
        str(tmp_path),
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@fmt@@h#old",
        kind=resource_manifest.ResourceKind.DEPENDENCY,
        last_used=days_ago(200),
    )

    assert run(tmp_path, "remove", "json", "--older-than=30d", "--yes") == 0
    assert not os.path.exists(old_json)
    assert os.path.exists(new_json)
    assert os.path.exists(old_fmt)


def test_the_purge_prompt_says_whether_it_takes_everything(
    monkeypatch, capsys, tmp_path
):
    seed_resource(
        str(tmp_path),
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@stale@@h#abc",
        kind=resource_manifest.ResourceKind.DEPENDENCY,
        last_used=days_ago(200),
    )

    prompts = []
    monkeypatch.setattr(
        helpers,
        "confirm",
        lambda prompt, assume_yes=False: prompts.append(prompt) or False,
    )

    assert run(tmp_path, "purge") == 0
    assert run(tmp_path, "purge", "--older-than=30d") == 0
    assert prompts == [
        "Purge ALL resource(s) from the caches?",
        "Purge these resource(s) from the caches?",
    ]


def test_remove_requires_pattern(capsys, tmp_path):
    assert run(tmp_path, "remove") == 1
    assert "remove requires a path or regex pattern" in capsys.readouterr().out


def test_remove_by_age_alone_points_at_purge(capsys, tmp_path):
    assert run(tmp_path, "remove", "--older-than=90d") == 1
    assert "golem cache purge --older-than=90d" in capsys.readouterr().out


def test_remove_with_yes_deletes_match(capsys, tmp_path):
    seed_resource(
        str(tmp_path),
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@json@nlohmann@github.com#abc",
        kind=resource_manifest.ResourceKind.DEPENDENCY,
    )
    seed_resource(
        str(tmp_path),
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@fmt@fmtlib@github.com#def",
        kind=resource_manifest.ResourceKind.DEPENDENCY,
    )

    assert run(tmp_path, "remove", "nlohmann", "--yes") == 0
    out = capsys.readouterr().out
    assert "Removed 1 resource(s)" in out
    assert not os.path.exists(
        os.path.join(
            str(tmp_path),
            cache_configuration.DEPENDENCIES_SUBDIR,
            "@json@nlohmann@github.com#abc",
        )
    )
    assert os.path.exists(
        os.path.join(
            str(tmp_path),
            cache_configuration.DEPENDENCIES_SUBDIR,
            "@fmt@fmtlib@github.com#def",
        )
    )


def test_remove_declined_keeps_resource(monkeypatch, capsys, tmp_path):
    seed_resource(
        str(tmp_path),
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@json@@h#abc",
        kind=resource_manifest.ResourceKind.DEPENDENCY,
    )

    monkeypatch.setattr(helpers, "confirm", lambda prompt, assume_yes=False: False)
    assert run(tmp_path, "remove", "json") == 0
    out = capsys.readouterr().out
    assert "Aborted" in out
    assert os.path.exists(
        os.path.join(
            str(tmp_path), cache_configuration.DEPENDENCIES_SUBDIR, "@json@@h#abc"
        )
    )


def test_remove_dry_run_keeps_resource(capsys, tmp_path):
    seed_resource(
        str(tmp_path),
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@json@@h#abc",
        kind=resource_manifest.ResourceKind.DEPENDENCY,
    )

    assert run(tmp_path, "remove", "json", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "Dry run" in out
    assert os.path.exists(
        os.path.join(
            str(tmp_path), cache_configuration.DEPENDENCIES_SUBDIR, "@json@@h#abc"
        )
    )


def test_remove_no_match(capsys, tmp_path):
    seed_resource(
        str(tmp_path),
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@json@@h#abc",
        kind=resource_manifest.ResourceKind.DEPENDENCY,
    )
    assert run(tmp_path, "remove", "nonexistent", "--yes") == 0
    assert "No matching resources." in capsys.readouterr().out


def test_purge_removes_everything(capsys, tmp_path):
    seed_resource(
        str(tmp_path),
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@a@@h#1",
        kind=resource_manifest.ResourceKind.DEPENDENCY,
    )
    seed_resource(
        str(tmp_path),
        cache_configuration.TOOLS_SUBDIR,
        "cppfront",
        kind=resource_manifest.ResourceKind.TOOL,
        source={"name": "cppfront", "version": "v0.8.1"},
    )

    assert run(tmp_path, "purge", "--yes") == 0
    assert "Removed 2 resource(s)" in capsys.readouterr().out
    assert run(tmp_path, "list") == 0
    assert "No cached resources found." in capsys.readouterr().out


def test_unidentified_lists_and_removes_legacy_flat_entry(
    monkeypatch, capsys, tmp_path
):
    # Legacy flat resource stored directly at the cache root (pre-subdir
    # layout), named the way the golem that wrote it spelled a key.
    seed_resource(str(tmp_path), "", "mylogger@fsys.home+-")
    # A well-formed resource that must be left alone.
    seed_resource(
        str(tmp_path),
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@json@@h#abc",
        kind=resource_manifest.ResourceKind.DEPENDENCY,
    )

    assert run(tmp_path, "unidentified") == 0
    out = capsys.readouterr().out
    assert "mylogger@fsys.home+-" in out
    assert "@json@@h#abc" not in out

    monkeypatch.setattr(helpers, "confirm", lambda prompt, assume_yes=False: True)
    assert run(tmp_path, "unidentified", "--remove") == 0
    assert not os.path.exists(os.path.join(str(tmp_path), "mylogger@fsys.home+-"))
    assert os.path.exists(
        os.path.join(
            str(tmp_path), cache_configuration.DEPENDENCIES_SUBDIR, "@json@@h#abc"
        )
    )


def test_list_reports_a_legacy_kind_as_unidentified(capsys, tmp_path):
    # A manifest left by an earlier Golem version naming a kind this one does not
    # have. Its name is not one the listing may report, therefore the resource is
    # unidentified and its kind unknown.
    seed_resource(
        str(tmp_path),
        "",
        "a30a9ffd",
        kind="recipes-repository",
        source=make_source(
            locator="https://github.com/golemcpp/recipes.git", reference="main"
        ),
    )

    assert run(tmp_path, "list") == 0
    out = capsys.readouterr().out
    assert "recipes-repository" not in out
    assert "unknown  a30a9ffd  unidentified" in out


def test_unidentified_lists_and_removes_a_legacy_kind(monkeypatch, capsys, tmp_path):
    seed_resource(str(tmp_path), "", "a30a9ffd", kind="recipes-repository")
    seed_resource(
        str(tmp_path),
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@json@@h#abc",
        kind=resource_manifest.ResourceKind.DEPENDENCY,
    )

    assert run(tmp_path, "unidentified") == 0
    out = capsys.readouterr().out
    assert "a30a9ffd" in out
    assert "@json@@h#abc" not in out

    monkeypatch.setattr(helpers, "confirm", lambda prompt, assume_yes=False: True)
    assert run(tmp_path, "unidentified", "--remove") == 0
    assert not os.path.exists(os.path.join(str(tmp_path), "a30a9ffd"))
    assert os.path.exists(
        os.path.join(
            str(tmp_path), cache_configuration.DEPENDENCIES_SUBDIR, "@json@@h#abc"
        )
    )


def test_purge_removes_legacy_flat_entry(capsys, tmp_path):
    seed_resource(str(tmp_path), "", "mylogger@fsys.home+-")

    assert run(tmp_path, "purge", "--yes") == 0
    assert "Removed 1 resource(s)" in capsys.readouterr().out
    assert not os.path.exists(os.path.join(str(tmp_path), "mylogger@fsys.home+-"))


# -- the two levels under a resource root -----------------------------------


def make_build_profile():
    return BuildProfile(
        osystem="linux",
        arch="x86_64",
        compiler="gcc-15.2.0",
        runtime_link="shared",
        runtime_variant="debug",
        link="static",
        variant="debug",
    )


def seed_build_profile(resource_root, name=None, identified=True, builds=()):
    """Make a build profile directory with its builds, as a build leaves them."""
    build_profile_root = os.path.join(resource_root, name or str(make_build_profile()))
    os.makedirs(build_profile_root, exist_ok=True)
    if identified:
        build_manifest.BuildProfileManifest.create(make_build_profile()).write_to_root(
            build_profile_root
        )

    for built, last_used in builds:
        build_root = os.path.join(build_profile_root, built)
        os.makedirs(build_root, exist_ok=True)
        with open(
            os.path.join(build_root, "payload"), "w", encoding="utf-8"
        ) as fileout:
            fileout.write("x" * 64)
        manifest = build_manifest.BuildManifest(id="7f03b2d1", built=built)
        if last_used is not None:
            manifest.last_used_at = last_used
        manifest.write_to_root(build_root)

    return build_profile_root


def seed_resource_with_builds(cache_root, name, builds, last_used=None):
    resource_root = seed_resource(
        cache_root,
        cache_configuration.DEPENDENCIES_SUBDIR,
        name,
        kind=resource_manifest.ResourceKind.DEPENDENCY,
        last_used=last_used,
    )
    seed_build_profile(resource_root, builds=builds)
    return resource_root


def test_unidentified_reports_a_build_directory_without_a_manifest(capsys, tmp_path):
    resource_root = seed_resource(
        str(tmp_path),
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@a@@h#1",
        kind=resource_manifest.ResourceKind.DEPENDENCY,
    )
    build_profile_root = seed_build_profile(
        resource_root, builds=[("c02d5f88", days_ago(1))]
    )
    os.makedirs(os.path.join(build_profile_root, "9e71b04a"), exist_ok=True)

    assert run(tmp_path, "unidentified") == 0

    printed = capsys.readouterr().out
    assert "Unidentified build directories" in printed
    assert os.path.join(build_profile_root, "9e71b04a") in printed
    # The build that carries a manifest stays out of the list.
    assert os.path.join(build_profile_root, "c02d5f88") not in printed


def test_unidentified_reports_a_level_still_being_written(capsys, tmp_path):
    resource_root = seed_resource(
        str(tmp_path),
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@a@@h#1",
        kind=resource_manifest.ResourceKind.DEPENDENCY,
    )
    staging = seed_build_profile(resource_root, name=str(make_build_profile()) + ".tmp")

    assert run(tmp_path, "unidentified") == 0

    assert staging in capsys.readouterr().out


def test_purge_older_than_removes_the_builds_nothing_has_used(capsys, tmp_path):
    # A resource is never older than its builds, so a live resource can still
    # carry a build for a compiler nobody has used in months.
    resource_root = seed_resource_with_builds(
        str(tmp_path),
        "@a@@h#1",
        builds=[("c02d5f88", days_ago(200)), ("9e71b04a", days_ago(1))],
        last_used=days_ago(1),
    )
    build_profile_root = os.path.join(resource_root, str(make_build_profile()))

    assert run(tmp_path, "purge", "--older-than=90d", "--yes") == 0

    printed = capsys.readouterr().out
    assert "build directories" in printed
    assert not os.path.exists(os.path.join(build_profile_root, "c02d5f88"))
    assert os.path.isdir(os.path.join(build_profile_root, "9e71b04a"))
    # One build is still in use, so the resource and the build profile both stay.
    assert os.path.isdir(resource_root)
    assert os.path.isdir(build_profile_root)


def test_purge_older_than_removes_a_build_profile_left_empty_by_its_builds(tmp_path):
    resource_root = seed_resource_with_builds(
        str(tmp_path),
        "@a@@h#1",
        builds=[("c02d5f88", days_ago(200)), ("9e71b04a", days_ago(200))],
        last_used=days_ago(1),
    )
    build_profile_root = os.path.join(resource_root, str(make_build_profile()))

    assert run(tmp_path, "purge", "--older-than=90d", "--yes") == 0

    assert not os.path.exists(build_profile_root)
    assert os.path.isdir(resource_root)


def test_purge_older_than_removes_a_stale_resource_whole(tmp_path):
    # A stale resource is removed whole, its builds with it. Using a build
    # refreshes the resource, so a stale resource means every build under it is
    # stale too.
    resource_root = seed_resource_with_builds(
        str(tmp_path),
        "@a@@h#1",
        builds=[("c02d5f88", days_ago(200))],
        last_used=days_ago(200),
    )

    assert run(tmp_path, "purge", "--older-than=90d", "--yes") == 0

    assert not os.path.exists(resource_root)


def test_a_long_listing_prints_what_the_builds_were_configured_for(capsys, tmp_path):
    seed_resource_with_builds(
        str(tmp_path), "@a@@h#1", builds=[("c02d5f88", days_ago(2))]
    )

    assert run(tmp_path, "list", "--long") == 0

    printed = capsys.readouterr().out
    assert "built for  {}".format(make_build_profile()) in printed
    assert "c02d5f88" in printed
