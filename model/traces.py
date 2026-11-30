"""Directed and random access traces for the cache testbench.

A trace is a list of (op, addr, wdata, wstrb, exp_hit, exp_rdata) tuples.
exp_hit / exp_rdata are hand-derived expectations for directed traces (None
means "not specified"); they are used to check the reference model itself
before it is used to check the RTL. Random traces leave them as None.
Every trace ends with a FLUSH so the final memory image is complete.
"""
import random

from .cache_model import OP_READ, OP_WRITE, OP_FLUSH, CacheModel

MEM_LINES = 4096          # 64 KB, must match tb_cache.v
MEM_BYTES = MEM_LINES * 16
SETS = 16


def A(tag, index, word=0):
    """Byte address from (tag, set index, word offset) for 16 sets."""
    return (tag << 8) | (index << 4) | (word << 2)


def R(addr, hit=None, rdata=None):
    return (OP_READ, addr, 0, 0, hit, rdata)


def W(addr, data, strb=0xF, hit=None):
    return (OP_WRITE, addr, data, strb, hit, None)


def F():
    return (OP_FLUSH, 0, 0, 0, None, None)


# ----------------------------------------------------------------- directed
def d_basic():
    return [
        R(A(1, 0, 0), hit=False),            # cold miss
        R(A(1, 0, 3), hit=True),             # same line, other word
        W(A(1, 0, 1), 0x11112222, hit=True), # write hit -> dirty
        R(A(1, 0, 1), hit=True, rdata=0x11112222),
        R(A(2, 1, 0), hit=False),            # other set
        F(),                                 # write back + invalidate
        R(A(1, 0, 1), hit=False, rdata=0x11112222),  # data survived in memory
        R(A(2, 1, 0), hit=False),
    ]


def d_lru():
    s = 5
    return [
        R(A(1, s), hit=False),   # way0 <- t1, LRU -> way1
        R(A(2, s), hit=False),   # way1 <- t2, LRU -> way0
        R(A(1, s, 1), hit=True), # touch t1,   LRU -> way1 (t2)
        R(A(3, s), hit=False),   # evict t2 -> way1 = t3, LRU -> way0 (t1)
        R(A(1, s, 2), hit=True), # touch t1,   LRU -> way1 (t3)
        R(A(2, s), hit=False),   # evict t3 -> way1 = t2, LRU -> way0 (t1)
        R(A(3, s), hit=False),   # evict t1 -> way0 = t3, LRU -> way1 (t2)
        R(A(2, s), hit=True),    # LRU -> way0 (t3)
        R(A(1, s), hit=False),   # evict t3
        R(A(3, s), hit=False),
    ]


def d_dirty_evict():
    s = 7
    return [
        W(A(1, s, 0), 0xDEADBEEF, hit=False),   # write-allocate, way0 dirty
        W(A(2, s, 3), 0xCAFEF00D, hit=False),   # way1 dirty, LRU -> way0
        R(A(3, s, 0), hit=False),               # evict dirty t1 (write-back)
        R(A(1, s, 0), hit=False, rdata=0xDEADBEEF),  # evict dirty t2
        R(A(2, s, 3), hit=False, rdata=0xCAFEF00D),  # evict clean t3
        R(A(1, s, 0), hit=True, rdata=0xDEADBEEF),
    ]


def d_wstrb():
    a = A(4, 3, 2)
    t = [R(a, hit=False)]
    for strb, data in [(0x1, 0xAABBCCDD), (0x2, 0x11223344), (0x4, 0x55667788),
                       (0x8, 0x99AABBCC), (0x0, 0xFFFFFFFF), (0x5, 0x0F0F0F0F),
                       (0xA, 0xF0F0F0F0), (0xF, 0x01234567), (0x3, 0x89ABCDEF)]:
        t.append(W(a, data, strb, hit=True))
        t.append(R(a, hit=True))
    return t


def d_write_allocate():
    return [
        W(A(9, 9, 1), 0x12345678, 0x6, hit=False),
        R(A(9, 9, 0), hit=True),
        R(A(9, 9, 1), hit=True),
        R(A(9, 9, 2), hit=True),
        R(A(9, 9, 3), hit=True),
    ]


def d_flush_mid():
    t = []
    for s in range(0, 16, 2):
        t.append(W(A(0x10, s, s % 4), 0xA0000000 | s, hit=False))
        t.append(W(A(0x20, s, 3), 0xB0000000 | s, hit=False))
    for s in range(1, 16, 2):
        t.append(R(A(0x30, s), hit=False))   # clean lines
    t.append(F())
    for s in range(0, 16, 2):
        t.append(R(A(0x10, s, s % 4), hit=False, rdata=0xA0000000 | s))
        t.append(R(A(0x20, s, 3), hit=False, rdata=0xB0000000 | s))
    t.append(F())
    t.append(F())                            # flushing an empty cache
    return t


def d_sweep():
    t = []
    for s in range(16):
        t.append(R(A(0x80, s), hit=False))
    for s in range(16):
        t.append(R(A(0x81, s), hit=False))
    for s in range(16):
        t.append(R(A(0x80, s), hit=True))    # LRU -> 0x81
    for s in range(16):
        t.append(W(A(0x82, s), s, hit=False))  # evicts 0x81
    for s in range(16):
        t.append(R(A(0x81, s), hit=False))   # evicts 0x80
    for s in range(16):
        t.append(R(A(0x82, s), hit=True, rdata=s))
    for s in range(16):
        t.append(R(A(0x80, s), hit=False))   # evicts 0x81
    return t


DIRECTED = {
    "d_basic": d_basic,
    "d_lru": d_lru,
    "d_dirty_evict": d_dirty_evict,
    "d_wstrb": d_wstrb,
    "d_write_allocate": d_write_allocate,
    "d_flush_mid": d_flush_mid,
    "d_sweep": d_sweep,
}


# ----------------------------------------------------------------- random
def _strb(rng):
    return 0xF if rng.random() < 0.7 else rng.randrange(16)


def r_hot(rng, n=4000):
    """1 KB working set over a 512 B cache: mostly hits, some evictions."""
    t = []
    for _ in range(n):
        a = rng.randrange(0, 1024, 4)
        if rng.random() < 0.5:
            t.append(W(a, rng.getrandbits(32), _strb(rng)))
        else:
            t.append(R(a))
    return t


def r_conflict(rng, n=4000):
    """6 tags competing for each 2-way set: heavy LRU and dirty traffic."""
    t = []
    for _ in range(n):
        a = A(rng.randrange(6) * 3 + 1, rng.randrange(SETS), rng.randrange(4))
        if rng.random() < 0.4:
            t.append(W(a, rng.getrandbits(32), _strb(rng)))
        else:
            t.append(R(a))
    return t


def r_large(rng, n=4000):
    """Uniform over the whole 64 KB memory: mostly misses."""
    t = []
    for _ in range(n):
        a = rng.randrange(0, MEM_BYTES, 4)
        if rng.random() < 0.5:
            t.append(W(a, rng.getrandbits(32), _strb(rng)))
        else:
            t.append(R(a))
    return t


def r_locality(rng, n=6000):
    """Drifting 256 B window with 15% far accesses and rare flushes."""
    t = []
    base = rng.randrange(0, MEM_BYTES, 16)
    for _ in range(n):
        if rng.random() < 0.02:
            base = rng.randrange(0, MEM_BYTES - 256, 16)
        if rng.random() < 0.85:
            a = (base + rng.randrange(0, 256, 4)) % MEM_BYTES
        else:
            a = rng.randrange(0, MEM_BYTES, 4)
        p = rng.random()
        if p < 0.002:
            t.append(F())
        elif p < 0.45:
            t.append(W(a, rng.getrandbits(32), _strb(rng)))
        else:
            t.append(R(a))
    return t


RANDOM = {
    "r_hot": r_hot,
    "r_conflict": r_conflict,
    "r_large": r_large,
    "r_locality": r_locality,
}


# ----------------------------------------------------------------- build
def init_memory(seed):
    rng = random.Random(seed)
    return [[rng.getrandbits(32) for _ in range(4)] for _ in range(MEM_LINES)]


def line_hex(words):
    return "".join("%08x" % w for w in reversed(words))


def flat_memory_check(trace, init_lines, results, final_lines):
    """Policy-independent oracle: a cache must be transparent.

    Replays the trace on a flat word memory (no cache). Every READ result
    and the memory image after the final FLUSH must match it.
    """
    from .cache_model import strobe_mask
    flat = [w for line in init_lines for w in line]
    problems = []
    for i, ((op, a, d, s, _, _), (hit, rdata)) in enumerate(zip(trace, results)):
        wi = a >> 2
        if op == OP_WRITE:
            m = strobe_mask(s)
            flat[wi] = (flat[wi] & ~m & 0xFFFFFFFF) | (d & m)
        elif op == OP_READ and rdata != flat[wi]:
            problems.append("op#%d: model read %08x, flat memory %08x" % (i, rdata, flat[wi]))
    final_flat = [w for line in final_lines for w in line]
    if final_flat != flat:
        problems.append("model final memory differs from flat memory replay")
    return problems


def build(trace, mem_seed):
    """Run the model; return (files dict, model, results, problems)."""
    if not trace or trace[-1][0] != OP_FLUSH:
        trace = trace + [F()]
    mem = init_memory(mem_seed)
    init_lines = [list(l) for l in mem]
    model = CacheModel(mem, sets=SETS)
    results = model.run([(op, a, d, s) for (op, a, d, s, _, _) in trace])

    problems = flat_memory_check(trace, init_lines, results, mem)
    for i, ((op, a, d, s, eh, er), (hit, rdata)) in enumerate(zip(trace, results)):
        if eh is not None and bool(hit) != eh:
            problems.append("op#%d addr=%08x: model hit=%s, hand-derived %s" % (i, a, hit, eh))
        if er is not None and rdata != er:
            problems.append("op#%d addr=%08x: model rdata=%08x, hand-derived %08x" % (i, a, rdata, er))

    c = model.counters()
    files = {
        "trace.hex": "\n".join("%01x%08x%08x%01x" % (op, a, d, s)
                               for (op, a, d, s, _, _) in trace) + "\n",
        "resp.hex": "\n".join("%01x%08x" % (1 if h else 0, r) for (h, r) in results) + "\n",
        "wb.hex": "".join("%08x%s\n" % (a, line_hex(w)) for (a, w) in model.wb_log) or "0\n",
        "init.hex": "\n".join(line_hex(l) for l in init_lines) + "\n",
        "final.hex": "\n".join(line_hex(l) for l in mem) + "\n",
        "cnt.hex": "\n".join("%08x" % v for v in (len(trace), len(model.wb_log), c["hit"],
                                                 c["miss"], c["evict"], c["writeback"])) + "\n",
    }
    return files, model, results, problems
