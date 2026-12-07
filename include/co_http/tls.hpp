// 可选 TLS 服务端（OpenSSL）：TLS_CERT / TLS_KEY 同时设置后监听端口改为 HTTPS。
// SPEC-B：默认证书 + SNI 多证书、ALPN（仅 http/1.1）、close_notify（async_tls_shutdown）。
#pragma once

#include <algorithm>
#include <cctype>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <string>
#include <string_view>
#include <vector>

#include <openssl/err.h>
#include <openssl/ssl.h>

struct tls_sni_entry {
    std::string host;
    std::string cert_file;
    std::string key_file;
};

struct tls_config {
    std::string cert_file;
    std::string key_file;
    std::vector<tls_sni_entry> sni;
    std::string alpn = "http/1.1";
    int shutdown_timeout_ms = -1; // -1 表示继承 WRITE_TIMEOUT_MS
};

inline std::string tls_trim(std::string_view text) {
    size_t begin = 0;
    size_t end = text.size();
    while (begin < end && std::isspace(static_cast<unsigned char>(text[begin]))) {
        ++begin;
    }
    while (end > begin && std::isspace(static_cast<unsigned char>(text[end - 1]))) {
        --end;
    }
    return std::string(text.substr(begin, end - begin));
}

inline std::string tls_lower(std::string text) {
    for (char &c : text) {
        c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
    }
    return text;
}

// TLS_SNI="host=cert,key;host2=cert2,key2"
inline bool parse_tls_sni(std::string_view text, std::vector<tls_sni_entry> &out, std::string &err) {
    out.clear();
    std::map<std::string, bool> seen;
    size_t pos = 0;
    while (pos <= text.size()) {
        size_t end = text.find(';', pos);
        if (end == std::string_view::npos) {
            end = text.size();
        }
        std::string item = tls_trim(text.substr(pos, end - pos));
        if (!item.empty()) {
            size_t eq = item.find('=');
            if (eq == std::string::npos) {
                err = "TLS_SNI entry must be host=cert,key";
                return false;
            }
            std::string host = tls_lower(tls_trim(item.substr(0, eq)));
            std::string paths = tls_trim(item.substr(eq + 1));
            size_t comma = paths.find(',');
            if (host.empty() || comma == std::string::npos) {
                err = "TLS_SNI entry must be host=cert,key";
                return false;
            }
            std::string cert = tls_trim(paths.substr(0, comma));
            std::string key = tls_trim(paths.substr(comma + 1));
            if (cert.empty() || key.empty() || key.find(',') != std::string::npos) {
                err = "TLS_SNI entry must be host=cert,key";
                return false;
            }
            if (seen.count(host)) {
                err = "TLS_SNI duplicate host: " + host;
                return false;
            }
            seen[host] = true;
            out.push_back({host, cert, key});
        }
        if (end == text.size()) {
            break;
        }
        pos = end + 1;
    }
    return true;
}

inline bool tls_file_readable(std::string const &path) {
    FILE *f = std::fopen(path.c_str(), "rb");
    if (!f) {
        return false;
    }
    std::fclose(f);
    return true;
}

inline tls_config tls_config_from_env(std::string &err) {
    tls_config cfg;
    if (char const *v = std::getenv("TLS_CERT"); v) {
        cfg.cert_file = v;
    }
    if (char const *v = std::getenv("TLS_KEY"); v) {
        cfg.key_file = v;
    }
    if (char const *v = std::getenv("TLS_SNI"); v && *v) {
        if (!parse_tls_sni(v, cfg.sni, err)) {
            return cfg;
        }
    }
    if (char const *v = std::getenv("TLS_ALPN"); v && *v) {
        cfg.alpn = v;
    }
    if (cfg.alpn != "http/1.1") {
        err = "TLS_ALPN only supports http/1.1";
    }
    if (char const *v = std::getenv("TLS_SHUTDOWN_TIMEOUT_MS"); v && *v) {
        try {
            cfg.shutdown_timeout_ms = std::stoi(v);
        } catch (std::exception const &) {
            err = "TLS_SHUTDOWN_TIMEOUT_MS is not a valid integer";
        }
    }
    return cfg;
}

struct tls_context {
    SSL_CTX *ctx = nullptr;
    std::map<std::string, SSL_CTX *> sni_ctxs;
    tls_config cfg;

    [[nodiscard]] bool enabled() const {
        return ctx != nullptr;
    }

    bool init(tls_config const &config, std::string &err) {
        reset();
        if (config.cert_file.empty() || config.key_file.empty()) {
            err = "TLS_CERT and TLS_KEY must both be set";
            return false;
        }
        if (config.alpn != "http/1.1") {
            err = "TLS_ALPN only supports http/1.1";
            return false;
        }
        if (config.shutdown_timeout_ms < -1) {
            err = "TLS_SHUTDOWN_TIMEOUT_MS must be non-negative";
            return false;
        }
        if (!tls_file_readable(config.cert_file) || !tls_file_readable(config.key_file)) {
            err = "TLS certificate/key file is not readable";
            return false;
        }
        cfg = config;
        ctx = make_ctx(cfg.cert_file, cfg.key_file, err);
        if (!ctx) {
            reset();
            return false;
        }
        for (auto const &entry : cfg.sni) {
            SSL_CTX *sub = make_ctx(entry.cert_file, entry.key_file, err);
            if (!sub) {
                reset();
                return false;
            }
            sni_ctxs[entry.host] = sub;
        }
        SSL_CTX_set_tlsext_servername_callback(ctx, on_servername);
        SSL_CTX_set_tlsext_servername_arg(ctx, this);
        SSL_CTX_set_alpn_select_cb(ctx, on_alpn_select, this);
        for (auto &[host, sub] : sni_ctxs) {
            (void)host;
            SSL_CTX_set_alpn_select_cb(sub, on_alpn_select, this);
        }
        return true;
    }

    bool init(std::string const &cert_file, std::string const &key_file) {
        std::string err;
        tls_config config;
        config.cert_file = cert_file;
        config.key_file = key_file;
        if (!init(config, err)) {
            std::fprintf(stderr, "[tls] %s\n", err.c_str());
            return false;
        }
        return true;
    }

    // 兼容旧入口：从环境变量读取完整配置；两者都未设置时保持未启用。
    bool init_from_env(std::string &err) {
        tls_config config = tls_config_from_env(err);
        if (!err.empty()) {
            return false;
        }
        if (config.cert_file.empty() && config.key_file.empty()) {
            return true;
        }
        if (config.cert_file.empty() || config.key_file.empty()) {
            err = "TLS_CERT and TLS_KEY must both be set";
            return false;
        }
        return init(config, err);
    }

    void inherit_write_timeout(int write_timeout_ms) {
        if (cfg.shutdown_timeout_ms < 0) {
            cfg.shutdown_timeout_ms = write_timeout_ms;
        }
    }

    [[nodiscard]] int shutdown_timeout_ms() const {
        return cfg.shutdown_timeout_ms < 0 ? 10000 : cfg.shutdown_timeout_ms;
    }

    SSL *new_ssl(int fd) {
        if (!ctx) {
            return nullptr;
        }
        SSL *ssl = SSL_new(ctx);
        if (!ssl) {
            return nullptr;
        }
        SSL_set_fd(ssl, fd);
        SSL_set_accept_state(ssl);
        return ssl;
    }

    ~tls_context() {
        reset();
    }

  private:
    static SSL_CTX *make_ctx(std::string const &cert_file, std::string const &key_file, std::string &err) {
        SSL_CTX *out = SSL_CTX_new(TLS_server_method());
        if (!out) {
            err = "SSL_CTX_new failed";
            return nullptr;
        }
        SSL_CTX_set_min_proto_version(out, TLS1_2_VERSION);
        SSL_CTX_set_options(out, SSL_OP_NO_COMPRESSION);
        if (SSL_CTX_use_certificate_chain_file(out, cert_file.c_str()) != 1) {
            std::fprintf(stderr, "[tls] load cert '%s' failed: %s\n", cert_file.c_str(),
                         ERR_error_string(ERR_get_error(), nullptr));
            SSL_CTX_free(out);
            err = "load certificate chain failed";
            return nullptr;
        }
        if (SSL_CTX_use_PrivateKey_file(out, key_file.c_str(), SSL_FILETYPE_PEM) != 1) {
            std::fprintf(stderr, "[tls] load key '%s' failed: %s\n", key_file.c_str(),
                         ERR_error_string(ERR_get_error(), nullptr));
            SSL_CTX_free(out);
            err = "load private key failed";
            return nullptr;
        }
        if (SSL_CTX_check_private_key(out) != 1) {
            std::fprintf(stderr, "[tls] private key does not match certificate\n");
            SSL_CTX_free(out);
            err = "private key does not match certificate";
            return nullptr;
        }
        return out;
    }

    static int on_servername(SSL *ssl, int *alert, void *arg) {
        (void)alert;
        auto *self = static_cast<tls_context *>(arg);
        char const *name = SSL_get_servername(ssl, TLSEXT_NAMETYPE_host_name);
        if (!name || !*name) {
            return SSL_TLSEXT_ERR_OK;
        }
        auto it = self->sni_ctxs.find(tls_lower(name));
        if (it == self->sni_ctxs.end()) {
            return SSL_TLSEXT_ERR_OK;
        }
        SSL_set_SSL_CTX(ssl, it->second);
        return SSL_TLSEXT_ERR_OK;
    }

    static int on_alpn_select(SSL *, const unsigned char **out, unsigned char *outlen, const unsigned char *in,
                              unsigned int inlen, void *) {
        static const unsigned char kServer[] = "\x08http/1.1";
        unsigned char *selected = nullptr;
        int r = SSL_select_next_proto(&selected, outlen, kServer, static_cast<unsigned int>(sizeof(kServer) - 1), in,
                                      inlen);
        if (r == OPENSSL_NPN_NEGOTIATED) {
            *out = selected;
        }
        return r == OPENSSL_NPN_NEGOTIATED ? SSL_TLSEXT_ERR_OK : SSL_TLSEXT_ERR_ALERT_FATAL;
    }

    void reset() {
        for (auto &[host, sub] : sni_ctxs) {
            (void)host;
            SSL_CTX_free(sub);
        }
        sni_ctxs.clear();
        if (ctx) {
            SSL_CTX_free(ctx);
            ctx = nullptr;
        }
    }
};

inline tls_context &tls() {
    static tls_context instance;
    return instance;
}
