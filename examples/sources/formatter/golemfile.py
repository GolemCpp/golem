def configure(project):

    project.dependency(name="clock", directory="../clock", link="static")

    project.library(
        name="formatter",
        includes=["include"],
        source=["src"],
        deps=["clock"],
        cxx_standard=17,
    )

    project.export(name="formatter", includes=["include"], deps=["clock"])
