#pragma once

#include <string>

namespace sources::checks
{
    // Compare a value with the expected one, and print both when they differ.
    bool is_equal(const std::string &value, const std::string &expected);
}
