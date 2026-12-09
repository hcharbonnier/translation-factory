"""Bible: versioned human editing and synonym assistance (webui W3).

Invariant 2/6: every edit creates a **new version** (append-only,
`auteur="human"`) and triggers invalidation of dependent segments;
invariant 9: full provenance is kept (history + diffs).
"""
