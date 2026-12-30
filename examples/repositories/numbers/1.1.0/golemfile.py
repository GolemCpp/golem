def configure(project):

    project.library(
        name="numbers", includes=["include"], source=["src"], cxx_standard=17
    )

    project.export(name="numbers", includes=["include"])
