import subprocess
import pickle
from golemcpp.golem import export_selection
from golemcpp.golem import export_selection_record
from golemcpp.golem import helpers
from golemcpp.golem.configuration import Configuration
from golemcpp.golem.condition_expression import ConditionExpression
from golemcpp.golem.helpers import *
from golemcpp.golem import source_location
from golemcpp.golem import requested_build
from golemcpp.golem.locator import Locator
from golemcpp.golem.requested_source import RequestedSource
from golemcpp.golem.dependency_resolution import DependencyResolution
from golemcpp.golem import source
from golemcpp.golem.source_id import SourceId
from golemcpp.golem.version import Version
from golemcpp.golem import version_resolver
from golemcpp.golem.version_resolver import VersionResolver
from collections import OrderedDict
from waflib import Logs

# The members naming where a dependency comes from, at most one of which a
# dependency declares.
SOURCE_MEMBERS = ("repository", "directory", "location")


def describe_locators(locators) -> str:
    """List locators with what each one composes, one per line."""
    # A reader comparing what was asked for against the identities is what makes
    # the refusal below readable, so the composition is spelled out.
    return "\n".join(
        "  {}  ({})".format(locator, SourceId.from_locator(locator))
        for locator in locators
    )


def report_identity_resolution(identity, locator, recipe):
    """Say what an identity resolved to, and which cookbook answered."""
    # The only line naming the source of a dependency written as an identity:
    # a resolved version names the version and never where it came from.
    print(
        "{} -> {}\n{}({})".format(
            identity,
            locator,
            " " * (len(str(identity)) + len(" -> ")),
            recipe.served_by.cookbook.cache_key,
        )
    )


class Dependency(Configuration):
    def __init__(
        self,
        name=None,
        repository=None,
        directory=None,
        location=None,
        version=None,
        version_regex=None,
        shallow=False,
        imports=None,
        **kwargs,
    ):
        super(Dependency, self).__init__(type="library", **kwargs)
        self.name = "" if name is None else name

        # Which of the dependency's exports are wanted.
        self.imports = helpers.parameter_to_list(imports)

        # What is selected out of the dependency's exports by the consumers in a lock.
        #
        # Not meant to be used when `imports` and `targets` are defined, because they
        # correspond to what one consumer selected in a project, whereas `selections`
        # is meant to hold what multiple consumers selected in a dependency tree.
        self.selections = None

        # A dependency comes from one of three mutually-exclusive sources: a
        # git `repository` (cloned), a local `directory` (copied as-is), or a
        # `location` naming either in one field, spelling its kind or leaving
        # it to detection.
        self.location = "" if location is None else location
        self.repository = "" if repository is None else repository
        self.directory = "" if directory is None else directory
        self.validate_source()
        self.version = "" if version is None else version
        # The version the project asked, when an override replaced it. None otherwise.
        # (see `declared_version`)
        self.version_before_override = None
        self.version_regex = "" if version_regex is None else version_regex
        self.resolved = DependencyResolution()
        self.shallow = shallow

        # Where this dependency lives in the caches, once a DependencyManager has
        # worked it out. Not part of serialized_members, so a dependency restored
        # from an export comes back without one.
        self.cached_resource = None
        self.dynamically_added = False

        # Implied by a `deps=` entry that matches no dependency declaration in the
        # project. Recomputed on every command rather than serialized.
        self.implicit = False

    @classmethod
    def from_lock_entry(cls, entry, arrows) -> "Dependency":
        """
        Make a dependency from the lock entry and what the consumers select from it.

        An entry records how a dependency is built, whereas an arrow records what one
        consumer selected out of it.

        `shallow` is absent from a lock, since it only changes how much of a source a
        fetch takes and the source is already in the cache.
        """
        request = entry.request

        # The version sits inside the location a request records.
        _, version = source_location.split_version(request.location)

        selections = export_selection_record.ExportSelectionRecord.from_arrows(arrows)

        dependency = cls(
            # The name a golemfile gave it is local to that file and absent from
            # the lock, so the identity's own name labels it in a message.
            name=str(entry.resolved.identity.name) if entry.resolved.identity else "",
            location=request.location,
            version=version,
            version_regex=request.version_regex,
            imports=selections.list_imports(),
            targets=selections.list_targets(),
            link=[request.link] if request.link else None,
            runtime_link=[request.runtime_link] if request.runtime_link else None,
            runtime_variant=(
                [request.runtime_variant] if request.runtime_variant else None
            ),
            variant=[request.variant] if request.variant else None,
        )

        dependency.resolved = entry.resolved.to_dependency_resolution()
        dependency.selections = selections

        return dependency

    def list_selections(self):
        """
        List what the consumers of this dependency selected out of it.
        """
        if self.selections is not None:
            return self.selections

        return export_selection_record.ExportSelectionRecord(
            selections=(
                export_selection.ExportSelection(
                    imports=tuple(self.imports), targets=tuple(self.targets)
                ),
            )
        )

    def has_an_empty_selection(self) -> bool:
        """Whether one of the consumers selected nothing."""
        return self.list_selections().holds_an_empty_one()

    def __str__(self):
        return helpers.print_obj(self)

    def validate_source(self):
        """
        Refuse a dependency naming its source more than once: which one wins
        would be left to the order the readers happen to test them in. Naming
        none is allowed -- a project file declares one later.
        """
        declared = [member for member in SOURCE_MEMBERS if getattr(self, member)]
        if len(declared) > 1:
            raise ValueError(
                "dependency '{}' declares several sources ({}); it comes from "
                "exactly one".format(self.name, ", ".join(declared))
            )

    def get_source_location(self):
        # Where this dependency was found to come from.
        # Normalized, so two spellings of one place are one key.
        return self.resolved.locator

    def requested_location(self):
        """
        Compose everything a location holds in one field (the kind, the locator,
        the version)
        """
        if self.location:
            if self.is_declared_by_identity():
                identity, _ = source_location.split_version(self.location)
                return requested_build.compose_identity(identity, self.version)
            kind, locator = source_location.split_kind(self.location)
            locator, _ = source_location.split_version(locator)
            return requested_build.compose_location(
                kind or self.resolved.kind, locator, self.version
            )
        if self.directory:
            return requested_build.compose_location(
                source.SOURCE_TYPE_DIRECTORY, self.directory
            )
        if self.repository:
            return requested_build.compose_location(
                source.SOURCE_TYPE_GIT, self.repository, self.version
            )
        raise ValueError("dependency '{}' declares no source".format(self.name))

    def requested_source(self):
        # What this dependency asks for. The locator is the resolved one: a
        # declaration may be relative, or an identity naming no locator at all.
        if not self.resolved.locator:
            raise ValueError(
                "dependency '{}' has no settled source yet: a declaration has "
                "to be resolved against a project first, and an identity "
                "through a cookbook".format(self.name)
            )

        is_directory = self.resolved.kind == source.SOURCE_TYPE_DIRECTORY

        return RequestedSource(
            locator=Locator(self.resolved.locator),
            # A copied directory is whatever it holds now, so there is no
            # version of it to ask for.
            version="" if is_directory else self.version,
            type=self.resolved.kind,
            version_regex=self.version_regex,
        )

    def resolved_version(self):
        return self.resolved.version

    def update_source(self, project_dir, identity_allowed=False):
        # Also the gate on a dependency read from a configuration: read_json
        # writes the members straight in, so __init__ never saw them.
        #
        # `identity_allowed` is false unless a caller says otherwise: an
        # override entry arrives through here too and aren't supporting this.
        self.validate_source()
        if self.location:
            settled = source_location.parse(
                self.location,
                project_directory=project_dir,
                identity_allowed=identity_allowed,
            )

            self.update_version(settled.version)

            if settled.names_an_identity:
                # An identity says which source is wanted without saying where
                # it is, so the cookbook lookup settles both fields below.
                return

            self.resolved = self.resolved.settle_locator(
                str(settled.locator), settled.kind
            )
        elif self.directory:
            # These two name their kind by being the field they are, so it is
            # stated rather than detected. No # version fragment.
            self.resolved = self.resolved.settle_locator(
                str(
                    source_location.resolve_locator(
                        self.directory, source.SOURCE_TYPE_DIRECTORY, project_dir
                    )
                ),
                source.SOURCE_TYPE_DIRECTORY,
            )
        elif self.repository:
            self.resolved = self.resolved.settle_locator(
                str(
                    source_location.resolve_locator(
                        self.repository, source.SOURCE_TYPE_GIT, project_dir
                    )
                ),
                source.SOURCE_TYPE_GIT,
            )

    def is_declared_by_identity(self):
        """
        Is this dependency explicitely written as an identity?

        If the dependency is declared with a repository URL or a filesystem path, it's
        not explicitely writtten as an identity.
        """
        return bool(self.location) and source_location.names_an_identity(self.location)

    def declared_version(self):
        """
        Get the version asked by the project, whatever an override replaced it with.
        """
        if self.version_before_override is not None:
            return self.version_before_override

        return self.version

    def declared_identity(self):
        """
        The identity this dependency's source corresponds to.

        If the dependency doesn't declare an identity explicitely, it returns the
        resolved one from what's declared. E.g. local path, URL, etc.
        """
        if self.is_declared_by_identity():
            # No project directory needed.
            return source_location.parse(
                self.location, project_directory=None, identity_allowed=True
            ).identity

        if not self.location and not self.repository and not self.directory:
            return None

        return self.resolved.identity

    def get_display_name(self):
        """
        Get the display name by picking the name if declared or the declared identity.
        """
        return self.name or str(self.declared_identity() or "")

    def is_referred_to_by(self, reference):
        """
        Is this the dependency a `deps=` entry names, read as a source?

        If the dependency has a name, attempt to match it first.

        If the dependency is **implied**, attempt to match its identity and declared
        version to the whole reference.

        If the dependency is **declared**, test the reference is a rung of its identity.
        """
        if self.name:
            return False

        identity = self.declared_identity()

        if identity is None:
            return False

        if self.implicit:
            return (
                reference.identity == identity
                and reference.version == self.declared_version()
            )

        return reference.is_asking_for_the_source(identity)

    def resolve_source_from_recipe(self, identity, recipe):
        """
        Resolve the locator and the kind from the recipe's manifest.
        """
        # The view refuses a recipe naming no locator at all.
        recipe.require_locators()

        locator = recipe.locator_for(identity)

        # A rung asks for a source, but the recipe may not have a locator mathing it.
        if not locator:
            raise RuntimeError(
                "ERROR: dependency '{}' asks for '{}', and {} names no source "
                "it can be:\n{}\nA recipe cannot say where a fork it knows nothing "
                "about can be found. Declare the fork with `repository=`, and this "
                "recipe still builds it.".format(
                    self.name,
                    identity,
                    recipe.served_by,
                    describe_locators(recipe.locators),
                )
            )

        # The locator is anchored on the recipe directory already, just parse it.
        settled = source_location.parse(locator, project_directory=None)

        self.resolved = self.resolved.settle_locator(str(settled.locator), settled.kind)

        report_identity_resolution(identity, self.resolved.locator, recipe)

    def update_version(self, requested_version):
        """
        Take the version a location named, refusing one that contradicts a version
        the dependency also declares.
        """
        if not requested_version:
            return

        if self.version:
            raise ValueError(
                "dependency '{}' declares version '{}' and a location naming "
                "'{}'; it asks for exactly one".format(
                    self.name, self.version, requested_version
                )
            )

        self.version = requested_version

    def resolve(self):
        resolved = VersionResolver.resolve_requested(
            self.requested_source(), self.resolved.version, require_revision=True
        )

        # The same one back: a copied directory, or an answer already in hand.
        if resolved is self.resolved.version:
            return self.resolved.version

        # Settled onto what reading the location already worked out, rather
        # than over it.
        self.resolved = self.resolved.settle_version(resolved)
        # The cache key is built from the resolved commit, so anything resolved
        # before this point identified a different dependency: drop it.
        self.cached_resource = None

        version_resolver.report_resolution(self.name, self.version, resolved)
        return self.resolved.version

    def report_resolution(self, report=Logs.debug):
        """Report what this dependency asked for and what it landed on."""
        report(
            "{}: {} -> {} ({})".format(
                self.get_display_name(),
                self.version,
                self.resolved.version.reference,
                self.resolved.version.revision,
            )
        )

    def build(self, context, config):
        """Build what is missing of this dependency, and use it."""
        context.dep_command(config, self, "build")

    def use_export(self, context, config):
        """Use what this dependency exported, and refuse it when that is missing."""
        context.dep_command(config, self, "use")

    RESOLVED_MEMBER = "resolved"

    @staticmethod
    def serialized_members():
        # The first four are what a golemfile declared, kept as it wrote them.
        # What Golem worked out about them sits in `resolved`.
        return [
            "name",
            "repository",
            "directory",
            "location",
            "version",
            "version_regex",
            "resolved",
            "shallow",
            "imports",
        ]

    @staticmethod
    def serialize_to_json(o, avoid_lists=False):
        json_obj = Configuration.serialize_to_json(o, avoid_lists=avoid_lists)

        for key in o.__dict__:
            if key in Dependency.serialized_members():
                if o.__dict__[key]:
                    json_obj[key] = o.__dict__[key]

        if o.resolved:
            json_obj[Dependency.RESOLVED_MEMBER] = o.resolved.to_dict()

        return json_obj

    def read_json(self, o):
        Configuration.read_json(self, o)

        for key, value in o.items():
            if key in Dependency.serialized_members():
                self.__dict__[key] = value

        if Dependency.RESOLVED_MEMBER in o:
            self.resolved = DependencyResolution.from_dict(
                o[Dependency.RESOLVED_MEMBER]
            )

            # A resolution names the commit it landed on, and everything reading
            # one downstream takes it for a commit: the cache root is named after
            # it, and the fetch resets onto it without interpreting it. A name
            # written here would reach git as a revision it reads its own way.
            revision = self.resolved.version.revision
            if revision and not Version.parse_git_hash(revision):
                raise RuntimeError(
                    "dependency '{}' records '{}' as its revision, which names "
                    "no commit; write the version asked for as `version` "
                    "instead".format(self.name, revision)
                )

    @staticmethod
    def unserialize_from_json(o):
        dependency = Dependency()
        dependency.read_json(o)
        return dependency
