"""A reproducible local example with visibly illustrative cost assumptions.

The figures are tutorial inputs, not market prices or measured evidence.
Grouped totals and the report use Graphlink's real table calculations and
typed dependencies. Nothing is automatically reviewed or sent to a model.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from backend.domain.investigation import (
    add_investigation_link,
    add_investigation_note,
    set_investigation_item,
)

if TYPE_CHECKING:
    from backend.domain.graph import SceneDocument


EXAMPLE_QUESTION = "Which option fits our monthly budget?"
EXAMPLE_CRITERIA = "Compare monthly totals and revisit the recommendation when a cost assumption changes."


def build_investigation_example(document: SceneDocument) -> None:
    """Populate an already initialized overlay; the caller owns one undo command."""
    question = add_investigation_note(document, "question", "A decision that can change", EXAMPLE_QUESTION)
    budget = add_investigation_note(
        document, "assumption", "Monthly budget",
        "Illustrative scenario: our operating budget is $200 per month. "
        "Choose the lower recurring cost. One-time migration work is outside "
        "this example and would need its own evidence before a real decision.",
    )
    current = add_investigation_note(
        document, "hypothesis", "Keep the current platform",
        "Hypothesis: staying on the current platform gives us the lower monthly cost. "
        "Test this against the grouped cost table.",
    )
    migrate = add_investigation_note(
        document, "hypothesis", "Move to the new platform",
        "Hypothesis: the new platform reduces recurring operating costs enough to justify further investigation. "
        "Migration effort and reliability remain unanswered.",
    )
    x, y = document.place_at_scene_right("note")
    source = document.add_table(
        x, y,
        "Option,Component,MonthlyUSD\n"
        "Keep current,Hosting,40\n"
        "Keep current,Maintenance,120\n"
        "Migrate,Hosting,90\n"
        "Migrate,Maintenance,40\n",
    )
    source.title = "Illustrative monthly costs"
    set_investigation_item(
        document, source.id, "assumption", "Built-in tutorial: invented cost inputs", "",
        "These are illustrative assumptions, not actual quotes or measurements. "
        "Edit a MonthlyUSD cell on the canvas to test another scenario.",
    )
    totals = document.create_table_output(source.id, "table", "Option", "MonthlyUSD")
    totals.title = "Monthly totals by option"
    set_investigation_item(document, totals.id, "experiment", "Local group-and-sum calculation")
    report = document.create_table_output(totals.id, "artifact", "Option", "MonthlyUSD")
    report.title = "Calculated cost comparison"
    set_investigation_item(document, report.id, "evidence", "Reproducible report from the illustrative input table")
    conclusion = add_investigation_note(
        document, "conclusion", "Provisional recommendation",
        "With the illustrative inputs, Keep current totals $160/month and Migrate totals $130/month. "
        "Both fit the $200 budget. Migrate is the cheaper recurring-cost option by $30/month.\n\n"
        "This is a provisional comparison, not a real migration recommendation: "
        "one-time effort and reliability have not been measured.\n\n"
        "Try it: review this conclusion to capture its current inputs, then change Migrate's "
        "Hosting cost from 90 to 190 in the source table. Reopen Investigate: this conclusion "
        "needs review. Preview affected calculations and run them; the report becomes $230/month "
        "while this previous recommendation stays visible until you revise it.",
    )
    for source_id, target_id, relation in (
        (question, current, "depends_on"),
        (question, migrate, "depends_on"),
        (source.id, totals.id, "depends_on"),
        (totals.id, report.id, "supports"),
        (report.id, conclusion, "supports"),
        (budget, conclusion, "depends_on"),
        (current, conclusion, "depends_on"),
        (migrate, conclusion, "depends_on"),
    ):
        add_investigation_link(document, source_id, target_id, relation)
