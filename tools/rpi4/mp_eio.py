import qnx
c = qnx.open("mp-t3")
try:
    c.send(b"x", 8, 5); print("no-error")
except OSError as e:
    print("errno", e.errno)
