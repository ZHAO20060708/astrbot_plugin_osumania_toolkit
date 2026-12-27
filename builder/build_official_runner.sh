#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
case "$(uname -m)" in
  aarch64|arm64) name=official_minacalc_runner-aarch64 ;;
  x86_64|amd64) name=official_minacalc_runner ;;
  *) echo "Unsupported architecture: $(uname -m)" >&2; exit 1 ;;
esac
out="${1:-$ROOT/../algorithm/ett/$name}"
g++ -std=c++20 -O2 -DSTANDALONE_CALC \
  -I "$ROOT/etterna/src/Etterna/MinaCalc" \
  -I "$ROOT/etterna/src/Etterna" \
  -I "$ROOT/etterna/extern/sse2neon" \
  "$ROOT/official_minacalc_runner.cpp" \
  "$ROOT/etterna/src/Etterna/MinaCalc/MinaCalc.cpp" -o "$out"
chmod 755 "$out"
echo "Built $out"
