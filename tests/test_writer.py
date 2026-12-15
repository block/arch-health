import pytest

from archhealth.writer import SchemaError, TableWriter


def test_rejects_unknown_enum_values(tmp_path):
    writer = TableWriter(lambda table: tmp_path / table, "test")
    writer.write("nodes", {"id": "x", "parent_id": None, "kind": "file", "name": "x", "attrs": "{}"})
    with pytest.raises(SchemaError):
        writer.write("nodes", {"id": "y", "parent_id": None, "kind": "galaxy", "name": "y", "attrs": "{}"})
    with pytest.raises(SchemaError):
        writer.write(
            "edges",
            {
                "src": "a",
                "dst": "b",
                "kind": "import",
                "weight": 1.0,
                "source": "t",
                "confidence": "sure",
                "attrs": None,
            },
        )
    with pytest.raises(SchemaError):
        writer.write("nodes", {"id": "z", "colour": "red", "kind": "file"})
    assert writer.close() == {"nodes": 1}
