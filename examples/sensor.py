"""A fake temperature sensor at /dev/sensor, in plain Python.

    cat /dev/sensor          -> "21.50"
    echo 30 > /dev/sensor    -> new target; the reading drifts toward it

Runs unchanged on CPython (qnxpy) and MicroPython (qnx).
"""
try:
    import qnxpy as qnx          # CPython 3.13 shipped with QNX SDP 8.0
except ImportError:
    import qnx                   # MicroPython built with the qnx module

temp, target = 21.5, 21.5

for req in qnx.ResMgr("/dev/sensor"):
    if req.kind == "read":
        if req.offset == 0:                  # a new read, not cat's EOF probe
            temp += (target - temp) * 0.5    # drift toward the target
        req.reply("%.2f\n" % temp)
    elif req.kind == "write":
        try:
            if not -50 <= float(req.text) <= 150:    # also rejects nan and inf
                raise ValueError
            target = float(req.text)
            req.reply()                      # accept all bytes
        except ValueError:
            req.error(22)                    # EINVAL: "write: Invalid argument"
