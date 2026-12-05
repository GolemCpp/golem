#pragma once

#include <string>

namespace sources::clock
{
    // Stamp a line with the number of lines stamped before it.
    //
    // The count lives in this library, therefore every consumer of one build of
    // it reads the same one.
    std::string stamp();
}
