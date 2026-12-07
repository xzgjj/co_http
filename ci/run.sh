#!/usr/bin/env bash
# co_http CI 总入口（Linux/WSL）。Windows 用 ci/run.ps1 转交同一份实现。
set -euo pipefail
cd "$(dirname "$0")/.."
exec python3 ci/run.py "$@"
