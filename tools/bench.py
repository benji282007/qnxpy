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
rows["Python client -> Python server"] = py_client("bench-py")
with qnxpy.open("bench-py") as c:
    c.pulse(1)
t.join(5)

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
print(f"\nqnxpy.so size: {os.path.getsize(so)/1024:.1f} KiB")
print(f"python3 startup: {bare*1000:.0f} ms bare, {cold*1000:.0f} ms with 'import qnxpy'")
print(json.dumps({"rows": rows, "so_kib": round(os.path.getsize(so)/1024, 1), "startup_ms": [round(bare*1000), round(cold*1000)]}))
