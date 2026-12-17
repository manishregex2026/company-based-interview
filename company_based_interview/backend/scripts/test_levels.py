"""Level logic checks (pure, no database).

Run:  uv run python -m backend.scripts.test_levels
"""
from backend.services.level_service import fallback_order, level_to_difficulty, levels_for_range, split_counts


def main() -> None:
    cases = [
        ((5, 10), [2]),
        ((10, 30), [3, 4, 5, 6]),
        ((3, 5), [1]),
        ((3, 30), [1, 2, 3, 4, 5, 6]),
        ((8, 12), [2, 3]),
        ((28, 35), [6]),
        ((30, 45), [6]),
        ((35, 45), [6]),
        ((1, 2), [1]),
        ((2, 4), [1]),
        ((12, 12), [3]),
        ((10, 10), [3]),
        ((30, 30), [6]),
        ((50, 50), [6]),
        ((2, 2), [1]),
        ((10, 5), [2]),
    ]
    for (low, high), expected in cases:
        got = levels_for_range(low, high)
        assert got == expected, f"{low}-{high}: expected {expected}, got {got}"
    print(f"PASS 1: {len(cases)} package ranges map to the expected levels")

    assert [level_to_difficulty(n) for n in range(1, 7)] == ["easy", "easy", "medium", "medium", "hard", "hard"]
    print("PASS 2: levels map to easy / medium / hard")

    assert split_counts(10, [3, 4, 5, 6]) == {3: 3, 4: 3, 5: 2, 6: 2}
    assert split_counts(7, [2]) == {2: 7}
    assert sum(split_counts(13, [1, 2, 3, 4, 5, 6]).values()) == 13
    print("PASS 3: counts split evenly and always add up to the total")

    assert fallback_order(6) == [5, 4, 3, 2, 1]
    assert fallback_order(3) == [2, 4, 1, 5, 6]
    print("PASS 4: fallback goes to the nearest level first")

    print("ALL CHECKS PASSED")


if __name__ == "__main__":
    main()
