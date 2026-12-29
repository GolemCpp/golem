#include "metrics_stamped.hpp"

#include <iostream>

#include <clock.hpp>

namespace sources::metrics
{
    void mark(const std::string &what)
    {
        std::cout << clock::stamp() << " " << what << std::endl;
    }
}
