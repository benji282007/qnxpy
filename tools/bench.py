"""Benchmark: round-trip latency C<->C, C->Python, Python->C, Python->Python,
plus footprint numbers. Run on QNX:  python3 bench.py
Numbers on QEMU/TCG (emulated CPU) are only meaningful relative to each other."""
import json, os, statistics, subprocess, sys, threading, time
import qnxpy

N = int(os.environ.get("N", 3000))
SIZE = 64
HERE = os.path.dirname(os.path.abspath(__file__))
BENCH = os.path.join(HERE, "qnxbench")
rows = {}

def c_client(name):
    out = subprocess.run([BENCH, "client", name, str(N), str(SIZE)], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)

def py_client(name):
    c = qnxpy.open(name)
    data = b"x" * SIZE
    for _ in range(100):
        c.send(data, SIZE)
    t = []
    for _ in range(N):
        a = time.perf_counter_ns(); c.send(data, SIZE); t.append(time.perf_counter_ns() - a)
    t.sort(); c.close()
    us = lambda v: round(v / 1000, 1)
    return {"n": N, "size": SIZE, "p50_us": us(t[N // 2]), "p99_us": us(t[N * 99 // 100]), "mean_us": us(statistics.mean(t)), "min_us": us(t[0])}

def py_server(name, ready):
    with qnxpy.Channel(name) as ch:
        ready.set()
        for m in ch:
            if isinstance(m, qnxpy.Pulse):
                break
            m.reply(m.data)

# C server
srv = subprocess.Popen([BENCH, "server", "bench-c"], stdout=subprocess.PIPE, text=True)
srv.stdout.readline()
rows["C client -> C server"] = c_client("bench-c")
rows["Python client -> C server"] = py_client("bench-c")
srv.kill(); srv.wait(); srv.stdout.close()

# Python server
ready = threading.Event()
t = threading.Thread(target=py_server, args=("bench-py", ready), daemon=True); t.start(); ready.wait()
rows["C client -> Python server"] = c_client("bench-py")
rows["Python -> Python (same process)"] = py_client("bench-py")
with qnxpy.open("bench-py") as c:
    c.pulse(1)
t.join(5)

# MicroPython rows (if the binary is next to us)
MP = os.path.join(HERE, "micropython")
if os.path.exists(MP):
    srv = subprocess.Popen([MP, "-c",
        "import qnx\nfor m in qnx.Channel('bench-mp'):\n    m.reply(m.data)\n"])
    for _ in range(200):
        try:
            qnxpy.open("bench-mp").close(); break
        except OSError:
            time.sleep(0.02)
    rows["C client -> MicroPython server"] = c_client("bench-mp")
    srv.kill(); srv.wait()
    srv = subprocess.Popen([BENCH, "server", "bench-c2"], stdout=subprocess.PIPE, text=True)
    srv.stdout.readline()
    code = ("import qnx, time\n"
            "c = qnx.open('bench-c2'); d = b'x' * %d; t = []\n"
            "for i in range(100): c.send(d, %d)\n"
            "for i in range(%d):\n"
            "    a = time.ticks_us(); c.send(d, %d); t.append(time.ticks_diff(time.ticks_us(), a))\n"
            "t.sort(); print(t[len(t)//2], t[len(t)*99//100], sum(t)/len(t))\n") % (SIZE, SIZE, N, SIZE)
    out = subprocess.run([MP, "-c", code], capture_output=True, text=True, check=True).stdout.split()
    rows["MicroPython client -> C server"] = {"p50_us": float(out[0]), "p99_us": float(out[1]), "mean_us": float(out[2])}
    srv.kill(); srv.wait(); srv.stdout.close()

# device-online time and memory: the same sensor.py under each interpreter
def sensor_footprint(argv):
    t0 = time.perf_counter()
    p = subprocess.Popen(argv + [os.path.join(HERE, "sensor.py")])
    while not os.path.exists("/dev/sensor"):
        time.sleep(0.002)
    online = (time.perf_counter() - t0) * 1000
    open("/dev/sensor").read()
    mem = subprocess.run(["pidin", "-p", str(p.pid), "mem"], capture_output=True, text=True).stdout.splitlines()[1].split()
    p.kill(); p.wait()
    while os.path.exists("/dev/sensor"):
        time.sleep(0.01)
    code, data = mem[5], mem[6]
    return {"online_ms": round(online), "code": code, "data": data}

foot = {"CPython 3.13 + qnxpy": sensor_footprint([sys.executable])}
if os.path.exists(MP):
    foot["MicroPython + qnx"] = sensor_footprint([MP])

# footprint
so = os.path.join(HERE, "qnxpy.so")
t0 = time.perf_counter()
subprocess.run([sys.executable, "-c", "import qnxpy"], check=True)
cold = time.perf_counter() - t0
t0 = time.perf_counter()
subprocess.run([sys.executable, "-c", "pass"], check=True)
bare = time.perf_counter() - t0

print(f"{'path':34} {'p50 us':>8} {'p99 us':>8} {'mean us':>8}")
for k, v in rows.items():
    print(f"{k:34} {v['p50_us']:8.1f} {v['p99_us']:8.1f} {v['mean_us']:8.1f}")
print(f"\n{'sensor.py under':24} {'/dev/sensor online':>18} {'code':>8} {'data':>8}")
for k, v in foot.items():
    print(f"{k:24} {v['online_ms']:>15} ms {v['code']:>8} {v['data']:>8}")
if os.path.exists(MP):
    print(f"micropython binary (incl. qnx module): {os.path.getsize(MP)/1024:.0f} KiB")
print(f"\nqnxpy.so size: {os.path.getsize(so)/1024:.1f} KiB")
print(f"python3 startup: {bare*1000:.0f} ms bare, {cold*1000:.0f} ms with 'import qnxpy'")
print(json.dumps({"footprint": foot, "rows": rows, "so_kib": round(os.path.getsize(so)/1024, 1), "startup_ms": [round(bare*1000), round(cold*1000)]}))
