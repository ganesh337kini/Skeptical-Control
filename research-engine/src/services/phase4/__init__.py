"""Phase 4 — scientific evaluation of Skeptical Control.

This package implements the reproducible experiment harness: fault scenarios,
RCA ranking corruption, the six compared approaches, batch execution with
cancellation/progress, statistical analysis, and PostgreSQL persistence through
the backend's ``/api/research-db`` routes.

Ground-truth fault information is confined to the evaluation layer. Approach
implementations receive only what a real controller could observe, except the
explicitly-labelled ``oracle`` upper-bound reference.
"""
