import json
import struct
import tempfile
import unittest
from pathlib import Path

from inventory import scan


GGUF = struct.pack("<4sIQQ", b"GGUF", 3, 1, 0) + bytes(128)


def safe(dtype="BF16"):
    header = json.dumps({"tensor": {"dtype": dtype, "data_offsets": [0, 4]}}).encode()
    return struct.pack("<Q", len(header)) + header + bytes(4)


def basalt(index=0, extra=0, pack=b"X" * 32, *, version=None):
    if version is None:
        version = 3 if extra else 2
    head = bytearray(65536)
    meta = json.dumps({"checkpoint": {"experts": {"format": "mxfp4"}}}).encode()
    size = len(head) + len(meta)
    struct.pack_into("<8sIIQBB6x32s", head, 0, b"BASALTMF", version,
                     1, size, index, extra, pack)
    struct.pack_into("<64sQQ32xB", head, 64, b"meta", len(head), len(meta), extra)
    if extra and not index:
        struct.pack_into("<Q32s", head, 192, size, pack)
        meta = bytes(len(meta))  # The first part's index points at part two.
    return head + meta


class InventoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def write(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def test_basalt_parts_and_stq_share_a_card(self):
        base = "DeepSeek-V4.1-Flash-1214"
        self.write(base + "-01.basalt", basalt(extra=1))
        self.write(base + "-02.basalt", basalt(index=1, extra=1))
        self.write(base + "-STQ-3.250bpw.basalt", basalt())
        native, stq = scan(self.root)
        self.assertEqual(native["name"], "DeepSeek V4.1 Flash")
        self.assertEqual(stq["name"], native["name"])
        self.assertEqual([native["quant"], stq["quant"]], ["MXFP4", "STQ 3.250 bpw"])
        self.assertEqual(len(native["files"]), 2)
        self.assertEqual(native["size"], 2 * len(basalt()))

    def test_basalt_omits_missing_truncated_and_unrelated_parts(self):
        self.write("Flash-01.basalt", basalt(extra=1))
        self.assertEqual(scan(self.root), [])
        self.write("Flash-02.basalt", basalt(1, 1)[:-1])
        self.assertEqual(scan(self.root), [])
        self.write("Flash-02.basalt", basalt(1, 1, b"Y" * 32))
        self.assertEqual(scan(self.root), [])

    def test_basalt_v3_single_file_shares_card_with_v2(self):
        base = "Qwen4-35B-A3B"
        self.write(base + "-UD-Q5_K_XL.basalt", basalt())
        self.write(base + "-UD-Q6_K_XL.basalt", basalt(version=3))
        q5, q6 = scan(self.root)
        self.assertEqual(q6["name"], q5["name"])
        self.assertEqual((q6["name"], q6["quant"]), ("Qwen4 35B A3B", "UD-Q6_K_XL"))
        self.assertEqual(len(q6["files"]), 1)

    def test_basalt_rejects_inconsistent_part_headers(self):
        invalid = basalt(version=3)
        struct.pack_into("<B", invalid, 64 + 112, 1)  # No second part for this section.
        self.write("Foo-Q6_K.basalt", invalid)
        self.write("Bar-01.basalt", basalt(extra=1, version=2))
        self.write("Bar-02.basalt", basalt(1, 1, version=2))
        self.write("Baz.basalt", basalt(extra=1))
        self.write("Truncated-Q6_K.basalt", basalt(version=3)[:-1])
        self.assertEqual(scan(self.root), [])

    def test_compound_quantizations_are_not_part_of_the_model_name(self):
        cases = [
            ("Inkling-2-Mini", "NVFP4-DQ8", "NVFP4 + DQ8"),
            ("Qwen3.8-FN", "NVFP4-DQ6_K", "NVFP4 + DQ6_K"),
            ("Qwen3.8-FN", "NVFP4-DQ8", "NVFP4 + DQ8"),
            ("Muse-Glimmer-1.5-30B", "STQ-3.50bpw-Attn4.00", "STQ 3.50 bpw / Attn 4.00"),
            ("Gemma", "NVFP4-F8", "NVFP4 + F8"),
            ("Inkling-2-Mini", "NVFP4-MX8", "NVFP4 + MX8"),
            ("Qwen3.8-27B", "QUASAR-NVFP4", "QUASAR-NVFP4"),
        ]
        for base, suffix, _ in cases:
            self.write(f"{base}-{suffix}.basalt", basalt())
        self.assertCountEqual(
            [(row["name"], row["quant"]) for row in scan(self.root)],
            [(base.replace("-", " "), label) for base, _, label in cases],
        )

    def test_group_across_formats_but_preserve_fine_tune(self):
        self.write("a/Foo-35B-Abliterated-Q4_K_M.gguf", GGUF)
        self.write("b/Foo-35B-abliterated-NVFP4.basalt", basalt())
        self.write("b/Foo-35B-MXFP8.basalt", basalt())
        foo, base, fine = scan(self.root)
        self.assertEqual(foo["name"], fine["name"])
        self.assertNotEqual(base["name"], fine["name"])
        self.assertEqual(foo["format"], "GGUF")
        self.assertEqual(fine["format"], "Basalt")
        self.assertEqual(foo["quant"], "Q4_K_M")
        self.assertEqual(fine["quant"], "NVFP4")

    def test_safetensors_dtype_and_shards(self):
        self.write("Qwen3-VL-4B-Instruct/model-00001-of-00002.safetensors", safe())
        self.assertFalse(scan(self.root))
        self.write("Qwen3-VL-4B-Instruct/model-00002-of-00002.safetensors", safe())
        row, = scan(self.root)
        self.assertEqual(row["format"], "SafeTensors")
        self.assertEqual(row["name"], "Qwen3 VL 4B Instruct")
        self.assertEqual(row["quant"], "BF16")
        self.assertEqual(row["size"], 2 * len(safe()))
        self.assertEqual(row["files"][0]["path"], "Qwen3-VL-4B-Instruct/model-00001-of-00002.safetensors")

    def test_gguf_shards(self):
        self.write("name-UD-Q8_K_XL-00002-of-00002.gguf", GGUF)
        self.assertFalse(scan(self.root))
        self.write("name-UD-Q8_K_XL-00001-of-00002.gguf", GGUF)
        row, = scan(self.root)
        self.assertEqual((row["name"], row["quant"], row["size"]), ("name", "UD-Q8_K_XL", 2 * len(GGUF)))

    def test_skips_helpers_symlinks_and_partial_downloads(self):
        for filename in ("vocoder-Q8_0.gguf", "My.mmproj-f16.gguf", "dspark-draft.gguf",
                         "mtp-other.gguf", "model.gguf.part", ".cache/other.gguf",
                         "tokenizer-model.gguf", "mmproj-Gemma.gguf"):
            self.write(filename, GGUF)
        self.write("adapter_model.safetensors", safe())
        self.write("model.basalt.part", basalt())
        file = self.write("original/one.gguf", GGUF)
        (self.root / "other.gguf").symlink_to(file)
        (self.root / "elsewhere").symlink_to(file.parent)
        row, = scan(self.root)
        self.assertEqual(row["quant"], "Unknown")
        self.assertEqual(row["files"], [{"path": "original/one.gguf", "size": len(GGUF)}])
        file.unlink()
        self.assertFalse(scan(self.root))

    def test_invalid_headers_do_not_break_inventory(self):
        self.write("a.safetensors", bytes([255]) * 8)
        self.write("b.safetensors", safe()[:-1])
        self.write("c.basalt", basalt()[:-1])
        self.write("d.gguf", b"broken")
        self.write("good.gguf", GGUF)
        self.assertEqual([row["name"] for row in scan(self.root)], ["good"])

    def test_missing_root_is_not_an_empty_library(self):
        self.assertEqual(scan(self.root), [])
        with self.assertRaises(FileNotFoundError):
            scan(self.root / "missing")


if __name__ == "__main__":
    unittest.main()
