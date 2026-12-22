"""
`golemfile.lock`: what a project's dependencies resolved to.

A reader of this file must find the lock whose `resolved_for` matches its current
context (e.g. platform, link settings, etc.).

The file holds `version` and `locks`, one lock per context the project was resolved
under. So *the lock file* is this file, and *a lock* is one context's worth of it.

A lock contains:

- `resolved_for`: the values every `when(...)` in the tree was evaluated against, and
  only the fields some condition tested.
- `dependencies`: the root's dependencies as arrows, each naming an entry and what
  the root asked of it (`DependencyArrow`).
- `entries`: all the dependencies represented as what's asked (`RequestedBuild`),
  what's resolved (`BuildResolution`), and the dependencies they depend on.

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
  - A digest of the request whole.
- `built`, so a build reads its directory's name off the entry directly.
  - A digest of what uniquely identifies the build. (see `lock_built_digest`)
"""

import json
import os
from dataclasses import dataclass
from dataclasses import field
from dataclasses import replace

from golemcpp.golem import condition
from golemcpp.golem import lock_built_digest
from golemcpp.golem.dependency_arrow import DependencyArrow
from golemcpp.golem.build_resolution import BuildResolution
from golemcpp.golem.requested_build import RequestedBuild

# The name a lock carries, wherever it is found.
LOCK_FILENAME = "golemfile.lock"

# Bumped whenever the shape changes.
LOCK_VERSION = 1


@dataclass(frozen=True)
class LockEntry:
    request: RequestedBuild
    resolved: BuildResolution = field(default_factory=BuildResolution)
    # The entries this one asks for, in the order it declared them, each with
    # what it asked of them (see DependencyArrow).
    dependencies: tuple = ()
    # The digest of the record the parent writes under the build directory.
    built: str = ""

    @property
    def id(self) -> str:
        return self.request.id

    def make_context(self, context: dict) -> dict:
        """
        Make the context that the dependency's own resolve used.

        `context` only holds the values every `when(...)` is evaluated against, as
        `condition.make_context_values` builds them. But a request on a dependency can
        change some.
        """
        own_context = dict(context)
        for name in condition.REQUESTED_BUILD_PROFILE_FIELDS:
            if getattr(self.request, name):
                own_context[name] = getattr(self.request, name)
        return own_context

    def to_dict(self) -> dict:
        recorded = {"id": self.id}
        if self.built:
            recorded["built"] = self.built
        recorded["request"] = self.request.to_dict()
        resolved = self.resolved.to_dict()
        if resolved:
            recorded["resolved"] = resolved
        recorded["dependencies"] = [arrow.to_dict() for arrow in self.dependencies]
        return recorded

    @classmethod
    def from_dict(cls, data: dict) -> "LockEntry":
        entry = cls(
            request=RequestedBuild.from_dict(data.get("request", {})),
            resolved=BuildResolution.from_dict(data.get("resolved")),
            dependencies=tuple(
                DependencyArrow.from_dict(arrow)
                for arrow in data.get("dependencies", ())
            ),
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
    """What a project's dependencies resolved to under one context."""

    # Only the fields some `when(...)` in the tree tested.
    # A field absent here matches any value.
    resolved_for: dict = field(default_factory=dict)
    # The root's own dependencies, each with what it asked of them.
    dependencies: tuple = ()
    entries: dict = field(default_factory=dict)

    def matches(self, context: dict) -> bool:
        """
        Check whether this lock was resolved for `context`.

        Every field it names must be equal. A field it does not name matches anything.
        """
        return all(
            name in context and context[name] == value
            for name, value in self.resolved_for.items()
        )

    def disagreements(self, context: dict) -> list:
        """List the fields on which this lock and `context` differ, by name."""
        return [
            (name, value, context.get(name))
            for name, value in self.resolved_for.items()
            if name not in context or context[name] != value
        ]

    def entry(self, entry_id: str) -> LockEntry:
        return self.entries[entry_id]

    def add(self, entry: LockEntry) -> None:
        self.entries[entry.id] = entry

    def list_entry_ids_in_the_subtree(self, arrows) -> list:
        """
        List the entry ids the given arrows reach, each once, in walk order.
        """
        seen = []
        pending = [arrow.id for arrow in arrows]
        while pending:
            entry_id = pending.pop(0)
            if entry_id in seen:
                continue
            seen.append(entry_id)
            pending.extend(arrow.id for arrow in self.entries[entry_id].dependencies)
        return seen

    def list_arrows_pointing_at(self, entry_id: str) -> list:
        """
        List every arrow of this lock pointing at an entry, duplicates removed.

        An entry records how a dependency is built, whereas an arrow records what is
        consumed from it.
        """
        found_arrows = []
        for arrows in [self.dependencies] + [
            entry.dependencies for entry in self.entries.values()
        ]:
            for arrow in arrows:
                if arrow.id == entry_id and arrow not in found_arrows:
                    found_arrows.append(arrow)
        return found_arrows

    def subtree(self, entry_id: str, context: dict) -> "Lock":
        """
        Extract the lock of the project for the given entry.

        It allows the project's lock to be self-sufficient, to compose from it any lock
        needed to build the dependencies below.

        It extracts the entry's dependencies and everything reachable below it, and
        composes the context (`resolved_for`) the entry's own resolve met.
        """
        entry = self.entries[entry_id]
        dependency_context = entry.make_context(context)
        return Lock(
            resolved_for={
                name: dependency_context[name] for name in entry.resolved.conditioned_on
            },
            dependencies=entry.dependencies,
            entries={
                entry_id: self.entries[entry_id]
                for entry_id in self.list_entry_ids_in_the_subtree(entry.dependencies)
            },
        )

    def settle_resolved_for(self, context: dict, conditioned_on) -> None:
        """
        Record the effective conditions met for this lock, given the context values.

        The fields are the ones the project is conditioned on and the ones its
        dependencies reported.
        """
        names = set(conditioned_on)
        for arrow in self.dependencies:
            names |= set(self.entries[arrow.id].resolved.conditioned_on)
        self.resolved_for = {name: context[name] for name in sorted(names)}

    def settle_built(self, entry_id: str, record) -> None:
        """
        Name the build directory of an entry by digesting the record of what it was
        asked. (see `lock_built_digest`)
        """
        self.entries[entry_id] = replace(
            self.entries[entry_id], built=lock_built_digest.digest_record(record)
        )

    def make_built_record(self, entry_id: str, context: dict) -> dict:
        """
        Make a record of what's asked on the dependency we are resolving.

        It is the entry whole, less the two digests of it, `id` and `built`, and
        the lock of everything below it.
        """
        entry = self.entries[entry_id]
        return {
            "request": entry.request.to_dict(),
            "resolved": entry.resolved.to_dict(),
            "lock": self.subtree(entry_id, context).to_dict(),
        }

    def settle_built_entries(self, context: dict) -> None:
        """
        Compute the name the build directory of every entry, leaves first.

        A record carries the `built` of what the build was linked against, therefore
        a leaf is named before whatever asks for it.
        """
        for entry_id in reversed(self.list_entry_ids_in_the_subtree(self.dependencies)):
            self.settle_built(entry_id, self.make_built_record(entry_id, context))

    def merge(self, other: "Lock") -> None:
        """
        Fold a dependency's lock into this one, by joining the entries.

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
                    "'{}' resolved twice, to {} and to {}.\n"
                    "Hint: two requests written the same way are one request. A "
                    "relative path is written against the project declaring it, "
                    "therefore two projects under two parents may write one path "
                    "and name two sources.".format(
                        entry.request.location,
                        held.resolved.describe(),
                        entry.resolved.describe(),
                    )
                )
            self.entries.setdefault(entry.id, entry)

    def to_dict(self) -> dict:
        return {
            "resolved_for": self.resolved_for,
            "dependencies": [arrow.to_dict() for arrow in self.dependencies],
            "entries": [entry.to_dict() for entry in self.entries.values()],
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Lock":
        lock = cls(
            resolved_for=dict(data.get("resolved_for", {})),
            dependencies=tuple(
                DependencyArrow.from_dict(arrow)
                for arrow in data.get("dependencies", ())
            ),
        )
        for recorded in data.get("entries", ()):
            lock.add(LockEntry.from_dict(recorded))
        return lock


@dataclass
class Lockfile:
    version: int = LOCK_VERSION
    locks: list = field(default_factory=list)

    def lock_for(self, context: dict):
        """Find the lock resolved for `context`, None when none was."""
        for lock in self.locks:
            if lock.matches(context):
                return lock
        return None

    def forget(self, context: dict) -> None:
        """Drop every lock matching the context."""
        self.locks = [held for held in self.locks if not held.matches(context)]

    def record(self, lock: Lock, context: dict) -> None:
        """
        Record the lock for the given context in place of any existing lock claiming
        the same context.
        """
        self.forget(context)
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
