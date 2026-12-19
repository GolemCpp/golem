def configure(project):

    project.dependency(name="formatter", directory="../formatter", link="static")

    project.library(
        name="metrics",
        includes=["include"],
        source=["src"],
        deps=["formatter"],
        cxx_standard=17,
    )

    project.export(name="metrics", includes=["include"], deps=["formatter"])
