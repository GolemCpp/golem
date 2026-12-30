#include "metrics.hpp"

#include <iostream>

#include <formatter.hpp>
#include <numbers.hpp>

namespace sources::metrics
{
    void count(const std::string &what, int how_many)
    {
        std::cout << formatter::format(repositories::numbers::write(how_many) + " " + what) << std::endl;
    }
}
