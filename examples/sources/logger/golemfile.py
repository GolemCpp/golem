def configure(project):

    project.dependency(name="formatter", directory="../formatter", link="static")

    project.library(
        name="logger", includes=["include"], source=["src"], deps=["formatter"]
    )

    project.export(name="logger", includes=["include"], deps=["formatter"])
