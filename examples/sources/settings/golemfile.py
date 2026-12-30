def configure(project):

    # The journal declares the settings too, which makes a cycle.
    project.dependency(name="journal", directory="../journal", link="static")

    project.library(
        name="settings",
        includes=["include"],
        source=["src"],
        deps=["journal"],
        cxx_standard=17,
    )

    project.export(name="settings", includes=["include"], deps=["journal"])
