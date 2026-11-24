from lavender.artifacts import public_artifacts


def test_public_artifacts_normalizes_dot_prefix_and_deduplicates():
    assert public_artifacts(["./reports/out.md", "reports/out.md", "./.failed_runs/x", "./draft.txt"]) == [
        "reports/out.md", "draft.txt",
    ]
