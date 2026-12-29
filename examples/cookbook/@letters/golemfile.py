def configure(project):

    library = project.library(
        name="letters", includes=["include"], source=["src"], cxx_standard=17
    )

    # A lock holding this dependency is resolved for one operating system.
    # See "conditioned_on" and "resolved_for" in the lock.
    library.when(osystem="windows", defines=["NOMINMAX"])

    project.export(name="letters", includes=["include"])
