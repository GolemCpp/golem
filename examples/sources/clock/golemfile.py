def configure(project):

    project.library(name="clock", includes=["include"], source=["src"], cxx_standard=17)

    project.export(name="clock", includes=["include"])
