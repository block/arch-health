# 013. Measure dependencies between service identities

Proposed, 2026-12-09

A service directory or traffic feed can describe both ends of a relationship even if neither service has been scanned. To accept that evidence, a snapshot can hold service facts keyed by opaque service and topic IDs. A plugin can write its own partition, or a CSV import can replace the external partition. Typed native graph edges participate when their endpoint IDs match. Producers of multiple feeds must agree on service identities and topic namespaces.

RPC dependencies point from caller to callee. An asynchronous dependency points from the subscriber to the publisher. Store publisher-to-topic and topic-to-subscriber facts to preserve the path, and project each distinct pair for fan-in, fan-out and cycle membership. A topic with several publishers can therefore yield several possible dependencies per subscriber. A shared pair counts once in the combined graph.

Missing coverage and an observed zero have different meanings. Feeds can explicitly mark coverage for each transport. An observed-only projection requires observed evidence on both legs of a topic path. A strongly connected component expresses mutual reachability, which can span separate requests or events.
