def configure(project):

    project.dependency(name="clock", directory="../clock", link="static")

    project.library(
        name="formatter", includes=["include"], source=["src"], deps=["clock"]
    )

    project.export(name="formatter", includes=["include"], deps=["clock"])
