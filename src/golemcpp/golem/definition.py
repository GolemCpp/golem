import copy
from golemcpp.golem import helpers
from golemcpp.golem.configuration import Configuration
from golemcpp.golem.condition_expression import ConditionExpression
from golemcpp.golem.dependency import Dependency
from golemcpp.golem.dependency_manager import get_dependency_manager
from golemcpp.golem.template import Template
import json


class Definition(Configuration):
    def __init__(
        self,
        name=None,
        version_template=None,
        templates=None,
        export=False,
        args=None,
        implicit=False,
        **kwargs,
    ):
        super(Definition, self).__init__(**kwargs)
        self.name = name
        self.version_template = helpers.parameter_to_list(version_template)
        self.templates = helpers.parameter_to_list(templates)
        self.export = export
        self.args = args

        # Completed by the project in a normalization pass.
        self.implicit = implicit

    def __str__(self):
        return helpers.print_obj(self)

    @staticmethod
    def serialized_members():
        return ["name", "version_template", "templates"]

    @staticmethod
    def serialize_to_json(o):
        json_obj = Configuration.serialize_to_json(o)

        for key in o.__dict__:
            if key in Definition.serialized_members():
                value = o.__dict__[key]
                if value:
                    if key == "templates" or key == "version_template":
                        array = []
                        for item in value:
                            if isinstance(item, str):
                                array.append(item)
                            else:
                                array.append(Template.serialize_to_json(item))
                        json_obj[key] = array
                    else:
                        json_obj[key] = value

        return json_obj

    def read_json(self, o):
        Configuration.read_json(self, o)

        for key, value in o.items():
            if key in Definition.serialized_members():
                if key == "templates" or key == "version_template":
                    array = []
                    for item in value:
                        if isinstance(item, str):
                            array.append(item)
                        else:
                            array.append(Template.unserialize_from_json(item))
                    self.__dict__[key] = array
                else:
                    self.__dict__[key] = value

    @staticmethod
    def unserialize_from_json(o):
        definition = Definition()
        definition.read_json(o)
        return definition


class ExportedConfiguration(object):
    def __init__(self, project=None, configuration=None):
        self.dependencies = []
        self.configuration = configuration
        if self.configuration and project:
            self.dependencies = [
                obj for n in configuration.deps for obj in project.deps if obj.name == n
            ]

    @staticmethod
    def serialize_to_json(o):
        json_obj = {
            "dependencies": [
                Dependency.serialize_to_json(dep) for dep in o.dependencies
            ],
            "configuration": Configuration.serialize_to_json(o.configuration),
        }
        return json_obj

    @staticmethod
    def unserialize_from_json(o):
        exported_configuration = ExportedConfiguration()
        for key, value in o.items():
            if key == "dependencies":
                for dep in value:
                    exported_configuration.dependencies.append(
                        Dependency.unserialize_from_json(dep)
                    )
            elif key == "configuration":
                exported_configuration.configuration = (
                    Configuration.unserialize_from_json(value)
                )
        return exported_configuration

    @staticmethod
    def load_file(path, context):

        json_content = None
        with open(path, "r") as file_json:
            json_content = json.load(file_json)

        conf_file = ExportedConfiguration.unserialize_from_json(json_content)

        manager = get_dependency_manager(context.cache_configuration)
        for dependency in conf_file.dependencies:
            manager.update_cached_resource(dependency)

        conf_file.configuration.artifacts_dev = context.translate_cache_dir_paths(
            conf_file.configuration.artifacts_dev
        )
        conf_file.configuration.artifacts_run = context.translate_cache_dir_paths(
            conf_file.configuration.artifacts_run
        )
        conf_file.configuration.module_indices = context.translate_cache_dir_paths(
            conf_file.configuration.module_indices
        )
        conf_file.configuration.licenses = context.translate_cache_dir_paths(
            conf_file.configuration.licenses
        )
        conf_file.configuration.rpath_link = context.translate_cache_dir_paths(
            conf_file.configuration.rpath_link
        )
        conf_file.configuration.lib = context.translate_cache_dir_paths(
            conf_file.configuration.lib
        )
        conf_file.configuration.stlib = context.translate_cache_dir_paths(
            conf_file.configuration.stlib
        )
        conf_file.configuration.libpath = context.translate_cache_dir_paths(
            conf_file.configuration.libpath
        )
        conf_file.configuration.stlibpath = context.translate_cache_dir_paths(
            conf_file.configuration.stlibpath
        )
        conf_file.configuration.isystems = context.translate_cache_dir_paths(
            conf_file.configuration.isystems
        )

        artifacts = conf_file.configuration.artifacts.copy()
        for artifact in artifacts:
            artifact.location = context.translate_cache_dir_paths(
                paths=[artifact.location]
            )[0]
        conf_file.configuration.artifacts = artifacts

        return conf_file

    @staticmethod
    def save_file(path, project, configuration, context):

        conf_file = ExportedConfiguration(project=project, configuration=configuration)

        # A consumer folds these dependencies into its own and looks each one up in its
        # lock by the exact ask, link settings included.
        #
        # Written effective rather than as declared, which means setting on them what the
        # build asked for, regarding the link settings, the variant, etc.
        conf_file.dependencies = [
            context.make_dependency_effective(dependency)
            for dependency in conf_file.dependencies
        ]

        conf_file.configuration.artifacts_dev = context.make_cache_dir_paths(
            conf_file.configuration.artifacts_dev
        )
        conf_file.configuration.artifacts_run = context.make_cache_dir_paths(
            conf_file.configuration.artifacts_run
        )
        conf_file.configuration.module_indices = context.make_cache_dir_paths(
            conf_file.configuration.module_indices
        )
        conf_file.configuration.licenses = context.make_cache_dir_paths(
            conf_file.configuration.licenses
        )
        conf_file.configuration.rpath_link = context.make_cache_dir_paths(
            conf_file.configuration.rpath_link
        )
        conf_file.configuration.lib = context.make_cache_dir_paths(
            conf_file.configuration.lib
        )
        conf_file.configuration.stlib = context.make_cache_dir_paths(
            conf_file.configuration.stlib
        )
        conf_file.configuration.libpath = context.make_cache_dir_paths(
            conf_file.configuration.libpath
        )
        conf_file.configuration.stlibpath = context.make_cache_dir_paths(
            conf_file.configuration.stlibpath
        )
        conf_file.configuration.isystems = context.make_cache_dir_paths(
            conf_file.configuration.isystems
        )

        artifacts = conf_file.configuration.artifacts.copy()
        for artifact in artifacts:
            artifact.location = context.make_cache_dir_paths(paths=[artifact.location])[
                0
            ]
        conf_file.configuration.artifacts = artifacts

        json_content = json.dumps(
            conf_file,
            default=ExportedConfiguration.serialize_to_json,
            sort_keys=True,
            indent=4,
        )
        with open(path, "w") as output:
            output.write(json_content)
