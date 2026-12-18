import pytest

import json
from types import SimpleNamespace

from golemcpp.golem.dependency import Dependency
from golemcpp.golem.project import Project
from golemcpp.golem.source_id import SourceId


def make_project(*dependencies):
    project = Project(project_dir="/proj")
    project.deps = list(dependencies)
    return project


def declare(**declared):
    """A dependency as a project file spells it, read against a project."""
    dependency = Dependency(**declared)
    dependency.update_source("/proj", identity_allowed=True)
    return dependency


def test_a_project_read_from_json_holds_its_definitions_and_exports():
    # The golemfile.json path is exercised end to end by the integration suite
    # alone, so a name gone wrong in it survives `pytest tests/unit` — which is
    # the loop run while editing. `targets` and `exports` stay the written keys;
    # only what a Project calls them changed.
    project = Project.unserialize_from_json(
        json_object={
            "targets": [
                {"name": "mylib", "type": "library"},
                {"name": "hello", "type": "program"},
            ],
            "exports": [{"name": "mylib"}],
        },
        project_dir="/proj",
    )

    assert [definition.name for definition in project.definitions] == ["mylib", "hello"]
    assert [export.name for export in project.exports] == ["mylib"]
    assert all(export.export for export in project.exports)
    assert not any(definition.export for definition in project.definitions)


def test_a_project_defaults_to_every_export_it_declares():
    project = Project(project_dir="/proj")
    project.export(name="mylib")

    assert project.default_exports == []


def test_a_project_can_declare_the_exports_it_falls_back_to():
    project = Project(project_dir="/proj")
    project.export(name="mylib")
    project.export(name="internal")
    project.default(exports=["mylib"])

    project.validate()

    assert project.default_exports == ["mylib"]


def test_a_default_may_be_declared_before_the_export_it_names():
    # These calls declare a project functionally, so nothing fixes their order.
    project = Project(project_dir="/proj")
    project.default(exports=["mylib"])
    project.export(name="mylib")

    project.validate()


def test_defaulting_to_an_export_the_project_lacks_is_refused():
    project = Project(project_dir="/proj")
    project.export(name="mylib")
    project.default(exports=["mylibb"])

    with pytest.raises(ValueError, match="exports it does not declare"):
        project.validate()


def test_declaring_the_defaults_twice_is_refused():
    project = Project(project_dir="/proj")
    project.default(exports=[])

    with pytest.raises(ValueError, match="declares its defaults twice"):
        project.default(exports=[])


def test_a_default_set_read_from_json_is_checked_too():
    # The JSON path never runs `configure`, so it needs the same refusal.
    with pytest.raises(ValueError, match="exports it does not declare"):
        Project.unserialize_from_json(
            json_object={"exports": [{"name": "mylib"}], "default": {"exports": ["x"]}},
            project_dir="/proj",
        )


def test_a_project_exporting_one_name_twice_is_refused():
    # A manifest files an export under its name, so the second would replace the
    # first. Refused here so it precedes the lookup it makes ambiguous.
    project = Project(project_dir="/proj")
    project.export(name="mylib")
    project.export(name="mylib")

    with pytest.raises(ValueError) as refusal:
        project.validate()

    assert "mylib" in str(refusal.value)


def test_two_dependencies_sharing_a_name_are_refused():
    project = make_project(
        declare(name="dup", repository="https://host/a.git"),
        declare(name="dup", repository="https://host/b.git"),
    )

    with pytest.raises(ValueError, match="declares the dependency 'dup' twice"):
        project.validate()


def test_two_unnamed_dependencies_sharing_an_identity_are_refused():
    # Neither has a name, so both are referred to by the source identity, and
    # no reference could tell them apart.
    project = make_project(declare(location="@boost"), declare(location="@boost"))

    with pytest.raises(ValueError, match="declares the dependency '@boost' twice"):
        project.validate()


def test_two_unnamed_dependencies_sharing_only_a_rung_are_allowed():
    # Two source identities, each reachable on its own. Only a reference naming
    # both is at fault, and that is refused where it is resolved.
    project = make_project(
        declare(location="@boost@boostorg"), declare(location="@boost@myfork")
    )

    assert project.validate() is None


def test_a_name_takes_a_dependency_off_the_identity_it_would_share():
    project = make_project(
        declare(name="lib", location="@boost"), declare(location="@boost")
    )

    assert project.validate() is None
