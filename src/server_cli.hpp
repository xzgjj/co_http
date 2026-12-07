// 两个服务入口共用的只读 CLI 判别：--version / --help。
#pragma once

#include <cstdio>
#include <cstring>

namespace server_cli {

inline bool handle_version(int argc, char **argv, char const *flavor, char const *version) {
    if (argc <= 1 || std::strcmp(argv[1], "--version") != 0) {
        return false;
    }
    std::printf("co_http %s (%s)\n", version, flavor);
    return true;
}

inline bool handle_help(int argc, char **argv, char const *usage) {
    if (argc <= 1 || std::strcmp(argv[1], "--help") != 0) {
        return false;
    }
    std::printf("%s", usage);
    return true;
}

} // namespace server_cli
