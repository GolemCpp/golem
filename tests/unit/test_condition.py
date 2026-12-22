from golemcpp.golem import condition
from golemcpp.golem.condition import Condition


class StubContext:
    """A context holding one value per field getter, and nothing else."""

    def __init__(self, **values):
        self.values = values
        # One pair per getter called, naming the field and the dependency it was
        # valued for.
        self.valued_fields = []

    def _value(self, name, dependency):
        self.valued_fields.append((name, dependency))
        return self.values.get(name, "")

    def link(self, dependency=None):
        return self._value("link", dependency)

    def runtime_link(self, dependency=None):
        return self._value("runtime_link", dependency)

    def runtime_variant(self, dependency=None):
        return self._value("runtime_variant", dependency)

    def variant(self, dependency=None):
        return self._value("variant", dependency)

    def osname(self):
        return "linux"

    def get_arch(self):
        return "x86_64"

    def compiler(self):
        return "gcc-15.2.0"

    def distribution(self):
        return None

    def release(self):
        return None


def test_the_requested_build_profile_values_are_every_field_a_request_names():
    # A field added to one and not the other is what this catches. A lock's
    # `resolved_for` indexes these values by the names the conditions tested.
    assert set(condition.make_requested_build_profile_values(StubContext())) == set(
        condition.REQUESTED_BUILD_PROFILE_FIELDS
    )


def test_the_context_values_are_every_field_a_condition_can_test():
    assert set(condition.make_context_values(StubContext())) == set(
        condition.CONTEXT_FIELDS
    )


def test_a_serialized_condition_holds_the_context_fields_and_its_type():
    assert Condition.serialized_members() == list(condition.CONTEXT_FIELDS) + ["type"]


def test_every_field_is_valued_for_the_dependency_it_is_given():
    # A consumer settles the four one dependency at a time, therefore every getter
    # receives the dependency being valued.
    context = StubContext(link="static")
    dependency = object()

    values = condition.make_requested_build_profile_values(context, dependency)

    assert values["link"] == "static"
    assert context.valued_fields == [
        (name, dependency) for name in condition.REQUESTED_BUILD_PROFILE_FIELDS
    ]


def test_a_host_naming_no_distribution_values_it_empty():
    # `resolved_for` compares values, therefore None would never equal what a
    # lock recorded.
    values = condition.make_context_values(StubContext())

    assert values["distribution"] == ""
    assert values["release"] == ""
