"""A fake temperature sensor at /dev/sensor, in plain Python.

    cat /dev/sensor          -> "21.50\n"
    echo 30 > /dev/sensor    -> sets the target; the reading drifts toward it
"""
import qnxpy

temp, target = 21.5, 21.5

for req in qnxpy.ResMgr("/dev/sensor"):
    if req.kind == "read":
        if req.offset == 0:                    # new read, not cat's EOF probe
            temp += (target - temp) * 0.5      # drift toward the target
        req.reply(f"{temp:.2f}\n")
    elif req.kind == "write":
        try:
            target = float(req.text)
            req.reply()                        # acknowledge all bytes
        except ValueError:
            req.error(22)                      # EINVAL -> "write: Invalid argument"
