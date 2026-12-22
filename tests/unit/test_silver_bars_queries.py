import pytest

from silverestimate.persistence.silver_bar_query_repository import (
    build_history_bars_query,
)


def test_build_history_bars_query_applies_filters():
    statement = build_history_bars_query(
        voucher_term="V001",
        weight_text="12.5",
        status_text="Assigned",
    )

    assert (
        "(sb.estimate_voucher_no LIKE ? OR sb.estimate_voucher_no IN (SELECT voucher_no FROM estimates WHERE note LIKE ?))"
        in statement.query
    )
    assert "bar_weight_text(sb.weight) LIKE ?" in statement.query
    assert "sb.status = ?" in statement.query
    assert statement.query.endswith(
        "ORDER BY COALESCE(sb.date_added, '') DESC, sb.bar_id DESC"
    )
    assert statement.params == ("%V001%", "%V001%", "12.5%", "Assigned")


def test_build_history_bars_query_refuses_text_that_is_not_a_weight():
    # Leaving the filter out instead would show every bar as if it matched.
    with pytest.raises(ValueError, match="Enter a weight"):
        build_history_bars_query(weight_text="bad-value")


def test_build_history_bars_query_without_filters_has_no_conditions():
    statement = build_history_bars_query(status_text="All Statuses")

    assert "bar_weight_text" not in statement.query
    assert "sb.status = ?" not in statement.query
    assert statement.params == ()
