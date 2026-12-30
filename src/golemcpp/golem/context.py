import argparse
import os
import io
import re
import sys
import glob
import json
import fnmatch
import shutil
import platform
import subprocess
import stat
import string
import copy
import enum
from dataclasses import dataclass
from dataclasses import replace

from datetime import datetime
from collections import OrderedDict
from pathlib import Path

from waflib import Build, Logs, Task
from waflib.ConfigSet import ConfigSet
from waflib.Tools import msvc

from golemcpp.golem.module import Module
from golemcpp.golem.cache_configuration import get_cache_configuration
from golemcpp.golem import export_selection
from golemcpp.golem import export_selection_record
from golemcpp.golem import build_manifest
from golemcpp.golem import cache_configuration
from golemcpp.golem import resolution_store
from golemcpp.golem import resource_manifest
from golemcpp.golem.configuration import Configuration
from golemcpp.golem.cache_manager import get_cache_manager
from golemcpp.golem.tool_manager import get_tool_manager
from golemcpp.golem.dependency_manager import get_dependency_manager
from golemcpp.golem.overlay_manager import get_overlay_manager
from golemcpp.golem.cookbook_manager import get_cookbook_manager
from golemcpp.golem import overrides
from golemcpp.golem import overrides_record
from golemcpp.golem import directory_origin_record
from golemcpp.golem.directory_origin_record import DirectoryOriginRecord
from golemcpp.golem import helpers
from golemcpp.golem import network
from golemcpp.golem import settings
from golemcpp.golem import project_file
from golemcpp.golem.project import Project
from golemcpp.golem.build_arguments import BuildArguments
from golemcpp.golem.dependency import Dependency
from golemcpp.golem import dependency_reference
from golemcpp.golem import build_profile
from golemcpp.golem import target_platform
from golemcpp.golem import target_resolver
from golemcpp.golem import resolved_toolchain
from golemcpp.golem import advertisement_store
from golemcpp.golem import lockfile
from golemcpp.golem.dependency_arrow import DependencyArrow
from golemcpp.golem.lockfile import Lock
from golemcpp.golem.lockfile import LockEntry
from golemcpp.golem.lockfile import Lockfile
from golemcpp.golem.requested_build import RequestedBuild
from golemcpp.golem.build_resolution import BuildResolution
from golemcpp.golem import condition
from golemcpp.golem.target_platform import TargetPlatform
from golemcpp.golem import locator
from golemcpp.golem import directory_fetcher
from golemcpp.golem import source
from golemcpp.golem.source import Source
from golemcpp.golem.recipe_resolver import RecipeResolver
from golemcpp.golem.source_id import SourceId
from golemcpp.golem.template import Template
from golemcpp.golem.definition import ExportedConfiguration
from golemcpp.golem.export_manifest import ExportManifest
from golemcpp.golem.version import Semver
from golemcpp.golem.version import Version
from golemcpp.golem import qt_discovery
from golemcpp.golem import cppfront_tool
from golemcpp.golem.definition import Definition
from golemcpp.golem.artifact import Artifact
from golemcpp.golem.package_msi import package_msi
from golemcpp.golem.package_dmg import package_dmg

# What a build exports, and where the export writes it before it is complete.
EXPORTS_DIRNAME = "exports"
PENDING_EXPORTS_DIRNAME = "exports.pending"


@dataclass(frozen=True)
class BuildReadiness:
    """
    Combines the build state of a dependency in cache, with what the current command
    wants, to guard and decide what should be done and if it can be done.
    """

    # Content of the export manifest (see ExportManifest).
    manifest: object = None
    # What's missing from the export manifest that the current request needs.
    missing_from_manifest: object = None
    # Any missing file (e.g. ExportManifest, ExportedConfiguration)
    missing: str = None
    # Any artifact the exported configuration promises and that couldn't be found.
    missing_artifacts: list = None
    # Whether a build command is running and if missing artifacts require a build.
    needs_building: bool = False


class Phase(enum.Enum):
    """
    Golem's invocation cycle: configure, then resolve, then build.
    """

    # The project isn't configured yet.
    CONFIGURE = "configure"
    # The project is resolving.
    RESOLVE = "resolve"
    # The project is building: build, export, dependencies, package.
    BUILD = "build"


class Context:
    def __init__(self, context):
        self.context = context
        self.project = None
        self.settings = None

        self.load_project()

        # The lock of this project under this context, complete.
        self.lock = None

        # While resolving, everything known of the whole tree so far. It starts from the
        # pending lock handed down, and grows with what is resolved here. The lock of
        # this project is extracted from it at the end. (see `lockfile`)
        self.working_lock = None

        self.compiler_commands = []

        # Records build invocations, meant to run once, and only if something is
        # missing. By entry id, each holding the selections its build covered.
        self.deps_built = {}

        # What the consumers of this build selected out of it, read from the file a
        # parent named on the command line. None until something reads it.
        self.selections = None

        self.version = Version(
            working_dir=self.get_project_dir(), build_number=self.get_build_number()
        )

        self.deps_resolve = False
        self.deps_build = False
        self.built_tasks = []
        self.build_on = False

        # The definition configuration corresponding to what a script is building.
        # Recorded here to let the script query through the context what is asked for.
        self.script_building_config = None

        self.resolved_overrides = ""

        # The changes applied by the overrides on this project's own dependencies, as
        # reported by apply_overrides.
        self.overrides_changes = []

        # The file that records the changes applied by the overrides.
        self.overrides_record = None

        self.cache_configuration = None
        self.repository = None

        # The cookbooks a lookup searches, made available by load_recipe. Held
        # rather than assembled again so that a dependency written as an identity is
        # resolved out of the same stack.
        self.cached_cookbooks = []

        self.context_tasks = []

    def get_build_number(self, default=None):
        if not self.project or not self.project.enable_build_number:
            if default is not None:
                return default
            return None
        build_number_key = helpers.get_environ("BUILD_NUMBER")
        if build_number_key:
            return int(build_number_key)
        return 0

    def get_settings(self):
        """
        The Settings of this build. No build directory is bound: the live
        options are exactly what `golem configure` would persist.
        """
        if self.settings is None:
            self.settings = settings.get_settings(
                options=self.context.options, project_dir=self.get_project_dir()
            )
        return self.settings

    def load_project(self, directory=None):
        if directory is None:
            directory = self.get_project_dir()

        def get_project_file_path(filname):
            return os.path.join(directory, filname)

        # Tried in the order project.PROJECT_FILE_NAMES lists them, which is
        # the order everything asking whether a directory holds a project reads.
        self.project_path = get_project_file_path(project_file.PROJECT_FILE_NAMES[0])

        if os.path.exists(self.project_path):
            self.module = Module(directory)
            self.project = self.module.project()

        if self.project is not None:
            return

        self.project_path = get_project_file_path(project_file.PROJECT_FILE_NAMES[1])

        if os.path.exists(self.project_path):
            json_object = None
            with io.open(self.project_path, "r") as file:
                json_object = json.load(file)
            # A project file describes how to build the project directory, and
            # a recipe's is read out of a cookbook rather than out of the
            # project. Anchoring on the file's own directory would resolve a
            # relative source against the cookbook.
            self.project = Project.unserialize_from_json(
                json_object=json_object, project_dir=self.get_project_dir()
            )
            self.module = None

    @staticmethod
    def make_dependency_unique_identifier(dependency):
        return "{}_{}_{}_{}_{}".format(
            dependency.resolved.locator,
            dependency.resolved.version.revision,
            dependency.link,
            dependency.runtime_link,
            dependency.runtime_variant,
        )

    def load_lock(self):
        """
        Load resolved dependencies in the lock for this context.
        """

        # Lock already loaded

        if self.lock is not None:
            return

        # No lock file is only acceptable if there is no dependency in scope

        if not os.path.isfile(self.get_lock_path()):
            if self.list_dependencies_in_scope():
                raise RuntimeError(
                    "No lock at {}: run golem resolve first".format(
                        self.get_lock_path()
                    )
                )
            return

        print("Found " + self.get_lock_path())

        # Find the source of the identities first, because an override is matched by the
        # source of a dependency

        self.resolve_identity_sources()
        self.apply_overrides()

        # Read the lock

        held = self.read_lock_for_this_context()
        if held is None:
            raise RuntimeError(
                "The lock was not resolved for this configuration: run golem "
                "resolve first"
            )
        self.lock = held

        # Update the project dependencies

        for dependency in self.list_dependencies_in_scope():
            # Match exacly by the whole request. In case a request drifts (link change),
            # it prevents matching an unrelated resolution.
            entry = self.lock.entries.get(self.make_requested_build_for(dependency).id)
            resolved = entry.resolved if entry else None
            self.reuse_locked_resolution(dependency, resolved, report=Logs.info)

    def resolve_identity_sources(self):
        """
        Resolve the source of each dependency written as an identity.

        Cookbooks are where the information is. So they are made available here. A
        resolve fetches them, which can access the network. Any other command reads them
        out of the cache.
        """
        declared = [
            dep
            for dep in self.list_dependencies_in_scope()
            if dep.is_declared_by_identity()
        ]
        if not declared:
            return

        self.make_cookbooks_available()
        resolver = RecipeResolver(self.cached_cookbooks)

        for dependency in declared:
            identity = dependency.declared_identity()

            # Quietly, since the line below names the source, and the
            # sub-invocation configuring the dependency names the recipe.
            dependency.resolve_source_from_recipe(
                identity, resolver.resolve(identity, report=False)
            )

    def start_resolve(self):
        """
        Start the resolve of this project, from what is already known of the tree.

        It goes as follows:
        - drop the previous lock
        - settle every dependency in scope on a version
        - mark them `pending` in the working lock, except when already complete

        A version is settled by:
        - reusing the version already chosen in the tree
        - reusing the version of the previous lock, if
          `--only-update-dependencies-regex` doesn't match it.
        - querying Git

        What remains to be done after this function:
        - resolving the subtrees of the `pending` dependencies (see `resolve_subtrees`)
        - making and writing the complete lock (see `save_lock`)
        """
        Logs.info("Resolving versions of required dependencies")

        # Find the source of the identities first, because an override is matched by the
        # source of a dependency

        self.resolve_identity_sources()
        self.apply_overrides()

        # Load what is already known:
        # - a pending lock handed by the parent, if resolving a dependency
        # - a kept lock made from a previous lock, if not everything must be updated

        self.working_lock = self.load_pending_lock()
        kept_lock = self.load_kept_lock()

        # Clean up any previous lock

        self.forget_lock()

        # Update the project dependencies

        self.overrides_record = overrides_record.OverridesRecord()
        in_scope = self.list_dependencies_in_scope()

        for dependency in in_scope:

            # Update the resolved version on the dependency

            self.reuse_or_resolve_version(dependency, kept_lock)

            # Update and mark PENDING the corresponding entry in the working lock

            self.working_lock.merge_entry(
                replace(self.make_lock_entry(dependency), state=lockfile.PENDING)
            )

        # Two declarations of one source (dependency) asking different targets
        # are one lock entry and two arrows. Because a build directory is meant to
        # accumulates the asked targets. There is no build directory per target.
        self.working_lock.initialize_resolving_arrows(
            self.make_dependency_arrow(dependency) for dependency in in_scope
        )

    def apply_overrides(self):
        """
        Apply the overrides on what each dependency in scope asks, e.g. its version.

        An override is matched by the source of a dependency, therefore the source has
        to be resolved already. And an override changes the request, therefore it has to
        be applied before looking the request up in a lock.
        """
        overrides_configuration = self.load_overrides_configuration()
        if overrides_configuration:
            self.overrides_changes = overrides.apply_overrides(
                overrides_configuration, self.list_dependencies_in_scope()
            )

    def make_resolution_store(self):
        """Make the store of what this build was resolved against."""
        return resolution_store.ResolutionStore(self.make_golem_path(""))

    def get_lock_path(self):
        """
        Get the lock this project reads and writes.

        The lock sits in the project directory, unless this project is itself a
        dependency, in which case it is held in the build directory.
        """
        if self.is_root_project():
            return os.path.join(self.get_project_dir(), lockfile.LOCK_FILENAME)
        return self.make_resolution_store().lock_path

    def get_overrides_record_path(self):
        """
        Get the path of the overrides record.
        """
        return self.make_resolution_store().overrides_record_path

    def get_overrides_record(self):
        """
        Get what the overrides changed in the subtree of this project.
        """
        if self.overrides_record is None:
            self.overrides_record = overrides_record.OverridesRecord.read(
                self.get_overrides_record_path()
            )
        return self.overrides_record

    def read_lock_file(self):
        """
        Read the lock file whole.

        Return an empty lock when none is found or when it couldn't be read.
        """
        path = self.get_lock_path()
        if not os.path.isfile(path):
            return Lockfile()
        try:
            return Lockfile.read(path)
        except ValueError as error:
            Logs.warn("Replacing {}: {}".format(path, error))
            return Lockfile()

    def read_lock_for_this_context(self):
        """
        Read the one lock this project holds that matches the current context.

        Return None when no lock could be found.
        """
        if not os.path.isfile(self.get_lock_path()):
            return None
        return Lockfile.read(self.get_lock_path()).lock_for(self.make_lock_context())

    def get_resolve_directory(self):
        """
        Get the directory where the resolve step does its work.

        The root project of a resolve walk holds it in its build directory, and the
        dependencies use the same.
        """
        return advertisement_store.directory_in_use() or self.make_golem_path(
            advertisement_store.DIRECTORY_NAME
        )

    def make_lock_context(self):
        """
        Make the context that identifies the conditions a lock currently works under.

        It aggregates the values every `when(...)` is evaluated against, as a lock's
        `resolved_for` records them.
        """
        return condition.make_context_values(self)

    def list_definitions_in_scope(self):
        """
        List the definitions and the exports of this project that are in scope.

        Everything a root project declares is in scope, while only what a dependency
        exports is in scope. As an example, this filters out any declared program in a
        dependency.

        Note that no selection of imports or targets narrows the scope further, for
        the root project or for a dependency. Because a build directory is shared by
        every selection of what is exported, and the lock is aligned on this behavior.
        So, we do need to keep all of what is exported, even if the consumer project
        may only use a narrower set.
        """
        if self.is_root_project():
            return self.project.definitions + self.project.exports

        # TODO: Only a library can be exported. If a program becomes exportable, decide
        # here what needs to change to include it in the scope.
        exported = [export.name for export in self.project.exports]
        return [
            definition
            for definition in self.project.definitions
            if definition.name in exported
        ] + self.project.exports

    def list_dependencies_in_scope(self):
        """
        List the declared dependencies that are in scope.

        All of them for the root project, because its lock describes all of what the
        project declares. But for a dependency, only the dependencies used by the
        definitions in scope. (see `list_definitions_in_scope`)
        """
        declared = self.list_declared_dependencies()
        if self.is_root_project():
            return declared

        used = [
            self.find_dependency(reference)
            for reference in self.gather_dependency_references(
                self.list_definitions_in_scope()
            )
        ]
        return [dep for dep in declared if any(dep is held for held in used)]

    def list_condition_fields_in_scope(self):
        """
        List the context fields that the conditions in scope depend on, matched or not
        by the current context.

        E.g. `variant` for a `when(variant="debug")`.
        """
        named = set()

        def visit(conditions):
            for condition_held in conditions:
                for name in condition.CONTEXT_FIELDS:
                    if getattr(condition_held, name):
                        named.add(name)
                visit(condition_held.when_configs)

        for held in (
            self.list_definitions_in_scope() + self.list_dependencies_in_scope()
        ):
            visit(held.when_configs)
        # A configuration file is merged into every definition under its own condition.
        visit(self.project.read_configurations(self))
        return sorted(named)

    def make_requested_build_for(self, dep):
        """
        Make the build request of a dependency, from what its declaration requires
        combined with what this project asks.

        This constitutes the request found in lock entries.

        Overrides are already applied. What changed is recorded in the override record
        next to the lockfile.
        """
        return RequestedBuild(
            location=dep.requested_location(),
            version_regex=dep.version_regex,
            link=self.link(dep),
            runtime_link=self.runtime_link(dep),
            runtime_variant=self.runtime_variant(dep),
            variant=self.variant(dep),
        )

    def make_dependency_effective(self, dependency):
        """
        Make a dependency with the effective values of what's asked for its build.

        This takes into account both what the declaration requires and what the project
        asks.

        It writes one value per `condition.REQUESTED_BUILD_PROFILE_FIELDS`, so the
        two evolve together.
        """
        effective = copy.deepcopy(dependency)
        for name, value in condition.make_requested_build_profile_values(
            self, dependency
        ).items():
            setattr(effective, name, [value])
        return effective

    def list_declared_dependencies(self):
        """
        List the dependencies this project declares.
        """
        return [dep for dep in self.project.deps if not dep.dynamically_added]

    def make_cookbooks_available(self):
        """
        Make the cookbooks available for a lookup.

        Only fetched by a resolve, otherwise, read out of the cache.

        The built-in default cookbook is part of the setting definition, so an unset
        setting still yields a cookbook to search.
        """
        if self.cached_cookbooks:
            return
        manager = get_cookbook_manager(self.cache_configuration)
        fetch = self.deps_resolve and not self.context.options.no_cookbooks_fetch
        cookbooks = [
            manager.get_cookbook(source)
            for source in self.get_settings().get("GOLEM_COOKBOOKS_LOCATIONS")
        ]
        self.cached_cookbooks = manager.make_available_all(cookbooks, fetch=fetch)

    def reuse_locked_resolution(self, dependency, resolution, report=Logs.debug):
        """
        Reuse the resolution that a lock holds for the dependency, and report.

        The resolution holds the version and the recipe.
        """
        if resolution is None:
            Logs.info("{}: not in the lock".format(dependency.get_display_name()))
            return

        dependency.resolved = dependency.resolved.adopt(resolution)
        dependency.report_resolution(report)

    def reuse_or_resolve_version(self, dependency, kept_lock):
        """
        Settle the dependency on a version.

        A version already chosen in the tree, or kept from the previous lock, is
        reused. Otherwise it is resolved, which asks Git and can access the network.
        """
        request = self.make_requested_build_for(dependency)

        # The working lock may know, if the version was already chosen elsewhere in the
        # tree, during this resolve.

        working_lock_version = self.working_lock.find_version(
            request, dependency.resolved
        )

        # Or the kept lock may know, if a previous resolve left a complete lock, and this
        # one only updates some of its versions.

        kept_lock_version = kept_lock.find_version(request, dependency.resolved)

        # Pick the working lock version, otherwise the kept lock version.

        version = working_lock_version or kept_lock_version

        if version:
            dependency.resolved = dependency.resolved.settle_version(version)
        else:
            # No previously settled version, no kept version, querying Git is needed.
            Logs.debug(
                "Querying Git for {} at {}".format(
                    dependency.version, dependency.resolved.locator
                )
            )
            dependency.resolve()

        dependency.report_resolution(Logs.debug)

    def load_pending_lock(self) -> Lock:
        """
        Load the pending lock handed down, or start one if none is handed down.

        Only the root project isn't handed down a pending lock.
        """
        path = self.context.options.pending_lock
        if not path:
            return Lock()
        return Lockfile.read(path, is_pending=True).locks[0]

    def load_kept_lock(self) -> Lock:
        """
        Load the previous lock, if any, and return a narrowed one that only keeps
        the entries whose version must not be updated.

        Useful to update only some versions of the project when running a resolve again,
        with the help of `--only-update-dependencies-regex` that orders to only update
        the version of the entries matching the regex.

        For this purpose, the root keeps a copy of the previous lock aside for its
        dependencies, because a lock is meant to be dropped and replaced in a resolve.
        """
        regex = self.get_only_update_dependencies_regex()
        if not regex:
            return Lock()

        if self.context.options.previous_lock:
            previous = Lockfile.read(self.context.options.previous_lock).locks[0]
        else:
            previous = self.read_lock_for_this_context() or Lock()
            Lockfile(locks=[previous]).write(self.get_previous_lock_path())

        pattern = re.compile(regex)
        return Lock(
            entries={
                entry.id: entry
                for entry in previous.entries.values()
                if not pattern.match(entry.request.location)
            }
        )

    def get_previous_lock_path(self):
        """Get the previous lock path, if any is expected to exist."""
        return self.context.options.previous_lock or os.path.join(
            self.get_resolve_directory(), lockfile.LOCK_FILENAME + ".previous"
        )

    def forget_lock(self):
        """
        Drop what this context resolved to before resolving it again.

        A successful resolve always leaves a lock a given context, even if empty. No
        lock means no successful resolve for the given context.

        If there is no lock left in the lock file, the file is removed.
        """
        held = self.read_lock_file()
        kept = len(held.locks)
        if not kept:
            return

        held.forget(self.make_lock_context())
        if len(held.locks) == kept:
            return

        print("Cleaning up " + self.get_lock_path())
        if held.locks:
            held.write(self.get_lock_path())
        elif os.path.exists(self.get_lock_path()):
            os.remove(self.get_lock_path())

    def make_dependency_arrow(self, dependency) -> DependencyArrow:
        """Make the arrow from what is asked of the dependency."""
        return DependencyArrow(
            id=self.make_requested_build_for(dependency).id,
            selection=export_selection.ExportSelection(
                imports=tuple(dependency.imports),
                targets=tuple(dependency.targets),
            ),
        )

    def make_lock_entry(self, dependency, dependencies=(), conditioned_on=()):
        return LockEntry(
            request=self.make_requested_build_for(dependency),
            resolved=replace(
                BuildResolution.from_dependency_resolution(dependency.resolved),
                conditioned_on=tuple(conditioned_on),
            ),
            dependencies=tuple(dependencies),
        )

    def make_dependency_resolution_store(self, dep):
        """Make the store of what a dependency's own resolve left behind."""
        return resolution_store.ResolutionStore(
            os.path.join(
                self.get_resolve_directory(),
                self.make_requested_build_for(dep).id,
                resolution_store.GOLEM_DIRNAME,
            )
        )

    def get_dependency_lock_path(self, dep):
        """
        Get where a dependency writes its own lock, when it resolves.

        It's a finished / complete lock that only corresponds to what the dependency
        knows about its subtree.
        """
        return self.make_dependency_resolution_store(dep).lock_path

    def get_dependency_pending_lock_path(self, dep):
        """
        Get where a dependency finds the lock handed by the parent, when it resolves.

        It's an unfinished / pending lock that contains all of what the parent knows
        about the tree before running the resolve step on the dependency.
        """
        return self.make_dependency_resolution_store(dep).pending_lock_path

    def save_lock(self):
        """
        Write the lock matching this context, once the recursive resolve is over.

        The lock joins the locks of the contexts resolved before it in the lock file.

        The previous lock this context claimed in the lock file is supposed to have
        been dropped to leave no lock in case the resolve failed.

        A lock in the lock file asserts that the resolution succeeded for a given
        context. Therefore a resolve that failed leaves none of its own.
        """
        if self.working_lock is None:
            return

        # At this moment, the working lock is expected to contain up-to-date data with
        # what this resolve step had to look up.

        # Create the current context for the lock.

        context = self.make_lock_context()

        # List the dependencies of the current project, all resolved by now.

        dependencies = self.working_lock.list_resolving_arrows()

        # List the condition fields "in scope" of what is resolved on the current
        # project.
        #
        # "in scope": Because the root project doesn't have the same scope as its
        # dependencies. Dependencies are only focused on what they export.

        condition_fields = self.list_condition_fields_in_scope()

        # Extract the lock for the current project from the working lock.
        #
        # Only resolved dependencies can safely be extracted here.

        self.lock = self.working_lock.extract_lock_from(
            dependencies,
            context,
            condition_fields,
        )

        # Compute the "built" field of each entry, where the build will sit in cache.

        self.lock.settle_built_entries(context)

        # Update the project's lock file with our lock.

        held = self.read_lock_file()
        held.record(self.lock, context)
        held.write(self.get_lock_path())

        # Record what the overrides changed.

        self.settle_overrides_record()
        self.get_overrides_record().write(self.get_overrides_record_path())

        Logs.info("Saving resolved dependencies " + self.get_lock_path())

    def settle_overrides_record(self):
        """
        Record what the overrides changed about this project's own dependencies.
        """
        for dependency, changed in self.overrides_changes:
            entry_id = self.make_requested_build_for(dependency).id
            entry = self.lock.entries.get(entry_id)
            resolved = entry.resolved if entry else dependency.resolved
            self.get_overrides_record().add(
                overrides_record.OverrideEffect(
                    id=entry_id,
                    identity=str(resolved.identity or ""),
                    changed=overrides_record.make_changed(changed),
                )
            )

    def write_resolution_record(self, dep, build_location):
        """
        Write under a dependency's build directory what it was resolved against.

        The build and build profile manifests are written last, the build's before the
        build profile's, so a build profile is never stamped older than what it holds.
        """
        entry_id = self.make_requested_build_for(dep).id
        subtree = self.lock.subtree(entry_id, condition.make_context_values(self))
        subtree_overrides = self.get_overrides_record().narrow(subtree.entries.keys())

        store = resolution_store.ResolutionStore(
            os.path.join(build_location, resolution_store.GOLEM_DIRNAME)
        ).write(subtree, subtree_overrides)

        build_manifest.BuildManifest.create(self.lock.entries[entry_id]).write_to_root(
            build_location
        )
        self.write_build_profile_manifest(dep)

    def write_build_profile_manifest(self, dep):
        """
        Write what the builds under a dependency's build profile are configured for.

        Whoever first needs the directory writes it.
        """
        build_profile_location = self.get_dep_build_profile_location(dep)
        if (
            build_manifest.BuildProfileManifest.read_from_root(build_profile_location)
            is not None
        ):
            return

        build_manifest.BuildProfileManifest.create(
            self.make_build_profile(dep)
        ).write_to_root(build_profile_location)

    def get_project_dir(self):
        return self.context.options.project_dir

    def get_origin_dir(self):
        """
        Get the directory the relative paths found in declarations of this project
        depend on.
        """
        if self.project is None:
            return directory_origin_record.get_original_directory(
                self.get_project_dir()
            )
        return self.project.origin_dir

    def load_overrides_configuration(self):
        """
        Load the overrides that apply to the whole tree, None when there are none.

        The root project decides them, therefore a relative path in them is resolved
        from the root project. The dependencies are handed down a file where the
        sources are already resolved.
        """
        if not self.resolved_overrides:
            # An explicit configuration file contains the overrides and stands in for
            # the whole overlay stack.
            self.resolved_overrides = (
                self.load_explicit_overrides() or self.load_overlay_overrides()
            )

        if not self.resolved_overrides or not os.path.exists(self.resolved_overrides):
            return None

        return overrides.read_overrides(self.resolved_overrides, self.get_project_dir())

    def load_explicit_overrides(self):
        """
        Load the overrides of the configuration file found in the settings, and return
        the path of the file to hand down.

        The root project writes a copy where the sources are resolved, hands it down to
        its dependencies, and they use it as it is.
        """
        path = self.get_settings().get("GOLEM_OVERRIDES_CONFIGURATION")

        if not path or not os.path.exists(path) or not self.is_root_project():
            return path

        return overrides.write_overrides(
            overrides.read_overrides(path, self.get_project_dir()),
            self.make_build_path(overrides.OVERRIDES_FILENAME),
        )

    def load_overlay_overrides(self):
        """The overrides the configured overlays contribute, installed then read."""
        manager = get_overlay_manager(self.cache_configuration)
        overlays = [
            manager.get_overlay(source)
            for source in self.get_settings().get("GOLEM_OVERLAYS_LOCATIONS")
        ]
        cached_overlays = manager.make_available_all(overlays, fetch=self.deps_resolve)

        return manager.load_overrides(
            cached_overlays,
            project_dir=self.get_project_dir(),
            merged_path=self.make_build_path(overrides.OVERRIDES_FILENAME),
        )

    def get_only_update_dependencies_regex(self):
        return self.context.options.only_update_dependencies_regex

    def make_project_path(self, path):
        return os.path.join(self.get_project_dir(), str(Path(path)))

    def make_base_path(self, path, prefix_path=""):
        base_path = self.context.root
        if len(prefix_path) == 0:
            if os.path.isabs(path):
                base_path = self.context.root
            else:
                base_path = self.context.srcnode
        else:
            if os.path.isabs(prefix_path):
                base_path = self.context.root.find_dir(prefix_path)
            else:
                base_path = self.context.srcnode.find_dir(prefix_path)
        return base_path

    def list_include(self, includes, prefix_path=""):
        file_nodes = []
        for x in includes:
            base_path = self.make_base_path(x, prefix_path)
            file_node = base_path.find_dir(str(x))
            file_nodes.append(file_node)
        return file_nodes

    def list_files(self, prefix_path, source, extentions):
        result = []
        for x in source:
            if isinstance(x, tuple):
                base_path = self.make_base_path("", prefix_path)
                args = {}
                if len(x) > 0:
                    args["incl"] = x[0]
                if len(x) > 1:
                    args["excl"] = x[1]
                if len(x) > 2:
                    args["dir"] = x[2]
                if len(x) > 3:
                    args["src"] = x[3]
                if len(x) > 4:
                    args["maxdepth"] = x[4]
                if len(x) > 5:
                    args["ignorecase"] = x[5]
                if len(x) > 6:
                    args["generator"] = x[6]
                if len(x) > 7:
                    args["remove"] = x[7]
                if len(x) > 8:
                    args["quiet"] = x[8]
                result += base_path.ant_glob(**args)
            elif isinstance(x, dict):
                base_path = self.make_base_path("", prefix_path)
                result += base_path.ant_glob(**x)
            else:
                base_path = self.make_base_path(x, prefix_path)
                x_path = base_path.find_node(str(x))
                if os.path.isfile(str(x_path)):
                    result += [x_path]
                elif os.path.isdir(str(x_path)):
                    file_nodes = []
                    for extention in extentions:
                        file_nodes += x_path.ant_glob("**/*." + extention)
                    result += file_nodes
                else:
                    base_path = self.make_base_path("", prefix_path)
                    result += base_path.ant_glob(str(x))

        return result

    def list_source(self, source):
        return self.list_files(
            self.get_project_dir(),
            source,
            ["cxx", "cpp", "c++", "c", "cc", "C", "ixx", "cppm", "cxxm", "cpp2"]
            + (["mm"] if self.is_darwin() else []),
        )

    def list_moc(self, source):
        return self.list_files(
            self.get_project_dir(), source, ["hpp", "h", "hxx", "hh"]
        )

    def list_qt_qrc(self, source):
        return self.list_files(self.get_project_dir(), source, ["qrc"])

    def list_qt_ui(self, source):
        return self.list_files(self.get_project_dir(), source, ["ui"])

    def list_template(self, source):
        return self.list_files(self.get_project_dir(), source, ["template"])

    @staticmethod
    def get_parent_directories(files):
        directories = [str(Path(str(file)).parent.absolute()) for file in files]
        return helpers.filter_unique(directories)

    @staticmethod
    def link_static():
        return "static"

    @staticmethod
    def link_shared():
        return "shared"

    def link(self, dep=None):
        return self.context.options.link if dep is None or not dep.link else dep.link[0]

    def distribution(self):
        if self.is_linux():
            if hasattr(platform, "linux_distribution"):
                return platform.linux_distribution()[0].lower()
            elif hasattr(platform, "freedesktop_os_release"):
                return platform.freedesktop_os_release()["ID"].lower()
            else:
                raise RuntimeError("Not implemented yet")
        return None

    def release(self):
        if self.is_linux():
            if hasattr(platform, "linux_distribution"):
                import lsb_release

                return lsb_release.get_distro_information()["CODENAME"].lower()
            elif hasattr(platform, "freedesktop_os_release"):
                return platform.freedesktop_os_release()["VERSION_ID"].lower()
            else:
                raise RuntimeError("Not implemented yet")
        return None

    def is_static(self):
        return self.context.options.link == self.link_static()

    def is_shared(self):
        return self.context.options.link == self.link_shared()

    def runtime_link(self, dep=None):
        return (
            self.context.options.runtime_link
            if dep is None or not dep.runtime_link
            else dep.runtime_link[0]
        )

    def is_runtime_static(self):
        return self.runtime_link() == self.link_static()

    def is_runtime_shared(self):
        return self.runtime_link() == self.link_shared()

    def runtime_variant(self, dep=None):
        runtime_variant = (
            self.context.options.runtime_variant
            if dep is None or not dep.runtime_variant
            else dep.runtime_variant[0]
        )

        # If runtime_variant is not set, fallback to variant
        return runtime_variant if runtime_variant else self.variant()

    def is_runtime_variant_debug(self):
        return self.runtime_variant() == self.variant_debug()

    def is_runtime_variant_release(self):
        return self.runtime_variant() == self.variant_release()

    @staticmethod
    def variant_debug():
        return "debug"

    @staticmethod
    def variant_release():
        return "release"

    def variant(self, dep=None):
        return (
            self.context.options.variant
            if dep is None or not dep.variant
            else dep.variant[0]
        )

    def variant_suffix(self):
        variant = ""
        if self.context.options.variant == self.variant_debug():
            variant = "-" + self.variant_debug()
        return variant

    def artifact_suffix_mode(self, config, is_shared):
        is_library = not config.type or config.type_unique == "library"

        if is_library:
            if config.link:
                if config.link_unique == "shared":
                    is_shared = True
                elif config.link_unique == "static":
                    is_shared = False

            if is_shared:
                if self.is_windows():
                    return [".dll", ".lib"]
                elif self.is_darwin():
                    return [".dylib"]
                else:
                    return [".so"]
            else:
                if self.is_windows():
                    return [".lib"]
                else:
                    return [".a"]
        elif config.type_unique == "program":
            if self.is_windows():
                return [".exe"]
            else:
                return [""]
        elif config.type_unique == "objects":
            return [".o"]
        else:
            return []

    def artifact_suffix(self, config):
        is_shared = (
            self.is_shared() if not config.link else config.link_unique == "shared"
        )
        return self.artifact_suffix_mode(config, is_shared)

    def is_config_shared(self, config):
        return self.is_shared() if not config.link else config.link_unique == "shared"

    def artifact_prefix(self, config):
        is_program = config.type_unique == "program"
        return "" if (self.is_windows() or is_program) else "lib"

    def dev_artifact_suffix(self, is_shared=None):
        if is_shared is None:
            is_shared = self.is_shared()

        if is_shared:
            if self.is_windows():
                return ".lib"
            elif self.is_darwin():
                return ".dylib"
            else:
                return ".so"
        else:
            if self.is_windows():
                return ".lib"
            else:
                return ".a"

    def artifact_suffix_dev(self, target):
        is_shared = (
            self.is_shared() if not target.link else target.link_unique == "shared"
        )
        return self.dev_artifact_suffix(is_shared)

    def is_debug(self):
        return self.context.options.variant == self.variant_debug()

    def is_release(self):
        return self.context.options.variant == self.variant_release()

    @staticmethod
    def os_windows():
        return target_platform.OS_WINDOWS

    @staticmethod
    def os_linux():
        return target_platform.OS_LINUX

    @staticmethod
    def os_osx():
        return target_platform.OS_MACOS

    @staticmethod
    def is_windows():
        return sys.platform.startswith("win32")

    @staticmethod
    def is_linux():
        return sys.platform.startswith("linux")

    @staticmethod
    def is_flatpak():
        return (
            Context.is_linux()
            and hasattr(platform, "freedesktop_os_release")
            and (shutil.which("flatpak-spawn") is not None)
        )

    @staticmethod
    def is_darwin():
        return sys.platform.startswith("darwin")

    def arch_request(self):
        """The architecture that was asked for, or '' when none was."""
        return target_resolver.arch_request(self.context.options)

    def target_platform(self):
        """
        What this build is for.

        Available once a compiler is resolved, or from the perspective of a
        dependency's resolve where the values are provided by the consumer.

        Falling back to the request or the host would be wrong and poison silently the
        cache build profile.
        """
        resolved = self.context.options.resolved_arch
        if not resolved:
            raise RuntimeError(
                "The target architecture is not resolved yet. It is settled "
                "during configure, once the compiler has been asked what it "
                "builds for. If this came from a stale build directory, "
                "configure again."
            )
        return TargetPlatform(osystem=target_platform.host_osystem(), arch=resolved)

    def osname(self):
        return self.target_platform().osystem

    def compiler(self):
        return self.compiler_name() + "-" + self.compiler_version()

    def compiler_name(self):
        return self.context.env.CXX_NAME

    def compiler_version(self):
        return ".".join(self.context.env.GOLEM_CC_VERSION)

    def settle_compiler_version(self):
        """
        Record the compiler version under a single field.

        waf fills the compiler version in two places:
        - `CC_VERSION` for gcc, clang and icc
        - `MSVC_VERSION` for msvc

        `GOLEM_CC_VERSION` contains either one or the other.
        """
        if self.context.env.CC_VERSION:
            self.context.env.GOLEM_CC_VERSION = tuple(self.context.env.CC_VERSION)
        elif self.context.env.MSVC_VERSION:
            self.context.env.GOLEM_CC_VERSION = tuple(
                str(self.context.env.MSVC_VERSION).split(".")
            )

    def is_msvc_like(self):
        return self.compiler_name() == "msvc" or self.compiler_name() == "clang-cl"

    def is_isystem_supported(self):
        return getattr(self.context.env, "ISYSTEM_AVAILABLE", 0) != 0

    @staticmethod
    def strip_language_standard_flags(flags, language):
        patterns = {
            "c": [r"^-std=(?:gnu|iso)?c(?!\+\+)", r"^/std:c(?!\+\+)"],
            "cxx": [r"^-std=(?:gnu\+\+|c\+\+)", r"^/std:c\+\+"],
        }

        filtered_flags = []
        for flag in flags:
            if any(re.match(pattern, flag) for pattern in patterns[language]):
                continue
            filtered_flags.append(flag)
        return filtered_flags

    @staticmethod
    def make_c_standard_flag(standard, compiler_name):
        if standard is None:
            return None

        standard = str(standard).strip()
        if not standard:
            return None

        if standard.startswith("-std=") or standard.startswith("/std:"):
            return standard

        normalized = standard.lower().replace(" ", "")

        if compiler_name in ["msvc", "clang-cl"]:
            normalized = normalized.replace("gnu", "c", 1)
            mapping = {
                "11": "/std:c11",
                "c11": "/std:c11",
                "17": "/std:c17",
                "c17": "/std:c17",
                "latest": "/std:clatest",
                "clatest": "/std:clatest",
            }
            if normalized in mapping:
                return mapping[normalized]
            raise RuntimeError(
                "Unsupported C standard '{}' for compiler '{}'".format(
                    standard, compiler_name
                )
            )

        if normalized.isdigit():
            normalized = "c{}".format(normalized)
        elif not normalized.startswith("c") and not normalized.startswith("gnu"):
            raise RuntimeError(
                "Unsupported C standard '{}' for compiler '{}'".format(
                    standard, compiler_name
                )
            )

        return "-std={}".format(normalized)

    @staticmethod
    def make_cxx_standard_flag(standard, compiler_name):
        if standard is None:
            return None

        standard = str(standard).strip()
        if not standard:
            return None

        if standard.startswith("-std=") or standard.startswith("/std:"):
            return standard

        normalized = standard.lower().replace(" ", "")

        if compiler_name in ["msvc", "clang-cl"]:
            normalized = normalized.replace("gnu++", "c++", 1)
            mapping = {
                "11": "/std:c++11",
                "c++11": "/std:c++11",
                "14": "/std:c++14",
                "c++14": "/std:c++14",
                "17": "/std:c++17",
                "c++17": "/std:c++17",
                "20": "/std:c++20",
                "c++20": "/std:c++20",
                "23": "/std:c++latest",
                "26": "/std:c++latest",
                "c++23": "/std:c++latest",
                "c++26": "/std:c++latest",
                "latest": "/std:c++latest",
                "c++latest": "/std:c++latest",
            }
            if normalized in mapping:
                return mapping[normalized]
            raise RuntimeError(
                "Unsupported C++ standard '{}' for compiler '{}'".format(
                    standard, compiler_name
                )
            )

        if normalized.isdigit():
            normalized = "c++{}".format(normalized)
        elif not normalized.startswith("c++") and not normalized.startswith("gnu++"):
            raise RuntimeError(
                "Unsupported C++ standard '{}' for compiler '{}'".format(
                    standard, compiler_name
                )
            )

        return "-std={}".format(normalized)

    @staticmethod
    def machine():
        return platform.machine()

    def get_arch(self):
        return self.target_platform().arch

    def arch_capability(self):
        return self.target_platform().capability

    def selecting_capability(self):
        """
        The capability allowed to emit flags that *select* a target.

        The target is what the build turned out to be; this is what was asked
        for, and only a request may instruct a compiler.

        Empty when nothing was asked. There is then nothing to select and no
        flag to emit: whatever the compiler builds by default is the answer,
        and it gets recorded rather than overridden.
        """
        return target_platform.arch_capability(self.arch_request())

    def msvc_target_preference(self):
        """
        The order waf tries Visual Studio's toolchains in.

        A request narrows it to the toolchains that build that architecture,
        the one hosted on this machine first. Otherwise the host's own
        toolchain goes first, and waf's order follows.
        """
        host = target_platform.arch_capability(target_platform.host_arch())
        requested = self.selecting_capability()

        if requested.msvc_target:
            # One target can be reached from several hosts.
            #
            # x64 is built by `x64` natively and by `arm64_amd64` from an ARM64
            # machine, and an ARM64 machine cannot run the first.
            #
            # Therefore every name waf lists for this target is kept.
            #
            # The second element of waf's pairs is the target the toolchain
            # builds for, so the list itself says which names reach here.
            candidates = [
                name
                for name, vcvars in msvc.all_msvc_platforms
                if vcvars == requested.vcvars_arg
            ]

            # waf spells a native toolchain with a bare name and a cross one as
            # host_target, both halves in vcvarsall's vocabulary, which is what
            # `vcvars_arg` already holds. So the pair needs no table of its own.
            preferred = (
                requested.msvc_target
                if host.vcvars_arg == requested.vcvars_arg
                else "{}_{}".format(host.vcvars_arg, requested.vcvars_arg)
            )

            # Every candidate builds the requested architecture, therefore
            # preferring one is not falling back from it.
            return sorted(candidates, key=lambda name: name != preferred)

        # One Visual Studio installation ships several cross toolchains, and
        # waf's order is fixed and begins at x64. Therefore an ARM64 machine
        # with the x64 cross tools installed builds x64. A native build means
        # the host's own architecture, so the host is put first. Nothing is
        # dropped from the order, therefore it stays a preference and never a
        # filter.
        #
        # waf's list stays waf's, rather than being copied and left to rot.
        order = [name for name, _ in msvc.all_msvc_platforms]
        return [host.msvc_target] + order if host.msvc_target else order

    def vcvars_arg(self):
        """
        The argument vcvarsall.bat wants for this target.
        """
        vcvars_arg = self.arch_capability().vcvars_arg
        if not vcvars_arg:
            raise RuntimeError(
                "No vcvarsall argument for architecture '{}': it is not a "
                "target MSVC builds for.".format(self.get_arch())
            )
        return vcvars_arg

    def vs_platform(self, arch=None):
        """
        Visual Studio's name for the target, for MSBuild's /p:Platform and
        CMake's -A.
        """
        capability = (
            self.arch_capability()
            if arch is None
            else target_platform.arch_capability(arch)
        )
        vs_platform = capability.vs_platform
        if not vs_platform:
            raise RuntimeError(
                "No Visual Studio platform for architecture '{}'. Visual "
                "Studio builds for {}.".format(
                    target_platform.normalize_arch(arch) if arch else self.get_arch(),
                    ", ".join(
                        arch
                        for arch, capability in target_platform.ARCH_CAPABILITIES.items()
                        if capability.vs_platform
                    ),
                )
            )
        return vs_platform

    def get_arch_for_linux(self, arch=None):
        capability = (
            self.target_platform().capability
            if arch is None
            else target_platform.arch_capability(arch)
        )
        return capability.debian_arch or None

    def get_build_runtime(self):
        if self.context.env.MSVC_VERSION:
            return "msvc"
        elif self.is_darwin():
            if self.context.env.MACOSX_DEPLOYMENT_TARGET:
                return "macosx"
            elif self.context.env.IPHONEOS_DEPLOYMENT_TARGET:
                return "iphoneos"
            else:
                return "macosx"
        else:
            return str(platform.libc_ver()[0])

    def get_build_runtime_version(self):
        if self.context.env.MSVC_VERSION:
            return str(self.context.env.MSVC_VERSION)
        elif self.is_darwin():
            if self.context.env.MACOSX_DEPLOYMENT_TARGET:
                return str(self.context.env.MACOSX_DEPLOYMENT_TARGET)
            elif self.context.env.IPHONEOS_DEPLOYMENT_TARGET:
                return str(self.context.env.IPHONEOS_DEPLOYMENT_TARGET)
            else:
                return str(platform.mac_ver()[0])
        else:
            return str(platform.libc_ver()[1])

    def get_build_runtime_version_semver(self):
        version = self.get_build_runtime_version()
        return str(Version.parse_semver(version) or Semver())

    @staticmethod
    def options(context):
        context.load("compiler_c compiler_cxx qt5 cppfront")
        context.add_option("--project-dir", action="store", help="Project location")
        # Where a parent wrote what its consumers selected out of this build (see
        # `export_selection_record`). Absence means nobody selected, which is a plain
        # build and every definition.
        context.add_option(
            "--selections",
            action="store",
            default="",
            help=argparse.SUPPRESS,
        )
        # The exports a user asks this project for, beside waf's own `--targets`.
        context.add_option(
            "--exports",
            action="store",
            default="",
            help=argparse.SUPPRESS,
        )
        context.add_option("--build-dir", action="store", help="Build location")
        context.add_option(
            "--variant",
            action="store",
            default="debug",
            help="Variant (debug, release)",
        )
        context.add_option(
            "--runtime-link",
            "--runtime",  # Deprecated
            dest="runtime_link",
            action="store",
            default="shared",
            help="Runtime Linking (shared, static)",
        )
        context.add_option(
            "--runtime-variant",
            action="store",
            default=None,  # matches --variant
            help="Runtime Variant (debug, release)",
        )
        context.add_option(
            "--link",
            action="store",
            default="shared",
            help="Library Linking (shared, static)",
        )
        context.add_option(
            "--arch",
            action="store",
            default=None,  # unset observes; see resolve_target_arch
            help="Target Architecture",
        )
        # Configure settles it from the compiler and persists it.
        # A parent passes what its configure found so a child's resolve use it.
        context.add_option(
            "--resolved-compiler",
            action="store",
            default=None,
            help="Compiler the parent build was configured with, as <name>-<version>",
        )
        # Configure settles it from the compiler and persists it.
        # A parent passes what its configure found so a child's resolve use it.
        context.add_option(
            "--resolved-arch",
            action="store",
            default=None,
            help="Architecture settled at configure, passed down to a dependency",
        )

        context.add_option(
            "--major", action="store_true", default=False, help="Release major version"
        )
        context.add_option(
            "--minor", action="store_true", default=False, help="Release minor version"
        )
        context.add_option(
            "--patch", action="store_true", default=False, help="Release patch version"
        )

        context.add_option(
            "--export",
            action="store_true",
            default=False,
            help="Export what this build produces, into the build directory",
        )
        context.add_option(
            "--packages", action="store", default="", help="Packages to process"
        )

        context.add_option(
            "--vscode",
            action="store_true",
            default=False,
            help="VSCode CppTools Properties",
        )

        context.add_option(
            "--clangd",
            action="store_true",
            default=False,
            help="clangd configuration file",
        )

        context.add_option(
            "--compile-commands",
            action="store_true",
            default=False,
            help="Generate the compile_commands.json files",
        )

        if Context.is_windows():
            context.add_option(
                "--nounicode",
                action="store_true",
                default=False,
                help="Unicode Support",
            )
        else:
            context.add_option(
                "--nounicode", action="store_true", default=True, help="Unicode Support"
            )

        context.add_option(
            "--pending-lock",
            action="store",
            default="",
            help="Pending lock handed down by the parent project to a dependency "
            "to help resolving it with what's known so far by the parent",
        )

        context.add_option(
            "--previous-lock",
            action="store",
            default="",
            help="Previous lock of the root project, in case certain versions must "
            "be kept (see --only-update-dependencies-regex)",
        )

        context.add_option(
            "--overrides-configuration",
            action="store",
            default="",
            help="Overrides configuration file to resolve dependencies for the build",
        )

        context.add_option(
            "--overlay-location",
            action="append",
            default=[],
            help="Overlay contributing an overrides configuration, "
            "as [KIND+]LOCATOR; repeat to layer several",
        )

        context.add_option(
            "--cookbook-location",
            action="append",
            default=[],
            help="Cookbook searched for recipes, as [KIND+]LOCATOR; "
            "repeat to search several",
        )

        context.add_option(
            "--recipe",
            action="store",
            default="",
            help="Identity to look a recipe up by, as "
            "@NAME[@OWNER[@HOST[@ROOTING]]]; defaults to "
            "the identity of the project's own remote",
        )

        context.add_option(
            "--no-cookbooks-fetch",
            action="store_true",
            default=False,
            help="Disable cookbooks git clone/fetch",
        )

        context.add_option(
            "--resolved-reference",
            action="store",
            default="",
            help="Hint at the resolved reference of this project",
        )

        context.add_option(
            "--no-copy-artifacts",
            action="store_true",
            default=False,
            help="Disable copy of dependencies' artifacts into binary folder",
        )

        context.add_option(
            "--no-copy-licenses",
            action="store_true",
            default=False,
            help="Disable copy of dependencies' licenses into licenses folder",
        )

        # TODO: We need to be able to select and freeze any fetchable content to
        # control the resolve fully, not only the version of a dependency. Today, a
        # newer cookbook or overlay is still fetched, and a directory is copied again
        # from its origin. Therefore a kept version can still be built differently.
        # E.g. an option with a regex matched against the source of anything that can
        # be fetched, to decide whether it can be updated, not just dependencies.
        context.add_option(
            "--only-update-dependencies-regex",
            action="store",
            default="",
            help="Resolve new versions only for dependencies whose location, "
            "kind written, matches the regex",
        )

        context.add_option(
            "--cache-directory",
            action="store",
            default="",
            help="Default cache directory location (default is resolved to ~/.cache/golem)",
        )

        context.add_option(
            "--additional-cache-directory",
            action="append",
            default=[],
            help="Additional writable cache directory as <path>[=<url-regex>] where the regex selects dependencies with a matching repository URL (repeatable)",
        )

        context.add_option(
            "--additional-read-only-cache-directory",
            action="append",
            default=[],
            help="Additional read-only cache directory as <path>[=<url-regex>] where the regex selects dependencies with a matching repository URL (repeatable)",
        )

        context.add_option(
            "--cache-resolution-policy",
            action="store",
            default="",
            help="Cache resolution policy controls how dependencies are found (default strict: Only the first valid cache candidate is considered, weak: All valid cache candidates are considered)",
        )

        context.add_option(
            "--cache-minimization-enabled",
            nargs="?",
            const="on",
            default="",
            help="Store cached resources under short hashed flat paths to avoid long-path limits (e.g. Windows CL.exe). Omit for the automatic default; pass the bare flag for on; or =on/=off to force (default on)",
        )

        context.add_option(
            "--cache-minimization-length",
            action="store",
            type=int,
            default=0,
            help="Number of hash characters used for minimized cache resource names (default 8)",
        )

        context.add_option(
            "--output-file",
            action="store",
            default="",
            help="Output file for static analysis results (e.g. cppcheck)",
        )

    def configure_init(self):
        if not self.context.env.DEFINES:
            self.context.env.DEFINES = []
        if not self.context.env.CXXFLAGS:
            self.context.env.CXXFLAGS = []
        if not self.context.env.CFLAGS:
            self.context.env.CFLAGS = []
        if not self.context.env.LINKFLAGS:
            self.context.env.LINKFLAGS = []
        if not self.context.env.ARFLAGS:
            self.context.env.ARFLAGS = []
        if not self.context.env.ISYSTEMS:
            self.context.env.ISYSTEMS = []

    def configure_default(self):
        if self.is_msvc_like():
            self.context.env.MSVC_MANIFEST = False  # disable waf manifest behavior

        if self.is_darwin():
            self.context.env.CXX = ["clang++"]

    def make_default_build_flags(self, variant=None):
        flags = {
            "defines": [],
            "cflags": [],
            "cxxflags": [],
            "linkflags": [],
            "arflags": [],
            "cpp2flags": [],
        }

        if not self.context.options.nounicode:
            flags["defines"].append("UNICODE")

        capability = self.selecting_capability()

        if self.is_msvc_like():
            if capability.msvc_machine:
                machine_flag = "/MACHINE:" + capability.msvc_machine
                flags["linkflags"].append(machine_flag)
                flags["arflags"].append(machine_flag)

            default_flags = ["/DWIN32", "/D_WINDOWS", "/GR", "/EHsc"]
            flags["cflags"] += default_flags
            flags["cxxflags"] += default_flags

            # Set /external flags if supported

            if self.is_isystem_supported():
                default_flags = ["/external:W0"]
                flags["cflags"] += default_flags
                flags["cxxflags"] += default_flags

            # Serialized writes to the program database (PDB) to avoid fatal error C1041

            default_flags = ["/FS", "/utf-8"]
            flags["cflags"] += default_flags
            flags["cxxflags"] += default_flags

            # Compiler Options https://msdn.microsoft.com/en-us/library/fwkeyyhe.aspx
            # Linker Options https://msdn.microsoft.com/en-us/library/y0zzbyt4.aspx

            # MSVC_VERSIONS = ['msvc 14.0']

            # Some compilation flags (self.context.env.CXXFLAGS)

            # '/MP'             # compiles multiple source files by using multiple processes
            # '/Gm-'            # disable minimal rebuild
            # '/Zc:inline'      # compiler does not emit symbol information for unreferenced COMDAT functions or data
            # '/Zc:forScope'    # implement standard C++ behavior for for loops
            # '/Zc:wchar_t'     # wchar_t as a built-in type
            # '/fp:precise'     # improves the consistency of floating-point tests for equality and inequality
            # '/W4'             # warning level 4
            # '/sdl'            # enables a superset of the baseline security checks provided by /GS
            # '/GS'             # detects some buffer overruns that overwrite things
            # '/EHsc'           # enable exception
            # '/nologo'         # suppress startup banner
            # '/Gd'             # specifies default calling convention
            # '/analyze-'       # disable code analysis
            # '/WX-'            # warnings are not treated as errors
            # '/FS'             # serialized writes to the program database (PDB)
            # '/Fd:testing.pdb' # file name for the program database (PDB) defaults to VCx0.pdb
            # '/std:c++latest'  # enable all features as they become available, including feature removals
            # '/bigobj'
            # '/experimental:external'  # enable use of /external:I
            # '/utf-8'                  # enable {source/executable/validate}-charset to utf-8

            # Some link flags (self.context.env.LINKFLAGS)

            # '/errorReport:none'   # do not send CL crash reports
            # '/NXCOMPAT'           # tested to be compatible with the Windows Data Execution Prevention feature
            # '/DYNAMICBASE'        # generate an executable image that can be randomly rebased at load time

            # '/OUT:"D:.dll"'   # specifies the output file name
            # '/PDB:"D:.pdb"'   # creates a program database (PDB) file
            # '/IMPLIB:"D:.lib"'
            # '/PGD:"D:.pgd"'   # specifies a .pgd file for profile-guided optimizations

            # '/MANIFEST'   # creates a side-by-side manifest file and optionally embeds it in the binary
            # '/MANIFESTUAC:"level=\'asInvoker\' uiAccess=\'false\'"'
            # '/ManifestFile:".dll.intermediate.manifest"'
            # '/SUBSYSTEM'  # how to run the .exe file
            # '/DLL'        # builds a DLL
            # '/TLBID:1'    # resource ID of the linker-generated type library

        else:
            for arch_flag in capability.gnu_flags:
                flags["cflags"].append(arch_flag)
                flags["cxxflags"].append(arch_flag)
                flags["linkflags"].append(arch_flag)

        variant = self.variant() if variant is None else variant

        if variant == "debug":
            if self.is_msvc_like():
                if self.is_runtime_static():
                    runtime_flag = "/MTd" if self.is_runtime_variant_debug() else "/MT"
                    flags["cflags"].append(runtime_flag)
                    flags["cxxflags"].append(runtime_flag)
                elif self.is_runtime_shared():
                    runtime_flag = "/MDd" if self.is_runtime_variant_debug() else "/MD"
                    flags["cflags"].append(runtime_flag)
                    flags["cxxflags"].append(runtime_flag)

                default_flags = ["/Zi", "/Ob0", "/Od", "/RTC1"]
                flags["cflags"] += default_flags
                flags["cxxflags"] += default_flags

                default_flags = ["/debug", "/INCREMENTAL"]
                flags["linkflags"] += default_flags
                flags["arflags"] += default_flags

            # Some compilation flags (self.context.env.CXXFLAGS)

            # '/RTC1'   # run-time error checks (stack frame & uninitialized used variables)
            # '/ZI'     # produces a program database in a format that supports the Edit and Continue feature.
            # '/Z7'     # embeds the program database
            # '/Od'     # disable optimizations
            # '/Oy-'    # speeds function calls (should be specified after others /O args)

            # Some link flags (self.context.env.LINKFLAGS)

            # '/MAP'                # creates a mapfile
            # '/MAPINFO:EXPORTS'    # includes exports information in the mapfile
            # '/DEBUG'              # creates debugging information
            # '/INCREMENTAL'        # incremental linking

            else:
                default_flags = ["-O0", "-g"]
                flags["cflags"] += default_flags
                flags["cxxflags"] += default_flags
        elif variant == "release":
            flags["defines"].append("NDEBUG")

            if self.is_msvc_like():
                if self.is_runtime_static():
                    runtime_flag = "/MTd" if self.is_runtime_variant_debug() else "/MT"
                    flags["cflags"].append(runtime_flag)
                    flags["cxxflags"].append(runtime_flag)
                elif self.is_runtime_shared():
                    runtime_flag = "/MDd" if self.is_runtime_variant_debug() else "/MD"
                    flags["cflags"].append(runtime_flag)
                    flags["cxxflags"].append(runtime_flag)

                default_flags = ["/O2", "/Ob2"]
                flags["cflags"] += default_flags
                flags["cxxflags"] += default_flags

                default_flags = ["/INCREMENTAL:NO"]
                flags["linkflags"] += default_flags
                flags["arflags"] += default_flags

            # Some compilation flags (self.context.env.CXXFLAGS)

            # About COMDATs, linker requires that functions be packaged separately as COMDATs to EXCLUTE or ORDER individual functions in a DLL or .exe file.

            # '/Zi'     # produces a program database (PDB) does not affect optimizations
            # '/Gy'     # allows the compiler to package individual functions in the form of packaged functions (COMDATs)
            # '/GL'     # enables whole program optimization
            # '/O2'     # generate fast code
            # '/Oi'     # request to the compiler to replace some function calls with intrinsics
            # '/Oy-'    # speeds function calls (should be specified after others /O args)

            # Some link flags (self.context.env.LINKFLAGS)

            # '/DEF:"D:.def"'
            # '/LTCG'               # perform whole-program optimization
            # '/LTCG:incremental'   # perform incremental whole-program optimization
            # '/OPT:REF'            # eliminates functions and data that are never referenced
            # '/OPT:ICF'            # to perform identical COMDAT folding
            # '/SAFESEH'            # image will contain a table of safe exception handlers

            else:
                default_flags = ["-O2"]
                flags["cflags"] += default_flags
                flags["cxxflags"] += default_flags

        return flags

    def is_build_context(self):
        """
        Whether the waf context is a build context.

        Loads its own envs.
        """
        return hasattr(self.context, "load_envs")

    def has_a_toolchain_from_its_parent(self):
        """
        Whether a parent build handed the toolchain settled above it.

        The root project's configure settled it and every build between relays them at
        resolve time. A later configure before build time must agree with it.
        """
        return (
            resolved_toolchain.ResolvedToolchain.from_options(self.context.options)
            is not None
        )

    def is_root_project(self):
        """
        Whether this is the project the user runs golem on, rather than a dependency.
        """
        return not self.has_a_toolchain_from_its_parent()

    def get_configured_environment_path(self):
        """
        Get the path `golem configure` wrote the env to.
        """
        return os.path.join(
            self.get_build_path(), Build.CACHE_DIR, "main" + Build.CACHE_SUFFIX
        )

    def is_configured(self):
        return os.path.isfile(self.get_configured_environment_path())

    def get_phase(self):
        """
        Get the phase this invocation stands at.
        """
        # Note that a dependency's resolve (not a root project, not under a build
        # context) doesn't need to go through the configure phase. Because it relies on
        # what the parent project handed down instead.

        needs_a_configure = self.is_build_context() or self.is_root_project()
        if needs_a_configure and not self.is_configured():
            return Phase.CONFIGURE
        if not self.is_build_context():
            return Phase.RESOLVE
        return Phase.BUILD

    def load_environment_through_waf(self):
        """
        Load the env `golem configure` wrote.
        """
        self.context.load_envs()
        return self.context.all_envs["main"]

    def load_environment_from_file(self):
        """
        Load the env `golem configure` wrote, but without the Waf function for it.
        """
        configured = ConfigSet()
        configured.load(self.get_configured_environment_path())
        return configured

    def restore_configured_environment(self, configured):
        """
        Restore the env `golem configure` wrote.
        """
        _ = self.restore_options_env(configured)
        self.context.env = configured.derive()

        # Restore options
        self.restore_options()

    def restore_resolved_environment(self):
        """
        Restore the resolved environment the parent handed down.

        This allows a dependency to be resolved with the same toolchain the parent
        project settled.
        """
        options = self.context.options
        told = resolved_toolchain.ResolvedToolchain.from_options(options)
        self.context.env = told.environment()
        options.resolved_arch = told.arch

    def environment(self, start_resolve=False):

        phase = self.get_phase()
        if phase is Phase.CONFIGURE:
            raise RuntimeError(
                "The project is not configured: run golem configure first"
            )
        elif phase is Phase.RESOLVE:
            if self.is_root_project():
                # After its own configure, which wrote the c4che it reads.
                configured = self.load_environment_from_file()
                self.restore_configured_environment(configured)
            else:
                # Before its configure: the toolchain it was handed instead.
                self.restore_resolved_environment()
        elif phase is Phase.BUILD:
            configured = self.load_environment_through_waf()
            self.restore_configured_environment(configured)
        else:
            raise RuntimeError("Unknown phase {}".format(phase))

        # init default environment variables
        self.configure_init()
        self.configure_default()

        self.cache_configuration = self.make_cache_configuration()
        self.load_recipe()

        # The second half of validating a project.
        # Here, a `deps=` written inside a `when(...)` can be interpreted properly,
        # before anything walks project.deps.
        self.imply_dependencies_from_references()

        if start_resolve:
            self.start_resolve()
        else:
            self.load_lock()

        self.version.use_reference_hint(self.get_resolved_reference())

        manager = get_dependency_manager(self.cache_configuration)
        for dependency in self.list_dependencies_in_scope():
            cached_resource = manager.update_cached_resource(dependency)
            self.touch_what_a_dependency_uses(dependency, cached_resource)

    def touch_what_a_dependency_uses(self, dep, cached_resource):
        """
        Record that this project used a dependency, at every level naming it.

        This touches the build, then the build profile, then the resource, in the
        same call and in that order. Therefore a resource is never older than the
        build profile, and a build profile is never older than its builds. A stale
        at a certain level then means every build under it is stale too.

        A read-only location records nothing.
        """
        if cached_resource.is_read_only or self.lock is None:
            return

        entry = self.lock.entries.get(self.make_requested_build_for(dep).id)
        if entry is None or not entry.built:
            return

        build_manifest.BuildManifest.touch(self.get_dep_build_location(dep))
        build_manifest.BuildProfileManifest.touch(
            self.get_dep_build_profile_location(dep)
        )
        resource_manifest.ResourceManifest.touch(cached_resource.path)

    def dep_system(self, context, libs):
        context.env["LIB"] += libs

    def dep_static_release(self, name, fullname, lib):

        self.context.env["INCLUDES_" + name] = self.list_include(["includes"])
        self.context.env["STLIBPATH_" + name] = self.list_include(["libpath"])
        self.context.env["STLIB_" + name] = lib

    def dep_static(self, name, fullname, lib, libdebug):

        self.context.env["INCLUDES_" + name] = self.list_include(["includes"])
        self.context.env["STLIBPATH_" + name] = self.list_include(["libpath"])

        if self.is_debug():
            self.context.env["STLIB_" + name] = libdebug
        else:
            self.context.env["STLIB_" + name] = lib

    def dep_shared_release(self, name, fullname, lib):

        self.context.env["INCLUDES_" + name] = self.list_include(["includes"])
        self.context.env["LIBPATH_" + name] = self.list_include(["libpath"])
        self.context.env["LIB_" + name] = lib

    def dep_shared(self, name, fullname, lib, libdebug):

        self.context.env["INCLUDES_" + name] = self.list_include(["includes"])
        self.context.env["LIBPATH_" + name] = self.list_include(["libpath"])

        if self.is_debug():
            self.context.env["LIB_" + name] = libdebug
        else:
            self.context.env["LIB_" + name] = lib

    def make_cache_configuration(self):
        # The single cache-configuration factory, fed this build's Settings.
        # Locations, resolution policy and path-minimization settings all come
        # back on one CacheConfiguration.
        return get_cache_configuration(self.get_settings())

    def get_dep_cached_resource(self, dep):
        """
        Where the dependency lives in the caches. It is resolved once and kept on
        the dependency, so every path below is derived from the same resolution.
        """
        return get_dependency_manager(self.cache_configuration).get_cached_resource(dep)

    def get_dep_location(self, dep):
        return self.get_dep_cached_resource(dep).path

    def get_dep_include_location(self, dep):
        """
        Get where a dependency's exported headers are.

        It sits under its build directory since generated headers belong to the build.
        """
        return os.path.join(self.get_dep_build_location(dep), "include")

    def make_dependency_path(self, dependency, path):
        return os.path.join(self.get_dep_location(dependency), path)

    def get_dep_artifact_location(self, dependency):
        """
        Get where a dependency's outputs are.

        It sits under its build directory.
        """
        return os.path.join(self.get_dep_build_location(dependency), "bin")

    def get_dep_build_location(self, dep):
        """
        Get a dependency's build directory.

        It sits under its lock entry 'built' directory in the cache.
        """
        if self.lock is None:
            raise RuntimeError(
                "Error: run golem resolve first! No lock names where {} is "
                "built".format(dep.get_display_name())
            )
        entry = self.lock.entries.get(self.make_requested_build_for(dep).id)
        if entry is None or not entry.built:
            raise RuntimeError(
                "Error: run golem resolve first! The lock does not answer {} as "
                "asked".format(dep.get_display_name())
            )
        return os.path.join(self.get_dep_build_profile_location(dep), entry.built)

    def get_dep_build_profile_location(self, dep):
        """
        Get where the builds sit for this dependency.
        """
        return get_cache_manager(self.cache_configuration).make_build_profile_directory(
            self.get_dep_location(dep), self.make_build_profile(dep)
        )

    def make_dep_artifact_subpath(self, export, target_name, source_location=None):
        """
        Where a target's configuration sits under `conf`, as a path.

        One component per name, because the three are constrained differently.
        The export names a directory holding one file per target it publishes.

        Takes the name rather than whatever holds it: the writer has a
        Definition and the reader a Dependency, and the name is all they share.
        """
        if source_location is None:
            source_location = self.load_git_remote_origin_url()

        parts = [locator.generate_id(source_location), export, target_name + ".json"]

        return os.path.join(*parts)

    def make_dep_manifest_subpath(self, source_location=None):
        """
        Where a project's export manifest sits under `conf`, as a path.

        Beside the directory holding the configurations, the way an export sits
        beside the directory holding its targets.
        """
        if source_location is None:
            source_location = self.load_git_remote_origin_url()

        return locator.generate_id(source_location) + ".json"

    def get_dep_conf_location(self, dep):
        return os.path.join(self.get_dep_build_location(dep), EXPORTS_DIRNAME)

    def get_dep_artifact_json(self, dep, export, target_name):
        return os.path.join(
            self.get_dep_conf_location(dep),
            self.make_dep_artifact_subpath(
                export=export,
                target_name=target_name,
                source_location=dep.get_source_location(),
            ),
        )

    def read_dep_export_manifest(self, dep):
        """Read what a dependency published about its exports, None where none."""
        return ExportManifest.read(
            os.path.join(
                self.get_dep_conf_location(dep),
                self.make_dep_manifest_subpath(
                    source_location=dep.get_source_location()
                ),
            )
        )

    def find_what_the_manifest_is_missing(self, dep, manifest):
        """
        Find what the manifest in cache is missing given what the project asks for.

        A (kind, name) pair, or None where the manifest holds all of it.
        """
        if manifest is None:
            return ("manifest", dep.get_display_name())

        for name in dep.imports:
            if name not in manifest.exports:
                return ("import", name)

        for target in dep.targets:
            if manifest.find_owning_export(target) is None:
                return ("target", target)

        return None

    def refuse_what_the_manifest_is_missing(self, dep, manifest, missing):
        """Refuse what `find_what_the_manifest_is_missing` found, naming it."""
        kind, name = missing

        if kind == "manifest":
            self.refuse_without_a_manifest(dep)
        elif kind == "import":
            self.refuse_unknown_imports(dep, manifest, [name])
        else:
            self.refuse_an_unknown_target(dep, manifest, name)

    def make_target_requests(self, dep, manifest):
        """
        Pair every target a dependency asks for with the export publishing it.

        The manifest must hold everything the declaration asks for by the time this
        function is called.
        """
        selected_exports = list(dep.imports)

        # Asking nothing is asking for the defaults the manifest holds.
        if dep.has_an_empty_selection():
            selected_exports = manifest.resolve_defaults() + selected_exports

        target_requests = [
            (export, target)
            for export in selected_exports
            for target in manifest.exports[export]
        ]

        for target in dep.targets:
            target_requests.append((manifest.find_owning_export(target), target))

        return helpers.filter_unique(target_requests)

    @staticmethod
    def refuse_several_targets_without_a_script(build_arguments):
        """
        Refuse a definition handing Waf more than the one target.

        Only a script can produce multiple targets for now.
        """
        if len(build_arguments.target) < 2:
            return

        raise RuntimeError(
            "Definition '{}' declares {} targets ({}) and no script, and Golem "
            "builds one target per definition. Declare a script producing "
            "them, or one definition per target.".format(
                build_arguments.name,
                len(build_arguments.target),
                ", ".join(build_arguments.config.targets),
            )
        )

    @staticmethod
    def refuse_without_a_manifest(dep):
        raise RuntimeError(
            "Error: run golem resolve first! {} published no export "
            "manifest".format(dep.get_display_name())
        )

    @staticmethod
    def refuse_unknown_imports(dep, manifest, unknown):
        raise RuntimeError(
            "Dependency '{}' imports {}, which {} does not export. "
            "Available exports: {}".format(
                dep.get_display_name(),
                ", ".join(unknown),
                dep.get_source_location(),
                ", ".join(manifest.exports) or "nothing",
            )
        )

    @staticmethod
    def refuse_an_unknown_target(dep, manifest, target):
        raise RuntimeError(
            "Dependency '{}' asks for target '{}', which no export of {} builds "
            "Available exports: {}".format(
                dep.get_display_name(),
                target,
                dep.get_source_location(),
                ", ".join(manifest.exports) or "nothing",
            )
        )

    def get_dep_artifact_json_list(self, dep, target_requests):
        return [
            self.get_dep_artifact_json(dep=dep, export=export, target_name=target)
            for export, target in target_requests
        ]

    @staticmethod
    def merge_dependency_requests(kept, folded):
        """
        Merge the folded dependency into the kept one.

        The merge is about adding what the folded dependency declares into the kept
        one.
        """
        # Two declarations of one dependency are two consumers. Their export selections
        # are kept, even if empty, and the build decides what to produce.
        kept.selections = kept.list_selections().merge(folded.list_selections())
        kept.imports = kept.selections.list_imports()
        kept.targets = kept.selections.list_targets()

        # A full clone serves a request for a shallow one, never the reverse.
        if not folded.shallow:
            kept.shallow = False

    def fold_transitive_dependencies(self, dependencies):
        """
        Fold a dependency's own dependencies to the project's.

        Dependencies have a unique identifier (source + revision + link-settings, for
        now) to help identify when they are reusable because meet the same
        requirements.

        Dependencies with the same identifier can be folded into one.

        Others are appended to the list.
        """
        for dependency in dependencies:
            dependency.dynamically_added = True

            identifier = Context.make_dependency_unique_identifier(dependency)
            kept = next(
                (
                    held
                    for held in self.project.deps
                    if Context.make_dependency_unique_identifier(held) == identifier
                ),
                None,
            )

            if kept is None:
                self.project.deps.append(dependency)
            else:
                Context.merge_dependency_requests(kept, dependency)

    def use_dep(self, config, dep):
        """
        Wire a dependency into a configuration, similarly to what Waf's `use` means.
        """
        dep_configs = self.read_dep_config_file_list(dep=dep)

        for dep_config in dep_configs:
            dependency_dependencies = dep_config.dependencies
            dependency_configuration = dep_config.configuration

            if config is not None:
                dependency_configuration.type = []
                dependency_configuration.isystems += dependency_configuration.includes
                dependency_configuration.includes = []
                dependency_configuration.licenses = []
                dependency_configuration.artifacts_dev = []
                dependency_configuration.artifacts_run = []

                config_targets = copy.deepcopy(config.targets)
                config.merge(self, [dependency_configuration])
                config.targets = config_targets

                if dependency_dependencies is not None:
                    self.fold_transitive_dependencies(dependency_dependencies)

            if not self.context.options.no_copy_artifacts and self.deps_build:
                for artifact_binary in dependency_configuration.artifacts:
                    if not os.path.exists(artifact_binary.absolute_path):
                        continue
                    if artifact_binary.type not in ["library", "program"]:
                        continue
                    artifact_path_dir = os.path.dirname(artifact_binary.path)
                    dest_dir = os.path.join(self.make_out_path(), artifact_path_dir)
                    helpers.copy_file_if_recent(
                        source_path=artifact_binary.absolute_path,
                        destination_directory=dest_dir,
                        callback=lambda filename: print(
                            "Copy binary {}".format(filename)
                        ),
                    )

            if not self.context.options.no_copy_licenses and self.deps_build:
                for artifact_license in dependency_configuration.artifacts:
                    if artifact_license.type != "license":
                        continue
                    dep_id = self.find_dependency_id(artifact_license.location)
                    helpers.copy_file_if_recent(
                        source_path=artifact_license.absolute_path,
                        destination_directory=self.make_output_path(
                            os.path.join("licenses", dep_id)
                        ),
                        callback=lambda filename: print(
                            "Copy license {}".format(os.path.join(dep_id, filename))
                        ),
                    )

    def find_dependency_id(self, path):
        common_path = None

        for cache_dir in self.cache_configuration.locations:
            try:
                common_path = os.path.commonpath(
                    [os.path.realpath(path), os.path.realpath(cache_dir.location)]
                )
            except Exception:
                common_path = None
            if common_path != os.path.realpath(cache_dir.location):
                common_path = None
            else:
                break

        if not common_path:
            raise RuntimeError(
                "Can't find path in any cache directories {}".format(
                    os.path.realpath(path)
                )
            )

        new_path = Path(os.path.relpath(path=os.path.realpath(path), start=common_path))
        return new_path.parts[0]

    def list_dep_binary_artifacts(self, config, dep):
        artifacts_list = []
        dep_path_build = self.get_dep_artifact_location(dep)
        expected_files = self.get_expected_files(
            config, dep, True, only_binaries=True, allow_executable=True, only_dlls=True
        )
        for file in expected_files:
            dep_path_build = os.path.abspath(dep_path_build)
            src_file_path = os.path.join(dep_path_build, file)
            artifacts_list.append(
                Artifact(os.path.abspath(src_file_path), file, dep_path_build)
            )
            if self.is_linux() and file.endswith(".so"):
                src_file_path_glob = glob.glob(src_file_path + ".*")
                for other_file_path in src_file_path_glob:
                    abspath = os.path.abspath(other_file_path)
                    relpath = os.path.relpath(other_file_path, dep_path_build)
                    artifacts_list.append(Artifact(abspath, relpath, dep_path_build))
        return artifacts_list

    def list_target_binary_artifacts(self, config, target):
        artifacts_list = []
        path_build = helpers.make_directory(self.make_out_path())
        expected_files = self.make_artifacts_from_context(
            config, target, allow_executable=True, only_dlls=True
        )
        for file in expected_files:
            path_build = os.path.abspath(path_build)
            src_file_path = os.path.join(path_build, file)
            artifacts_list.append(
                Artifact(os.path.abspath(src_file_path), file, path_build)
            )
            if self.is_linux() and file.endswith(".so"):
                src_file_path_glob = glob.glob(src_file_path + ".*")
                for other_file_path in src_file_path_glob:
                    abspath = os.path.abspath(other_file_path)
                    relpath = os.path.relpath(other_file_path, path_build)
                    artifacts_list.append(Artifact(abspath, relpath, path_build))
        return artifacts_list

    def record_dependency_content(self, dep, cached_dep):
        """
        Record the digest of the dependency's content, when no revision.

        Empty digest if there is already a revision.
        """
        manager = get_dependency_manager(self.cache_configuration)

        dep.resolved = dep.resolved.settle_content(
            manager.read_fetched(cached_dep).content
        )

    def record_dependency_recipe(self, dep, cached_dep):
        """
        Record which recipes serve a dependency, in what it resolved to.

        Raise when there is no project file and no recipe, because a successful resolve
        must mean everything needed to build is in hand.
        """
        # Only a resolve makes the cookbooks available.
        if not self.deps_resolve:
            return

        # A dependency holding its own project file needs no recipe.
        if project_file.holds_a_project(cached_dep.source_path):
            return

        # Quietly: the sub-invocation about to run announces the recipe it uses.
        recipe = RecipeResolver(self.cached_cookbooks).resolve(
            dep.resolved.identity, report=False
        )

        dep.resolved = dep.resolved.settle_recipe(recipe)

    def write_dep_selections(self, dep) -> str:
        """
        Write what the consumers of a dependency selected out of it, and return the
        path.

        One file per build entry invoked, under this project's build directory, named
        after the entry (see `export_selection_record`).
        """
        path = self.make_golem_path(
            os.path.join(
                export_selection_record.SELECTIONS_DIRNAME,
                self.make_requested_build_for(dep).id + ".json",
            )
        )
        dep.list_selections().write(path)

        return path

    def run_dep_command(self, dep, command):
        """
        Run golem on a dependency, with its resource root locked throughout.
        """
        manager = get_dependency_manager(self.cache_configuration)

        with manager.lock_resource(manager.get_cached_resource(dep)):
            self.run_dep_invocation(dep, command, manager)

    def should_the_source_be_refreshed(self, dep, command) -> bool:
        """
        Should the dependency's source be refreshed?

        A source always needs a refresh before a build, because it can be left dirty
        by a previous build.

        But copied directories are a special case. They cannot be refreshed before a
        build, because this requires access to their origin, which only a resolve can
        do. And since they aren't repositories, they have no revision. Therefore,
        they always need a refresh at resolve time in case they are out of date.
        """
        if dep.resolved.kind == source.SOURCE_TYPE_DIRECTORY:
            return command == "resolve"

        return command == "build"

    def run_dep_invocation(self, dep, command, manager):

        should_refresh = self.should_the_source_be_refreshed(dep, command)
        if command == "resolve":
            Logs.info(
                "Resolving {} ({})...".format(dep.get_display_name(), dep.version)
            )
        elif command == "build":
            Logs.info("Building {} ({})...".format(dep.get_display_name(), dep.version))
        else:
            Logs.info(
                "Running {} on {} ({})...".format(
                    command, dep.get_display_name(), dep.version
                )
            )

        cached_dep = manager.install(dep, refresh=should_refresh)
        repo_path = cached_dep.source_path
        self.record_dependency_content(dep, cached_dep)
        self.record_dependency_recipe(dep, cached_dep)

        if command == "resolve":
            build_path = os.path.join(
                self.get_resolve_directory(), self.make_requested_build_for(dep).id
            )
        else:
            build_path = self.get_dep_build_location(dep)

        path_options = [
            "--project-dir={}".format(repo_path),
            "--build-dir={}".format(build_path),
        ]

        configure_options = path_options + [
            "--selections={}".format(self.write_dep_selections(dep)),
            "--no-copy-artifacts",
            "--no-copy-licenses",
            "--no-cookbooks-fetch",
            "--runtime-link={}".format(self.runtime_link(dep)),
            "--runtime-variant={}".format(self.runtime_variant(dep)),
            "--link={}".format(self.link(dep)),
            # What the child is asked to build for. Its configure confirms
            # it against its own compiler, as any request.
            "--arch={}".format(self.get_arch()),
            # What this build found, which the child is expected to find too:
            # its resolve trusts these, its configure checks them.
            "--resolved-compiler={}".format(self.compiler()),
            "--resolved-arch={}".format(self.get_arch()),
            "--variant={}".format(
                self.context.options.variant if not dep.variant else dep.variant[0]
            ),
            "--export",
        ]

        # The overrides are already in one file here, layered from the overlays or not,
        # and their sources are resolved. So the sub-build has nothing left to resolve.
        configure_options.append(
            "{}={}".format(
                settings.get_setting("overrides.configuration").option_flag,
                self.resolved_overrides,
            )
        )

        # The sub-build must reach the same caches with the same layout, so every
        # cache setting is forwarded as the flag the settings themselves spell.
        for name in cache_configuration.CACHE_SETTINGS:
            configure_options += self.get_settings().make_flag(name)

        # A cookbook passed on the command line would not reach the sub-build
        # otherwise, where an environment variable or a stored key would.
        configure_options += self.get_settings().make_flag("GOLEM_COOKBOOKS_LOCATIONS")

        if (
            hasattr(self.context.options, "check_c_compiler")
            and self.context.options.check_c_compiler
        ):
            configure_options += [
                "--check-c-compiler={}".format(self.context.options.check_c_compiler)
            ]

        if (
            hasattr(self.context.options, "check_cxx_compiler")
            and self.context.options.check_c_compiler
        ):
            configure_options += [
                "--check-cxx-compiler={}".format(
                    self.context.options.check_cxx_compiler
                )
            ]

        if (
            hasattr(self.context.options, "msvc_version")
            and self.context.options.msvc_version
        ):
            configure_options += [
                "--msvc_version={}".format(self.context.options.msvc_version)
            ]

        if (
            hasattr(self.context.options, "msvc_targets")
            and self.context.options.msvc_targets
        ):
            configure_options += [
                "--msvc_targets={}".format(self.context.options.msvc_targets)
            ]

        if hasattr(self.context.options, "no_msvc_lazy"):
            configure_options += [
                "--no-msvc-lazy={}".format(self.context.options.no_msvc_lazy)
            ]

        # Child dependencies cannot always rely on Git to know what the reference is:
        # - a shallow clone has no tag
        # - a build script can leave the source dirty
        configure_options.append(
            "--resolved-reference={}".format(dep.resolved.version.reference)
        )

        command_options = path_options + []

        export_options = path_options + []

        # A resolve runs before the configure and reads no c4che.
        if command == "resolve":
            command_options = configure_options + [
                "--pending-lock={}".format(self.get_dependency_pending_lock_path(dep))
            ]
            if self.get_only_update_dependencies_regex():
                command_options += [
                    "--only-update-dependencies-regex={}".format(
                        self.get_only_update_dependencies_regex()
                    ),
                    "--previous-lock={}".format(self.get_previous_lock_path()),
                ]
        else:
            helpers.run_task(
                helpers.make_golem_command("configure") + configure_options,
                cwd=repo_path,
            )

        helpers.run_task(
            helpers.make_golem_command(command) + command_options, cwd=repo_path
        )

        if command == "build":
            helpers.run_task(
                helpers.make_golem_command("export") + export_options,
                cwd=repo_path,
                stdout=subprocess.DEVNULL,
            )

    def read_dep_config_file_list(self, dep, target_requests=None):
        """
        Read one exported configuration per artifact a dependency asks for.
        """
        if target_requests is None:
            target_requests = self.make_target_requests(
                dep, self.read_dep_export_manifest(dep)
            )

        config_files = []

        for export, target in target_requests:
            json_path = self.get_dep_artifact_json(
                dep=dep, export=export, target_name=target
            )
            if not os.path.exists(json_path):
                raise RuntimeError("Can't read file {}".format(json_path))
            config_files.append(
                ExportedConfiguration.load_file(path=json_path, context=self)
            )

        return config_files

    def read_dep_configs_list(self, dep, target_requests=None):
        return [
            config_file.configuration
            for config_file in self.read_dep_config_file_list(
                dep=dep, target_requests=target_requests
            )
        ]

    def make_target_name_from_context(self, config, target):

        if config.targets:
            return config.targets
        else:
            target_name = target.name + self.variant_suffix()

            if target.type_unique == "library":
                if self.is_windows():
                    target_name = Context.make_windows_target_name(target_name)

            return [target_name]

    @staticmethod
    def make_windows_target_name(target_name):
        return os.path.join(os.path.dirname(target_name), os.path.basename(target_name))

    def make_target_from_context(
        self, config, target, allow_executable=False, only_dlls=False
    ):
        target_name = self.make_target_name_from_context(config, target)
        is_program = config.type_unique == "program"
        if not self.is_windows() and not is_program:
            target_name = [Context.make_windows_target_name(t) for t in target_name]

        result = list()
        for filename in target_name:
            for suffix in self.artifact_suffix(config):
                if (suffix != ".dll" or not config.dlls) and not is_program:
                    result.append(filename + suffix)
        if ".dll" in self.artifact_suffix(config) and config.dlls:
            result += [dll + ".dll" for dll in config.dlls]

        for filename in config.static_targets:
            for suffix in self.artifact_suffix_mode(config=config, is_shared=False):
                if not self.is_windows() and not is_program:
                    filename = Context.make_windows_target_name(filename)
                result.append(filename + suffix)
        for filename in config.shared_targets:
            for suffix in self.artifact_suffix_mode(config=config, is_shared=True):
                if not self.is_windows() and not is_program:
                    filename = Context.make_windows_target_name(filename)
                if suffix != ".dll" or not config.dlls:
                    result.append(filename + suffix)

        if allow_executable and is_program:
            for filename in target_name:
                for suffix in self.artifact_suffix(config):
                    result.append(filename + suffix)

        if only_dlls:
            result = [r for r in result if os.path.splitext(r)[1] != "lib"]
        return result

    @staticmethod
    def default_target_decorator(target_name, config, context):
        target_name = target_name + context.variant_suffix()

        if config.type_unique == "library" and context.is_windows():
            target_name = Context.make_windows_target_name(target_name)

        return target_name

    def make_decorated_target_from_context(self, config, target_name):

        decorated_target_path = os.path.dirname(target_name)
        decorated_target_base = os.path.basename(target_name)

        target_decorators = (
            config.target_decorators
            if config.target_decorators
            else [Context.default_target_decorator]
        )
        for target_decorator in target_decorators:
            decorated_target_base = target_decorator(
                decorated_target_base, config, self
            )

        return os.path.join(decorated_target_path, decorated_target_base)

    def make_decorated_target_list_from_context(self, config, target_names):

        return [
            self.make_decorated_target_from_context(
                config=config, target_name=target_name
            )
            for target_name in target_names
        ]

    def list_target_names_from_context(self, config, target):
        return config.targets if config.targets else [target.name]

    def get_target_names_from_context(self, config, target):
        if config.header_only:
            return []
        return self.list_target_names_from_context(config, target)

    def make_decorated_targets_from_context(self, config, target):

        targets = self.get_target_names_from_context(config, target)

        decorated_targets = []

        for target_name in targets:
            decorated_targets.append(
                self.make_decorated_target_from_context(config, target_name)
            )

        return decorated_targets

    def make_module_index_path(self, path, decorated_target):
        return os.path.join(path, decorated_target + ".modules.json")

    def find_module_index_artifacts(self, decorated_target):
        """
        Find the module index of a target, empty where the build wrote none.

        Waf writes a module index from the modmap task of a target holding module
        interfaces, and deletes it where there is none (see `clean_up_module_index`).
        """
        module_index = self.make_module_index_path(
            os.path.dirname(decorated_target), os.path.basename(decorated_target)
        )

        if not os.path.exists(module_index):
            return []

        return [module_index]

    @staticmethod
    def default_artifacts_generator(decorated_target, config, context):
        artifacts = []
        for suffix in context.artifact_suffix(config):
            artifact = context.artifact_prefix(config) + decorated_target + suffix
            artifacts.append(artifact)
        return artifacts

    @staticmethod
    def internal_artifacts_generator(decorated_target, config, context):
        artifacts = []
        for suffix in context.artifact_suffix(config):
            artifact = context.artifact_prefix(config) + decorated_target + suffix
            artifacts.append(artifact)
            if suffix == ".so":
                artifacts.append(artifact + "." + str(context.version.major))
                artifacts.append(artifact + "." + context.version.semver_short)
        return artifacts

    def make_binary_artifact_from_context(
        self,
        config,
        decorated_target,
        enable_dev_libs=True,
        enable_run_libs=True,
        enable_exes=True,
    ):

        decorated_target_path = os.path.dirname(decorated_target)
        decorated_target_base = os.path.basename(decorated_target)

        if not enable_exes and config.type_unique == "program":
            return []

        if config.type_unique == "library" and config.header_only:
            return []

        if not enable_run_libs and not enable_dev_libs:
            return []

        artifacts = []
        artifacts_generators = []

        if config.artifacts_generators:
            artifacts_generators = config.artifacts_generators
        elif config.scripts:
            artifacts_generators = [Context.default_artifacts_generator]
        else:
            artifacts_generators = [Context.internal_artifacts_generator]

        for artifact_generator in artifacts_generators:
            artifacts += [
                os.path.join(decorated_target_path, result)
                for result in artifact_generator(decorated_target_base, config, self)
            ]

        if not enable_dev_libs:
            filtered_artifacts = []
            for artifact in artifacts:
                extension = os.path.splitext(artifact)[1]
                if not extension or extension not in [".a", ".lib", ".pdb"]:
                    filtered_artifacts.append(artifact)
            artifacts = filtered_artifacts.copy()
        if not enable_run_libs:
            filtered_artifacts = []
            for artifact in artifacts:
                extension = os.path.splitext(artifact)[1]
                if not extension or extension not in [".dll"]:
                    filtered_artifacts.append(artifact)
            artifacts = filtered_artifacts.copy()

        return artifacts

    def make_binary_artifacts_from_context(
        self,
        config,
        target,
        enable_dev_libs=True,
        enable_run_libs=True,
        enable_exes=True,
    ):

        decorated_targets = self.make_decorated_targets_from_context(config, target)

        artifacts = []

        for decorated_target in decorated_targets:
            artifacts += self.make_binary_artifact_from_context(
                config=config,
                decorated_target=decorated_target,
                enable_dev_libs=enable_dev_libs,
                enable_run_libs=enable_run_libs,
                enable_exes=enable_exes,
            )

        return artifacts

    def make_artifacts_from_context(
        self, config, target, allow_executable=False, only_dlls=False
    ):
        return self.make_binary_artifacts_from_context(
            config=config,
            target=target,
            enable_dev_libs=not only_dlls,
            enable_run_libs=True,
            enable_exes=allow_executable,
        )

    def get_expected_artifacts(self, dep):

        dep_configs = self.read_dep_configs_list(dep=dep)
        artifacts = []
        for config in dep_configs:
            if not config:
                return None
            for artifact in config.artifacts:
                if artifact.absolute_path not in artifacts:
                    artifacts.append(artifact.absolute_path)
        return artifacts

    def get_expected_files(
        self,
        config,
        dep,
        has_artifacts,
        only_binaries=False,
        allow_executable=False,
        only_dlls=False,
    ):

        expected_files = []

        target_requests = self.make_target_requests(
            dep, self.read_dep_export_manifest(dep)
        )
        dep_configs_list = self.read_dep_configs_list(
            dep=dep, target_requests=target_requests
        )

        for (export, target), dep_configs in zip(target_requests, dep_configs_list):
            if not only_binaries:
                json_file_path = self.get_dep_artifact_json(
                    dep=dep, export=export, target_name=target
                )
                expected_files.append(json_file_path)

            if not has_artifacts:
                return expected_files

            if dep_configs is None or dep_configs.header_only:
                return expected_files

            if not target in dep_configs.targets:
                raise RuntimeError("Cannot find target: " + target)

            config = dep.merge_copy(self, [dep_configs])

            artifacts = dep_configs.artifacts_run
            for a in artifacts:
                if a not in expected_files:
                    expected_files.append(a)

            artifacts = dep_configs.artifacts_dev
            for a in artifacts:
                if a not in expected_files:
                    expected_files.append(a)

        return expected_files

    def has_artifacts(self, command):
        return command in ["build", "export"]

    def dep_command(self, config, dep, command):
        """
        Make the build of a dependency ready, then use it.

        Only the command "build" builds what is missing. Any other refuses a dependency
        whose export is missing.
        """
        self.make_dep_build_ready(dep, command)
        self.use_dep(config, dep)

    def make_dep_build_ready(self, dep, command) -> None:
        """Build the dependency if something is missing and needed."""
        cached_dep = self.get_dep_cached_resource(dep)
        self.refuse_a_dirty_source(dep, cached_dep)

        # Ensuring ahead of the sub-invocation if something is missing.
        readiness = self.read_build_readiness(dep, command)

        if readiness.missing and not readiness.needs_building:
            # Tell the user what's missing.
            if readiness.missing_from_manifest is not None:
                self.refuse_what_the_manifest_is_missing(
                    dep, readiness.manifest, readiness.missing_from_manifest
                )
            raise RuntimeError(
                "Error: run golem resolve first! Can't find {}".format(
                    readiness.missing
                )
            )

        if readiness.needs_building and self.was_built_already(dep):
            # Don't build a dependency found already built in this process.
            readiness = replace(readiness, needs_building=False)

        if readiness.needs_building:
            if readiness.missing_artifacts:
                Logs.warn(
                    "Missing artifacts: {} requires {}".format(
                        dep.get_display_name(), readiness.missing_artifacts
                    )
                )
            if cached_dep.is_read_only:
                raise RuntimeError(
                    "Cannot find artifacts {} for {} from the read-only cache location {}".format(
                        readiness.missing_artifacts,
                        dep.get_display_name(),
                        cached_dep.cache_root,
                    )
                )

            manager = get_dependency_manager(self.cache_configuration)
            with manager.lock_resource(cached_dep):
                # Read again now that the root is locked: another golem may have
                # built what this one waited for, and then there is nothing to do
                # but read it.
                if self.read_build_readiness(dep, command).needs_building:
                    self.write_resolution_record(dep, self.get_dep_build_location(dep))
                    self.run_dep_command(dep, command)
            self.record_the_built_selections(dep)

    def record_the_built_selections(self, dep) -> None:
        """Record the selections a build of this entry covered."""
        entry_id = self.make_requested_build_for(dep).id
        covered = self.deps_built.get(entry_id)
        selections = dep.list_selections()
        self.deps_built[entry_id] = (
            selections if covered is None else covered.merge(selections)
        )

    def was_built_already(self, dep) -> bool:
        """
        Whether every selection this dependency carries is already built.

        A build invocation is meant to run once, and only if something is missing. It
        runs with every selection the consumers made of it.
        """
        covered = self.deps_built.get(self.make_requested_build_for(dep).id)

        return covered is not None and covered.covers(dep.list_selections())

    def refuse_a_dirty_source(self, dep, cached_dep) -> None:
        """
        Refuse a copied source that no longer holds what was copied into it.

        It is refused because a dirty source can't be trusted, and restoring it means
        copying the origin again, which only a resolve does.
        """
        if dep.resolved.kind != source.SOURCE_TYPE_DIRECTORY:
            return

        if not directory_fetcher.was_dirtied(cached_dep.source_path):
            return

        raise RuntimeError(
            "The copied source of {} was written into since it was copied.\n"
            "Hint: only a resolve copies a directory. Run golem resolve.".format(
                dep.get_display_name()
            )
        )

    def read_build_readiness(self, dep, command):
        """
        Read how ready a dependency's build directory is for the request at hand.
        """
        manifest = self.read_dep_export_manifest(dep)
        missing_from_manifest = self.find_what_the_manifest_is_missing(dep, manifest)

        missing = None

        if missing_from_manifest is not None:
            missing = "an export manifest for {}".format(dep.get_display_name())
        else:
            for json_path in self.get_dep_artifact_json_list(
                dep, self.make_target_requests(dep, manifest)
            ):
                if not os.path.exists(json_path):
                    missing = json_path
                    break

        all_json_paths_exists = missing is None

        are_headers_available = os.path.exists(self.get_dep_include_location(dep))

        missing_artifacts = []
        are_artifacts_availables = True

        if all_json_paths_exists:
            expected_files = self.get_expected_artifacts(dep=dep)
            for path in expected_files:
                if not os.path.exists(path):
                    are_artifacts_availables = False
                    missing_artifacts.append(path)
        else:
            are_artifacts_availables = False

        return BuildReadiness(
            manifest=manifest,
            missing_from_manifest=missing_from_manifest,
            missing=missing,
            missing_artifacts=missing_artifacts,
            needs_building=command == "build"
            and (not are_headers_available or not are_artifacts_availables),
        )

    def resolve_subtree(self, dep):
        """
        Resolve the subtree of a dependency, and complete its entry in the working
        lock.

        To do so, a resolve is run on the dependency, from a pending lock made for it.
        What the dependency resolved in its own complete lock is read back to merge it
        into the working lock.
        """
        entry_id = self.make_requested_build_for(dep).id
        if not self.working_lock.entry(entry_id).state:
            # State is complete, nothing to do
            return

        # Hand down a pending lock made for the dependency, and run its resolve.

        Lockfile(locks=[self.working_lock.make_pending_lock(entry_id)]).write(
            self.get_dependency_pending_lock_path(dep), is_pending=True
        )
        self.run_dep_command(dep, "resolve")

        # Read the complete lock the dependency made.

        path = self.get_dependency_lock_path(dep)
        if not os.path.isfile(path):
            raise RuntimeError(
                "{} resolved and left no lock at {}".format(
                    dep.get_display_name(), path
                )
            )
        dependency_lock = Lockfile.read(path).locks[0]

        # Merge the subtree of the dependency.

        self.working_lock.merge(dependency_lock)

        # Merge what the overrides changed in the subtree.

        self.get_overrides_record().merge(
            self.make_dependency_resolution_store(dep).read_overrides_record()
        )

        # Make the complete entry of the dependency itself.

        dependency_entry = self.make_lock_entry(
            dep,
            dependencies=dependency_lock.dependencies,
            conditioned_on=sorted(dependency_lock.resolved_for.keys()),
        )

        # Merge the complete entry of the dependency in the working lock.

        self.working_lock.merge_entry(dependency_entry)

    def get_build_path(self):
        return self.make_golem_path("obj")

    def make_golem_path(self, path):
        return os.path.join(os.getcwd(), path)

    def make_build_path(self, path):
        return os.path.realpath(os.path.join(self.get_build_path(), path))

    def make_target_out(self):
        # `bin/` under the build directory
        return os.path.join("..", "..", "bin")

    def make_out_path(self):
        return self.make_build_path(self.make_target_out())

    def make_output_path(self, path):
        return self.make_build_path(os.path.join("..", "..", path))

    def get_output_path(self):
        return self.make_output_path(".")

    def recursively_link_dependencies(self, config):
        def callback(config, dep):
            dep.build(self, config)

        self.recursively_apply_to_deps(config, callback)

    def recursively_apply_to_deps(self, config, callback):
        # `deps_linked` is local to this call, because each caller walks a different
        # configuration (one per task, one per target, etc.) and `dep_command` ends
        # in `use_dep(config, dep)`, which merges the dependency's exported
        # configuration into the `config` passed as argument.
        #
        # This indeed makes it so that a dependency is walked twice when used by two
        # tasks. But this doesn't cause much harm, since a build finds the headers
        # and the artifacts in place and skips.
        #
        # And the resolve step isn't using this piece anyway.
        #
        # So, only the checking repeats, but it's not worth deduping for now.
        deps_linked = []
        deps_count = 0
        while len(self.project.deps) != deps_count:
            deps_count = len(self.project.deps)
            for reference in config.deps:
                dep = self.find_dependency(reference)
                if dep is None or dep in deps_linked:
                    continue
                callback(config, dep)
                deps_linked.append(dep)

    def gather_build_arguments(self, task, targets_to_process, config):

        config = config.copy()

        decorated_targets = self.make_decorated_target_list_from_context(
            config=config, target_names=targets_to_process
        )

        context_tasks_added = False

        wfeatures = []

        if self.is_qt5_used(config) and "qt5" not in config.wfeatures:
            wfeatures.append("qt5")

        if self.is_qt6_used(config) and "qt6" not in config.wfeatures:
            wfeatures.append("qt6")

        filtered_wfeatures = helpers.filter_unique(config.wfeatures + wfeatures)
        is_qt_on = self.is_qt_enabled(config)

        project_qt = self.is_qt_enabled(config)

        if self.is_debug() and self.is_windows():
            for i, feature in enumerate(config.features):
                if feature.startswith("QT5"):
                    config.features[i] += "D"

        listinclude = self.list_include(config.includes, self.get_project_dir())
        qrc_sources = self.list_qt_qrc(config.source)

        listsource = []
        if project_qt:
            listsource += (
                self.list_source(config.source)
                + qrc_sources
                + self.list_qt_ui(config.source)
            )
        else:
            listsource += self.list_source(config.source)

        moc_candidates = []
        if project_qt:
            moc_candidates += self.list_moc(config.moc)

        qmldir_template_files = self.list_template(config.source)
        for path in qmldir_template_files:
            if os.path.basename(path.abspath()) == "qmldir.template":
                qmldir_template_path = path
                qmldir_path = self.context.root.find_or_declare(
                    os.path.join(os.path.dirname(path.abspath()), "qmldir")
                )

                if str(qmldir_template_path) in self.context_tasks:
                    continue

                Logs.debug(
                    "Generating {} from {}".format(qmldir_path, qmldir_template_path)
                )

                self.context(
                    name=qmldir_path,
                    features="subst",
                    source=qmldir_template_path,
                    target=qmldir_path,
                    PLUGIN_NAME=str(decorated_targets[0]),
                )

                self.context_tasks.append(str(qmldir_template_path))
                context_tasks_added = True

        listmoc = []
        for moc_candidate in moc_candidates:
            with open(str(moc_candidate), "r") as file:
                for line in file:
                    if re.search("Q_OBJECT", line):
                        listmoc.append(moc_candidate)

        version_short = None
        version_source = []
        version = self.version
        version_short = version.semver_short
        templates_to_process = []
        if task.version_template is not None:
            templates_to_process += task.version_template
        if task.templates is not None:
            templates_to_process += task.templates
        for template_to_process in templates_to_process:
            if isinstance(template_to_process, str):
                template_to_process = Template(source=template_to_process)
            version_template_src = self.context.root.find_node(
                self.make_project_path(template_to_process.source)
            )

            if template_to_process.target is not None:
                filename = template_to_process.target
                version_template_dst = self.context.root.find_or_declare(
                    os.path.join(self.make_out_path(), template_to_process.target)
                )
            else:
                filename, filename_ext = os.path.splitext(
                    os.path.basename(template_to_process.source)
                )
                if filename_ext not in [".template", ".in"]:
                    filename = os.path.basename(template_to_process.source) + ".cpp"
                version_template_dst = self.context.root.find_or_declare(
                    self.make_build_path(filename)
                )

            if str(version_template_src) in self.context_tasks:
                continue

            Logs.debug(
                "Generating {} from {}".format(
                    str(version_template_dst), str(version_template_src)
                )
            )

            def escape_string_for_macro_names(value):
                return re.sub("[^0-9a-zA-Z]+", "_", value)

            _, _, target_artifact_basename = self.make_target_artifact(
                config=config, decorated_target=decorated_targets[0]
            )

            self.context(
                name=version_template_dst,
                features="subst",
                source=version_template_src,
                target=version_template_dst,
                VERSION_SEMVER=str(version.semver),
                VERSION_SEMVER_LONG=str(version.semver),
                VERSION_SEMVER_SHORT=str(version.semver_short),
                VERSION_SEMVER_MAJOR=str(version.major),
                VERSION_MAJOR=str(version.major),
                VERSION_SEMVER_MINOR=str(version.minor),
                VERSION_MINOR=str(version.minor),
                VERSION_SEMVER_PATCH=str(version.patch),
                VERSION_PATCH=str(version.patch),
                VERSION_SEMVER_PRERELEASE=str(version.prerelease),
                VERSION_PRERELEASE=str(version.prerelease),
                VERSION_SEMVER_BUILDMETADATA=str(version.buildmetadata),
                VERSION_BUILDMETADATA=str(version.buildmetadata),
                VERSION_BUILD_NUMBER=str(self.get_build_number(default=0)),
                VERSION=str(version.gitlong_semver),
                VERSION_GIT_DESCRIBE_LONG=str(version.gitlong),
                VERSION_LONG=str(version.gitlong),
                VERSION_GIT_DESCRIBE_SHORT=str(version.gitshort),
                VERSION_GIT_TAG=str(version.gitshort),
                VERSION_SHORT=str(version.gitshort),
                VERSION_GIT_REVISION=str(version.githash),
                VERSION_REVISION=str(version.githash),
                VERSION_HASH=str(version.githash),
                VERSION_GIT_MESSAGE=str(version.gitmessage),
                VERSION_MESSAGE=str(version.gitmessage),
                VERSION_GIT_BRANCH=str(version.gitbranch),
                VERSION_GIT_BRANCH_MACRO=escape_string_for_macro_names(
                    str(version.gitbranch)
                ),
                VERSION_BRANCH=str(version.gitbranch),
                VERSION_BRANCH_MACRO=escape_string_for_macro_names(
                    str(version.gitbranch)
                ),
                GOLEM_TMPL_VERSION_HASH=str(version.githash),
                GOLEM_TMPL_VERSION_REVISION=str(version.githash),
                GOLEM_TMPL_VERSION_MESSAGE=str(version.gitmessage),
                GOLEM_TMPL_VERSION_BUILD_NUMBER=str(self.get_build_number(default=0)),
                GOLEM_TMPL_VERSION_SEMVER=str(version.semver),
                GOLEM_TMPL_VERSION_SEMVER_LONG=str(version.semver),
                GOLEM_TMPL_VERSION_SEMVER_SHORT=str(version.semver_short),
                GOLEM_TMPL_VERSION_SEMVER_MAJOR=str(version.major),
                GOLEM_TMPL_VERSION_SEMVER_MINOR=str(version.minor),
                GOLEM_TMPL_VERSION_SEMVER_PATCH=str(version.patch),
                GOLEM_TMPL_VERSION_SEMVER_PRERELEASE=str(version.prerelease),
                GOLEM_TMPL_VERSION_SEMVER_BUILDMETADATA=str(version.buildmetadata),
                GOLEM_TMPL_VERSION=str(version.gitlong_semver),
                GOLEM_TMPL_VERSION_SHORT=str(version.gitshort),
                GOLEM_TMPL_VERSION_LONG=str(version.gitlong),
                GOLEM_TMPL_VERSION_MAJOR=str(version.major),
                GOLEM_TMPL_VERSION_MINOR=str(version.minor),
                GOLEM_TMPL_VERSION_PATCH=str(version.patch),
                GOLEM_TMPL_VERSION_PRERELEASE=str(version.prerelease),
                GOLEM_TMPL_VERSION_BUILDMETADATA=str(version.buildmetadata),
                GOLEM_TMPL_VERSION_GIT_DESCRIBE_SHORT=str(version.gitshort),
                GOLEM_TMPL_VERSION_GIT_DESCRIBE_LONG=str(version.gitlong),
                GOLEM_TMPL_VERSION_GIT_TAG=str(version.gitshort),
                GOLEM_TMPL_VERSION_GIT_REVISION=str(version.githash),
                GOLEM_TMPL_VERSION_GIT_MESSAGE=str(version.gitmessage),
                GOLEM_TMPL_VERSION_GIT_BRANCH=str(version.gitbranch),
                GOLEM_TMPL_VERSION_GIT_BRANCH_MACRO=escape_string_for_macro_names(
                    str(version.gitbranch)
                ),
                GOLEM_TMPL_VERSION_BRANCH=str(version.gitbranch),
                GOLEM_TMPL_VERSION_BRANCH_MACRO=escape_string_for_macro_names(
                    str(version.gitbranch)
                ),
                GOLEM_TMPL_DATE_UTC_ISO8601=datetime.now()
                .replace(microsecond=0)
                .isoformat()
                + "Z",
                GOLEM_TMPL_PLATFORM=self.osname(),
                GOLEM_TMPL_RUNTIME=self.get_build_runtime(),
                GOLEM_TMPL_RUNTIME_VERSION=self.get_build_runtime_version(),
                GOLEM_TMPL_RUNTIME_VERSION_SEMVER=self.get_build_runtime_version_semver(),
                GOLEM_TMPL_ARCHITECTURE=self.get_arch(),
                GOLEM_TMPL_TARGET_ARTIFACT_BASENAME=target_artifact_basename,
            )
            filename, filename_ext = os.path.splitext(filename)

            include_path = None
            source_extensions = [
                ".cxx",
                ".cpp",
                ".c++",
                ".c",
                ".cc",
                ".C",
                ".ixx",
                ".cppm",
                ".cxxm",
                ".cpp2",
            ]
            header_extensions = [".hpp", ".h", ".hxx", ".hh"]

            is_build_default = template_to_process.build is None
            is_build_enabled = template_to_process.build == True
            is_extension_matching = filename_ext in (
                source_extensions + header_extensions
            )

            is_build_scenario_default = is_build_default or (
                is_build_enabled and is_extension_matching
            )
            is_build_scenario_build_only = (
                is_build_enabled and not is_extension_matching
            )

            if is_build_scenario_default:
                if filename_ext in source_extensions:
                    version_source.append(version_template_dst)
                elif filename_ext in header_extensions:
                    include_path = self.make_build_path(".")
            elif is_build_scenario_build_only:
                version_source.append(version_template_dst)

            if include_path is not None and include_path not in listinclude:
                listinclude.append(include_path)

            self.context_tasks.append(str(version_template_src))
            context_tasks_added = True

        if context_tasks_added:
            self.context.add_group()

        env_isystems = self.context.env.ISYSTEMS.copy()
        for key in list(self.context.env.keys()):
            if key.startswith("ISYSTEMS_"):
                for path in self.context.env[key]:
                    env_isystems.append(str(path))

        isystems = []
        for key in list(self.context.env.keys()):
            if (
                key.startswith("INCLUDES_")
                and not key.startswith("INCLUDES_QT5")
                and not key.startswith("INCLUDES_QT6")
            ):
                for path in self.context.env[key]:
                    if path.startswith("/usr"):
                        isystems.append(str(Path(str(path))))

        config_all_use = helpers.filter_unique(config.use + config.features)
        for config_use in config_all_use:
            if config_use.startswith("QT5") or config_use.startswith("QT6"):
                for key in list(self.context.env.keys()):
                    if (
                        key.startswith("INCLUDES_QT5") or key.startswith("INCLUDES_QT6")
                    ) and config_use in key:
                        for path in self.context.env[key]:
                            isystems.append(str(Path(str(path))))

        if self.is_windows():
            version_short = None

        target_type = config.type

        target_cxxflags = (
            config.program_cxxflags
            if target_type == "program"
            else config.library_cxxflags
        )
        target_linkflags = (
            config.program_linkflags
            if target_type == "program"
            else config.library_linkflags
        )

        default_flags = self.make_default_build_flags()
        default_defines = [] if config.no_defaults else default_flags["defines"].copy()
        default_cxxflags = (
            [] if config.no_defaults else default_flags["cxxflags"].copy()
        )
        default_cflags = [] if config.no_defaults else default_flags["cflags"].copy()
        default_linkflags = (
            [] if config.no_defaults else default_flags["linkflags"].copy()
        )
        default_arflags = [] if config.no_defaults else default_flags["arflags"].copy()
        default_cpp2flags = (
            [] if config.no_defaults else default_flags["cpp2flags"].copy()
        )

        env_cxxflags = self.context.env.CXXFLAGS.copy()
        env_defines = self.context.env.DEFINES.copy()
        for config_use in config_all_use:
            if config_use.startswith("QT5") or config_use.startswith("QT6"):
                for key in list(self.context.env.keys()):
                    if (
                        key.startswith("DEFINES_QT5") or key.startswith("DEFINES_QT6")
                    ) and config_use in key:
                        env_defines += self.context.env[key].copy()
        env_includes = []

        rpath_link = []
        if not self.is_windows() and not self.is_darwin():
            rpath_links = config.rpath_link.copy()
            if "QTLIBS" in self.context.env:
                rpath_links.append(self.context.env.QTLIBS)
            if rpath_links:
                rpath_link += ["-Wl,-rpath-link,{}".format(":".join(rpath_links))]

        if self.is_darwin() and "QTLIBS" in self.context.env:
            if self.context.env.QTLIBS:
                rpath_link += ["-Wl,-rpath,{}".format(self.context.env.QTLIBS)]

        qt_cxxflags = []
        if is_qt_on and self.is_msvc_like():
            qt_cxxflags += ["/Zc:__cplusplus", "/permissive-"]

        c_standard_flag = self.make_c_standard_flag(
            config.c_standard, self.compiler_name()
        )
        cxx_standard_flag = self.make_cxx_standard_flag(
            config.cxx_standard, self.compiler_name()
        )

        final_defines = helpers.filter_unique(default_defines + config.defines)

        final_cxxflags = default_cxxflags + config.cxxflags + target_cxxflags
        if cxx_standard_flag:
            final_cxxflags = self.strip_language_standard_flags(
                final_cxxflags, language="cxx"
            )
            final_cxxflags = [cxx_standard_flag] + final_cxxflags
        final_cxxflags = helpers.filter_unique(final_cxxflags + qt_cxxflags)

        final_cflags = default_cflags + config.cflags + target_cxxflags
        if c_standard_flag:
            final_cflags = self.strip_language_standard_flags(
                final_cflags, language="c"
            )
            final_cflags = [c_standard_flag] + final_cflags
        final_cflags = helpers.filter_unique(final_cflags + qt_cxxflags)

        # Visual-Studio-style per-target compile PDB.
        #
        # MSVC writes debug info for every object into a single shared PDB (the
        # default "vcNNN.pdb" in the compiler's working directory). Waf compiles
        # one cl.exe per source file in parallel, so they all race on that one
        # file (fatal error C1041). MSBuild avoids this by pointing /Fd at a
        # per-project PDB in the project intermediate directory; we do the same
        # by giving each target a uniquely named /Fd. /FS still serializes the
        # objects of a single target that compile at the same time.
        #
        # Only applied when the serializing /FS flag is actually in effect (so
        # stripping /FS from the default flags disables this too) and when no
        # explicit /Fd was already provided.
        if self.is_msvc_like() and decorated_targets:
            target_pdb_flag = "/Fd:" + decorated_targets[0] + ".pdb"
            for target_flags in (final_cxxflags, final_cflags):
                has_fs = any(flag[1:].lower() == "fs" for flag in target_flags)
                has_fd = any(flag[1:3].lower() == "fd" for flag in target_flags)
                if has_fs and not has_fd:
                    target_flags.append(target_pdb_flag)

        for flag in final_cxxflags:
            if flag.startswith("-std=c++") or flag.startswith("/std:c++"):
                if "CXXFLAGS_qt5" in self.context.env:
                    copy_flags = self.context.env.CXXFLAGS_qt5.copy()
                    copy_flags = [
                        f
                        for f in copy_flags
                        if (
                            not f.startswith("-std=c++")
                            and not f.startswith("/std:c++")
                        )
                    ]
                    self.context.env.CXXFLAGS_qt5 = copy_flags
                if "CXXFLAGS_qt6" in self.context.env:
                    copy_flags = self.context.env.CXXFLAGS_qt6.copy()
                    copy_flags = [
                        f
                        for f in copy_flags
                        if (
                            not f.startswith("-std=c++")
                            and not f.startswith("/std:c++")
                        )
                    ]
                    self.context.env.CXXFLAGS_qt6 = copy_flags
                break

        if is_qt_on and self.is_darwin():
            env_cxxflags += ["-iframework{}".format(self.context.env.QTLIBS)]

        rpath_option = config.rpath
        arflags_option = helpers.filter_unique(default_arflags + config.arflags)
        linkflags_option = helpers.filter_unique(
            default_linkflags + config.linkflags + target_linkflags + rpath_link
        )
        cpp2flags_option = helpers.filter_unique(default_cpp2flags + config.cpp2flags)

        config_lib = []
        absolute_path_lib = []
        for lib in config.lib:
            if os.path.isabs(lib):
                absolute_path_lib.append(lib)
            else:
                config_lib.append(lib)

        config_stlib = []
        absolute_path_stlib = []
        for lib in config.stlib:
            if os.path.isabs(lib):
                absolute_path_stlib.append(lib)
            else:
                config_stlib.append(lib)

        ldflags_option = helpers.filter_unique(
            absolute_path_lib + absolute_path_stlib + config.ldflags
        )
        if self.is_linux():
            if not config.rpath:
                lib_paths = list()
                lib_paths.append("$ORIGIN")
                if is_qt_on:
                    lib_paths.append(self.context.env.QTLIBS)

                lib_artifacts = list()
                for target_name in targets_to_process:
                    decorated_target = self.make_decorated_target_from_context(
                        config=config, target_name=target_name
                    )
                    artifacts = self.make_artifacts_list(
                        config=config, decorated_target=decorated_target
                    )
                    for artifact in artifacts:
                        lib_artifacts.append(
                            self.create_artifact(
                                path=artifact,
                                location=self.make_out_path(),
                                type="library",
                                scope=None,
                                target=target_name,
                                decorated_target=decorated_target,
                            )
                        )

                libraries_list = [
                    os.path.basename(artifact.path)
                    for artifact in config.artifacts
                    if artifact.type in ["library"] and not artifact.path.endswith(".a")
                ]
                local_artifacts = config.artifacts.copy()
                for local_artifact in local_artifacts:
                    local_artifact.location = self.make_out_path()
                lib_paths += self.patch_linux_binary_artifacts(
                    binary_artifacts=lib_artifacts,
                    prefix_path="$ORIGIN",
                    source_artifacts=local_artifacts,
                    libraries=libraries_list,
                    simulate=True,
                    relative_path=True,
                )
                lib_paths = helpers.filter_unique(lib_paths)
                rpath_option = lib_paths

        return BuildArguments(
            config=config,
            defines=final_defines,
            includes=listinclude,
            isystems=helpers.filter_unique(isystems + config.isystems),
            source=helpers.filter_unique(listsource + version_source),
            target=[
                os.path.join(self.make_target_out(), decorated_target)
                for decorated_target in decorated_targets
            ],
            name=task.name,
            cxxflags=final_cxxflags,
            cflags=final_cflags,
            linkflags=linkflags_option,
            arflags=arflags_option,
            cpp2flags=cpp2flags_option,
            ldflags=ldflags_option,
            use=config_all_use,
            uselib=config.uselib,
            moc=listmoc,
            features=filtered_wfeatures,
            install_path=None,
            vnum=version_short,
            depends_on=version_source,
            lib=helpers.filter_unique(
                config_lib + (config.system if self.is_shared() else [])
            ),
            stlib=helpers.filter_unique(
                config_stlib + (config.system if self.is_static() else [])
            ),
            libpath=config.libpath,
            stlibpath=config.stlibpath,
            cppflags=config.cppflags,
            framework=config.framework,
            frameworkpath=config.frameworkpath,
            module_indices=config.module_indices,
            rpath=rpath_option,
            cxxdeps=config.cxxdeps,
            ccdeps=config.ccdeps,
            linkdeps=config.linkdeps,
            env_defines=env_defines,
            env_cxxflags=env_cxxflags,
            env_includes=env_includes,
            env_isystems=env_isystems,
        )

    def initialize_compiler_commands(self):
        self.compiler_commands = []

    def initialize_vscode_configs(self):
        self.vscode_configs = []

    def initialize_clangd_configs(self):
        self.clangd_configs = []

    def initialize_compile_commands_configs(self):
        self.compile_commands_configs = []

    def append_compiler_commands(self, build_arguments):
        self.compiler_commands += self.make_compiler_commands(build_arguments)

    def make_compiler_commands(self, build_arguments):
        compiler_commands = []

        isystem_f = "-isystem"
        if self.is_msvc_like():
            isystem_f = "/external:I"
        if not self.is_isystem_supported():
            isystem_f = "-I"

        for source in build_arguments.source:
            file = {
                "directory": self.get_build_path(),
                "arguments": [self.context.env.get_flat("CXX")]
                + build_arguments.env_cxxflags
                + build_arguments.cxxflags
                + ["-I" + str(d) for d in build_arguments.env_includes]
                + ["-I" + str(d) for d in build_arguments.includes]
                + [isystem_f + str(d) for d in build_arguments.env_isystems]
                + [isystem_f + str(d) for d in build_arguments.isystems]
                + ["-D" + d for d in build_arguments.env_defines]
                + ["-D" + d for d in build_arguments.defines]
                + [str(source), "-c"]
                + build_arguments.cppflags,
                "file": str(source),
            }
            compiler_commands.append(file)

        return compiler_commands

    def save_compiler_commands_list(self, path, compiler_commands):
        with open(path, "w") as fp:
            json.dump(compiler_commands, fp, indent=4)

    def save_compiler_commands(self, path):
        self.save_compiler_commands_list(path, self.compiler_commands)

    def append_vscode_config_target(
        self, compiler_commands_path, task, targets_to_process, config
    ):
        if not self.context.options.vscode:
            return

        targets_includes = []

        build_arguments = self.gather_build_arguments(
            task=task, targets_to_process=targets_to_process, config=config
        )

        targets_includes += [
            str(item)
            for item in self.list_include(
                build_arguments.config.includes, self.get_project_dir()
            )
        ]
        targets_includes += [
            str(item)
            for item in Context.get_parent_directories(
                self.list_source(build_arguments.config.source)
            )
        ]
        targets_includes += [str(item) for item in build_arguments.env_isystems]
        targets_includes += [str(item) for item in build_arguments.isystems]
        targets_includes += [str(item) for item in build_arguments.env_includes]
        targets_includes += [str(item) for item in build_arguments.includes]

        targets_includes = helpers.filter_unique(targets_includes)

        vscode_config = OrderedDict(
            {
                "name": task.name,
                "intelliSenseMode": (
                    "msvc-x64"
                    if Context.is_windows()
                    else "gcc-x64" if Context.is_linux() else "clang-x64"
                ),
                "includePath": targets_includes,
                "defines": [],
                "compileCommands": compiler_commands_path,
                "browse": {
                    "path": targets_includes,
                    "limitSymbolsToIncludedHeaders": True,
                    "databaseFilename": "${workspaceRoot}/.vscode/cache/.browse.VC.db",
                },
            }
        )

        if self.is_darwin():
            vscode_config.update(
                {
                    "macFrameworkPath": [
                        "/System/Library/Frameworks",
                        "/Library/Frameworks",
                    ]
                    + (
                        []
                        if not self.is_qt_enabled(config)
                        else [self.context.env.QTLIBS]
                    )
                }
            )

        cxx_standard = ""
        for cxxflag in config.cxxflags:
            if cxxflag.startswith("-std=") or (
                cxxflag.startswith("/std:") and cxxflag != "/std:c++latest"
            ):
                cxx_standard = cxxflag[5:]
                break

        if cxx_standard:
            vscode_config.update({"cppStandard": cxx_standard})

        if Context.is_linux():
            vscode_config.update(
                {"compilerPath": "/usr/bin/" + self.context.env.CXX_NAME}
            )

        self.vscode_configs.append(vscode_config)

    def generate_vscode_config(self, compiler_commands_path):
        if not self.context.options.vscode:
            return

        targets_cxxflags = []
        targets_includes = []
        targets_features = []
        targets_wfeatures = []

        def list_all_targets_includes(
            task,
            targets_to_process,
            config,
            targets_includes,
            targets_cxxflags,
            targets_features,
            targets_wfeatures,
        ):
            build_arguments = self.gather_build_arguments(
                task=task, targets_to_process=targets_to_process, config=config
            )

            targets_includes += [
                str(item)
                for item in self.list_include(
                    build_arguments.config.includes, self.get_project_dir()
                )
            ]
            targets_includes += [
                str(item)
                for item in Context.get_parent_directories(
                    self.list_source(build_arguments.config.source)
                )
            ]
            targets_includes += [str(item) for item in build_arguments.env_isystems]
            targets_includes += [str(item) for item in build_arguments.isystems]
            targets_includes += [str(item) for item in build_arguments.env_includes]
            targets_includes += [str(item) for item in build_arguments.includes]
            targets_cxxflags += config.cxxflags
            targets_features += config.features
            targets_wfeatures += config.wfeatures

        self.call_build_target(
            lambda task, targets_to_process, config: list_all_targets_includes(
                task=task,
                targets_to_process=targets_to_process,
                config=config,
                targets_includes=targets_includes,
                targets_cxxflags=targets_cxxflags,
                targets_features=targets_features,
                targets_wfeatures=targets_wfeatures,
            )
        )

        targets_includes = helpers.filter_unique(targets_includes)

        vscode_config = OrderedDict(
            {
                "name": "Default",
                "intelliSenseMode": (
                    "msvc-x64"
                    if Context.is_windows()
                    else "gcc-x64" if Context.is_linux() else "clang-x64"
                ),
                "includePath": targets_includes,
                "defines": [],
                "compileCommands": compiler_commands_path,
                "browse": {
                    "path": targets_includes,
                    "limitSymbolsToIncludedHeaders": True,
                    "databaseFilename": "${workspaceRoot}/.vscode/cache/.browse.VC.db",
                },
            }
        )

        if self.is_darwin():
            vscode_config.update(
                {
                    "macFrameworkPath": [
                        "/System/Library/Frameworks",
                        "/Library/Frameworks",
                    ]
                    + (
                        []
                        if not self.is_qt_enabled_in_params(
                            features=targets_features, wfeatures=targets_wfeatures
                        )
                        else [self.context.env.QTLIBS]
                    )
                }
            )

        cxx_standard = ""
        for cxxflag in targets_cxxflags:
            if cxxflag.startswith("-std=") or (
                cxxflag.startswith("/std:") and cxxflag != "/std:c++latest"
            ):
                cxx_standard = cxxflag[5:]
                break

        if cxx_standard:
            vscode_config.update({"cppStandard": cxx_standard})

        if Context.is_linux():
            vscode_config.update(
                {"compilerPath": "/usr/bin/" + self.context.env.CXX_NAME}
            )

        data = OrderedDict({"configurations": [vscode_config] + self.vscode_configs})
        properties_path = os.path.join(
            self.get_project_dir(), ".vscode", "c_cpp_properties.json"
        )

        # Ensure the directory exists
        helpers.make_directory(os.path.dirname(properties_path))

        with open(properties_path, "w") as outfile:
            json.dump(data, outfile, indent=4, sort_keys=True)

    def get_vscode_path(self):
        return self.make_golem_path("vscode")

    def make_vscode_path(self, path):
        return os.path.join(self.get_vscode_path(), path)

    def append_clangd_config_target(
        self, compiler_commands_path, task, targets_to_process, config
    ):
        if not self.context.options.clangd:
            return

        targets_includes = []

        build_arguments = self.gather_build_arguments(
            task=task, targets_to_process=targets_to_process, config=config
        )

        targets_includes += [
            str(item)
            for item in self.list_include(
                build_arguments.config.includes, self.get_project_dir()
            )
        ]
        targets_includes += [
            str(item)
            for item in Context.get_parent_directories(
                self.list_source(build_arguments.config.source)
            )
        ]
        targets_includes += [str(item) for item in build_arguments.env_isystems]
        targets_includes += [str(item) for item in build_arguments.isystems]
        targets_includes += [str(item) for item in build_arguments.env_includes]
        targets_includes += [str(item) for item in build_arguments.includes]

        targets_includes = helpers.filter_unique(targets_includes)

    def generate_clangd_config(self, compiler_commands_path):
        if not self.context.options.clangd:
            return

        # TODO: Continue clangd support for C++ Modules commands by using the compile_commands.json generated by Waf
        compile_command_json_from_waf = self.make_build_path("compile_commands.json")

        targets_cxxflags = []
        targets_includes = []
        targets_wfeatures = []

        def list_all_targets_includes(
            task,
            targets_to_process,
            config,
            targets_includes,
            targets_cxxflags,
            targets_wfeatures,
        ):
            build_arguments = self.gather_build_arguments(
                task=task, targets_to_process=targets_to_process, config=config
            )

            targets_includes += [
                str(item)
                for item in self.list_include(
                    build_arguments.config.includes, self.get_project_dir()
                )
            ]
            targets_includes += [
                str(item)
                for item in Context.get_parent_directories(
                    self.list_source(build_arguments.config.source)
                )
            ]
            targets_includes += [str(item) for item in build_arguments.env_isystems]
            targets_includes += [str(item) for item in build_arguments.isystems]
            targets_includes += [str(item) for item in build_arguments.env_includes]
            targets_includes += [str(item) for item in build_arguments.includes]
            targets_cxxflags += config.cxxflags
            targets_wfeatures += config.wfeatures

        self.call_build_target(
            lambda task, targets_to_process, config: list_all_targets_includes(
                task=task,
                targets_to_process=targets_to_process,
                config=config,
                targets_includes=targets_includes,
                targets_cxxflags=targets_cxxflags,
                targets_wfeatures=targets_wfeatures,
            )
        )

        targets_includes = helpers.filter_unique(targets_includes)

        data = {
            "compilation_database_path": os.path.abspath(
                os.path.dirname(compile_command_json_from_waf)
            )
        }

        config_file_template_path = os.path.join(
            helpers.get_golemcpp_data_dir(), "clangd.template"
        )
        with open(config_file_template_path, "r") as config_file_template:
            config_file_template_src = string.Template(config_file_template.read())
            config_file_src = config_file_template_src.safe_substitute(data)

            config_file_path = os.path.join(self.get_project_dir(), ".clangd")
            with open(config_file_path, "w") as outfile:
                outfile.write(config_file_src)

    def get_clangd_path(self):
        return self.make_golem_path("clangd")

    def make_clangd_path(self, path):
        return os.path.join(self.get_clangd_path(), path)

    def append_compile_commands_config_target(
        self, compiler_commands_path, task, targets_to_process, config
    ):
        if not self.context.options.compile_commands:
            return

        targets_includes = []

        build_arguments = self.gather_build_arguments(
            task=task, targets_to_process=targets_to_process, config=config
        )

        targets_includes += [
            str(item)
            for item in self.list_include(
                build_arguments.config.includes, self.get_project_dir()
            )
        ]
        targets_includes += [
            str(item)
            for item in Context.get_parent_directories(
                self.list_source(build_arguments.config.source)
            )
        ]
        targets_includes += [str(item) for item in build_arguments.env_isystems]
        targets_includes += [str(item) for item in build_arguments.isystems]
        targets_includes += [str(item) for item in build_arguments.env_includes]
        targets_includes += [str(item) for item in build_arguments.includes]

        targets_includes = helpers.filter_unique(targets_includes)

    def generate_compile_commands_config(self, compiler_commands_path):
        if not self.context.options.compile_commands:
            return

        targets_cxxflags = []
        targets_includes = []
        targets_wfeatures = []

        def list_all_targets_includes(
            task,
            targets_to_process,
            config,
            targets_includes,
            targets_cxxflags,
            targets_wfeatures,
        ):
            build_arguments = self.gather_build_arguments(
                task=task, targets_to_process=targets_to_process, config=config
            )

            targets_includes += [
                str(item)
                for item in self.list_include(
                    build_arguments.config.includes, self.get_project_dir()
                )
            ]
            targets_includes += [
                str(item)
                for item in Context.get_parent_directories(
                    self.list_source(build_arguments.config.source)
                )
            ]
            targets_includes += [str(item) for item in build_arguments.env_isystems]
            targets_includes += [str(item) for item in build_arguments.isystems]
            targets_includes += [str(item) for item in build_arguments.env_includes]
            targets_includes += [str(item) for item in build_arguments.includes]
            targets_cxxflags += config.cxxflags
            targets_wfeatures += config.wfeatures

        self.call_build_target(
            lambda task, targets_to_process, config: list_all_targets_includes(
                task=task,
                targets_to_process=targets_to_process,
                config=config,
                targets_includes=targets_includes,
                targets_cxxflags=targets_cxxflags,
                targets_wfeatures=targets_wfeatures,
            )
        )

    def get_compile_commands_path(self):
        return self.make_golem_path("compile_commands")

    def make_compile_commands_path(self, path):
        return os.path.join(self.get_compile_commands_path(), path)

    def run_build_script(self, callback, config=None):
        """
        Run a script the project declared for one of its definitions.

        The definition being built is recorded for the duration so that the script can
        query it through the context.
        """
        # Output directories have to exist:
        # - artifacts are copied into `make_out_path()`
        helpers.make_directory(self.make_out_path())

        self.script_building_config = config
        try:
            with network.allowed():
                callback(self)
        finally:
            self.script_building_config = None

    def get_targets_to_build(self):
        """
        Name the targets a script is being asked to produce, undecorated.

        Every target of the definition being built when the request names none.
        """
        if self.script_building_config is None:
            raise RuntimeError(
                "get_targets_to_build() names the targets of the definition whose "
                "script is running, and no script is running"
            )

        targets = self.script_building_config.targets
        selected_targets = self.list_selected_targets()

        if not selected_targets:
            return list(targets)

        return [target for target in targets if target in selected_targets]

    def build_arguments(self, task, targets_to_process, config):
        build_arguments = self.gather_build_arguments(
            task=task, targets_to_process=targets_to_process, config=config
        )

        self.append_compiler_commands(build_arguments)

        if self.context.options.vscode:
            compiler_commands_list = self.make_compiler_commands(build_arguments)

            vscode_dir = self.get_vscode_path()
            compiler_commands_path = self.make_vscode_path(
                task.name + "_compile_commands.json"
            )

            if not os.path.exists(vscode_dir):
                helpers.make_directory(vscode_dir)
            if os.path.exists(compiler_commands_path):
                os.remove(compiler_commands_path)
            self.save_compiler_commands_list(
                compiler_commands_path, compiler_commands_list
            )
            self.append_vscode_config_target(
                compiler_commands_path=compiler_commands_path,
                task=task,
                targets_to_process=targets_to_process,
                config=config,
            )

        if self.context.options.clangd:
            compiler_commands_list = self.make_compiler_commands(build_arguments)

            clangd_dir = self.make_clangd_path(task.name)
            compiler_commands_path = os.path.join(clangd_dir, "compile_commands.json")

            if not os.path.exists(clangd_dir):
                helpers.make_directory(clangd_dir)
            if os.path.exists(compiler_commands_path):
                os.remove(compiler_commands_path)
            self.save_compiler_commands_list(
                compiler_commands_path, compiler_commands_list
            )
            self.append_clangd_config_target(
                compiler_commands_path=compiler_commands_path,
                task=task,
                targets_to_process=targets_to_process,
                config=config,
            )

        if self.context.options.compile_commands:
            compiler_commands_list = self.make_compiler_commands(build_arguments)

            compile_commands_dir = self.make_compile_commands_path(task.name)
            compiler_commands_path = os.path.join(
                compile_commands_dir, "compile_commands.json"
            )

            if not os.path.exists(compile_commands_dir):
                helpers.make_directory(compile_commands_dir)
            if os.path.exists(compiler_commands_path):
                os.remove(compiler_commands_path)
            self.save_compiler_commands_list(
                compiler_commands_path, compiler_commands_list
            )
            self.append_compile_commands_config_target(
                compiler_commands_path=compiler_commands_path,
                task=task,
                targets_to_process=targets_to_process,
                config=config,
            )

        build_fun = None

        if task.type_unique == "library":
            if task.link:
                if task.link_unique == "shared":
                    build_fun = self.context.shlib
                elif task.link_unique == "static":
                    build_fun = self.context.stlib
                else:
                    raise Exception(
                        "ERROR: Bad link option {}".format(task.link_unique)
                    )
            elif self.is_shared():
                build_fun = self.context.shlib
            elif self.is_static():
                build_fun = self.context.stlib
            else:
                raise Exception(
                    "ERROR: Bad link option {}".format(self.context.options.link)
                )
        elif task.type_unique == "program":
            build_fun = self.context.program
        elif task.type_unique == "objects":
            build_fun = self.context.objects
        elif task.type_unique == "task":
            for arg in task.args:
                if arg in ["source", "target"]:
                    nodes = helpers.filter_unique(
                        helpers.parameter_to_list(task.args[arg])
                    )
                    for i, _ in enumerate(nodes):
                        if arg in ["source"]:
                            nodes[i] = self.make_project_path(nodes[i])
                        if arg in ["target"]:
                            nodes[i] = os.path.join(self.make_target_out(), nodes[i])
                        nodes[i] = (
                            self.context.root.find_or_declare(str(nodes[i]))
                            if os.path.isabs(nodes[i])
                            else self.context.srcnode.find_or_declare(str(nodes[i]))
                        )
                    task.args[arg] = nodes
            self.context(name=task.name, **task.args)
            return
        else:
            raise Exception("ERROR: Bad target type {}".format(task.type_unique))

        if build_arguments.config.scripts:
            for callback in build_arguments.config.scripts:
                self.run_build_script(callback, config=build_arguments.config)

                if self.is_windows():
                    continue

                if config.type[0] not in ["library"]:
                    continue

                if self.is_darwin():
                    lib_artifacts = list()
                    for target_name in targets_to_process:
                        decorated_target = self.make_decorated_target_from_context(
                            config=config, target_name=target_name
                        )
                        artifacts = self.make_artifacts_list(
                            config=config, decorated_target=decorated_target
                        )
                        for artifact in artifacts:
                            lib_artifacts.append(
                                self.create_artifact(
                                    path=artifact,
                                    location=self.make_out_path(),
                                    type="library",
                                    scope=None,
                                    target=target_name,
                                    decorated_target=decorated_target,
                                )
                            )
                    self.patch_darwin_binary_artifacts(
                        binary_artifacts=lib_artifacts,
                        source_artifacts=config.artifacts,
                    )
            return

        self.refuse_several_targets_without_a_script(build_arguments)

        build_fun(
            defines=build_arguments.defines,
            includes=build_arguments.includes,
            isystems=build_arguments.isystems,
            source=build_arguments.source,
            target=build_arguments.target[0],
            name=build_arguments.name,
            cxxflags=build_arguments.cxxflags,
            cflags=build_arguments.cflags,
            linkflags=build_arguments.linkflags,
            arflags=build_arguments.arflags,
            cpp2flags=build_arguments.cpp2flags,
            ldflags=build_arguments.ldflags,
            use=build_arguments.use,
            uselib=build_arguments.uselib,
            moc=build_arguments.moc,
            features=build_arguments.features,
            install_path=build_arguments.install_path,
            vnum=build_arguments.vnum,
            depends_on=build_arguments.depends_on,
            lib=build_arguments.lib,
            stlib=build_arguments.stlib,
            libpath=build_arguments.libpath,
            stlibpath=build_arguments.stlibpath,
            cppflags=build_arguments.cppflags,
            framework=build_arguments.framework,
            frameworkpath=build_arguments.frameworkpath,
            module_indices=build_arguments.module_indices,
            rpath=build_arguments.rpath,
            cxxdeps=build_arguments.cxxdeps,
            ccdeps=build_arguments.ccdeps,
            linkdeps=build_arguments.linkdeps,
        )

    def find_dylibs(self, paths):
        result = list()
        for path in paths:
            pattern = re.compile(r".*\.dylib([\.].*)*$")
            path_basename = os.path.basename(path)
            if pattern.match(path_basename):
                result.append(path)
        return result

    def make_artifacts_list(self, config, decorated_target):
        artifacts_dev = self.make_binary_artifact_from_context(
            config,
            decorated_target,
            enable_dev_libs=True,
            enable_run_libs=True,
            enable_exes=False,
        )

        artifacts_run = self.make_binary_artifact_from_context(
            config,
            decorated_target,
            enable_dev_libs=False,
            enable_run_libs=True,
            enable_exes=True,
        )

        return helpers.filter_unique(artifacts_run + artifacts_dev)

    def cppcheck_target(self, task, targets_to_process, config):

        build_arguments = self.gather_build_arguments(
            task=task, targets_to_process=targets_to_process, config=config
        )

        all_includes = (
            build_arguments.env_isystems
            + build_arguments.isystems
            + build_arguments.env_includes
            + build_arguments.includes
        )
        all_includes = ["-I" + str(d) for d in all_includes]

        all_defines = build_arguments.env_defines + build_arguments.defines
        all_defines = ["-D" + str(d) for d in all_defines]

        all_sources = build_arguments.source
        all_sources = [str(d) for d in all_sources]

        cppcheck_dir = self.make_build_path("cppcheck")
        helpers.make_directory(cppcheck_dir)

        enable = "all"
        if self.project.cppcheck_enable:
            enable = ",".join(self.project.cppcheck_enable)

        options = []
        if self.context.options.output_file:
            output_path = os.path.join(
                self.get_project_dir(), self.context.options.output_file
            )
            options += ["--xml", "--xml-version=2", "--output-file=" + output_path]

        command = (
            [
                "cppcheck",
                "--enable=" + enable,
                "--suppress=missingIncludeSystem",
                "--quiet",
                "-v",
            ]
            + options
            + all_defines
            + all_sources
        )

        self.context(
            rule=" ".join(command), always=True, name=task.name, cwd=cppcheck_dir
        )

    def call_build_target(self, build_target_fun, build_recursively=False):
        self.built_tasks = []
        tasks_and_targets = self.get_tasks_and_targets_to_process()

        for task, targets_to_process in tasks_and_targets:
            if task.header_only:
                continue
            _, _ = self.iterate_over_task(
                task=task,
                targets_to_process=targets_to_process,
                build_method=build_target_fun,
                build_recursively=build_recursively,
            )

    def cppcheck(self):
        cppcheck_dir = self.make_golem_path("cppcheck")
        if os.path.exists(cppcheck_dir):
            helpers.remove_tree(cppcheck_dir)

        self.call_build_target(self.cppcheck_target)

    def clang_tidy_target(self, task, targets_to_process, config):

        build_arguments = self.gather_build_arguments(
            task=task, targets_to_process=targets_to_process, config=config
        )

        clang_tidy_dir = self.make_golem_path("clang-tidy")

        self.append_compiler_commands(build_arguments)

        checks = "*"
        if self.project.clang_tidy_checks:
            checks = ",".join(self.project.clang_tidy_checks)

        command = [
            "clang-tidy",
            "-quiet",
            "-checks=" + checks,
            "-p=" + str(clang_tidy_dir),
        ]

        command += [str(s) for s in build_arguments.source]

        self.context(
            rule=" ".join(command), always=True, name=task.name, cwd=clang_tidy_dir
        )

    def clang_tidy(self):
        clang_tidy_dir = self.make_golem_path("clang-tidy")
        if os.path.exists(clang_tidy_dir):
            helpers.remove_tree(clang_tidy_dir)
        helpers.make_directory(clang_tidy_dir)

        self.initialize_compiler_commands()

        self.call_build_target(self.clang_tidy_target)

        compiler_commands_path = os.path.join(clang_tidy_dir, "compile_commands.json")
        self.save_compiler_commands(compiler_commands_path)

    def vswhere_get_installation_path(self):
        cmd = [
            "cmd",
            "/c",
            "vswhere",
            "-latest",
            "-products",
            "*",
            "-property",
            "installationPath",
        ]
        print(" ".join(cmd))
        prg_path = os.environ.get(
            "ProgramFiles(x86)",
            os.environ.get("ProgramFiles", "C:\\Program Files (x86)"),
        )

        ret = subprocess.Popen(
            cmd,
            cwd=os.path.join(prg_path, "Microsoft Visual Studio", "Installer"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        out, _ = ret.communicate()
        if ret.returncode:
            raise RuntimeError("ERROR: " + " ".join(cmd))
        lines = helpers.decode_output(out).splitlines()
        if not lines[0]:
            raise RuntimeError(
                "No result when requesting installationPath to vswhere.exe"
            )
        msvc_path = lines[0]
        return msvc_path

    def run_command_with_msvisualcpp(self, command, cwd):
        msvc_path = self.vswhere_get_installation_path()

        vcvars = msvc_path + "\\VC\\Auxiliary\\Build\\vcvarsall.bat"
        call_msvc = "call " + subprocess.list2cmdline([vcvars, self.vcvars_arg()])
        build_cmd = call_msvc + " && " + subprocess.list2cmdline(command)
        if subprocess.call(["cmd", "/d", "/s", "/c", build_cmd], cwd=cwd, shell=False):
            return 1

    def run_command(self, command, cwd, env=None):
        if env:
            my_env = os.environ.copy()
            for k, v in env.items():
                my_env[k] = v
            if subprocess.call(command, cwd=cwd, shell=False, env=my_env):
                return 1
        else:
            if subprocess.call(command, cwd=cwd, shell=False):
                return 1

    def run_build_command(self, command, cwd, env=None):
        if self.is_windows():
            ret = self.run_command_with_msvisualcpp(command=command, cwd=cwd)
        else:
            ret = self.run_command(command=command, cwd=cwd, env=env)
        if ret:
            print(
                'Error when running command "'
                + " ".join(command)
                + '" in directory "'
                + str(cwd)
                + '"'
            )
            return 1

    def get_vs_version(self):
        return self.context.env.MSVC_VERSION

    def find_msvc_toolset_number(self, vs_version):
        toolsets = {
            "18": "145",
            "17": "143",
            "16": "142",
            "15": "141",
            "14": "140",
            "12": "120",
            "11": "110",
            "10": "100",
            "9": "90",
            "8": "80",
        }
        if vs_version is None:
            vs_version = self.get_vs_version()

        vs_version = str(vs_version)

        if len(vs_version) < 2:
            raise RuntimeError("Bad vs version")

        vs_version = vs_version[:2]

        if vs_version not in toolsets:
            raise RuntimeError(
                "Cannot find any platform toolset for vs version: {}".format(vs_version)
            )

        return toolsets[vs_version]

    def find_msvc_toolset(self, vs_version):
        return "v{}".format(self.find_msvc_toolset_number(vs_version=vs_version))

    def get_current_msvc_toolset(self):
        return self.find_msvc_toolset(vs_version=self.get_vs_version())

    def run_msbuild_command(
        self,
        project_path,
        configuration=None,
        platform=None,
        target="Rebuild",
        toolset=None,
        build_path=None,
    ):

        if not os.path.exists(project_path):
            raise RuntimeError(
                "Cannot find any project or solution file at: {}".format(project_path)
            )

        if configuration is None:
            configuration = "Release" if self.is_release() else "Debug"
        if platform is None:
            platform = self.vs_platform()
        if toolset is None:
            toolset = self.get_current_msvc_toolset()

        commands = [
            "msbuild",
            project_path,
            "-p:Configuration={}".format(configuration),
            "-p:Platform={}".format(platform),
            "-p:PlatformToolset={}".format(toolset),
            "-t:{}".format(target),
        ]

        if build_path is None:
            build_path = self.get_build_path()

        print("Run build command: " + " ".join(commands))

        ret = self.run_build_command(command=commands, cwd=build_path)
        if ret:
            raise RuntimeError("Error when msbuild command: " + " ".join(commands))

    def find_artifacts(self, path, recursively=False, types=None):
        files_grabbed = []
        file_types = [
            "*.pdb",
            "*.dll",
            "*.lib",
            "*.a",
            "*.so",
            "*.so.*",
            "*.dylib",
            "*.dylib.*",
        ]
        if types:
            file_types = types
        if recursively == False:
            for files in file_types:
                files_grabbed.extend(glob.glob(os.path.join(path, files)))
            return files_grabbed
        else:
            for files in file_types:
                for root, _, filenames in os.walk(path):
                    for filename in fnmatch.filter(filenames, files):
                        files_grabbed.append(os.path.join(root, filename))
        return files_grabbed

    def copy_binary_artifacts(self, source_path, destination_path, recursively=False):

        files = self.find_artifacts(source_path, recursively)

        for file in files:
            print("Copy file " + str(file))
            helpers.copy_file(file, destination_path)

    def copy_binary_artifacts_from_build(
        self, source_path, destination_path, recursively=False
    ):

        artifact_types = None
        if self.is_windows():
            if self.is_static():
                artifact_types = ["*.pdb", "*.lib"]
            else:
                artifact_types = ["*.pdb", "*.dll", "*.lib"]
        elif self.is_darwin():
            if self.is_static():
                artifact_types = ["*.a"]
            else:
                artifact_types = ["*.dylib", "*.dylib.*"]
        else:
            if self.is_static():
                artifact_types = ["*.a"]
            else:
                artifact_types = ["*.so", "*.so.*"]

        files = self.find_artifacts(
            path=source_path, recursively=recursively, types=artifact_types
        )

        for file in files:
            print("Copy file " + str(file))
            helpers.copy_file(file, destination_path)

    def export_binaries(self, build_path=None, recursively=False):
        print("Exporting binary files")

        if build_path is None:
            build_path = self.get_build_path()

        if not os.path.exists(build_path):
            print("Found nothing at {}".format(build_path))
            return

        out_path = self.make_out_path()
        if not os.path.exists(out_path):
            os.makedirs(out_path)

        self.copy_binary_artifacts(build_path, out_path, recursively)

    def prepare_include_export(self, include_path=None):
        if include_path is None:
            include_path = "include"
        include_dir = self.make_project_path(include_path)
        if not os.path.exists(include_dir):
            os.makedirs(include_dir)
        return include_dir

    def export_headers(self, source_path, include_path=None):
        print("Exporting headers")

        include_dir = self.prepare_include_export(include_path)

        if not os.path.isdir(source_path):
            raise Exception("Error: Can't find directory " + str(source_path))

        print("Copy directory " + str(source_path))
        shutil.copytree(
            source_path,
            os.path.join(include_dir, helpers.directory_basename(source_path)),
            dirs_exist_ok=True,
            symlinks=True,
        )

    def export_file_to_headers(self, file_path, include_path=None):
        print("Exporting header file")

        include_dir = self.prepare_include_export(include_path)

        if not os.path.exists(file_path):
            raise Exception("Error: Can't find header " + str(file_path))

        print("Copy file {}".format(file_path))
        helpers.copy_file(file_path, include_dir)

    def cmake_build(
        self,
        source_path=None,
        build_path=None,
        targets=None,
        variant=None,
        link=None,
        arch=None,
        options=None,
        install_prefix=None,
        prefix_path=None,
        env=None,
    ):
        if source_path is None:
            source_path = self.get_project_dir()

        if build_path is None:
            build_path = self.get_build_path()

        if not os.path.exists(build_path):
            os.makedirs(build_path)

        if variant is None:
            if self.is_debug():
                variant = "Debug"
            else:
                variant = "Release"
        opt_variant = "-DCMAKE_BUILD_TYPE=" + variant

        opt_link = "-DBUILD_SHARED_LIBS="
        if link is not None:
            if link == "shared":
                opt_link += "ON"
            elif link == "static":
                opt_link += "OFF"
            else:
                raise Exception("Error: Bad argument link=" + str(link))
        elif self.is_static():
            opt_link += "OFF"
        else:
            opt_link += "ON"

        # -A is a Visual Studio generator option
        opt_arch = ["-A", self.vs_platform(arch)] if self.is_windows() else []

        prefix_dir = os.path.join(build_path, "install")
        if not os.path.exists(prefix_dir):
            os.makedirs(prefix_dir)

        opt_install_prefix = []
        if install_prefix is not None:
            opt_install_prefix += ["-DCMAKE_INSTALL_PREFIX=" + install_prefix]

        opt_prefix_path = []
        if prefix_path is not None:
            opt_prefix_path += ["-DCMAKE_PREFIX_PATH=" + prefix_path]

        opt_options = []
        if options is not None:
            opt_options += options

        cmake_command = (
            ["cmake", source_path]
            + opt_arch
            + [opt_variant, opt_link]
            + opt_install_prefix
            + opt_prefix_path
            + opt_options
        )

        print("Run CMake command: " + " ".join(cmake_command))

        ret = self.run_build_command(command=cmake_command, cwd=build_path, env=env)
        if ret:
            raise RuntimeError(
                "Error when running CMake command: " + " ".join(cmake_command)
            )

        if targets is None:
            targets = []
        else:
            targets = ["--target"] + targets

        cmake_command = ["cmake", "--build", ".", "--config", variant] + targets
        print("Run build command: " + " ".join(cmake_command))

        ret = self.run_command(command=cmake_command, cwd=build_path, env=env)
        if ret:
            raise RuntimeError(
                "Error when running CMake command: " + " ".join(cmake_command)
            )

        if install_prefix is not None:
            cmake_command = ["cmake", "--install"]
            print("Run install command: " + " ".join(cmake_command))

            ret = self.run_command(command=cmake_command, cwd=build_path, env=env)
            if ret:
                raise RuntimeError(
                    "Error when running CMake command: " + " ".join(cmake_command)
                )

    def save_options(self):
        self.context.env.GOLEM_OPTIONS = json.dumps(self.context.options.__dict__)

    def restore_options_env(self, env):
        if not env.GOLEM_OPTIONS:
            raise RuntimeError(
                "This build directory holds no options from a configure.\n"
                "Hint: an earlier golem may have written them under another "
                "name. Run golem configure again."
            )

        options = json.loads(env.GOLEM_OPTIONS)

        # Backwards compatibility with old versions where runtime_link option was not available
        if "runtime_link" not in options and "runtime" in options:
            options["runtime_link"] = options["runtime"]
        if "runtime_variant" not in options:
            options["runtime_variant"] = None

        # An env saved by an older version carries the word-size vocabulary
        # ('x64', 'x86'). Normalizing on the way back in is what stops it
        # bypassing the canonical names, since nothing downstream parses arch
        # again.
        for key in ("arch", "resolved_arch"):
            if options.get(key):
                options[key] = target_platform.normalize_arch(options[key])

        for name in ("targets", "exports"):
            # What this command names wins over what the configure saved, so
            # `golem build --targets=` and `--exports=` answer on their own.
            if not getattr(self.context.options, name):
                setattr(self.context.options, name, options.get(name, ""))
            else:
                options[name] = getattr(self.context.options, name)

        options["output_file"] = self.context.options.output_file

        if not self.context.options.only_update_dependencies_regex:
            self.context.options.only_update_dependencies_regex = options[
                "only_update_dependencies_regex"
            ]
        else:
            options["only_update_dependencies_regex"] = (
                self.context.options.only_update_dependencies_regex
            )

        return options

    def restore_options(self):
        self.context.options.__dict__ = self.restore_options_env(self.context.env)

    def ensures_qt_is_installed(self):
        if (
            not self.context.options.qtdir
            and self.is_linux()
            and self.distribution() == "debian"
            and self.release() == "stretch"
        ):
            self.requirements_debian_install(
                [
                    "qt5-default",
                    "qtwebengine5-dev",
                    "libqt5x11extras5-dev",
                    "qtbase5-private-dev",
                ]
            )

    def configure_compiler(self):
        if "CXX" in os.environ and os.environ["CXX"]:  # Pull in the compiler
            self.context.env.CXX = os.environ["CXX"]  # override default

    def load_recipe(self):
        # Read rather than kept as text: the ladder below works on the fields,
        # and reading is what folds the case of an identity given by hand.
        recipe_id = SourceId.parse(self.context.options.recipe or "")

        # A project carrying its own golemfile deosn't need any recipe. Only
        # projects carrying no golemfile need to search for a recipe.

        # First, we test if we need a recipe, so a cookbook is only ever made
        # available for a lookup that is going to happen.
        if not recipe_id and self.project is None:
            recipe_url = self.load_git_remote_origin_url()
            if not recipe_url:
                return
            recipe_id = SourceId.from_locator(recipe_url)

        # A resolve makes the cookbooks available, whether or not it needs a recipe
        # itself, because it updates once the recipes that the dependencies of the
        # project may require.

        # Therefore, when later performing a configure on the dependencies, the
        # cache is already up-to-date with the needed recipes, so --no-cookbooks-fetch
        # is added to guarantee Golem is reusing the recipes already in the cache.
        if not recipe_id and not self.deps_resolve:
            return

        self.make_cookbooks_available()

        if not recipe_id:
            return

        recipe = RecipeResolver(self.cached_cookbooks).resolve(recipe_id)

        self.load_project(recipe.require_project_directory())

        if self.project is None:
            raise RuntimeError(
                "Error: {} holds a project file Golem could not read:\n"
                "  {}".format(recipe.served_by, recipe.project_directory)
            )

    def load_git_remote_origin_url(self):
        if self.repository is not None:
            return self.repository
        self.repository = ""
        try:
            remote_url = helpers.read_git(
                ["config", "--get", "remote.origin.url"], cwd=self.get_project_dir()
            )
            remote_url = remote_url.split("\n")
            self.repository = remote_url[0] if remote_url else None
        except Exception:
            pass
        if self.repository == "":
            # No remote answered, but a copied project still records where it came from.
            record = DirectoryOriginRecord.read(self.get_project_dir())
            if record is not None:
                self.repository = str(record.locator)
        return self.repository

    def msvc_vcvars_cmd(self):
        cmd = [
            "cmd",
            "/c",
            "vswhere",
            "-latest",
            "-products",
            "*",
            "-property",
            "installationPath",
        ]
        print(" ".join(cmd))
        ret = subprocess.Popen(
            cmd,
            cwd="C:\\Program Files (x86)\\Microsoft Visual Studio\\Installer",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        out, _ = ret.communicate()
        if ret.returncode:
            print("ERROR: " + " ".join(cmd))
            return -1
        lines = helpers.decode_output(out).splitlines()
        if not lines[0]:
            return 1
        msvc_path = lines[0]
        print(msvc_path)

        vcvars = msvc_path + "\\VC\\Auxiliary\\Build\\vcvarsall.bat"
        call_msvc = 'call "' + vcvars + '" ' + self.vcvars_arg() + " && "
        print(call_msvc)
        return call_msvc

    def is_qt_enabled(self, config):
        return self.is_qt_enabled_in_params(
            features=config.features, wfeatures=config.wfeatures
        )

    def is_qt_enabled_in_params(self, features=None, wfeatures=None):
        return self.is_qt5_used_in_params(
            features=features, wfeatures=wfeatures
        ) or self.is_qt6_used_in_params(features=features, wfeatures=wfeatures)

    def is_qt5_used(self, config):
        return self.is_qt5_used_in_params(
            features=config.features, wfeatures=config.wfeatures
        )

    def is_qt5_used_in_params(self, features=None, wfeatures=None):
        return (
            any([feature.startswith("QT5") for feature in features])
            if features
            else False
        ) or ("qt5" in wfeatures if wfeatures else False)

    def is_qt6_used(self, config):
        return self.is_qt6_used_in_params(
            features=config.features, wfeatures=config.wfeatures
        )

    def is_qt6_used_in_params(self, features=None, wfeatures=None):
        return (
            any([feature.startswith("QT6") for feature in features])
            if features
            else False
        ) or ("qt6" in wfeatures if wfeatures else False)

    def is_qmake_available_on_path(self, wants_qt6=False):
        qmake_names = (
            ["qmake-qt6", "qmake6", "qmake"]
            if wants_qt6
            else ["qmake-qt5", "qmake5", "qmake"]
        )
        return any(shutil.which(qmake_name) is not None for qmake_name in qmake_names)

    def should_autodiscover_qtdir(self, wants_qt6=False):
        if self.context.options.qtdir or self.project.qtdir:
            return False

        qt_root_variable = "QT6_ROOT" if wants_qt6 else "QT5_ROOT"
        if os.environ.get(qt_root_variable):
            return False

        if self.is_qmake_available_on_path(wants_qt6=wants_qt6):
            return False

        return True

    def is_cpp2_in_source_files(self, config):
        for source in self.list_source(config.source):
            if source.suffix() in [".cpp2"]:
                return True
        return False

    def is_cppfront_used(self, config):
        return self.is_cpp2_in_source_files(config=config)

    def autodiscover_cppfront(self):
        # Resolve the tool root exactly like it was installed (classic tools/
        # subdir or a minimized flat path) so the build finds it either way.
        manager = get_tool_manager(self.cache_configuration)
        tool = manager.get_tool(cppfront_tool.CPPFRONT_NAME)
        cached_tool = manager.resolve_cached_resource(tool)

        cppfront_cache_info = cppfront_tool.find_cppfront_cache_root(cached_tool.path)

        if cppfront_cache_info is None:
            return

        if not self.context.options.cppfront_path and "CPPFRONT" not in os.environ:
            self.context.options.cppfront_path = cppfront_cache_info.executable_path

        if (
            not self.context.options.cppfront_include
            and "CPPFRONT_INCLUDE" not in os.environ
        ):
            self.context.options.cppfront_include = cppfront_cache_info.include_path

    def refuse_a_toolchain_disagreeing_with_the_parent(self, found, told):
        """
        A parent passes the compiler and the arch its configure found. The current
        configure (child) must agree or this build stops here.

        The root has no parent: nothing told, and this is never reached.
        """
        disagreements = found.disagreements(told)
        if not disagreements:
            return
        raise RuntimeError(
            "The toolchain configuring {} is not the one the parent build was "
            "configured with: {}".format(
                self.get_project_dir(),
                "; ".join(
                    "{} is {} here, {} for the parent".format(name, found, told)
                    for name, found, told in disagreements
                ),
            )
        )

    def configure(self):

        self.cache_configuration = self.make_cache_configuration()
        self.load_recipe()

        # The compiler comes first because everything after it may ask what
        # this build is for.
        #
        # A condition can name an architecture, an operating system or a
        # compiler, and all three are answers only the chosen toolchain gives,
        # so selecting tasks before finding it would match them against a
        # target nobody had settled yet.
        self.context.setenv("main")
        self.configure_compiler()
        if self.is_windows():
            self.context.env.MSVC_TARGETS = self.msvc_target_preference()
        self.context.load(["compiler_c", "compiler_cxx"])
        self.settle_compiler_version()
        # What the parent found, read before the probe below settles this.
        told = resolved_toolchain.ResolvedToolchain.from_options(self.context.options)
        self.context.options.resolved_arch = target_resolver.TargetResolver(
            self.context, msvc=self.is_msvc_like()
        ).resolve()
        if told is not None:
            found = resolved_toolchain.ResolvedToolchain.from_configure(
                self.context.env, self.context.options.resolved_arch
            )
            self.refuse_a_toolchain_disagreeing_with_the_parent(found, told)

        tasks_and_targets = self.get_tasks_and_targets_to_process()

        is_qt6_used = False

        for task, _ in tasks_and_targets:
            if self.is_qt_enabled(config=task):
                self.project.enable_qt()
            if self.is_qt6_used(config=task):
                is_qt6_used = True

        # features list, beyond the compiler loaded above
        features_to_load = []

        # compile_commands.json generated by Waf
        if (
            self.context.options.compile_commands
            or self.context.options.vscode
            or self.context.options.clangd
        ):
            features_to_load.append("clang_compilation_database")

        # qt check
        if self.project.qt:
            self.ensures_qt_is_installed()
            features_to_load.append("qt5")
            self.context.want_qt6 = is_qt6_used
            if os.path.exists(self.project.qtdir):
                self.context.options.qtdir = self.project.qtdir
            elif self.should_autodiscover_qtdir(wants_qt6=is_qt6_used):
                qtdir = qt_discovery.search_for_qt_root_in_default_dirs(
                    self, wants_qt6=is_qt6_used
                )
                if qtdir:
                    self.context.options.qtdir = qtdir

        # cppfront check

        is_cppfront_used = False

        for task, _ in tasks_and_targets:
            if self.is_cppfront_used(config=task):
                is_cppfront_used = True

        if is_cppfront_used:
            self.autodiscover_cppfront()
            features_to_load.append("cppfront")

        if features_to_load:
            self.context.load(features_to_load)
        self.save_options()

        self.version.use_reference_hint(self.get_resolved_reference())

    def make_build_profile(self, dep=None):
        """
        Make what a build is configured for, as one value.
        """
        return build_profile.BuildProfile(
            osystem=self.osname(),
            arch=self.get_arch(),
            compiler=self.compiler(),
            runtime_link=self.runtime_link(dep),
            runtime_variant=self.runtime_variant(dep),
            link=self.link(dep),
            variant=self.variant(dep),
        )

    def gather_dependency_references(self, definitions):
        """
        Gather every `deps=` entry found in the given definitions, once each.

        Read from the merged configurations, to only gather the references valid for
        the current context (i.e. taking into account when(...) statements).

        The configuration files of the project are merged too, as they are for a build.
        """
        references = []
        configuration_files = self.project.read_configurations(self)

        for definition in definitions:
            config = definition.merge_configs(self)
            config.merge(context=self, configs=configuration_files)
            references += config.deps

        return helpers.filter_unique(references)

    def imply_dependencies_from_references(self):
        """
        Declare a dependency for every `deps=` entry without a matching dependency.
        """
        for reference in dependency_reference.find_references_to_imply(
            self.gather_dependency_references(
                self.project.definitions + self.project.exports
            ),
            self.project.deps,
            self.get_origin_dir(),
        ):
            implied = Dependency(location=reference.text)
            implied.implicit = True
            implied.update_source(self.get_origin_dir(), identity_allowed=True)

            self.project.deps.append(implied)

    def find_dependency(self, reference):
        """The dependency a `deps=` entry names, None where the project holds none."""
        return dependency_reference.find_dependency_referred_to(
            reference, self.project.deps, self.get_origin_dir()
        )

    def find_dependency_includes(self, reference):
        dep = self.find_dependency(reference)
        return [self.get_dep_include_location(dep)] if dep else []

    def find_dependency_libraries(self, reference):
        dep = self.find_dependency(reference)
        return [self.get_dep_artifact_location(dep)] if dep else []

    def find_dependency_artifacts_dev(self, dep_name, target_name=None):
        """
        List the development artifacts of a dependency, for a golemfile.

        The export building a target is found from the target.
        """
        dep = self.find_dependency(dep_name)

        if dep is None:
            return None

        export_manifest = self.read_dep_export_manifest(dep)

        if not target_name:
            # The declaration is what is asked for, so it is what is checked.
            missing = self.find_what_the_manifest_is_missing(dep, export_manifest)
            if missing is not None:
                self.refuse_what_the_manifest_is_missing(dep, export_manifest, missing)

            target_requests = self.make_target_requests(dep, export_manifest)
        else:
            # Export manifest must exist
            if export_manifest is None:
                self.refuse_without_a_manifest(dep)

            # Target must have an export in the export manifest
            export = export_manifest.find_owning_export(target_name)
            if export is None:
                self.refuse_an_unknown_target(dep, export_manifest, target_name)

            target_requests = [(export, target_name)]

        artifacts_dev = []
        for config in self.read_dep_configs_list(
            dep=dep, target_requests=target_requests
        ):
            for artifact in config.artifacts_dev:
                if artifact not in artifacts_dev:
                    artifacts_dev.append(artifact)
        return artifacts_dev

    def find_dependency_libraries_files(self, dep_name, target_name=None):
        lib_paths = []
        artifacts_dev = self.find_dependency_artifacts_dev(
            dep_name=dep_name, target_name=target_name
        )
        if not artifacts_dev:
            raise RuntimeError(
                "Cannot find any files for target {} from dependency {}".format(
                    dep_name, target_name
                )
            )
        file_types = [".lib", ".a", ".so", ".dylib"]
        for artifact in artifacts_dev:
            _, extension = os.path.splitext(artifact)
            if extension in file_types:
                lib_paths.append(artifact)
        return lib_paths

    def build_dependency(self, dep_name):
        config = Configuration()
        config.deps = [dep_name]
        self.recursively_link_dependencies(config)
        return config

    def build(self):
        vscode_dir = self.get_vscode_path()
        vscode_compiler_commands_path = self.make_vscode_path("compile_commands.json")

        if self.context.options.vscode:
            if not os.path.exists(vscode_dir):
                helpers.make_directory(vscode_dir)
            if os.path.exists(vscode_compiler_commands_path):
                os.remove(vscode_compiler_commands_path)
            self.initialize_compiler_commands()
            self.initialize_vscode_configs()

        clangd_dir = self.get_clangd_path()
        clangd_compiler_commands_path = self.make_clangd_path("compile_commands.json")

        if self.context.options.clangd:
            if not os.path.exists(clangd_dir):
                helpers.make_directory(clangd_dir)
            if os.path.exists(clangd_compiler_commands_path):
                os.remove(clangd_compiler_commands_path)
            self.initialize_compiler_commands()
            self.initialize_clangd_configs()

        compile_commands_dir = self.get_compile_commands_path()
        compile_commands_compiler_commands_path = self.make_compile_commands_path(
            "compile_commands.json"
        )

        if self.context.options.compile_commands:
            if not os.path.exists(compile_commands_dir):
                helpers.make_directory(compile_commands_dir)
            if os.path.exists(compile_commands_compiler_commands_path):
                os.remove(compile_commands_compiler_commands_path)
            self.initialize_compiler_commands()
            self.initialize_compile_commands_configs()

        self.call_build_target(self.build_arguments, build_recursively=True)

        if self.context.options.vscode:
            self.save_compiler_commands(vscode_compiler_commands_path)
            self.generate_vscode_config(vscode_compiler_commands_path)

        if self.context.options.clangd:
            self.save_compiler_commands(clangd_compiler_commands_path)
            self.generate_clangd_config(clangd_compiler_commands_path)

        if self.context.options.compile_commands:
            self.save_compiler_commands(compile_commands_compiler_commands_path)
            self.generate_compile_commands_config(
                compile_commands_compiler_commands_path
            )

    def read_selections(self):
        """
        Read what the consumers of this build selected out of it (see
        `export_selection_record`).

        A parent writes the file before it invokes handing the path in the options.
        """
        if self.selections is None:
            self.selections = export_selection_record.ExportSelectionRecord.read(
                self.context.options.selections
            )

        return self.selections

    def has_an_empty_selection(self) -> bool:
        """Whether one of the consumers selected nothing."""
        return self.read_selections().holds_an_empty_one()

    def narrow_to_default_exports(self, names):
        """
        Narrow project's declared default exports when asking for the defaults.

        Both passes come through here, over whichever list they work on:
        - the exports themselves
        - the definitions building them

        One predicate over one set of names.
        """
        declared = self.project.default_exports

        if not self.has_an_empty_selection() or not declared:
            return names

        return [name for name in names if name in declared]

    def list_selected_exports(self):
        """
        List every export selected, empty when none is.

        `--exports` is the user's own, where the record holds what the consumers of
        this build selected, and the two are added.
        """
        selected_exports = self.read_selections().list_imports()

        if self.context.options.exports:
            selected_exports = (
                self.context.options.exports.split(",") + selected_exports
            )

        return helpers.filter_unique(selected_exports)

    def list_selected_targets(self):
        """
        List every target selected, empty when none is.

        `--targets` is the user's own, where the record holds what the consumers of
        this build selected, and the two are added.
        """
        selected_targets = self.read_selections().list_targets()

        if self.context.options.targets:
            selected_targets = (
                self.context.options.targets.split(",") + selected_targets
            )

        return helpers.filter_unique(selected_targets)

    def find_exported_library(self, export):
        """
        Find the library an export publishes, None where the project declares none.
        """
        definition = self.find_related_build_task(task=export)

        if definition is None:
            return None

        if definition.type_unique != "library":
            raise RuntimeError(
                "Export '{}' names a {}, and an export publishes a "
                "library".format(export.name, definition.type_unique)
            )

        return definition

    def find_owning_export(self, target):
        """Find the export the target belongs to, None where none does."""
        for export in self.project.exports:
            if target in self.get_targets_from_task(export):
                return export.name

        return None

    def resolve_selected_exports(self):
        """
        Resolve the selected exports from the selections and from the options.

        Answers what the project holds.
        """
        selected_exports = self.list_selected_exports()
        selected_targets = self.list_selected_targets()

        # A consumer selecting nothing is answered with the defaults. And it adds to
        # what the other consumers selected.
        from_defaults = []
        if self.has_an_empty_selection() or not (selected_exports or selected_targets):
            from_defaults = self.narrow_to_default_exports(
                [export.name for export in self.project.exports]
            )

        owning_exports = [
            export
            for export in map(self.find_owning_export, selected_targets)
            if export
        ]

        return helpers.filter_unique(from_defaults + selected_exports + owning_exports)

    def merge_export_config_against_build_condition(self, export, exporting=False):
        found_definition = None
        for definition in self.project.definitions:
            if definition.name == export.name:
                found_definition = definition
                break
        return export.merge_configs(
            self, condition=found_definition, exporting=exporting
        )

    def export(self):
        selected_exports = self.resolve_selected_exports()
        for export in self.project.exports:
            if export.name in selected_exports:

                config = self.merge_export_config_against_build_condition(
                    export, exporting=True
                )

                outpath = self.get_output_path()

                if not os.path.exists(outpath):
                    os.makedirs(outpath)

                includes = config.includes

                outpath_include = os.path.join(outpath, "include")
                if not os.path.exists(outpath_include):
                    os.makedirs(outpath_include)

                for include in includes:
                    shutil.copytree(
                        self.make_project_path(include),
                        outpath_include,
                        dirs_exist_ok=True,
                    )

        if self.context.options.export:
            self.write_exports()

    def merge_local_dependent_used_target_configs(self, config, exporting=False):
        for use_name in config.use:
            for export in self.project.exports:
                if use_name == export.name:
                    export_config = self.merge_export_config_against_build_condition(
                        export
                    )
                    config.merge(self, [export_config], exporting=True)

    def resolve_local_configs(self, targets):
        configs = dict()
        for target in targets:

            is_exporting = target.export and self.context.options.export

            config = target.merge_configs(self, exporting=is_exporting)

            self.merge_local_dependent_used_target_configs(
                config, exporting=is_exporting
            )

            configs[target.name] = config
        return configs

    def resolve_target_deps(self, target):
        configs = self.resolve_local_configs([target])
        config = configs[target.name]

        def callback(config, dep):
            dep.use_export(self, config)

        self.recursively_apply_to_deps(config, callback)

    def resolve_configs_recursively(self, targets):
        configs = self.resolve_local_configs(targets)
        for target in targets:
            config = configs[target.name]

            def callback(config, dep):
                dep.use_export(self, config)

            self.recursively_apply_to_deps(config, callback)

            is_exporting = target.export and self.context.options.export

            if is_exporting:
                for definition in self.project.definitions:
                    if target.name == definition.name:
                        self.resolve_target_deps(definition)
        return configs

    def build_local_dependencies(self, targets):
        dependencies = dict()
        configs = self.resolve_local_configs(targets)
        for target in targets:
            config = configs[target.name]

            def callback(config, dep):
                dep.build(self, config)
                if target.name not in dependencies:
                    dependencies[target.name] = list()
                dependencies[target.name].append(dep)

            self.recursively_apply_to_deps(config, callback)

        return dependencies

    def resolve_global_config(self, targets):
        configs = self.resolve_configs_recursively(targets)

        master_config = Configuration()
        for _, config in list(configs.items()):
            master_config.merge(self, [config], exporting=True)
        return master_config

    def get_targets_from_task(self, task):
        """
        Get the targets a task carries.

        Definitions declare targets, but when they don't a target is named after them.

        Exports declare targets too, narrowing the targets of the library they refer to.
        But when they declare no target, they get the library's targets.
        """
        config = task.merge_configs(self)
        if not config.targets and task.export:
            related_build_task = self.find_related_build_task(task=task)
            if related_build_task:
                related_build_task_config = related_build_task.merge_configs(self)
                config.targets = related_build_task_config.targets.copy()
        return self.list_target_names_from_context(config=config, target=task)

    def map_targets_by_definition(self):
        """Map the targets by the definitions this project builds."""
        return {
            definition.name: self.get_targets_from_task(definition)
            for definition in self.project.definitions
        }

    def refuse_invalid_targets(self):
        """
        Refuse targets the project cannot build, and unknown selected targets and
        exports.
        """
        targets_by_definition = self.map_targets_by_definition()

        self.refuse_duplicates_among_targets(targets_by_definition)
        self.refuse_an_export_with_no_declared_library()
        self.refuse_an_export_target_no_library_builds()

        self.refuse_unknown_names(
            self.list_selected_exports(),
            [export.name for export in self.project.exports],
            "export",
        )
        self.refuse_unknown_names(
            self.list_selected_targets(),
            helpers.filter_unique(sum(targets_by_definition.values(), [])),
            "target",
        )

    def resolve_selected_targets(self):
        """
        Resolve the selected targets from the selections and from the options.

        `--selections` is a set of selections from the consumer projets in a
        dependency tree. They contain both exports and targets.

        `--targets` names the targets directly

        `--exports` names exports, each a group of 1..n targets

        Answers what the project holds.
        """
        self.refuse_invalid_targets()

        selected_exports = self.list_selected_exports()
        selected_targets = self.list_selected_targets()

        # A consumer selecting nothing is answered with the defaults. And it adds to
        # what the other consumers selected.
        from_defaults = []
        if self.has_an_empty_selection() or not (selected_exports or selected_targets):
            wanted = self.narrow_to_default_exports(
                [definition.name for definition in self.list_definitions_in_scope()]
            )

            from_defaults = [
                target
                for definition in self.project.definitions
                if definition.name in wanted
                for target in self.get_targets_from_task(definition)
            ]

        return helpers.filter_unique(
            from_defaults
            + list(selected_targets)
            + [
                target
                for export in self.project.exports
                if export.name in selected_exports
                for target in self.get_targets_from_task(export)
            ]
        )

    def narrow_to_the_targets_of_this_pass(self, targets, available_tasks):
        """
        Narrow the asked targets to what the available tasks allow.
        """
        of_this_pass = helpers.filter_unique(
            [
                target
                for task in available_tasks
                for target in self.get_targets_from_task(task)
            ]
        )

        return [target for target in targets if target in of_this_pass]

    @staticmethod
    def refuse_unknown_names(names, known, kind):
        """Refuse a selected name this project does not know."""
        for name in names:
            if name in known:
                continue

            raise RuntimeError(
                "Cannot find any {} named {} between {}".format(kind, name, known)
            )

    @staticmethod
    def require_one_task(tasks, name, kind):
        """Require that a task name reaches exactly one task, and return it."""
        if len(tasks) > 1:
            raise RuntimeError(
                "Ambiguous {} name {} between tasks {}".format(
                    kind, name, [task.name for task in tasks]
                )
            )

        if not tasks:
            raise RuntimeError("Can't find {} name {}".format(kind, name))

        return tasks[0]

    def get_task_from_target(self, target, available_tasks):
        """
        Get the task building a target.
        """
        tasks = [
            task
            for task in available_tasks
            if target in self.get_targets_from_task(task)
        ]

        return self.require_one_task(tasks, target, "target")

    def get_tasks_from_targets(self, targets, available_tasks):
        result_tasks = dict()
        result_targets = dict()
        for target in targets:
            task = self.get_task_from_target(
                target=target, available_tasks=available_tasks
            )

            if task.name not in result_targets:
                result_targets[task.name] = []

            result_tasks[task.name] = task
            result_targets[task.name].append(target)

        result = []
        for key, value in result_targets.items():
            current_task = result_tasks[key]
            current_targets = value
            result.append((current_task, current_targets))
        return result

    def get_tasks_from_names(self, names, available_tasks):
        return [task for task in available_tasks if task.name in names]

    def find_related_build_task(self, task):
        build_tasks = []
        build_tasks_done = []
        for definition in self.project.definitions:
            if definition.name == task.name:
                build_tasks.append(definition)
                build_tasks_done.append(definition.name)
        if len(build_tasks_done) > 1:
            raise RuntimeError("Ambiguous build task {}".format(task.name))
        return build_tasks[0] if build_tasks else None

    def process_internal_deps(self, config, build_method=None, build_recursively=False):
        tasks_use = self.get_tasks_from_names(
            names=config.use, available_tasks=self.project.exports
        )
        for export_task in tasks_use:
            export_task_config, _ = self.process_export_task(
                task=export_task,
                targets_to_process=None,
                build_method=build_method,
                build_recursively=build_recursively,
            )
            export_task_config.type = []
            export_task_config.targets = []
            config.merge(context=self, configs=[export_task_config])

    def make_outpath(self):
        """
        Get where this build exports. (e.g. include/, bin/, etc.)

        Which is its own build directory.
        """
        if not self.context.options.export:
            return ""
        outpath = self.get_output_path()
        if not os.path.exists(outpath):
            os.makedirs(outpath)
        return outpath

    def make_outpath_lib(self):
        if not self.context.options.export:
            return ""
        outpath_lib = self.make_out_path()

        if not os.path.exists(outpath_lib):
            os.makedirs(outpath_lib)
        return outpath_lib

    def make_outpath_conf(self):
        """
        Get where the export writes what it exports.

        Which is `exports.pending/`, then renamed `exports/`.
        """
        if not self.context.options.export:
            return ""
        outpath_conf = self.make_output_path(PENDING_EXPORTS_DIRNAME)
        if not os.path.exists(outpath_conf):
            os.makedirs(outpath_conf)
        return outpath_conf

    def make_target_artifact(self, config, decorated_target, out_path=None):
        decorated_target_path = os.path.dirname(decorated_target)
        decorated_target_base = os.path.basename(decorated_target)

        if out_path is not None:
            target_path = os.path.join(out_path, decorated_target_path)
        else:
            target_path = decorated_target_path

        if "program" in config.type:
            if self.is_windows():
                target_artifact = "{}.exe".format(decorated_target_base)
            else:
                target_artifact = decorated_target_base
        else:
            if self.is_windows():
                target_artifact = "{}.lib".format(decorated_target_base)
            elif self.is_darwin():
                if self.is_config_shared(config):
                    target_artifact = "lib{}.dylib".format(decorated_target_base)
                else:
                    target_artifact = "lib{}.a".format(decorated_target_base)
            else:
                if self.is_config_shared(config):
                    target_artifact = "lib{}.so".format(decorated_target_base)
                else:
                    target_artifact = "lib{}.a".format(decorated_target_base)
        target_artifact_path = os.path.join(target_path, target_artifact)

        return target_artifact_path, target_path, target_artifact

    def update_export_config_from_build_config(self, export_config, build_config):

        out_path = self.make_out_path()

        export_config.targets = build_config.targets.copy()

        if build_config.header_only:
            export_config.header_only = True

        if not export_config.type:
            export_config.type = build_config.type.copy()

        if not export_config.artifacts_generators and build_config.artifacts_generators:
            export_config.artifacts_generators = (
                build_config.artifacts_generators.copy()
            )

        if not export_config.target_decorators and build_config.target_decorators:
            export_config.target_decorators = build_config.target_decorators.copy()

        target_names = export_config.targets.copy()
        model_config = export_config.copy()
        export_target_configs = []

        for target_name in target_names:
            export_target_config = model_config.copy()
            export_target_config.targets = [target_name]

            decorated_target = self.make_decorated_target_from_context(
                export_target_config, target_name
            )

            target_artifact_path, target_path, _ = self.make_target_artifact(
                config=export_target_config,
                decorated_target=decorated_target,
                out_path=out_path,
            )

            if not export_target_config.header_only:
                export_target_config.rpath_link.append(target_path)

            # Program are not meant to be exported.
            # A header-only library builds no binary.
            if (
                not "program" in export_target_config.type
                and not export_target_config.header_only
            ):
                if self.is_config_shared(export_target_config):
                    if target_artifact_path not in export_target_config.lib:
                        export_target_config.lib.append(target_artifact_path)
                    if target_path not in export_target_config.libpath:
                        export_target_config.libpath.append(target_path)
                else:
                    if target_artifact_path not in export_target_config.stlib:
                        export_target_config.stlib.append(target_artifact_path)
                    if target_path not in export_target_config.stlibpath:
                        export_target_config.stlibpath.append(target_path)

                module_index = self.make_module_index_path(
                    target_path, decorated_target
                )
                export_target_config.module_indices.append(module_index)

            artifacts_dev = self.make_binary_artifact_from_context(
                export_target_config,
                decorated_target,
                enable_dev_libs=True,
                enable_run_libs=True,
                enable_exes=False,
            )

            artifacts_run = self.make_binary_artifact_from_context(
                export_target_config,
                decorated_target,
                enable_dev_libs=False,
                enable_run_libs=True,
                enable_exes=True,
            )

            for artifact in helpers.filter_unique(artifacts_run + artifacts_dev):
                export_target_config.artifacts.append(
                    self.create_artifact(
                        path=artifact,
                        location="",
                        type=build_config.type[0],
                        scope="dev" if artifact not in artifacts_run else None,
                        target=target_name,
                        decorated_target=decorated_target,
                    )
                )

            module_index_artifacts = self.find_module_index_artifacts(decorated_target)

            for artifact in module_index_artifacts:
                export_target_config.artifacts.append(
                    self.create_artifact(
                        path=artifact,
                        location="",
                        type="module_index",
                        scope="dev",
                        target=target_name,
                        decorated_target=decorated_target,
                    )
                )

            export_target_config.artifacts = helpers.filter_unique(
                build_config.artifacts + export_target_config.artifacts
            )
            export_target_config.artifacts_dev = helpers.filter_unique(
                build_config.artifacts_dev
                + export_target_config.artifacts_dev
                + artifacts_dev
            )
            export_target_config.artifacts_run = helpers.filter_unique(
                build_config.artifacts_run
                + export_target_config.artifacts_run
                + artifacts_run
            )

            export_target_config.module_indices = helpers.filter_unique(
                build_config.module_indices + export_target_config.module_indices
            )

            export_target_config.rpath_link = helpers.filter_unique(
                build_config.rpath_link + export_target_config.rpath_link
            )
            export_target_config.packages = helpers.filter_unique(
                build_config.packages + export_target_config.packages
            )
            export_target_config.packages_dev = helpers.filter_unique(
                build_config.packages_dev + export_target_config.packages_dev
            )
            export_target_config.licenses = helpers.filter_unique(
                build_config.licenses + export_target_config.licenses
            )
            export_target_config.qmldirs = helpers.filter_unique(
                build_config.qmldirs + export_target_config.qmldirs
            )

            wfeatures = []
            if self.is_qt5_used(build_config):
                wfeatures.append("qt5")
            if self.is_qt6_used(build_config):
                wfeatures.append("qt6")

            export_target_config.wfeatures = helpers.filter_unique(
                build_config.wfeatures + export_target_config.wfeatures + wfeatures
            )

            export_config.merge(context=self, configs=[export_target_config])
            export_target_configs.append(export_target_config)

        return export_config, export_target_configs

    def process_external_deps(self, config):
        def callback(config, dep):
            if not self.deps_build:
                dep.use_export(self, config)
            else:
                dep.build(self, config)

        self.recursively_apply_to_deps(config, callback)

    def get_resolved_reference(self):
        """Get the resolved reference handed as a hint, if any."""
        return getattr(self.context.options, "resolved_reference", "")

    def create_artifact(
        self, path, location, type, scope=None, target=None, decorated_target=None
    ):
        repository = self.load_git_remote_origin_url()

        return Artifact(
            path=path,
            location=location,
            type=type,
            scope=scope,
            repository=repository,
            target=target,
            decorated_target=decorated_target,
            resolved=self.version.to_resolved_version(
                reference_hint=self.get_resolved_reference()
            ),
        )

    def generate_configuration(self, task):
        config = task.merge_configs(self)
        static_configs = self.project.read_configurations(self)
        config.merge(context=self, configs=static_configs)
        config.targets = self.get_targets_from_task(task)

        if task.templates:
            for template in task.templates:
                if template.target:
                    config.artifacts.append(
                        self.create_artifact(
                            path=template.target, location="", type="file"
                        )
                    )

        for license_path in config.licenses:
            license_artifact = self.create_artifact(
                path=license_path, location="", type="license"
            )
            if license_artifact not in config.artifacts:
                config.artifacts.append(license_artifact)

        return config

    def process_export_task(
        self,
        task,
        targets_to_process=None,
        build_method=None,
        build_recursively=False,
    ):
        config = self.generate_configuration(task=task)

        target_configs = []

        related_build_task = self.find_related_build_task(task=task)

        if related_build_task:
            related_build_config = self.process_build_task(
                task=related_build_task,
                targets_to_process=targets_to_process or config.targets,
                build_method=build_method,
                build_recursively=build_recursively,
            )

            config, target_configs = self.update_export_config_from_build_config(
                export_config=config, build_config=related_build_config
            )

        for c in [config] + target_configs:
            self.process_internal_deps(
                config=c,
                build_method=build_method if build_recursively else None,
                build_recursively=build_recursively,
            )

        for c in [config] + target_configs:
            self.process_external_deps(config=c)

        return config, target_configs

    def process_build_task(
        self,
        task,
        targets_to_process=None,
        build_method=None,
        build_recursively=False,
    ):
        config = self.generate_configuration(task=task)

        self.process_internal_deps(
            config=config,
            build_method=build_method if build_recursively else None,
            build_recursively=build_recursively,
        )

        self.process_external_deps(config=config)

        if build_method and task.name not in self.built_tasks:
            self.built_tasks.append(task.name)
            build_method(
                task=task,
                targets_to_process=targets_to_process or config.targets,
                config=config,
            )

        return config

    def iterate_over_task(
        self,
        task,
        targets_to_process=None,
        build_method=None,
        build_recursively=False,
    ):
        if task.export:
            if task.args is not None:
                config = self.generate_configuration(task=task)
                targets = helpers.filter_unique(
                    helpers.parameter_to_list(task.args["target"])
                )
                for target in targets:
                    artifact_file = self.create_artifact(
                        path=target, location="", type="file"
                    )
                    if artifact_file not in config.artifacts:
                        config.artifacts.append(artifact_file)
                return config, []
            else:
                return self.process_export_task(
                    task=task,
                    targets_to_process=targets_to_process,
                    build_method=build_method,
                    build_recursively=build_recursively,
                )
        else:
            return (
                self.process_build_task(
                    task=task,
                    targets_to_process=targets_to_process,
                    build_method=build_method,
                    build_recursively=build_recursively,
                ),
                [],
            )

    def make_cache_prefix(self):
        return "${GOLEM_CACHE_DIR}"

    def make_cache_dir_paths(self, paths):
        results = []
        for path in paths:
            new_path = path
            cache_prefix = self.make_cache_prefix()
            if not path.startswith(cache_prefix) and os.path.isabs(new_path):

                common_path = None

                for cache_dir in self.cache_configuration.locations:
                    try:
                        common_path = os.path.commonpath([path, cache_dir.location])
                    except Exception:
                        common_path = None
                    if common_path != cache_dir.location:
                        common_path = None
                    else:
                        break

                if common_path:
                    new_path = os.path.relpath(path=path, start=common_path)
                    new_path = os.path.join(cache_prefix, new_path)

            results.append(new_path)
        return results

    def translate_cache_dir_paths(self, paths):
        results = []
        for path in paths:
            new_path = path
            cache_prefix = self.make_cache_prefix()
            if path.startswith(cache_prefix):

                candidate_path = None

                for cache_dir in self.cache_configuration.locations:
                    candidate_path = path.replace(
                        cache_prefix, cache_dir.location, len(cache_prefix)
                    )
                    if not os.path.exists(candidate_path):
                        candidate_path = None
                    else:
                        break

                if candidate_path:
                    new_path = candidate_path
                # A path no cache contains keeps its prefix, deliberately. The
                # resource may have been purged since the configuration was
                # written, or written against cache locations this project does
                # not list. Downstream reads that as an artifact that is not
                # there: `get_expected_artifacts` runs `os.path.exists` over
                # these same translated paths, and `dep_command` rebuilds the
                # dependency on a miss. Refusing here would turn a state Golem
                # recovers from into a failure.

            results.append(new_path)
        return results

    @staticmethod
    def make_absolute_artifacts(artifacts, repo_path, out_path):
        results = []
        for artifact in artifacts:
            if not artifact.location:
                if artifact.type == "license":
                    artifact.location = repo_path
                else:
                    artifact.location = out_path
            results.append(artifact)
        return results

    def make_config_absolute(self, config, old_out_path, new_out_path):
        def make_absolute_paths(paths, base_path):
            results = []
            for path in paths:
                new_path = path
                cache_prefix = self.make_cache_prefix()
                if not os.path.isabs(new_path) and not path.startswith(cache_prefix):
                    new_path = os.path.join(base_path, new_path)
                results.append(new_path)
            return results

        def replace_paths(paths, old_path, new_path):
            results = []
            for path in paths:
                if path != old_path:
                    results.append(path)
                else:
                    results.append(new_path)
            return results

        config.artifacts_dev = make_absolute_paths(config.artifacts_dev, new_out_path)
        config.artifacts_run = make_absolute_paths(config.artifacts_run, new_out_path)
        config.licenses = make_absolute_paths(config.licenses, self.get_project_dir())
        config.qmldirs = make_absolute_paths(config.qmldirs, self.get_project_dir())
        config.rpath_link = replace_paths(config.rpath_link, old_out_path, new_out_path)

        config.lib = replace_paths(config.lib, old_out_path, new_out_path)
        config.stlib = replace_paths(config.stlib, old_out_path, new_out_path)
        config.libpath = replace_paths(config.libpath, old_out_path, new_out_path)
        config.stlibpath = replace_paths(config.stlibpath, old_out_path, new_out_path)
        config.artifacts = Context.make_absolute_artifacts(
            artifacts=config.artifacts,
            repo_path=self.get_project_dir(),
            out_path=new_out_path,
        )

    def write_config_file(self, task, config, target):
        export_path = self.make_outpath()
        export_path_lib = self.make_outpath_lib()
        export_path_conf = self.make_outpath_conf()

        config.includes = []
        config.isystems += [os.path.join(export_path, "include")]

        out_path = self.make_out_path()
        self.make_config_absolute(
            config=config, old_out_path=out_path, new_out_path=export_path_lib
        )

        config_subpath = self.make_dep_artifact_subpath(
            task.name, target, self.load_git_remote_origin_url()
        )

        outpath_target = os.path.join(export_path_conf, config_subpath)

        helpers.make_directory(os.path.dirname(outpath_target))

        ExportedConfiguration.save_file(
            path=outpath_target,
            project=self.project,
            configuration=config,
            context=self,
        )

    def find_corresponding_targets_to_exports(self, exports):
        targets = []
        targets_done = []
        for export in exports:
            for target in self.project.definitions:
                if target.name == export.name and target.name not in targets_done:
                    targets.append(target)
                    targets_done.append(target.name)
        return targets

    def resolve_subtrees(self):
        """
        Resolve every dependency in scope, each resolving its own dependencies.
        """
        self.refuse_invalid_targets()

        for dep in self.list_dependencies_in_scope():
            self.resolve_subtree(dep)

    def write_exports(self):
        """
        Write what this build exports.

        This includes:
        - one configuration per target asked
        - the manifest

        First, it writes into `exports.pending/`, then moves it under `exports/`.

        The first export generates an `exports/` that is complete. A later one (e.g.
        another consumer asking another target of this build) adds its files to what is
        there, since the targets a build was asked accumulate.
        """
        for task, targets_to_process in self.get_tasks_and_targets_to_process():
            _, target_configs = self.iterate_over_task(
                task=task, targets_to_process=targets_to_process
            )
            for target_config in target_configs:
                # The definition yields one configuration per target, for all the
                # targets. So this is where the narrowing is applied.
                if target_config.targets[0] not in targets_to_process:
                    continue
                self.write_config_file(
                    task=task,
                    config=target_config,
                    target=target_config.targets[0],
                )
        self.write_export_manifest()

        pending = self.make_output_path(PENDING_EXPORTS_DIRNAME)
        complete = self.make_output_path(EXPORTS_DIRNAME)
        if not os.path.isdir(complete):
            os.rename(pending, complete)
            return

        # The export manifest holds the list of the exported configurations.
        # Therefore, it must be copied last to avoid advertising for a content that
        # isn't copied yet. And doing so, avoids an inconsistent state on crash.
        manifest_name = self.make_dep_manifest_subpath()
        shutil.copytree(
            pending,
            complete,
            dirs_exist_ok=True,
            ignore=lambda directory, names: (
                [manifest_name] if directory == pending else []
            ),
        )
        shutil.copy2(
            os.path.join(pending, manifest_name),
            os.path.join(complete, manifest_name),
        )
        helpers.remove_tree(pending)

    def make_export_manifest(self):
        """
        Make a manifest containing all the exports and defaults.

        Useful to let a consumer project know what it can ask for.
        """
        exports = {
            export.name: self.get_targets_from_task(export)
            for export in self.project.exports
        }

        return ExportManifest(
            exports=exports, default=list(self.project.default_exports)
        )

    def refuse_an_export_with_no_declared_library(self):
        """
        Refuse an export with no library to export, unless it is header-only.

        An export publishes what a library built. But there is nothing to publish if
        there isn't a library for the export. A header-only export is the exception,
        since there is often nothing to build in this situation.
        """
        for export in self.project.exports:
            if export.header_only:
                continue

            library_definition = self.find_exported_library(export)

            # Normalising gave every export a library, so what is asked here is
            # whether the project declared one, not whether there is one.
            if library_definition is not None and not library_definition.implicit:
                continue

            raise RuntimeError(
                "Export '{}' is not header-only, and the project declares no "
                "library of that name for it to export".format(export.name)
            )

    def refuse_an_export_target_no_library_builds(self):
        """
        Refuse an export naming a target its library does not build.

        An export's targets are a view of the library's, therefore they can only narrow
        them. And an export naming no targets takes the library's.

        But an export with no library explicitely declared, has an implicit library with
        an implicit target. Therefore, an export is always a view on something.

        It means that an export can define no targets. But if it does, the targets have
        to be a subset of either the ones explicitely declared on the library, or the
        implicit associated to the implicit library.
        """
        for export in self.project.exports:
            declared_targets = export.merge_configs(self).targets

            # An export can't disagree with its library if targets are left undeclared.
            if not declared_targets:
                continue

            library_definition = self.find_exported_library(export)

            # If the library isn't declared, the implicit library carries an implicit
            # target that matches the name of the library, and therefore the name of the
            # export since this is how an export is matched to its library.
            built = (
                self.get_targets_from_task(library_definition)
                if library_definition is not None
                else [export.name]
            )
            unbuilt = [target for target in declared_targets if target not in built]

            if unbuilt:
                raise RuntimeError(
                    "Export '{}' names the targets {}, and the library it "
                    "exports builds {}".format(
                        export.name, ", ".join(unbuilt), ", ".join(built)
                    )
                )

    @staticmethod
    def refuse_duplicates_among_targets(targets_by_task):
        """
        Refuse a target declared twice accross tasks.

        The check requires to merge the configurations, so two names a
        condition keeps apart are not taken for one.
        """
        owners = {}

        for task, targets in targets_by_task.items():
            for target in targets:
                if target in owners:
                    raise RuntimeError(
                        "target '{}' is declared by {} and by {}".format(
                            target, owners[target], task
                        )
                    )
                owners[target] = task

    def write_export_manifest(self):
        """
        Write the export manifest, beside the configurations.

        It lists the exports and defaults defined in the project.
        """
        path = os.path.join(self.make_outpath_conf(), self.make_dep_manifest_subpath())

        self.make_export_manifest().write(path)

    def get_tasks_of_the_pass(self):
        """
        Name the tasks this run works on.

        Definitions (non-export ones) by default.

        Exports when told to produce an export tree and not to build.
        """
        return (
            self.project.definitions
            if (not self.context.options.export or self.build_on)
            else self.project.exports
        )

    def map_name_to_objects(self, names, objects, object_name):
        mapped_objects = []
        for name in names:
            found_objects = [obj for obj in objects if name == obj.name]
            if found_objects:
                mapped_objects.append(found_objects[0])
            else:
                found_objects = [
                    obj for obj in self.project.exports if name == obj.name
                ]
                if not found_objects:
                    raise RuntimeError(
                        'Can\'t find any {} configuration named "{}"'.format(
                            object_name, name
                        )
                    )

        return mapped_objects

    def get_tasks_and_targets_to_process(self, available_tasks=None):
        if available_tasks is None:
            available_tasks = self.get_tasks_of_the_pass()

        targets_to_process = self.narrow_to_the_targets_of_this_pass(
            self.resolve_selected_targets(), available_tasks
        )

        return self.get_tasks_from_targets(
            targets=targets_to_process,
            available_tasks=available_tasks,
        )

    class PackageTaskTargets:
        def __init__(self, export_task, targets):
            self.export_task = export_task
            self.targets = targets
            self.config = None

        def append(self, targets):
            self.targets = helpers.filter_unique(self.targets.copy() + targets.copy())

        def generate_config(self, context):
            config, _ = context.iterate_over_task(
                task=self.export_task, targets_to_process=self.targets
            )
            config.artifacts = Context.make_absolute_artifacts(
                artifacts=config.artifacts,
                repo_path=os.path.abspath(context.get_project_dir()),
                out_path=os.path.abspath(context.make_out_path()),
            )
            self.config = config

    class PackageBuildContext:
        def __init__(self, context, package, task, targets):
            self.context = context
            self.package = package
            self.tasks_and_targets = dict()
            self.append(task=task, targets=targets)
            self.configuration = Configuration()
            self.targets_and_configs = dict()

        def append(self, task, targets):
            if task.name not in self.tasks_and_targets:
                self.tasks_and_targets[task.name] = Context.PackageTaskTargets(
                    export_task=self.context.make_export_task(task), targets=targets
                )
            else:
                self.tasks_and_targets[task.name].append(targets=targets)

        def process_config(self):
            for _, task_targets in self.tasks_and_targets.items():
                task_targets.generate_config(context=self.context)
                self.configuration.merge(
                    context=self.context, configs=[task_targets.config]
                )
                for target_name in task_targets.config.targets:
                    self.targets_and_configs[target_name] = task_targets.config

    def make_export_task(self, task):
        found_export_task = None
        for export_task in self.project.exports:
            if task.name == export_task.name:
                found_export_task = export_task
                break

        if not found_export_task:
            found_export_task = Definition(
                type=None, export=True, name=task.name, args=task.args
            )
        return found_export_task

    def get_packages_to_process(self, selected_packages=None):

        packages_to_process = dict()
        tasks_and_targets = self.get_tasks_and_targets_to_process(
            available_tasks=self.project.definitions
        )
        for task, targets in tasks_and_targets:
            for package in self.project.packages:
                task_targets = (
                    self.get_targets_from_task(task=task) if not targets else targets
                )

                intersection_targets_package_targets = list(
                    set(task_targets) & set(package.targets)
                )

                if not intersection_targets_package_targets:
                    continue

                if package.name not in packages_to_process:
                    packages_to_process[package.name] = Context.PackageBuildContext(
                        context=self,
                        package=package,
                        task=task,
                        targets=intersection_targets_package_targets,
                    )
                    continue

                packages_to_process[package.name].append(
                    task=task, targets=intersection_targets_package_targets
                )

        return list(packages_to_process.values())

    def list_selected_packages(self):
        return (
            self.context.options.packages.split(",")
            if self.context.options.packages
            else [package.name for package in self.project.packages]
        )

    def requirements(self):
        if self.is_windows():
            self.requirements_windows()
        elif self.is_darwin():
            self.requirements_darwin()
        elif self.is_linux():
            self.requirements_debian()

    def requirements_windows(self):
        pass

    def requirements_darwin(self):
        pass

    def requirements_debian_install(self, packages):
        packages = list(sorted(set(packages)))
        print("Packages required to be installed: {}".format(packages))
        print("Looking for installed packages...")

        packages_to_install = []
        found_installed_packages = []
        installed_packages = subprocess.check_output(["apt", "list", "--installed"])
        installed_packages = helpers.decode_output(installed_packages)
        for package in packages:
            if installed_packages.find(package + "/") == -1:
                packages_to_install.append(package)
            else:
                found_installed_packages.append(package)

        if len(found_installed_packages) > 0:
            print(
                "Found already installed packages: {}".format(found_installed_packages)
            )

        if len(packages_to_install) > 0:
            print("Install the following packages: {}".format(packages_to_install))
            helpers.run_task(["sudo", "apt", "install", "-y"] + packages_to_install)
        else:
            print("Nothing to install")

    def requirements_debian(self):
        packages_dev = []
        packages = []

        tasks_and_targets = self.get_tasks_and_targets_to_process()
        for task, targets_to_process in tasks_and_targets:
            config, _ = self.iterate_over_task(
                task=task, targets_to_process=targets_to_process
            )
            packages_dev += config.packages_dev
            packages += config.packages

        packages = packages_dev if len(packages_dev) > 0 else packages

        self.requirements_debian_install(packages)

        print("Done")

    def build_dependencies_from_the_lock(self):
        """
        Build every dependency the lock records, deepest first, one build per entry.

        One build covers every arrow pointing at the entry, the selections travelling
        to the child which adds them together.
        """
        if self.lock is None:
            return

        for entry_id in reversed(
            self.lock.list_entry_ids_in_the_subtree(self.lock.dependencies)
        ):
            self.make_dep_build_ready(
                Dependency.from_lock_entry(
                    self.lock.entry(entry_id),
                    self.lock.list_arrows_pointing_at(entry_id),
                ),
                "build",
            )

    def dependencies(self):
        self.build_dependencies_from_the_lock()

        tasks_and_targets = self.get_tasks_and_targets_to_process()
        for task, targets_to_process in tasks_and_targets:
            config, _ = self.iterate_over_task(
                task=task, targets_to_process=targets_to_process
            )

            if not self.context.options.no_copy_artifacts and self.deps_build:
                binary_artifacts = [
                    a
                    for a in config.artifacts.copy()
                    if a.type in ["library", "program"]
                ]

                for binary_artifact in binary_artifacts:
                    binary_artifact.location = self.make_out_path()

                if self.is_darwin():
                    self.patch_darwin_binary_artifacts(
                        binary_artifacts=binary_artifacts,
                        prefix_path="@executable_path",
                    )
                elif self.is_linux():
                    self.patch_linux_binary_artifacts(
                        binary_artifacts=binary_artifacts,
                        prefix_path="$ORIGIN",
                        relative_path=True,
                    )

    def patch_darwin_binary_artifacts(
        self,
        binary_artifacts,
        prefix_path=None,
        source_artifacts=[],
        relative_path=False,
    ):

        if not self.is_darwin():
            raise RuntimeError("Patching binary artifacts only works on macOS")

        path_patched = list()
        for binary_artifact in binary_artifacts:
            real_path_artifact = os.path.realpath(binary_artifact.absolute_path)
            _, extension = os.path.splitext(real_path_artifact)

            if real_path_artifact in path_patched:
                continue
            path_patched.append(real_path_artifact)

            if not os.path.exists(binary_artifact.absolute_path):
                continue

            print("otool -L {}".format(binary_artifact.absolute_path))
            otool_infos = subprocess.check_output(
                ["otool", "-L", binary_artifact.absolute_path],
                cwd=self.get_build_path(),
            ).decode("utf-8")
            paths = re.findall(r"^\s*(.*) \(", otool_infos, re.MULTILINE)

            id_path = ""
            lib_paths = ""

            if not paths:
                continue

            is_static_library = binary_artifact.type in ["library"] and extension in [
                ".a"
            ]
            is_shared_library = (
                binary_artifact.type in ["library"] and not is_static_library
            )
            is_program = binary_artifact.type in ["program"]

            if is_shared_library:
                id_path = paths[0]
                if len(paths) > 1:
                    lib_paths = paths[1:]
            elif is_program or is_static_library:
                lib_paths = paths

            if not id_path and is_shared_library:
                continue

            print("ID: {}".format(id_path))
            if id_path:
                id_path_basename = os.path.basename(id_path)
                binary_artifact_dirname = os.path.dirname(binary_artifact.absolute_path)
                if prefix_path:
                    binary_artifact_dirname = os.path.dirname(
                        os.path.join(prefix_path, binary_artifact.path)
                    )
                expected_binary_artifact_id = os.path.join(
                    binary_artifact_dirname, id_path_basename
                )
                if id_path != expected_binary_artifact_id:
                    print("Change ID to {}".format(expected_binary_artifact_id))
                    helpers.run_task(
                        [
                            "install_name_tool",
                            "-id",
                            expected_binary_artifact_id,
                            binary_artifact.absolute_path,
                        ],
                        cwd=self.get_build_path(),
                    )

            print("Dependencies: {}".format(lib_paths))

            for lib_path in lib_paths:
                lib_basename = os.path.basename(lib_path)

                found_artifact = None
                for binary_artifact_bis in binary_artifacts + source_artifacts:
                    if (
                        os.path.basename(binary_artifact_bis.absolute_path)
                        == lib_basename
                    ):
                        found_artifact = binary_artifact_bis
                        break

                if found_artifact is None:
                    continue

                expected_lib_path = found_artifact.absolute_path
                if relative_path:
                    expected_lib_path = os.path.relpath(
                        path=found_artifact.absolute_path,
                        start=os.path.dirname(binary_artifact.absolute_path),
                    )
                    if prefix_path:
                        expected_lib_path = os.path.join(prefix_path, expected_lib_path)
                else:
                    if prefix_path:
                        expected_lib_path = os.path.join(
                            prefix_path, found_artifact.path
                        )

                if expected_lib_path == lib_path:
                    continue

                print(
                    "Change dependency path {} -> {}".format(
                        lib_path, expected_lib_path
                    )
                )
                helpers.run_task(
                    [
                        "install_name_tool",
                        "-change",
                        lib_path,
                        expected_lib_path,
                        binary_artifact.absolute_path,
                    ],
                    cwd=self.get_build_path(),
                )

    def patch_linux_binary_artifacts(
        self,
        binary_artifacts,
        prefix_path=None,
        source_artifacts=[],
        relative_path=False,
        search_paths=None,
        libraries=None,
        simulate=False,
    ):

        if not self.is_linux():
            raise RuntimeError("Patching binary artifacts only works on linux")

        patchelf_command = ["patchelf"]
        if self.is_flatpak():
            patchelf_command = ["flatpak-spawn", "--host"] + patchelf_command

        rpath_results = list()
        path_patched = list()
        for binary_artifact in binary_artifacts:
            real_path_artifact = os.path.realpath(binary_artifact.absolute_path)
            _, extension = os.path.splitext(real_path_artifact)

            if real_path_artifact in path_patched:
                continue
            path_patched.append(real_path_artifact)

            if not os.path.exists(binary_artifact.absolute_path) and not simulate:
                continue

            is_static_library = binary_artifact.type in ["library"] and extension in [
                ".a"
            ]

            if is_static_library:
                continue

            library_list = list()

            if libraries is None and os.path.exists(binary_artifact.absolute_path):
                readelf_infos = subprocess.check_output(
                    ["readelf", "-d", binary_artifact.absolute_path],
                    cwd=self.get_build_path(),
                ).decode("utf-8")
                library_list = re.findall(
                    r"^.*NEEDED\)\s*Shared library: \[([^\]]*)\]",
                    readelf_infos,
                    re.MULTILINE,
                )
            else:
                library_list = libraries.copy()

            if not library_list:
                continue

            if search_paths is None:
                search_paths = list()
                if "QTLIBS" in self.context.env and os.path.exists(
                    self.context.env.QTLIBS
                ):
                    search_paths = [self.context.env.QTLIBS]

            lib_paths = list()

            for library in library_list:

                found_artifact = None
                for binary_artifact_bis in binary_artifacts + source_artifacts:
                    if binary_artifact_bis.type not in ["library"]:
                        continue
                    if os.path.basename(binary_artifact_bis.absolute_path) == library:
                        found_artifact = binary_artifact_bis
                        break

                if found_artifact is None:
                    for search_path in search_paths:
                        if os.path.exists(os.path.join(search_path, library)):
                            if search_path not in lib_paths:
                                lib_paths.append(search_path)
                    continue

                expected_lib_path = found_artifact.absolute_path
                if relative_path:
                    expected_lib_path = os.path.relpath(
                        path=found_artifact.absolute_path,
                        start=os.path.dirname(binary_artifact.absolute_path),
                    )
                    if prefix_path:
                        expected_lib_path = os.path.join(prefix_path, expected_lib_path)
                else:
                    if prefix_path:
                        expected_lib_path = os.path.join(
                            prefix_path, found_artifact.path
                        )

                expected_lib_path = os.path.dirname(expected_lib_path)
                if expected_lib_path not in lib_paths:
                    lib_paths.append(expected_lib_path)

            total_diff = lib_paths.copy()

            if not simulate:
                current_rpath = (
                    subprocess.check_output(
                        patchelf_command
                        + ["--print-rpath", binary_artifact.absolute_path],
                        cwd=self.get_build_path(),
                    )
                    .decode("utf-8")
                    .splitlines()[0]
                )

                current_rpath = current_rpath.split(":") if current_rpath else []

                diff_list1_list2 = list(set(current_rpath) - set(lib_paths))
                diff_list2_list1 = list(set(lib_paths) - set(current_rpath))
                total_diff = diff_list1_list2 + diff_list2_list1

            if lib_paths:
                rpath = ":".join(lib_paths)
                if not simulate and total_diff:
                    print(
                        "Set rpath {} to {}".format(
                            rpath, binary_artifact.absolute_path
                        )
                    )
                    helpers.run_task(
                        patchelf_command
                        + ["--set-rpath", rpath, binary_artifact.absolute_path],
                        cwd=self.get_build_path(),
                    )
                rpath_results += lib_paths
            else:
                if not simulate and total_diff:
                    print("Remove rpath from {}".format(binary_artifact.absolute_path))
                    helpers.run_task(
                        patchelf_command
                        + ["--remove-rpath", binary_artifact.absolute_path],
                        cwd=self.get_build_path(),
                    )
                rpath_results += []

        return rpath_results

    def package(self):

        print("Check asked package")

        packages_to_process = self.get_packages_to_process()

        if not packages_to_process:
            raise RuntimeError(
                "Can't find any package associated to the targets: {}".format(
                    self.context.options.targets
                )
            )

        for package_build_context in packages_to_process:
            package_build_context.process_config()
            if self.is_windows():
                package_msi(self=self, package_build_context=package_build_context)
            elif self.is_darwin():
                package_dmg(self=self, package_build_context=package_build_context)
            elif self.is_linux():
                self.package_debian(package_build_context=package_build_context)

    def package_darwin(self, package_build_context):
        raise RuntimeError("Not implemented yet")

    def get_target_artifacts(self, target):
        config = target.merge_configs(self)
        artifacts_list = []

        def internal(config, dep, artifacts_list=artifacts_list):
            artifacts_list += self.list_dep_binary_artifacts(config, dep)

        self.recursively_apply_to_deps(config, internal)

        return artifacts_list + self.list_target_binary_artifacts(config, target)

    def package_debian(self, package_build_context):

        print("Check package's targets")

        patchelf_command = ["patchelf"]
        if self.is_flatpak():
            patchelf_command = ["flatpak-spawn", "--host"] + patchelf_command

        depends = package_build_context.configuration.packages.copy()
        depends = helpers.filter_unique(depends)

        deb_package = package_build_context.package.deb_package
        depends = helpers.filter_unique(deb_package.depends + depends)

        # Don't run this script as root

        print("Gather package metadata")
        prefix = "/usr/local" if deb_package.prefix is None else deb_package.prefix

        subdirectory = prefix

        if deb_package.subdirectory:
            subdirectory = os.path.join(prefix, deb_package.subdirectory)

        package_name = package_build_context.package.name
        package_section = deb_package.section
        package_priority = deb_package.priority
        package_maintainer = deb_package.maintainer
        package_description = deb_package.description
        package_homepage = deb_package.homepage

        version = Version(
            working_dir=self.get_project_dir(), build_number=self.get_build_number()
        )

        build_number = self.get_build_number(default=0)
        package_version = version.semver

        package_arch = self.get_arch_for_linux()
        package_depends = ", ".join(depends)

        print("Clean-up")
        package_directory = self.make_output_path("dist")
        helpers.remove_tree(package_directory)

        # Install documentation

        # Compression man pages

        # Copy systemd unit if any

        print("Prepare package")
        package_directory = helpers.make_directory(package_directory)

        prefix_directory = os.path.realpath(
            helpers.make_directory(package_directory, "." + prefix)
        )

        subdirectory_directory = os.path.realpath(
            helpers.make_directory(package_directory, "." + subdirectory)
        )

        helpers.make_directory(subdirectory_directory)

        package_copy_skeleton = None

        if deb_package.copy_skeleton:
            for pair in deb_package.copy_skeleton:
                if not isinstance(pair, tuple) or len(pair) != 2:
                    raise RuntimeError(
                        "Package bad type in copy_skeleton: have to be tuple of size 2 (from path, to path)"
                    )

            package_copy_skeleton = [
                (
                    os.path.join(self.get_project_dir(), path_pair[0]),
                    os.path.join(prefix_directory, path_pair[1]),
                )
                for path_pair in deb_package.copy_skeleton
            ]

            for pair in package_copy_skeleton:
                if not os.path.exists(pair[0]):
                    raise RuntimeError(
                        "Package copy_skeleton source path doesn't exist: {}".format(
                            pair[0]
                        )
                    )

            for pair in package_copy_skeleton:
                if os.path.isdir(pair[0]):
                    helpers.make_directory(pair[1])
                    helpers.copy_tree(pair[0], pair[1])
                else:
                    helpers.make_directory(os.path.dirname(pair[1]))
                    helpers.copy_file(pair[0], pair[1])

        package_skeleton = None

        if deb_package.skeleton:
            package_skeleton = os.path.join(
                self.get_project_dir(), deb_package.skeleton
            )

        if package_skeleton and not os.path.exists(package_skeleton):
            raise RuntimeError(
                "Package skeleton directory doesn't exist: {}".format(package_skeleton)
            )

        if package_skeleton:
            helpers.copy_tree(package_skeleton, prefix_directory)

        package_control = None

        if deb_package.control:
            package_control = os.path.join(self.get_project_dir(), deb_package.control)

        if package_control and not os.path.exists(package_control):
            raise RuntimeError(
                "Package control directory doesn't exist: {}".format(package_control)
            )

        debian_directory = helpers.make_directory(package_directory, "DEBIAN")

        if package_control:
            helpers.copy_tree(package_control, debian_directory)

        artifacts = package_build_context.configuration.artifacts.copy()
        artifacts = [artifact for artifact in artifacts if artifact.scope is None]

        binary_artifacts = list()

        for artifact in artifacts:
            local_dir = "bin"
            if artifact.type == "library":
                local_dir = "lib"
            elif artifact.type == "program":
                local_dir = "bin"
            elif artifact.type == "license":
                if artifact.location != self.get_project_dir():
                    dep_id = self.find_dependency_id(artifact.location)
                    local_dir = os.path.join(
                        "share",
                        "doc",
                        package_build_context.package.name,
                        "licenses",
                        dep_id,
                    )
                else:
                    local_dir = os.path.join(
                        "share", "doc", package_build_context.package.name, "licenses"
                    )
            else:
                local_dir = "share"

            artifact_filename = os.path.basename(artifact.path)
            artifact_dirname = os.path.dirname(artifact.path)
            if artifact_dirname:
                local_dir = ""

            dst_directory = os.path.realpath(
                helpers.make_directory(
                    subdirectory_directory, os.path.join(artifact_dirname, local_dir)
                )
            )

            src = artifact.absolute_path
            dst = os.path.abspath(os.path.join(dst_directory, artifact_filename))
            dst_dir = os.path.dirname(dst)
            if not os.path.exists(dst_dir):
                print("Creating directories {}".format(dst_dir))
                os.makedirs(dst_dir)
            print("Copying {} to {}".format(src, dst))
            helpers.copy_file(src, dst)
            artifact.path = os.path.join(artifact_dirname, local_dir, artifact_filename)
            artifact.location = os.path.realpath(subdirectory_directory)
            if artifact.type in ["library", "program"]:
                binary_artifacts.append(artifact)

        # Strip binaries, libraries, archives

        if (self.is_release() and package_build_context.package.stripping is None) or (
            package_build_context.package.stripping is not None
            and package_build_context.package.stripping
        ):
            for artifact in artifacts:
                if artifact.type not in ["library", "program"]:
                    continue
                print("Stripping {}".format(artifact.absolute_path))
                helpers.run_task(
                    ["strip", artifact.absolute_path], cwd=subdirectory_directory
                )

        repository = self.load_git_remote_origin_url()
        targets_binaries = []
        targets_libpaths = ["lib"]
        target_programs = []
        qt_binaries = []
        for artifact in artifacts:
            if artifact.type in ["library", "program"]:
                if (
                    artifact.target in package_build_context.package.targets
                    and artifact.repository == repository
                ):
                    targets_binaries.append(artifact.path)

                    target_config = None
                    if artifact.target in package_build_context.targets_and_configs:
                        target_config = package_build_context.targets_and_configs[
                            artifact.target
                        ]

                    if target_config and self.is_qt_enabled(config=target_config):
                        qt_binaries.append(artifact.path)

                    if artifact.type in ["program"]:
                        target_programs.append(artifact.path)

            if artifact.type in ["library"]:
                target_path = os.path.dirname(artifact.path)
                if target_path:
                    targets_libpaths.append(target_path)

        targets_binaries = helpers.filter_unique(targets_binaries)
        targets_libpaths = helpers.filter_unique(targets_libpaths)

        for artifact in artifacts:
            if artifact.type not in ["library", "program"]:
                continue
            print("Remove rpath {}".format(artifact.absolute_path))
            helpers.run_task(
                patchelf_command + ["--remove-rpath", artifact.absolute_path],
                cwd=subdirectory_directory,
            )

        targets_binaries_real_paths = list()
        unique_targets_binaries = list()
        for binary in targets_binaries:
            real_path = os.path.realpath(os.path.join(subdirectory_directory, binary))
            if real_path in targets_binaries_real_paths:
                continue
            targets_binaries_real_paths.append(real_path)
            unique_targets_binaries.append(binary)
        targets_binaries_symlinks = list()

        qt_targets_binaries_real_paths = list()
        qt_unique_targets_binaries = list()
        for binary in qt_binaries:
            real_path = os.path.realpath(os.path.join(subdirectory_directory, binary))
            if real_path in qt_targets_binaries_real_paths:
                continue
            qt_targets_binaries_real_paths.append(real_path)
            qt_unique_targets_binaries.append(binary)

        if self.is_qt_enabled(package_build_context.configuration):
            if not self.context.env.QMAKE:
                raise RuntimeError("Can't find path to qmake")
            if not self.context.env.QTLIBS:
                raise RuntimeError("Can't find path to Qt libraries")
            for binary in unique_targets_binaries:

                if binary not in qt_unique_targets_binaries:
                    print("{} is not a Qt binary".format(binary))
                    continue

                print("Run linuxdeployqt {}".format(binary))

                real_path = os.path.realpath(
                    os.path.join(subdirectory_directory, binary)
                )
                if not os.path.exists(real_path):
                    raise RuntimeError("Cannot find binary path {}".format(real_path))

                binary_dir = os.path.dirname(binary)
                binary_filename = os.path.basename(binary)
                if os.path.basename(binary_dir) not in ["bin", "lib"]:
                    local_dir = ""
                    found_artifact = None
                    for artifact in artifacts:
                        if artifact.path == binary:
                            found_artifact = artifact

                    if not found_artifact:
                        raise Exception(
                            "Cannot find artifact corresponding to {}".format(binary)
                        )

                    if found_artifact.type == "library":
                        local_dir = "lib"
                    else:
                        local_dir = "bin"

                    symlink_path = os.path.join(
                        subdirectory_directory, local_dir, binary_filename
                    )
                    os.symlink(
                        os.path.join(subdirectory_directory, binary), symlink_path
                    )
                    targets_binaries_symlinks.append(symlink_path)
                    binary = symlink_path

                command_env = os.environ.copy()
                ld_lib_path = "LD_LIBRARY_PATH"
                if ld_lib_path not in command_env:
                    command_env[ld_lib_path] = ""
                command_env[ld_lib_path] = ":".join(
                    [
                        os.path.join(subdirectory_directory, path)
                        for path in targets_libpaths
                    ]
                    + [self.context.env.QTLIBS]
                ) + (":" + command_env[ld_lib_path] if command_env[ld_lib_path] else "")

                helpers.run_task(
                    ["linuxdeployqt", binary, "-qmake=" + self.context.env.QMAKE[0]]
                    + [
                        "-qmldir={}".format(
                            os.path.realpath(
                                os.path.join(self.get_project_dir(), qmldir)
                            )
                        )
                        for qmldir in package_build_context.configuration.qmldirs
                    ],
                    cwd=subdirectory_directory,
                    env=command_env,
                )

                app_run_binary_dir = os.path.join(os.path.dirname(binary), "AppRun")
                if os.path.exists(app_run_binary_dir):
                    os.remove(app_run_binary_dir)

                app_run_root = os.path.join(subdirectory_directory, "AppRun")
                if os.path.exists(app_run_root):
                    os.remove(app_run_root)

                app_run_parent = os.path.join(subdirectory_directory, "..", "AppRun")
                if os.path.exists(app_run_parent):
                    os.remove(app_run_parent)

            qt_conf_path = os.path.join(subdirectory_directory, "bin", "qt.conf")
            if not os.path.exists(qt_conf_path):
                with open(qt_conf_path, "w") as qt_conf_file:
                    qt_conf_file.writelines(
                        [
                            "[Paths]\n",  # Header
                            "Prefix = ../\n",  # Prefix
                            "Plugins = plugins\n",  # Plugin
                            "Imports = qml\n",  # QML imports
                            "Qml2Imports = qml\n",  # QML imports
                        ]
                    )

        for symlink_path in targets_binaries_symlinks:
            os.remove(symlink_path)

        rpath = ":".join(
            [os.path.join(subdirectory, path) for path in targets_libpaths]
        )

        if deb_package.rpath:
            rpath = deb_package.rpath

        if rpath:
            print("RPATH is set on {}".format(rpath))
        else:
            print("No RPATH defined")

        if rpath:
            for artifact in artifacts:
                if artifact.type not in ["library", "program"]:
                    continue
                print("Set rpath on file {}".format(artifact.absolute_path))
                helpers.run_task(
                    patchelf_command + ["--set-rpath", rpath, artifact.absolute_path],
                    cwd=subdirectory_directory,
                )
        else:
            for artifact in artifacts:
                if artifact.type not in ["library", "program"]:
                    continue
                print("Remove rpath {}".format(artifact.absolute_path))
                helpers.run_task(
                    patchelf_command + ["--remove-rpath", artifact.absolute_path],
                    cwd=subdirectory_directory,
                )

        all_prefix_files = []
        for dirpath, dirnames, filenames in os.walk(subdirectory_directory):
            all_prefix_files.extend(
                [
                    os.path.realpath(os.path.join(dirpath, filename))
                    for filename in filenames
                ]
            )

        template_tempoary_dir = self.make_build_path("dist_templates")
        helpers.make_directory(template_tempoary_dir)

        for template in deb_package.templates:
            template_path = os.path.join(prefix_directory, template)

            if not os.path.exists(str(template_path)):
                raise RuntimeError(
                    "Cannot find any template file at {}".format(str(template_path))
                )

            tmp_path = os.path.join(template_tempoary_dir, template)
            helpers.make_directory(os.path.dirname(tmp_path))
            helpers.copy_file(template_path, tmp_path)
            os.remove(template_path)

            template_src = self.context.root.find_node(tmp_path)
            template_dst = self.context.root.find_or_declare(template_path)

            self.context(
                features="subst",
                source=template_src,
                target=template_dst,
                LIBRARY_PATHS=str(rpath),
                BINARY_PATH=str(os.path.join(subdirectory, target_programs[0])),
                NAME=str(package_build_context.package.name),
                PREFIX=str(prefix),
                SUBDIRECTORY=str(subdirectory),
            )

        class make_executable(Task.Task):
            always_run = True
            run_str = "chmod +x ${SRC}"

        def create_task_make_executable(path):
            task = make_executable(env=self.context.env)
            task.set_inputs(path)
            self.context.add_to_group(task)

        debian_template_tempoary_dir = self.make_build_path("dist_templates_debian")
        helpers.make_directory(debian_template_tempoary_dir)

        for dirpath, dirnames, filenames in os.walk(debian_directory):
            for filename in filenames:
                if filename not in [
                    "conffiles",
                    "postinst",
                    "postrm",
                    "preinst",
                    "prerm",
                ]:
                    continue

                template_path = os.path.join(dirpath, filename)
                tmp_path = os.path.join(debian_template_tempoary_dir, filename)
                helpers.make_directory(os.path.dirname(tmp_path))
                helpers.copy_file(template_path, tmp_path)
                os.remove(template_path)

                template_src = self.context.root.find_node(tmp_path)
                template_dst = self.context.root.find_or_declare(template_path)

                self.context(
                    features="subst",
                    source=template_src,
                    target=template_dst,
                    LIBRARY_PATHS=str(rpath),
                    BINARY_PATH=str(os.path.join(subdirectory, target_programs[0])),
                    NAME=str(package_build_context.package.name),
                    PREFIX=str(prefix),
                    SUBDIRECTORY=str(subdirectory),
                )

                create_task_make_executable(path=template_dst)
            break

        self.context.add_group()

        control_path = os.path.join(debian_directory, "control")
        with open(control_path, "w") as control_file:
            control_file.writelines(
                [
                    "Package: " + package_name + "\n",  # Foo
                    "Version: " + package_version + "\n",  # 0.1.2
                    "Section: " + package_section + "\n",  # misc
                    "Priority: " + package_priority + "\n",  # { optional | ... }
                    "Architecture: " + package_arch + "\n",  # amd64, i386
                    # list, of, dependencies, as, package, names
                    "Depends: " + package_depends + "\n",
                    "Maintainer: "
                    + package_maintainer
                    + "\n",  # { Company | Firstname LASTNAME }
                    "Description: "
                    + package_description
                    + "\n",  # One sentence description
                    "Homepage: " + package_homepage + "\n",  # https://company.com/
                ]
            )

        print("Build package")
        output_filename = package_name + "_" + package_version + "_" + package_arch

        class fakeroot(Task.Task):
            always_run = True
            fakeroot_command = ["fakeroot"]
            if self.is_flatpak():
                fakeroot_command = ["flatpak-spawn", "--host"] + fakeroot_command
            run_str = " ".join(fakeroot_command) + " dpkg-deb --build ${SRC} ${TGT}"

        task = fakeroot(env=self.context.env)
        task.set_inputs(self.context.root.find_node(package_directory))
        task.set_outputs(
            self.context.root.find_or_declare(
                os.path.realpath(
                    os.path.join(self.get_output_path(), output_filename + ".deb")
                )
            )
        )
        self.context.add_to_group(task)

        self.context.execute_build()

        if not deb_package.rpath:
            paths_done = []
            for binary_artifact in binary_artifacts:
                if binary_artifact.path not in paths_done:
                    paths_done.append(binary_artifact.path)

            lib_directory = os.path.join(subdirectory_directory, "lib")

            libraries_list = self.find_artifacts(
                path=lib_directory, recursively=True, types=("*.so", "*.so.*")
            )

            found_lib_artifacts = []
            for library in libraries_list:
                library_path = os.path.relpath(
                    path=library, start=subdirectory_directory
                )
                library_location = subdirectory_directory
                library_artifact = self.create_artifact(
                    path=library_path, location=library_location, type="library"
                )
                if library_artifact.path not in paths_done:
                    paths_done.append(library_artifact.path)
                    found_lib_artifacts.append(library_artifact)

            all_binary_artifacts = binary_artifacts + found_lib_artifacts
            for binary_artifact in all_binary_artifacts:
                self.patch_linux_binary_artifacts(
                    binary_artifacts=[binary_artifact],
                    prefix_path="$ORIGIN",
                    source_artifacts=all_binary_artifacts,
                    relative_path=True,
                    search_paths=[],
                )

        system_name = self.osname()
        distribution_name = self.distribution()
        release_name = self.release()

        class File:
            def __init__(self, path, absolute_path, type="file"):
                self.path = path
                self.absolute_path = absolute_path
                self.type = type

        class System:
            def __init__(self):
                self.name = system_name
                self.distribution = distribution_name
                self.release = release_name
                self.version = platform.platform() + "-" + "-".join(platform.libc_ver())
                self.architecture = package_arch

        files_absolute_paths = []
        files = []
        for artifact in artifacts:
            artifact_file = File(
                path=artifact.path,
                absolute_path=artifact.absolute_path,
                type=artifact.type,
            )
            files_absolute_paths.append(os.path.realpath(artifact.absolute_path))
            files.append(artifact_file)

        package_filename = output_filename + ".deb"

        package_path = os.path.realpath(
            os.path.join(self.get_output_path(), package_filename)
        )

        package_file = File(
            path=package_filename, absolute_path=package_path, type="package"
        )

        libraries_list = self.find_artifacts(
            path=subdirectory_directory,
            recursively=True,
            types=("*.so", "*.so.*", "*.dylib", "*.dylib.*"),
        )

        for file_path in all_prefix_files:
            if os.path.realpath(file_path) in files_absolute_paths:
                continue

            file_type = "library" if file_path in libraries_list else "file"

            if file_type == "library":
                is_executable = (os.stat(file_path).st_mode & stat.S_IXUSR) > 0
                file_type = file_type if is_executable else "file"

            artifact_file = File(
                path=os.path.relpath(path=file_path, start=subdirectory_directory),
                absolute_path=file_path,
                type=file_type,
            )

            files_absolute_paths.append(file_path)
            files.append(artifact_file)

        class Context:
            def __init__(self):
                self.name = package_build_context.package.name
                self.binaries = targets_binaries
                self.libpaths = targets_libpaths
                self.targets = package_build_context.package.targets
                self.files = files
                self.version = version.semver
                self.major = version.major
                self.minor = version.minor
                self.patch = version.patch
                self.build_number = build_number
                self.hash = version.githash
                self.system = System()
                self.message = version.gitmessage
                self.package = package_file

        ctx = Context()
        for hook in package_build_context.package.hooks:
            hook(ctx)
