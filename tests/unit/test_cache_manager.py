import os

import pytest

from golemcpp.golem import build_manifest
from golemcpp.golem import cache_configuration
from golemcpp.golem import safe_part
from golemcpp.golem.build_profile import BuildProfile
from golemcpp.golem import cache_directory
from golemcpp.golem import resource_manifest
from golemcpp.golem import cache_manager
from golemcpp.golem.fetched import Fetched
from golemcpp.golem.resource import Resource
from golemcpp.golem.resource_manifest import ResourceKind, ResourceManifest
from golemcpp.golem.resolved_version import ResolvedVersion
from golemcpp.golem.source import Source

import support
from support import make_cache_configuration, make_source
from golemcpp.golem.locator import Locator


def make_resource(
    cache_root, subdir, name, *, manifest_kind=None, source=None, size=10
):
    resource_root = os.path.join(cache_root, subdir, name)
    os.makedirs(resource_root, exist_ok=True)
    with open(os.path.join(resource_root, "payload"), "w", encoding="utf-8") as fp:
        fp.write("x" * size)
    if manifest_kind is not None:
        resource_manifest.write_manifest(
            resource_root=resource_root,
            kind=manifest_kind,
            cache_key=name,
            source=source or make_source(),
        )
    return resource_root


def make_manager(*cache_dirs):
    return cache_manager.get_cache_manager(make_cache_configuration(*cache_dirs))


def test_scan_identifies_resources_and_unidentified(tmp_path):
    root = str(tmp_path / "cache")
    make_resource(
        root,
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@json@nlohmann@github.com#abc",
        manifest_kind=resource_manifest.ResourceKind.DEPENDENCY,
        source=make_source(reference="v3.12.0"),
    )
    make_resource(
        root, cache_configuration.COOKBOOKS_SUBDIR, "@mystery@@host#main"
    )  # no manifest

    manager = make_manager(
        cache_directory.CacheDirectory(location=root, is_read_only=False)
    )
    resources = manager.scan()

    assert len(resources) == 2
    by_key = {resource.cache_key: resource for resource in resources}

    dep = by_key["@json@nlohmann@github.com#abc"]
    assert dep.is_identified
    assert dep.kind == "dependency"
    assert dep.source["resolved"]["reference"] == "v3.12.0"
    assert dep.size_bytes > 0

    mystery = by_key["@mystery@@host#main"]
    assert not mystery.is_identified
    # Kind is inferred from the subdirectory when unidentified.
    assert mystery.kind == "cookbook"


def test_select_substring_and_regex(tmp_path):
    root = str(tmp_path / "cache")
    make_resource(
        root,
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@json@nlohmann@github.com#abc",
        manifest_kind=resource_manifest.ResourceKind.DEPENDENCY,
    )
    make_resource(
        root,
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@fmt@fmtlib@github.com#def",
        manifest_kind=resource_manifest.ResourceKind.DEPENDENCY,
    )

    manager = make_manager(
        cache_directory.CacheDirectory(location=root, is_read_only=False)
    )
    resources = manager.scan()

    substring = cache_manager.CacheManager.select(resources, "nlohmann")
    assert [r.cache_key for r in substring] == ["@json@nlohmann@github.com#abc"]

    regex = cache_manager.CacheManager.select(resources, r"^@fmt@", use_regex=True)
    assert [r.cache_key for r in regex] == ["@fmt@fmtlib@github.com#def"]


def test_filter_kind(tmp_path):
    root = str(tmp_path / "cache")
    make_resource(
        root,
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@json@@h#abc",
        manifest_kind=resource_manifest.ResourceKind.DEPENDENCY,
    )
    make_resource(
        root,
        cache_configuration.TOOLS_SUBDIR,
        "cppfront",
        manifest_kind=resource_manifest.ResourceKind.TOOL,
        source=make_source(reference="v0.8.1"),
    )

    manager = make_manager(
        cache_directory.CacheDirectory(location=root, is_read_only=False)
    )
    resources = manager.scan()

    tools = cache_manager.CacheManager.filter_kind(resources, "tool")
    assert [r.cache_key for r in tools] == ["cppfront"]


def test_remove_resources_skips_read_only(tmp_path):
    writable_root = str(tmp_path / "writable")
    read_only_root = str(tmp_path / "readonly")
    make_resource(
        writable_root,
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@a@@h#1",
        manifest_kind=resource_manifest.ResourceKind.DEPENDENCY,
    )
    make_resource(
        read_only_root,
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@b@@h#2",
        manifest_kind=resource_manifest.ResourceKind.DEPENDENCY,
    )

    manager = make_manager(
        cache_directory.CacheDirectory(location=writable_root, is_read_only=False),
        cache_directory.CacheDirectory(location=read_only_root, is_read_only=True),
    )
    resources = manager.scan()

    removed, skipped = cache_manager.CacheManager.remove_resources(resources)

    assert [r.cache_key for r in removed] == ["@a@@h#1"]
    assert [r.cache_key for r in skipped] == ["@b@@h#2"]
    assert not os.path.exists(
        os.path.join(writable_root, cache_configuration.DEPENDENCIES_SUBDIR, "@a@@h#1")
    )
    assert os.path.exists(
        os.path.join(read_only_root, cache_configuration.DEPENDENCIES_SUBDIR, "@b@@h#2")
    )


def test_list_cache_locations_reports_existence(tmp_path):
    existing = str(tmp_path / "exists")
    os.makedirs(existing)
    missing = str(tmp_path / "missing")

    manager = make_manager(
        cache_directory.CacheDirectory(location=existing, is_read_only=False),
        cache_directory.CacheDirectory(
            location=missing, is_read_only=True, regex="github"
        ),
    )
    summaries = manager.list_cache_locations()

    assert summaries[0].exists is True
    assert summaries[0].is_read_only is False
    assert summaries[1].exists is False
    assert summaries[1].is_read_only is True
    assert summaries[1].regex == "github"


def test_scan_detects_legacy_flat_entries_as_unidentified(tmp_path):
    root = str(tmp_path / "cache")
    # A normal resource under a known subdirectory.
    make_resource(
        root,
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@json@@h#abc",
        manifest_kind=resource_manifest.ResourceKind.DEPENDENCY,
    )
    # A legacy flat resource stored directly at the cache root, no manifest,
    # named the way the golem that wrote it spelled a key.
    make_resource(root, "", "mylogger@fsys.home+-")

    manager = make_manager(
        cache_directory.CacheDirectory(location=root, is_read_only=False)
    )
    by_key = {resource.cache_key: resource for resource in manager.scan()}

    assert set(by_key) == {"@json@@h#abc", "mylogger@fsys.home+-"}

    legacy = by_key["mylogger@fsys.home+-"]
    assert legacy.is_identified is False
    assert legacy.kind == cache_manager.UNKNOWN_KIND
    assert legacy.subdir == ""
    assert legacy.size_bytes > 0


def test_scan_identifies_top_level_entries_via_manifest(tmp_path):
    root = str(tmp_path / "cache")
    # A minimized resource stored flat at the cache root under a short hashed
    # name. It is identified purely by its manifest, which is the source of truth
    # for identity regardless of where the resource lives.
    resource_root = make_resource(root, "", "a1b2c3d4")
    resource_manifest.write_manifest(
        resource_root=resource_root,
        kind=resource_manifest.ResourceKind.DEPENDENCY,
        cache_key="@json@nlohmann@github.com#abc",
        source=make_source(),
    )

    manager = make_manager(
        cache_directory.CacheDirectory(location=root, is_read_only=False)
    )
    resources = manager.scan()

    assert len(resources) == 1
    resource = resources[0]
    assert resource.is_identified is True
    assert resource.kind == resource_manifest.ResourceKind.DEPENDENCY.value
    # The real cache_key comes from the manifest, not the flat hashed dir name.
    assert resource.cache_key == "@json@nlohmann@github.com#abc"


def test_scan_does_not_treat_known_subdirs_as_resources(tmp_path):
    root = str(tmp_path / "cache")
    make_resource(
        root,
        cache_configuration.DEPENDENCIES_SUBDIR,
        "@json@@h#abc",
        manifest_kind=resource_manifest.ResourceKind.DEPENDENCY,
    )
    # Create empty known subdirs; none of them should show up as a resource.
    for subdir in cache_configuration.RESOURCE_SUBDIRS:
        os.makedirs(os.path.join(root, subdir), exist_ok=True)

    manager = make_manager(
        cache_directory.CacheDirectory(location=root, is_read_only=False)
    )
    keys = {resource.cache_key for resource in manager.scan()}

    assert keys == {"@json@@h#abc"}
    assert not (keys & set(cache_configuration.RESOURCE_SUBDIRS))


def test_scan_ignores_stray_files_at_cache_root(tmp_path):
    root = str(tmp_path / "cache")
    os.makedirs(root)
    with open(os.path.join(root, "stray.txt"), "w", encoding="utf-8") as fp:
        fp.write("junk")

    manager = make_manager(
        cache_directory.CacheDirectory(location=root, is_read_only=False)
    )
    assert manager.scan() == []


# -- the per-resource API (resolving one resource rather than scanning) ------


def make_tool_resource():
    source = Source.for_repository(
        "https://example.com/tool.git", ResolvedVersion(reference="v1", revision="v1")
    )
    return Resource(kind=ResourceKind.TOOL, cache_key="demo", source=source)


def make_classic_manager(*locations):
    return cache_manager.get_cache_manager(
        make_cache_configuration(*locations, minimization_enabled=False)
    )


def test_resolve_and_locate(tmp_path):
    cache_dir = cache_directory.CacheDirectory(location=str(tmp_path / "cache"))
    manager = make_classic_manager(cache_dir)
    resource = make_tool_resource()

    assert manager.resolve_cache_directory(resource).location == str(tmp_path / "cache")
    assert manager._get_resource_location(cache_dir, resource) == os.path.join(
        str(tmp_path / "cache"), cache_configuration.TOOLS_SUBDIR, "demo"
    )
    assert manager.resolve_cached_resource(resource).exists() is False


def test_write_and_read_source(tmp_path):
    cache_dir = cache_directory.CacheDirectory(location=str(tmp_path / "cache"))
    manager = make_classic_manager(cache_dir)
    resource = make_tool_resource()
    cached = manager.make_cached_resource(cache_dir, resource)
    root = cached.path
    os.makedirs(root)

    manager.write_manifest(cached)

    manifest = ResourceManifest.read_from_root(root)
    assert manifest.kind == ResourceKind.TOOL.value
    assert manifest.cache_key == "demo"
    source = manager.read_manifest_source(cached)
    assert source.locator == Locator("https://example.com/tool.git")
    assert source.resolved.reference == "v1"
    assert manager.resolve_cached_resource(resource).exists() is True


def test_resolve_cached_resource_reads_size_and_manifest_on_demand(tmp_path):
    cache_dir = cache_directory.CacheDirectory(location=str(tmp_path / "cache"))
    manager = make_classic_manager(cache_dir)
    resource = make_tool_resource()
    cached = manager.make_cached_resource(cache_dir, resource)
    root = cached.path
    os.makedirs(root)
    with open(os.path.join(root, "payload.txt"), "w") as fileout:
        fileout.write("hi")
    manager.write_manifest(cached)

    # Both are opt-in: resolving alone reports neither.
    plain = manager.resolve_cached_resource(resource)
    assert plain.size_bytes == 0
    assert plain.manifest is None

    detailed = manager.resolve_cached_resource(
        resource, compute_size=True, read_manifest=True
    )
    assert detailed.path == root
    assert detailed.cache_key == "demo"
    assert detailed.kind == ResourceKind.TOOL.value
    assert detailed.size_bytes > 0
    assert detailed.source["locator"] == "https://example.com/tool.git"


def test_guard_install_swaps_atomically(tmp_path):
    cache_dir = cache_directory.CacheDirectory(location=str(tmp_path / "cache"))
    manager = make_classic_manager(cache_dir)
    resource = make_tool_resource()

    def populate(staging_root):
        with open(os.path.join(staging_root, "payload.txt"), "w") as fileout:
            fileout.write("hi")

    cached = manager.make_cached_resource(cache_dir, resource)
    root = manager.guard_install(cached, populate)

    assert os.path.isfile(os.path.join(root, "payload.txt"))
    assert ResourceManifest.read_from_root(root) is not None
    assert not os.path.exists(cached.staging_path)


def test_guard_install_stages_the_manifest_with_the_content(tmp_path):
    # The manifest is written where the resource is being built, so it is swapped
    # in with it. Written into the root instead, it would go with the old one.
    cache_dir = cache_directory.CacheDirectory(location=str(tmp_path / "cache"))
    manager = make_classic_manager(cache_dir)
    cached = manager.make_cached_resource(cache_dir, make_tool_resource())

    staged = []

    def populate(staging_root):
        staged.append(ResourceManifest.read_from_root(staging_root))

    manager.guard_install(cached, populate)

    # Nothing yet while populate runs, and both in place once it is swapped.
    assert staged == [None]
    assert cached.staging_path != cached.path
    assert ResourceManifest.read_from_root(cached.path) is not None
    assert not os.path.exists(cached.staging_path)


def locked_by_somebody_else(cached):
    """Whether another golem would have to wait for this root right now."""
    return support.locked_by_another_golem(cached.lock_path)


def test_guard_install_holds_the_root_while_it_stages_and_swaps(tmp_path):
    # The staging directory is named after the root, so two installs are not two
    # installs side by side but two writers in one directory.
    cache_dir = cache_directory.CacheDirectory(location=str(tmp_path / "cache"))
    manager = make_classic_manager(cache_dir)
    cached = manager.make_cached_resource(cache_dir, make_tool_resource())

    held = []
    manager.guard_install(
        cached, lambda staging_root: held.append(locked_by_somebody_else(cached))
    )

    assert held == [True]
    # Let go of on the way out: the next golem does not wait for a finished one.
    assert locked_by_somebody_else(cached) is False
    # The file it left behind is not a resource: what it holds is nothing, and
    # the inventory only looks at directories.
    assert os.path.isfile(cached.lock_path)
    assert [scanned.path for scanned in manager.scan(compute_size=False)] == [
        cached.path
    ]


def test_an_install_whose_work_was_done_while_it_waited_fetches_nothing(tmp_path):
    # Another golem installed the very source this one wanted, and a root is
    # complete the moment it is there, so there is nothing left to fetch.
    cache_dir = cache_directory.CacheDirectory(location=str(tmp_path / "cache"))
    manager = make_classic_manager(cache_dir)
    cached = manager.make_cached_resource(cache_dir, make_tool_resource())

    def populate(staging_root):
        raise AssertionError("fetched a source another golem had already installed")

    root = manager.guard_install(cached, populate, is_content_ready=lambda: True)

    assert root == cached.path
    assert not os.path.exists(cached.staging_path)


def test_an_install_calls_is_content_ready_once_the_root_is_locked(tmp_path):
    # Called under the lock rather than before it, the value read before it being
    # what sent this golem to wait in the first place.
    cache_dir = cache_directory.CacheDirectory(location=str(tmp_path / "cache"))
    manager = make_classic_manager(cache_dir)
    cached = manager.make_cached_resource(cache_dir, make_tool_resource())

    called = []
    manager.guard_install(
        cached,
        lambda staging_root: None,
        is_content_ready=lambda: called.append(locked_by_somebody_else(cached)),
    )

    assert called == [True]


def test_guard_refresh_holds_the_root_while_it_is_brought_up_to_date(tmp_path):
    # Nothing stands between two of these: it is the tree both would be cleaning
    # and resetting.
    manager, cached = make_installed_tool(tmp_path)

    held = []
    manager.guard_refresh(
        cached, lambda path: held.append(locked_by_somebody_else(cached))
    )

    assert held == [True]
    assert locked_by_somebody_else(cached) is False


def test_guard_install_refuses_a_scanned_resource(tmp_path):
    cache_root = str(tmp_path / "cache")
    make_resource(
        cache_root,
        cache_configuration.TOOLS_SUBDIR,
        "demo",
        manifest_kind=ResourceKind.TOOL,
    )
    manager = make_classic_manager(cache_directory.CacheDirectory(location=cache_root))

    # A scanned entry names itself from its own manifest, so it has no resource
    # to write a fresh manifest from: installing through it is a programming error.
    scanned = manager.scan(compute_size=False)[0]

    with pytest.raises(ValueError):
        manager.guard_install(scanned, lambda staging_root: None)


def make_installed_tool(tmp_path, reference="v1"):
    """A tool already in the cache, as guard_install would have left it."""
    cache_dir = cache_directory.CacheDirectory(location=str(tmp_path / "cache"))
    manager = make_classic_manager(cache_dir)
    resource = Resource(
        kind=ResourceKind.TOOL,
        cache_key="demo",
        source=Source.for_repository(
            "https://example.com/tool.git",
            ResolvedVersion(reference=reference, revision=reference),
        ),
    )
    cached = manager.make_cached_resource(cache_dir, resource)
    os.makedirs(cached.path, exist_ok=True)
    return manager, cached


def test_guard_refresh_records_the_source_it_was_refreshed_onto(tmp_path):
    # A tool is keyed by its name, so asking for another version refreshes the
    # root it already occupies: the manifest has to follow.
    manager, cached = make_installed_tool(tmp_path)
    manager.write_manifest(cached)
    created_at = ResourceManifest.read_from_root(cached.path).created_at

    manager, moved = make_installed_tool(tmp_path, reference="v2")
    root = manager.guard_refresh(moved, lambda path: Fetched())

    assert root == moved.path
    manifest = ResourceManifest.read_from_root(root)
    assert manifest.source["resolved"]["reference"] == "v2"
    # A different version is a different resource, so it is newly created.
    assert manifest.created_at >= created_at


def test_guard_refresh_only_marks_an_unchanged_resource_as_used(tmp_path, monkeypatch):
    manager, cached = make_installed_tool(tmp_path)
    manager.write_manifest(cached)
    written = []
    monkeypatch.setattr(
        manager,
        "write_manifest",
        lambda cached_resource: written.append(cached_resource.path),
    )

    manager.guard_refresh(cached, lambda path: Fetched())

    assert written == []
    assert (
        ResourceManifest.read_from_root(cached.path).source["resolved"]["reference"]
        == "v1"
    )


def test_guard_refresh_names_a_resource_that_lost_its_manifest(tmp_path):
    manager, cached = make_installed_tool(tmp_path)

    manager.guard_refresh(cached, lambda path: Fetched())

    assert ResourceManifest.read_from_root(cached.path).cache_key == "demo"


def test_guard_refresh_records_only_once_the_refresh_ran(tmp_path):
    manager, cached = make_installed_tool(tmp_path)
    order = []

    def refresh(path):
        order.append("refresh")
        order.append(ResourceManifest.read_from_root(path))
        return Fetched()

    manager.guard_refresh(cached, refresh)

    # Nothing claims the new source before it is actually there.
    assert order == ["refresh", None]
    assert ResourceManifest.read_from_root(cached.path) is not None


def test_remove_resources_honors_read_only_guard(tmp_path):
    writable = cache_directory.CacheDirectory(location=str(tmp_path / "w"))
    read_only = cache_directory.CacheDirectory(
        location=str(tmp_path / "ro"), is_read_only=True
    )
    resource = make_tool_resource()

    manager = make_classic_manager(writable)
    cached = manager.resolve_cached_resource(resource)
    os.makedirs(cached.path)

    removed, skipped = manager.remove_resources([cached])

    assert [entry.path for entry in removed] == [cached.path]
    assert skipped == []
    assert not os.path.exists(cached.path)

    ro_manager = make_classic_manager(read_only)
    ro_cached = ro_manager.resolve_cached_resource(resource)
    os.makedirs(ro_cached.path)

    removed, skipped = ro_manager.remove_resources([ro_cached])

    assert removed == []
    assert [entry.path for entry in skipped] == [ro_cached.path]
    assert os.path.exists(ro_cached.path)


def test_remove_resources_skips_a_resource_that_is_already_gone(tmp_path):
    manager = make_classic_manager(
        cache_directory.CacheDirectory(location=str(tmp_path / "w"))
    )

    cached = manager.resolve_cached_resource(make_tool_resource())

    assert manager.remove_resources([cached]) == ([], [])


def test_a_resource_being_installed_is_unidentified_whatever_it_contains(tmp_path):
    # guard_install stages under `<root>.tmp` with the manifest inside it. A
    # killed golem leaves one of those behind, and without the name rule it would
    # list as a resource of its own.
    cache_root = str(tmp_path / "cache")
    make_resource(
        cache_root,
        cache_configuration.TOOLS_SUBDIR,
        "demo.tmp",
        manifest_kind=ResourceKind.TOOL,
    )
    manager = make_classic_manager(cache_directory.CacheDirectory(location=cache_root))

    scanned = manager.scan(compute_size=False)

    assert [resource.is_identified for resource in scanned] == [False]
    assert cache_manager.CacheManager.unidentified(scanned) == scanned


# -- the two levels under a resource root -----------------------------------


def make_build_profile(variant="debug"):
    return BuildProfile(
        osystem="linux",
        arch="x86_64",
        compiler="gcc-15.2.0",
        runtime_link="shared",
        runtime_variant="debug",
        link="static",
        variant=variant,
    )


def make_minimizing_manager(*locations):
    return cache_manager.get_cache_manager(
        make_cache_configuration(
            *locations, minimization_enabled=True, minimization_length=8
        )
    )


def test_a_build_profile_directory_uses_the_readable_name(tmp_path):
    manager = make_classic_manager(
        cache_directory.CacheDirectory(location=str(tmp_path))
    )

    assert manager.make_build_profile_directory(
        str(tmp_path / "r"), make_build_profile()
    ) == os.path.join(str(tmp_path / "r"), "linux~x86_64~gcc-15.2.0~sh~d~st~d")


def test_a_minimized_build_profile_directory_is_named_after_its_fields(tmp_path):
    # The digest covers the fields, not the name. The name abbreviates `shared`
    # to `sh`, so a digest of the name would rename every build the day an
    # abbreviation changed.
    manager = make_minimizing_manager(
        cache_directory.CacheDirectory(location=str(tmp_path))
    )

    named = manager.make_build_profile_directory(
        str(tmp_path / "r"), make_build_profile()
    )

    assert os.path.basename(named) == safe_part.digest(
        make_build_profile().canonical(), 8
    )
    assert len(os.path.basename(named)) == 8


def test_two_build_profiles_differing_in_one_field_are_two_directories(tmp_path):
    manager = make_minimizing_manager(
        cache_directory.CacheDirectory(location=str(tmp_path))
    )

    assert manager.make_build_profile_directory(
        str(tmp_path / "r"), make_build_profile(variant="debug")
    ) != manager.make_build_profile_directory(
        str(tmp_path / "r"), make_build_profile(variant="release")
    )


def test_an_existing_readable_build_profile_directory_keeps_its_name(tmp_path):
    # The same rule `_get_resource_location` follows one level up, so a cache
    # populated before minimization stays usable.
    manager = make_minimizing_manager(
        cache_directory.CacheDirectory(location=str(tmp_path))
    )
    readable = tmp_path / "r" / "linux~x86_64~gcc-15.2.0~sh~d~st~d"
    readable.mkdir(parents=True)

    assert manager.make_build_profile_directory(
        str(tmp_path / "r"), make_build_profile()
    ) == str(readable)


def seed_build(build_profile_root, built, entry_id="7f03b2d1", last_used=None):
    """Make a build directory with its manifest, as a build leaves it."""
    build_root = os.path.join(build_profile_root, built)
    os.makedirs(build_root, exist_ok=True)
    manifest = build_manifest.BuildManifest(id=entry_id, built=built)
    if last_used is not None:
        manifest.last_used_at = last_used
    manifest.write_to_root(build_root)
    return build_root


def test_a_scan_reads_the_build_profiles_and_the_builds_under_a_root(tmp_path):
    manager, cached = make_installed_tool(tmp_path)
    build_profile_root = os.path.join(cached.path, "linux~x86_64~gcc-15.2.0~sh~d~st~d")
    build_manifest.BuildProfileManifest.create(make_build_profile()).write_to_root(
        build_profile_root
    )
    seed_build(build_profile_root, "c02d5f88")
    seed_build(build_profile_root, "9e71b04a")

    build_profiles = manager.scan_build_profiles(cached)

    assert [build_profile.path for build_profile in build_profiles] == [
        build_profile_root
    ]
    assert build_profiles[0].is_identified
    assert BuildProfile.from_dict(build_profiles[0].fields) == make_build_profile()
    assert [build.name for build in build_profiles[0].builds] == [
        "9e71b04a",
        "c02d5f88",
    ]
    assert all(build.is_identified for build in build_profiles[0].builds)


def test_a_scan_skips_the_fetched_source(tmp_path):
    # `source/` holds the resource's content, not a configuration built from it.
    manager, cached = make_installed_tool(tmp_path)
    os.makedirs(cache_configuration.source_path(cached.path), exist_ok=True)

    assert manager.scan_build_profiles(cached) == []


def test_a_level_without_a_manifest_is_unidentified(tmp_path):
    manager, cached = make_installed_tool(tmp_path)
    build_profile_root = os.path.join(cached.path, "linux~x86_64~gcc-15.2.0~sh~d~st~d")
    os.makedirs(os.path.join(build_profile_root, "c02d5f88"), exist_ok=True)

    build_profile = manager.scan_build_profiles(cached)[0]

    assert not build_profile.is_identified
    assert [build.is_identified for build in build_profile.builds] == [False]


def test_a_level_still_being_written_is_unidentified_whatever_it_contains(tmp_path):
    # The manifest inside a staging directory describes what was being built, not
    # what is there, so the name settles it.
    manager, cached = make_installed_tool(tmp_path)
    staging = os.path.join(cached.path, "linux~x86_64~gcc-15.2.0~sh~d~st~d.tmp")
    build_manifest.BuildProfileManifest.create(make_build_profile()).write_to_root(
        staging
    )
    seed_build(staging, "c02d5f88.tmp")

    build_profile = manager.scan_build_profiles(cached)[0]

    assert not build_profile.is_identified
    assert [build.is_identified for build in build_profile.builds] == [False]


def test_a_level_in_a_read_only_cache_is_not_removed(tmp_path):
    manager, cached = make_installed_tool(tmp_path)
    build_profile_root = os.path.join(cached.path, "linux~x86_64~gcc-15.2.0~sh~d~st~d")
    seed_build(build_profile_root, "c02d5f88")
    build_profile = cache_manager.CachedBuildProfile(
        path=build_profile_root, cache_root=cached.cache_root, is_read_only=True
    )

    removed, skipped = cache_manager.CacheManager.remove_levels([build_profile])

    assert (removed, skipped) == ([], [build_profile])
    assert os.path.isdir(build_profile_root)


def test_removing_a_build_profile_leaves_the_resource_over_it(tmp_path):
    manager, cached = make_installed_tool(tmp_path)
    build_profile_root = os.path.join(cached.path, "linux~x86_64~gcc-15.2.0~sh~d~st~d")
    seed_build(build_profile_root, "c02d5f88")
    build_profile = cache_manager.CachedBuildProfile(
        path=build_profile_root, cache_root=cached.cache_root, is_read_only=False
    )

    removed, _ = cache_manager.CacheManager.remove_levels([build_profile])

    assert removed == [build_profile]
    assert not os.path.exists(build_profile_root)
    # The resource itself is untouched, because a dead build is not a dead
    # source.
    assert os.path.isdir(cached.path)


# -- what a refresh onto another content leaves ------------------------------


def make_installed_directory(tmp_path, content="a1b2c3d4"):
    """A copied directory in the cache, its manifest recording what it holds."""
    cache_dir = cache_directory.CacheDirectory(location=str(tmp_path / "cache"))
    manager = make_classic_manager(cache_dir)
    resource = Resource(
        kind=ResourceKind.DEPENDENCY,
        cache_key="@mylib@tmp@_local_",
        source=Source.for_directory((tmp_path / "origin").resolve().as_uri()),
    )
    cached = manager.make_cached_resource(cache_dir, resource)
    os.makedirs(cached.source_path, exist_ok=True)
    manager.write_manifest(cached, fetched=Fetched(content=content))
    return manager, cached


def seed_build_profile(manager, cached, variant="debug"):
    """Make a build profile directory with one build under it."""
    build_profile_root = manager.make_build_profile_directory(
        cached.path, make_build_profile(variant)
    )
    build_manifest.BuildProfileManifest.create(
        make_build_profile(variant)
    ).write_to_root(build_profile_root)
    seed_build(build_profile_root, "c02d5f88")
    return build_profile_root


def test_a_refresh_onto_another_content_removes_every_build_profile(tmp_path, capsys):
    manager, cached = make_installed_directory(tmp_path, content="a1b2c3d4")
    debug = seed_build_profile(manager, cached, variant="debug")
    release = seed_build_profile(manager, cached, variant="release")

    manager.guard_refresh(cached, lambda path: Fetched(content="e5f6a7b8"))

    # Every profile, since one change of content reaches all of them.
    assert not os.path.exists(debug)
    assert not os.path.exists(release)
    assert os.path.isdir(cached.source_path)
    assert "Content of @mylib@tmp@_local_ changed" in capsys.readouterr().out


def test_a_refresh_onto_the_same_content_keeps_the_build_profiles(tmp_path):
    # Where a dirtied copy comes back, the bytes the builds were made from.
    manager, cached = make_installed_directory(tmp_path, content="a1b2c3d4")
    build_profile_root = seed_build_profile(manager, cached)

    manager.guard_refresh(cached, lambda path: Fetched(content="a1b2c3d4"))

    assert os.path.isdir(build_profile_root)


def test_a_refresh_landing_on_no_content_keeps_the_build_profiles(tmp_path):
    # An empty digest means nothing was digested, as an origin that is gone
    # leaves it, therefore nothing is known about what the root holds.
    manager, cached = make_installed_directory(tmp_path, content="a1b2c3d4")
    build_profile_root = seed_build_profile(manager, cached)

    manager.guard_refresh(cached, lambda path: Fetched())

    assert os.path.isdir(build_profile_root)


def test_a_refresh_of_a_source_named_by_a_revision_keeps_the_build_profiles(tmp_path):
    # A revision names a root of its own, so nothing under this one was made
    # from bytes that moved.
    manager, cached = make_installed_tool(tmp_path)
    manager.write_manifest(cached)
    build_profile_root = seed_build_profile(manager, cached)

    manager.guard_refresh(cached, lambda path: Fetched(head="9e71b04a"))

    assert os.path.isdir(build_profile_root)
