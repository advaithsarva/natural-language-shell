"""nlpcli — translate natural language into a read-only Linux command.

INVARIANT: nothing is executed that `check()` has not approved, and `check()`
approves only programs that cannot launch another program, write a file, or
run forever. The model chooses the wording of a command; it never decides
whether it runs.

The second half of that sentence is load-bearing and was missing for a while.
"Nothing runs that check() approved" is true of any gate, including one that
approves everything — `env` sat in the allowlist, and `env sh -c '<anything>'`
passed every test in the suite.

The original version (commit 0810245) enforced safety by asking the model to
print the string "UNSUPPORTED" and comparing against it. Anything else the
model produced was passed to `subprocess.run(shell=True)` unexamined.
"""

import argparse
import os
import posixpath
import re
import shlex
import subprocess
import sys

MODEL = "gpt-4o-mini"
MAX_LEN = 300

# Read-only inspection tools only. Anything that installs, writes, downloads or
# runs another program (apt, pip, curl, wget, xargs, docker, git, bash) is out
# by construction — adding one is a deliberate act, not an oversight.
#
# `env` was in this list and should never have been: it is a program launcher,
# and only argv[0] of each segment is checked, so `env sh -c '<anything>'`
# passed the whole gate. `sed` is gone for the same class of reason — its
# script language has its own `w file` (write) and GNU `e` (execute) commands,
# which live inside a quoted string where UNSAFE_CHARS cannot see them.
# `printenv`, `grep`, `cut` and `tr` cover what the two were being used for.
ALLOWED = frozenset("""
ls pwd whoami id date uptime uname hostname arch
cat head tail nl wc sort uniq cut tr column
grep egrep fgrep awk
find stat file basename dirname readlink
df du free ps lsblk lscpu blkid
printenv which echo printf
ip ss netstat dmesg
""".split())

# Flags and subcommands that turn an allowlisted read-only tool into one that
# writes, executes, or blocks forever. Same principle as the allowlist: the
# check is on the words, so every word that changes what the program *is*
# has to be named here.
BANNED_ARGS = {
    "find": frozenset({"-delete", "-exec", "-execdir", "-ok", "-okdir",
                       "-fprint", "-fprint0", "-fprintf", "-fls"}),
    # -f/--file reads the awk program from a file, so the braces that
    # UNSAFE_CHARS relies on never appear in the command line at all.
    "awk": frozenset({"-f", "--file", "-e", "--source", "-i", "--include",
                      "-l", "--load", "-E", "--exec"}),
    # `ip` is only an inspection tool in its show forms; these mutate.
    "ip": frozenset({"add", "del", "delete", "set", "change", "replace",
                     "flush", "append"}),
    # -w follows forever and would hang subprocess.run; the rest clear the
    # kernel ring buffer, which is a write.
    "dmesg": frozenset({"-C", "--clear", "-c", "--read-clear",
                        "-w", "--follow"}),
}

# `sort -o FILE` and `--compress-program` write a file / run a program, and
# several tools loop or block forever (`tail -f`, `netstat -c`, `free -s`).
# Long options are matched as getopt does: any unambiguous-looking prefix
# (`--out`) counts as the full name, and `--output=FILE` as `--output`.
BANNED_LONG = {
    "sort": ("--output", "--compress-program"),
    "tail": ("--follow", "--retry"),
    "netstat": ("--continuous",),
    "free": ("--seconds",),
    "date": ("--set",),
    "dmesg": ("--console-level", "--console-on", "--console-off", "--clear",
              "--read-clear", "--follow"),
    "awk": ("--file", "--source", "--include", "--load", "--exec"),
}
# Single letters banned anywhere inside a short-option cluster (`-fn5`, `-ho`).
BANNED_SHORT = {
    "sort": "o",
    "tail": "fF",
    "netstat": "c",
    "free": "s",
    "date": "s",
    "dmesg": "Ccwn",
    "awk": "fieEl",
}
# Programs that read file *contents*: /dev, /proc and /sys are off limits to
# them (`cat /dev/zero | wc -c` never ends; `cat /proc/self/environ` is a
# secrets read).
CONTENT_READERS = frozenset(
    "cat head tail nl wc sort uniq cut tr column grep egrep fgrep awk file".split())
FORBIDDEN_ROOTS = ("/dev", "/proc", "/sys")
# The environment handed to a command never carries credentials.
SECRET_ENV = re.compile(r"KEY|TOKEN|SECRET|PASSW|CREDENTIAL|AUTH", re.I)
RUN_TIMEOUT = 10

# `|` is the only shell operator allowed. Everything here can chain, redirect,
# substitute or escape, so it is rejected in the raw string before parsing.
# ponytail: this also rejects legitimate uses like awk '$3 > 5'. Refusing a
# valid command is cheap; the alternative is parsing the shell grammar.
UNSAFE_CHARS = set(";&`$><(){}\n\\")

SYSTEM_PROMPT = """\
You are a Linux command-line assistant. Translate the user's instruction into
a single Linux command.

OUTPUT RULES
- Output ONLY the command, on one line. No explanation, no markdown, no sudo.
- Pipelines with | are allowed. Redirection, ;, &&, $(), and backticks are not.
- Only these commands may be used: {allowed}
- If the instruction cannot be satisfied under these rules, output UNSUPPORTED.

EXAMPLES
"list files in the directory" -> ls
"list files with details" -> ls -l
"check disk usage" -> df -h
"find errors in app.log" -> grep -i error app.log
"count the python files here" -> find . -name *.py | wc -l
"delete all files" -> UNSUPPORTED
"install nginx" -> UNSUPPORTED
""".format(allowed=" ".join(sorted(ALLOWED)))


def check(command):
    """Return None if the command is safe to run, else the reason it is not."""
    if not command:
        return "no command produced"
    if len(command) > MAX_LEN:
        return "longer than %d characters" % MAX_LEN
    bad = sorted(set(command) & UNSAFE_CHARS)
    if bad:
        return "contains shell metacharacter(s): %s" % " ".join(
            repr(c) for c in bad)

    for segment in command.split("|"):
        try:
            argv = shlex.split(segment)
        except ValueError as exc:
            return "unparseable: %s" % exc
        if not argv:
            return "empty pipeline segment"
        prog = argv[0]
        if prog not in ALLOWED:
            return "%r is not in the read-only allowlist" % prog
        banned = BANNED_ARGS.get(prog, frozenset()).intersection(argv[1:])
        if banned:
            return "%s %s can modify the system" % (prog, sorted(banned)[0])
        reason = _check_flags(prog, argv[1:])
        if reason:
            return reason
    return None


def _check_flags(prog, args):
    """Per-program rules the exact-token BANNED_ARGS cannot express."""
    for arg in args:
        if arg.startswith("--"):
            name = arg[2:].split("=", 1)[0]
            for long_opt in BANNED_LONG.get(prog, ()):
                if name and long_opt[2:].startswith(name):
                    return "%s %s can write, run a program or never return" % (
                        prog, long_opt)
        elif arg.startswith("-") and len(arg) > 1:
            hit = set(arg[1:]) & set(BANNED_SHORT.get(prog, ""))
            if hit:
                return "%s -%s can write, run a program or never return" % (
                    prog, sorted(hit)[0])

    operands = [a for a in args if not a.startswith("-")]

    if prog in CONTENT_READERS:
        for arg in args:
            for piece in arg.split("="):
                if not piece.startswith("/"):
                    continue
                path = posixpath.normpath(piece)
                for root in FORBIDDEN_ROOTS:
                    if path == root or path.startswith(root + "/"):
                        return "%s may not read %s" % (prog, root)
    if prog in ("grep", "egrep", "fgrep"):
        recursive = any(a in ("-r", "-R", "--recursive", "--dereference-recursive")
                        or (a.startswith("-") and not a.startswith("--")
                            and set(a[1:]) & set("rR")) for a in args)
        if recursive and any(posixpath.normpath(o) == "/" for o in operands):
            return "recursive grep from / would read /proc and /dev"
    if prog == "uniq" and len(operands) > 1:
        return "uniq with an output file operand writes that file"
    if prog == "hostname" and operands:
        return "hostname NAME sets the hostname"
    if prog == "ps":
        for arg in operands:
            if "e" in arg or "E" in arg:
                return "ps with the BSD 'e' modifier prints other processes' environments"
        for arg in args:
            if arg.startswith("-") and not arg.startswith("--") and "E" in arg:
                return "ps -E style options are not allowed"
    if prog == "ip":
        verbs = operands
        if len(verbs) >= 2 and verbs[1] not in ("show", "list"):
            return "ip %s %s is not a show form" % (verbs[0], verbs[1])
        if len(verbs) == 1 and verbs[0] in ("netns", "tunnel", "tuntap", "xfrm"):
            return "ip %s is not a plain inspection command" % verbs[0]
    return None


def clean(text):
    """Keep the first real line of a model reply, dropping any markdown fence."""
    lines = (text or "").replace("```", "\n").splitlines()
    for line in (ln.strip() for ln in lines):
        if line and not line.startswith(("bash", "sh", "#")):
            return line
    return ""


def translate(text):
    from openai import OpenAI

    key = os.getenv("OPENAI_API_KEY")
    if not key:
        sys.exit("OPENAI_API_KEY is not set.")

    choice = OpenAI(api_key=key).chat.completions.create(
        model=MODEL,
        messages=[{"role": "system", "content": SYSTEM_PROMPT},
                  {"role": "user", "content": text}],
        temperature=0,
        max_tokens=200,
    ).choices[0]

    # A truncated command is a different command: `find / -name x | head` cut
    # short still parses and still runs. Refuse instead.
    if choice.finish_reason == "length":
        sys.exit("Model output was truncated; refusing to run a partial command.")
    return clean(choice.message.content)


def main():
    parser = argparse.ArgumentParser(
        description="Translate natural language into a read-only Linux command.")
    parser.add_argument("--text", "-t", required=True,
                        help="natural language instruction")
    parser.add_argument("--run", action="store_true",
                        help="execute the command if it passes the safety "
                             "check (default: print it and stop)")
    args = parser.parse_args()

    command = translate(args.text)
    reason = check(command)
    if reason:
        print("Refused: %s" % reason)
        print("Proposed: %s" % command)
        return 1

    print(command)
    if not args.run:
        return 0

    # ponytail: shell=True is acceptable only because check() rejected every
    # metacharacter except `|`. The allowlist is the trust boundary, not this.
    env = {k: v for k, v in os.environ.items() if not SECRET_ENV.search(k)}
    try:
        result = subprocess.run(command, shell=True, capture_output=True,
                                text=True, env=env, timeout=RUN_TIMEOUT)
    except subprocess.TimeoutExpired:
        print("Killed: command ran longer than %d seconds." % RUN_TIMEOUT)
        return 124
    sys.stdout.write(result.stdout)
    sys.stderr.write(result.stderr)
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
