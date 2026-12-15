"""Serve plain C clients (MsgSend / MsgSendPulse) on a named channel.

    ./qnxmsg qnxpy-demo "hello"        -> reply: python got: HELLO
    ./qnxmsg -p qnxpy-demo 1 0         -> pulse code 1 stops the server
"""
import sys
try:
    import qnxpy as qnx
except ImportError:
    import qnx

def say(*a):
    print(*a)
    if hasattr(sys.stdout, "flush"):
        sys.stdout.flush()

with qnx.Channel("qnxpy-demo") as ch:
    say("listening as 'qnxpy-demo'")
    for msg in ch:
        if isinstance(msg, qnx.Pulse):
            say("pulse code=%d value=%d" % (msg.code, msg.value))
            if msg.code == 1:
                break
            continue
        text = msg.data.rstrip(b"\0").decode()
        say("pid %d sent %r" % (msg.pid, text))
        msg.reply(b"python got: " + text.upper().encode() + b"\0")
