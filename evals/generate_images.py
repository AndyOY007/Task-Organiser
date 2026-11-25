"""Create local images for the synthetic evaluation cases."""

from __future__ import annotations

from pathlib import Path

from taskscribe.eval_images import generate_images


def main() -> None:
    cases_dir = Path(__file__).resolve().parent / "cases"
    created = generate_images(cases_dir)
    if created:
        print(f"Created {len(created)} synthetic image(s) under {cases_dir}")
    else:
        print("All synthetic images already exist; nothing was changed.")


if __name__ == "__main__":
    main()
