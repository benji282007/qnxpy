#!/usr/bin/env python3
"""Draw docs/img/deferred-reply.png: how a read() on a qnxpy device is answered.
SPDX-License-Identifier: Apache-2.0"""
import sys
from PIL import Image, ImageDraw, ImageFont
W, H = 1920, 1080
BG, FG, DIM, ACC, WARN, GOOD = (14, 17, 23), (220, 226, 235), (120, 132, 150), (64, 196, 255), (255, 170, 70), (98, 222, 130)
S = lambda n, i=0: ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", n, index=i)
M = ImageFont.truetype("/System/Library/Fonts/Menlo.ttc", 22)
im = Image.new("RGB", (W, H), BG); d = ImageDraw.Draw(im)
d.text((60, 40), "How a read() reaches Python: deferred replies", font=S(48, 1), fill=FG)
d.text((60, 104), "The C core answers nothing itself: it parks the request, so the client stays REPLY-blocked while Python decides.",
       font=S(28), fill=ACC)
cols = [("cat  (any C client)", 260), ("procnto  (path manager)", 700), ("qnxpy C core  (resmgr thread)", 1160), ("your Python loop", 1620)]
for name, x in cols:
    w = d.textlength(name, font=S(28, 1)); d.rounded_rectangle((x - w / 2 - 20, 170, x + w / 2 + 20, 222), 12, outline=DIM, width=2)
    d.text((x - w / 2, 180), name, font=S(28, 1), fill=FG); d.line((x, 222, x, 1000), fill=(50, 58, 72), width=3)
def arrow(x1, x2, y, text, color=FG, note=None):
    d.line((x1, y, x2, y), fill=color, width=4); s = 1 if x2 > x1 else -1
    d.polygon([(x2, y), (x2 - 18 * s, y - 10), (x2 - 18 * s, y + 10)], fill=color)
    tx = min(x1, x2) + 20; d.text((tx, y - 38), text, font=M, fill=color)
    if note: d.text((tx, y + 12), note, font=S(22), fill=DIM)
X = [c[1] for c in cols]
arrow(X[0], X[1], 290, 'open("/dev/sensor")', note="who owns this path?")
arrow(X[1], X[0], 370, "-> nd/pid/chid of the qnxpy process", DIM)
arrow(X[0], X[2], 460, "read() = MsgSend(_IO_READ)", note="cat is now REPLY-blocked (pidin shows it)")
d.rounded_rectangle((X[2] - 210, 500, X[2] + 210, 600), 10, fill=(30, 36, 48))
for i, t in enumerate(["iofunc_read_verify()", "record request, return", "_RESMGR_NOREPLY  (no reply yet)"]):
    d.text((X[2] - 195, 510 + i * 28), t, font=M, fill=WARN if i == 2 else FG)
arrow(X[2], X[3], 660, "for req in ResMgr(...):", note="GIL released while waiting; Python never runs in a C callback")
d.rounded_rectangle((X[3] - 230, 700, X[3] + 200, 770), 10, fill=(30, 36, 48))
d.text((X[3] - 215, 718), 'req.reply("21.50\\n")', font=M, fill=GOOD)
arrow(X[3], X[2], 820, "reply(data) / error(errno)", GOOD)
arrow(X[2], X[0], 900, "MsgReply()  -> read() returns 6 bytes", GOOD, note="or MsgError(EINVAL); unanswered requests get EIO, a timed-out client is released")
d.text((60, 1020), "If Python dies, the kernel removes the path and releases every blocked client.  github.com/benji282007/qnxpy",
       font=S(24), fill=DIM)
im.save(sys.argv[1] if len(sys.argv) > 1 else "docs/img/deferred-reply.png")
