# MicroPython

Python for microcontrollers and constrained systems: a ~520 KB interpreter
with a fixed-size heap that starts in milliseconds. This port builds the
upstream `ports/unix` target for QNX Neutrino. Optionally, it also builds the
`qnx` module for message passing and resource managers from
[qnxpy](https://github.com/benji282007/qnxpy).

**Upstream:** https://github.com/micropython/micropython \
**Website:** https://micropython.org/ \
**Docs:** https://docs.micropython.org/

Tested with QNX SDP 8.0 on x86_64; aarch64le builds with the same recipe.
The upstream test-suite passes on target: 937 of 938 test files, with 126 skipped
for missing optional features. The one failure, `extmod/select_poll_basic.py`,
expects `POLLNVAL` after `close()`.

## Build
```bash
# 1. Clone repos into a workspace
mkdir -p workspace && cd workspace
git clone https://github.com/micropython/micropython.git
git clone https://github.com/qnx-ports/build-files.git

# 2. Pin the tested upstream commit and fetch the micropython-lib submodule
cd micropython
git checkout $(cat ../build-files/ports/micropython/UPSTREAM_COMMIT)
git submodule update --init --depth 1 lib/micropython-lib
cd ..

# 3. Source QNX SDP 8 and build (both architectures).
#    `make` applies patches/*.patch to the MicroPython tree first (idempotent).
source ~/qnx800/qnxsdp-env.sh
cd build-files/ports/micropython
make                       # or: make install, make micropython_tests
```

To also build in the `qnx` message-passing module from
[qnxpy](https://github.com/benji282007/qnxpy):
```bash
git clone https://github.com/benji282007/qnxpy.git ../../../qnxpy
make MICROPY_USER_C_MODULES=$PWD/../../../qnxpy/micropython
```

The patches are being proposed upstream; once merged, the `patches/`
directory can be dropped.

## Install and Run
```bash
scp nto-x86_64-o/build/micropython <user>@<target>:/usr/local/bin/      # or: make install
ssh <user>@<target> micropython -c "import sys; print(sys.platform)"    # -> qnx
```

## Run the upstream tests on target
```bash
make micropython_tests
scp -r nto-x86_64-o/test_staging <user>@<target>:~/micropython
ssh <user>@<target>
cd ~/micropython/tests && MICROPY_MICROPYTHON=../micropython python3 run-tests.py -j4
```
