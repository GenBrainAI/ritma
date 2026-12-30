class Graph:
    def __init__(self):
        self.edges = {}

    def add(self, node):
        self.edges.setdefault(node, set())
        return self

    def edge(self, a, b):
        """a must come before b."""
        self.add(a).add(b)
        self.edges[a].add(b)
        return self
