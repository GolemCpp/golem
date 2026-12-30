#pragma once

#include <string>

namespace sources::metrics
{
    // Write a stamped name to the standard output, without a count.
    void mark(const std::string &what);
}
