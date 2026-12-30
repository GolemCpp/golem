def configure(project):

    project.library(
        name="checks", includes=["include"], source=["src"], cxx_standard=17
    )

    project.export(name="checks", includes=["include"])
