import subprocess

import pytest

from golemcpp.golem import helpers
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
    parsed = Version.parse_semver("1.2.3-beta+build.5")

    assert parsed is not None
    assert parsed[0] == "1.2.3-beta+build.5"


def test_parse_semver_normalizes_alternative_separators():
    parsed = Version.parse_semver("1_2_3-rc_1+build.5")

    assert parsed is not None
    assert parsed[0] == "1.2.3-rc_1+build.5"


def test_parse_semver_fills_missing_minor_and_patch_with_zeroes():
    parsed = Version.parse_semver("7")

    assert parsed is not None
    assert parsed[0] == "7.0.0"


def test_force_version_updates_semver_fields_and_build_metadata():
    version = Version(build_number=42)

    version.force_version("v1.2.3-rc.1")

    assert version.semver == "1.2.3-rc.1+42"
    assert version.semver_short == "1.2.3"
    assert version.major == 1
    assert version.minor == 2
    assert version.patch == 3
    assert version.prerelease == "rc.1"
    assert version.buildmetadata == "42"
