# Contributing to qnxpy

Thanks for helping. qnxpy is small, so contributions are easy to review.

## Building

You need QNX SDP 8.0 (the free non-commercial licence works) and a Linux x86_64
shell or container:

```bash
source ~/qnx800/qnxsdp-env.sh
./build.sh                 # qnxpy.so + C tools        -> build/<arch>/
./build-micropython.sh     # patched MicroPython + qnx -> build/<arch>/micropython
```

## Testing

All tests run **on a QNX target**, because they need the real kernel. A QEMU image
made with `mkqnximage --python=yes` is enough (see [docs/codelab.md](docs/codelab.md), step 0).

```bash
tools/vm.sh push                                   # QNX_SSH_KEY / QNX_SSH_PORT / QNX_HOST
tools/vm.sh run 'python3 -m unittest -v test_qnxpy test_micropython test_thermostat'
```

Please add a test for any behaviour change, and paste the test output into the PR.

## Layout and rules

- `src/qnxpy_core.c` must stay free of Python headers. Both bindings share it.
- `src/qnxpy_cpython.c` and `micropython/qnx/modqnx.c` should expose **the same API**.
  If you add something to one, add it to the other, or document why it's missing.
- Every blocking call releases the GIL (CPython) or the VM lock (MicroPython), honours
  `timeout=`, and turns `EINTR` into a pending-signal check.
- A client must never be left REPLY-blocked by a bug in Python code: every received
  message or request needs a defined fate (a reply, an error, or `EIO`).

## MicroPython patches

The patches in `ports/micropython/patches` are meant for upstream. To change them, edit an
upstream MicroPython checkout at `ports/micropython/UPSTREAM_COMMIT`, commit with
`git commit -s`, and regenerate them with `git format-patch -2`. Upstream MicroPython requires
the `Signed-off-by` line. The patches stay under MicroPython's MIT licence.

## Licence

By contributing you agree that your contribution is licensed under Apache-2.0 (and, for
`ports/micropython/patches`, MIT).
