import pytest

from dag.errors import CycleError
from dag.graph import Graph
from dag.topo import toposort


def test_order_respects_edges_and_ties_are_smallest_first():
    g = Graph().edge("shirt", "tie").edge("tie", "jacket").edge("pants", "shoes").edge("pants", "belt")
    g.edge("belt", "jacket").add("watch")
    assert toposort(g) == ["pants", "belt", "shirt", "shoes", "tie", "jacket", "watch"]


def test_deterministic_on_many_nodes():
    g = Graph()
    for n in ["k", "c", "x", "a", "m", "b"]:
        g.add(n)
    assert toposort(g) == ["a", "b", "c", "k", "m", "x"]


def test_cycle_raises_with_its_nodes():
    g = Graph().edge("a", "b").edge("b", "c").edge("c", "d").edge("d", "b").edge("x", "a")
    with pytest.raises(CycleError) as info:
        toposort(g)
    assert info.value.nodes == ["b", "c", "d"]


def test_self_loop_is_a_cycle():
    with pytest.raises(CycleError) as info:
        toposort(Graph().edge("q", "q").add("p"))
    assert info.value.nodes == ["q"]
