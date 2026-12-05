def configure(project):

    project.dependency(name="formatter", directory="../formatter", link="static")

    project.library(
        name="metrics", includes=["include"], source=["src"], deps=["formatter"]
    )

    project.export(name="metrics", includes=["include"], deps=["formatter"])
