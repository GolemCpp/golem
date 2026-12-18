import os
from golemcpp.golem import directory_origin_record
from golemcpp.golem import helpers
import json
from golemcpp.golem.definition import Definition
from golemcpp.golem.configuration import Configuration
from golemcpp.golem.condition_expression import ConditionExpression
from golemcpp.golem.template import Template
from golemcpp.golem.dependency import Dependency
from golemcpp.golem.package import Package
from golemcpp.golem.helpers import *


class Project:
    def __init__(self, project_dir):
        self.cache = []
        self.deps = []

        self.definitions = []
        self.exports = []

        self.qt = False
        self.qtdir = ""

        self.packages = []
        self.configuration_paths = []

        # Which exports a consumer naming nothing is given.
        # Empty means every one of them.
        self.default_exports = []
        self.has_declared_defaults = False

        # TODO: Serialize these new members to/from JSON
        self.clang_tidy_checks = None
        self.cppcheck_enable = None
        self.enable_build_number = False

        self.project_dir = project_dir

        # The directory this project came from, which is this one unless it was copied
        # into the cache.
        self.origin_dir = directory_origin_record.get_original_directory(project_dir)

    def __str__(self):
        return helpers.print_obj(self)

    def definition(
        self,
        type,
        name,
        link=None,
        version_template=None,
        templates=None,
        args=None,
        **kwargs,
    ):
        new_definition = Definition(
            name=name,
            version_template=version_template,
            templates=templates,
            args=args,
            type=type,
            link=link,
            **kwargs,
        )

        self.definitions.append(new_definition)
        return new_definition

    def library(self, type=None, **kwargs):
        return self.definition(type="library", **kwargs)

    def shared_library(self, type=None, link=None, **kwargs):
        return self.definition(type="library", link="shared", **kwargs)

    def static_library(self, type=None, link=None, **kwargs):
        return self.definition(type="library", link="static", **kwargs)

    def program(self, type=None, **kwargs):
        return self.definition(type="program", **kwargs)

    def objects(self, type=None, **kwargs):
        return self.definition(type="objects", **kwargs)

    def custom(self, name, **kwargs):
        return self.definition(type="task", name=name, args=kwargs)

    def default(self, exports=None):
        """
        Declare useful defaults about what this projects can do.

        A consumer naming no import and no target (silence) is given these exports
        rather than all of them. It is never a gate. Anything the project exports can
        still be asked for.
        """
        if self.has_declared_defaults:
            raise ValueError("the project declares its defaults twice")

        self.has_declared_defaults = True
        self.default_exports = helpers.parameter_to_list(exports)

    def normalize(self):
        """
        Normalize the project by adding any implicit data.

        A library publishes an export, and an export is built by a library, therefore a
        project must hold both even where the project's author wrote one.

        Run before the checks.

        Idempotent.

        Adding implicit libraries or exports doesn't mean the project becomes valid to
        do anything. Normalization adds nothing to the initial intents of the author.
        And if the author wrote an unbuildable project, this pass doesn't fix it.
        """
        # Implicit exports
        for definition in list(self.definitions):
            if definition.type_unique != "library":
                continue
            if any(export.name == definition.name for export in self.exports):
                continue

            # Naming no target of its own makes it a view of what the library builds.
            self.exports.append(
                Definition(type=None, export=True, implicit=True, name=definition.name)
            )

        # Implicit libraries
        for export in list(self.exports):
            if any(definition.name == export.name for definition in self.definitions):
                continue

            # Header-only where its export is, to skip the build.
            self.definitions.append(
                Definition(
                    type="library",
                    implicit=True,
                    name=export.name,
                    header_only=export.header_only,
                )
            )

    def refuse_duplicate_dependencies_by_name_or_identity(self):
        """
        Refuse two dependencies having the same name, or the same identity if no name.
        """
        seen = []

        for dependency in self.deps:
            name_or_identity = dependency.name or dependency.declared_identity()

            # A dependency naming no source yet has neither to share.
            if not name_or_identity:
                continue

            name_or_identity = str(name_or_identity)

            if name_or_identity in seen:
                raise ValueError(
                    "The project declares the dependency '{}' twice.".format(
                        name_or_identity
                    )
                )

            seen.append(name_or_identity)

    def validate(self):
        """
        Refuse what can only be checked once the project is fully declared.
        """
        self.normalize()

        self.refuse_duplicate_dependencies_by_name_or_identity()

        exported = [export.name for export in self.exports]

        # Refuse duplicates among exports
        for position, name in enumerate(exported):
            if name in exported[:position]:
                raise ValueError("the project exports '{}' twice".format(name))

        unknown = [name for name in self.default_exports if name not in exported]

        if unknown:
            raise ValueError(
                "the project defaults to exports it does not declare ({}); it "
                "exports {}".format(
                    ", ".join(unknown), ", ".join(exported) or "nothing"
                )
            )

    def template(self, **kwargs):
        return Template(**kwargs)

    def export(self, type=None, **kwargs):
        new_definition = Definition(type=None, export=True, **kwargs)
        self.exports.append(new_definition)
        return new_definition

    def configuration(self, path):
        self.configuration_paths.append(path)

    def dependency(self, **kwargs):
        dep = Dependency(**kwargs)
        dep.update_source(self.origin_dir, identity_allowed=True)
        self.deps.append(dep)
        return dep

    def enable_qt(self, path=None):
        self.qt = True
        if path:
            self.qtdir = path

    def package(self, targets, name, stripping=None):
        package = Package(targets=targets, name=name, stripping=stripping)
        self.packages.append(package)
        return package

    def read_configurations(self, context):
        resolved_paths = []
        for path in self.configuration_paths:
            resolved_path = context.make_project_path(path)
            if not os.path.exists(resolved_path):
                raise Exception("Can't find configuration file at " + resolved_path)
            resolved_paths.append(resolved_path)

        configs = []
        for path in resolved_paths:
            json_conf = None
            with open(path, "r") as fp:
                json_conf = json.load(fp)
            if not json_conf:
                raise Exception("Failed at loading " + path)

            configs.append(Configuration.unserialize_from_json(json_conf))
        return configs

    @staticmethod
    def unserialize_from_json(json_object, project_dir):
        project = Project(project_dir=project_dir)
        for entry in json_object:
            key = ConditionExpression.clean(entry)
            value = json_object[entry]
            if key == "configurations":
                project.configuration_paths = value
            elif key == "dependencies":
                for json_obj in value:
                    # Through update_source like a dependency declared in a
                    # golemfile: a `location` reaches this path too, and left
                    # unresolved it would name a source no reader looks at.
                    dependency = Dependency.unserialize_from_json(json_obj)
                    dependency.update_source(project.origin_dir, identity_allowed=True)
                    project.deps.append(dependency)
            elif key == "targets":
                for json_obj in value:
                    project.definitions.append(
                        Definition.unserialize_from_json(json_obj)
                    )
            elif key == "exports":
                for json_obj in value:
                    target = Definition.unserialize_from_json(json_obj)
                    target.export = True
                    project.exports.append(target)
            elif key == "default":
                project.default(exports=value.get("exports"))
            elif key == "packages":
                for json_obj in value:
                    project.packages.append(Package.unserialize_from_json(json_obj))
            elif key == "qt_enabled":
                project.qt = value
            elif key == "qt_path":
                project.qtpath = value

        # The first point at which the project is fully declared.
        project.validate()

        return project
