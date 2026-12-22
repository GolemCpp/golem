"""
What a resolve left under a build: its lock and the overrides that shaped it.

`golem/resolution/` sits beside `bin`, `include` and `exports` in a build directory,
and holds the subtree lock of that build with the overrides record narrowed to it.
"""

import os
from dataclasses import dataclass

from golemcpp.golem import lockfile
from golemcpp.golem import overrides_record
from golemcpp.golem.lockfile import Lockfile

# The directory a resolve writes under a build's `golem/`.
DIRECTORY_NAME = "resolution"

# What a golem directory is called under a build directory.
GOLEM_DIRNAME = "golem"

# What a resolve under work writes until it is settled.
PENDING_SUFFIX = ".pending"


@dataclass(frozen=True)
class ResolutionStore:
    """The resolution of one build, as the directory holding it."""

    # The `golem/` of the build this resolution belongs to. Relative by default, so
    # the paths come out as a build directory holds them.
    golem_directory: str = GOLEM_DIRNAME

    @property
    def directory(self) -> str:
        return os.path.join(self.golem_directory, DIRECTORY_NAME)

    @property
    def lock_path(self) -> str:
        """Where the lock of this build sits."""
        return os.path.join(self.directory, lockfile.LOCK_FILENAME)

    @property
    def pending_lock_path(self) -> str:
        """Where a resolve under work keeps the lock it is still filling."""
        return self.lock_path + PENDING_SUFFIX

    @property
    def overrides_record_path(self) -> str:
        """Where the record of what the overrides changed sits."""
        return os.path.join(self.directory, overrides_record.OVERRIDES_RECORD_FILENAME)

    def read_overrides_record(self):
        """Read what the overrides changed, empty where nothing was recorded."""
        return overrides_record.OverridesRecord.read(self.overrides_record_path)

    def write(self, lock, overrides) -> None:
        """Write the lock and the overrides record of this build's resolution."""
        os.makedirs(self.directory, exist_ok=True)
        Lockfile(locks=[lock]).write(self.lock_path)
        overrides.write(self.overrides_record_path)
