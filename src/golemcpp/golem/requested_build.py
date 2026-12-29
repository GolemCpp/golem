"""
What a project asks of a dependency.

The source and the version in one field, `location`, composed the way a configured
location is:

- `[<kind>+]<locator>[#<version>]`
- `<identity>[#<version>]`

The kind is always written for a locator, normalized.

A `RequestedBuild` is the request half of a lock entry. And it is uniquely identified
by a digest of what it holds.

Therefore, two asks of one source that differ in any field are two entries and two
builds, never one merged. Because configurations, overrides and options are requests
too.
"""

import json
from dataclasses import dataclass
from dataclasses import field

from golemcpp.golem import lock_built_digest
from golemcpp.golem import safe_part
from golemcpp.golem import source
from golemcpp.golem import source_location

# Excluded fields from the 'built' digest, which is meant to uniquely identify a build:
# - 'location' is user-defined, it can vary, BuildResolution holds the resolved
#   location.
# - 'version_regex' is just a helper, BuildResolution holds the resolved version.
NOT_IN_BUILT = ("location", "version_regex")


@dataclass(frozen=True)
class RequestedBuild:
    location: str
    version_regex: str = ""
    link: str = ""
    runtime_link: str = ""
    runtime_variant: str = ""
    variant: str = ""
    configuration: dict = field(default_factory=dict)
    options: dict = field(default_factory=dict)

    def __post_init__(self):
        if not self.location:
            raise ValueError("A requested build names a location")

    def to_dict(self) -> dict:
        """Record every field that is set, and none that is empty."""
        recorded = {"location": self.location}
        for name in (
            "version_regex",
            "link",
            "runtime_link",
            "runtime_variant",
            "variant",
        ):
            if getattr(self, name):
                recorded[name] = getattr(self, name)
        if self.configuration:
            recorded["configuration"] = self.configuration
        if self.options:
            recorded["options"] = self.options
        return lock_built_digest.declare(recorded, NOT_IN_BUILT)

    @classmethod
    def from_dict(cls, data: dict) -> "RequestedBuild":
        return cls(
            location=data.get("location", ""),
            version_regex=data.get("version_regex", ""),
            link=data.get("link", ""),
            runtime_link=data.get("runtime_link", ""),
            runtime_variant=data.get("runtime_variant", ""),
            variant=data.get("variant", ""),
            configuration=dict(data.get("configuration", {})),
            options=dict(data.get("options", {})),
        )

    def canonical(self) -> str:
        """
        Render the canonical shape of a request to build the id.

        The `NOT_IN_BUILT` member is not part of this shape, because it is not part of
        the request. It's just a technical field that names the noisy fields to help
        uniquely identify the build.
        """
        recorded = self.to_dict()
        recorded.pop(lock_built_digest.NOT_IN_BUILT, None)
        return json.dumps(recorded, sort_keys=True, separators=(",", ":"))

    @property
    def id(self) -> str:
        """
        Get the digest identifying this request.

        Derived from the request, it identifies dependencies in a lock by what's asked.
        """
        return safe_part.digest(self.canonical(), lock_built_digest.LOCK_DIGEST_LENGTH)

    @property
    def version(self) -> str:
        """The version, found in `location`."""
        _, version = source_location.split_version(self.location)
        return version

    @property
    def resolution_key(self) -> tuple:
        """
        Get what a resolution is looked up by: asked source, asked version.

        Two asks differing only in how they are to be built share it.
        """
        return (self.location, self.version_regex)


def compose_location(kind, locator, version="") -> str:
    """Compose a source and a version in one field, the kind always written."""
    if kind not in source.SOURCE_KINDS:
        raise ValueError(
            "unknown source kind '{}': expected {}".format(
                kind, ", ".join(source.SOURCE_KINDS)
            )
        )
    composed = kind + source_location.KIND_SEPARATOR + locator
    if version:
        composed += source_location.VERSION_SEPARATOR + version
    return composed


def compose_identity(identity, version="") -> str:
    """Compose an identity and a version in one field."""
    composed = str(identity)
    if version:
        composed += source_location.VERSION_SEPARATOR + version
    return composed
