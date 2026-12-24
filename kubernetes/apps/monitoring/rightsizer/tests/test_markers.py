import difflib
import pathlib
import re
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import markers  # noqa: E402

MIB = 1048576


def release(name):
    return (ROOT / "tests" / "helmreleases" / f"{name}.yaml.txt").read_text()


def mark(text, name, occurrence=0):
    """Put a marker above the n-th "resources:" line."""
    lines = text.splitlines(keepends=True)
    index = [i for i, line in enumerate(lines) if line.strip() == "resources:"][occurrence]
    indent = lines[index][: len(lines[index]) - len(lines[index].lstrip())]
    lines.insert(index, f"{indent}# rightsize: {name}\n")
    return "".join(lines)


def changed(before, after):
    diff = difflib.ndiff(before.splitlines(keepends=True), after.splitlines(keepends=True))
    return [line[0] + line[1:].strip() for line in diff if line[0] in "+-"]


def one(text, name):
    blocks, problems = markers.find({"a.yaml": text})
    assert not problems, problems
    return blocks[name]


class Releases(unittest.TestCase):
    def rewrite(self, text, name, changes):
        return changed(text, markers.rewrite(text, one(text, name), changes))

    def test_thanos_changes_only_the_marked_block(self):
        text = mark(release("thanos"), "monitoring/thanos-compactor/app", 2)
        block = one(text, "monitoring/thanos-compactor/app")
        self.assertEqual(block.values[("requests", "memory")], 48 * MIB)
        self.assertEqual(block.values[("requests", "cpu")], 0.05)
        self.assertEqual(block.values[("limits", "memory")], 1472 * MIB)
        after = markers.rewrite(text, block, {("requests", "memory"): 176 * MIB, ("requests", "cpu"): 0.15})
        self.assertEqual(changed(text, after), ["-cpu: 50m", "+cpu: 150m", "-memory: 48Mi", "+memory: 176Mi"])
        self.assertEqual(after, text.replace(
            "cpu: 50m\n                memory: 48Mi\n              limits:\n                memory: 1472Mi",
            "cpu: 150m\n                memory: 176Mi\n              limits:\n                memory: 1472Mi"))

    def test_longhorn_raises_request_and_limit_on_the_repair_path(self):
        text = mark(release("longhorn-system"), "storage/longhorn-manager/longhorn-manager")
        self.assertEqual(
            self.rewrite(text, "storage/longhorn-manager/longhorn-manager",
                         {("requests", "memory"): 272 * MIB, ("limits", "memory"): 2608 * MIB}),
            ["-memory: 192Mi", "+memory: 272Mi", "-memory: 512Mi", "+memory: 2608Mi"])

    def test_flux_instance_patch_is_text(self):
        text = release("flux-instance")
        patch = "                        resources:\n                          requests:\n                            memory: 128Mi\n"
        self.assertEqual(text.count(patch), 1)
        text = text.replace(patch, "                        # rightsize: flux-system/kustomize-controller/manager\n" + patch)
        name = "flux-system/kustomize-controller/manager"
        self.assertEqual(self.rewrite(text, name, {("requests", "memory"): 256 * MIB}), ["-memory: 128Mi", "+memory: 256Mi"])
        for change in ({("requests", "cpu"): 0.05}, {("limits", "memory"): 2048 * MIB}):
            with self.assertRaises(markers.MarkerError):
                markers.rewrite(text, one(text, name), change)

    def test_n8n_keeps_comments(self):
        text = mark(release("n8n"), "default/n8n/app")
        self.assertEqual(self.rewrite(text, "default/n8n/app", {("requests", "cpu"): 0.3}), ["-cpu: 150m", "+cpu: 300m"])

    def test_unmarked_releases_have_nothing(self):
        files = {name: release(name) for name in ("thanos", "longhorn-system", "flux-instance", "n8n")}
        self.assertEqual(markers.find(files), ({}, {}))


BLOCK = """\
# rightsize: ns/app/main
resources:
  requests:
    cpu: "50m"   # booked
    memory: 1Gi
  limits:
    memory: 2Gi
"""


class Refusals(unittest.TestCase):
    def refused(self, text, name="ns/app/main"):
        blocks, problems = markers.find({"a.yaml": text})
        self.assertNotIn(name, blocks)
        self.assertEqual(len(problems), 1, problems)

    def test_quotes_comments_and_line_endings_survive(self):
        for text in (BLOCK, BLOCK.replace("\n", "\r\n")):
            after = markers.rewrite(text, one(text, "ns/app/main"), {("requests", "cpu"): 0.2})
            self.assertEqual(after, text.replace('"50m"', '"200m"'))

    def test_one_line_blocks(self):
        for body in ("resources: {requests: {cpu: 50m}}", "resources:\n  requests: {cpu: 50m, memory: 1Gi}",
                     "resources: *shared", "resources: &shared\n  requests:\n    cpu: 50m"):
            self.refused(f"# rightsize: ns/app/main\n{body}\n")

    def test_marker_must_sit_directly_above_resources(self):
        self.refused(BLOCK.replace("resources:", "\nresources:"))
        self.refused(BLOCK.replace("resources:", "other:"))

    def test_malformed_name(self):
        for name in ("ns/app", "ns/app/main extra", ""):
            self.refused(BLOCK.replace("ns/app/main", name), name)

    def test_duplicate_marker_in_one_or_two_files(self):
        self.refused(BLOCK + BLOCK)
        blocks, problems = markers.find({"a.yaml": BLOCK, "b.yaml": BLOCK})
        self.assertEqual(blocks, {})
        self.assertIn("duplicate", problems["ns/app/main"])

    def test_duplicate_key(self):
        self.refused(BLOCK.replace("    memory: 1Gi\n", "    memory: 1Gi\n    memory: 2Gi\n"))

    def test_missing_or_non_numeric_value_is_never_guessed(self):
        for value in ("", " null", " ${MEMORY}", " *memory"):
            text = BLOCK.replace("memory: 1Gi", f"memory:{value}")
            with self.assertRaises(markers.MarkerError):
                markers.rewrite(text, one(text, "ns/app/main"), {("requests", "memory"): 64 * MIB})

    def test_values_of_the_next_block_are_not_borrowed(self):
        text = "a:\n  # rightsize: ns/app/main\n  resources:\n    requests:\n      cpu: 50m\nb:\n  memory: 1Gi\n"
        self.assertEqual(one(text, "ns/app/main").values, {("requests", "cpu"): 0.05})

    def test_only_allowed_numbers_change(self):
        text = BLOCK.replace("ns/app/main", "ns/spegel/main")
        block = one(text, "ns/spegel/main")
        for change in ({("limits", "memory"): 1024 * MIB}, {("limits", "cpu"): 1.0}):
            with self.assertRaises(markers.MarkerError):  # never lower, never a CPU limit
                markers.rewrite(text, block, change)
        with self.assertRaises(markers.MarkerError):  # not on the repair path
            markers.rewrite(BLOCK, one(BLOCK, "ns/app/main"), {("limits", "memory"): 4096 * MIB})


if __name__ == "__main__":
    unittest.main()
