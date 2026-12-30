"""End to end, offline, through the CLI a user runs: improve, accept, use, improve again.

examples/improve is copied, so the repository's example is never changed. Zero model calls: the
probe is the fixture runtime, and the environment holds no credential.
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def ritma(*args):
    done = subprocess.run([sys.executable, "-m", "ritma", *map(str, args)], cwd=ROOT,
                          env={"PATH": "/usr/bin:/bin"}, capture_output=True, text=True, timeout=120)
    return done.returncode, done.stdout, done.stderr


def test_improve_accept_use_and_converge(tmp_path):
    work = tmp_path / "improve"
    shutil.copytree(ROOT / "examples" / "improve", work)
    manifest, library = work / "harness.yaml", tmp_path / "library.jsonl"
    args = ("--tasks", work / "tasks.json", "--proposals", work / "proposals", "--library", library,
            "--allow-widen", "tools")  # the example proposals add tools on purpose

    code, out, err = ritma("improve", manifest, *args)
    assert code == 0, err
    first = json.loads(out)
    assert first["model_calls"] == 0 and first["score"] == {"input": 1 / 3, "patched": 1.0}
    (tmp_path / "first.json").write_text(out)

    before = manifest.read_bytes()
    code, _, err = ritma("improve-accept", manifest, tmp_path / "first.json", "--library", library)
    assert code == 0, err
    assert manifest.read_bytes() != before  # guard: an accept that reports OK but writes nothing fails here

    # The accepted manifest is an ordinary manifest: it resolves and builds.
    code, out, err = ritma("resolve", manifest)
    assert code == 0, err
    code, out, err = ritma("build", manifest, "--base", "claude-code")
    assert code == 0, err
    config = json.loads(out)
    assert "Grep" in config["tools"] and "alpha" in config["system_prompt"]

    # Converged: on the accepted manifest every proposal gains nothing or loses a task.
    code, out, err = ritma("improve", manifest, *args)
    assert code == 0, err
    second = json.loads(out)
    assert second["patch"] is None and second["score"]["input"] == 1.0 and second["model_calls"] == 0
    assert {p["id"]: p["status"] for p in second["proposals"]} == {
        "broken.yaml": "rejected", "code.yaml": "refused", "tool.yaml": "rejected", "word.yaml": "rejected"}

    # The whole history reads back through the reader, refusals included.
    code, out, _ = ritma("improve-library", library)
    kinds = [json.loads(line)["kind"] for line in out.splitlines()]
    assert code == 0 and kinds.count("run") == 2 and kinds.count("accept") == 1
