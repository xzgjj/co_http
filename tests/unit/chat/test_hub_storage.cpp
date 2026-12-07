// SPEC-C hub 单测：SQLite 主键入库、id 补齐幂等、无重复内存条目。
#include "co_http/chat_business.hpp"

#include <cstdio>
#include <cstdlib>
#include <string>
#include <unistd.h>

static int g_failures = 0;
static int g_checks = 0;

#define CHECK(cond) \
    do { \
        ++g_checks; \
        if (!(cond)) { \
            ++g_failures; \
            std::fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); \
        } \
    } while (0)

static void test_memory_ring() {
    auto &h = chat::get_hub();
    h.capacity = 3;
    h.messages.clear();
    h.base = 0;
    h.append({"a", "1"});
    h.append({"b", "2"});
    h.append({"c", "3"});
    h.append({"d", "4"});
    CHECK(h.messages.size() == 3);
    CHECK(h.base == 1);
    CHECK(h.slice_json(0).find("\"d\"") != std::string::npos);
}

static std::string storage_path() {
    return "/tmp/co_http_hub_test_" + std::to_string(static_cast<long long>(getpid())) + ".db";
}

static void test_storage_open_empty() {
    std::remove(storage_path().c_str());
    CHECK(chat::init_storage(storage_path(), 1000, 0));
    CHECK(chat::storage_enabled());
    chat::hub dbh;
    chat::load_storage_into_hub(dbh);
    CHECK(dbh.messages.empty());
}

static void test_storage_publish_once() {
    chat::hub dbh;
    CHECK(dbh.publish({"u", "hello"}) == chat::publish_result::ok);
    CHECK(dbh.messages.size() == 1);
    CHECK(dbh.last_seen_id > 0);
}

static void test_storage_sync_idempotent() {
    chat::hub dbh;
    dbh.sync_from_db(0);
    auto before = dbh.messages.size();
    auto seen = dbh.last_seen_id;
    CHECK(dbh.sync_from_db(seen) == 0);
    CHECK(dbh.messages.size() == before);
    CHECK(dbh.publish({"u", "second"}) == chat::publish_result::ok);
    CHECK(dbh.messages.size() == before + 1);
    CHECK(dbh.last_seen_id > seen);
}

int main() {
    test_memory_ring();
    test_storage_open_empty();
    test_storage_publish_once();
    test_storage_sync_idempotent();
    unlink(storage_path().c_str());
    std::printf("hub_storage tests: %d checks, %d failures\n", g_checks, g_failures);
    return g_failures == 0 ? 0 : 1;
}
