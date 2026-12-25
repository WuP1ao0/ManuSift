"""Unit tests for Layer 0 path_utils defensive guards and stderr tail formatting."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from manusift_primitives.path_utils import (
    coerce_concrete_path,
    existing_dir_path,
    existing_file_path,
    format_worker_stderr_tail,
    is_safe_path_input,
)


def test_existing_file_and_dir_path_all_24_plus_edge_cases(tmp_path: Path) -> None:
    real_file = tmp_path / "sample.pdf"
    real_file.write_bytes(b"%PDF-1.4\n%%EOF\n")
    real_dir = tmp_path / "subdir"
    real_dir.mkdir()
    missing = tmp_path / "does_not_exist.pdf"

    invalid_inputs: list[Any] = [
        None,
        "",
        "   ",
        "\t\n",
        ".",
        " . ",
        "..",
        " .. ",
        "./",
        "../",
        ".\\",
        "..\\",
        "C:",
        "C:.",
        "D:..",
        "C:relative.txt",
        Path(""),
        Path("."),
        Path(".."),
        Path("   "),
        Path("C:"),
        Path("C:."),
        Path("D:.."),
        "\x00",
        "bad\x00path.pdf",
        f"{real_file}\x00",
        b"bytes_not_str",
        12345,
    ]
    assert len(invalid_inputs) >= 24

    for bad in invalid_inputs:
        assert is_safe_path_input(bad) is False, f"Expected unsafe for {bad!r}"
        assert coerce_concrete_path(bad) is None, f"Expected None for {bad!r}"
        assert existing_file_path(bad) is None, f"Expected None file for {bad!r}"
        assert existing_dir_path(bad) is None, f"Expected None dir for {bad!r}"

    # Missing paths are syntactically safe inputs but do not exist on disk
    assert is_safe_path_input(missing) is True
    assert existing_file_path(missing) is None
    assert existing_file_path(str(missing)) is None
    assert existing_dir_path(missing) is None
    assert existing_dir_path(str(missing)) is None

    # Regular file vs directory discrimination + str whitespace trimming
    assert existing_file_path(real_file) == real_file
    assert existing_file_path(str(real_file)) == real_file
    assert existing_file_path(f"  {real_file}  ") == real_file
    assert existing_file_path(real_dir) is None
    assert existing_file_path(str(real_dir)) is None

    assert existing_dir_path(real_dir) == real_dir
    assert existing_dir_path(str(real_dir)) == real_dir
    assert existing_dir_path(f"  {real_dir}\t") == real_dir
    assert existing_dir_path(real_file) is None
    assert existing_dir_path(str(real_file)) is None

    # Raw Path instances are NOT mutated/stripped
    assert existing_file_path(Path(f"  {real_file}  ")) is None
    assert existing_dir_path(Path(f"  {real_dir}  ")) is None

    # Symlinks (when permitted by OS policy)
    file_link = tmp_path / "link_file.pdf"
    dir_link = tmp_path / "link_dir"
    broken_link = tmp_path / "broken_link.pdf"
    try:
        os.symlink(real_file, file_link)
        os.symlink(real_dir, dir_link, target_is_directory=True)
        os.symlink(missing, broken_link)
    except OSError:
        pass
    else:
        assert existing_file_path(file_link) == file_link
        assert existing_dir_path(dir_link) == dir_link
        assert existing_file_path(broken_link) is None
        assert existing_dir_path(broken_link) is None


def test_format_worker_stderr_tail_line_slicing_and_exception_anchoring() -> None:
    assert format_worker_stderr_tail(b"") == ""
    assert format_worker_stderr_tail(b"   \r\n\t ") == ""
    assert format_worker_stderr_tail(b"hello", max_chars=0) == ""
    assert format_worker_stderr_tail(b"hello\r\nworld\r\n") == "hello\nworld"
    assert format_worker_stderr_tail(b"a\rb\rc\r") == "a\nb\nc"

    tb = (
        b"Traceback (most recent call last):\r\n"
        b'  File "D:\\repo\\module_a.py", line 10, in outer\r\n'
        b"    inner()\r\n"
        b'  File "D:\\repo\\worker_entry.py", line 172, in _ingest\r\n'
        b"    ip.read_bytes()\r\n"
        b"PermissionError: [Errno 13] Permission denied: '.'\r\n"
    )
    sliced = format_worker_stderr_tail(tb, max_chars=160)
    assert len(sliced) <= 160
    assert "\r" not in sliced
    assert sliced.endswith("PermissionError: [Errno 13] Permission denied: '.'")
    expected_lines = tb.decode("utf-8").replace("\r\n", "\n").rstrip().split("\n")
    assert sliced.split("\n")[0] in expected_lines

    # Giant single final line -> head-sliced preserving exception prefix
    mega = ("RuntimeError: CUDA out of memory " + ("X" * 400) + "_END").encode("utf-8")
    tail_mega = format_worker_stderr_tail(mega, max_chars=48)
    assert len(tail_mega) == 48
    assert tail_mega.startswith("RuntimeError: CUDA out of memory")
    assert tail_mega.endswith("...")
    assert len(format_worker_stderr_tail(mega, max_chars=3)) == 3

    # Trailing chatter pushing exception line out of tail -> anchors to exception line
    chatter = "\n".join(f"cleanup warning #{i}" for i in range(30))
    tb_with_chatter = (
        "Traceback (most recent call last):\n"
        '  File "worker.py", line 42, in main\n'
        "    run()\n"
        "ValueError: corrupt input header\n" + chatter + "\n"
    ).encode("utf-8")
    anchored = format_worker_stderr_tail(tb_with_chatter, max_chars=220)
    assert len(anchored) <= 220
    assert "ValueError: corrupt input header" in anchored
    assert "30 trailing lines omitted" in anchored

    # Singular trailing line wording
    tb_one_trailing = (
        ("prefix line " * 10 + "\n") * 5 + "KeyError: 'missing_metric'\n" + ("Z" * 120)
    ).encode("utf-8")
    anchored_one = format_worker_stderr_tail(tb_one_trailing, max_chars=100)
    assert len(anchored_one) <= 100
    assert "KeyError: 'missing_metric'" in anchored_one
    assert "1 trailing line omitted" in anchored_one
