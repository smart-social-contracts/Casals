#!/usr/bin/env python3
"""Fail unless every pytest JUnit report named ran at least one test and skipped none.

    python3 scripts/none_skipped.py report.xml [report.xml ...]

A suite that skips when its tools are missing (moc, the Motoko core package, a PocketIC server) would otherwise pass
in CI without having run."""

import sys
import xml.etree.ElementTree as ET


def counts(path):
    root = ET.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    return (sum(int(s.get("tests", 0)) for s in suites), sum(int(s.get("skipped", 0)) for s in suites),
            [c.get("name") for s in suites for c in s.iter("testcase") if c.find("skipped") is not None])


def main(paths):
    if not paths:
        print("usage: none_skipped.py report.xml [report.xml ...]", file=sys.stderr)
        return 1
    failed = False
    for path in paths:
        tests, skipped, names = counts(path)
        if not tests or skipped:
            print(f"{path}: {tests} tests, {skipped} skipped {names[:5]}: a tool the suite needs is missing",
                  file=sys.stderr)
            failed = True
        else:
            print(f"{path}: {tests} tests, none skipped")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
