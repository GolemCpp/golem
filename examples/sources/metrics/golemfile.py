def configure(project):

    project.dependency(name="formatter", directory="../formatter", link="static")

    # Only the export metrics-stamped uses it.
    project.dependency(name="clock", directory="../clock", link="static")

    project.library(
        name="metrics",
        includes=["include"],
        source=["src"],
        deps=["formatter"],
        cxx_standard=17,
    )

    project.export(name="metrics", includes=["include"], deps=["formatter"])

    project.library(
        name="metrics-stamped",
        includes=["include"],
        source=["src-stamped"],
        deps=["clock"],
        cxx_standard=17,
    )

    project.export(name="metrics-stamped", includes=["include"], deps=["clock"])

    project.default(exports="metrics")
