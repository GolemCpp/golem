import json
import os
from types import SimpleNamespace

from golemcpp.golem import build_manifest
from golemcpp.golem.build_profile import BuildProfile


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


def make_entry(entry_id="7f03b2d1", built="c02d5f88"):
    """Make the least of a lock entry a build manifest reads."""
    return SimpleNamespace(
        id=entry_id,
        built=built,
        request=SimpleNamespace(
            to_dict=lambda: {"location": "git+https://example.com/d.git#^3.0.0"}
        ),
        resolved=SimpleNamespace(
            to_dict=lambda: {"identity": "@d@example@example.com"}
        ),
    )


def test_a_build_profile_manifest_records_all_seven_fields(tmp_path):
    # A minimized name renders none of them, so the file is the only record of
    # what the builds under it were configured for.
    build_manifest.BuildProfileManifest.create(make_build_profile()).write_to_root(
        str(tmp_path)
    )

    read = build_manifest.BuildProfileManifest.read_from_root(str(tmp_path))

    assert BuildProfile.from_dict(read.build_profile) == make_build_profile()
    assert read.created_at
    assert read.last_used_at == read.created_at


def test_a_build_manifest_records_the_entry_and_the_path_of_the_lock(tmp_path):
    # The two halves of the record sit here and the third stays the file beside
    # it, which is large, changes nothing by being copied, and sits at a known
    # place.
    build_manifest.BuildManifest.create(make_entry()).write_to_root(str(tmp_path))

    read = build_manifest.BuildManifest.read_from_root(str(tmp_path))

    assert (read.id, read.built) == ("7f03b2d1", "c02d5f88")
    assert read.request == {"location": "git+https://example.com/d.git#^3.0.0"}
    assert read.resolved == {"identity": "@d@example@example.com"}
    assert read.lock == os.path.join("golem", "resolution", "golemfile.lock")


def test_a_build_profile_manifest_is_not_read_as_a_build_manifest(tmp_path):
    # Both files are called `manifest.json`, so a reader opens the one name and
    # the file itself records which level wrote it.
    build_manifest.BuildProfileManifest.create(make_build_profile()).write_to_root(
        str(tmp_path)
    )

    assert os.path.isfile(os.path.join(str(tmp_path), "manifest.json"))
    assert build_manifest.BuildManifest.read_from_root(str(tmp_path)) is None


def test_a_level_with_no_manifest_is_unidentified(tmp_path):
    assert build_manifest.BuildProfileManifest.read_from_root(str(tmp_path)) is None
    assert build_manifest.BuildManifest.read_from_root(str(tmp_path)) is None


def test_a_manifest_of_another_version_is_unidentified(tmp_path):
    path = os.path.join(str(tmp_path), build_manifest.MANIFEST_FILENAME)
    with open(path, "w", encoding="utf-8") as fileout:
        json.dump(
            {"kind": "build_profile", "version": 99, "build_profile": {}}, fileout
        )

    assert build_manifest.BuildProfileManifest.read_from_root(str(tmp_path)) is None


def test_a_manifest_that_is_not_json_is_unidentified(tmp_path):
    path = os.path.join(str(tmp_path), build_manifest.MANIFEST_FILENAME)
    with open(path, "w", encoding="utf-8") as fileout:
        fileout.write("half a man")

    assert build_manifest.BuildProfileManifest.read_from_root(str(tmp_path)) is None


def test_touching_a_level_moves_only_its_last_used_at(tmp_path):
    build_manifest.BuildManifest.create(make_entry()).write_to_root(str(tmp_path))
    written = build_manifest.BuildManifest.read_from_root(str(tmp_path))
    written.last_used_at = "2020-01-01T00:00:00+00:00"
    written.write_to_root(str(tmp_path))

    build_manifest.BuildManifest.touch(str(tmp_path))

    read = build_manifest.BuildManifest.read_from_root(str(tmp_path))
    assert read.last_used_at > "2020-01-01T00:00:00+00:00"
    # Using a level moves its `last_used_at` and nothing else.
    assert read.id == "7f03b2d1"


def test_touching_a_level_without_a_manifest_writes_nothing(tmp_path):
    build_manifest.BuildManifest.touch(str(tmp_path))

    assert not os.path.exists(
        os.path.join(str(tmp_path), build_manifest.MANIFEST_FILENAME)
    )
