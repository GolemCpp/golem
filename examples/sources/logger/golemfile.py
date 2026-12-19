def configure(project):

    project.dependency(name="formatter", directory="../formatter", link="static")

    project.library(
        name="logger",
        includes=["include"],
        source=["src"],
        deps=["formatter"],
        cxx_standard=17,
    )

    project.export(name="logger", includes=["include"], deps=["formatter"])
