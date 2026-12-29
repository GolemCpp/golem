#include "journal.hpp"

#include <iostream>
#include <settings.hpp>

namespace sources::journal
{
    void write(const std::string& line)
    {
        std::cout << settings::read("prefix") << line << std::endl;
    }
}
