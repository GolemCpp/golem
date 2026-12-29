def configure(project):

    # Only the test program uses it, therefore a consumer of the clock never needs it.
    project.dependency(name="checks", directory="../checks", link="static")

    project.library(name="clock", includes=["include"], source=["src"], cxx_standard=17)

    project.export(name="clock", includes=["include"])

    test = project.program(
        name="clock-test",
        source=["test"],
        use=["clock"],
        deps=["checks"],
        cxx_standard=17,
    )

    test.when(variant="debug", defines=["CLOCK_TEST_VERBOSE"])
