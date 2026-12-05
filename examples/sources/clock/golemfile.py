def configure(project):

    project.library(name="clock", includes=["include"], source=["src"])

    project.export(name="clock", includes=["include"])
