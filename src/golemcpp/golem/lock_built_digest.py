"""
What uniquely identifies the build in a lock entry, refers to a directory in the cache.

`built` is a digest of the record of what a build was asked, but resolved and
normalized. It is designed so that, two asks that differ, or resolve to something
different, produce different digests.

This digest carries everything for its purpose. Nothing is left out for being said
elsewhere. The information carried by cache key and the build profile is in it.

`not_in_built` is a field a record defines so that `built` skips certain fields
unneeded to its purpose.
"""

import json

from golemcpp.golem import safe_part

# The field a record declares to exempt certain fields from the `built` digest.
NOT_IN_BUILT = "not_in_built"

# Length of the digests in a lock (e.g. `id`, `built`). Specific to the lock format.
LOCK_DIGEST_LENGTH = 8


def drop_not_in_built(recorded):
    """
    Read a recorded structure without the fields unneeded for the digest.

    Every depth, since a declaration sits next to the fields it names.
    """
    if isinstance(recorded, dict):
        exempt = set(recorded.get(NOT_IN_BUILT, ())) | {NOT_IN_BUILT}
        return {
            name: drop_not_in_built(value)
            for name, value in recorded.items()
            if name not in exempt
        }

    if isinstance(recorded, list):
        return [drop_not_in_built(value) for value in recorded]

    return recorded


def declare(recorded: dict, not_in_built_names) -> dict:
    """
    Narrow the names to what effectively exists in the record.

    Indeed, an object may name a field that it doesn't always record.
    """
    exempt = [name for name in not_in_built_names if name in recorded]
    if exempt:
        recorded[NOT_IN_BUILT] = exempt

    return recorded


def digest_record(recorded: dict) -> str:
    """
    Digest a record, canonically and without what it declares out.
    """
    readable = drop_not_in_built(recorded)

    return safe_part.digest(
        json.dumps(readable, sort_keys=True, separators=(",", ":")), LOCK_DIGEST_LENGTH
    )
