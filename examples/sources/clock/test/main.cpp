#include <checks.hpp>
#include <clock.hpp>

#ifdef CLOCK_TEST_VERBOSE
#include <iostream>
#endif

int main()
{
    const bool is_first_right = sources::checks::is_equal(sources::clock::stamp(), "[1]");
    const bool is_second_right = sources::checks::is_equal(sources::clock::stamp(), "[2]");

#ifdef CLOCK_TEST_VERBOSE
    std::cout << "checked 2 stamps\n";
#endif

    return is_first_right && is_second_right ? 0 : 1;
}
