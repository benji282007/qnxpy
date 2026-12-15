#!/usr/bin/env python3
"""Render the demo video from a captured `demo.sh` run, with captions and an optional voice-over.

    tools/vm.sh run 'cd /tmp/qnxpy; yes "" | head -40 | PYTHONPATH=. sh demo.sh 2>&1' > demo-raw.txt
    python3 tools/make_video.py demo-raw.txt qnxpy-demo.mp4 [gallery-dir] \
        [--aarch64 docs/results/smoke-aarch64le-rpi4-qemu.txt] [--narrate]

--narrate speaks NARRATION with macOS `say` (voice in QNXPY_VOICE, default "Ava (Premium)"),
stretches each section to fit, and mixes in a quiet synthesized pad. Needs numpy for that.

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
    13: ("aarch64: QNX on an emulated Raspberry Pi 4",
         "QNX's Pi 4 BSP in QEMU raspi4b: the MicroPython port, C tools and HIL test all pass."),
}

# Voice-over per section: 0 = title card, 1..13 = steps, 14 = closing card.
NARRATION = {
    0: "This is Q N X pie. Write a Q N X device in about twenty lines of Python, "
       "and existing C programs can't tell the difference.",
    1: "Here's a temperature sensor, as a Python loop. Every read or write of slash dev slash sensor "
       "arrives as a request, and Python answers it.",
    2: "Start the script, and slash dev slash sensor appears. Q N X now routes every open of that path "
       "to this Python process.",
    3: "Ordinary tools like cat and echo just work. Write something invalid, and the caller gets a "
       "real error back: invalid argument.",
    4: "Underneath, this is Q N X message passing. pid in shows cat reply-blocked on the Python process. "
       "The C core defers the reply, so Python never runs inside a driver callback.",
    5: "The same sensor written in C is eighty-eight lines of resource manager boilerplate. "
       "Q N X pie hides all of it.",
    6: "Plain C programs talk to Python directly, with raw message passing and pulses.",
    7: "Kill the Python server with kill minus nine, and the kernel removes the path "
       "and releases any blocked clients.",
    8: "The same script runs on MicroPython, in a new Q N X port: three patches, and nine hundred "
       "thirty-seven of nine hundred thirty-eight upstream test files pass.",
    9: "That makes hardware-in-the-loop testing possible without hardware. Python mocks the sensor "
       "and a heater, and the real, unmodified C thermostat is tested against them.",
    10: "For A I, an M C P server runs on the Q N X target. This scripted session makes the same calls "
        "an assistant would: it mocks the hardware, injects a broken sensor reading, and shows the "
        "original thermostat turning the heater on. The fixed build fails safe.",
    11: "Some numbers, measured under emulation: a C to Python round trip takes tens of microseconds, "
        "and MicroPython starts fastest.",
    12: "All sixty tests run on the Q N X target: C Python, C, MicroPython, the thermostat, "
        "and the M C P server.",
    13: "And on arm sixty-four, Q N X's Raspberry Pi 4 board support boots in an emulator, "
        "where all fifteen smoke checks pass.",
    14: "Q N X pie is open source, with a step-by-step codelab. Thanks for watching.",
}
# Extra beat on the most important lines
EMPH = [(re.compile(r"0\.0 HEAT_ON|# BUG|fail-unsafe"), BAD), (re.compile(r"FAULT HEAT_OFF"), GOOD),
        (re.compile(r"\bREPLY\b"), WARN), (re.compile(r"^OK$|\.\.\. ok$|Ran \d+ tests|^PASS|0 failed"), GOOD),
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
    if line.startswith("PASS"):
        return GOOD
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
    d.text((60, 36), "%d/%d" % (n, max(CAPTIONS)), font=F_SMALL, fill=DIM)
    d.text((140, 26), title, font=F_TITLE, fill=FG)
    d.text((60, 92), cap, font=F_CAP, fill=ACCENT)
    d.rounded_rectangle((40, 150, W - 40, H - 70), 18, fill=PANE)
    for i, c in enumerate([(255, 95, 86), (255, 189, 46), (39, 201, 63)]):
        d.ellipse((66 + i * 30, 168, 82 + i * 30, 184), fill=c)
    where = ("serial console   (QNX 8.0.0 aarch64, Raspberry Pi 4 BSP, QEMU raspi4b)" if n == 13
             else "root@qnx: /tmp/qnxpy   (QNX 8.0.0 x86_64, QEMU)")
    d.text((170, 164), where, font=F_SMALL, fill=DIM)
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


RATE = 44100


def speak(text, tmp, key):
    """Render one section's voice-over with macOS `say`; return (path to wav, seconds)."""
    aiff, wav = os.path.join(tmp, "v%02d.aiff" % key), os.path.join(tmp, "v%02d.wav" % key)
    if os.environ.get("QNXPY_TTS") == "kokoro":     # Kokoro-82M (local, free): KOKORO_PY, KOKORO_MODELS
        py = os.path.expanduser(os.environ.get("KOKORO_PY", "~/Projects/firebase/video/tts/venv/bin/python"))
        models = os.path.expanduser(os.environ.get("KOKORO_MODELS", "~/Projects/firebase/video/tts/models"))
        code = ("import sys, soundfile as sf\nfrom kokoro_onnx import Kokoro\n"
                "k = Kokoro(sys.argv[1] + '/kokoro-v1.0.onnx', sys.argv[1] + '/voices-v1.0.bin')\n"
                "a, r = k.create(sys.argv[2], voice=sys.argv[3], speed=1.0, lang='en-us')\n"
                "sf.write(sys.argv[4], a, r)\n")
        aiff = os.path.join(tmp, "k%02d.wav" % key)
        subprocess.run([py, "-I", "-c", code, models, text, os.environ.get("QNXPY_VOICE", "am_michael"), aiff],
                       check=True)
    else:
        voice = os.environ.get("QNXPY_VOICE", "Ava (Premium)")
        subprocess.run(["say", "-v", voice, "-r", "172", "-o", aiff, text], check=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", aiff, "-ac", "1", "-ar", str(RATE),
                    "-c:a", "pcm_s16le", wav], check=True)
    import wave
    with wave.open(wav) as w:
        return wav, w.getnframes() / RATE


def soundtrack(total, voices, out):
    """Voice clips at their start times over a quiet four-chord pad; writes a 16-bit mono wav."""
    import wave
    import numpy as np
    n = int(total * RATE) + RATE
    t = np.arange(n) / RATE
    pad = np.zeros(n)
    chords = [(110.0, 164.81, 220.0, 261.63), (87.31, 130.81, 174.61, 220.0),
              (130.81, 196.0, 261.63, 329.63), (98.0, 146.83, 196.0, 246.94)]   # Am F C G
    span = 8.0
    for i in range(int(total / span) + 2):
        c0 = i * span - 1.5
        lo, hi = max(0, int(c0 * RATE)), min(n, int((c0 + span + 3.0) * RATE))
        if lo >= hi:
            continue
        tt = t[lo:hi] - c0
        env = np.sin(np.pi * np.clip(tt / (span + 3.0), 0, 1)) ** 2
        for f in chords[i % 4]:
            for det in (0.999, 1.001):
                pad[lo:hi] += env * np.sin(2 * np.pi * f * det * t[lo:hi]) / 8
    pad *= 0.2 / max(1e-9, np.abs(pad).max())
    fade = np.minimum(1, np.minimum(t / 2.0, np.maximum(0, total - t) / 3.0))
    mix = pad * fade
    duck = np.ones(n)
    for path, start, secs in voices:
        with wave.open(path) as w:
            v = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16) / 32768.0
        i = int(start * RATE)
        v = v[: max(0, n - i)]
        mix[i:i + len(v)] += v * 0.9
        duck[max(0, i - RATE // 4):i + len(v) + RATE // 4] = 0.6    # pad dips under the voice
    mix = pad * fade * duck + (mix - pad * fade)
    mix = np.clip(mix, -0.98, 0.98)[: int(total * RATE)]
    with wave.open(out, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE)
        w.writeframes((mix * 32767).astype(np.int16).tobytes())


def aarch64_step(log):
    """Step 13 from the Raspberry Pi 4 serial log: a few boot lines, then the smoke test."""
    lines = open(log, encoding="utf-8", errors="replace").read().split("\n")
    boot = [l for l in lines if l.startswith("cpu0: MIDR=")][:1] + [l for l in lines if l.startswith("Loading IFS")]
    a = next(i for i, l in enumerate(lines) if l.startswith("Welcome to QNX"))
    b = next(i for i, l in enumerate(lines) if "aarch64 smoke:" in l)
    return {"n": 13, "lines": [l.rstrip() for l in boot] + [""] + [l.rstrip() for l in lines[a:b + 1]]}


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    narrate = "--narrate" in sys.argv
    arm = sys.argv[sys.argv.index("--aarch64") + 1] if "--aarch64" in sys.argv else None
    if arm:
        args.remove(arm)
    raw, out = args[0], args[1]
    gallery = args[2] if len(args) > 2 else None     # optional: save stills for Devpost
    if gallery:
        os.makedirs(gallery, exist_ok=True)
    steps = parse(open(raw, encoding="utf-8", errors="replace").read())
    if arm:
        steps.append(aarch64_step(arm))
    else:
        CAPTIONS.pop(13, None)
    tmp = tempfile.mkdtemp(prefix="qnxpy-video-")
    seq = []                                  # (png, seconds)
    voices = []                               # (wav, start, seconds)
    clock = [0.0]
    LEAD = 0.5                                # silence before each voice-over

    def add(im, secs):
        p = os.path.join(tmp, "f%04d.png" % len(seq))
        im.save(p)
        seq.append((p, secs))
        clock[0] += secs

    def voice(key):
        """Start this section's voice-over now; return the time it needs on screen."""
        if not narrate or key not in NARRATION:
            return 0.0
        wav, secs = speak(NARRATION[key], tmp, key)
        voices.append((wav, clock[0] + LEAD, secs))
        return LEAD + secs + 0.9

    title = card([("qnxpy", F_BIG, FG),
              ("Write a QNX device in 20 lines of Python,", F_MID, FG),
              ("and existing C programs can't tell the difference.", F_MID, FG),
              ("Native message passing for CPython and a new MicroPython port,", F_SMALL, ACCENT),
              ("plus an MCP server that lets AI assistants test live QNX targets.", F_SMALL, ACCENT)])
    add(title, max(6.0, voice(0)))
    if gallery:
        title.save(os.path.join(gallery, "1-title.png"))
    for s in steps:
        lines = s["lines"]
        need = voice(s["n"])
        # reveal: command lines quickly, output in up to 5 chunks, then hold
        cuts = [i + 1 for i, l in enumerate(lines) if l.startswith("# ") and not l.startswith(("# BUG", "# is 0"))]
        k = max(1, len(lines) // 5)
        cuts += list(range(k, len(lines) + 1, k)) + [len(lines)]
        cuts = sorted(set(c for c in cuts if c > 0))
        reveal = min(1.2, 5.0 / max(1, len(cuts)))
        for c in cuts[:-1]:
            add(frame_step(s["n"], lines, c), reveal)
        hold = {1: 9, 4: 9, 9: 8, 10: 14, 11: 9}.get(s["n"], 6)
        if narrate:   # the voice sets the pace; keep a short beat on the final frame
            hold = max(2.5, need - reveal * (len(cuts) - 1))
        final = frame_step(s["n"], lines, len(lines))
        add(final, hold)
        if gallery and s["n"] in GALLERY:
            final.save(os.path.join(gallery, GALLERY[s["n"]]))
    need = voice(14)
    add(card([("qnxpy", F_BIG, FG),
              ("github.com/benji282007/qnxpy", F_MID, ACCENT),
              ("Codelab: docs/codelab.md   ·   qnx-ports PR #388 (MicroPython recipe)", F_SMALL, FG),
              ("60 on-target tests (x86_64)   ·   15 aarch64 smoke checks   ·   937/938 MicroPython upstream tests"
               if arm else "60 on-target tests   ·   937/938 MicroPython upstream tests on QNX", F_SMALL, FG),
              ("Run under QEMU emulation; numbers compare rows, not absolutes.", F_SMALL, DIM)]),
        max(7.0, need + 2.0))

    lst = os.path.join(tmp, "list.txt")
    with open(lst, "w") as f:
        for p, secs in seq:
            f.write("file '%s'\nduration %.3f\n" % (p, secs))
        f.write("file '%s'\n" % seq[-1][0])    # concat demuxer needs the last file twice
    total = sum(s for _, s in seq)
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lst]
    if narrate:
        wav = os.path.join(tmp, "soundtrack.wav")
        soundtrack(total, voices, wav)
        cmd += ["-i", wav, "-c:a", "aac", "-b:a", "192k", "-t", "%.3f" % total]
    cmd += ["-vf", "fps=30,format=yuv420p", "-c:v", "libx264", "-preset", "medium",
            "-crf", "18", "-movflags", "+faststart", out]
    subprocess.run(cmd, check=True)
    print("wrote %s, %.1f s, %d frames, scratch in %s" % (out, total, len(seq), tmp))


if __name__ == "__main__":
    main()
