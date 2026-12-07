"""Shared, versioned audit capabilities.

This package is copied byte-for-byte into every build directory (``BUILD_DIR/engine``)
and imported from there by ``infer``/``annotate``.  It must never contain a rule ID:
rule-specific behaviour lives in the per-rule spec produced by ``build``.
"""
ENGINE_VERSION = "1.0.0"
