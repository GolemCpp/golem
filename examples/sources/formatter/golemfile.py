def configure(project):

    project.dependency(name="clock", directory="../clock", link="static")

    # Only the export formatter-loud uses it.
    project.dependency(name="letters", directory="../letters", link="static")

    project.library(
        name="formatter",
        includes=["include"],
        source=["src"],
        deps=["clock"],
        cxx_standard=17,
    )

    project.export(name="formatter", includes=["include"], deps=["clock"])

    project.library(
        name="formatter-loud",
        includes=["include"],
        source=["src-loud"],
        deps=["clock", "letters"],
        cxx_standard=17,
    )

    project.export(
        name="formatter-loud", includes=["include"], deps=["clock", "letters"]
    )

    # By default: Asking to build the project with no specific target or import means
    # using the default set of exports defined below, and implicitly the targets they
    # serve.
    #
    # How do they match: An import has to match an export in the project, a target has
    # to exist inside an export. Exports can be defined explicitly as above, or are
    # implicit when only declaring a library.
    project.default(exports="formatter")
