#!/usr/bin/env python3
"""Render the demo video from a captured `demo.sh` run (no voice-over; captions on screen).

    tools/vm.sh run 'cd /tmp/qnxpy; yes "" | head -40 | PYTHONPATH=. sh demo.sh 2>&1' > demo-raw.txt
    python3 tools/make_video.py demo-raw.txt qnxpy-demo.mp4 [gallery-dir]

Every terminal line shown is real output from the capture. Needs Pillow and ffmpeg.
SPDX-License-Identifier: Apache-2.0
"""
import os
import re
import subprocess
import sys
import tempfile

from PIL import Image, ImageDraw, ImageFont

W, H = 1920, 1080
BG, PANE, FG, DIM = (14, 17, 23), (22, 27, 36), (220, 226, 235), (120, 132, 150)
ACCENT, CMD, BAD, GOOD, WARN = (64, 196, 255), (255, 206, 84), (255, 99, 99), (98, 222, 130), (255, 170, 70)
MONO = "/System/Library/Fonts/Menlo.ttc"
SANS = "/System/Library/Fonts/Helvetica.ttc"


def font(path, size, index=0):
    try:
        return ImageFont.truetype(path, size, index=index)
    except OSError:
        return ImageFont.load_default()


F_MONO = font(MONO, 23)
F_TITLE = font(SANS, 44, 1)
F_CAP = font(SANS, 30)
F_BIG = font(SANS, 86, 1)
F_MID = font(SANS, 40)
F_SMALL = font(SANS, 26)

# Plain-English captions per demo step (what a voice-over would say).
CAPTIONS = {
    1: ("A QNX device in 16 lines of Python",
        "qnxpy turns a Python loop into a QNX resource manager that owns a path like /dev/sensor."),
    2: ("Start it: /dev/sensor appears",
        "The QNX process manager now routes every open() of /dev/sensor to this Python process."),
    3: ("Ordinary tools treat it as a driver",
        "cat and echo work unchanged. Bad input returns a real errno to the C caller (EINVAL)."),
    4: ("Underneath: synchronous message passing",
        "pidin shows cat REPLY-blocked on the Python pid: read() is a MsgSend that Python answers."),
    5: ("The same sensor in C is 88 lines",
        "resmgr_attach, iofunc defaults, a dispatch loop, offsets and IOVs: qnxpy hides all of it."),
    6: ("A plain C program talks to Python",
        "Raw MsgSend and pulses between an unmodified C client and a Python server."),
    7: ("Crash safety comes from the kernel",
        "kill -9 the Python server: QNX removes the path and releases any blocked clients."),
    8: ("Same script, MicroPython: a new port for QNX",
        "Three patches; 937 of 938 upstream test files pass on QNX. /dev/sensor online in 23 ms."),
    9: ("Hardware-in-the-loop testing without hardware",
        "Python mocks the sensor and a devctl-driven heater; the real C thermostat is tested, unmodified."),
    10: ("AI: an MCP server running on the QNX target",
         "A scripted MCP session (the calls an AI assistant makes) mocks hardware and injects faults."),
    11: ("Numbers (QEMU emulation: compare rows)",
         "C to Python round trip in tens of microseconds; MicroPython is the fast-start option."),
    12: ("All tests run on the QNX target",
         "60 on-target tests: CPython, C, MicroPython, the thermostat and the MCP server."),
}
# Extra beat on the most important lines
EMPH = [(re.compile(r"0\.0 HEAT_ON|# BUG|fail-unsafe"), BAD), (re.compile(r"FAULT HEAT_OFF"), GOOD),
        (re.compile(r"\bREPLY\b"), WARN), (re.compile(r"^OK$|\.\.\. ok$|Ran \d+ tests"), GOOD),
        (re.compile(r"No such file|Invalid|Inappropriate|exit=1"), WARN)]


def parse(raw):
    text = re.sub(r"\x1b\[[0-9;]*m", "", raw)
    steps, cur = [], None
    for line in text.split("\n"):
        m = re.match(r"== (\d+)\. (.*)", line)
        if m:
            cur = {"n": int(m.group(1)), "lines": []}
            steps.append(cur)
            continue
        if cur is None:
            continue
        line = line.replace("(enter)", "")
        if line.startswith("qnxpy - github.com"):
            continue
        cur["lines"].append(line.rstrip())
    for s in steps:
        while s["lines"] and not s["lines"][-1]:
            s["lines"].pop()
        while s["lines"] and not s["lines"][0]:
            s["lines"].pop(0)
    return steps


def color_of(line):
    if line.startswith("# BUG") or line.startswith("# is 0"):
        return BAD
    if line.startswith("# "):
        return CMD
    for rx, c in EMPH:
        if rx.search(line):
            return c
    if line.startswith(">>>"):
        return ACCENT
    return FG


def clip(line, n=128):
    return line if len(line) <= n else line[: n - 1] + "…"


def frame_step(n, lines, shown):
    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im)
    title, cap = CAPTIONS.get(n, ("", ""))
    d.text((60, 36), "%d/12" % n, font=F_SMALL, fill=DIM)
    d.text((140, 26), title, font=F_TITLE, fill=FG)
    d.text((60, 92), cap, font=F_CAP, fill=ACCENT)
    d.rounded_rectangle((40, 150, W - 40, H - 70), 18, fill=PANE)
    for i, c in enumerate([(255, 95, 86), (255, 189, 46), (39, 201, 63)]):
        d.ellipse((66 + i * 30, 168, 82 + i * 30, 184), fill=c)
    d.text((170, 164), "root@qnx: /tmp/qnxpy   (QNX 8.0.0 x86_64, QEMU)", font=F_SMALL, fill=DIM)
    y, maxl = 208, 28
    vis = lines[:shown][-maxl:]
    for line in vis:
        d.text((70, y), clip(line), font=F_MONO, fill=color_of(line))
        y += 28
    d.text((60, H - 52), "qnxpy  ·  github.com/benji282007/qnxpy", font=F_SMALL, fill=DIM)
    return im


def card(lines):
    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im)
    y = 300
    for text, f, c in lines:
        w = d.textlength(text, font=f)
        d.text(((W - w) / 2, y), text, font=f, fill=c)
        y += f.size + 34
    return im


GALLERY = {3: "2-cat-and-echo.png", 4: "3-reply-blocked.png", 9: "4-hil-thermostat.png",
           10: "5-mcp-ai-session.png", 12: "6-tests.png"}


def main():
    raw, out = sys.argv[1], sys.argv[2]
    gallery = sys.argv[3] if len(sys.argv) > 3 else None     # optional: save stills for Devpost
    if gallery:
        os.makedirs(gallery, exist_ok=True)
    steps = parse(open(raw, encoding="utf-8", errors="replace").read())
    tmp = tempfile.mkdtemp(prefix="qnxpy-video-")
    seq = []                                  # (png, seconds)

    def add(im, secs):
        p = os.path.join(tmp, "f%04d.png" % len(seq))
        im.save(p)
        seq.append((p, secs))

    title = card([("qnxpy", F_BIG, FG),
              ("Write a QNX device in 20 lines of Python,", F_MID, FG),
              ("and existing C programs can't tell the difference.", F_MID, FG),
              ("Native message passing for CPython and a new MicroPython port,", F_SMALL, ACCENT),
              ("plus an MCP server that lets AI assistants test live QNX targets.", F_SMALL, ACCENT)])
    add(title, 6.0)
    if gallery:
        title.save(os.path.join(gallery, "1-title.png"))
    for s in steps:
        lines = s["lines"]
        # reveal: command lines quickly, output in up to 5 chunks, then hold
        cuts = [i + 1 for i, l in enumerate(lines) if l.startswith("# ") and not l.startswith(("# BUG", "# is 0"))]
        k = max(1, len(lines) // 5)
        cuts += list(range(k, len(lines) + 1, k)) + [len(lines)]
        cuts = sorted(set(c for c in cuts if c > 0))
        reveal = min(1.2, 5.0 / max(1, len(cuts)))
        for c in cuts[:-1]:
            add(frame_step(s["n"], lines, c), reveal)
        hold = {1: 9, 4: 9, 9: 8, 10: 14, 11: 9}.get(s["n"], 6)
        final = frame_step(s["n"], lines, len(lines))
        add(final, hold)
        if gallery and s["n"] in GALLERY:
            final.save(os.path.join(gallery, GALLERY[s["n"]]))
    add(card([("qnxpy", F_BIG, FG),
              ("github.com/benji282007/qnxpy", F_MID, ACCENT),
              ("Codelab: docs/codelab.md   ·   qnx-ports PR #388 (MicroPython recipe)", F_SMALL, FG),
              ("60 on-target tests   ·   937/938 MicroPython upstream tests on QNX", F_SMALL, FG),
              ("Run under QEMU emulation; numbers compare rows, not absolutes.", F_SMALL, DIM)]), 7.0)

    lst = os.path.join(tmp, "list.txt")
    with open(lst, "w") as f:
        for p, secs in seq:
            f.write("file '%s'\nduration %.3f\n" % (p, secs))
        f.write("file '%s'\n" % seq[-1][0])    # concat demuxer needs the last file twice
    total = sum(s for _, s in seq)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lst,
                    "-vf", "fps=30,format=yuv420p", "-c:v", "libx264", "-preset", "medium",
                    "-crf", "18", "-movflags", "+faststart", out], check=True)
    print("wrote %s, %.1f s, %d frames, scratch in %s" % (out, total, len(seq), tmp))


if __name__ == "__main__":
    main()
