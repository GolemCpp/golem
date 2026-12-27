import sys
import re
import subprocess
from dataclasses import dataclass, replace

from golemcpp.golem import helpers
from golemcpp.golem.resolved_version import ResolvedVersion


@dataclass(frozen=True)
class Semver:
    """
    Simple semantic version structure.
    """

    major: int = 0
    minor: int = 0
    patch: int = 0
    prerelease: str = ""
    buildmetadata: str = ""

    @classmethod
    def from_match(cls, match):
        """
        Make a semver from a regex matched version.
        """
        return cls(
            major=int(match.group("major") or 0),
            minor=int(match.group("minor") or 0),
            patch=int(match.group("patch") or 0),
            prerelease=match.group("prerelease") or "",
            buildmetadata=match.group("buildmetadata") or "",
        )

    @property
    def short(self):
        return "{}.{}.{}".format(self.major, self.minor, self.patch)

    def __str__(self):
        version = self.short
        if self.prerelease:
            version += "-" + self.prerelease
        if self.buildmetadata:
            version += "+" + self.buildmetadata
        return version


class Version:
    def __init__(self, working_dir=None, build_number=None):
        if not working_dir:
            self.gitlong = "0.0.0"
            self.gitshort = "0.0.0"
            self.githash = ""
            self.gitmessage = ""
            self.gitbranch = ""
            self.build_number = build_number
            self.update_semver()
            return

        self.gitlong = Version.retrieve_gitlong(
            working_dir=working_dir, default="0.0.0"
        )
        self.gitshort = Version.retrieve_gitshort(
            working_dir=working_dir, default="0.0.0"
        )
        self.githash = Version.retrieve_githash(working_dir=working_dir)
        self.gitmessage = Version.retrieve_gitmessage(
            working_dir=working_dir, commit_hash=self.githash
        )
        self.gitbranch = Version.retrieve_gitbranch(working_dir=working_dir, default="")
        self.build_number = build_number
        self.update_semver()

    def use_reference_hint(self, hint):
        """
        Use the hint as the version when none was found.
        """
        if not hint or self.gitshort != "0.0.0":
            return

        self.gitlong = hint
        self.gitshort = hint
        self.update_semver()

    def to_resolved_version(self, reference_hint=""):
        """
        Make the resolved version of this project, preferring the hint if provided.
        """
        return ResolvedVersion(
            reference=reference_hint or self.gitlong, revision=self.githash
        )

    def update_semver(self):
        git_hash = Version.parse_git_hash(self.gitlong)

        if git_hash:
            self.gitshort = git_hash[0]
            self.gitlong = git_hash[1]

            self.gitlong_semver = "0.0.0"
            self.semver = "0.0.0"
        else:
            self.gitlong_semver = self.gitlong
            self.semver = self.gitshort

        if self.gitlong_semver[0] == "v":
            self.gitlong_semver = self.gitlong_semver[1:]

        if self.semver[0] == "v":
            self.semver = self.semver[1:]

        semver = Version.parse_semver(self.semver) or Semver()

        if not semver.buildmetadata and self.build_number:
            semver = replace(semver, buildmetadata=str(self.build_number))

        self.major = semver.major
        self.minor = semver.minor
        self.patch = semver.patch
        self.prerelease = semver.prerelease
        self.buildmetadata = semver.buildmetadata
        self.semver_short = semver.short
        self.semver = str(semver)

    @staticmethod
    def parse_git_hash(version):
        # Up to 64: a SHA-256 object name is twice the length of a SHA-1 one, and
        # git is migrating to it.
        hash_regex = r"^[0-9a-fA-F]{7,64}$"
        if re.fullmatch(hash_regex, version):
            return version[:7], version
        return None

    @staticmethod
    def parse_semver(version):
        """
        Parse a version into a `Semver`, or return None when it holds no number.
        """
        semver_regex = r"^(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)(?:-(?P<prerelease>(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?(?:\+(?P<buildmetadata>[0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?$"
        matches = re.search(semver_regex, version)
        if matches:
            return Semver.from_match(matches)

        # Allow alternative separators,
        # but force having Major, Minor and Patch defined
        semver_regex_like = r"(?P<major>0|[1-9]\d*)[\._](?P<minor>0|[1-9]\d*)[\._](?P<patch>0|[1-9]\d*)(?:[-\._](?P<prerelease>(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)(?:[\._](?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?(?:\+(?P<buildmetadata>[0-9a-zA-Z-]+(?:[\._][0-9a-zA-Z-]+)*))?"
        matches = re.search(semver_regex_like, version)
        if matches:
            return Semver.from_match(matches)

        # Allow alternative separators
        semver_regex_like = r"(?P<major>0|[1-9]\d*)(?:[\._](?P<minor>0|[1-9]\d*))?(?:[\._](?P<patch>0|[1-9]\d*))?(?:[-\._](?P<prerelease>(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)(?:[\._](?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?(?:\+(?P<buildmetadata>[0-9a-zA-Z-]+(?:[\._][0-9a-zA-Z-]+)*))?"
        matches = re.search(semver_regex_like, version)
        if matches:
            return Semver.from_match(matches)

        return None

    @staticmethod
    def retrieve_gitlong(working_dir, default=None):

        version_string = None

        try:
            version_string = helpers.read_git(
                ["describe", "--long", "--tags", "--dirty=-d"],
                cwd=working_dir,
                stderr=subprocess.DEVNULL,
            )
            version_string = version_string.splitlines()[0]
        except helpers.GIT_READ_ERRORS:
            version_string = default

        return version_string

    @staticmethod
    def retrieve_gitshort(working_dir, default=None):

        version_string = None

        try:
            version_string = helpers.read_git(
                ["describe", "--abbrev=0", "--tags"],
                cwd=working_dir,
                stderr=subprocess.DEVNULL,
            )
            version_string = version_string.splitlines()[0]
        except helpers.GIT_READ_ERRORS:
            version_string = default

        return version_string

    @staticmethod
    def retrieve_githash(working_dir):
        version_string = None

        try:
            version_string = helpers.read_git(
                ["rev-parse", "HEAD"], cwd=working_dir, stderr=subprocess.DEVNULL
            )
            version_string = version_string.splitlines()[0]
        except helpers.GIT_READ_ERRORS:
            version_string = ""

        return version_string

    @staticmethod
    def retrieve_gitmessage(working_dir, commit_hash):

        message = None

        if not commit_hash:
            return ""

        try:
            message = helpers.read_git(
                ["log", "--format=%B", "-n", "1", commit_hash],
                cwd=working_dir,
                stderr=subprocess.DEVNULL,
            )
            message = message.strip()
        except helpers.GIT_READ_ERRORS:
            message = ""

        return message

    @staticmethod
    def retrieve_gitbranch(working_dir, default=None):

        branch = None

        try:
            branch = helpers.read_git(
                ["rev-parse", "--abbrev-ref", "HEAD"],
                cwd=working_dir,
                stderr=subprocess.DEVNULL,
            )
            branch = branch.strip()
        except helpers.GIT_READ_ERRORS:
            branch = default

        return branch
