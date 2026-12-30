import ast
from pathlib import Path
import unittest


class MigrationContractTests(unittest.TestCase):
    def test_revision_ids_are_unique_and_fit_alembic_version_column(self) -> None:
        versions = (
            Path(__file__).resolve().parents[2] / "backend" / "migrations" / "versions"
        )
        revisions: list[str] = []
        for path in sorted(versions.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            revision = None
            for node in tree.body:
                if not isinstance(node, ast.AnnAssign):
                    continue
                if (
                    not isinstance(node.target, ast.Name)
                    or node.target.id != "revision"
                ):
                    continue
                if isinstance(node.value, ast.Constant) and isinstance(
                    node.value.value, str
                ):
                    revision = node.value.value
                    break
            self.assertIsNotNone(revision, f"{path.name} does not declare revision")
            self.assertLessEqual(
                len(revision),
                32,
                f"{path.name} revision exceeds Alembic version_num VARCHAR(32)",
            )
            revisions.append(revision)

        self.assertEqual(len(revisions), len(set(revisions)))


if __name__ == "__main__":
    unittest.main()
