"""Which test files a changed source file selects."""

from __future__ import annotations

from pathlib import Path

from conftest import write

from lodge_mutation_gate import Config, Suite, parse_config, select_tests
from lodge_mutation_gate.selection import build_test_command


def _config(root: Path, **suite: object) -> tuple[Config, Suite]:
    table = {
        "suites": [
            {
                "name": "py",
                "source": r"^app/.*\.py$",
                "strategy": "python",
                "tests-dir": "tests",
                "command": "python -m pytest -q {tests}",
                **suite,
            }
        ]
    }
    config = parse_config(table, root)
    return config, config.suites[0]


def test_non_test_artifacts_that_mention_the_module_are_ignored(tmp_path: Path) -> None:
    write(tmp_path, "tests/contracts/inventory.json", '"order_history_reads"')
    write(tmp_path, "tests/contracts/baseline.txt", "order_history_reads")
    write(tmp_path, "tests/api/test_reports.py", "# order_history_reads")
    config, suite = _config(tmp_path)

    assert select_tests(config, suite, "app/api/order_history_reads.py") == [
        "tests/api/test_reports.py"
    ]


def test_support_modules_beside_tests_are_not_selected(tmp_path: Path) -> None:
    write(tmp_path, "tests/api/billing_helpers.py", "helpers")
    write(tmp_path, "tests/api/test_billing_helpers.py", "helpers")
    config, suite = _config(tmp_path)

    assert select_tests(config, suite, "app/billing/helpers.py") == [
        "tests/api/test_billing_helpers.py"
    ]


def test_a_package_searches_its_name_and_prefers_tests_named_for_it(tmp_path: Path) -> None:
    write(tmp_path, "tests/api/test_orders.py", "receipts")
    for name in ("email", "print", "refunds"):
        write(tmp_path, f"tests/integration/test_shop_receipts_{name}.py", "receipts")
    config, suite = _config(tmp_path)

    selected = select_tests(config, suite, "app/api/receipts/__init__.py")

    assert "tests/api/test_orders.py" not in selected
    assert len(selected) == 3


def test_tests_named_for_the_module_outrank_tests_that_mention_it(tmp_path: Path) -> None:
    for name in (
        "contracts/test_checkout_contract",
        "api/test_gift_cards",
        "unit/test_config_validators",
        "unit/test_gift_cards_redeem",
    ):
        write(tmp_path, f"tests/{name}.py", "gift_cards")
    config, suite = _config(tmp_path)

    selected = select_tests(config, suite, "app/payments/gift_cards.py")

    assert selected == ["tests/api/test_gift_cards.py", "tests/unit/test_gift_cards_redeem.py"]


def test_a_test_ending_with_the_module_beats_one_merely_mentioning_it(tmp_path: Path) -> None:
    for name in ("test_warehouse_dispatch_worker", "test_notification_dispatch", "test_emails"):
        write(tmp_path, f"tests/unit/{name}.py", "dispatch")
    config, suite = _config(tmp_path)

    selected = select_tests(config, suite, "app/notifications/dispatch.py")

    assert selected[0] == "tests/unit/test_notification_dispatch.py"
    assert "tests/unit/test_emails.py" not in selected


def test_a_direct_import_of_the_module_wins(tmp_path: Path) -> None:
    write(tmp_path, "tests/unit/test_bulk_import.py", "from app.catalog.variants import x")
    write(tmp_path, "tests/api/test_product_variants.py", "def test_variants(): pass")
    config, suite = _config(tmp_path)

    assert select_tests(config, suite, "app/catalog/variants.py") == [
        "tests/unit/test_bulk_import.py"
    ]


def test_an_import_under_a_src_layout_counts(tmp_path: Path) -> None:
    # The repository path is packages/shop/src/shop/pricing.py, and no test
    # writes that out: they import shop.pricing.
    write(tmp_path, "tests/test_a_mentions.py", "# pricing is covered elsewhere")
    write(tmp_path, "tests/test_b_dotted.py", "import shop.pricing")
    write(tmp_path, "tests/test_c_from.py", "from shop import cart, pricing")
    config, suite = _config(tmp_path, source=r"^packages/.*\.py$")

    selected = select_tests(config, suite, "packages/shop/src/shop/pricing.py")

    assert selected == ["tests/test_b_dotted.py", "tests/test_c_from.py"]


def test_a_module_name_prefix_does_not_count_as_an_import(tmp_path: Path) -> None:
    write(
        tmp_path,
        "tests/integration/test_storefront_pages.py",
        "from app.storefront import product_page",
    )
    write(
        tmp_path,
        "tests/unit/test_page_delivery.py",
        "from app.storefront.product_page_delivery import response",
    )
    config, suite = _config(tmp_path)

    selected = select_tests(config, suite, "app/storefront/product_page.py")

    assert "tests/integration/test_storefront_pages.py" in selected


def test_the_stem_strategy_selects_tests_mentioning_the_file_stem(tmp_path: Path) -> None:
    write(tmp_path, "web/src/guard.test.ts", "import { allow } from './originGuard'")
    write(tmp_path, "web/src/other.test.ts", "nothing here")
    write(tmp_path, "web/src/node_modules/x/originGuard.test.ts", "originGuard")
    table = {
        "suites": [
            {
                "name": "web",
                "source": r"^web/src/.*\.ts$",
                "strategy": "stem",
                "tests-dir": "web/src",
                "cwd": "web",
                "command": "npx vitest run {tests}",
            }
        ]
    }
    config = parse_config(table, tmp_path)
    suite = config.suites[0]

    selected = select_tests(config, suite, "web/src/originGuard.ts")
    command, cwd = build_test_command(config, suite, selected)

    assert selected == ["web/src/guard.test.ts"]
    assert command == "npx vitest run src/guard.test.ts"
    assert cwd == (tmp_path / "web").resolve()


def test_test_paths_in_the_command_are_shell_quoted(tmp_path: Path) -> None:
    config, suite = _config(tmp_path)

    command, _cwd = build_test_command(config, suite, ["tests/a b/test_x.py"])

    assert command == "python -m pytest -q 'tests/a b/test_x.py'"


def test_a_private_module_selects_every_test_of_its_package(tmp_path: Path) -> None:
    # _match.py is reached through the package that re-exports it, so the
    # tests that import the package cover it even though they never name it.
    write(tmp_path, "tests/test_internals.py", "from shop import _match\n")
    write(tmp_path, "tests/test_public.py", "from shop import find\n")
    write(tmp_path, "tests/test_dotted.py", "import shop.cart\n")
    write(tmp_path, "tests/test_other.py", "from shopping import find  # mentions _match\n")
    write(tmp_path, "tests/test_prose.py", "# from shop import nothing, just a comment\n")
    config, suite = _config(tmp_path, source=r"^packages/.*\.py$")

    selected = select_tests(config, suite, "packages/shop/src/shop/_match.py")

    # Direct importers of the module first, then every other package importer.
    assert selected == ["tests/test_internals.py", "tests/test_dotted.py", "tests/test_public.py"]


def test_a_private_module_selection_is_capped(tmp_path: Path) -> None:
    for name in "abcd":
        write(tmp_path, f"tests/test_{name}.py", "from shop import find\n")
    config, suite = _config(tmp_path, source=r"^packages/.*\.py$", **{"max-test-files": 2})

    selected = select_tests(config, suite, "packages/shop/src/shop/_match.py")

    assert selected == ["tests/test_a.py", "tests/test_b.py"]


def test_a_private_module_with_no_importing_test_selects_nothing(tmp_path: Path) -> None:
    write(tmp_path, "tests/test_unrelated.py", "from elsewhere import _match\n")
    config, suite = _config(tmp_path, source=r"^packages/.*\.py$")

    assert select_tests(config, suite, "packages/shop/src/shop/_match.py") == []


def test_an_unreadable_test_file_is_skipped_for_a_private_module(tmp_path: Path) -> None:
    write(tmp_path, "tests/test_public.py", "from shop import find\n")
    (tmp_path / "tests" / "test_dangling.py").symlink_to(tmp_path / "missing.py")
    config, suite = _config(tmp_path, source=r"^packages/.*\.py$")

    assert select_tests(config, suite, "packages/shop/src/shop/_match.py") == [
        "tests/test_public.py"
    ]
