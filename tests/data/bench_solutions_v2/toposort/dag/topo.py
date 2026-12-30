import heapq

from dag.errors import CycleError
from dag.graph import Graph


def _cycle(graph, nodes):
    remaining = set(nodes)
    start = min(remaining)
    path, seen = [start], {start: 0}
    while True:
        nxt = min(t for t in graph.edges[path[-1]] if t in remaining)
        if nxt in seen:
            cycle = path[seen[nxt]:]
            i = cycle.index(min(cycle))
            return cycle[i:] + cycle[:i]
        seen[nxt] = len(path)
        path.append(nxt)


def toposort(graph: Graph) -> list:
    """Every node once, each before the nodes it has an edge to. Among nodes that are ready at the
    same time, the smallest comes first, so the order is deterministic. A graph with a cycle raises
    dag.errors.CycleError with that cycle's nodes."""
    indegree = {n: 0 for n in graph.edges}
    for targets in graph.edges.values():
        for t in targets:
            indegree[t] += 1
    ready = [n for n, k in indegree.items() if k == 0]
    heapq.heapify(ready)
    out = []
    while ready:
        node = heapq.heappop(ready)
        out.append(node)
        for t in graph.edges[node]:
            indegree[t] -= 1
            if indegree[t] == 0:
                heapq.heappush(ready, t)
    if len(out) < len(indegree):
        raise CycleError(_cycle(graph, [n for n in indegree if n not in out]))
    return out
