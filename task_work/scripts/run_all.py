"""End-to-end pipeline: sources, probe, solve, products, verification."""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PYTHON = sys.executable

STEPS = [
    "build_sources.py",
    "probe_sources.py",
    "build_product.py",
    "verify.py",
    "verify_counterfactual.py",
    "prove_minimality.py",
]


def main():
    for step in STEPS:
        print(f"\n=== {step} ===")
        completed = subprocess.run([PYTHON, os.path.join(HERE, step)], check=False)
        if completed.returncode != 0:
            raise SystemExit(f"pipeline failed at {step}")
    print("\nAll pipeline steps succeeded.")


if __name__ == "__main__":
    main()
