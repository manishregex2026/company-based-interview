"""Unit test for report calculation (no database, no network).

Run:  uv run python -m backend.scripts.test_report
"""
from backend.schemas.flow import LogItem
from backend.services.report_service import _summary, _topic_scores, summarize


def item(order, is_followup, answer, score, final, covered=(), missing=(), question="Q"):
    return LogItem(
        order=order, is_followup=is_followup, question=question, answer=answer, score=score,
        covered_points=list(covered), missing_points=list(missing), reason="r", final_score=final,
    )


def main() -> None:
    log = [
        item(1, False, "good answer", 8.0, 8.0, covered=["Knows star schema"], missing=["Snowflake"]),
        item(2, False, "ok answer", 4.0, 5.2, covered=["Basic steps"], missing=["Tools"]),
        item(3, True, "follow-up answer", 6.0, None),
        item(4, False, "", 0.0, 0.0, missing=["Any attempt"]),
    ]
    report = summarize(log, planned=5)

    assert report.questions_asked == 3 and report.questions_planned == 5
    assert report.answered == 2 and report.skipped == 1
    assert abs(report.overall_score - 4.4) < 0.01, report.overall_score
    assert report.overall_percent == 44.0
    assert report.recommendation == "not_recommended"
    assert report.strengths == ["Knows star schema"], report.strengths
    assert report.weaknesses == [], report.weaknesses  # a skipped question is not a real weakness point
    assert report.questions[1].had_followup is True and report.questions[0].had_followup is False

    low = summarize([item(1, False, "x", 3.0, 3.0, missing=["Depth"])], planned=1)
    assert low.weaknesses == ["Depth"], low.weaknesses

    strong = summarize([item(1, False, "x", 9.0, 9.0)], planned=1)
    assert strong.recommendation == "recommended"

    middle = summarize([item(1, False, "x", 6.0, 6.0)], planned=1)
    assert middle.recommendation == "maybe"

    empty = summarize([item(1, False, "", 0.0, 0.0), item(2, False, "", 0.0, 0.0)], planned=2)
    assert empty.recommendation == "insufficient_data" and empty.answered == 0

    nothing = summarize([], planned=3)
    assert nothing.overall_score == 0.0 and nothing.questions_planned == 3

    from backend.schemas.report import ReportOut
    import uuid
    full = ReportOut(session_id=uuid.uuid4(), status="completed", started_at=None, ended_at=None, **report.model_dump())
    assert "2 of 3" in _summary(full), _summary(full)
    assert _topic_scores(full)["by_question"][0]["score"] == 8.0

    print("ALL CHECKS PASSED")


if __name__ == "__main__":
    main()
