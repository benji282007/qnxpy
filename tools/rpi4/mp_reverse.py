import qnx
for m in qnx.Channel("mp-t1"):
    m.reply(bytes(reversed(m.data))) if m.data != b"err" else m.error(16)
