import os
import re
from contextlib import contextmanager
from dataclasses import dataclass, field, replace

from golemcpp.golem.cache_resolution_policy import CacheResolutionPolicy
from golemcpp.golem import build_manifest
from golemcpp.golem import cache_configuration
from golemcpp.golem import cache_lock
from golemcpp.golem import resource_manifest
from golemcpp.golem import helpers
from golemcpp.golem import safe_part
from golemcpp.golem.fetched import Fetched
from golemcpp.golem.resource_manifest import ResourceManifest
from golemcpp.golem.source import Source

# Reported kind for a resource that has neither a manifest nor a known
# subdirectory to infer from (e.g. a legacy flat entry stored at the cache root
# before the per-kind subdirectory layout existed).
UNKNOWN_KIND = "unknown"

# Suffix of a directory still being written.
# A directory that still carries the suffix is unfinished.
STAGING_SUFFIX = ".tmp"


def is_staging_directory(name: str) -> bool:
    """Whether the directory is still under work."""
    return name.endswith(STAGING_SUFFIX)


@dataclass
class CachedBuild:
    """A build directory in the cache, identified by its own manifest."""

    path: str
    cache_root: str
    is_read_only: bool
    size_bytes: int = 0
    manifest: object = None  # build_manifest.BuildManifest | None

    @property
    def name(self) -> str:
        return os.path.basename(self.path)

    @property
    def is_identified(self) -> bool:
        if is_staging_directory(self.name):
            return False
        return self.manifest is not None

    @property
    def last_used_at(self) -> str:
        return self.manifest.last_used_at if self.manifest else ""


@dataclass
class CachedBuildProfile:
    """A configuration's directory in the cache, with the builds under it."""

    path: str
    cache_root: str
    is_read_only: bool
    size_bytes: int = 0
    builds: list = field(default_factory=list)
    manifest: object = None  # build_manifest.BuildProfileManifest | None

    @property
    def name(self) -> str:
        return os.path.basename(self.path)

    @property
    def is_identified(self) -> bool:
        if is_staging_directory(self.name):
            return False
        return self.manifest is not None

    @property
    def last_used_at(self) -> str:
        return self.manifest.last_used_at if self.manifest else ""

    @property
    def fields(self) -> dict:
        """The fields this directory was configured for, empty without a manifest."""
        return self.manifest.build_profile if self.manifest else {}


@dataclass
class CachedResource:
    path: str
    cache_root: str
    is_read_only: bool
    subdir: str
    cache_key: str
    size_bytes: int
    manifest: object = None  # resource_manifest.ResourceManifest | None
    # The Resource this cached form was made from, when there is one. It carries
    # the information that installing has to record in a manifest.
    resource: object = None  # resource.Resource | None

    def exists(self) -> bool:
        """
        Whether the resource root is present on disk. This is about the location
        in cache, not its content. See ResourceManager.is_installed.
        """
        return os.path.isdir(self.path)

    @property
    def source_path(self) -> str:
        """The fetched content under the root, which is what a consumer reads."""
        return cache_configuration.source_path(self.path)

    @property
    def staging_path(self) -> str:
        """Where a fresh resource is built before being swapped into place."""
        return self.path + ".tmp"

    @property
    def lock_path(self) -> str:
        """What a golem holds while it writes here (see cache_lock)."""
        return self.path + ".lock"

    @property
    def is_identified(self) -> bool:
        if is_staging_directory(os.path.basename(self.path)):
            # A staging directory is the leftover of an unfinished operation,
            # therefore, it cannot be trusted.
            return False
        return self.manifest is not None

    @property
    def is_installed(self) -> bool:
        """
        Does the root hold the fetched source?

        A resource is installed once the source directory is under its root,
        where exists() asks whether the root directory itself is there.
        """
        return os.path.isdir(self.source_path)

    @property
    def kind(self) -> str:
        if self.manifest is not None:
            return self.manifest.kind
        inferred = resource_manifest.ResourceKind.from_subdir(self.subdir)
        return inferred.value if inferred else UNKNOWN_KIND

    @property
    def source(self) -> dict:
        return self.manifest.source if self.manifest else {}

    @property
    def fetched(self) -> Fetched:
        """What the manifest says the fetch left in this root."""
        return Fetched.from_manifest(self.manifest)

    @property
    def created_at(self) -> str:
        return self.manifest.created_at if self.manifest else ""

    @property
    def last_used_at(self) -> str:
        return self.manifest.last_used_at if self.manifest else ""

    @property
    def manifest_version(self):
        return self.manifest.version if self.manifest else None


@dataclass
class CacheLocationSummary:
    location: str
    is_read_only: bool
    regex: object  # str | None
    exists: bool


class CacheManager:
    """
    The single way to reach the caches.
    """

    def __init__(self, cache_configuration):
        self.cache_configuration = cache_configuration

    @property
    def locations(self):
        return self.cache_configuration.locations

    @property
    def resolution_policy(self):
        return self.cache_configuration.resolution_policy

    @property
    def minimization_enabled(self):
        return self.cache_configuration.minimization_enabled

    @property
    def minimization_length(self):
        return self.cache_configuration.minimization_length

    # -- per-resource resolution & on-disk location -----------------------

    def resolve_cache_directory(self, resource):
        """
        Resolve the CacheDirectory corresponding to the resource and all the cache
        settings.
        """
        identifier = str(resource.locator)
        exists_in_cache = lambda cache_directory: self.make_cached_resource(
            cache_directory, resource
        ).exists()

        read_only_caches_with_regex = self._find_matching_caches(
            identifier, is_read_only=True, with_regex=True
        )
        cache_directory = self._select_cache(
            read_only_caches_with_regex, exists_in_cache
        )
        if cache_directory is not None:
            return cache_directory

        read_only_caches_without_regex = self._find_matching_caches(
            identifier, is_read_only=True, with_regex=False
        )
        cache_directory = self._select_cache(
            read_only_caches_without_regex, exists_in_cache
        )
        if cache_directory is not None:
            return cache_directory

        writable_caches_with_regex = self._find_matching_caches(
            identifier, is_read_only=False, with_regex=True
        )
        cache_directory = self._select_cache(
            writable_caches_with_regex, exists_in_cache
        )
        if cache_directory is not None:
            return cache_directory

        writable_caches_without_regex = self._find_matching_caches(
            identifier, is_read_only=False, with_regex=False
        )
        cache_directory = self._select_cache(
            writable_caches_without_regex, exists_in_cache
        )
        if cache_directory is not None:
            return cache_directory

        if writable_caches_with_regex:
            return writable_caches_with_regex[0]
        if writable_caches_without_regex:
            return writable_caches_without_regex[0]

        raise RuntimeError("Can't find any writable cache location")

    def _get_resource_location(self, cache_directory, resource) -> str:
        """
        When minimization is disabled the classic "<cache_root>/<subdir>/<cache_key>"
        layout is used.

        When minimization is enabled a pre-existing classic location keeps priority
        (so caches populated before minimization stay usable); otherwise the resource
        is stored flat at "<cache_root>/<hash>".
        """
        normal_path = os.path.join(
            cache_directory.location, resource.subdir, resource.cache_key
        )
        if not self.minimization_enabled:
            return normal_path
        if os.path.exists(normal_path):
            return normal_path
        return os.path.join(
            cache_directory.location,
            self.make_minimized_resource_name(resource, self.minimization_length),
        )

    def make_build_profile_directory(self, resource_root, build_profile) -> str:
        """
        Make the path of the build profile directory, which holds its builds.

        The directory is named after the build profile, or after a digest of its
        fields once path minization is enabled. But a readable directory that
        already exists keeps its name.
        """
        readable = os.path.join(resource_root, str(build_profile))

        if not self.minimization_enabled:
            return readable

        if os.path.isdir(readable):
            return readable

        return os.path.join(
            resource_root,
            safe_part.digest(build_profile.canonical(), self.minimization_length),
        )

    def resolve_cached_resource(
        self, resource, compute_size=False, read_manifest=False
    ):
        """
        The cached form of a resource, in whichever cache directory the
        resolution settles on.
        """
        cached_resource = self.make_cached_resource(
            self.resolve_cache_directory(resource),
            resource,
            compute_size=compute_size,
            read_manifest=read_manifest,
        )
        self.mark_used(cached_resource)
        return cached_resource

    def mark_used(self, cached_resource) -> None:
        """
        Resolving a resource is an attempt to use it, which is what keeps it from
        being pruned. A read-only location has no timestamp to record.
        """
        if not cached_resource.is_read_only:
            ResourceManifest.touch(cached_resource.path)

    def make_cached_resource(
        self, cache_directory, resource, compute_size=False, read_manifest=False
    ):
        # Makes a cached resource from a Resource
        path = self._get_resource_location(cache_directory, resource)

        return CachedResource(
            path=path,
            cache_root=cache_directory.location,
            is_read_only=cache_directory.is_read_only,
            subdir=resource.subdir,
            cache_key=resource.cache_key,
            size_bytes=helpers.get_tree_size(path) if compute_size else 0,
            manifest=ResourceManifest.read_from_root(path) if read_manifest else None,
            resource=resource,
        )

    def make_minimized_resource_name(self, resource, length):
        """
        Short flat directory name for a minimized resource.

        Hashing "<subdir>/<cache_key>" keeps names unique across resource kinds once
        the per-kind subdirectory is dropped.
        """
        return safe_part.digest(
            "{}/{}".format(resource.subdir, resource.cache_key), length
        )

    def _find_matching_caches(self, identifier, is_read_only, with_regex):
        found_caches = []

        for cache_directory in self.locations:
            if with_regex and not cache_directory.regex:
                continue
            if not with_regex and cache_directory.regex:
                continue
            if is_read_only and not cache_directory.is_read_only:
                continue
            if with_regex:
                pattern = re.compile(cache_directory.regex)
                if not pattern.match(identifier):
                    continue
            found_caches.append(cache_directory)

        return found_caches

    def _select_cache(self, candidates, exists_in_cache):
        if not candidates:
            return None

        if self.resolution_policy == CacheResolutionPolicy.STRICT:
            return candidates[0]

        if exists_in_cache is not None:
            for cache_directory in candidates:
                if exists_in_cache(cache_directory):
                    return cache_directory

        return None

    # -- per-resource manifests -------------------------------------------

    @staticmethod
    def read_manifest_source(cached_resource):
        """The Source recorded in a resource's manifest, or None if unidentified."""
        manifest = ResourceManifest.read_from_root(cached_resource.path)
        if manifest is None:
            return None
        return Source.from_manifest(manifest)

    @staticmethod
    def read_manifest_fetched(cached_resource) -> Fetched:
        """What a resource's manifest says the fetch left in its root."""
        return Fetched.from_manifest(
            ResourceManifest.read_from_root(cached_resource.path)
        )

    @staticmethod
    def write_manifest(cached_resource, fetched=None) -> None:
        resource = cached_resource.resource
        resource_manifest.write_manifest(
            resource_root=cached_resource.path,
            kind=resource.kind,
            cache_key=resource.cache_key,
            source=resource.source.to_dict(),
            fetched=(fetched or Fetched()).to_dict(),
        )

    def record_manifest(self, cached_resource, fetched=None) -> None:
        """
        Keep the manifest telling the truth about what the root holds.

        What the fetch left counts as much as the source: a resource following a
        branch keeps naming the same reference while landing on a different commit
        every time it moves.
        """
        if self.read_manifest_source(
            cached_resource
        ) != cached_resource.resource.source or self.read_manifest_fetched(
            cached_resource
        ) != (
            fetched or Fetched()
        ):
            self.write_manifest(cached_resource, fetched=fetched)

    # -- per-resource mutations -------------------------------------------

    def guard_install(self, cached_resource, populate, is_content_ready=None) -> str:
        """
        Build a resource into a sibling `.tmp` staging directory, drop its
        manifest, then atomically swap it into place.

        `populate(staging_root)` fills the staging directory with the resource's
        contents and hands back what it recorded, which the manifest keeps.

        `is_content_ready()` is called once the root is locked, because the golem
        that held the lock before may have installed this very source. In that case,
        no need to fetch again.

        Locked against another golem throughout: the staging directory is named
        after the root, so two of these are not two installs side by side but two
        writers in one directory.
        """
        self.check_identity(cached_resource)

        resource_root = cached_resource.path
        # The same resource, seen where it is being built rather than where it
        # will live, so its manifest is staged and swapped along with the rest.
        staging = replace(cached_resource, path=cached_resource.staging_path)

        with cache_lock.locked_once_free(cached_resource.lock_path):
            if is_content_ready is not None and is_content_ready():
                return resource_root

            helpers.remove_tree(staging.path)
            os.makedirs(staging.path, exist_ok=True)
            try:
                self.write_manifest(staging, fetched=populate(staging.path))
                helpers.remove_tree(resource_root)
                os.makedirs(os.path.dirname(resource_root), exist_ok=True)
                os.replace(staging.path, resource_root)
            finally:
                helpers.remove_tree(staging.path)

        return resource_root

    @contextmanager
    def lock_resource(self, cached_resource):
        """
        Lock a resource root for as long as a sub-invocation uses it.

        The wait has no deadline, because a heavy operations (e.g. compilation) may
        take longer than the timeout, and the kernel drops the lock of a golem that
        dies.

        Nothing writes to a read-only location, so there is nothing to lock.
        """
        if cached_resource.is_read_only:
            yield cached_resource.path
            return

        with cache_lock.locked_once_free(cached_resource.lock_path, timeout=None):
            yield cached_resource.path

    def guard_refresh(self, cached_resource, refresh) -> str:
        """
        Since a refresh cannot be staged, the manifest is updated here. Which is also
        why it is locked against another golem.
        """
        self.check_identity(cached_resource)

        with cache_lock.locked_once_free(cached_resource.lock_path):
            # First read the manifest, only then refresh the content that can change
            # the manifest.
            recorded = self.read_manifest_fetched(cached_resource)
            fetched = refresh(cached_resource.path)

            self.remove_builds_of_a_former_content(cached_resource, recorded, fetched)

            self.record_manifest(cached_resource, fetched=fetched)

        # TODO: Add a try catch like guard_install to recover or trigger a fallback
        # mechanism when it fails. Ideas are: removing the source, or running a hook
        # function to let the derived manager define how to recover.

        return cached_resource.path

    def remove_builds_of_a_former_content(
        self, cached_resource, recorded, fetched
    ) -> None:
        """
        Remove every build if the source changed.

        Builds are tied to a specific source. If this source changes, because of a
        directory copy drifting with its edited origin, then the previous builds
        aren't consistent with the source anymore. They must be removed.
        """
        if not recorded.content or not fetched.content:
            # No content digest (recorded or fetched) means the source changes aren't
            # tracked, because a revision keeps the content pinned. A content digest
            # involves a directory copy where no revision is possible.
            return

        if recorded.content == fetched.content:
            # No content change found
            return

        build_profiles = self.scan_build_profiles(cached_resource, compute_size=False)
        if not build_profiles:
            # No previous build profile found
            return

        print(
            "Content of {} changed, removing {} build profile(s)".format(
                cached_resource.cache_key, len(build_profiles)
            )
        )

        self.remove_levels(build_profiles)

    @staticmethod
    def check_identity(cached_resource) -> None:
        if cached_resource.resource is None:
            raise ValueError(
                "cannot install {}: this cached resource was not made from a "
                "resource, so it has no identity to write a manifest from".format(
                    cached_resource.path
                )
            )

    # -- cache inventory --------------------------------------------------

    def list_cache_locations(self):
        summaries = []
        for cache_directory in self.locations:
            summaries.append(
                CacheLocationSummary(
                    location=cache_directory.location,
                    is_read_only=cache_directory.is_read_only,
                    regex=cache_directory.regex,
                    exists=os.path.isdir(cache_directory.location),
                )
            )
        return summaries

    def _make_scanned_resource(
        self, cache_directory, subdir, entry, entry_path, compute_size
    ):
        # Makes a cached resource from a manifest living in the given path.
        # No manifest means the resource is unidentified.
        manifest = ResourceManifest.read_from_root(entry_path)
        size = helpers.get_tree_size(entry_path) if compute_size else 0

        return CachedResource(
            path=entry_path,
            cache_root=cache_directory.location,
            is_read_only=cache_directory.is_read_only,
            subdir=subdir,
            cache_key=(
                manifest.cache_key if manifest and manifest.cache_key else entry
            ),
            size_bytes=size,
            manifest=manifest,
        )

    def scan(self, compute_size=True):
        """
        Walk every configured cache location and return one CachedResource per
        resource root. Two sources are scanned:

        - The known resource-kind subdirectories: entries without a valid
          manifest come back with manifest=None (unidentified).
        - Any directory sitting directly at the cache root: this covers both
          minimized flat resources (short hashed names, identified by their
          manifest) and legacy flat resources predating the subdirectory layout
          (no manifest, reported as unknown kind).
        """
        resources = []
        for cache_directory in self.locations:
            for subdir in cache_configuration.RESOURCE_SUBDIRS:
                subdir_path = os.path.join(cache_directory.location, subdir)
                if not os.path.isdir(subdir_path):
                    continue

                for entry in sorted(os.listdir(subdir_path)):
                    entry_path = os.path.join(subdir_path, entry)
                    if not os.path.isdir(entry_path):
                        continue

                    resources.append(
                        self._make_scanned_resource(
                            cache_directory, subdir, entry, entry_path, compute_size
                        )
                    )

            if not os.path.isdir(cache_directory.location):
                continue

            for entry in sorted(os.listdir(cache_directory.location)):
                if entry in cache_configuration.RESOURCE_SUBDIRS:
                    continue

                entry_path = os.path.join(cache_directory.location, entry)
                if not os.path.isdir(entry_path):
                    continue

                resources.append(
                    self._make_scanned_resource(
                        cache_directory, "", entry, entry_path, compute_size
                    )
                )

        return resources

    def scan_build_profiles(self, cached_resource, compute_size=True):
        """Walk every build profile and its builds under the cached resource."""
        build_profiles = []
        if not os.path.isdir(cached_resource.path):
            return build_profiles

        for name in sorted(os.listdir(cached_resource.path)):
            if name == cache_configuration.SOURCE_DIRNAME:
                continue

            build_profile_path = os.path.join(cached_resource.path, name)
            if not os.path.isdir(build_profile_path):
                continue

            build_profiles.append(
                CachedBuildProfile(
                    path=build_profile_path,
                    cache_root=cached_resource.cache_root,
                    is_read_only=cached_resource.is_read_only,
                    size_bytes=(
                        helpers.get_tree_size(build_profile_path) if compute_size else 0
                    ),
                    manifest=build_manifest.BuildProfileManifest.read_from_root(
                        build_profile_path
                    ),
                    builds=self.scan_builds(
                        cached_resource, build_profile_path, compute_size=compute_size
                    ),
                )
            )

        return build_profiles

    def scan_builds(self, cached_resource, build_profile_path, compute_size=True):
        """Walk the build directories under one build profile."""
        builds = []

        for name in sorted(os.listdir(build_profile_path)):
            build_path = os.path.join(build_profile_path, name)
            if not os.path.isdir(build_path):
                continue

            builds.append(
                CachedBuild(
                    path=build_path,
                    cache_root=cached_resource.cache_root,
                    is_read_only=cached_resource.is_read_only,
                    size_bytes=(
                        helpers.get_tree_size(build_path) if compute_size else 0
                    ),
                    manifest=build_manifest.BuildManifest.read_from_root(build_path),
                )
            )

        return builds

    @staticmethod
    def remove_levels(levels):
        """Delete the given build profile or build directories (see remove_cached)."""
        return CacheManager.remove_cached(levels)

    @staticmethod
    def select(resources, pattern, use_regex=False):
        if not pattern:
            return list(resources)

        if use_regex:
            compiled = re.compile(pattern)
            return [
                resource
                for resource in resources
                if compiled.search(resource.cache_key) or compiled.search(resource.path)
            ]

        return [
            resource
            for resource in resources
            if pattern in resource.cache_key or pattern in resource.path
        ]

    @staticmethod
    def filter_kind(resources, kind):
        if not kind:
            return list(resources)
        return [resource for resource in resources if resource.kind == kind]

    @staticmethod
    def unidentified(resources):
        return [resource for resource in resources if not resource.is_identified]

    @staticmethod
    def remove_resources(resources):
        """
        Delete the given resource roots. Resources living in a read-only cache
        are never touched and are returned separately so the caller can report
        them. A resource that is no longer on disk is not reported as removed.
        """
        return CacheManager.remove_cached(resources)

    @staticmethod
    def remove_cached(items):
        """
        Delete the given cache directories, whichever level they are.

        A read-only location is never touched. And a directory that is already gone is
        not reported as removed.
        """
        removed = []
        skipped_read_only = []
        for item in items:
            if item.is_read_only:
                skipped_read_only.append(item)
                continue
            if not os.path.isdir(item.path):
                continue
            helpers.remove_tree(item.path)
            removed.append(item)
        return removed, skipped_read_only


def get_cache_manager(cache_configuration) -> CacheManager:
    """The single factory for a CacheManager over a resolved configuration."""
    return CacheManager(cache_configuration)
