import qnx
c = qnx.open("mp-t1")
r = []
r.append(c.send(b"abc") == b"cba")
# Payload starts 0x40 0x41: message type 0x4140, above _IO_MAX (0x1FF) as QNX requires.
p = bytes((i + 0x40) & 255 for i in range(100000))
try:
    got = c.send(p, len(p))
    r.append(got == bytes(reversed(p)))
    if not r[-1]: print("big: len", len(got))
except Exception as e:
    print("big:", repr(e)); r.append(False)
try:
    c.send(b"err"); r.append(False)
except OSError as e:
    r.append(e.errno == 16)
    if not r[-1]: print("err:", repr(e), e.errno)
print("client-ok" if all(r) else "client-bad %r" % r)
