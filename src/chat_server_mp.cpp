// 多进程部署（SPEC-C）：父进程按 --workers 拉起多个 chat_server_co 子进程。
//
// 共享状态由 SQLite 承担：每个 worker 独立监听（SO_REUSEPORT），启动时从
// 数据库恢复最近 1000 条，之后按 SYNC_INTERVAL_MS 增量补齐；所有 worker
// 复用协程版同一套 SSE/WS/长轮询实现，不再保留“状态互相独立”的实验分支。
#include "co_http/io_context.hpp"

#include "server_cli.hpp"

#include <cerrno>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <exception>
#include <string>
#include <sys/wait.h>
#include <unistd.h>
#include <vector>

static pid_t g_children[64];
static int g_child_count = 0;

static void on_parent_signal(int) {
    g_quit = 1;
    for (int i = 0; i < g_child_count; ++i) {
        if (g_children[i] > 0) {
            kill(g_children[i], SIGTERM);
        }
    }
}

static int parse_workers(int argc, char **argv) {
    int workers = 2;
    for (int i = 1; i < argc; ++i) {
        if (std::strcmp(argv[i], "--workers") == 0 && i + 1 < argc) {
            workers = std::atoi(argv[++i]);
        } else if (std::strncmp(argv[i], "--workers=", 10) == 0) {
            workers = std::atoi(argv[i] + 10);
        }
    }
    if (workers < 1) {
        workers = 1;
    }
    if (workers > 32) {
        workers = 32;
    }
    return workers;
}

static bool env_positive_int(char const *name) {
    char const *v = std::getenv(name);
    if (!v || !*v) {
        return false;
    }
    try {
        return std::stoi(v) > 0;
    } catch (std::exception const &) {
        return false;
    }
}

// SPEC-C：多进程必须显式配置数据库、同步周期和 busy timeout。
static bool validate_env() {
    char const *db = std::getenv("CHAT_DB");
    if (!db || !*db) {
        std::fprintf(stderr, "[chat-mp] CHAT_DB is required\n");
        return false;
    }
    if (!env_positive_int("SYNC_INTERVAL_MS")) {
        std::fprintf(stderr, "[chat-mp] SYNC_INTERVAL_MS must be a positive integer\n");
        return false;
    }
    if (!env_positive_int("SQLITE_BUSY_TIMEOUT_MS")) {
        std::fprintf(stderr, "[chat-mp] SQLITE_BUSY_TIMEOUT_MS must be a positive integer\n");
        return false;
    }
    return true;
}

static std::string co_binary_path() {
    char path[4096];
    ssize_t n = readlink("/proc/self/exe", path, sizeof(path) - 1);
    if (n <= 0) {
        return "chat_server_co";
    }
    path[n] = '\0';
    char *slash = std::strrchr(path, '/');
    if (!slash) {
        return "chat_server_co";
    }
    *slash = '\0';
    return std::string(path) + "/chat_server_co";
}

int main(int argc, char **argv) {
    if (server_cli::handle_version(argc, argv, "multiprocess", CO_HTTP_VERSION)) {
        return 0;
    }
    if (server_cli::handle_help(argc, argv,
                                "usage: chat_server_mp [--workers N] [--version] [--help]\n"
                                "  env: CHAT_DB, SYNC_INTERVAL_MS, SQLITE_BUSY_TIMEOUT_MS (required)\n"
                                "  多进程：N 个 chat_server_co 用 SO_REUSEPORT 共享端口（默认 2）\n")) {
        return 0;
    }
    if (!validate_env()) {
        return 2;
    }

    signal(SIGPIPE, SIG_IGN);
    int workers = parse_workers(argc, argv);
    std::string child_bin = co_binary_path();

    struct sigaction sa{};
    sa.sa_handler = on_parent_signal;
    sigemptyset(&sa.sa_mask);
    sa.sa_flags = 0;
    sigaction(SIGINT, &sa, nullptr);
    sigaction(SIGTERM, &sa, nullptr);

    for (int i = 0; i < workers; ++i) {
        pid_t pid = fork();
        if (pid == 0) {
            setenv("CHAT_DB_REQUIRED", "1", 1);
            execl(child_bin.c_str(), child_bin.c_str(), static_cast<char *>(nullptr));
            std::fprintf(stderr, "[chat-mp] exec '%s' failed: %s\n", child_bin.c_str(), std::strerror(errno));
            _exit(127);
        }
        if (pid < 0) {
            std::perror("fork");
            break;
        }
        g_children[g_child_count++] = pid;
    }
    if (g_child_count == 0) {
        std::fprintf(stderr, "[chat-mp] no worker started\n");
        return 1;
    }
    std::fprintf(stderr, "[chat-mp] started %d workers (SO_REUSEPORT)\n", g_child_count);

    int alive = g_child_count;
    while (alive > 0) {
        int status = 0;
        pid_t pid = waitpid(-1, &status, 0);
        if (pid < 0) {
            if (errno == EINTR) {
                continue;
            }
            break;
        }
        --alive;
        if (g_quit) {
            for (int i = 0; i < g_child_count; ++i) {
                if (g_children[i] > 0) {
                    kill(g_children[i], SIGTERM);
                }
            }
        }
    }
    return 0;
}
