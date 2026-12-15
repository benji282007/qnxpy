import qnx, gc
ch = qnx.Channel("mp-t3")
while True:
    m = ch.receive()
    m = None
    gc.collect()
