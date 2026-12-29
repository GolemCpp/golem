def configure(project):

    # The settings declare the journal too, which makes a cycle.
    project.dependency(name="settings", directory="../settings", link="static")

    project.library(
        name="journal",
        includes=["include"],
        source=["src"],
        deps=["settings"],
        cxx_standard=17,
    )

    project.export(name="journal", includes=["include"], deps=["settings"])
