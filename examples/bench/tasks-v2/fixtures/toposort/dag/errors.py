class CycleError(ValueError):
    """Raised with the nodes of one cycle, in path order, starting from its smallest node."""

    def __init__(self, nodes):
        super().__init__("cycle: " + " -> ".join(nodes))
        self.nodes = list(nodes)
