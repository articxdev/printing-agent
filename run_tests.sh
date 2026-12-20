#!/bin/sh
# Runs all tests offline (standard library only).  Usage: ./run_tests.sh
cd "$(dirname "$0")"
PRINTKIOSK_DEV=1 PYTHONPATH=".:tests" python3 -m unittest discover -s tests -p "test_*.py" -v "$@"
