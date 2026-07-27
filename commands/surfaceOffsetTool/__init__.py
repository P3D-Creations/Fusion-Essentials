# surfaceOffsetTool package.
#
# PURE math core modules (no adsk imports; run under plain CPython):
#   coating_data.py    - researched coating/plating constants + citations.
#   iso_fits.py        - ISO 286-1 standard tolerances + fundamental deviations.
#   tolerance_math.py  - band math, mean-targeting, coating compensation,
#                        machining-target computation, warning logic.
#
# Fusion-coupled modules (entry.py, classify.py, ...) are added separately and
# import adsk lazily so this package remains importable offline for tests.
