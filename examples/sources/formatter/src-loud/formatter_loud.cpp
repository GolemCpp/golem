#include "formatter_loud.hpp"

#include <algorithm>
#include <cctype>

#include <clock.hpp>

namespace sources::formatter
{
    std::string format_loud(const std::string &message)
    {
        std::string loud = message;
        std::transform(loud.begin(), loud.end(), loud.begin(), [](unsigned char letter) {
            return static_cast<char>(std::toupper(letter));
        });

        return clock::stamp() + " " + loud;
    }
}
