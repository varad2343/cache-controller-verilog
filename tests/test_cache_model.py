"""Unit tests for the Python reference model (run with `pytest -q`).

The model is checked against hand-derived expectations and against a
policy-independent oracle (a cache must be transparent: reads and the final
memory must equal a flat memory replay), before it is trusted to check RTL.
"""
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from model import traces  # noqa: E402
from model.cache_model import (OP_FLUSH, OP_READ, OP_WRITE, CacheModel,  # noqa: E402
                               strobe_mask)

A = traces.A


def fresh(seed=0):
    mem = traces.init_memory(seed)
    return CacheModel(mem, sets=16), mem


@pytest.mark.parametrize("name", sorted(traces.DIRECTED))
def test_directed_traces_match_hand_derived_expectations(name):
    _, _, _, problems = traces.build(traces.DIRECTED[name](), mem_seed=7)
    assert problems == []


@pytest.mark.parametrize("name", sorted(traces.RANDOM))
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_random_traces_are_transparent(name, seed):
    trace = traces.RANDOM[name](random.Random(seed), n=1500)
    _, _, _, problems = traces.build(trace, mem_seed=seed)
    assert problems == []


def test_strobe_mask():
    assert strobe_mask(0x0) == 0
    assert strobe_mask(0x1) == 0x000000FF
    assert strobe_mask(0xA) == 0xFF00FF00
    assert strobe_mask(0xF) == 0xFFFFFFFF


def test_address_split():
    m, _ = fresh()
    assert m.split(A(0x12, 7, 3)) == (0x12, 7, 3)
    assert m.line_addr(0x12, 7) == 0x1270


def test_invalid_way_used_before_lru_and_lru_victim():
    m, _ = fresh()
    m.access(OP_READ, A(1, 2))
    m.access(OP_READ, A(2, 2))
    assert m.ways[0][2].tag == 1 and m.ways[1][2].tag == 2
    assert m.lru[2] == 0                      # tag 1 least recently used
    m.access(OP_READ, A(1, 2))
    assert m.lru[2] == 1
    hit, _ = m.access(OP_READ, A(3, 2))       # evicts tag 2
    assert not hit and m.ways[1][2].tag == 3 and m.evictions == 1


def test_dirty_victim_is_written_back_once():
    m, mem = fresh()
    m.access(OP_WRITE, A(1, 4, 1), 0xAAAA5555)
    m.access(OP_READ, A(2, 4))
    m.access(OP_READ, A(3, 4))                # evicts dirty tag 1
    assert m.writebacks == 1 and m.dirty_evictions == 1
    assert m.wb_log[0][0] == A(1, 4)
    assert mem[A(1, 4) // 16][1] == 0xAAAA5555
    m.access(OP_READ, A(4, 4))                # evicts clean tag 2
    assert m.writebacks == 1 and m.clean_evictions == 1


def test_write_allocate_merges_strobes_into_fetched_line():
    m, mem = fresh(3)
    before = mem[A(5, 5) // 16][2]
    hit, _ = m.access(OP_WRITE, A(5, 5, 2), 0x11223344, 0x5)
    assert not hit
    _, got = m.access(OP_READ, A(5, 5, 2))
    assert got == (before & 0xFF00FF00) | 0x00220044


def test_flush_writes_back_only_dirty_lines_in_way_then_set_order():
    m, _ = fresh()
    m.access(OP_WRITE, A(1, 3), 1)            # way 0, set 3, dirty
    m.access(OP_WRITE, A(2, 3), 2)            # way 1, set 3, dirty
    m.access(OP_WRITE, A(1, 1), 3)            # way 0, set 1, dirty
    m.access(OP_READ, A(5, 9))                # clean
    m.run([(OP_FLUSH, 0, 0, 0)])
    assert [a for a, _ in m.wb_log] == [A(1, 1), A(1, 3), A(2, 3)]
    assert not any(l.valid for w in m.ways for l in w)
    assert m.lru == [0] * 16
