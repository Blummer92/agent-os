"""Evidence-checked architecture package for the unified Agent OS coding lifecycle.

The committed manifest (``evidence-manifest.json`` next to the generated
LikeC4 files) is the single source of truth. Everything here is read-only
against the repository: the checker never imports, executes or mutates the
code it describes and it needs no dependency outside the standard library.
"""
