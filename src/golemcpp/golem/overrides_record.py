"""
What the overrides in effect changed about the dependencies below a project.

Written beside the dependency's lock. This is purely informative for troubleshooting
purposes. An override is a patch, and this file records what changed to explain what
can be observed in the lock.
"""

import json
import os
from dataclasses import dataclass
from dataclasses import field

from golemcpp.golem.dependency_resolution import DependencyResolution

# Record format this Golem reads.
OVERRIDES_RECORD_VERSION = 1

# The name the record carries, under `golem/asked/`.
OVERRIDES_RECORD_FILENAME = "overrides.json"


@dataclass(frozen=True)
class OverrideEffect:
    """
    What the overrides changed about one dependency.

    `id` names the lock entry, `identity` names the source.
    """

    id: str = ""
    identity: str = ""
    # Per member, "from" (asked by declaration) -> "to" (asked by override)
    changed: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"id": self.id, "identity": self.identity, "changed": self.changed}

    @classmethod
    def from_dict(cls, data: dict) -> "OverrideEffect":
        return cls(
            id=data.get("id", ""),
            identity=data.get("identity", ""),
            changed=dict(data.get("changed", {})),
        )


@dataclass
class OverridesRecord:
    """
    Every dependency the overrides changed, by the id of its lock entry.

    Given that overrides are matched against dependency declarations by source,
    we can conclude the following:
    - N declarations with 1 source are patched by 1 override
    - 1 override makes N declarations become 1 to N requests in the lock

    And since an override effect is indexed by the request id, it means:
    - 1 override implies 1 to N effects
    """

    effects: dict = field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.effects)

    def add(self, effect: OverrideEffect) -> None:
        self.effects[effect.id] = effect

    def merge(self, other: "OverridesRecord") -> None:
        """Fold a dependency's record into this one."""
        for effect in other.effects.values():
            self.effects.setdefault(effect.id, effect)

    def narrow(self, ids) -> "OverridesRecord":
        """Read this record for the given entries alone, the others left out."""
        return OverridesRecord(
            effects={
                entry_id: self.effects[entry_id]
                for entry_id in ids
                if entry_id in self.effects
            }
        )

    def write(self, path: str) -> None:
        """
        Write the record, replacing what may exist.

        A record of nothing is written as no file.
        """
        if not self.effects:
            if os.path.isfile(path):
                os.remove(path)
            return

        content = {
            "version": OVERRIDES_RECORD_VERSION,
            "overridden": [
                effect.to_dict()
                for effect in sorted(self.effects.values(), key=lambda held: held.id)
            ],
        }

        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fileout:
            json.dump(content, fileout, sort_keys=True, indent=4)
            fileout.write("\n")

    @classmethod
    def read(cls, path: str) -> "OverridesRecord":
        """
        Read the record at path, empty when nothing found.

        An unreadable record reads as an empty one.
        """
        if not os.path.isfile(path):
            return cls()

        try:
            with open(path, "r", encoding="utf-8") as filein:
                data = json.load(filein)
        except (ValueError, OSError):
            return cls()

        if not isinstance(data, dict):
            return cls()

        if data.get("version") != OVERRIDES_RECORD_VERSION:
            return cls()

        record = cls()
        for recorded in data.get("overridden", ()):
            record.add(OverrideEffect.from_dict(recorded))

        return record


def make_changed(effect: dict) -> dict:
    """
    Render what an override changed, member by member, for a reader.
    """
    return {
        member: {"from": render_value(held), "to": render_value(written)}
        for member, (held, written) in effect.items()
    }


def render_value(value):
    """
    Render one value of a declaration.
    """
    if isinstance(value, DependencyResolution):
        return value.describe()

    if isinstance(value, (list, tuple)):
        if not value:
            return ""
        if len(value) == 1:
            return render_value(value[0])
        return [render_value(held) for held in value]

    if value is None:
        return ""

    return value
