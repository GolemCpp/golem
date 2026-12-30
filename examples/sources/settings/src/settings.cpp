#include "settings.hpp"

#include <journal.hpp>

namespace sources::settings
{
    std::string read(const std::string& name)
    {
        if(name == "prefix")
        {
            return "> ";
        }

        journal::write("unknown setting: " + name);
        return "";
    }
}
