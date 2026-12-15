import qnx, _thread, gc
N = 200
def srv(ch):
    for i in range(N):
        m = ch.receive()
        junk = [bytearray(512) for _ in range(16)]
        gc.collect()
        m.reply(m.data)
def main():
    ch = qnx.Channel()
    _thread.start_new_thread(srv, (ch,))
    c = qnx.connect(0, ch.chid)
    for i in range(N):
        d = b"%d" % i * 50
        assert c.send(d, 1024) == d
    print("gc-ok")
main()
