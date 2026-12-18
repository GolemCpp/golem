#pragma once

#include <string>

namespace sources::metrics
{
    // Write a formatted count of something to the standard output.
    void count(const std::string &what, int how_many);
}
