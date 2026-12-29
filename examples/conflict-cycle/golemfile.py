def configure(project):

    project.dependency(name="journal", directory="../sources/journal", link="static")

    project.program(
        name="hello-conflict-cycle",
        source=["src"],
        deps=["journal"],
        cxx_standard=17,
    )
