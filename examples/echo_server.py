"""Answer plain C clients (MsgSend) and pulses through a named channel."""
import qnxpy

with qnxpy.Channel("qnxpy-demo") as ch:
    print("listening as 'qnxpy-demo', chid", ch.chid, flush=True)
    for msg in ch:
        if isinstance(msg, qnxpy.Pulse):
            print(f"pulse code={msg.code} value={msg.value}", flush=True)
            if msg.code == 1:                   # code 1 = shut down
                break
            continue
        text = msg.data.rstrip(b"\0").decode()
        print(f"pid {msg.pid} sent {text!r}", flush=True)
        msg.reply(f"python got: {text.upper()}".encode() + b"\0")
