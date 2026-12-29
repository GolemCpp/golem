import json
from dataclasses import replace

import pytest

from golemcpp.golem import lock_built_digest
from golemcpp.golem import lockfile
from golemcpp.golem.dependency_arrow import DependencyArrow
from golemcpp.golem.export_selection import ExportSelection
from golemcpp.golem.build_resolution import BuildResolution
from golemcpp.golem.dependency_resolution import RecipeLink
from golemcpp.golem.lockfile import Lock
from golemcpp.golem.lockfile import LockEntry
from golemcpp.golem.lockfile import Lockfile
from golemcpp.golem.requested_build import RequestedBuild
from golemcpp.golem.resolved_version import ResolvedVersion
from golemcpp.golem.source_id import SourceId


def make_entry(name, version="^1.0.0", revision=None, dependencies=(), **request):
    return LockEntry(
        request=RequestedBuild(
            location="git+https://github.com/example/{}.git#{}".format(name, version),
            link="shared",
            **request,
        ),
        resolved=BuildResolution(
            identity=SourceId.parse("@{}@example@github.com".format(name)),
            version=ResolvedVersion(
                reference="v" + version.lstrip("^~"), revision=revision or name * 4
            ),
        ),
        dependencies=arrows(*dependencies),
    )


def arrows(*entry_ids):
    """Arrows with no imports and no targets."""
    return tuple(DependencyArrow(id=entry_id) for entry_id in entry_ids)


def make_values(**changed):
    """What a build values the condition fields at."""
    values = {
        "link": "shared",
        "runtime_link": "shared",
        "runtime_variant": "release",
        "variant": "release",
        "osystem": "linux",
        "arch": "x86_64",
        "compiler": "gcc-15.2.0",
        "distribution": "",
        "release": "",
    }
    values.update(changed)
    return values


def make_chain():
    # A -> B -> C -> D, with D asked twice below C under two configurations.
    d_plain = make_entry("d", "^3.0.0")
    d_flagged = make_entry(
        "d", "^3.0.0", configuration={"cxxflags": ["-fno-exceptions"]}
    )
    c = make_entry("c", "~2.1", dependencies=(d_plain.id, d_flagged.id))
    b = make_entry("b", "^1.0.0", dependencies=(c.id,))
    lock = Lock(
        resolved_for={"osystem": "linux", "compiler": "gcc-15.2.0"},
        dependencies=arrows(b.id),
    )
    for entry in (b, c, d_plain, d_flagged):
        lock.add(entry)
    return lock, b, c, d_plain, d_flagged


def test_an_entry_writes_its_id_beside_its_request_and_reads_it_back():
    entry = make_entry("b", dependencies=("7f03b2d1",))

    recorded = entry.to_dict()

    assert recorded["id"] == entry.request.id
    assert recorded["dependencies"] == [{"id": "7f03b2d1"}]
    assert "built" not in recorded
    assert "conditioned_on" not in recorded["resolved"]
    assert LockEntry.from_dict(recorded) == entry

    recorded["resolved"]["conditioned_on"] = ["osystem"]
    read_back = LockEntry.from_dict(dict(recorded, built="9e71b04a"))
    assert read_back.resolved.conditioned_on == ("osystem",)
    assert read_back.built == "9e71b04a"


def test_an_entry_whose_id_does_not_digest_its_request_is_refused():
    recorded = make_entry("b").to_dict()
    recorded["id"] = "00000000"

    with pytest.raises(ValueError, match="another golem, or edited"):
        LockEntry.from_dict(recorded)


def test_two_requests_of_one_source_are_two_entries():
    lock, _, c, d_plain, d_flagged = make_chain()

    assert d_plain.id != d_flagged.id
    assert d_plain.request.resolution_key == d_flagged.request.resolution_key
    assert set(lock.list_entry_ids_in_the_subtree(c.dependencies)) == {
        d_plain.id,
        d_flagged.id,
    }


def test_a_lock_matches_a_context_on_the_fields_it_names_alone():
    lock, *_ = make_chain()

    assert lock.matches(
        {"osystem": "linux", "compiler": "gcc-15.2.0", "arch": "x86_64"}
    )
    assert lock.matches(
        {"osystem": "linux", "compiler": "gcc-15.2.0", "release": "trixie"}
    )
    assert not lock.matches({"osystem": "linux", "compiler": "gcc-15.2.1"})
    assert not lock.matches({"osystem": "linux"})
    assert lock.disagreements({"osystem": "linux", "compiler": "gcc-15.2.1"}) == [
        ("compiler", "gcc-15.2.0", "gcc-15.2.1")
    ]


def test_two_arrows_can_point_at_one_entry():
    # Two declarations of one source asking different targets are one entry and
    # two arrows, therefore `imports` and `targets` cannot sit on the entry.
    d = make_entry("d", "^3.0.0")
    lock = Lock(
        dependencies=(
            DependencyArrow(id=d.id, selection=ExportSelection(targets=("tools",))),
            DependencyArrow(id=d.id, selection=ExportSelection(targets=("samples",))),
        )
    )
    lock.add(d)

    read = Lockfile.from_dict(Lockfile(locks=[lock]).to_dict()).locks[0]

    assert read.dependencies == lock.dependencies
    assert read.list_entry_ids_in_the_subtree(read.dependencies) == [d.id]


def test_the_arrows_pointing_at_an_entry_are_listed_once_each():
    # One entry can be reached by arrows that differ, and by the same arrow twice.
    d = make_entry("d", "^3.0.0")
    c = replace(
        make_entry("c", "~2.1"),
        dependencies=(
            DependencyArrow(id=d.id, selection=ExportSelection(targets=("tools",))),
        ),
    )
    lock = Lock(
        dependencies=(
            DependencyArrow(id=c.id),
            DependencyArrow(id=d.id, selection=ExportSelection(targets=("tools",))),
            DependencyArrow(id=d.id),
        )
    )
    for entry in (c, d):
        lock.add(entry)

    assert lock.list_arrows_pointing_at(d.id) == [
        DependencyArrow(id=d.id, selection=ExportSelection(targets=("tools",))),
        DependencyArrow(id=d.id),
    ]
    assert lock.list_arrows_pointing_at(c.id) == [DependencyArrow(id=c.id)]


def test_the_imports_and_targets_of_an_arrow_are_not_in_the_entry_digest():
    asking = make_entry("c", "~2.1")
    plain = replace(asking, dependencies=arrows("7f03b2d1"))
    asking = replace(
        asking,
        dependencies=(
            DependencyArrow(
                id="7f03b2d1", selection=ExportSelection(targets=("tools",))
            ),
        ),
    )

    assert lock_built_digest.digest_record(
        plain.to_dict()
    ) == lock_built_digest.digest_record(asking.to_dict())


def test_a_subtree_lock_is_an_entry_with_its_arrows_followed():
    lock, b, c, d_plain, d_flagged = make_chain()

    below_b = lock.subtree(b.id, make_values())

    assert below_b.dependencies == arrows(c.id)
    assert set(below_b.entries) == {c.id, d_plain.id, d_flagged.id}
    assert b.id not in below_b.entries
    assert lock.subtree(d_plain.id, make_values()).entries == {}


def conditioned_on(entry, *names):
    """The same entry, conditioned on the given fields."""
    return replace(entry, resolved=replace(entry.resolved, conditioned_on=names))


def test_a_subtree_lock_holds_the_values_its_entry_was_resolved_for():
    # The build is asked static and the entry asked shared, therefore the lock
    # written under that dependency holds shared, and holds no field its own
    # conditions never named.
    lock, b, *_ = make_chain()
    lock.add(conditioned_on(b, "osystem", "link"))

    below_b = lock.subtree(b.id, make_values(link="static"))

    assert below_b.resolved_for == {"osystem": "linux", "link": "shared"}


@pytest.mark.parametrize("state", [lockfile.PENDING, lockfile.RESOLVING])
def test_a_subtree_lock_is_refused_for_an_incomplete_entry(state):
    lock, b, *_ = make_chain()
    lock.add(replace(b, state=state))

    with pytest.raises(ValueError, match="is still {}".format(state)):
        lock.subtree(b.id, make_values())


def test_a_lock_is_only_extracted_from_complete_entries():
    lock, b, c, *_ = make_chain()
    # An incomplete entry that no arrow reaches doesn't matter.
    lock.add(replace(b, state=lockfile.RESOLVING))
    assert c.id in lock.extract_lock_from(arrows(c.id), make_values(), []).entries

    lock, b, c, d_plain, _ = make_chain()
    lock.add(replace(d_plain, state=lockfile.PENDING))
    with pytest.raises(ValueError, match="is still pending"):
        lock.extract_lock_from(arrows(b.id), make_values(), [])


def test_a_lock_is_resolved_for_what_it_and_its_dependencies_are_conditioned_on():
    lock, b, *_ = make_chain()
    lock.add(conditioned_on(b, "link", "variant"))

    extracted = lock.extract_lock_from(
        lock.dependencies, make_values(), ["osystem", "link"]
    )

    assert extracted.resolved_for == {
        "link": "shared",
        "osystem": "linux",
        "variant": "release",
    }


def test_an_entry_is_built_under_the_digest_of_its_record():
    lock, b, *_ = make_chain()

    lock.settle_built(b.id, {"configuration": {}, "options": {}})
    named = lock.entries[b.id].built
    lock.settle_built(b.id, {"options": {}, "configuration": {}})

    # Canonical, so the same record written in another order names one build.
    assert lock.entries[b.id].built == named
    lock.settle_built(b.id, {"configuration": {"cxxflags": ["-O3"]}, "options": {}})
    assert lock.entries[b.id].built != named


def served_by(entry, digest, revision, cookbook="@recipes@golemcpp@github.com#v2=fb0"):
    """The same entry, served by a recipe of a given content, read somewhere."""
    link = RecipeLink(name="@d", cookbook=cookbook, digest=digest, revision=revision)
    return replace(entry, resolved=replace(entry.resolved, recipe=(link,)))


def test_a_built_record_is_the_entry_whole_and_the_lock_below():
    # Nothing is left out for being said elsewhere. The overrides are absent
    # rather than exempt, since they live in a file of their own.
    lock, b, *_ = make_chain()

    record = lock.make_built_record(b.id, make_values())

    assert list(record) == ["request", "resolved", "lock"]
    assert record["request"] == b.request.to_dict()
    assert record["resolved"] == b.resolved.to_dict()


def test_a_built_record_holds_a_lock_and_not_the_file_carrying_one():
    # The format's own version would otherwise name every build directory.
    lock, b, *_ = make_chain()

    record = lock.make_built_record(b.id, make_values())

    assert set(record["lock"]) == {"resolved_for", "dependencies", "entries"}


def test_a_digest_of_a_record_skips_what_the_record_declares():
    lock, b, _, d_plain, _ = make_chain()
    lock.add(served_by(d_plain, "aa11", "c0ffee1"))

    record = lock.make_built_record(b.id, make_values())
    recorded = json.dumps(record)
    digested = json.dumps(lock_built_digest.drop_not_in_built(record))

    # The record says where the recipe was read, and no build is named after it.
    assert "c0ffee1" in recorded
    assert "c0ffee1" not in digested
    # What the recipe holds is what names the build.
    assert "aa11" in digested


def built_of(lock, *entries):
    """What every given entry's build directory is named, after naming them all."""
    lock.settle_built_entries(make_values())
    return tuple(lock.entries[entry.id].built for entry in entries)


def test_what_a_recipe_holds_names_a_build_and_where_it_was_read_does_not():
    lock, b, _, d_plain, _ = make_chain()

    lock.add(served_by(d_plain, "aa11", "c0ffee1"))
    named = built_of(lock, d_plain, b)

    # A cookbook bump that changed no recipe moves its cache key and its
    # revision, and the recipe it serves is the same one, therefore the leaf is
    # the same build and so is its consumer.
    lock.add(
        served_by(
            d_plain, "aa11", "deadbee", cookbook="@recipes@golemcpp@github.com#v3=91c"
        )
    )
    assert built_of(lock, d_plain, b) == named

    # An edited recipe: it is the project file the leaf is built from, therefore
    # the leaf is another build, and so is everything that asks for it.
    lock.add(served_by(d_plain, "bb22", "deadbee"))
    edited = built_of(lock, d_plain, b)
    assert edited[0] != named[0]
    assert edited[1] != named[1]


def asked_as(location, locator, revision=""):
    """One entry, as a consumer wrote its request and as a fetch reached it."""
    return LockEntry(
        request=RequestedBuild(location=location, link="shared"),
        resolved=BuildResolution(
            locator=locator,
            kind="git" if revision else "directory",
            identity=SourceId.from_locator(locator),
            version=ResolvedVersion(reference="v1.0.0", revision=revision),
        ),
    )


def built_names_of(*entries):
    """The names the build directories of a lock asking for every entry carry."""
    lock = Lock(dependencies=arrows(*[entry.id for entry in entries]))
    for entry in entries:
        lock.add(entry)
    lock.settle_built_entries(make_values())
    return {lock.entries[entry.id].built for entry in entries}


def test_a_path_written_two_ways_is_one_build():
    # Two consumers at two depths write one directory two ways. Two entries,
    # since a lock pairs an entry with the declaration as written, and one build.
    near = asked_as("directory+../formatter", "file:///srv/sources/formatter")
    far = asked_as("directory+../../formatter", "file:///srv/sources/formatter")

    assert near.id != far.id
    assert len(built_names_of(near, far)) == 1


def test_a_repository_reached_two_ways_is_one_build():
    # An https remote and an ssh one compose one identity, therefore one commit
    # reached through either is the same content.
    over_https = asked_as(
        "git+https://github.com/example/d.git#^1.0.0",
        "https://github.com/example/d.git",
        revision="d9f0",
    )
    over_ssh = asked_as(
        "git+ssh://git@github.com/example/d.git#^1.0.0",
        "ssh://git@github.com/example/d.git",
        revision="d9f0",
    )

    assert over_https.resolved.identity == over_ssh.resolved.identity
    assert over_https.id != over_ssh.id
    assert len(built_names_of(over_https, over_ssh)) == 1


def test_a_recipe_names_the_build_it_serves_and_no_other():
    # Two leaves asked the same way, one of them served by a recipe.
    lock, _, _, d_plain, d_flagged = make_chain()
    before = built_of(lock, d_plain, d_flagged)

    lock.add(served_by(d_plain, "aa11", "c0ffee1"))
    after = built_of(lock, d_plain, d_flagged)

    assert after[0] != before[0]
    assert after[1] == before[1]


def test_a_child_lock_merges_into_its_parent():
    parent = Lock(resolved_for={"osystem": "linux"}, dependencies=())
    b = make_entry("b")
    parent.add(b)
    child = Lock(resolved_for={"compiler": "gcc-15.2.0"})
    c = make_entry("c")
    child.add(c)
    child.add(b)  # a sibling resolved earlier, adopted: one entry, not two

    parent.merge(child)

    assert set(parent.entries) == {b.id, c.id}
    # What the child's conditions tested travels on its entry, not by merging
    # locks: the parent names its own fields.
    assert parent.resolved_for == {"osystem": "linux"}


def test_a_source_resolved_twice_is_a_conflict():
    parent = Lock()
    parent.add(make_entry("d", revision="aaaa"))
    child = Lock()
    child.add(make_entry("d", revision="bbbb", configuration={"defines": ["X"]}))

    with pytest.raises(ValueError, match="resolved twice"):
        parent.merge(child)


def test_a_path_leading_to_two_directories_is_a_conflict():
    parent = Lock()
    parent.add(asked_as("directory+../formatter", "file:///srv/one/formatter"))
    child = Lock()
    child.add(asked_as("directory+../formatter", "file:///srv/two/formatter"))

    with pytest.raises(ValueError, match="resolved twice"):
        parent.merge(child)


def test_an_entry_added_after_a_merge_can_be_a_conflict():
    # A dependency is added once resolved, therefore after what is below it.
    lock = Lock()
    lock.merge_entry(asked_as("directory+lib", "file:///srv/lib/lib"))

    with pytest.raises(ValueError, match="resolved twice"):
        lock.merge_entry(asked_as("directory+lib", "file:///srv/lib"))


def test_two_requests_of_one_source_may_be_conditioned_on_different_fields():
    parent = Lock()
    plain = conditioned_on(make_entry("d"), "osystem")
    parent.add(plain)
    child = Lock()
    flagged = conditioned_on(
        make_entry("d", configuration={"defines": ["X"]}), "osystem", "variant"
    )
    child.add(flagged)

    parent.merge(child)

    assert set(parent.entries) == {plain.id, flagged.id}


def pending(entry, *dependencies):
    """The entry as a project declares it, before its dependency is resolved."""
    return replace(
        entry,
        state=lockfile.PENDING,
        dependencies=arrows(*[held.id for held in dependencies]),
    )


def lock_of(*entries):
    return Lock(entries={entry.id: entry for entry in entries})


def test_a_complete_entry_replaces_a_pending_one_and_never_the_reverse():
    complete = conditioned_on(make_entry("d"), "osystem")

    for first, second in (
        (pending(complete), complete),
        (complete, pending(make_entry("d"))),
    ):
        lock = Lock()
        lock.merge_entry(first)
        lock.merge_entry(second)
        assert lock.entries == {complete.id: complete}


def test_two_complete_entries_have_to_be_equal():
    lock = Lock()
    lock.merge_entry(replace(make_entry("d"), built="aa11"))
    # A build directory is named again once the whole lock is known.
    lock.merge_entry(replace(make_entry("d"), built="bb22"))

    with pytest.raises(ValueError, match="twice, and differently"):
        lock.merge_entry(conditioned_on(make_entry("d"), "osystem"))


def test_a_pending_lock_has_one_resolving_entry():
    a, b, done = make_entry("a"), make_entry("b"), make_entry("done")
    lock = Lock(dependencies=arrows(a.id, done.id))
    lock.entries = lock_of(pending(a), pending(b), done).entries

    below = lock.make_pending_lock(a.id)
    below.initialize_resolving_arrows(arrows(b.id))
    deeper = below.make_pending_lock(b.id)

    assert below.find_resolving_entry().id == a.id
    assert {entry.id: entry.state for entry in deeper.entries.values()} == {
        a.id: lockfile.PENDING,
        b.id: lockfile.RESOLVING,
        done.id: "",
    }
    assert [entry.id for entry in deeper.list_resolving_chain()] == [a.id, b.id]
    # The lock it is made from stays as it is.
    assert lock.find_resolving_entry() is None
    assert lock.entries[a.id].dependencies == ()


def test_the_resolving_arrows_are_initialized_only_once():
    a, b, c = make_entry("a"), make_entry("b"), make_entry("c")
    root = lock_of(pending(a), pending(b), pending(c))
    root.initialize_resolving_arrows(arrows(a.id))
    below = root.make_pending_lock(a.id)
    below.initialize_resolving_arrows(arrows(b.id))

    for lock, held in ((root, arrows(a.id)), (below, arrows(b.id))):
        with pytest.raises(ValueError, match="already set"):
            lock.initialize_resolving_arrows(arrows(c.id))
        assert lock.list_resolving_arrows() == held


def test_the_chain_goes_through_every_project_being_resolved():
    # The root and A both declare C too, which A reaches through B here.
    a, b, c = make_entry("a"), make_entry("b"), make_entry("c")
    lock = Lock(dependencies=arrows(c.id, a.id))
    lock.entries = lock_of(pending(c), pending(b, c), pending(a, c, b)).entries

    chain = lock.make_pending_lock(c.id).list_resolving_chain()

    assert [entry.id for entry in chain] == [a.id, b.id, c.id]


def test_a_sibling_waiting_or_resolved_is_not_in_the_chain():
    c = make_entry("c")
    waiting = pending(make_entry("waiting"))
    resolved = make_entry("resolved")
    lock = Lock(dependencies=arrows(waiting.id, resolved.id, c.id))
    lock.entries = lock_of(waiting, resolved, pending(c)).entries

    below = lock.make_pending_lock(c.id)

    assert [entry.id for entry in below.list_resolving_chain()] == [c.id]
    below.initialize_resolving_arrows(arrows(waiting.id, resolved.id))
    assert below.list_resolving_arrows() == arrows(waiting.id, resolved.id)


def located(name, revision="", link="shared"):
    locator = "https://host/{}.git".format(name)
    return pending(
        LockEntry(
            request=RequestedBuild(location="git+" + locator, link=link),
            resolved=BuildResolution(
                locator=locator,
                kind="git",
                identity=SourceId.from_locator(locator),
                version=ResolvedVersion(reference="v1", revision=revision or name),
            ),
        )
    )


@pytest.mark.parametrize("link", ["shared", "static"])
def test_a_cycle_is_refused_and_printed_from_the_root(link):
    # Asked another way, it is another entry, but still the source being resolved.
    a, b, again = located("a"), located("b"), located("a", link=link)
    lock = Lock(dependencies=arrows(a.id))
    lock.entries = lock_of(replace(a, dependencies=arrows(b.id)), b).entries
    below = lock.make_pending_lock(b.id)
    below.merge_entry(again)

    with pytest.raises(RuntimeError) as refusal:
        below.initialize_resolving_arrows(arrows(again.id))

    assert str(refusal.value).splitlines()[0] == (
        "The dependencies form a cycle: root project -> https://host/a.git#a -> "
        "https://host/b.git#b -> https://host/a.git#a"
    )


def test_a_version_is_found_by_the_source_and_the_version_asked():
    entry = asked_as("git+../clock#^1.0.0", "file:///one/clock", revision="cccc")
    lock = lock_of(entry)
    elsewhere = replace(
        entry.resolved, identity=SourceId.from_locator("file:///two/clock")
    )
    other_version = replace(entry.request, location="git+../clock#^2.0.0")
    other_regex = replace(entry.request, version_regex="v(.*)")

    assert lock.find_version(entry.request, entry.resolved).revision == "cccc"
    assert lock.find_version(entry.request, elsewhere) is None
    assert lock.find_version(other_version, entry.resolved) is None
    assert lock.find_version(other_regex, entry.resolved) is None


def test_a_version_is_never_shared_between_a_repository_and_a_copied_directory():
    # One path, therefore one identity, whether it is cloned or copied.
    identity = SourceId.from_locator("file:///one/clock")
    repository = LockEntry(
        request=RequestedBuild(location="git+file:///one/clock"),
        resolved=BuildResolution(
            kind="git",
            identity=identity,
            version=ResolvedVersion(reference="v1", revision="cccc"),
        ),
    )
    directory = LockEntry(
        request=RequestedBuild(location="directory+file:///one/clock"),
        resolved=BuildResolution(kind="directory", identity=identity),
    )

    def find_version(held, asked):
        return lock_of(*held).find_version(asked.request, asked.resolved)

    assert find_version([repository], directory) is None
    assert find_version([directory], repository) is None
    assert find_version([directory, repository], repository).revision == "cccc"


def test_a_state_is_only_written_and_read_in_a_pending_lock(tmp_path):
    path = str(tmp_path / "golemfile.lock")
    entry = pending(make_entry("d"))
    written = Lockfile(locks=[lock_of(entry)])

    with pytest.raises(ValueError, match="still pending"):
        written.write(path)

    written.write(path, is_pending=True)
    with pytest.raises(ValueError, match="still pending"):
        Lockfile.read(path)
    (read,) = Lockfile.read(path, is_pending=True).locks
    assert read.entries == {entry.id: entry}


def test_a_lockfile_round_trips_through_disk(tmp_path):
    lock, *_ = make_chain()
    path = tmp_path / "golem" / "resolution" / lockfile.LOCK_FILENAME
    written = Lockfile(locks=[lock])

    written.write(str(path))
    read = Lockfile.read(str(path))

    assert read.version == lockfile.LOCK_VERSION
    assert [held.to_dict() for held in read.locks] == [lock.to_dict()]
    assert not (path.parent / (lockfile.LOCK_FILENAME + ".tmp")).exists()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert list(data) == ["version", "locks"]


def test_a_lockfile_of_another_version_is_refused(tmp_path):
    path = tmp_path / lockfile.LOCK_FILENAME
    path.write_text(json.dumps({"version": 0, "locks": []}), encoding="utf-8")

    with pytest.raises(ValueError, match="update golem"):
        Lockfile.read(str(path))


def test_a_lock_replaces_the_one_of_its_own_context_and_joins_the_others():
    held = Lockfile()
    linux = Lock(resolved_for={"osystem": "linux"})
    windows = Lock(resolved_for={"osystem": "windows"})
    held.record(linux, {"osystem": "linux", "arch": "x86_64"})
    held.record(windows, {"osystem": "windows", "arch": "x86_64"})
    again = Lock(resolved_for={"osystem": "linux"}, dependencies=arrows("e41c8a0f"))

    held.record(again, {"osystem": "linux", "arch": "x86_64"})

    assert held.locks == [windows, again]
    assert held.lock_for({"osystem": "windows", "arch": "x86_64"}) is windows
    assert held.lock_for({"osystem": "macos"}) is None


def test_a_lock_matching_a_context_goes_however_few_fields_it_names():
    held = Lockfile()
    anything = Lock(resolved_for={})
    held.record(anything, {"osystem": "linux"})
    named = Lock(resolved_for={"osystem": "linux"})

    held.record(named, {"osystem": "linux"})

    # The lock resolved before a `when(osystem=...)` existed matched this
    # context too, therefore it claimed an answer this resolve has replaced.
    assert held.locks == [named]


def test_a_lock_resolved_for_another_context_stays():
    held = Lockfile()
    windows = Lock(resolved_for={"osystem": "windows"})
    held.record(windows, {"osystem": "windows"})

    held.forget({"osystem": "linux"})

    assert held.locks == [windows]
