"""Check independence of heuristic slices, without exposing library bytes."""
import argparse
import hashlib
import json
from pathlib import Path
import unittest

def audit(samples):
    groups = {}
    aligned = []
    for name, data, start, stop in samples:
        if not 0 <= start < stop < len(data):
            raise ValueError("invalid prefix bounds")
        aligned.append((name, memoryview(data)[stop:], hashlib.sha256(data[start:stop]).hexdigest()))
        digest = hashlib.sha256(data[start:stop]).hexdigest()
        suffix = hashlib.sha256(data[stop:stop+4096]).hexdigest()
        groups.setdefault(digest, []).append({
            "sample_index": len(aligned)-1, "name": name, "prefix_length": stop-start,
            "following_4k_sha256": suffix, "next_tag": hex(data[stop]),
            "slice_length": len(data)})
    # 全部样本两两比较；不把候选切片末尾当成真实对象边界。
    # 2026-12-01: 基线快速 CI 46317878782 已通过，8 切片仅 2 前缀。
    # 实际检查数包含首个差异字节；末字节差异仍属于完整检查。
    # 本轮仅修正统计，真实模块边界、0xC1 语义及 REL 仍待验证。
    comparisons = []
    for i, (left, a, left_hash) in enumerate(aligned):
        for right, b, right_hash in aligned[i+1:]:
            limit = min(len(a), len(b))
            common = next((j for j in range(limit) if a[j] != b[j]), limit)
            different = common < limit
            comparisons.append({"left": left, "right": right,
                                "same_prefix": left_hash == right_hash,
                                "compared_bytes": common + int(different),
                                "common_following_bytes": common,
                                "comparison_limit": None,
                                "fully_compared": common + int(different) == len(a) == len(b),
                                "first_difference_verified": different,
                                "termination": "byte_difference" if different else
                                    ("both_slice_ends" if len(a) == len(b) else "shorter_slice_end")})
    return {"aligned_following_comparisons": comparisons,
            "sample_count":sum(map(len,groups.values())),
            "unique_prefix_count":len(groups),"groups":groups,
            "module_boundaries_verified":False,
            "executable_conversion":False}

class TestAudit(unittest.TestCase):
    def test_duplicate(self):
        r=audit([("a",b"xxABCz",2,5),("b",b"ABCz",0,3)])
        self.assertEqual(r["unique_prefix_count"],1)
        self.assertFalse(r["module_boundaries_verified"])
    def test_aligned_following_and_first_difference(self):
        r=audit([("a",b"xxABCsame1",2,5),("b",b"ABCsame2",0,3)])
        self.assertEqual(r["unique_prefix_count"],1)
        self.assertEqual(r["aligned_following_comparisons"][0]["common_following_bytes"],4)
        self.assertEqual(r["aligned_following_comparisons"][0]["compared_bytes"],5)
        self.assertFalse(r["module_boundaries_verified"])
    def test_short_suffix_not_overclaimed(self):
        r=audit([("a",b"ABCx",0,3),("b",b"ABCxyz",0,3)])
        self.assertEqual(r["aligned_following_comparisons"][0]["common_following_bytes"],1)
        self.assertEqual(r["aligned_following_comparisons"][0]["compared_bytes"],1)
    def test_repeated_names_are_independent_samples(self):
        r=audit([("same",b"ABCx",0,3),("same",b"ABCy",0,3)])
        c=r["aligned_following_comparisons"][0]
        self.assertEqual(c["common_following_bytes"],0)
        self.assertTrue(c["first_difference_verified"])
        self.assertEqual(r["sample_count"],2)
    def test_equal_prefix_of_suffix_is_not_full_equality(self):
        r=audit([("a",b"ABCx",0,3),("b",b"ABCxy",0,3)])
        c=r["aligned_following_comparisons"][0]
        self.assertEqual(c["common_following_bytes"],1)
        self.assertFalse(c["fully_compared"])
        self.assertFalse(c["first_difference_verified"])
    def test_distinct(self):
        self.assertEqual(audit([("a",b"ABCz",0,3),("b",b"ABDz",0,3)])["unique_prefix_count"],2)
    def test_all_pairs_and_long_common_region(self):
        shared = b"x" * 15036
        r = audit([("a", b"ABC"+shared+b"1", 0, 3),
                   ("b", b"ABC"+shared+b"2", 0, 3),
                   ("c", b"ABD"+shared+b"3", 0, 3)])
        pairs = r["aligned_following_comparisons"]
        self.assertEqual(len(pairs), 3)
        self.assertEqual(sum(c["same_prefix"] for c in pairs), 1)
        self.assertTrue(all(c["common_following_bytes"] == 15036 for c in pairs))
        self.assertTrue(all(c["termination"] == "byte_difference" for c in pairs))
        self.assertFalse(r["module_boundaries_verified"])
    def test_slice_end_distinction(self):
        r = audit([("a", b"ABCx", 0, 3), ("b", b"ABCx", 0, 3),
                   ("c", b"ABCxy", 0, 3)])
        self.assertEqual([c["termination"] for c in r["aligned_following_comparisons"]],
                         ["both_slice_ends", "shorter_slice_end", "shorter_slice_end"])
    def test_actual_comparison_count(self):
        # 提前差异、末字节差异、完全相同及不等长样本。
        for a, b, count, full in [
            (b"xyz", b"ayz", 1, False),
            (b"xyz", b"xya", 3, True),
            (b"xyz", b"xyz", 3, True),
            (b"x", b"xyz", 1, False),
            (b"xyz", b"a", 1, False),
        ]:
            with self.subTest(a=a, b=b):
                c = audit([("a", b"ABC"+a, 0, 3),
                           ("b", b"ABC"+b, 0, 3)])["aligned_following_comparisons"][0]
                self.assertEqual(c["compared_bytes"], count)
                self.assertEqual(c["fully_compared"], full)
                self.assertEqual(c["first_difference_verified"],
                                 any(x != y for x, y in zip(a, b)))
    def test_bounds(self):
        with self.assertRaises(ValueError):
            audit([("a",b"ABC",0,3)])

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("directory",type=Path)
    p.add_argument("--out",type=Path,required=True)
    a=p.parse_args()
    tests=unittest.TextTestRunner().run(unittest.defaultTestLoader.loadTestsFromTestCase(TestAudit))
    if not tests.wasSuccessful():
        raise SystemExit(1)
    rows=json.loads((a.directory/"record-prefix.json").read_text())
    report=audit([(n,(a.directory/n).read_bytes(),v["start"],v["stop"]) for n,v in rows.items()])
    a.out.write_text(json.dumps(report,indent=2))
    print("Heuristic samples:",report["sample_count"],"independent prefixes:",report["unique_prefix_count"])
    assert report["sample_count"]>0
