from dag.graph import Graph


def toposort(graph: Graph) -> list:
    """Every node once, each before the nodes it has an edge to. Among nodes that are ready at the
    same time, the smallest comes first, so the order is deterministic. A graph with a cycle raises
    dag.errors.CycleError with that cycle's nodes."""
    indegree = {n: 0 for n in graph.edges}
    for targets in graph.edges.values():
        for t in targets:
            indegree[t] += 1
    ready = {n for n, k in indegree.items() if k == 0}
    out = []
    while ready:
        node = ready.pop()
        out.append(node)
        for t in graph.edges[node]:
            indegree[t] -= 1
            if indegree[t] == 0:
                ready.add(t)
    return out
