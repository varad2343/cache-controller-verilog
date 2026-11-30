#!/usr/bin/env python3
"""Regression and bug-injection runner for the 2-way write-back cache.

    python run.py              # directed + random traces against the Python model
    python run.py --mutants    # inject each known bug and confirm it is caught

For every trace the Python reference model produces the expected responses,
write-back sequence, counters and final memory image; the Verilog testbench
compares against them cycle by cycle and prints "ALL TESTS PASSED". The runner
then cross-checks the counters and the dumped memory image independently.

Exit code is 0 only when every simulation printed the exact line
"ALL TESTS PASSED" and every cross-check passed (regression), or when every
injected bug made at least one simulation fail through a named check
(mutants). Only the Python standard library is used.
"""
import argparse
import os
import random
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from model import traces  # noqa: E402

BUILD = ROOT / "build"
RTL_DIR = ROOT / "rtl"
RTL_FILES = ["cache_2way.v"]
TB_FILES = ["tb/mem_model.v", "tb/tb_cache.v"]

DEFAULT_TB = {"max_gap": 2, "stall_pct": 30, "max_lat": 6}

# (name, generator, seed, testbench overrides)
CASES = [(n, ("directed", n), 1, {}) for n in traces.DIRECTED]
for _n in traces.RANDOM:
    for _s in (1, 2):
        CASES.append(("%s_s%d" % (_n, _s), ("random", _n), _s, {}))
CASES += [
    ("r_conflict_fast", ("random", "r_conflict"), 3, {"max_gap": 0, "stall_pct": 0, "max_lat": 0}),
    ("r_locality_slow", ("random", "r_locality"), 4, {"max_gap": 5, "stall_pct": 70, "max_lat": 12}),
]

MUTANT_CASES = list(traces.DIRECTED) + ["r_conflict_s1", "r_locality_s1"]

# (name, original text, replacement, description); text must occur once in cache_2way.v
MUTANTS = [
    ("lru_points_to_mru",
     "lru[r_idx] <= ~hway;",
     "lru[r_idx] <= hway;",
     "LRU bit updated to the way just used, so the MRU line is evicted"),
    ("write_hit_not_dirty",
     "dirty[he]      <= 1'b1;",
     "dirty[he]      <= dirty[he];",
     "write hit does not set the dirty bit (lost write-back)"),
    ("writeback_wrong_tag",
     "mreq_addr  <= {tag_arr[ve], r_idx, 4'b0000};",
     "mreq_addr  <= {r_tag, r_idx, 4'b0000};",
     "victim written back to the new line's address"),
    ("wstrb_ignored",
     "merge_word(data_arr[he], r_off, r_wdata, r_wstrb)",
     "merge_word(data_arr[he], r_off, r_wdata, 4'hF)",
     "byte strobes ignored on write hits"),
    # Note: "victim = LRU way even if the other way is invalid" was also tried and
    # is an equivalent mutant here: ways only become invalid through FLUSH, which
    # invalidates both ways and resets LRU, so LRU always points at the invalid way.
    ("fill_inherits_dirty",
     "dirty[{victim, r_idx}]    <= 1'b0;",
     "dirty[{victim, r_idx}]    <= dirty[{victim, r_idx}];",
     "refilled line keeps the evicted line's dirty bit"),
    ("clean_lines_written_back",
     "if (valid[ve] && dirty[ve]) begin",
     "if (valid[ve]) begin",
     "clean victims are also written back"),
    ("flush_skips_way1",
     "if (fl_ptr[INDEX_W+1]) begin",
     "if (fl_ptr[INDEX_W]) begin",
     "FLUSH stops after way 0"),
]

FAIL_RE = re.compile(r"CHECK FAIL \[([^\]]+)\]")
STATS_RE = re.compile(r"hits=(\d+) misses=(\d+) evictions=(\d+) writebacks=(\d+)")


def find_tool(name):
    path = shutil.which(name)
    if path:
        return path
    for d in (os.environ.get("IVERILOG_BIN"), r"D:\iverilog\bin"):
        if d:
            for cand in (Path(d) / (name + ".exe"), Path(d) / name):
                if cand.exists():
                    return str(cand)
    sys.exit("error: '%s' not found (add Icarus Verilog to PATH or set IVERILOG_BIN)" % name)


IVERILOG = find_tool("iverilog")
VVP = find_tool("vvp")


def rel(p):
    return Path(os.path.relpath(p, ROOT)).as_posix()


def compile_tb(rtl_dir, out_file):
    srcs = [str(Path(rtl_dir) / f) for f in RTL_FILES] + [str(ROOT / f) for f in TB_FILES]
    out_file.parent.mkdir(parents=True, exist_ok=True)
    p = subprocess.run([IVERILOG, "-g2001", "-o", str(out_file)] + srcs,
                       cwd=ROOT, capture_output=True, text=True, errors="replace")
    return p.returncode == 0, p.stdout + p.stderr


def prepare_case(name, gen, seed):
    """Generate the trace, run the model, write hex files. Returns info dict."""
    kind, gname = gen
    if kind == "directed":
        trace = traces.DIRECTED[gname]()
    else:
        trace = traces.RANDOM[gname](random.Random(seed))
    files, model, results, problems = traces.build(trace, mem_seed=1000 + seed)
    d = BUILD / "traces" / name
    d.mkdir(parents=True, exist_ok=True)
    for fn, text in files.items():
        (d / fn).write_text(text, newline="\n")
    cov = {
        "hits": model.hits, "misses": model.misses,
        "clean_ev": model.clean_evictions, "dirty_ev": model.dirty_evictions,
    }
    if kind == "random":
        for k, v in cov.items():
            if v == 0:
                problems.append("coverage: random trace produced no %s" % k)
    return {"dir": d, "model": model, "problems": problems, "n": len(results),
            "final": files["final.hex"], "cov": cov}


def run_case(vvp_file, name, info, seed, overrides, timeout=600):
    d = info["dir"]
    cfg = dict(DEFAULT_TB, **overrides)
    args = ["+cnt=%s" % rel(d / "cnt.hex"), "+trace=%s" % rel(d / "trace.hex"),
            "+resp=%s" % rel(d / "resp.hex"), "+wb=%s" % rel(d / "wb.hex"),
            "+init=%s" % rel(d / "init.hex"), "+final=%s" % rel(d / "final.hex"),
            "+dump=%s" % rel(d / "dump.hex"), "+name=%s" % name, "+seed=%d" % seed]
    args += ["+%s=%d" % (k, v) for k, v in cfg.items()]
    dump = d / "dump.hex"
    if dump.exists():
        dump.unlink()
    try:
        p = subprocess.run([VVP, "-n", str(vvp_file)] + args, cwd=ROOT, capture_output=True,
                           text=True, errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, "", ["timeout"], ""
    out = p.stdout + p.stderr
    lines = [l.strip() for l in out.splitlines()]
    tags = []
    for l in lines:
        m = FAIL_RE.search(l)
        if m and m.group(1) not in tags:
            tags.append(m.group(1))
    stats = next((l for l in lines if l.startswith("STATS")), "")
    passed = (p.returncode == 0 and "ALL TESTS PASSED" in lines and not tags
              and not any(l.startswith("TEST FAILED") for l in lines))
    # independent cross-checks on top of the testbench's own verdict
    if passed:
        m = STATS_RE.search(stats)
        c = info["model"].counters()
        exp = (c["hit"], c["miss"], c["evict"], c["writeback"])
        if not m or tuple(int(x) for x in m.groups()) != exp:
            passed = False
            tags.append("xcheck_counters")
        if not dump.exists() or _norm_hex(dump.read_text()) != _norm_hex(info["final"]):
            passed = False
            tags.append("xcheck_final_memory")
    return passed, out, tags, stats


def _norm_hex(text):
    vals = []
    for line in text.splitlines():
        line = line.split("//")[0].strip()      # $writememh adds address comments
        if line and not line.startswith("@"):
            vals.extend(int(t, 16) for t in line.split())
    return vals


def regression():
    t0 = time.time()
    vvp_file = BUILD / "tb_cache.vvp"
    ok, log = compile_tb(RTL_DIR, vvp_file)
    if not ok:
        print("COMPILE FAILED\n" + log)
        return 1
    n_pass = 0
    totals = {"ops": 0, "hits": 0, "misses": 0, "clean_ev": 0, "dirty_ev": 0}
    for name, gen, seed, overrides in CASES:
        info = prepare_case(name, gen, seed)
        if info["problems"]:
            print("FAIL  %-22s reference model self-check:" % name)
            for p in info["problems"][:10]:
                print("      " + p)
            continue
        passed, out, tags, stats = run_case(vvp_file, name, info, seed, overrides)
        if passed:
            n_pass += 1
            print("PASS  %-22s %6d ops" % (name, info["n"]))
        else:
            print("FAIL  %-22s %s" % (name, ", ".join(tags) or "no PASS line"))
            print("\n".join(out.splitlines()[-30:]))
        if stats:
            print("      " + stats)
        totals["ops"] += info["n"]
        for k in ("hits", "misses", "clean_ev", "dirty_ev"):
            totals[k] += info["cov"][k]
    total = len(CASES)
    print("\nmodel totals: %(ops)d ops, %(hits)d hits, %(misses)d misses, "
          "%(clean_ev)d clean evictions, %(dirty_ev)d dirty evictions" % totals)
    print("%d/%d traces passed in %.1f s" % (n_pass, total, time.time() - t0))
    if n_pass == total:
        print("ALL TESTS PASSED")
        return 0
    print("REGRESSION FAILED")
    return 1


def mutants():
    t0 = time.time()
    cases = [c for c in CASES if c[0] in MUTANT_CASES]
    infos = {}
    for name, gen, seed, _ in cases:
        infos[name] = prepare_case(name, gen, seed)
        if infos[name]["problems"]:
            print("reference model self-check failed for %s" % name)
            return 1
    base = BUILD / "mutants" / "baseline" / "tb_cache.vvp"
    ok, log = compile_tb(RTL_DIR, base)
    if not ok:
        print("baseline COMPILE FAILED\n" + log)
        return 1
    for name, gen, seed, ov in cases:
        passed, _, tags, _ = run_case(base, name, infos[name], seed, ov)
        if not passed:
            print("baseline FAILED on %s: %s" % (name, tags))
            return 1
    print("baseline: %d/%d traces pass\n" % (len(cases), len(cases)))

    caught = 0
    for mname, orig, repl, desc in MUTANTS:
        mdir = BUILD / "mutants" / mname
        if mdir.exists():
            shutil.rmtree(mdir)
        shutil.copytree(RTL_DIR, mdir / "rtl")
        target = mdir / "rtl" / "cache_2way.v"
        text = target.read_text()
        if text.count(orig) != 1:
            print("INVALID %-26s pattern found %d times" % (mname, text.count(orig)))
            continue
        target.write_text(text.replace(orig, repl))
        ok, log = compile_tb(mdir / "rtl", mdir / "tb_cache.vvp")
        if not ok:
            print("INVALID %-26s does not compile:\n%s" % (mname, log))
            continue
        failing, all_tags = [], []
        for name, gen, seed, ov in cases:
            passed, _, tags, _ = run_case(mdir / "tb_cache.vvp", name, infos[name], seed, ov,
                                          timeout=300)
            if not passed:
                failing.append(name)
                for t in tags:
                    if t not in all_tags:
                        all_tags.append(t)
        if failing and all_tags:
            caught += 1
            print("CAUGHT  %-26s (%s)" % (mname, desc))
            print("        failing traces: %d/%d (%s)" % (len(failing), len(cases), ", ".join(failing)))
            print("        checks fired: %s" % ", ".join(all_tags))
        else:
            print("MISSED  %-26s (%s)" % (mname, desc))
    print("\n%d/%d injected bugs caught in %.1f s" % (caught, len(MUTANTS), time.time() - t0))
    if caught == len(MUTANTS):
        print("ALL MUTANTS DETECTED")
        return 0
    return 1


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mutants", action="store_true",
                    help="run the bug-injection campaign instead of the regression")
    a = ap.parse_args()
    BUILD.mkdir(exist_ok=True)
    sys.exit(mutants() if a.mutants else regression())


if __name__ == "__main__":
    main()
