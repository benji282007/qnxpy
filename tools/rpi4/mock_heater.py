# MicroPython mock of /dev/mheater: records DCMD_HEATER_SET, reads report the state.
import qnx
DCMD_HEATER_SET = 0x80040542
state = -1
for r in qnx.ResMgr("/dev/mheater", devctl=True):
    if r.kind == "devctl" and r.dcmd == DCMD_HEATER_SET:
        state = r.data[0]
        r.reply(b"")
    elif r.kind == "devctl":
        r.error(25)                      # ENOTTY
    elif r.kind == "read":
        r.reply("%d\n" % state if r.offset == 0 else "")
    else:
        r.reply()
