#include <iostream>

#include <letters.hpp>
#include <numbers.hpp>

int main()
{
    std::cout << sources::letters::to_upper("hello from the cache") << std::endl;
    std::cout << repositories::numbers::write(1042) << std::endl;

    return 0;
}
