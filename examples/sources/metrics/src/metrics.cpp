#include "metrics.hpp"

#include <iostream>

#include <formatter.hpp>

namespace sources::metrics
{
    void count(const std::string &what, int how_many)
    {
        std::cout << formatter::format(std::to_string(how_many) + " " + what) << std::endl;
    }
}
