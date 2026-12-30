from dag.graph import Graph


def dot(graph: Graph) -> str:
    lines = ["digraph {"] + [f"  {a} -> {b};" for a in sorted(graph.edges) for b in sorted(graph.edges[a])]
    return "\n".join(lines + ["}"])
