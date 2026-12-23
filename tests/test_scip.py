"""Precise mode: links proved by a SCIP index. The index is built here with a tiny protobuf encoder."""

from __future__ import annotations

from arch_impact import scip
from arch_impact.analyze import analyze
from conftest import git, write


def varint(n: int) -> bytes:
    out = b""
    while n > 0x7F:
        out, n = out + bytes([n & 0x7F | 0x80]), n >> 7
    return out + bytes([n])


def field(num: int, value: int | str | bytes) -> bytes:
    if isinstance(value, int):
        return varint(num << 3) + varint(value)
    data = value.encode() if isinstance(value, str) else value
    return varint(num << 3 | 2) + varint(len(data)) + data


def occurrence(line: int, symbol: str, definition: bool = False) -> bytes:
    return field(1, b"".join(varint(x) for x in (line, 4, line, 8))) + field(2, symbol) + field(3, int(definition))


def index(docs: dict[str, list[bytes]]) -> bytes:
    metadata = field(3, "file:///repo")  # project_root
    return field(1, metadata) + b"".join(field(2, field(1, path) + b"".join(field(2, o) for o in occs) + field(4, "python")) for path, occs in docs.items())


def test_decoder_round_trip_skips_unknown_fields(tmp_path):
    unpacked = field(1, 7) + field(1, 2) + field(1, 9) + field(2, "pkg m/f().") + field(3, 1)
    noise = b"\x2d\x00\x00\x00\x00" + b"\x31" + bytes(8)  # a fixed32 and a fixed64 field nobody asked for
    path = tmp_path / "index.scip"
    path.write_bytes(index({"a.py": [occurrence(3, "pkg m/f().", True), unpacked + noise], "./b.py": [occurrence(300, "local 0")]}))
    assert scip.read(path) == {"a.py": [(3, "pkg m/f().", 1), (7, "pkg m/f().", 1)], "b.py": [(300, "local 0", 0)]}


MODELS = "class Order:\n    def save(self):\n        return 1\n\n\nclass Cart:\n    def save(self):\n        return 2\n"
MAIN = "def run(obj):\n    return obj.save()\n"
ORDER_SAVE = "scip-python python app 1 app.models/Order#save()."


def scenario(repo, index_bytes: bytes | None, **options):
    """Both save() bodies change; run() calls obj.save() on an object of unknown type."""
    root = repo({"app/models.py": MODELS, "app/main.py": MAIN})
    write(root, {"app/models.py": MODELS.replace("1", "10").replace("2", "20"), "app/main.py": MAIN})
    git(root, "commit", "-qam", "after")
    if index_bytes is not None:
        (root / "index.scip").write_bytes(index_bytes)
    return analyze(str(root), base="HEAD~1", head="HEAD", **options)


def test_scip_turns_a_possible_method_link_exact_and_drops_the_wrong_guess(repo):
    without = {h.id: h.confidence for h in scenario(repo, None, include_possible=True).impacted}
    assert without["app/main.py::run"] == "possible"

    proof = index({
        "app/models.py": [occurrence(1, ORDER_SAVE, definition=True)],
        "app/main.py": [occurrence(1, ORDER_SAVE)],
        "gone.py": [occurrence(0, ORDER_SAVE)],  # stale: not in the tree
    })
    report = scenario(repo, proof)
    run = next(h for h in report.impacted if h.id == "app/main.py::run")
    assert (run.confidence, run.via) == ("exact", "app/models.py::Order.save")
    assert any("SCIP index used for 2 file(s): 1 link(s) made exact, 1 name-only guess(es) dropped" in w for w in report.warnings)
    # with every guess followed, run() still only depends on Order.save: the Cart.save guess is gone
    vias = {h.via for h in scenario(repo, proof, include_possible=True).impacted if h.id == "app/main.py::run"}
    assert vias == {"app/models.py::Order.save"}


def test_missing_or_corrupt_index_is_a_note_not_a_crash(repo):
    corrupt = scenario(repo, b"\x12\x7fshort")
    assert any(w.startswith("SCIP index index.scip not used: corrupt index") for w in corrupt.warnings)
    missing = scenario(repo, None, scip_path="nowhere.scip")
    assert any(w.startswith("SCIP index nowhere.scip not used") for w in missing.warnings)
    assert not any("SCIP" in w for w in scenario(repo, None).warnings)
