from types import SimpleNamespace as NS

from src.services.cricket_rules import nrr_innings_balls, nrr_for_team


def _inn(number, team, overs):
    return NS(innings_number=number, batting_team_id=team, total_overs=overs)


def test_all_out_counts_full_quota():
    match = NS(overs=20, winner_id=2)
    assert nrr_innings_balls(_inn(1, 1, 14.0), match) == 120
    assert nrr_innings_balls(_inn(2, 1, 14.0), NS(overs=20, winner_id=2)) == 120


def test_successful_chase_counts_balls_faced():
    assert nrr_innings_balls(_inn(2, 2, 15.2), NS(overs=20, winner_id=2)) == 92


def test_full_innings_and_super_over():
    match = NS(overs=10, winner_id=1)
    assert nrr_innings_balls(_inn(1, 1, 10.0), match) == 60
    assert nrr_innings_balls(_inn(3, 1, 1.0), match) == 0


def test_nrr_with_all_out_side():
    assert nrr_for_team(120, 90, 120, 160) == round(90 / 20 - 160 / 20, 3)
