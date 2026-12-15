"""Run unittest modules and write JUnit XML, standard library only.

    python3 -m junit test_speedmon test_thermostat          # writes results.xml
    python3 tools/junit.py -o out.xml test_qnxpy

Exit status is 0 only if every test passed, so a CI job can gate on it while
its test-report step collects the XML (GitLab `artifacts:reports:junit`,
Jenkins `junit`, GitHub test-report actions).
"""
import sys
import time
import unittest
import xml.etree.ElementTree as ET


class _Result(unittest.TextTestResult):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.cases = []                       # (test, outcome, detail, seconds)

    def startTest(self, test):
        self._t0 = time.monotonic()
        super().startTest(test)

    def _done(self, test, outcome, detail=""):
        self.cases.append((test, outcome, detail, time.monotonic() - self._t0))

    def addSuccess(self, test):
        super().addSuccess(test); self._done(test, "pass")

    def addFailure(self, test, err):
        super().addFailure(test, err); self._done(test, "failure", self.failures[-1][1])

    def addError(self, test, err):
        super().addError(test, err); self._done(test, "error", self.errors[-1][1])

    def addSkip(self, test, reason):
        super().addSkip(test, reason); self._done(test, "skipped", reason)


def main(argv):
    out = "results.xml"
    if argv[:1] == ["-o"]:
        out, argv = argv[1], argv[2:]
    suite = unittest.defaultTestLoader.loadTestsFromNames(argv)
    runner = unittest.TextTestRunner(verbosity=2, resultclass=_Result)
    t0 = time.monotonic()
    res = runner.run(suite)
    root = ET.Element("testsuite", name="qnxpy", tests=str(res.testsRun),
                      failures=str(len(res.failures)), errors=str(len(res.errors)),
                      skipped=str(len(res.skipped)), time="%.3f" % (time.monotonic() - t0))
    for test, outcome, detail, secs in res.cases:
        cls, _, name = test.id().rpartition(".")
        tc = ET.SubElement(root, "testcase", classname=cls, name=name, time="%.3f" % secs)
        if outcome != "pass":
            ET.SubElement(tc, outcome, message=detail.strip().splitlines()[-1][:200] if detail else "").text = detail
    ET.ElementTree(root).write(out, encoding="utf-8", xml_declaration=True)
    print("wrote", out)
    return 0 if res.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
