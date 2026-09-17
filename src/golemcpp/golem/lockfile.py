"""
`golemfile.lock`: what a project's dependencies resolved to.

A reader of this file must find the section whose `resolved_for` matches the context
it stands in.

The file holds `version` and `locks`, one lock section per context the project was
resolved under, a build directory's holds one.

A section contains:

- `resolved_for`: the values every `when(...)` in the tree was evaluated against, and
  only the fields some condition tested.
- `dependencies`: the root's dependencies as entry ids calculated on what's asked.
- `entries`: all the dependencies represented as what's asked (`RequestedBuild`),
  what's resolved (`BuildResolution`), and what other dependencies they depend on.

Three important design decisions:

1. The full dependency tree is in the file, as npm's and Cargo's are:

- So that a command knows the graph without walking it.
- So that a person opening the file sees what asks what.

2. What a project asks is in the file in full, where Cargo and npm key
   entries by their answer.

This has benefits for Golem's model. It allows the following:

- Golem can pair entries in the lock from the project file declarations.
  * Because a build re-reads its golemfile and looks the lock up by what it declared,
    so an entry has to be findable by the question.
- The request becomes part of what's used to calculate `id` and `built`.
  * Custom configurations, asked options, link settings are all part of the request.
    `id` is calculated on them to identify dependencies asking for the same thing.
    `built` is calculated on them to tell apart, in the cache, the builds of different
    asks.
- A change in a project file on what's asked by a dependency makes the lock stale.
- A forced resolve's refusal can name the dependency as it is found in the project
  file.
- The request shows what an override did.
- Golem can detect diamonds and `--only-update-dependencies-regex` can read requests.
- The build directory becomes self-describing, since it contains a lock.

3. `id` and `built` are derived, recomputable from the rest of the file:

- `id`, so a dependency is one token, one read to check all of what it involves.
- `built`, so a build reads its directory's name off the entry directly.
"""

import json
import os
from dataclasses import dataclass
from dataclasses import field

from golemcpp.golem.build_resolution import BuildResolution
from golemcpp.golem.requested_build import RequestedBuild

# The name a lock carries wherever it is found: under a build directory, and at a project
# root once committed.
LOCK_FILENAME = "golemfile.lock"

# Bumped whenever the shape changes.
LOCK_VERSION = 1


@dataclass(frozen=True)
class LockEntry:
    request: RequestedBuild
    resolved: BuildResolution = field(default_factory=BuildResolution)
    # The ids of the entries this one asks for, in the order it declared them.
    dependencies: tuple = ()
    # The digest of the record the parent writes under the build directory.
    built: str = ""

    @property
    def id(self) -> str:
        return self.request.id

    def to_dict(self) -> dict:
        recorded = {"id": self.id}
        if self.built:
            recorded["built"] = self.built
        recorded["request"] = self.request.to_dict()
        resolved = self.resolved.to_dict()
        if resolved:
            recorded["resolved"] = resolved
        recorded["dependencies"] = list(self.dependencies)
        return recorded

    @classmethod
    def from_dict(cls, data: dict) -> "LockEntry":
        entry = cls(
            request=RequestedBuild.from_dict(data.get("request", {})),
            resolved=BuildResolution.from_dict(data.get("resolved")),
            dependencies=tuple(data.get("dependencies", ())),
            built=data.get("built", ""),
        )
        recorded = data.get("id")
        if recorded and recorded != entry.id:
            raise ValueError(
                "Lock entry {} does not digest its request, which digests to {}: "
                "the file was written by another golem, or edited".format(
                    recorded, entry.id
                )
            )
        return entry


@dataclass
class Lock:
    """A lock resolved for a certain context, a section in the file."""

    # Only the fields some `when(...)` in the tree tested.
    # A field absent here matches any value.
    resolved_for: dict = field(default_factory=dict)
    # The root's own dependencies.
    dependencies: tuple = ()
    entries: dict = field(default_factory=dict)

    def matches(self, context: dict) -> bool:
        """
        Check whether this section was resolved for `context`.

        Every field it names must be equal. A field it does not name matches anything.
        """
        return all(
            name in context and context[name] == value
            for name, value in self.resolved_for.items()
        )

    def disagreements(self, context: dict) -> list:
        """List the fields on which this section and `context` differ, by name."""
        return [
            (name, value, context.get(name))
            for name, value in self.resolved_for.items()
            if name not in context or context[name] != value
        ]

    def entry(self, entry_id: str) -> LockEntry:
        return self.entries[entry_id]

    def add(self, entry: LockEntry) -> None:
        self.entries[entry.id] = entry

    def reachable(self, ids) -> list:
        """List the ids below `ids`, each once, in walk order."""
        seen = []
        pending = list(ids)
        while pending:
            entry_id = pending.pop(0)
            if entry_id in seen:
                continue
            seen.append(entry_id)
            pending.extend(self.entries[entry_id].dependencies)
        return seen

    def subtree(self, entry_id: str) -> "Lock":
        """
        Extract the lock of the project an entry names.

        It extracts the entry's dependencies as the root's, and everything reachable
        below it. A parent writes it under that dependency's build directory.
        """
        entry = self.entries[entry_id]
        return Lock(
            resolved_for=dict(self.resolved_for),
            dependencies=entry.dependencies,
            entries={
                reached: self.entries[reached]
                for reached in self.reachable(entry.dependencies)
            },
        )

    def merge(self, other: "Lock") -> None:
        """
        Fold a dependency's lock into this one.

        The entries join, and the fields its conditions tested join `resolved_for`.

        Two entries with one id are one entry.

        Two entries with one resolution key means they ask for a common source. But if
        they have two different build resolutions, it means there are two different
        resolutions for the same source, a conflict, refused.

        Sequential resolves never produce a conflict, and parallel ones will be
        re-resolved against the first merged.
        """
        by_key = {
            entry.request.resolution_key: entry for entry in self.entries.values()
        }
        for entry in other.entries.values():
            held = by_key.get(entry.request.resolution_key)
            if held is not None and held.resolved != entry.resolved:
                raise ValueError(
                    "{} resolved twice, to {} and to {}".format(
                        entry.request.location,
                        held.resolved.version.revision,
                        entry.resolved.version.revision,
                    )
                )
            self.entries.setdefault(entry.id, entry)
        for name, value in other.resolved_for.items():
            self.resolved_for.setdefault(name, value)

    def to_dict(self) -> dict:
        return {
            "resolved_for": self.resolved_for,
            "dependencies": list(self.dependencies),
            "entries": [entry.to_dict() for entry in self.entries.values()],
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Lock":
        lock = cls(
            resolved_for=dict(data.get("resolved_for", {})),
            dependencies=tuple(data.get("dependencies", ())),
        )
        for recorded in data.get("entries", ()):
            lock.add(LockEntry.from_dict(recorded))
        return lock


@dataclass
class Lockfile:
    version: int = LOCK_VERSION
    locks: list = field(default_factory=list)

    def section_for(self, context: dict):
        """Find the section resolved for `context`, None when none was."""
        for lock in self.locks:
            if lock.matches(context):
                return lock
        return None

    def record(self, lock: Lock) -> None:
        """
        Keep a section, in place of the one of its own context, append otherwise.

        So a resolve reproducing a known context replaces it.
        """
        for index, held in enumerate(self.locks):
            if held.resolved_for == lock.resolved_for:
                self.locks[index] = lock
                return
        self.locks.append(lock)

    def to_dict(self) -> dict:
        return {
            "version": self.version,
            "locks": [lock.to_dict() for lock in self.locks],
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Lockfile":
        version = data.get("version")
        if version != LOCK_VERSION:
            raise ValueError(
                "Lock version {} is not this golem's, which reads version {}: "
                "resolve again, or update golem".format(version, LOCK_VERSION)
            )
        return cls(
            version=version,
            locks=[Lock.from_dict(recorded) for recorded in data.get("locks", ())],
        )

    @classmethod
    def read(cls, path: str) -> "Lockfile":
        with open(path, "r", encoding="utf-8") as filein:
            return cls.from_dict(json.load(filein))

    def write(self, path: str) -> None:
        """
        Write whole or not at all.

        A sibling temporary replaced into place, so a crash mid-write leaves the
        previous lock rather than a truncated one.
        """
        os.makedirs(os.path.dirname(path), exist_ok=True)
        temp_path = path + ".tmp"
        with open(temp_path, "w", encoding="utf-8") as fileout:
            json.dump(self.to_dict(), fileout, indent=2)
            fileout.write("\n")
        os.replace(temp_path, path)
