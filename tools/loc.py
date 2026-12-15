"""Count code lines (no blanks, comments or docstrings) in C and Python files."""
import sys

def c_lines(text):
    n, in_block = 0, False
    for line in text.splitlines():
        s = line.strip()
        if in_block:
            in_block = "*/" not in s
            continue
        if not s or s.startswith("//"):
            continue
        if s.startswith("/*"):
            in_block = "*/" not in s
            continue
        n += 1
    return n

def py_lines(text):
    n, in_doc = 0, False
    for line in text.splitlines():
        s = line.strip()
        if s.startswith('"""'):
            in_doc = not (in_doc or (s.count('"""') == 2))
            continue
        if in_doc or not s or s.startswith("#"):
            continue
        n += 1
    return n

for path in sys.argv[1:]:
    text = open(path).read()
    n = py_lines(text) if path.endswith(".py") else c_lines(text)
    print(f"{n:5} lines of code  {path}")
