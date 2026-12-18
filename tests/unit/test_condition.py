from golemcpp.golem import condition
from golemcpp.golem.condition import Condition


class StubContext:
    """A context answering the field getters, and nothing else."""

    def __init__(self, **asked):
        self.asked = asked
        self.dependencies_asked = []

    def _asked(self, name, dependency):
        self.dependencies_asked.append((name, dependency))
        return self.asked.get(name, "")

    def link(self, dependency=None):
        return self._asked("link", dependency)

    def runtime_link(self, dependency=None):
        return self._asked("runtime_link", dependency)

    def runtime_variant(self, dependency=None):
        return self._asked("runtime_variant", dependency)

    def variant(self, dependency=None):
        return self._asked("variant", dependency)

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


def test_the_asked_values_are_the_asked_fields():
    # A field added to one and not the other is what this catches: a lock's
    # `resolved_for` indexes these values by the names the conditions tested.
    assert set(condition.make_asked_values(StubContext())) == set(
        condition.ASKED_FIELDS
    )


def test_the_context_values_are_every_field_a_condition_can_test():
    assert set(condition.make_context_values(StubContext())) == set(
        condition.CONTEXT_FIELDS
    )


def test_a_serialized_condition_holds_the_context_fields_and_its_type():
    assert Condition.serialized_members() == list(condition.CONTEXT_FIELDS) + ["type"]


def test_the_asked_fields_are_asked_of_a_dependency():
    # The four are what a consumer settles one dependency at a time, so each
    # getter is asked about it.
    context = StubContext(link="static")
    dependency = object()

    values = condition.make_asked_values(context, dependency)

    assert values["link"] == "static"
    assert context.dependencies_asked == [
        (name, dependency) for name in condition.ASKED_FIELDS
    ]


def test_a_host_naming_no_distribution_values_it_empty():
    # `resolved_for` compares values, therefore None would never equal what a
    # lock recorded.
    values = condition.make_context_values(StubContext())

    assert values["distribution"] == ""
    assert values["release"] == ""
