import subprocess

import pytest

from golemcpp.golem import helpers
from golemcpp.golem.version import Semver
from golemcpp.golem.version import Version


def run_git(*params, cwd):
    # The settings of whoever runs the suite must not change what git does here.
    settings = [
        "user.name=golem",
        "user.email=golem@example.test",
        "commit.gpgsign=false",
        "tag.gpgsign=false",
    ]
    options = [option for setting in settings for option in ("-c", setting)]
    return subprocess.check_output(["git", *options, *params], cwd=cwd, text=True)


@pytest.fixture
def tagged_repository(tmp_path):
    run_git("init", "--quiet", cwd=tmp_path)
    run_git("symbolic-ref", "HEAD", "refs/heads/main", cwd=tmp_path)
    run_git("commit", "--quiet", "--allow-empty", "-m", "Release", cwd=tmp_path)
    run_git("tag", "v1.3.2", cwd=tmp_path)
    return tmp_path


def test_version_reads_the_tag_and_the_commit_of_a_repository(tagged_repository):
    commit = run_git("rev-parse", "HEAD", cwd=tagged_repository).strip()

    version = Version(working_dir=str(tagged_repository))

    assert (version.major, version.minor, version.patch) == (1, 3, 2)
    assert version.semver == "1.3.2"
    assert version.gitshort == "v1.3.2"
    assert version.gitlong.startswith("v1.3.2-0-g")
    assert version.githash == commit
    assert version.gitmessage == "Release"
    assert version.gitbranch == "main"


@pytest.mark.parametrize(
    "tag, semver",
    [
        ("v1", "1.0.0"),
        ("v1.4", "1.4.0"),
        ("n7.1", "7.1.0"),
        ("v1.4-rc1", "1.4.0-rc1"),
    ],
)
def test_version_uses_zero_when_the_tag_has_no_minor_or_patch(tmp_path, tag, semver):
    run_git("init", "--quiet", cwd=tmp_path)
    run_git("commit", "--quiet", "--allow-empty", "-m", "Release", cwd=tmp_path)
    run_git("tag", tag, cwd=tmp_path)

    version = Version(working_dir=str(tmp_path))

    assert version.semver == semver
    assert version.gitshort == tag


def test_version_uses_defaults_outside_a_repository(tmp_path):
    version = Version(working_dir=str(tmp_path))

    assert version.semver == "0.0.0"
    assert version.githash == ""
    assert version.gitmessage == ""
    assert version.gitbranch == ""


def test_version_reads_the_commit_when_the_repository_is_untagged(tmp_path):
    run_git("init", "--quiet", cwd=tmp_path)
    run_git("commit", "--quiet", "--allow-empty", "-m", "Start", cwd=tmp_path)

    version = Version(working_dir=str(tmp_path))

    assert version.semver == "0.0.0"
    assert version.githash == run_git("rev-parse", "HEAD", cwd=tmp_path).strip()


def test_version_uses_defaults_when_git_is_missing(tagged_repository, monkeypatch):
    def fail(*args, **kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr(helpers, "read_git", fail)

    assert Version(working_dir=str(tagged_repository)).semver == "0.0.0"


def test_version_raises_an_unexpected_error(tagged_repository, monkeypatch):
    def fail(*args, **kwargs):
        raise NameError("helpers")

    monkeypatch.setattr(helpers, "read_git", fail)

    with pytest.raises(NameError):
        Version(working_dir=str(tagged_repository))


def test_parse_git_hash_accepts_short_and_long_hashes():
    assert Version.parse_git_hash("abcdef1") == ("abcdef1", "abcdef1")
    assert Version.parse_git_hash("abcdef1234567890") == ("abcdef1", "abcdef1234567890")
    # A SHA-256 object name is twice as long as a SHA-1 one, and still a hash.
    assert Version.parse_git_hash("a" * 64) == ("aaaaaaa", "a" * 64)


def test_parse_git_hash_rejects_non_hash_values():
    assert Version.parse_git_hash("v1.2.3") is None


def test_parse_semver_accepts_standard_semver():
    semver = Version.parse_semver("1.2.3-beta+build.5")

    assert semver == Semver(1, 2, 3, prerelease="beta", buildmetadata="build.5")
    assert semver.short == "1.2.3"
    assert str(semver) == "1.2.3-beta+build.5"


def test_parse_semver_normalizes_alternative_separators():
    semver = Version.parse_semver("1_2_3-rc_1+build.5")

    assert str(semver) == "1.2.3-rc_1+build.5"


def test_parse_semver_fills_missing_minor_and_patch_with_zeroes():
    assert Version.parse_semver("7") == Semver(7, 0, 0)
    assert Version.parse_semver("7.1") == Semver(7, 1, 0)


def test_parse_semver_rejects_a_version_without_a_number():
    assert Version.parse_semver("nightly") is None


def test_use_reference_hint_keeps_the_version_found_in_the_repository(
    tagged_repository,
):
    version = Version(working_dir=str(tagged_repository))

    version.use_reference_hint("main")

    assert version.gitshort == "v1.3.2"
    assert version.semver == "1.3.2"


def test_use_reference_hint_ignores_an_empty_hint():
    version = Version()

    version.use_reference_hint("")

    assert version.semver == "0.0.0"


def test_use_reference_hint_updates_semver_fields_and_build_metadata():
    version = Version(build_number=42)

    version.use_reference_hint("v1.2.3-rc.1")

    assert version.semver == "1.2.3-rc.1+42"
    assert version.semver_short == "1.2.3"
    assert version.major == 1
    assert version.minor == 2
    assert version.patch == 3
    assert version.prerelease == "rc.1"
    assert version.buildmetadata == "42"
