"""Cycle-free reference model of the 2-way set-associative write-back cache.

Written from the specification in README.md / rtl header, not from the RTL:

* 16-byte lines (4 x 32-bit words), SETS sets, 2 ways, byte-addressed,
  word accesses (address bits [1:0] ignored).
* Write-back, write-allocate.
* Victim on a miss: first invalid way (way 0 before way 1), otherwise the
  LRU way. A dirty victim is written back before the fill.
* LRU: one bit per set; every completed READ/WRITE makes the *other* way
  the next victim.
* FLUSH: visit way 0 sets 0..SETS-1, then way 1 sets 0..SETS-1; write back
  every dirty line, invalidate every line, reset all LRU bits to way 0.
* Counters: hit/miss per READ/WRITE, evict = valid line replaced,
  writeback = dirty line written to memory (evictions and FLUSH).
"""

OP_READ, OP_WRITE, OP_FLUSH = 0, 1, 2
WORDS_PER_LINE = 4
LINE_BYTES = 16


def strobe_mask(wstrb):
    m = 0
    for b in range(4):
        if (wstrb >> b) & 1:
            m |= 0xFF << (8 * b)
    return m


class Line:
    __slots__ = ("valid", "dirty", "tag", "data")

    def __init__(self):
        self.valid = False
        self.dirty = False
        self.tag = 0
        self.data = [0] * WORDS_PER_LINE


class CacheModel:
    def __init__(self, memory, sets=16):
        """memory: list of 128-bit line values (list of 4 words each), mutated in place."""
        assert sets & (sets - 1) == 0, "sets must be a power of two"
        self.sets = sets
        self.index_bits = sets.bit_length() - 1
        self.mem = memory                      # list[list[int]] lines -> 4 words
        self.ways = [[Line() for _ in range(sets)] for _ in range(2)]
        self.lru = [0] * sets
        self.hits = self.misses = self.evictions = self.writebacks = 0
        self.clean_evictions = self.dirty_evictions = 0
        self.wb_log = []                       # [(line byte address, [w0..w3])]

    # ------------------------------------------------------------ helpers
    def split(self, addr):
        index = (addr >> 4) & (self.sets - 1)
        tag = addr >> (4 + self.index_bits)
        offset = (addr >> 2) & 3
        return tag, index, offset

    def line_addr(self, tag, index):
        return (tag << (4 + self.index_bits)) | (index << 4)

    def _write_back(self, line, index):
        addr = self.line_addr(line.tag, index)
        self.mem[addr // LINE_BYTES] = list(line.data)
        self.wb_log.append((addr, list(line.data)))
        self.writebacks += 1

    # ------------------------------------------------------------ operations
    def access(self, op, addr, wdata=0, wstrb=0xF):
        """READ or WRITE. Returns (hit, rdata); rdata is 0 for writes."""
        assert op in (OP_READ, OP_WRITE)
        tag, index, offset = self.split(addr)
        way = None
        for w in (0, 1):
            ln = self.ways[w][index]
            if ln.valid and ln.tag == tag:
                way = w
        hit = way is not None
        if hit:
            self.hits += 1
        else:
            self.misses += 1
            l0, l1 = self.ways[0][index], self.ways[1][index]
            if not l0.valid:
                way = 0
            elif not l1.valid:
                way = 1
            else:
                way = self.lru[index]
            victim = self.ways[way][index]
            if victim.valid:
                self.evictions += 1
                if victim.dirty:
                    self.dirty_evictions += 1
                    self._write_back(victim, index)
                else:
                    self.clean_evictions += 1
            victim.valid = True
            victim.dirty = False
            victim.tag = tag
            victim.data = list(self.mem[self.line_addr(tag, index) // LINE_BYTES])
        ln = self.ways[way][index]
        self.lru[index] = 1 - way
        if op == OP_WRITE:
            m = strobe_mask(wstrb)
            ln.data[offset] = (ln.data[offset] & ~m & 0xFFFFFFFF) | (wdata & m)
            ln.dirty = True
            return hit, 0
        return hit, ln.data[offset]

    def flush(self):
        for w in (0, 1):
            for s in range(self.sets):
                ln = self.ways[w][s]
                if ln.valid and ln.dirty:
                    self._write_back(ln, s)
                ln.valid = False
                ln.dirty = False
        self.lru = [0] * self.sets

    def run(self, trace):
        """trace: iterable of (op, addr, wdata, wstrb). Returns per-op (hit, rdata)."""
        out = []
        for op, addr, wdata, wstrb in trace:
            if op == OP_FLUSH:
                self.flush()
                out.append((0, 0))
            else:
                out.append(self.access(op, addr, wdata, wstrb))
        return out

    def counters(self):
        return {"hit": self.hits, "miss": self.misses,
                "evict": self.evictions, "writeback": self.writebacks}
