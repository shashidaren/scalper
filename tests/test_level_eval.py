"""The random-level test must be able to see an edge when there is one."""
from gold_bot import engine, level_eval


def test_planted_levels_beat_random_ones_and_random_zones_do_not():
    report = level_eval.run(engine.ROOT / "data" / "GOLD_1H.csv", limit=1500)
    control = report["positive_control"]
    assert control[1.0] > 80 > 60 > control[0.0]
    assert control[0.0] < control[0.2] < control[1.0]
    assert {row["kind"] for row in report["held"]} == {*level_eval.KINDS, "all"}
    assert all(0 <= row["zones"] <= 100 for row in report["held"])
