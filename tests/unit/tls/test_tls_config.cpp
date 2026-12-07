// SPEC-B 配置解析单测：SNI 列表、大小写、重复 host、ALPN 取值。
#include "co_http/tls.hpp"

#include <cstdio>
#include <string>
#include <vector>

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

static void test_parse_sni() {
    std::vector<tls_sni_entry> out;
    std::string err;
    CHECK(parse_tls_sni(" localhost=cert.pem,key.pem ; ALT.localhost=alt.pem,alt.key ", out, err));
    CHECK(out.size() == 2);
    CHECK(out[0].host == "localhost");
    CHECK(out[0].cert_file == "cert.pem");
    CHECK(out[1].host == "alt.localhost");
    CHECK(out[1].key_file == "alt.key");
}

static void test_parse_sni_errors() {
    std::vector<tls_sni_entry> out;
    std::string err;
    CHECK(!parse_tls_sni("localhost=cert.pem", out, err));
    CHECK(!err.empty());
    err.clear();
    CHECK(!parse_tls_sni("localhost=a,b,c", out, err));
    CHECK(!err.empty());
    err.clear();
    CHECK(!parse_tls_sni("localhost=a,b;LOCALHOST=c,d", out, err));
    CHECK(err.find("duplicate") != std::string::npos);
}

static void test_alpn_rejects_h2() {
    setenv("TLS_ALPN", "h2", 1);
    std::string err;
    tls_config cfg = tls_config_from_env(err);
    CHECK(!err.empty());
    CHECK(cfg.alpn == "h2");
    unsetenv("TLS_ALPN");
}

int main() {
    test_parse_sni();
    test_parse_sni_errors();
    test_alpn_rejects_h2();
    std::printf("tls_config tests: %d checks, %d failures\n", g_checks, g_failures);
    return g_failures == 0 ? 0 : 1;
}
