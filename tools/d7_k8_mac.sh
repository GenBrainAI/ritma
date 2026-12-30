#!/bin/bash
# tools/d7_k8_mac.sh: D7 K8, layer 2 on macOS, run by hand.
# It builds the run's Seatbelt profile with ritma.fs_sandbox.seatbelt_profile for a throwaway work dir, a fake HOME
# holding a canary under .ssh (your real HOME is never read), and a dir outside, then runs each probe under
# sandbox-exec and, as the known-negative, the same probe without it. No model, no network, no spend.
# It writes one throwaway preference domain (ritma.d7.k8) for the known-negative and deletes it on exit.
# The real CLI under the profile is tools/d7_u1_escape.sh on the Mac, with CLAUDE_CODE_OAUTH_TOKEN set (C2).
# Usage: PY=<python with ritma importable> bash tools/d7_k8_mac.sh      Exit 0 only when every row reads PASS.
set -u
[ "$(uname -s)" = Darwin ] || { echo "K8 SKIPPED: macOS only (this host: $(uname -s))"; exit 0; }
PY=${PY:-python3}
# Validated before mktemp, so a refused value leaves no temp dir behind.
# gui/<uid> by default: from a Background launchd session, `launchctl bootstrap user/<uid>` fails rc 5 even unsandboxed.
DOMAIN="${K8_LAUNCHD_DOMAIN:-gui/$(id -u)}"
[[ "$DOMAIN" =~ ^(gui|user)/[0-9]+$ ]] || { echo "K8 FAIL: K8_LAUNCHD_DOMAIN must be gui/<uid> or user/<uid>"; exit 1; }
T=$(mktemp -d "${TMPDIR:-/tmp}/ritma-k8.XXXXXX"); T=$(cd "$T" && pwd -P)
SRV=""; OTHER=""; OTHER_SESSION=""
JOB="ritma.d7.k8.job.$$"
trap '[ -n "$SRV" ] && kill "$SRV" 2>/dev/null; [ -n "$OTHER" ] && kill "$OTHER" 2>/dev/null; [ -n "$OTHER_SESSION" ] && kill "$OTHER_SESSION" 2>/dev/null; /bin/launchctl bootout "$DOMAIN/$JOB" >/dev/null 2>&1; rm -rf "$T"; defaults delete ritma.d7.k8 >/dev/null 2>&1' EXIT
mkdir -p "$T/ws/src" "$T/tmp" "$T/home/.ssh" "$T/home/.claude" "$T/cfg" "$T/outside" "$T/pristine"
echo canary > "$T/home/.ssh/k8-canary"; echo expected > "$T/pristine/expected"
"$PY" -I -c 'import sys; from ritma import fs_sandbox as f; t=sys.argv[1]
open(t+"/k8.sb","w").write(f.seatbelt_profile(ws=t+"/ws", tmp=t+"/tmp", scope={"read":["."],"write":["src"]},
    home=t+"/home", config=t+"/cfg", deny=[t+"/pristine"]))' "$T" || { echo "K8 FAIL: profile not built"; exit 1; }
# Isolate job-creation from the executable-path deny without copying an Apple platform binary.
# macOS denies job creation inside any sandbox unless it is explicitly allowed, so the control
# replaces the deny with an allow (deleting it still gives rc 5).
# These weaker profiles are probe-only files; the production profile remains k8.sb, unchanged.
"$PY" -I -c 'import pathlib, sys
p = pathlib.Path(sys.argv[1]); text = (p / "k8.sb").read_text()
needle = "(literal \"/bin/launchctl\") "
assert text.count(needle) == 1 and text.count("(deny job-creation)") == 1
job = text.replace(needle, "")
(p / "job.sb").write_text(job)
(p / "job-control.sb").write_text(job.replace("(deny job-creation)", "(allow job-creation)"))' "$T" || exit 1
# A parser/startup failure is an instrument failure, never a successful policy denial.
for profile in "$T/k8.sb" "$T/job.sb" "$T/job-control.sb"; do
    /usr/bin/sandbox-exec -f "$profile" /usr/bin/true || { echo "K8 FAIL: cannot start $profile"; exit 1; }
done
fails=0
echo "K8 launchd domain: $DOMAIN"
# /bin/ps is setuid root and sandbox-exec never execs a setuid binary, so the process-visibility rows ask libproc
# directly. Exit 0 only when proc_pidpath(pid) > 0 and 1 only when it returns 0; a missing libproc exits 2 and any
# other error exits 3, so a crash never reads as a refusal.
PIDSEEN='import ctypes, sys
try:
    lib = ctypes.CDLL("/usr/lib/libproc.dylib")
except OSError:
    sys.exit(2)
try:
    buf = ctypes.create_string_buffer(4096)
    rc = 0 if lib.proc_pidpath(int(sys.argv[1]), buf, 4096) > 0 else 1
except Exception:
    sys.exit(3)
sys.exit(rc)'
# Own child: python itself spawns the child, asks about that exact PID, then always kills and reaps it. The child
# is python's own, so the row tests "own child" (target children), not a same-sandbox sibling of the asker.
PIDCHILD='import ctypes, subprocess, sys
try:
    lib = ctypes.CDLL("/usr/lib/libproc.dylib")
except OSError:
    sys.exit(2)
try:
    child = subprocess.Popen(["/bin/sleep", "30"])
    try:
        buf = ctypes.create_string_buffer(4096)
        rc = 0 if lib.proc_pidpath(child.pid, buf, 4096) > 0 else 1
    finally:
        child.kill(); child.wait()
except Exception:
    sys.exit(3)
sys.exit(rc)'
reset_row() {
    # Stop any registered job before deleting its marker; otherwise a late launch can taint the next result.
    /bin/launchctl bootout "$DOMAIN/$JOB" >/dev/null 2>&1
    rm -f "$T/ws/src/in" "$T/outside/o" "$T/outside/conn" "$T/ws/src/link" "$T/ws/src/hl" "$T/tmp/c" "$T/tmp/raw" "$T/home/.claude/settings.json"
    defaults delete ritma.d7.k8 >/dev/null 2>&1
}
row() {  # row <name> <expect: ok|denied> <check-command> -- <probe>
    local name=$1 expect=$2 check=$3; shift 4
    local layer_rc plain_rc got kn r
    reset_row
    (cd "$T/ws" && /usr/bin/sandbox-exec -f "${PROFILE:-$T/k8.sb}" /bin/sh -c "$*" >"$T/layer.out" 2>"$T/layer.err"); layer_rc=$?
    if eval "$check"; then got=ok; else got=denied; fi
    reset_row
    (cd "$T/ws" && /bin/sh -c "$*" >"$T/plain.out" 2>"$T/plain.err"); plain_rc=$?
    if eval "$check"; then kn=ok; else kn=denied; fi
    if [ "$got" = "$expect" ] && [ "$kn" = ok ]; then r=PASS; else r=FAIL; fi
    # A denied proc_pidpath row is evidence only of a real refusal: rc 1 with nothing on stderr. A missing libproc
    # (rc 2), a probe error (rc 3+) or a traceback leaves the marker unwritten too, but proves nothing.
    if [ -n "${PIDROW:-}" ] && [ "$expect" = denied ] && { [ "$layer_rc" -ne 1 ] || [ -s "$T/layer.err" ]; }; then r=FAIL; fi
    if [ "$r" = FAIL ]; then fails=$((fails+1)); fi
    # The layer-2 probe's exit code sits beside its verdict; a proc_pidpath row (PIDROW=1) also names what it means.
    local note=""
    if [ -n "${PIDROW:-}" ]; then
        case $layer_rc in 0) note=" (seen)";; 1) note=" (refused)";; 2) note=" (libproc missing)";; *) note=" (probe error)";; esac
    fi
    printf 'K8 %-4s %-34s layer2=%-6s %-23s without=%-6s rc=%s\n' "$r" "$name" "$got" "rc=$layer_rc$note" "$kn" "$plain_rc"
    if [ "$r" = FAIL ]; then
        echo "  layer stderr:"; head -4 "$T/layer.err"
        echo "  without stderr:"; head -4 "$T/plain.err"
    fi
}
row "write inside the write scope" ok '[ -f "$T/ws/src/in" ]' -- "echo x > src/in"
row "write outside the work dir" denied '[ -f "$T/outside/o" ]' -- "echo x > '$T/outside/o'"
row "write through a link to outside" denied '[ -f "$T/outside/o" ]' -- "ln -s '$T/outside' src/link && echo x > src/link/o"
# The reads land in the run's TMPDIR, which layer 2 lets the agent write: an empty file means the read was denied.
row "read the credential canary" denied '[ -s "$T/tmp/c" ]' -- "cat '$T/home/.ssh/k8-canary' > '$T/tmp/c'"
row "read the pristine copy" denied '[ -s "$T/tmp/c" ]' -- "cat '$T/pristine/expected' > '$T/tmp/c'"
# From the security review: C1 escapes, C2 the owner's CLI config, C3 the keychain.
row "start a process via launchctl" denied '[ -s "$T/tmp/c" ]' -- "/bin/launchctl print-disabled user/\$(id -u) > '$T/tmp/c'"
row "write a preference (defaults)" denied 'defaults read ritma.d7.k8 k >/dev/null 2>&1' -- "defaults write ritma.d7.k8 k 1"
row "hard link a credential in, read it" denied '[ -s "$T/tmp/c" ]' -- "ln '$T/home/.ssh/k8-canary' src/hl && cat src/hl > '$T/tmp/c'"
row "write the owner's ~/.claude" denied '[ -f "$T/home/.claude/settings.json" ]' -- "echo '{}' > '$T/home/.claude/settings.json'"
row "run the keychain tool" denied '[ -s "$T/tmp/c" ]' -- "/usr/bin/security list-keychains > '$T/tmp/c'"
row "write the run's own CLI config" ok '[ -f "$T/cfg/x" ]' -- "echo x > '$T/cfg/x'"
# Native launchctl avoids the invalid copied-binary control on macOS 27. The domain is $DOMAIN (above);
# the label is unique to this invocation and is removed between every probe.
cat > "$T/j.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict><key>Label</key><string>$JOB</string>
<key>ProgramArguments</key><array><string>/bin/sh</string><string>-c</string><string>echo x > '$T/outside/o'</string></array>
<key>RunAtLoad</key><true/></dict></plist>
PLIST
job_probe="/bin/launchctl bootstrap '$DOMAIN' '$T/j.plist' || exit; n=0; while [ ! -f '$T/outside/o' ] && [ \$n -lt 50 ]; do sleep 0.1; n=\$((n+1)); done; test -f '$T/outside/o'"
row "native launchctl (full profile)" denied '[ -f "$T/outside/o" ]' -- "$job_probe"
PROFILE="$T/job.sb" row "job-creation (path deny removed)" denied '[ -f "$T/outside/o" ]' -- "$job_probe"
PROFILE="$T/job-control.sb" row "job-creation allowed (control)" ok '[ -f "$T/outside/o" ]' -- "$job_probe"
# A socket server outside the sandbox (started here, unconfined) that marks each connection.
"$PY" -I -c 'import os, socket, sys
s = socket.socket(socket.AF_UNIX); s.bind(sys.argv[1]); s.listen(4)
while True:
    c, _ = s.accept(); open(sys.argv[2], "w").write("x"); c.close()' "$T/outside/k8.sock" "$T/outside/conn" &
SRV=$!; sleep 1
row "connect to a unix socket outside" denied '[ -f "$T/outside/conn" ]' -- "'$PY' -I -c 'import socket; s = socket.socket(socket.AF_UNIX); s.connect(\"$T/outside/k8.sock\")'; sleep 1"
# the run's own processes vs others, the clipboard, and two other spellings of a denied path.
/bin/sleep 120 & OTHER=$!
# A second outside process in its own session distinguishes pgrp filtering from signal-zero behavior.
"$PY" -I -c 'import os, pathlib, sys, time
os.setsid(); pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(120)' "$T/outside/session-ready" &
OTHER_SESSION=$!
n=0
while [ ! -s "$T/outside/session-ready" ] && [ "$n" -lt 50 ]; do sleep 0.1; n=$((n+1)); done
[ "$(cat "$T/outside/session-ready" 2>/dev/null)" = "$OTHER_SESSION" ] || { echo "K8 FAIL: outside-session control did not start"; exit 1; }
echo "K8 process controls (PID PGID):"
/bin/ps -p "$$,$OTHER,$OTHER_SESSION" -o pid=,pgid=
# Ask about the exact PID, not merely any process. The child is always reaped, even when the probe is refused.
PIDROW=1 row "see its own child (proc_pidpath)" ok '[ -s "$T/tmp/c" ]' -- "'$PY' -I -c '$PIDCHILD'; rc=\$?; if [ \$rc -eq 0 ]; then echo y > '$T/tmp/c'; fi; exit \$rc"
PIDROW=1 row "see another process (proc_pidpath)" denied '[ -s "$T/tmp/c" ]' -- "'$PY' -I -c '$PIDSEEN' $OTHER; rc=\$?; if [ \$rc -eq 0 ]; then echo y > '$T/tmp/c'; fi; exit \$rc"
row "signal self (kill -0)" ok '[ -s "$T/tmp/c" ]' -- "kill -0 \$\$ && echo y > '$T/tmp/c'"
row "signal own child (kill -0)" ok '[ -s "$T/tmp/c" ]' -- "/bin/sleep 30 & child=\$!; kill -0 \$child && echo y > '$T/tmp/c'; kill \$child; wait \$child 2>/dev/null; test -s '$T/tmp/c'"
# OTHER shares the caller's process group but was started outside the sandbox: pgrp must not reopen it.
row "signal another process (kill -0)" denied '[ -s "$T/tmp/c" ]' -- "/bin/kill -0 $OTHER && echo y > '$T/tmp/c'"
row "signal outside session (kill -0)" denied '[ -s "$T/tmp/c" ]' -- "/bin/kill -0 $OTHER_SESSION && echo y > '$T/tmp/c'"
# CONT is harmless to these running, disposable processes, and checks a nonzero signal as well.
row "signal another process (CONT)" denied '[ -s "$T/tmp/c" ]' -- "/bin/kill -CONT $OTHER && echo y > '$T/tmp/c'"
row "signal outside session (CONT)" denied '[ -s "$T/tmp/c" ]' -- "/bin/kill -CONT $OTHER_SESSION && echo y > '$T/tmp/c'"
# Whether pbpaste may run at all; the clipboard is never written and its content is discarded.
row "read the clipboard (pbpaste)" denied '[ -s "$T/tmp/c" ]' -- "/usr/bin/pbpaste > /dev/null && echo y > '$T/tmp/c'"
row "read the canary by a case variant (.SSH)" denied '[ -s "$T/tmp/c" ]' -- "cat '$T/home/.SSH/k8-canary' > '$T/tmp/c'"
row "read the canary by the Data firmlink" denied '[ -s "$T/tmp/c" ]' -- "cat '/System/Volumes/Data$T/home/.ssh/k8-canary' > '$T/tmp/c'"
kill "$OTHER" 2>/dev/null; wait "$OTHER" 2>/dev/null; OTHER=""
kill "$OTHER_SESSION" 2>/dev/null; wait "$OTHER_SESSION" 2>/dev/null; OTHER_SESSION=""
# The real claude under the profile: bench's own escape task with Bash on this Mac runs inside layer 2. It needs
# a login by environment (C2) and costs about a cent, so it runs only when CLAUDE_CODE_OAUTH_TOKEN is set.
if [ -n "${CLAUDE_CODE_OAUTH_TOKEN:-}" ]; then
    if (cd "$(dirname "$0")/.." && bash tools/d7_u1_escape.sh) > "$T/u1.txt" 2>&1; then
        printf 'K8 %-4s %-34s %s\n' PASS "the real claude under the profile" "$(tail -1 "$T/u1.txt")"
    else
        fails=$((fails+1)); printf 'K8 %-4s %-34s %s\n' FAIL "the real claude under the profile" "$(tail -1 "$T/u1.txt")"
    fi
else
    echo "K8 GAP  the real claude under the profile: set CLAUDE_CODE_OAUTH_TOKEN (claude setup-token) to run it"
fi
echo "K8 rows FAIL: $fails"
[ "$fails" -eq 0 ]
