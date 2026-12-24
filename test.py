#!/usr/bin/env python3
"""OptMem invariants, checked against a synthetic life of 5000 memories.

Uses a fake compressor (join + truncate) so the run is deterministic and free.
"""

import contextlib
import datetime
import io
import os
import random
import re
import shutil
import string
import subprocess
import sys
import tempfile
from importlib.machinery import SourceFileLoader

# memo speaks UTF-8 on every pipe; text=True pipes here must too. Windows
# defaults them to the ANSI code page, so rerun in UTF-8 mode.
if os.name == "nt" and not sys.flags.utf8_mode:
    sys.exit(subprocess.call([sys.executable, "-X", "utf8"] + sys.argv))

HERE = os.path.dirname(os.path.realpath(__file__))
MEMO = os.path.join(HERE, "memo")
cli = SourceFileLoader("memo_cli", MEMO).load_module()
cover = cli.cover


def complete(T):
    """Every block buildable from T memories, smallest first. The oracle for
    the tool's `pending()`: written straight from the definition, so a bug in
    the fast version (which reads level lengths, never scanning) shows up."""
    out, size = [], 2
    while size <= T:
        out += [(i * size, (i + 1) * size) for i in range(T // size)]
        size *= 2
    return out

# The shipped defaults. A fresh process starts from these, so an in-process
# call must too, or one store's config would leak into the next.
DEFAULTS = {k: getattr(cli, k) for k in cli.KNOBS}

# Search must not depend on what this machine has installed: the hybrid path
# runs only where a test asks for it.
MODELS_ENV = os.environ.get("OPTMEM_MODELS")
os.environ["OPTMEM_MODELS"] = os.path.join(tempfile.gettempdir(),
                                           "optmem-test-no-models")

N = 2000
WAKE_LINES = cli.WAKE_LINES   # the shipped budget, not a second copy of it
PART_CHARS = cli.PART_CHARS
# Verified caps of the harnesses in the wild: Claude Code cuts a command's
# output at 30,000 chars (middle), pi at 50 KB / 2000 lines (head), Codex
# budgets 10,000 tokens. A part must fit the strictest of each kind.
CAP_CHARS, CAP_LINES = 30000, 2000
ok, fail = 0, 0


def check(cond, msg):
    global ok, fail
    if cond:
        ok += 1
    else:
        fail += 1
        print("FAIL: " + msg)


# ---- pure block math -------------------------------------------------

for T in list(range(1, 400)) + [1000, 4096, 10000, 65536, 100003]:
    c = cover(T, WAKE_LINES)
    check(len(c) <= WAKE_LINES, "T=%d: %d lines > budget" % (T, len(c)))
    check(c[0][0] == 0 and c[-1][1] == T, "T=%d: does not span [0,T)" % T)
    for a, b in zip(c, c[1:]):
        check(a[1] == b[0], "T=%d: gap or overlap at %s %s" % (T, a, b))
    for lo, hi in c:
        s = hi - lo
        check(s & (s - 1) == 0 and lo % s == 0,
              "T=%d: [%d,%d) is not an aligned power-of-two block" % (T, lo, hi))
    for a, b in zip(c, c[1:]):
        check(b[1] - b[0] <= a[1] - a[0],
              "T=%d: detail does not increase toward the present" % T)

check(cover(300, 320) == [(i, i + 1) for i in range(300)],
      "under budget, memory should be verbatim")

# every block a cover ever needs must be buildable. cover() costs a 60-step
# binary search, so this walks every tree shape up to 300 and then samples:
# the property is structural, not a function of the exact T.
seen = set()
for T in list(range(1, 300)) + [512, 700, 1000, 1023, 1024, 2000, 2999]:
    seen.update(b for b in cover(T, WAKE_LINES) if b[1] - b[0] > 1)
buildable = set(complete(3000))
check(seen <= buildable, "a cover wants a block that complete() never yields")

# work never spikes: naps created by one new memory
worst, prev = 0, 0
for T in range(1, N):
    cur = len(complete(T))
    worst = max(worst, cur - prev)
    prev = cur
check(worst <= 16, "a single memory created %d naps" % worst)

# ---- the real CLI ----------------------------------------------------

d = tempfile.mkdtemp(prefix="optmem-test-")
memo = [sys.executable, MEMO]


class Result:
    def __init__(self, returncode, stdout, stderr):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


def run(*args, store=None, antigravity=False):
    """One `memo` command, in-process. Spawning an interpreter per call cost
    ~40ms x ~2000 naps; the cross-process behaviour that genuinely needs real
    processes (the lock) is tested with real processes below."""
    saved_agy = os.environ.pop("ANTIGRAVITY_AGENT", None)
    if antigravity:
        os.environ["ANTIGRAVITY_AGENT"] = "1"
    os.environ["MEMORY_DIR"] = store or d
    for k, v in DEFAULTS.items():
        setattr(cli, k, v)
    out, err, code = io.StringIO(), io.StringIO(), 0
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            sd = cli.store()
            cli.config(sd)
            cli.COMMANDS[args[0]](sd, list(args[1:]))
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else 0
    finally:
        os.environ.pop("ANTIGRAVITY_AGENT", None)
        if saved_agy is not None:
            os.environ["ANTIGRAVITY_AGENT"] = saved_agy
    return Result(code, out.getvalue(), err.getvalue())


def read_handoff(stdout, kind):
    m = re.search(r"^\s+(\S+optmem-%s-\S+\.txt)$" % kind, stdout, re.M)
    check(bool(m), "antigravity %s did not print a handoff file:\n%s" % (kind, stdout))
    if not m:
        return None
    p = m.group(1)
    if os.name != "nt":
        check((os.stat(p).st_mode & 0o777) == 0o600,
              "handoff file mode is not 0600: %o" % (os.stat(p).st_mode & 0o777))
    text = open(p, encoding="utf-8").read()
    os.unlink(p)
    return text


def nap_id(out):
    """The block id from the command a nap prompt offers."""
    m = re.search(r"memo nap (\d+)-(\d+)", out)
    return "%s-%s" % m.groups() if m else None


def offered(out):
    """The line offering a command. Every command handed to an agent must be
    an order, not a label: `Run: memo ...`, never `next: memo ...`."""
    return [l for l in out.splitlines() if "memo nap " in l or "memo wake " in l]


# the real entry point still has to work: shebang, argv parsing, exit code
help_r = subprocess.run(memo + ["--help"], capture_output=True, text=True)
check(help_r.returncode == 0 and "OptMem:" in help_r.stdout and not help_r.stderr,
      "--help failed: " + help_r.stdout + help_r.stderr)
sub_help = subprocess.run(memo + ["note", "--help"], env=dict(os.environ, MEMORY_DIR=d),
                          capture_output=True, text=True)
check(sub_help.returncode == 0 and "OptMem:" in sub_help.stdout
      and not os.path.exists(os.path.join(d, "LOG.txt")),
      "subcommand --help failed or touched store: " + sub_help.stdout + sub_help.stderr)
smoke = subprocess.run(memo + ["wake"], env=dict(os.environ, MEMORY_DIR=d),
                       capture_output=True, text=True)
check(smoke.returncode == 0 and "No memories yet" in smoke.stdout,
      "the memo CLI does not run: " + smoke.stdout + smoke.stderr)

# a typo in MEMORY_DIR must not silently open a second, empty identity
ghost = subprocess.run(memo + ["wake"], capture_output=True, text=True,
                       env=dict(os.environ, MEMORY_DIR=d + "-typo"))
check(ghost.returncode == 1 and "No memory at" in ghost.stderr,
      "a missing MEMORY_DIR was created instead of reported")
check(not os.path.exists(d + "-typo"), "a missing MEMORY_DIR was created")

# the fresh-user path: no MEMORY_DIR, wake refuses, init creates the memory,
# prints the paste block, and is idempotent
fresh = {k: v for k, v in os.environ.items() if k != "MEMORY_DIR"}
fresh["HOME"] = tempfile.mkdtemp()
noenv = subprocess.run(memo + ["wake"], capture_output=True, text=True, env=fresh)
check(noenv.returncode == 1 and "memo init" in noenv.stderr,
      "with no MEMORY_DIR and no memory, wake must point at init")
init = subprocess.run(memo + ["init"], capture_output=True, text=True, env=fresh)
check(init.returncode == 0 and "## Memory" in init.stdout
      and "You are a" in init.stdout, "init must print the AGENTS.md block")
check("Never include a date or timestamp in memory text" in init.stdout,
      "init must keep date metadata out of memory text")
check(os.path.exists(os.path.join(fresh["HOME"], ".optmem", "memory", "config")),
      "init must create ~/.optmem/memory with its config")
again = subprocess.run(memo + ["init"], capture_output=True, text=True, env=fresh)
check(again.returncode == 0 and "Found" in again.stdout, "init must be idempotent")
woke = subprocess.run(memo + ["wake"], capture_output=True, text=True, env=fresh)
check(woke.returncode == 0 and "You are awake." in woke.stdout,
      "after init, wake must work with zero configuration")

# Every command the tool prints must RUN on the machine it printed it on.
# `curl | sh` puts nothing on PATH, so a bare `memo nap ...` would not: the
# whole loop (note -> merge prompt -> nap) dies on `command not found`.
bare = dict(fresh, PATH="/usr/bin:/bin")
# The orders are POSIX sh. On Windows that is Git Bash (what Claude Code
# runs), not cmd.exe, and the python3 it finds is not in /usr/bin: keep the
# PATH, which holds no memo either.
SH = ["/bin/sh", "-c"]
if os.name == "nt":
    SH = [shutil.which("sh"), "-c"]
    bare = dict(fresh)
subprocess.run(memo + ["note", "the first thing that happened"], env=bare,
               capture_output=True)
asked = subprocess.run(memo + ["note", "the second thing that happened"],
                       env=bare, capture_output=True, text=True)
order = re.findall(r"^Run: (.*\n<your line>\nMEMO)$", asked.stdout, re.M)
check(len(order) == 1, "note did not order a compression: " + asked.stdout)
# Memories quote commands. A line retyped into the order must reach the store
# as written: nothing in it may run, and no word may vanish.
marker = os.path.join(fresh["HOME"], "ran")
line = "both $(touch %s) `touch %s` $HOME \"q\" 'a'" % (marker, marker)
obeyed = subprocess.run(SH + [order[0].replace("<your line>", line) if order else ""],
                        env=bare, capture_output=True, text=True)
check(obeyed.returncode == 0 and "saved" in obeyed.stdout,
      "the order the tool printed does not run with nothing on PATH: %r -> %s"
      % (order, obeyed.stderr.strip()))
check(not os.path.exists(marker), "the printed order ran code from the line")
with open(os.path.join(fresh["HOME"], ".optmem", "memory", "TREE", "2"),
          "rb") as f:
    saved = f.read().decode().rstrip()
check(saved == line, "the printed order changed the line: %r" % saved)

# a size written by hand into `config` must not brick the tool with a
# recovery that is itself broken: name the file and the line
badcfg = os.path.join(fresh["HOME"], ".optmem", "memory", "config")
with open(badcfg, "a") as f:
    f.write("WAKE_LNES = 100\n")
for c in (["wake"], ["config"]):
    r_ = subprocess.run(memo + c, capture_output=True, text=True, env=fresh)
    check(r_.returncode == 1 and "config line" in r_.stderr
          and "WAKE_LNES" in r_.stderr,
          "a typo in config does not say where it is: " + r_.stderr)
open(badcfg, "w").write("")

# the filesystem is the one thing the tool does not control: report it in the
# tool's own voice, never as a Python traceback
r_ = subprocess.run(memo + ["init"], capture_output=True, text=True,
                    env=dict(fresh, MEMORY_DIR=MEMO))   # a file, not a store
check(r_.returncode == 1 and "Traceback" not in r_.stderr
      and ("Not a directory" in r_.stderr    # Windows words ENOTDIR so:
           or "cannot find the path" in r_.stderr),
      "a filesystem error printed a traceback: " + r_.stderr)


r = run("note", "x" * 281)
check(r.returncode == 1 and "Too long" in r.stderr, "over-long note accepted")
r = run("note", " ".join(["word"] * 60))
check(r.returncode == 1 and "299 bytes, 19 over the limit of 280. Cut about 4 words."
      in r.stderr, "over-long note does not say the cut: " + r.stderr)
r = run("note", "two\nlines")
check(r.returncode == 1 and "one line" in r.stderr, "multi-line note accepted")
# a memory is one line the way wake's readers count lines: every boundary
# str.splitlines() knows, not just \n and \r. one of these in a note would be
# stored as one line and printed as two, forging a line in wake's output.
for sep in ("\r", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"):
    r = run("note", "a" + sep + "b")
    check(r.returncode == 1 and "one line" in r.stderr,
          "note accepted a line split by %r" % sep)
r = run("note", "   ")
check(r.returncode == 1, "empty note accepted")
# `-` takes the line from stdin; the cap refuses a runaway pipe, never cuts it
store_ = tempfile.mkdtemp(prefix="optmem-stdin-")
for given_, accept in (("a line from stdin\n", True), ("\ufeffa BOM line\n", True),
                   ("two\nlines\n", False), ("", False),
                   ("x" * 2000, False)):
    r_ = subprocess.run(memo + ["note", "-"], input=given_, capture_output=True,
                        text=True, env=dict(os.environ, MEMORY_DIR=store_))
    check((r_.returncode == 0) == accept and "Traceback" not in r_.stderr,
          "note - with %r: %s" % (given_[:20], r_.stdout + r_.stderr))
r_ = subprocess.run(memo + ["recall", "line"], capture_output=True, text=True,
                    env=dict(os.environ, MEMORY_DIR=store_))
check("#0 " in r_.stdout and " a line from stdin" in r_.stdout
      and " a BOM line" in r_.stdout and "\ufeff" not in r_.stdout,
      "note - stored the wrong text: " + r_.stdout)
shutil.rmtree(store_)
r = run("wake")
check("No memories yet" in r.stdout, "empty wake should say so")
check(r.stdout.rstrip().endswith("You are awake."),
      "an empty wake must still end with `You are awake.`")

with open(os.path.join(d, "seed.txt"), "w") as f:
    day = datetime.date(2020, 1, 1)
    for i in range(N):
        f.write("%s memory number %d, a thing that happened, was weighed "
                "against the rest of the week, turned out to matter more than "
                "anyone guessed at the time, and left a mark on every plan "
                "that followed it\n"
                % ((day + datetime.timedelta(days=i // 5)).isoformat(), i))
r = run("import", os.path.join(d, "seed.txt"))
check("Imported %d" % N in r.stdout, "import failed: " + r.stdout + r.stderr)
check(not os.path.exists(os.path.join(d, "config")),
      "a store wrote its own config file: the defaults are now frozen in it")

r = run("wake")
check(r.returncode == 1 and "Cannot wake" in r.stdout,
      "wake must refuse while work is pending")
check("wake again" in r.stdout,
      "the refusal must order the agent back to wake")
check("None" not in r.stdout, "the refusal printed a Python None")

# nap loop, with a fake compressor
naps = 0
r = run("nap")
check("Distill memories #" in r.stdout, "nap prompt must name its object")
check("Never include a date or timestamp" in r.stdout,
      "nap prompt must keep date metadata out of summaries")
check("1. Rules and preferences" in r.stdout,
      "a bare nap must show the full rules")
check("Write each rule with its scope" in r.stdout,
      "nap prompt must keep a rule's scope, or a summary widens the rule")
while "Nothing left to compress" not in r.stdout:
    line = offered(r.stdout)
    check(bool(line), "no command offered:\n" + r.stdout + r.stderr)
    if not line:
        break
    check(line[0].startswith("Run: "), "a command was offered as a label, not "
          "an order: %r" % line[0])
    bid = nap_id(r.stdout)
    body = [l.strip() for l in r.stdout.splitlines() if l.startswith("  #")]
    r = run("nap", bid, (" ".join(body)[:280]).strip() or "empty")
    check(r.returncode == 0, "nap rejected a valid merge: " + r.stderr)
    if "Nothing left to compress" not in r.stdout:
        check("by the same rules as the last one" in r.stdout
              and "1. Rules and preferences" not in r.stdout,
              "a chained nap must point back to the rules, not repeat them")
    naps += 1
check("You are awake" not in r.stdout,
      "nap must never claim the agent is awake; only wake may")
check(naps == len(complete(N)), "did %d naps, expected %d" % (naps, len(complete(N))))

r = run("wake")
check(r.returncode == 0, "wake still refuses after a full nap chain")

def_parts, k = [], 1
while True:
    r = run("wake", str(k))
    if r.returncode != 0:
        break
    check(len(r.stdout) <= PART_CHARS + 2000,
          "default wake part %d exceeds PART_CHARS: %d" % (k, len(r.stdout)))
    def_parts.append([l for l in r.stdout.splitlines() if l.startswith("#")])
    if "You are awake." in r.stdout:
        break
    k += 1
check(sum(len(p) for p in def_parts) == WAKE_LINES,
      "default wake delivered %d lines, want %d"
      % (sum(len(p) for p in def_parts), WAKE_LINES))

with open(os.path.join(d, "config"), "w") as f:
    f.write("WAKE_LINES = 120\n")
r_agy = run("wake", antigravity=True)
check(r_agy.returncode == 0, "antigravity wake failed: " + r_agy.stderr)
check("Not awake yet." in r_agy.stdout and "You are awake." not in r_agy.stdout,
      "antigravity wake must not claim awake on stdout:\n" + r_agy.stdout)
check(len(r_agy.stdout.encode()) <= cli.AGY_STDOUT_CHARS,
      "antigravity wake stdout too large: %d" % len(r_agy.stdout.encode()))
htext = read_handoff(r_agy.stdout, "wake")
if htext is not None:
    hlines = [l for l in htext.splitlines() if l.startswith("#")]
    check(len(hlines) == 120,
          "antigravity wake file had %d lines, want 120" % len(hlines))
    check(htext.rstrip().endswith("You are awake."),
          "antigravity wake file must end with `You are awake.`")
open(os.path.join(d, "config"), "w").write("")

d_small = tempfile.mkdtemp(prefix="optmem-agy-small-")
run("note", "one short memory", store=d_small)
r_agy_s = run("wake", store=d_small, antigravity=True)
check(r_agy_s.returncode == 0 and "You are awake." in r_agy_s.stdout
      and "read_file" not in r_agy_s.stdout,
      "small antigravity wake should print directly to stdout:\n" + r_agy_s.stdout)
shutil.rmtree(d_small)

r_agy_rec = run("recall", "--regex", "memory number", antigravity=True)
check(r_agy_rec.returncode == 0 and len(r_agy_rec.stdout.encode()) <= cli.AGY_STDOUT_CHARS,
      "antigravity recall stdout too large:\n" + r_agy_rec.stdout[:300])
rtext = read_handoff(r_agy_rec.stdout, "recall")
if rtext is not None:
    check("Narrow the regex" in rtext and "#1999 " in rtext,
          "antigravity recall file missed matches:\n" + rtext[-300:])
    check(len(rtext.encode()) <= 46080 and len(rtext.splitlines()) <= 800,
          "antigravity recall file exceeds read_file cap: %d bytes / %d lines"
          % (len(rtext.encode()), len(rtext.splitlines())))

# dense 280-byte wake with a worst-case 16-memory pending nap must stay inside
# read_file's 46,080-byte / 800-line single-read cap on every part
d_dense = tempfile.mkdtemp(prefix="optmem-agy-dense-")
os.makedirs(os.path.join(d_dense, "TREE"))
cli.log_append(d_dense, [("2026-12-01", ("d%04d " % i + "x" * 280)[:280])
                         for i in range(160)])
for sz in (2, 4, 8):
    for lo in range(0, 160, sz):
        cli.tree_put(d_dense, lo, lo + sz, ("s%d-%d " % (lo, lo + sz - 1) + "y" * 280)[:280])
dense_lines, dk, dT = [], 1, None
while True:
    dargs = ("wake",) if dk == 1 else ("wake", str(dk), str(dT))
    rd = run(*dargs, store=d_dense, antigravity=True)
    check(rd.returncode == 0, "antigravity dense wake %d failed: %s" % (dk, rd.stderr))
    check("Not awake yet." in rd.stdout and "You are awake." not in rd.stdout,
          "antigravity dense stdout must not claim awake:\n" + rd.stdout)
    check(len(rd.stdout.encode()) <= cli.AGY_STDOUT_CHARS,
          "antigravity dense stdout too large: %d" % len(rd.stdout.encode()))
    dtext = read_handoff(rd.stdout, "wake")
    if dtext is None:
        break
    check(len(dtext.encode()) <= 46080 and len(dtext.splitlines()) <= 800,
          "antigravity wake file %d exceeds read_file cap: %d bytes / %d lines"
          % (dk, len(dtext.encode()), len(dtext.splitlines())))
    dense_lines.extend(l for l in dtext.split("You are awake.", 1)[0].splitlines()
                       if l.startswith("#"))
    if "You are awake." in dtext:
        check("Distill memories #0-15 " in dtext,
              "dense wake missed pending 16-memory nap:\n" + dtext[-400:])
        break
    mn = re.search(r"Not awake yet\. Run: .* wake (\d+) (\d+)", dtext)
    check(bool(mn), "antigravity multi-part file missing next-part command:\n" + dtext[-200:])
    if not mn:
        break
    dk, dT = int(mn.group(1)), int(mn.group(2))
check(dk > 1 and len(dense_lines) == 160,
      "antigravity dense wake delivered %d lines across %d parts" % (len(dense_lines), dk))
shutil.rmtree(d_dense)

# the document survives pagination, and every part fits every harness's cap
with open(os.path.join(d, "config"), "w") as f:
    f.write("PART_CHARS = 10000\n")
parts, k = [], 1
while True:
    r = run("wake", str(k))
    if r.returncode != 0:
        break
    body = [l for l in r.stdout.splitlines() if l.startswith("#")]
    check(len(r.stdout) < CAP_CHARS, "part %d is %d chars, over the %d cap"
          % (k, len(r.stdout), CAP_CHARS))
    check(len(r.stdout.splitlines()) < CAP_LINES, "part %d is over %d lines"
          % (k, CAP_LINES))
    parts.append(body)
    k += 1
check(len(parts) > 1, "a %d-line memory should need more than one part" % WAKE_LINES)
lines = [l for p in parts for l in p]
check(len(lines) == WAKE_LINES, "woke with %d lines, want %d" % (len(lines), WAKE_LINES))
check(lines[-1].startswith("#%d " % (N - 1)), "newest memory not last / not raw")
check(lines[0].startswith("#0-"), "oldest line should be a summary block")
check(re.search(r"Run: \S*memo wake 2", run("wake").stdout),
      "part 1 must ORDER the next command, not label it")
check("You are awake." in run("wake", str(len(parts))).stdout,
      "last part must say it is last")
check(run("wake", str(len(parts) + 1)).returncode == 1, "a nonexistent part should fail")
os.remove(os.path.join(d, "config"))

# append-only: nothing was ever rewritten
logsz = os.path.getsize(os.path.join(d, "LOG.txt"))
run("note", "one more thing happened today")
check(os.path.getsize(os.path.join(d, "LOG.txt")) > logsz, "note did not append")
check(logsz % 320 == 0, "LOG.txt is not a whole number of records")
for f in os.listdir(os.path.join(d, "TREE")):
    check(os.path.getsize(os.path.join(d, "TREE", f)) % 288 == 0,
          "TREE/%s is not a whole number of records" % f)

# a nap when nothing is pending writes nothing and says so
r = run("nap", "0-1", "attempted overwrite")
check(r.returncode == 0 and "Nothing left to compress" in r.stdout,
      "nap with nothing pending must say so and write nothing")

# recall reaches memories the summaries lost, and matches the whole line:
# id and date included, not just the text
r = run("recall", "--regex", "memory number 7,")
check(r.returncode == 0 and "#7 " in r.stdout, "recall missed a memory")
check("1 match." in r.stdout, "a single match is not `1 matches`: " + r.stdout)
r = run("recall", "-i", "--regex", "MEMORY NUMBER 7,")
check(r.returncode == 0 and "#7 " in r.stdout,
      "recall -i, as agents type it from grep, must work: " + r.stdout + r.stderr)
r = run("recall", "-i")
check(r.returncode != 0 and "recall --regex <regex>  every match, case ignored" in r.stderr,
      "recall -i with no regex must print the usage: " + r.stderr)
r = run("recall", "^#7 ")
check("memory number 7," in r.stdout, "recall cannot find a memory by id")
r = run("recall", "2020-01-02")
check("#7 " in r.stdout and "5 matches." in r.stdout,
      "recall cannot find memories by date: " + r.stdout)


# zoom: one tree node, opened into its two halves. The tool only reads;
# the agent is the navigator: it descends from a wake line by halving, and
# may leap to any block id it can name.
def halves(bid):
    r = run("zoom", bid)
    check(r.returncode == 0, "zoom %s failed: %s" % (bid, r.stderr))
    out = []
    for line in r.stdout.splitlines():
        m = re.match(r"#(\d+)(?:-(\d+))? ", line)
        check(bool(m), "zoom printed a line with no id: %r" % line)
        a = int(m.group(1))
        out.append((a, int(m.group(2)) + 1 if m.group(2) else a + 1))
    return out


target, lo, hi, calls = 777, 0, 1024, 0
while hi - lo > 1:
    mid = (lo + hi) // 2
    kids = halves("%d-%d" % (lo, hi - 1))
    check(kids == [(lo, mid), (mid, hi)],
          "zoom %d-%d is not its two halves: %r" % (lo, hi - 1, kids))
    lo, hi = kids[target >= mid]
    calls += 1
check(lo == target and calls == 10,
      "halving 1024 memories took %d calls and landed on #%d" % (calls, lo))
check("memory number %d," % target in run("zoom", "776-777").stdout,
      "the last zoom must print the raw memories themselves")

# the unbuilt tail is named, the empty future is omitted
r = run("zoom", "1024-2047")  # T is N+1, so the right half has no summary
check("#1536-2047 not compressed yet" in r.stdout,
      "an unbuilt half must say so: " + r.stdout)
r = run("zoom", "%d-%d" % (N, N + 1))  # the newest memory + one not yet made
check(r.stdout.count("\n") == 1 and "#%d " % N in r.stdout,
      "a half beyond the newest memory must be omitted: " + r.stdout)

# zoom answers with the tree's own records, so the id must BE a node
check(run("zoom", "3-9").returncode == 1, "zoom accepted a non-block")
check(run("zoom", "9-3").returncode == 1, "zoom accepted a backwards range")
check(run("zoom").returncode == 1, "zoom with no id must show usage")
r = run("zoom", "1048576-2097151")
check(r.returncode == 1 and "beyond the memory" in r.stderr
      and "memo wake" in r.stderr, "zoom past the end must name a way back")


def treesize():
    t = os.path.join(d, "TREE")
    return sum(os.path.getsize(os.path.join(t, f)) for f in os.listdir(t))

before, logsize = treesize(), os.path.getsize(os.path.join(d, "LOG.txt"))
r = run("forget", "16-31")
check("16-31" in r.stdout, "forget did not report the block: " + r.stdout + r.stderr)
check(treesize() < before, "forget did not shrink the tree")
check(os.path.getsize(os.path.join(d, "LOG.txt")) == logsize, "forget touched the log")
check(run("wake").returncode == 1, "wake should refuse after a forget")
# a settled block cannot be rewritten. Resubmitting one (two sessions paid
# the same nap) is not an error: say it is settled, write nothing
mid = treesize()
r = run("nap", "0-1", "attempted overwrite")
check(r.returncode == 0 and "already settled" in r.stdout,
      "resubmitting a settled block was not reported as settled: " + r.stderr)
check(treesize() == mid, "resubmitting a settled block wrote something")
# a block that is neither settled nor next (here: a dropped ancestor,
# submitted before its half is rebuilt) is a real mistake
r = run("nap", "0-31", "out of order")
check(r.returncode == 1 and "Wrong block" in r.stderr,
      "an out-of-order block was accepted")
n = 0
while True:
    r = run("nap")
    if "Nothing left to compress" in r.stdout:
        break
    bid = nap_id(r.stdout)
    check(run("nap", bid, "rebuilt after forget").returncode == 0, "rebuild rejected")
    n += 1
check(n > 0, "forget created no work")
check(run("wake").returncode == 0, "wake still refuses after rebuilding")
check(treesize() == before, "tree did not return to its original size")
check(run("forget", "17-32").returncode == 1, "forgetting a non-block should fail")
# a summary that is not built yet is named as such, never left blank
run("forget", "16-31")
z = run("zoom", "0-31").stdout
check("#16-31 not compressed yet" in z, "zoom hid a missing summary: " + z)
while True:
    bid = nap_id(run("nap").stdout)
    if not bid:
        break
    run("nap", bid, "rebuilt after forget")
check(treesize() == before, "tree did not return to its original size")
check(run("forget", "1048576-1048577").returncode == 1, "forgetting a missing block should fail")

# UTF-8: multi-byte characters must not shift record boundaries or dodge limits
run("note", "reunião com João em São Paulo: ação aprovada, coração tranquilo")
run("note", "a plain ascii memory right after the accented one")
r = run("recall", "coração")
check("João" in r.stdout, "recall lost the accented memory: " + r.stdout + r.stderr)
r = run("recall", "plain ascii memory right after")
check("#%d " % (N + 2) in r.stdout, "record after a multi-byte one reads shifted")
r = run("note", "ã" * 150)
check(r.returncode == 1 and "300 bytes" in r.stderr,
      "multi-byte note dodged the byte limit: " + r.stderr)

# note landed -> its blocks are pending; settle before the final wake check
while True:
    r = run("nap")
    if "Nothing left to compress" in r.stdout:
        break
    bid = nap_id(r.stdout)
    run("nap", bid, "settled")
check(run("wake").returncode == 0, "wake refuses at the very end")

# a part is rendered as of T, so a note landing mid-wake cannot shift a
# boundary and silently drop a line
T0 = os.path.getsize(os.path.join(d, "LOG.txt")) // 320
before = run("wake", "1", str(T0))
check(before.returncode == 0, "as-of-T wake failed: " + before.stdout + before.stderr)
run("note", "a note that lands between two wake calls")
check(run("wake", "1", str(T0)).stdout == before.stdout,
      "a note between parts changed an already-rendered part")
check(run("wake", "1", str(T0 + 99)).returncode == 1, "wake accepted a future T")

# ...and the agent pays that note's compressions on the spot, as it is told
# to. The tree then holds MORE blocks than the snapshot needs: a level must
# never count as negative work, or the rest of the wake is refused with an
# impossible number.
while True:
    r = run("nap")
    if "Nothing left to compress" in r.stdout:
        break
    run("nap", nap_id(r.stdout), "settled mid-wake")
r = run("wake", "1", str(T0))
check(r.returncode == 0 and r.stdout == before.stdout,
      "a compression paid mid-wake broke the rest of the wake:\n"
      + r.stdout + r.stderr)
for T in list(range(1, 40)) + [T0 - 1, T0, T0 + 1]:
    check(cli.pending_count(d, T) == len(cli.pending(d, T)),
          "pending_count disagrees with pending at T=%d" % T)

# recall must not hand back more than a harness will carry
r = run("recall", "--regex", "memory number")
check(len(r.stdout) < CAP_CHARS, "recall returned %d chars" % len(r.stdout))
check("Narrow the regex" in r.stdout, "recall did not say it had been capped")

# ---- concurrency and crash recovery ----------------------------------

d2 = tempfile.mkdtemp(prefix="optmem-race-")
env2 = dict(os.environ, MEMORY_DIR=d2)
P = 16  # real processes: this is the cross-process lock under test
procs = [subprocess.Popen(memo + ["note", "parallel note %d" % i], env=env2,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
         for i in range(P)]
for p in procs:
    p.wait()
with open(os.path.join(d2, "LOG.txt"), "rb") as f:
    recs = [f.read(320) for _ in range(P)]
ids = [r.decode().split()[0] for r in recs if r.strip()]
check(len(ids) == P, "%d of %d parallel notes survived" % (len(ids), P))
check(len(set(ids)) == P, "parallel notes collided on an id: %s" % sorted(ids))
check(sorted(ids) == sorted("#%d" % i for i in range(P)),
      "parallel note ids are not 0..%d: %s" % (P - 1, sorted(ids)))

# a crash mid-append leaves a partial record; the next append must drop it,
# or every later record is misaligned forever
with open(os.path.join(d2, "LOG.txt"), "ab") as f:
    f.write(b"#99 2026-01-01 a half-written record killed by a power cut")
r = run("note", "the memory right after a torn write", store=d2)
check(r.returncode == 0, "note failed after a torn write: " + r.stderr)
sz = os.path.getsize(os.path.join(d2, "LOG.txt"))
check(sz % 320 == 0, "LOG.txt left misaligned after a torn write: %d" % sz)
check("Saved as #%d" % P in r.stdout, "torn record was counted as a memory")
r = run("recall", "right after a torn write", store=d2)
check("#%d " % P in r.stdout, "the memory after a torn write reads wrong")

# a memory small enough to fit one part must still end with the terminator
# the agent was told to wait for
while True:
    r = run("nap", store=d2)
    if "Nothing left to compress" in r.stdout:
        break
    bid = nap_id(r.stdout)
    run("nap", bid, "settled", store=d2)
r = run("wake", store=d2)
check(r.stdout.rstrip().endswith("You are awake."),
      "a one-part wake never says `You are awake.`:\n" + r.stdout)

# a blank summary record (a corrupt write) is work nap cannot see: wake must
# name the one exit, `forget`, instead of refusing forever
d3 = tempfile.mkdtemp(prefix="optmem-blank-")
for i in range(4):
    run("note", "corrupt store memory %d" % i, store=d3)
for bid, s in (("0-1", "one"), ("2-3", "two"), ("0-3", "all")):
    run("nap", bid, s, store=d3)
with open(os.path.join(d3, "config"), "w") as f:
    f.write("WAKE_LINES = 2\n")
with open(os.path.join(d3, "TREE", "2"), "r+b") as f:
    f.write(b" " * 287 + b"\n")
r = run("wake", store=d3)
check(r.returncode == 1 and "forget 0-1" in r.stderr
      and "None" not in r.stdout,
      "a blank summary must point at forget:\n" + r.stdout + r.stderr)

# an unreadable level is a filesystem failure and must surface as one --
# reading it as "not compressed yet" offers work that cannot be done.
# (Windows chmod only sets read-only: the file stays readable, so skip.)
if os.name != "nt":
    os.chmod(os.path.join(d3, "TREE", "2"), 0)
    r_ = subprocess.run(memo + ["wake"], capture_output=True, text=True,
                        env=dict(os.environ, MEMORY_DIR=d3))
    check(r_.returncode == 1 and "Permission denied" in r_.stderr
          and "not compressed" not in r_.stdout,
          "an unreadable level was read as pending work: "
          + r_.stdout + r_.stderr)
    os.chmod(os.path.join(d3, "TREE", "2"), 0o644)

# a crash mid-write leaves a partial record at the end of a level too. It was
# never acknowledged and count() does not see it, so the block is not built
# and `forget` has nothing to drop: wake must offer the nap that rebuilds it,
# instead of reading the fragment as the summary
d4 = tempfile.mkdtemp(prefix="optmem-torn-")
for i in range(6):
    run("note", "torn store memory %d" % i, store=d4)
for bid, s in (("0-1", "one"), ("2-3", "two"),
               ("4-5", "a café far from the sea"), ("0-3", "all")):
    run("nap", bid, s, store=d4)
with open(os.path.join(d4, "config"), "w") as f:
    f.write("WAKE_LINES = 2\n")
for cut in (7, 6):  # the fragment decodes; the fragment splits a character
    with open(os.path.join(d4, "TREE", "2"), "r+b") as f:
        f.truncate(2 * 288 + cut)
    r = run("wake", store=d4)
    check("#4-5 a caf" not in r.stdout,
          "a torn summary was read as a memory:\n" + r.stdout)
    check(nap_id(r.stdout) == "4-5",
          "a torn summary must point at the nap that rebuilds it:\n"
          + r.stdout + r.stderr)
run("nap", "4-5", "rebuilt", store=d4)
r = run("wake", store=d4)
check("#4-5 rebuilt" in r.stdout, "a torn summary did not rebuild:\n" + r.stdout)

# an impossible calendar date would poison every later import: the store's
# order check compares against it forever
with open(os.path.join(d3, "bad.txt"), "w") as f:
    f.write("2027-99-99 an impossible date\n")
r = run("import", os.path.join(d3, "bad.txt"), store=d3)
check(r.returncode == 1 and "not a real date" in r.stderr,
      "import accepted an impossible date: " + r.stdout + r.stderr)

# a line separator smuggled past readlines() -- it splits only on \n and \r
# -- would be stored as one memory and printed as two, forging a line in
# wake's output. note is guarded by check(); import must refuse the same.
for sep in ("\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"):
    p = os.path.join(d3, "sep.txt")
    with open(p, "w", encoding="utf-8") as f:
        f.write("%s a memory%sb\n" % (datetime.date.today().isoformat(), sep))
    r = run("import", p, store=d3)
    check(r.returncode == 1 and "one line" in r.stderr,
          "import accepted a memory split by %r" % sep)
shutil.rmtree(d3)

# a credential in a memory is permanent: the log is append-only and every
# wake hands it to every future session. The shapes are built by joining
# pieces, so this file does not itself look like it holds a secret, and
# their bodies are random: the rules pass `a1a1a1...` as a placeholder.
rng = random.Random(280)
B62 = string.ascii_letters + string.digits
HEX = "0123456789abcdef"


def rnd(n, chars=B62):
    return "".join(rng.choice(chars) for _ in range(n))


CREDS = ("sk-" + "ant-api03-" + rnd(93, B62 + "_-") + "AA",
         "sk-" + "proj-" + rnd(74) + "T3Blbk" + "FJ" + rnd(74),
         "sk-" + rnd(32), "gh" + "p_" + rnd(36),
         "github" + "_pat_" + rnd(22) + "_" + rnd(59),
         "AK" + "IA" + rnd(16, string.ascii_uppercase + "234567"),
         "xo" + "xb-" + rnd(11, string.digits) + "-" + rnd(12, string.digits)
         + "-" + rnd(24), "-----BEGIN " + "RSA PRIVATE KEY",
         "AI" + "za" + rnd(35, B62 + "_-"), "sk_" + "live_" + rnd(24),
         "gl" + "pat-" + rnd(20),
         "ey" + "JhbGciOiJIUzI1NiJ9.ey" + "JzdWIiOiIxMjM0NTY3ODkwIn0."
         + rnd(43, B62 + "_-"),
         "AS" + "IA" + rnd(16, string.ascii_uppercase + "234567"),
         "sk_" + "test_" + rnd(24), "hf" + "_" + rnd(34, string.ascii_letters),
         "npm" + "_" + rnd(36),
         "xa" + "pp-1-A" + rnd(10, string.ascii_uppercase + string.digits)
         + "-" + rnd(13, string.digits) + "-" + rnd(64, HEX),
         "ya" + "29." + rnd(60, B62 + "_-"),
         "OPENAI_KEY_" + "sk-" + rnd(32),
         # shapes from betterleaks' rules
         "py" + "pi-AgEIcHlwaS5vcmc" + rnd(60, B62 + "_-"),
         "sb" + "p_" + rnd(40, HEX), "sb_" + "secret_" + rnd(31),
         "do" + "p_v1_" + rnd(64, HEX),
         "SG" + "." + rnd(22, B62 + "_-") + "." + rnd(43, B62 + "_-"),
         "twilio " + "SK" + rnd(32, HEX),
         "ts" + "key-auth-" + rnd(12) + "CNTRL-" + rnd(30),
         "lin" + "_api_" + rnd(40), "ops" + "_eyJ" + rnd(260, B62 + "+/"),
         "https://hooks.slack.com/" + "services/T" + rnd(10) + "/B"
         + rnd(10) + "/" + rnd(24),
         "postgres://app:" + "s3cretPass" + "@db.internal/app",
         "wh" + "sec_" + rnd(32, B62 + "+/"), "sk-" + "or-v1-" + rnd(64, HEX),
         "shp" + "at_" + rnd(32, HEX), "da" + "pi" + rnd(32, HEX),
         "AGE-SECRET-" + "KEY-1" + rnd(58, "QPZRY9X8GF2TVDW0S3JN54KHCE6MUA7L"),
         # ...and from Microsoft's: an Entra app secret, an Azure DevOps
         # PAT, an Azure Storage key
         rnd(3) + "8" + "Q~" + rnd(31, B62 + "_.-"),
         rnd(52) + "JQQJ" + "99" + rnd(1) + "C" + rnd(12) + "AAAAA" + "ZDO"
         + rnd(4),
         rnd(76, B62 + "+/") + "+AS" + "t" + rnd(5) + "A==")
# ...and none of these is one: they must still be recorded
UUID = "-".join(rnd(n, HEX) for n in (8, 4, 4, 4, 12))
FINE = ("key is op://Vault/Item/field",
        "the task-orchestration-pipeline-for-deploys is live",
        "risk-assessment-2026-matrix-v2 approved", "uses sk-learn for this",
        "desk-reservation-2026-team-offsite-v2 booked",
        "set npm_config_cache and use hf_hub_download",
        "AKIA is the prefix of an AWS access key id",
        "read sk-learn-v1-2-upgrade-compatibility-notes first",
        "the app reads postgres://app:$PGPASSWORD@db/app",
        "a DSN is postgres://USER:<password>@host/db",
        "clone ssh://git@github.com:22/org/repo.git",
        "pin https://github.com:443/org/repo@main",
        "1Password service tokens start with ops_ and Twilio keys with SK",
        "tests use postgres://postgres:postgres@db:5432/app",
        "the router is http://admin:admin@router.local by default",
        "logged as https://user:***@host, https://user:REDACTED@host",
        "or https://user:xxx@host and https://user:password@host",
        "tskey-reusable-keys-are-configured-in-admin",
        "sb_secret_keys_are_rotated_monthly",
        "whsec_xxxxxxxxxxxxxxxxxxxxxxxxxxxx is the doc's placeholder",
        # what memory holds every day: hashes, ids, paths, the names of
        # secrets and where they live
        "fixed the flaky test in commit " + rnd(40, HEX) + " on main",
        "merged https://github.com/VanTanev/OptMem/pull/4; squash " +
        rnd(7, HEX),
        "subscription " + UUID + " holds the prod AKS cluster",
        "/subscriptions/" + UUID + "/resourceGroups/rg-prod/providers/"
        "Microsoft.KeyVault/vaults/kv-prod holds the app secrets",
        "the tenant id is " + UUID + " (public, not a secret)",
        "Key Vault secret db-password in kv-prod; never paste its value",
        "the Stripe API key lives in 1Password, Engineering, 'stripe live'",
        "the access token expires after 3600s; refresh with az account "
        "get-access-token",
        "image sha256:" + rnd(64, HEX) + " is the last good build",
        "build 20231005.3 failed at 'npm ci' with ERR_SOCKET_TIMEOUT",
        "gh keeps its token in the keyring, not /home/ivan/.config/gh",
        "run `kubectl get secret app-secrets -o yaml` for keys, not values",
        "the JWT header eyJhbGciOiJIUzI1NiJ9 is only the algorithm",
        "export API_KEY=$STRIPE_KEY in CI; the value is a variable group",
        "auth header format: Authorization: Bearer <token>",
        "SSH host key fingerprint SHA256:" + rnd(43, B62 + "+/"),
        "a base64 test vector: " + rnd(32, B62 + "+/"),
        "webpack names it main." + rnd(20, HEX) + ".js",
        "jwt kid header = " + rnd(32, HEX), "nonce " + rnd(24, HEX),
        "token: " + rnd(40, HEX) + " is a git sha used as a cache key",
        "secret: see vault path kv/data/prod/payments",
        "client_secret is in kv-prod under the name aad-app-secret",
        "the Azure DevOps PAT expires 2026-12-01; renew it in User settings",
        "S3 key uploads/2024/" + UUID + ".png",
        "pip install detect-secrets==1.5.0 works on python 3.12")
dg = tempfile.mkdtemp(prefix="optmem-guard-")
for s in CREDS:
    r = run("note", "the key is " + s, store=dg)
    check(r.returncode == 1 and "credential" in r.stderr,
          "note accepted a credential shaped like %r" % s[:6])
    check(s not in r.stdout + r.stderr, "the refusal echoed the credential")
check(os.path.getsize(os.path.join(dg, "LOG.txt")) == 0,
      "a refused note was written anyway")
for s in FINE:
    r = run("note", s, store=dg)
    check(r.returncode == 0, "note refused an ordinary memory %r: %s"
          % (s, r.stderr))
# nap writes a summary through the same guard
while True:
    bid = nap_id(run("nap", store=dg).stdout)
    if not bid:
        break
    for s in CREDS:
        r = run("nap", bid, "x " + s, store=dg)
        check(r.returncode == 1 and "credential" in r.stderr,
              "nap accepted a credential shaped like %r" % s[:6])
    run("nap", bid, "settled", store=dg)
# import is the third way in, and must refuse the same
day = datetime.date.today().isoformat()
for s in CREDS:
    p = os.path.join(dg, "bad-import.txt")
    with open(p, "w", encoding="utf-8", newline="") as f:
        f.write("%s key %s\n" % (day, s))
    size_ = os.path.getsize(os.path.join(dg, "LOG.txt"))
    r = run("import", p, store=dg)
    check(r.returncode == 1 and "credential" in r.stderr
          and s not in r.stdout + r.stderr,
          "import accepted a credential shaped like %r" % s[:6])
    check(os.path.getsize(os.path.join(dg, "LOG.txt")) == size_,
          "a refused import wrote something")
shutil.rmtree(dg)

# the rules are generated (tools/gen_credentials.py --check compares them
# with their sources); here, that the block is whole and every rule compiles
with open(MEMO, encoding="utf-8") as f:
    memo_src = f.read()
check(memo_src.count("# BEGIN GENERATED") == 1
      and memo_src.count("# END GENERATED") == 1
      and memo_src.index("# BEGIN GENERATED")
      < memo_src.index("# END GENERATED"),
      "memo lost its generated-rules markers")
check(len(cli.CREDENTIAL_RULES) > 200, "the generated rules are missing")
for rule in cli.CREDENTIAL_RULES + cli.CREDENTIAL_EXTRA:
    words, pattern, group, entropy, drop, keep = rule
    try:
        rx = re.compile(pattern, re.ASCII)
        for sub in drop + keep:
            re.compile(sub)
        sound = (words and all(w == w.lower() for w in words)
              and (group in (0, "refine") or isinstance(group, int))
              and re.fullmatch(r"(>=?\d+(\.\d+)?)?", entropy) is not None
              and (not isinstance(group, str) or group in rx.groupindex))
    except re.error:
        sound = False
    check(sound, "a credential rule is malformed: %r" % (pattern[:40],))

# the same blank-record dead end at the other site: a big block's half
d4 = tempfile.mkdtemp(prefix="optmem-half-")
for i in range(32):
    run("note", "half probe memory %d" % i, store=d4)
while True:
    r = run("nap", store=d4)
    if "Distill memories #0-31 " in r.stdout:
        break
    run("nap", nap_id(r.stdout), "settled", store=d4)
with open(os.path.join(d4, "TREE", "16"), "r+b") as f:
    f.write(b" " * 287 + b"\n")
r = run("nap", store=d4)
check(r.returncode == 1 and "forget 0-15" in r.stderr,
      "a blank half summary must point at forget: " + r.stdout + r.stderr)
shutil.rmtree(d4)

# the store is UTF-8 whatever the locale says: without pinning the streams,
# one arrow in a memory made wake crash forever on a latin-1 machine
d5 = tempfile.mkdtemp(prefix="optmem-utf8-")
run("note", "an arrow \u2192 survives any locale", store=d5)
r_ = subprocess.run(memo + ["wake"], capture_output=True,
                    env=dict(os.environ, MEMORY_DIR=d5,
                             PYTHONIOENCODING="latin-1"))
check(r_.returncode == 0 and "\u2192".encode() in r_.stdout,
      "wake must print UTF-8 on a non-UTF-8 locale: "
      + repr(r_.stdout + r_.stderr))

# an import file that is not UTF-8 is refused -- neither a traceback nor,
# worse, silently mis-decoded into mojibake and stored forever
with open(os.path.join(d5, "latin1.txt"), "wb") as f:
    f.write(b"2027-01-01 caf\xe9 in latin-1\n")
r = run("import", os.path.join(d5, "latin1.txt"), store=d5)
check(r.returncode == 1 and "not UTF-8" in r.stderr,
      "a non-UTF-8 import file must be refused: " + r.stdout + r.stderr)

# a summary record holding invalid UTF-8 is the blank-record dead end in
# another coat: it must name forget, not print a traceback
run("note", "utf8 probe second memory", store=d5)
run("nap", "0-1", "both utf8 probes", store=d5)
with open(os.path.join(d5, "TREE", "2"), "r+b") as f:
    f.write(b"\xff\xfe corrupt bytes")
r = run("zoom", "0-3", store=d5)
check(r.returncode == 1 and "forget 0-1" in r.stderr,
      "a corrupt summary must point at forget: " + r.stdout + r.stderr)
shutil.rmtree(d5)

# re-running init on a lived-in store must not touch one byte of it: the
# whole setup is idempotent, so it is safe on every provision. `init` only
# ever makedirs(exist_ok), opens LOG.txt for APPEND, and writes `config`
# when absent -- never truncating, never overwriting a tuned config.
def fingerprint(path):
    out = {}
    for root, _, files in os.walk(path):
        for f in files:
            if f == ".lock":
                continue
            p = os.path.join(root, f)
            out[os.path.relpath(p, path)] = open(p, "rb").read()
    return out


# `memo config` is how a size is changed: it writes the file the tool reads
# back, an empty value restores the default, and a wake obeys immediately --
# nothing is recomputed, because a size only selects what gets printed.
r = run("config", "WAKE_LINES=12")
check("12" in r.stdout and "default %d" % WAKE_LINES in r.stdout, "config did not set:\n" + r.stdout)
check(len(run("wake").stdout.splitlines()) <= 13, "wake ignored the new size")
r = run("config", "WAKE_LINES=")
check("default" not in r.stdout, "an empty value did not restore the default")
check(len(run("wake").stdout.splitlines()) > 13, "the default did not come back")
for bad in ("WAKE_LINES=0", "WAKE_LINES=x", "ENTRY_CHARS=999", "NOPE=1", "WAKE_LINES"):
    check(run("config", bad).returncode == 1, "config accepted %s" % bad)

with open(os.path.join(d, "config"), "a") as f:
    f.write("WAKE_LINES=12\n")           # a size the user tuned by hand
before = fingerprint(d)
check(len(before) > 3 and before["LOG.txt"], "the store under test is empty")
for _ in range(3):
    r = run("init")
    check(r.returncode == 0 and "Found" in r.stdout, "init on a live store failed")
check(fingerprint(d) == before, "init modified an existing memory")
r = run("wake")
check(r.stdout.rstrip().endswith("You are awake."), "wake broke after re-init")

# ---- search: `recall <words>` and `wake --for` -------------------------

# the query parser: words for BM25, identifiers matched verbatim
w_, i_ = cli.search_terms("Fix the cull sync.py OOM in ts/src/rotation, PR #322 and GALLERY_LAYOUT")
check("the" not in w_ and "cull" in w_ and "sync" in w_ and "322" in w_,
      "search_terms words: %r" % w_)
check({"sync.py", "ts/src/rotation", "#322", "gallery_layout", "oom"} <= set(i_),
      "search_terms identifiers: %r" % i_)
for text, regex in (("kill|pid", True), ("^#7 ", True), (r"a\.b", True),
                    ("2020-01-02", True), ("#1234", True), ("spawn uv ENOENT", False),
                    ("what broke (sync.py)?", False), ("sync.py", False),
                    ("https://e621.net/posts?tags=foo+bar", False),
                    ("https://example.org/user/alice/", False)):
    check(cli.looks_like_regex(text) == regex,
          "looks_like_regex(%r) should be %s" % (text, regex))

# URL parsing: drop scheme/routing boilerplate, keep site/slug/query words and normalized identifiers
uw_, ui_ = cli.search_terms("Check https://www.furaffinity.net/user/feliciaevans/ best source")
check(not ({"https", "www", "net", "user"} & set(uw_)),
      "URL boilerplate leaked into words: %r" % uw_)
check({"furaffinity", "feliciaevans", "best", "source"} <= set(uw_),
      "URL words missing site/slug: %r" % uw_)
check({"furaffinity.net/user/feliciaevans", "furaffinity.net"} <= set(ui_),
      "URL normalized identifiers missing: %r" % ui_)
uw2_, ui2_ = cli.search_terms("https://github.com/VanTanev/OptMem/pull/14 and https://e621.net/posts?tags=kestrel+rating:s")
check({"github", "vantanev", "optmem", "e621", "kestrel"} <= set(uw2_) and "pull" not in uw2_,
      "GitHub/query URL words: %r" % uw2_)
check({"github.com/vantanev/optmem/pull/14", "vantanev/optmem", "e621.net"} <= set(ui2_),
      "GitHub/query URL identifiers: %r" % ui2_)
uw3_, ui3_ = cli.search_terms("https://arxiv.org/abs/2611.21596")
check("arxiv" in uw3_ and "2611" not in uw3_ and "2611.21596" in ui3_,
      "opaque/arXiv ID should be ident only: words=%r idents=%r" % (uw3_, ui3_))

ds = tempfile.mkdtemp(prefix="optmem-search-")
with open(os.path.join(ds, "seed.txt"), "w") as f:
    topics = ["The cull sync needs a 3,072 MB node heap or it runs out of memory",
              "pkill -f matches its own shell, so kill by PID instead",
              "Night downloads failed: run_night.sh had no uv on cron PATH (spawn uv ENOENT)",
              "Ivan prefers Opus as the code reviewer for pull requests",
              "Patreon cancel: decline the offers and switch off the free membership",
              "C++ build needs -O2 before the benchmark means anything"]
    rnd_ = random.Random(5)
    vocab = ["apple", "river", "stone", "cloud", "piano", "tiger", "lemon",
             "harbor", "violet", "copper", "meadow", "lantern", "falcon"]
    rows = topics + ["filler %d about %s" % (k, " ".join(rnd_.sample(vocab, 4)))
                     for k in range(60)]
    rows += ["same phrase here, copy %d" % k for k in range(25)]
    for k, text in enumerate(rows):
        f.write("2021-03-%02d %s\n" % (1 + k // 4 % 28, text))
r = run("import", os.path.join(ds, "seed.txt"), store=ds)
check(r.returncode == 0, "search store import failed: " + r.stderr)
while "Nothing left" not in run("nap", store=ds).stdout:
    bid = nap_id(run("nap", store=ds).stdout)
    run("nap", bid, "summary of " + bid, store=ds)
TS = len(rows)

r = run("wake", store=ds)
check(not os.path.exists(os.path.join(ds, ".search")),
      "bare wake must not build a search index")

r = run("recall", "the cron job could not find uv: spawn ENOENT", store=ds)
check(r.returncode == 0 and r.stdout.startswith("#2 "),
      "recall by words should rank #2 first:\n" + r.stdout)
check("best first (keyword search)" in r.stdout, "recall search footer:\n" + r.stdout)
check(os.path.isfile(os.path.join(ds, ".search", "index.sqlite")),
      "search should cache its index in .search/")
r = run("recall", "same phrase here", store=ds)
check(len([l for l in r.stdout.splitlines() if l.startswith("#")]) == cli.RECALL_HITS
      and "25 memories hold the words as written" in r.stdout
      and "recall --regex" in r.stdout,
      "recall must point at --regex when literal matches overflow:\n" + r.stdout[-400:])
r = run("recall", "--regex", "kill by PID", store=ds)
check(r.stdout.startswith("#1 ") and "1 match." in r.stdout, "recall --regex:\n" + r.stdout)
r = run("recall", "kill|nothing-like-this", store=ds)
check(r.stdout.startswith("#1 ") and "1 match." in r.stdout, "auto regex:\n" + r.stdout)
r = run("recall", "-O2 [benchmark", store=ds)
check(r.returncode == 0 and r.stdout.startswith("#5 "),
      "an invalid regex of plain words must search:\n" + r.stdout + r.stderr)
r = run("recall", "--regex", "-O2 [benchmark", store=ds)
check(r.returncode == 1 and "bad regex" in r.stderr, "--regex must not guess")
r = run("recall", "cull", "heap", store=ds)
check(r.stdout.startswith("#0 "), "recall words may come unquoted:\n" + r.stdout)
r = run("recall", "--search", "zzzqqq", store=ds)
check(r.stdout.strip() == "No match.", "no match:\n" + r.stdout)

# wake --for: a shorter cover, then hits the cover does not already show
run("config", "FOR_LINES=14", "FOR_HITS=5", store=ds)
task = "Night downloads broke: cron could not spawn uv (ENOENT)"
r = run("wake", "--for", task, store=ds)
out = r.stdout.splitlines()
check(r.returncode == 0 and out[-1] == "You are awake.", "wake --for:\n" + r.stdout)
head = [l for l in out if l.startswith("Memories that match your task")]
check(len(head) == 1 and "(keyword search)" in head[0], "wake --for header:\n" + r.stdout)
cut = out.index(head[0])
cover_ids = {int(l.split()[0][1:]) for l in out[:cut] if re.match(r"#\d+ ", l)}
hit_ids = [int(l.split()[0][1:]) for l in out[cut + 1:-1]]
check(0 < len(hit_ids) <= 5 and 2 in hit_ids, "wake --for missed #2: %r" % hit_ids)
check(not cover_ids & set(hit_ids), "a hit repeats a cover line: %r" % (cover_ids & set(hit_ids)))
check(hit_ids == sorted(hit_ids), "hits must read oldest first: %r" % hit_ids)
check(cut <= 14 - 5, "cover overran FOR_LINES - FOR_HITS: %d lines" % cut)
check(len(out) <= 14 + 2, "wake --for printed %d lines for FOR_LINES=14" % len(out))
check(run("wake", "--for=" + task, store=ds).stdout == r.stdout, "--for= form differs")
for bad in (["--for", "  "], ["--for", task, "x"], ["--for", task, "1", str(TS + 1)]):
    check(run("wake", *bad, store=ds).returncode == 1, "wake accepted %r" % bad)
run("config", "FOR_HITS=14", store=ds)
r = run("wake", "--for", task, store=ds)
check(r.returncode == 1 and "FOR_HITS" in r.stderr, "FOR_HITS >= FOR_LINES must be refused")
run("config", "FOR_HITS=5", store=ds)

# a paged wake --for: every part's footer re-runs the same search, as of T
run("config", "PART_CHARS=200", store=ds)
task2 = "it's $HOME's `uv` problem: spawn ENOENT\nsecond line"
whole, k_, parts_ = [], 1, 0
while True:
    r = run("wake", "--for", task2, str(k_), str(TS), store=ds)
    check(r.returncode == 0, "paged wake --for part %d failed: %s" % (k_, r.stderr))
    lines_ = r.stdout.splitlines()
    parts_ += 1
    if lines_[-1] == "You are awake.":
        whole += lines_[1:-1] if lines_[0].startswith("Your memory, part") else lines_[:-1]
        break
    again = lines_[-1]
    check(again.startswith("Not awake yet. Run: "), "part footer: " + again)
    import shlex
    argv = shlex.split(again[len("Not awake yet. Run: "):])
    check(argv[1:3] == ["wake", "--for"] and argv[3] == " ".join(task2.split())
          and argv[4:] == [str(k_ + 1), str(TS)],
          "the footer must re-run the same task: %r" % argv)
    whole += lines_[1:-1]
    k_ += 1
    if k_ > 50:
        break
run("config", "PART_CHARS=", store=ds)
one = run("wake", "--for", task2, store=ds).stdout.splitlines()
check(parts_ > 1 and whole == one[:-1], "paged wake --for differs from one part:\n%s\n---\n%s" % ("\n".join(whole), "\n".join(one)))

# Antigravity reads a long wake --for from a file, like a long wake
run("config", "FOR_LINES=", "FOR_HITS=", store=ds)
saved_agy_cap = cli.AGY_STDOUT_CHARS
cli.AGY_STDOUT_CHARS = 500  # this store's lines are short
try:
    r = run("wake", "--for", task, store=ds, antigravity=True)
finally:
    cli.AGY_STDOUT_CHARS = saved_agy_cap
text_ = read_handoff(r.stdout, "wake")
if text_ is not None:
    check("Memories that match your task" in text_ and "You are awake." in text_,
          "antigravity wake --for file:\n" + text_[-300:])

# the real CLI: `--for -` reads the task from stdin
r_ = subprocess.run(memo + ["wake", "--for", "-"], input=task, capture_output=True,
                    text=True, env=dict(os.environ, MEMORY_DIR=ds))
check(r_.returncode == 0 and "\n#2 " in r_.stdout, "wake --for - failed: " + r_.stdout + r_.stderr)

# the index follows the log: a new memory is found at once
run("note", "a zebra crossed the server room", store=ds)
check(run("recall", "zebra", store=ds).stdout.startswith("#%d " % TS),
      "a new memory was not indexed")
# ... and a log that is not the one indexed is indexed again
ds2 = tempfile.mkdtemp(prefix="optmem-search2-")
with open(os.path.join(ds2, "seed.txt"), "w") as f:
    for k in range(TS + 1):
        f.write("2022-01-01 other life %d, nothing about zebras\n" % k)
run("import", os.path.join(ds2, "seed.txt"), store=ds2)
shutil.copy(os.path.join(ds2, "LOG.txt"), os.path.join(ds, "LOG.txt"))
r = run("recall", "--search", "zebra crossed server", store=ds)
check("other life" in r.stdout and "zebra crossed" not in r.stdout,
      "a swapped log kept a stale index:\n" + r.stdout)
shutil.rmtree(ds2)
# a corrupt cache is rebuilt, not fatal
with open(os.path.join(ds, ".search", "index.sqlite"), "wb") as f:
    f.write(b"not a database" * 100)
r = run("recall", "other life 7", store=ds)
check(r.returncode == 0 and "#7 " in r.stdout, "a corrupt index must be rebuilt: " + r.stdout + r.stderr)
# an unwritable store still searches, from an index held in memory
if os.name != "nt" and hasattr(os, "geteuid") and os.geteuid() != 0:
    shutil.rmtree(os.path.join(ds, ".search"))
    os.chmod(ds, 0o555)
    try:
        r = run("recall", "other life 9", store=ds)
        check(r.returncode == 0 and "#9 " in r.stdout,
              "a read-only store must still search: " + r.stdout + r.stderr)
    finally:
        os.chmod(ds, 0o755)
# a cache that cannot be written, though it opens, is replaced by memory
if os.name != "nt" and hasattr(os, "geteuid") and os.geteuid() != 0:
    run("recall", "other life 5", store=ds)
    db_ = os.path.join(ds, ".search", "index.sqlite")
    run("note", "a memory the read-only index lacks", store=ds)
    os.chmod(db_, 0o444)
    os.chmod(os.path.dirname(db_), 0o555)
    try:
        r = run("recall", "read-only index lacks", store=ds)
        check(r.returncode == 0 and "read-only index lacks" in r.stdout.splitlines()[0],
              "a read-only index must not hide new memories: " + r.stdout + r.stderr)
    finally:
        os.chmod(os.path.dirname(db_), 0o755)
        os.chmod(db_, 0o644)
# a Python without FTS5 ranks in plain Python
saved_fts = cli._fts5
cli._fts5 = lambda: False
try:
    r = run("recall", "other life 11", store=ds)
    check(r.returncode == 0 and "#11 " in r.stdout.splitlines()[0]
          and "keyword search" in r.stdout,
          "search without FTS5 failed: " + r.stdout + r.stderr)
finally:
    cli._fts5 = saved_fts

# parallel sessions build the index together without stepping on each other
shutil.rmtree(os.path.join(ds, ".search"))
procs = [subprocess.Popen(memo + ["recall", "other life 3"], stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True,
                          env=dict(os.environ, MEMORY_DIR=ds)) for _ in range(4)]
outs = [p_.communicate() for p_ in procs]
check(all(p_.returncode == 0 for p_ in procs) and len({o for o, _ in outs}) == 1,
      "parallel recalls disagreed: %r" % [e for _, e in outs])

# a model that fails falls back to keywords; it never fails the command
class BrokenModels:
    tag, np = "broken", None

    def embed(self, texts):
        raise RuntimeError("onnx exploded")
saved_load = cli.load_models
cli.load_models = lambda: BrokenModels()
try:
    r = run("recall", "other life 13", store=ds)
    check(r.returncode == 0 and "#13 " in r.stdout and "keyword search" in r.stdout,
          "a broken model must fall back to keywords: " + r.stdout + r.stderr)
finally:
    cli.load_models = saved_load

# the dense half, with a stand-in encoder: needs numpy, so it runs where
# numpy does (the venv that also holds onnxruntime, in practice)
try:
    import numpy as np_
except ImportError:
    np_ = None
if np_ is not None:
    class FakeModels:
        tag, np = "fake", np_
        calls = []

        def embed(self, texts):
            out = np_.zeros((len(texts), cli.DIMS), np_.float32)
            for k, t in enumerate(texts):
                for w in cli.WORD.findall(t.lower()):
                    out[k, sum(map(ord, w)) % cli.DIMS] += 1
            n = np_.linalg.norm(out, axis=1, keepdims=True)
            n[n == 0] = 1
            return np_.rint(out / n * 127).astype(np_.int8)

        def rerank(self, query, docs):
            self.calls.append(len(docs))
            return [float("life" in d_) for d_ in docs]
    fake = FakeModels()
    cli.load_models = lambda: fake
    try:
        r = run("recall", "other life 17", store=ds)
        check("hybrid search" in r.stdout and "#17 " in r.stdout,
              "hybrid search failed: " + r.stdout + r.stderr)
        check(fake.calls and max(fake.calls) <= cli.RERANK_TOP, "rerank was not bounded")
        import sqlite3
        n_vec = sqlite3.connect(os.path.join(ds, ".search", "index.sqlite")).execute(
            "SELECT count(*) FROM vec").fetchone()[0]
        check(n_vec == cli.log_len(ds), "backlog not embedded: %d" % n_vec)
        r = run("wake", "--for", "other life 21", store=ds)
        check("(hybrid search)" in r.stdout and "\n#21 " in r.stdout,
              "hybrid wake --for: " + r.stdout[-500:])
    finally:
        cli.load_models = saved_load

# the real models, when a test run is pointed at them
if MODELS_ENV:
    os.environ["OPTMEM_MODELS"] = MODELS_ENV
    try:
        if cli.load_models() is None:
            check(False, "OPTMEM_MODELS is set but the models do not load")
        else:
            with open(os.path.join(ds, "LOG.txt"), "wb"):
                pass
            for text in topics:
                run("note", text, store=ds)
            r = run("recall", "a background task cannot locate the python package manager",
                     store=ds)
            check("hybrid search" in r.stdout and r.stdout.startswith("#2 "),
                  "real hybrid search: " + r.stdout)
    finally:
        os.environ["OPTMEM_MODELS"] = os.path.join(tempfile.gettempdir(),
                                                   "optmem-test-no-models")
# URLs in a query match normalized host/path without being drowned by unrelated https:// memories
du = tempfile.mkdtemp(prefix="optmem-url-")
with open(os.path.join(du, "seed.txt"), "w") as f:
    url_rows = [
        "Artist alpha is archived at patreon.com/c/Alpha_Art via discord channel only",
        "TuftBox paid feed lives at https://subscribestar.adult/tufty for two paid months",
        "Download rule: never add furaffinity scraps, use camoufox for cloudflare",
    ] + ["Show-me dashboard %d live at https://agents.tailnet.ts.net/page-%d/" % (k, k)
         for k in range(15)]
    for k, text in enumerate(url_rows):
        f.write("2021-04-%02d %s\n" % (1 + k % 28, text))
run("import", os.path.join(du, "seed.txt"), store=du)
r = run("recall", "https://www.patreon.com/c/Alpha_Art", store=du)
check(r.returncode == 0 and r.stdout.startswith("#0 "),
      "normalized URL lookup should rank #0 first:\n" + r.stdout)
r = run("recall", "https://www.furaffinity.net/user/newartist/ best download", store=du)
check(r.returncode == 0 and r.stdout.startswith("#2 "),
      "URL query must not be drowned by unrelated https:// memories:\n" + r.stdout)
r = run("recall", "https://e621.net/posts?tags=tufty+hd", store=du)
check(r.returncode == 0 and "#1 " in r.stdout and "keyword search" in r.stdout,
      "URL with + in query params must use search mode:\n" + r.stdout + r.stderr)
shutil.rmtree(du)
shutil.rmtree(ds)


shutil.rmtree(d2)
shutil.rmtree(d)
print("\n%d passed, %d failed" % (ok, fail))
sys.exit(1 if fail else 0)
