"""Tests for Tier-0 #2 ROI Module (M05): 14-Class Failure Classifier, Run Diff & Circuit Breaker."""

from __future__ import annotations

from pathlib import Path

import pytest
from manusift_primitives.escalation import EscalationCode

from manusift_runtime.failure_classifier import (
    FAILURE_CLASS_TO_ERROR_CODE,
    FailureClass,
    FailureClassifier,
    RetryCircuitBreaker,
    classify_failure,
    diff_runs,
)
from manusift_runtime.state_db import StateDB

ALL_14_CASES: list[tuple[FailureClass, str, str, int]] = [
    (
        FailureClass.ENV_MISSING_DEP,
        (
            "Traceback (most recent call last):\n"
            '  File "src/train.py", line 4, in <module>\n'
            "    import einops\n"
            "ModuleNotFoundError: No module named 'einops'\n"
        ),
        "",
        1,
    ),
    (
        FailureClass.ENV_VERSION_CONFLICT,
        (
            "ERROR: Cannot install torch==1.12.0 and torchvision==0.18.0 because these package "
            "versions have conflicting dependencies.\nResolutionImpossible: solver failed\n"
        ),
        "",
        1,
    ),
    (
        FailureClass.ENV_CUDA_ABI,
        (
            "RuntimeError: CUDA error: no kernel image is available for execution on the device "
            "(CUDA driver version is insufficient for CUDA runtime version)\n"
        ),
        "",
        1,
    ),
    (
        FailureClass.ENV_SYS_LIB,
        "OSError: libgomp.so.1: cannot open shared object file: No such file or directory\n",
        "",
        1,
    ),
    (
        FailureClass.PATH_NOT_FOUND,
        "FileNotFoundError: [Errno 2] No such file or directory: '/home/author/datasets/cifar100'\n",
        "",
        1,
    ),
    (
        FailureClass.DATA_SCHEMA_ERROR,
        "RuntimeError: mat1 and mat2 shapes cannot be multiplied (64x512 and 256x10) — shape mismatch\n",
        "",
        1,
    ),
    (
        FailureClass.DATA_EMPTY_OR_NAN,
        "pandas.errors.EmptyDataError: No columns to parse from file (empty split)\n",
        "",
        1,
    ),
    (
        FailureClass.RESOURCE_OOM_VRAM,
        "torch.cuda.OutOfMemoryError: CUDA out of memory. Tried to allocate 4.00 GiB (GPU 0)\n",
        "",
        1,
    ),
    (
        FailureClass.RESOURCE_OOM_RAM,
        "MemoryError: Unable to allocate 32.0 GiB for an array with shape (4000000000,)\n",
        "",
        137,
    ),
    (
        FailureClass.EXEC_TIMEOUT,
        "subprocess.TimeoutExpired: Command timed out after 300 seconds\n",
        "",
        124,
    ),
    (
        FailureClass.SYNTAX_OR_API_ERROR,
        "AttributeError: module 'numpy' has no attribute 'float'\n",
        "",
        1,
    ),
    (
        FailureClass.NUMERICAL_DIVERGENCE,
        "Epoch 5: train_loss=nan — Numerical divergence detected in optimizer step\n",
        "",
        1,
    ),
    (
        FailureClass.OUTPUT_MISSING,
        "OUTPUT_MISSING: expected output artifact 'results/table2.csv' was not written\n",
        "",
        0,
    ),
    (
        FailureClass.METRIC_MISMATCH,
        "METRIC_MISMATCH: reproduced value 0.612 differs from reported 0.842 (tolerance exceeded)\n",
        "",
        1,
    ),
]


@pytest.mark.parametrize(
    ("expected_class", "stderr_text", "stdout_text", "exit_code"),
    ALL_14_CASES,
    ids=[c[0].value for c in ALL_14_CASES],
)
def test_classify_all_14_canonical_failure_classes(
    expected_class: FailureClass,
    stderr_text: str,
    stdout_text: str,
    exit_code: int,
) -> None:
    diag = classify_failure(stderr_text, stdout_text=stdout_text, exit_code=exit_code)
    assert diag.failure_class == expected_class
    assert diag.error_code == FAILURE_CLASS_TO_ERROR_CODE[expected_class]
    assert len(diag.error_signature) == 64
    assert diag.remediation_steps
    # Deterministic signature stability across calls
    diag_repeat = classify_failure(stderr_text, stdout_text=stdout_text, exit_code=exit_code)
    assert diag_repeat.error_signature == diag.error_signature
    # Clean conversion to Layer 0 primitive schema
    prim = diag.to_primitive()
    assert prim.error_code == diag.error_code


def test_all_14_enum_members_covered_by_parametrized_suite() -> None:
    tested = {case[0] for case in ALL_14_CASES}
    assert tested == set(FailureClass)
    assert len(FailureClass) == 14


def test_innermost_user_frame_extraction_and_context_slicing(tmp_path: Path) -> None:
    repo = tmp_path / "paper_repo"
    src_dir = repo / "src"
    src_dir.mkdir(parents=True)
    target_file = src_dir / "loader.py"
    code_lines = [f"# line {i}" for i in range(1, 41)]
    code_lines[21] = "data = open('/home/author/missing.csv', encoding='utf-8')"
    target_file.write_text("\n".join(code_lines) + "\n", encoding="utf-8")

    stderr = (
        "Traceback (most recent call last):\n"
        '  File "src/loader.py", line 22, in load_split\n'
        "    data = open('/home/author/missing.csv', encoding='utf-8')\n"
        '  File "/usr/lib/python3.12/site-packages/pandas/io/parsers.py", line 900, in read_csv\n'
        "    return _read(filepath)\n"
        "FileNotFoundError: [Errno 2] No such file or directory: '/home/author/missing.csv'\n"
    )

    clf = FailureClassifier(repo_root=repo)
    diag = clf.classify(stderr, exit_code=1)
    assert diag.failure_class == FailureClass.PATH_NOT_FOUND
    assert diag.top_user_frame is not None
    assert diag.top_user_frame.file_path == "src/loader.py"
    assert diag.top_user_frame.line_number == 22
    assert diag.top_user_frame.function == "load_split"
    assert diag.top_user_frame.is_user_code is True

    # ±10 context lines around line 22 => lines 12..32 (21 lines)
    ctx = diag.top_user_frame.context_lines
    assert len(ctx) == 21
    assert ctx[0]["line"] == 12
    assert ctx[-1]["line"] == 32
    target_entries = [c for c in ctx if c["is_target"]]
    assert len(target_entries) == 1
    assert target_entries[0]["line"] == 22
    assert "missing.csv" in target_entries[0]["text"]


def test_diff_runs_detects_causative_and_metric_changes() -> None:
    run_a = {
        "command": ["python", "train.py", "--lr", "1e-3"],
        "env_digest": "env_aaa",
        "code_hash": "code_111",
        "exit_code": 1,
        "error_class": "NUMERICAL_DIVERGENCE",
        "error_signature": "sig_1",
        "metrics": {"loss": 10.5, "acc": 0.40},
    }
    run_b = {
        "command": ["python", "train.py", "--lr", "1e-4"],
        "env_digest": "env_aaa",
        "code_hash": "code_111",
        "exit_code": 0,
        "error_class": None,
        "error_signature": None,
        "metrics": {"loss": 0.42, "acc": 0.85},
    }

    diff = diff_runs(run_a, run_b)
    assert diff["causative_change_detected"] is True
    assert "command" in diff["changed_fields"]
    assert "exit_code" in diff["changed_fields"]
    assert diff["metrics"]["acc"]["delta"] == pytest.approx(0.45)
    assert diff["metrics"]["loss"]["delta"] == pytest.approx(-10.08)


def test_retry_circuit_breaker_trips_on_repeat_gte_2_and_persists_in_state_db(
    tmp_path: Path,
) -> None:
    diag = classify_failure("ModuleNotFoundError: No module named 'scipy'", exit_code=1)

    with StateDB(tmp_path / "ir.sqlite") as db:
        breaker1 = RetryCircuitBreaker(state_db=db, repeat_threshold=2)

        # Attempt 1: clear
        d1 = breaker1.record_and_check(
            "bndl_loop01",
            diag,
            command=["python", "run.py"],
            env_digest="env_v1",
            code_hash="git_abc",
            log_handle="manusift://cas/" + "b" * 64,
        )
        assert d1.tripped is False
        assert d1.repeat_count == 1
        assert d1.never_guessed is True
        assert d1.escalation_item() is None

        # Attempt 2 with identical config across a fresh breaker instance -> TRIPS!
        breaker2 = RetryCircuitBreaker(state_db=db, repeat_threshold=2)
        d2 = breaker2.record_and_check(
            "bndl_loop01",
            diag,
            command=["python", "run.py"],
            env_digest="env_v1",
            code_hash="git_abc",
            log_handle="manusift://cas/" + "b" * 64,
        )
        assert d2.tripped is True
        assert d2.repeat_count == 2
        assert d2.causative_change_detected is False
        assert d2.never_guessed is True

        esc = d2.escalation_item()
        assert esc is not None
        assert esc.code == EscalationCode.REPEATED_FAILURE_LOOP
        assert esc.blocking is True
        assert esc.gate == 7
        assert len(esc.candidates) >= 2
        assert len(esc.evidence) >= 1

        envelope = d2.to_envelope()
        assert envelope.status == "blocked"
        assert envelope.never_guessed is True

        # Attempt 3 WITH a causative env_digest change -> resets streak, does NOT trip!
        d3 = breaker2.record_and_check(
            "bndl_loop01",
            diag,
            command=["python", "run.py"],
            env_digest="env_v2_added_scipy",
            code_hash="git_abc",
        )
        assert d3.causative_change_detected is True
        assert d3.tripped is False
        assert d3.repeat_count == 1
