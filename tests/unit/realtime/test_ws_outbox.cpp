// SPEC-A 有界发送队列单测：顺序、控制帧优先、字节上限、两种慢消费者策略。
#include "co_http/ws_outbox.hpp"

#include <cstdio>
#include <string>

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

static std::string payload(std::string const &text) {
    return realtime::ws_encode_frame(realtime::ws_text, text);
}

static void test_fifo_order() {
    ws_outbox box(1024, ws_slow_policy::close);
    CHECK(box.push(payload("a"), false) == ws_push_result::accepted);
    CHECK(box.push(payload("b"), false) == ws_push_result::accepted);
    CHECK(box.pop()->frame == payload("a"));
    CHECK(box.pop()->frame == payload("b"));
}

static void test_control_priority() {
    int wakes = 0;
    ws_outbox box(1024, ws_slow_policy::close, [&](bool) { ++wakes; });
    CHECK(box.push(payload("a"), false) == ws_push_result::accepted);
    CHECK(box.push(realtime::ws_encode_frame(realtime::ws_pong, "p"), true) == ws_push_result::accepted);
    auto first = box.pop();
    CHECK(first.has_value());
    CHECK(first->control);
    CHECK(first->frame == realtime::ws_encode_frame(realtime::ws_pong, "p"));
    CHECK(box.pop()->frame == payload("a"));
    CHECK(!box.pop().has_value());
    CHECK(wakes == 2);
}

static void test_overflow_marks_closing() {
    ws_outbox box(10, ws_slow_policy::close);
    CHECK(box.push(payload("1234"), false) == ws_push_result::accepted);
    CHECK(box.bytes() <= 10);
    // 第二帧必然超限：清空数据、置 1013 终止帧。
    CHECK(box.push(payload("5678"), false) == ws_push_result::overflow);
    CHECK(box.closing());
    CHECK(box.empty() == false); // 只剩 close 终止帧
}

static void test_overflow_close_frame() {
    ws_outbox box(10, ws_slow_policy::close);
    CHECK(box.push(payload("1234"), false) == ws_push_result::accepted);
    CHECK(box.push(payload("5678"), false) == ws_push_result::overflow);
    auto item = box.pop();
    CHECK(item.has_value());
    CHECK(item->close_after);
    CHECK(item->frame.size() >= 4);
    CHECK(static_cast<unsigned char>(item->frame[0]) == 0x88);
    CHECK(int(static_cast<unsigned char>(item->frame[2])) * 256 + int(static_cast<unsigned char>(item->frame[3])) ==
          1013);
    CHECK(!box.pop().has_value());
}

static void test_drop_oldest_keeps_newest() {
    ws_outbox box(10, ws_slow_policy::drop_oldest);
    CHECK(box.push(payload("1234"), false) == ws_push_result::accepted);
    CHECK(box.push(payload("5678"), false) == ws_push_result::accepted);
    CHECK(!box.closing());
    auto item = box.pop();
    CHECK(item.has_value());
    CHECK(item->frame == payload("5678"));
    CHECK(!box.pop().has_value());
}

static void test_single_frame_too_large_closes() {
    ws_outbox box(4, ws_slow_policy::drop_oldest);
    CHECK(box.push(payload("1234567890"), false) == ws_push_result::overflow);
    CHECK(box.closing());
    auto item = box.pop();
    CHECK(item.has_value());
    CHECK(item->close_after);
}

static void test_close_drains_data_first() {
    ws_outbox box(1024, ws_slow_policy::close);
    CHECK(box.push(payload("data"), false) == ws_push_result::accepted);
    box.request_close(1000);
    auto first = box.pop();
    CHECK(first.has_value());
    CHECK(first->frame == payload("data"));
    auto second = box.pop();
    CHECK(second.has_value());
    CHECK(second->close_after);
    CHECK(!box.pop().has_value());
}

int main() {
    test_fifo_order();
    test_control_priority();
    test_overflow_marks_closing();
    test_overflow_close_frame();
    test_drop_oldest_keeps_newest();
    test_single_frame_too_large_closes();
    test_close_drains_data_first();
    std::printf("ws_outbox tests: %d checks, %d failures\n", g_checks, g_failures);
    return g_failures == 0 ? 0 : 1;
}
