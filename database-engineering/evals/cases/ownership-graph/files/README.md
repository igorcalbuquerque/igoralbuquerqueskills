# ownership

Neo4j 5 Community, Python 3, neo4j driver. The graph is `(:Company {id})-[:OWNS {percent}]->(:Company)`, with at most one `OWNS` from one company to another.

- Importers for several countries write at the same time, and their files overlap.
- Cross holdings are normal, so there are cycles. Some groups are dense: funds that own shares in every company of the next layer, over many layers.
- About 5 million companies. Answers are shown in a web page.
- Company ids and depths come from the URL of that page.
