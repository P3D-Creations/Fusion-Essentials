"""Run every offline unit test for the surfaceOffsetTool PURE modules.

Usage:  python tests/run_all.py     (from the surfaceOffsetTool directory)
        python run_all.py           (from the tests directory)

No adsk, no pytest, stdlib only. Exit code 0 iff every test passes.
"""

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_PKG = os.path.dirname(_HERE)
# Make both the package dir (for flat module imports) and tests dir importable.
sys.path.insert(0, _PKG)
sys.path.insert(0, _HERE)

import test_iso_fits          # noqa: E402
import test_coating_data      # noqa: E402
import test_tolerance_math    # noqa: E402
import test_measure_verify    # noqa: E402
import test_ui_logic          # noqa: E402


def main():
    modules = [
        ("iso_fits", test_iso_fits),
        ("coating_data", test_coating_data),
        ("tolerance_math", test_tolerance_math),
        ("measure_verify", test_measure_verify),
        ("ui_logic", test_ui_logic),
    ]
    results = []
    print("=" * 64)
    print("surfaceOffsetTool PURE-module test run")
    print("=" * 64)
    for name, mod in modules:
        passed = mod.run()
        results.append((name, passed))
    print("-" * 64)
    all_ok = True
    for name, passed in results:
        status = "PASS" if passed else "FAIL"
        if not passed:
            all_ok = False
        print("  %-18s %s" % (name, status))
    print("-" * 64)
    print("OVERALL: %s" % ("PASS" if all_ok else "FAIL"))
    print("=" * 64)
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
