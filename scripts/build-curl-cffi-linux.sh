#!/bin/bash
# Build curl-impersonate (chrome158-tls) and a curl_cffi wheel against it,
# inside an x86_64 Ubuntu 24.04 container. Sources are mounted read-only at
# /in/curl-impersonate and /in/curl_cffi; the wheel is written to /out.
#
# Run from the directory that holds the curl-impersonate and curl_cffi
# checkouts (on Apple Silicon this runs under x86_64 emulation and is slow):
#
#   docker run --rm --platform linux/amd64 -v cffi-linux-src:/src \
#     -v "$PWD/curl-impersonate:/in/curl-impersonate:ro" \
#     -v "$PWD/curl_cffi:/in/curl_cffi:ro" -v "$PWD/curl_cffi/dist:/out" \
#     -v "$PWD/its-a-me-chrome/scripts/build-curl-cffi-linux.sh:/build.sh:ro" \
#     ubuntu:24.04 bash /build.sh
#
# The cffi-linux-src volume keeps the curl-impersonate build between runs;
# remove it (docker volume rm cffi-linux-src) to rebuild from scratch.
# The resulting linux_x86_64 wheel needs glibc 2.39+ (Ubuntu 24.04+).
set -euxo pipefail

export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q build-essential git ninja-build cmake pkg-config \
  ca-certificates curl bzip2 xz-utils unzip python3 python3-venv python3-dev

# Copy sources so nothing is written to the Mac checkouts. /src is a named
# volume: a finished curl-impersonate build is reused on reruns.
mkdir -p /src
if [ ! -f /src/install/lib/libcurl-impersonate.a ]; then
tar -C /in -cf - --exclude=curl-impersonate/build \
  --exclude=curl-impersonate/install --exclude=curl-impersonate/cffi-lib \
  --exclude='curl-impersonate/*.log' --exclude=curl_cffi/dist \
  --exclude=curl_cffi/build --exclude=curl_cffi/include \
  --exclude='curl_cffi/*.log' curl-impersonate curl_cffi | tar -C /src -xf -

# 1. curl-impersonate
cd /src/curl-impersonate
ARGS="-DCMAKE_INSTALL_PREFIX=/src/install -DCURL_CA_PATH=/etc/ssl/certs -DCURL_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt"
make prepare-libidn2 BUILD_DIR=build JOBS="$(nproc)"
make build BUILD_DIR=build CMAKE_CONFIGURE_ARGS="$ARGS" JOBS="$(nproc)"
make checkbuild BUILD_DIR=build CMAKE_CONFIGURE_ARGS="$ARGS"
cmake --install build
fi
cd /src/curl-impersonate
build/deps/build/curl/src/curl-impersonate --help all | grep -E "tls-grease-sigalgs|trust-anchors-permute"

# 2. One static archive for curl_cffi (as in the official release archives)
rm -rf /src/cffi-lib && mkdir -p /src/cffi-lib
{
  echo "create /src/cffi-lib/libcurl-impersonate.a"
  echo "addlib /src/install/lib/libcurl-impersonate.a"
  for lib in /src/install/lib/curl-impersonate/*.a; do echo "addlib $lib"; done
  echo "save"
  echo "end"
} | ar -M
PKG_CONFIG_PATH=/src/install/lib/pkgconfig pkg-config --static --libs libcurl-impersonate | tee /out/pkgconfig-libs.txt
# Keep only system libraries: everything bundled is in the merged archive.
SYSLIBS=$(PKG_CONFIG_PATH=/src/install/lib/pkgconfig pkg-config --static --libs libcurl-impersonate \
  | tr ' ' '\n' | grep -E '^-l(pthread|dl|m|rt|stdc\+\+|resolv|c)$' | sort -u | tr '\n' ' ')
cat > /src/cffi-lib/libcurl-impersonate.pc <<EOF
prefix=/src/cffi-lib
libdir=\${prefix}
Name: libcurl-impersonate
Description: merged static libcurl-impersonate (chrome158-tls)
Version: 8.23.0
Libs: -L\${libdir} -lcurl-impersonate
Libs.private: $SYSLIBS
EOF
cat /src/cffi-lib/libcurl-impersonate.pc

# 3. curl_cffi wheel (fresh copy of the source each run)
rm -rf /src/curl_cffi
tar -C /in -cf - --exclude=curl_cffi/dist --exclude=curl_cffi/build   --exclude=curl_cffi/include --exclude='curl_cffi/*.log' curl_cffi | tar -C /src -xf -
cd /src/curl_cffi
mkdir -p include && cp -R /src/install/include/curl include/curl
rm -rf /venv /t
python3 -m venv /venv
/venv/bin/pip install -q --upgrade pip build
# BoringSSL is C++; the merged archive does not bundle a C++ runtime, so link
# the system libstdc++ (--no-as-needed keeps it despite its position).
LDFLAGS="-Wl,--no-as-needed -lstdc++" \
  IMPERSONATE_BUILD_DIR=/src/cffi-lib /venv/bin/python -m build --wheel
rm -f /out/*.whl
cp dist/*.whl /out/

# 4. Smoke test the wheel in a fresh venv
python3 -m venv /t
/t/bin/pip install -q /out/*.whl
cd /
ldd /t/lib/python3*/site-packages/curl_cffi/_wrapper.abi3.so
/t/bin/python -c "
from curl_cffi.const import CurlOpt
from curl_cffi import requests
import curl_cffi
print(curl_cffi.__curl_version__)
print('constants:', CurlOpt.TLS_GREASE_SIGALGS, CurlOpt.TLS_TRUST_ANCHORS_PERMUTE)
r = requests.get('https://itsayou.smittn.com:8443/json', impersonate='chrome152_macos',
                 curl_options={CurlOpt.TLS_GREASE_SIGALGS: 1})
print('itsayou:', r.status_code, 'sigalg GREASE', r.json()['tls']['grease'].get('signature_algorithms'))
"
ls -la /out
