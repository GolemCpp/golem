#include "checks.hpp"

#include <iostream>

namespace sources::checks
{
    bool is_equal(const std::string &value, const std::string &expected)
    {
        if (value == expected)
        {
            return true;
        }

        std::cerr << "expected " << expected << ", got " << value << '\n';
        return false;
    }
}
