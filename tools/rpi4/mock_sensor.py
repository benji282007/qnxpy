# MicroPython mock of /dev/msensor: reads return the last text written to it.
import qnx
val = "18.0\n"
for r in qnx.ResMgr("/dev/msensor"):
    if r.kind == "read":
        r.reply(val if r.offset == 0 else "")
    elif r.kind == "write":
        val = r.text
        r.reply()
    else:
        r.reply()
