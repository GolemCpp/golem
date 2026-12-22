"""
The manifests of a build profile directory and of a build directory.

Golem reads a level in a cache by opening one well-known file at its root, it
describes what the directory's name covers.

A build profile directory may be named after the fields it covers, or a digest
of them once path minimization is enabled.

A build's name is always a digest of its lock entry.

Each three levels (resource, build profile, build) carries its own
`last_used_at` in their manifest. The resource's one can't be older than the
build profile's one, which can't be older than the build's one.
"""

import json
import os
from dataclasses import dataclass
from dataclasses import field

from golemcpp.golem.resolution_store import ResolutionStore
from golemcpp.golem.resource_manifest import utc_now

# The file that describes a level below a resource in cache.
MANIFEST_FILENAME = "manifest.json"

# Manifest current format.
MANIFEST_VERSION = 1

# Path of the lock a build was built against, under the build directory.
# The manifest gives this path instead of copying the lock.
RESOLUTION_LOCK_SUBPATH = ResolutionStore().lock_path


def manifest_path(level_root: str) -> str:
    return os.path.join(level_root, MANIFEST_FILENAME)


@dataclass
class LevelManifest:
    """
    The manifest common to every level of a cache under a resource.

    A level without a manifest is considered unidentified.
    """

    version: int = MANIFEST_VERSION
    created_at: str = ""
    last_used_at: str = ""

    # What the level is.
    KIND = ""

    def make_own_fields(self) -> dict:
        """Make the fields this level's name covers."""
        raise NotImplementedError

    @classmethod
    def read_own_fields(cls, data: dict) -> dict:
        """Read this level's own fields out of a manifest."""
        raise NotImplementedError

    def to_dict(self) -> dict:
        fields = {
            "version": self.version,
            "kind": self.KIND,
            "created_at": self.created_at,
            "last_used_at": self.last_used_at,
        }
        fields.update(self.make_own_fields())
        return fields

    @classmethod
    def read(cls, path: str):
        """Read the manifest of this level, or None."""
        if not os.path.isfile(path):
            return None

        try:
            with open(path, "r", encoding="utf-8") as filein:
                data = json.load(filein)
        except (ValueError, OSError):
            return None

        if not isinstance(data, dict):
            return None

        if data.get("kind") != cls.KIND:
            return None

        if data.get("version") != MANIFEST_VERSION:
            return None

        return cls(
            version=data.get("version", MANIFEST_VERSION),
            created_at=data.get("created_at", ""),
            last_used_at=data.get("last_used_at", ""),
            **cls.read_own_fields(data),
        )

    @classmethod
    def read_from_root(cls, level_root: str):
        return cls.read(manifest_path(level_root))

    def write(self, path: str) -> None:
        # Written to a sibling temp file and replaced  (crash countermeasure).
        os.makedirs(os.path.dirname(path), exist_ok=True)
        temp_path = path + ".tmp"
        with open(temp_path, "w", encoding="utf-8") as fileout:
            json.dump(self.to_dict(), fileout, indent=2)
            fileout.write("\n")
        os.replace(temp_path, path)

    def write_to_root(self, level_root: str) -> None:
        self.write(manifest_path(level_root))

    @classmethod
    def touch(cls, level_root: str) -> None:
        """
        Refresh the `last_used_at` of a level this project just used, best-effort.
        """
        path = manifest_path(level_root)
        manifest = cls.read(path)
        if manifest is None:
            return

        manifest.last_used_at = utc_now()
        try:
            manifest.write(path)
        except OSError:
            pass


@dataclass
class BuildProfileManifest(LevelManifest):
    """What the builds under one directory were configured for."""

    build_profile: dict = field(default_factory=dict)

    KIND = "build_profile"

    @classmethod
    def create(cls, build_profile) -> "BuildProfileManifest":
        now = utc_now()
        return cls(
            build_profile=build_profile.to_dict(), created_at=now, last_used_at=now
        )

    def make_own_fields(self) -> dict:
        return {"build_profile": self.build_profile}

    @classmethod
    def read_own_fields(cls, data: dict) -> dict:
        return {"build_profile": dict(data.get("build_profile", {}))}


@dataclass
class BuildManifest(LevelManifest):
    """
    What a build directory was asked for, copied from the lock entry naming it.

    `id` and `built` are the entry's two digests, `request` and `resolved` its two
    halves, and `lock` gives the path of the rest of the record instead of
    repeating it. `built` is the digest of the three together, so a build
    directory can be checked where it stands.
    """

    id: str = ""
    built: str = ""
    request: dict = field(default_factory=dict)
    resolved: dict = field(default_factory=dict)
    lock: str = RESOLUTION_LOCK_SUBPATH

    KIND = "build"

    @classmethod
    def create(cls, entry) -> "BuildManifest":
        now = utc_now()
        return cls(
            id=entry.id,
            built=entry.built,
            request=entry.request.to_dict(),
            resolved=entry.resolved.to_dict(),
            created_at=now,
            last_used_at=now,
        )

    def make_own_fields(self) -> dict:
        return {
            "id": self.id,
            "built": self.built,
            "request": self.request,
            "resolved": self.resolved,
            "lock": self.lock,
        }

    @classmethod
    def read_own_fields(cls, data: dict) -> dict:
        return {
            "id": data.get("id", ""),
            "built": data.get("built", ""),
            "request": dict(data.get("request", {})),
            "resolved": dict(data.get("resolved", {})),
            "lock": data.get("lock", RESOLUTION_LOCK_SUBPATH),
        }
