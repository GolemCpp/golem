def configure(project):

    # A Git repository, with a version, here it doesn't have to be explicitly declared
    # with `project.dependency()`. It is linked the same way as this project.
    numbers = "git+../../repositories/generated/numbers#^1.0.0"

    project.dependency(name="formatter", directory="../formatter", link="static")

    # Only the export metrics-stamped uses it.
    project.dependency(name="clock", directory="../clock", link="static")

    project.library(
        name="metrics",
        includes=["include"],
        source=["src"],
        deps=["formatter", numbers],
        cxx_standard=17,
    )

    project.export(name="metrics", includes=["include"], deps=["formatter", numbers])

    project.library(
        name="metrics-stamped",
        includes=["include"],
        source=["src-stamped"],
        deps=["clock"],
        cxx_standard=17,
    )

    project.export(name="metrics-stamped", includes=["include"], deps=["clock"])

    project.default(exports="metrics")
