"""Check independence of heuristic slices, without exposing library bytes."""
import argparse
import hashlib
import json
from pathlib import Path
import unittest

def shifted_overlap_reference(a, b, max_shift=128, min_length=64):
    """Longest exact run within bounded relative offsets, not a global search."""
    best = None
    for delta in range(-max_shift, max_shift + 1):
        if delta == 0:
            continue
        x, y = max(0, -delta), max(0, delta)
        limit = min(len(a)-x, len(b)-y)
        run = 0
        for k in range(max(0, limit)):
            if a[x+k] == b[y+k]:
                run += 1
                if run >= min_length and (best is None or run > best["length"]):
                    best = {"left_offset": x+k-run+1,
                            "right_offset": y+k-run+1, "length": run,
                            "relative_shift": delta}
            else:
                run = 0
    return best

def shifted_overlap(a, b, max_shift=128, min_length=64):
    """Exact bounded search using block equality and binary extension.

    A run of at least m bytes contains a full aligned block of size
    floor((m+1)/2). Extend each matching block in both directions;
    preserve the reference implementation's offset and tie order.
    """
    if min_length < 2:
        return shifted_overlap_reference(a, b, max_shift, min_length)
    a, b = bytes(a), bytes(b)
    block = (min_length + 1) // 2
    best = None
    for delta in range(-max_shift, max_shift + 1):
        if delta == 0:
            continue
        x, y = max(0, -delta), max(0, delta)
        limit = min(len(a)-x, len(b)-y)
        if limit < min_length or (best is not None and limit <= best["length"]):
            continue
        k = 0
        while k + block <= limit:
            if a[x+k:x+k+block] != b[y+k:y+k+block]:
                k += block
                continue
            # Equality of a contiguous extension is monotone in its length.
            lo, hi = 0, k
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if a[x+k-mid:x+k] == b[y+k-mid:y+k]:
                    lo = mid
                else:
                    hi = mid - 1
            start = k - lo
            end = k + block
            lo, hi = 0, limit - end
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if a[x+end:x+end+mid] == b[y+end:y+end+mid]:
                    lo = mid
                else:
                    hi = mid - 1
            end += lo
            length = end - start
            if length >= min_length and (best is None or length > best["length"]):
                best = {"left_offset": x+start, "right_offset": y+start,
                        "length": length, "relative_shift": delta}
            # Skip only blocks starting inside the already verified run.
            k = ((end + block - 1) // block) * block
    return best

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
    shifted = []
    for i, (left, a, left_hash) in enumerate(aligned):
        for j, (right, b, right_hash) in enumerate(aligned[i+1:], i+1):
            match = shifted_overlap(a, b)
            shifted.append({"left_index": i, "right_index": j, "match": match})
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
            "shifted_following_comparisons": shifted,
            "shifted_search": {"max_shift": 128, "min_length": 64,
                               "offset_origin": "prefix_stop", "global_search": False},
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
    def test_shifted_overlap_both_directions(self):
        shared = bytes(range(64, 192))
        for a, b, delta in [(shared, b"abc"+shared, 3),
                            (b"abc"+shared, shared, -3)]:
            match = shifted_overlap(a, b)
            self.assertEqual(match["length"], len(shared))
            self.assertEqual(match["relative_shift"], delta)
    def test_shifted_overlap_internal_and_truncated(self):
        shared = bytes(range(64, 192))
        match = shifted_overlap(b"aaa"+shared+b"x", b"bbbbbb"+shared[:90])
        self.assertEqual(match, {"left_offset": 3, "right_offset": 6,
                                 "length": 90, "relative_shift": 3})
    def test_shifted_overlap_limits(self):
        shared = bytes(range(64, 192))
        self.assertIsNone(shifted_overlap(shared, b"abc"+shared, max_shift=2))
        self.assertIsNone(shifted_overlap(b"a"*63, b"b"+b"a"*63))
    def test_shifted_differential(self):
        import random
        rng = random.Random(2530)
        for m in (2, 3, 4, 7, 16, 63, 64, 65):
            for _ in range(30):
                a = bytes(rng.randrange(4) for _ in range(rng.randrange(0, 180)))
                b = bytes(rng.randrange(4) for _ in range(rng.randrange(0, 180)))
                if len(a) >= m:
                    start = rng.randrange(len(a)-m+1)
                    b = b[:start] + a[start:start+m] + b[start+m:]
                self.assertEqual(shifted_overlap(a, b, 8, m),
                                 shifted_overlap_reference(a, b, 8, m))
    def test_shifted_block_boundaries_and_ties(self):
        for m in (3, 4, 63, 64, 65):
            for start in range((m+1)//2):
                a = b"a"*start + b"x"*m + b"b"*m
                b = b"c"*(start+2) + b"x"*m + b"d"*m
                self.assertEqual(shifted_overlap(a, b, 4, m),
                                 shifted_overlap_reference(a, b, 4, m))
        self.assertEqual(shifted_overlap(b"x"*200, b"x"*201, 8, 64),
                         shifted_overlap_reference(b"x"*200, b"x"*201, 8, 64))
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
