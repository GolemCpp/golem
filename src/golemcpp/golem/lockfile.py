"""
`golemfile.lock`: contains what the project's dependencies resolved to.

The *lock file* contains one or more *locks*, one per context the project is resolved
and locked under.

A lock per context:

A context is made out of both what the environment is (e.g. platform, etc.) and what
the user asked (e.g. link settings, etc.).

Each lock found in the file contains a `resolved_for` describing the specific context
it locks, but only with the fields that the conditions of the project and its
dependencies use. As an example, a tree that never uses conditions leaves an empty
`resolved_for`.

Therefore, finding the *lock* that matches the current context involves finding the
`resolved_for` that matches the current context.

A lock contains:

- `resolved_for`: as explained above, the values every `when(...)` in the tree was
  evaluated against, and only the fields some condition tested.
- `dependencies`: the root's dependencies as arrows, each naming an entry and what
  the root asked of it (`DependencyArrow`).
- `entries`: all the dependencies represented as what's asked (`RequestedBuild`),
  what's resolved (`BuildResolution`), and the dependencies they depend on.

Three important design decisions:

1. The full dependency tree is in the file, as npm's and Cargo's are:

- So that a command knows the graph without walking it.
- So that a person opening the file sees what requests what.

2. What a project requests is in the file in full, where Cargo and npm key
   entries by what is resolved.

This has benefits for Golem's model. It allows the following:

- Pairing the declarations in the project file with the entries in the lock, which the
  build step relies on.
- Separating the builds per request, however customized they are.
- Detecting changes in what's requested in a project file.
- Naming the dependency involved in a failure by what the project file requests.
- Showing what an override matching a request did to it.
- Detecting diamonds, and choosing which versions to update with
  `--only-update-dependencies-regex`.

3. `id` and `built` are derived, recomputable from the rest of the file:

- `id`, so a dependency request is one token.
  - A digest of the request whole.
- `built`, so the directory of a build is known, however customized the build is.
  - A digest of what uniquely identifies the build. (see `lock_built_digest`)

While a resolve runs:

A project hands a *pending lock* down to each dependency it resolves. It is a view of
the whole tree, made for that dependency, with everything known so far. An entry not
completely resolved yet has a `state`:

- `pending`: the version is chosen, but the conditions and the subtree may be missing.
- `resolving`: the dependency this pending lock is handed to. Only one can be found
  in the pending lock.

A complete entry has no state. The lock file of a project only holds complete entries.

Side notes regarding other design decisions:

Allowing dependencies to refer to each other was considered, as long as what they
import doesn't create a cycle. But it was ruled out. It would create another
dependency tree, implicit and hidden under the real, intended one. Users could then
design rather ugly dependency trees, hard to reason with, since they aren't showing
everything. A good design is only explicit.
"""

import json
import os
from dataclasses import dataclass
from dataclasses import field
from dataclasses import replace

from golemcpp.golem import condition
from golemcpp.golem import lock_built_digest
from golemcpp.golem import source
from golemcpp.golem.dependency_arrow import DependencyArrow
from golemcpp.golem.build_resolution import BuildResolution
from golemcpp.golem.requested_build import RequestedBuild

# The name a lock carries, wherever it is found.
LOCK_FILENAME = "golemfile.lock"

# Bumped whenever the shape changes.
LOCK_VERSION = 1

# The states of a lock entry not completely resolved yet.
PENDING = "pending"
RESOLVING = "resolving"


@dataclass(frozen=True)
class LockEntry:
    request: RequestedBuild
    resolved: BuildResolution = field(default_factory=BuildResolution)
    # The entries this one asks for, in the order it declared them, each with
    # what it asked of them (see DependencyArrow).
    dependencies: tuple = ()
    # The digest of the record the parent writes under the build directory.
    built: str = ""
    # `PENDING` or `RESOLVING`, and empty once the entry is complete.
    state: str = ""

    @property
    def id(self) -> str:
        return self.request.id

    @property
    def source(self) -> tuple:
        """The resolved source and revision."""
        return (self.resolved.identity, self.resolved.version.revision)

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
        if self.state:
            recorded["state"] = self.state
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
            state=data.get("state", ""),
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
        List the entry ids the given arrows point at, each once, in walk order.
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
        needed to build the dependencies of its subtree.

        It extracts the whole subtree of the entry, and composes the context
        (`resolved_for`) the entry's own resolve met.

        The entry has to be complete.
        """
        self.require_complete([entry_id])

        entry = self.entries[entry_id]
        return self.extract_lock_from(
            entry.dependencies,
            entry.make_context(context),
            entry.resolved.conditioned_on,
        )

    def extract_lock_from(self, arrows, context: dict, conditioned_on) -> "Lock":
        """
        Extract the lock made of the given arrows and every entry they point at.

        Its `resolved_for` holds the values of the given conditions, and of the ones
        the entries pointed at are conditioned on.

        The entries have to be complete.
        """
        arrows = tuple(arrows)
        entry_ids = self.list_entry_ids_in_the_subtree(arrows)

        self.require_complete(entry_ids)

        names = set(conditioned_on)
        for arrow in arrows:
            names |= set(self.entries[arrow.id].resolved.conditioned_on)
        return Lock(
            resolved_for={name: context[name] for name in sorted(names)},
            dependencies=arrows,
            entries={entry_id: self.entries[entry_id] for entry_id in entry_ids},
        )

    def find_version(self, request, resolution):
        """
        Find the resolved version chosen for a requested version on a source,
        None if none is.
        """
        # A copied directory has no version to look for.
        if resolution.kind == source.SOURCE_TYPE_DIRECTORY:
            return None

        # What is known: what version was requested, and what the source is resolved to.
        requested_version = (request.version, request.version_regex)
        resolved_source = resolution.identity

        # Search if any entry holds a resolved version, for this resolved source and
        # the same requested version.

        for entry in self.entries.values():
            # Same resolved source
            if entry.resolved.identity != resolved_source:
                continue

            # Same requested version.
            if (
                entry.request.version,
                entry.request.version_regex,
            ) != requested_version:
                continue

            # Does the resolved version exist?
            # Since a copied directory has no version.
            if not entry.resolved.version:
                continue

            return entry.resolved.version

        return None

    def find_resolving_entry(self):
        """Find the dependency this lock is handed to, None for the root."""
        for entry in self.entries.values():
            if entry.state == RESOLVING:
                return entry
        return None

    def list_resolving_arrows(self) -> tuple:
        """List the arrows of the resolving entry, or of the root when it has none."""
        entry = self.find_resolving_entry()
        return self.dependencies if entry is None else entry.dependencies

    def initialize_resolving_arrows(self, arrows) -> None:
        """
        Initialize the arrows of the resolving entry, or of the root when it has none.

        They are initialized only once, and a cycle is refused.
        """
        if self.list_resolving_arrows():
            raise ValueError("The arrows being resolved are already set in this lock")

        arrows = tuple(arrows)
        chain = self.list_resolving_chain()
        sources = [entry.source for entry in chain]
        for arrow in arrows:
            entry = self.entries[arrow.id]
            if entry.source in sources:
                raise RuntimeError(
                    "The dependencies form a cycle: {}\n"
                    "Hint: the cycle is formed by the resolved chain of exports and "
                    "imports between projects.".format(
                        " -> ".join(
                            ["root project"]
                            + [
                                held.resolved.describe_source_location()
                                for held in chain
                            ]
                            + [entry.resolved.describe_source_location()]
                        )
                    )
                )

        if not chain:
            self.dependencies = arrows
        else:
            self.add(replace(chain[-1], dependencies=arrows))

    def list_resolving_chain(self) -> list:
        """
        List the entries from the root down to the one this lock is handed to.

        Every entry leading to it is being resolved too.
        """
        resolving = self.find_resolving_entry()
        if resolving is None:
            return []

        subtree_size_per_chain_entry = {}
        for entry in self.entries.values():
            subtree = self.list_entry_ids_in_the_subtree(entry.dependencies)
            if resolving.id in subtree:
                subtree_size_per_chain_entry[entry.id] = len(subtree)

        # The subtree of an entry holds the whole subtree of each entry it leads to, and
        # that entry too. So the largest one is the closest to the root.
        ordered = sorted(
            subtree_size_per_chain_entry,
            key=subtree_size_per_chain_entry.get,
            reverse=True,
        )
        return [self.entries[entry_id] for entry_id in ordered] + [resolving]

    def make_pending_lock(self, entry_id: str) -> "Lock":
        """Make the pending lock for the resolve of the given dependency."""
        entries = {
            held.id: replace(held, state=PENDING) if held.state else held
            for held in self.entries.values()
        }
        entries[entry_id] = replace(entries[entry_id], state=RESOLVING)
        return Lock(dependencies=self.dependencies, entries=entries)

    def require_complete(self, entry_ids=None) -> None:
        """
        Refuse any of the given entries not completely resolved.

        Every entry of the lock is checked when none is given.
        """
        for entry_id in self.entries if entry_ids is None else entry_ids:
            entry = self.entries[entry_id]
            if entry.state:
                raise ValueError(
                    "'{}' is still {}, but it has to be completely resolved".format(
                        entry.request.location, entry.state
                    )
                )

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
        the lock of its subtree.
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
        Fold a dependency's lock into this one, by merging the entries.
        """
        for entry in other.entries.values():
            self.merge_entry(entry)

    def merge_entry(self, entry: LockEntry) -> None:
        """
        Add an entry, or refuse it when it is a conflict.

        Two entries with one requested resolution key ask for a common source at a
        common version. But if they resolved to two different sources or versions, it
        is a conflict, refused.

        Two entries with one id are one entry. They must be equal if they are
        both complete. Otherwise, the complete one replaces the incomplete other.
        """
        for held in self.entries.values():
            if held.request.resolution_key != entry.request.resolution_key:
                continue
            if not held.resolved.has_same_source(entry.resolved):
                raise ValueError(
                    "'{}' resolved twice, to {} and to {}.\n"
                    "Hint: relative paths can look the same but point to different "
                    "locations, and therefore different sources. Write one of them "
                    "differently, e.g. as an absolute path.".format(
                        entry.request.location,
                        held.resolved.describe(),
                        entry.resolved.describe(),
                    )
                )

        held = self.entries.get(entry.id)

        # No entry found.
        if held is None:
            self.add(entry)
            return

        is_held_incomplete = held.state
        is_entry_incomplete = entry.state

        # The complete one replaces the incomplete other...
        # ... by keeping the one already there
        if is_entry_incomplete:
            return
        # ... or by replacing the one already there
        if is_held_incomplete:
            self.add(entry)
            return

        # Both are complete, therefore they must be equal.
        # Only `built` can differ, and the last one is taken.
        if replace(held, built="") != replace(entry, built=""):
            raise ValueError(
                "'{}' resolved twice, and differently.".format(entry.request.location)
            )
        self.add(entry)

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

    def require_complete(self) -> None:
        for lock in self.locks:
            lock.require_complete()

    @classmethod
    def read(cls, path: str, is_pending: bool = False) -> "Lockfile":
        """Read a lock file, whose entries are all complete unless it is pending."""
        with open(path, "r", encoding="utf-8") as filein:
            read = cls.from_dict(json.load(filein))
        if not is_pending:
            read.require_complete()
        return read

    def write(self, path: str, is_pending: bool = False) -> None:
        """
        Write whole or not at all.

        A sibling temporary replaced into place, so a crash mid-write leaves the
        previous lock rather than a truncated one.
        """
        if not is_pending:
            self.require_complete()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        temp_path = path + ".tmp"
        with open(temp_path, "w", encoding="utf-8") as fileout:
            json.dump(self.to_dict(), fileout, indent=2)
            fileout.write("\n")
        os.replace(temp_path, path)
