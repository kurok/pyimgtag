"""The seeded library can be put back exactly between runs."""

from __future__ import annotations

from pathlib import Path

from playwright.sync_api import Page, expect

from tests.e2e.workflows import support as S


def test_a_library_changed_through_the_dashboard_is_restored(page: Page, tmp_path: Path) -> None:
    lib = S.seed(tmp_path)
    S.add_duplicates(lib)
    seeded = lib.manifest()
    pristine = lib.backup()

    for run in ("first", "second"):
        with S.serve(lib) as base:
            page.goto(base + "/review")
            expect(page.locator("#grid .img-card")).not_to_have_count(0)
            assert lib.manifest() == seeded, f"the {run} run did not start from the seed"
            headers = {"Origin": base}
            edit = {"file_path": lib.path("beach.jpg"), "tags": ["changed"]}
            assert page.request.patch(
                base + "/review/api/images/tags", data=edit, headers=headers
            ).ok
            move = {"group_ids": [1], "move_to": str(lib.root / "quarantine")}
            moved = page.request.post(base + "/dedup/api/apply", data=move, headers=headers)
            assert moved.json()["moved"] == 2
        assert lib.manifest() != seeded
        lib.restore(pristine)
        assert lib.manifest() == seeded
