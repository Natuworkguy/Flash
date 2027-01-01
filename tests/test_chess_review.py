"""Game flashbacks use saved legal moves and never mutate live games."""

import copy
import unittest

from flash import chess


class ChessReviewTests(unittest.TestCase):
    def check_review(self, fen, move, title, alternative=None):
        game = chess.new_game("game", start=fen)
        game = chess.play_move(game, move, "user")
        original = copy.deepcopy(game)
        got = chess.review_move(game, 0)
        self.assertEqual(game, original)
        self.assertEqual(got["title"], title)
        self.assertEqual(got["before"], chess.Position.from_fen(fen).fen())
        self.assertEqual(got["after"], game["fen"])
        if alternative:
            self.assertEqual(got["better"], alternative)
            pos = chess.Position.from_fen(got["before"])
            self.assertEqual(
                pos.play(pos.find(got["better_uci"])).fen(),
                got["better_fen"])
        return got

    def test_missed_mate_is_exact(self):
        got = self.check_review(
            "6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1",
            "Rd7", "Missed mate in one", "Rd8#")
        self.assertEqual(
            chess.Position.from_fen(got["better_fen"]).outcome(),
            "checkmate")

    def test_avoid_opponents_immediate_mate(self):
        got = self.check_review(
            "3r2k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1",
            "Ra2", "Avoid immediate mate", "Rb1")
        self.assertIn("Rd1#", got["text"])
        pos = chess.Position.from_fen(got["better_fen"])
        self.assertFalse(any(pos.play(m).outcome() == "checkmate"
                             for m in pos.legal()))

    def test_hanging_queen_with_valid_alternative(self):
        got = self.check_review(
            "3r2k1/8/8/8/3Q4/8/8/4K3 w - - 0 1",
            "Qd7", "Material to watch", "Qxd8+")
        self.assertIn("take your queen", got["text"])
        self.assertIn("shallow", got["method"])

    def test_opening_does_not_invent_a_mistake(self):
        got = self.check_review(chess.START, "e4",
                                "No clear immediate tactical loss")
        self.assertFalse(got["better"])

    def test_replays_the_other_players_move_and_black_turn(self):
        game = chess.new_game("game", side="black")
        game = chess.play_move(game, "e4", "flash")
        first = game["fen"]
        game = chess.play_move(game, "e5", "user")
        got = chess.review_move(game, 1)
        self.assertEqual((got["before"], got["after"], got["turn"]),
                         (first, game["fen"], "b"))
        self.assertEqual(chess.review_move(game, 0)["title"], "Flash's move")
        for wrong in (-1, 2, True, "0"):
            with self.assertRaises(chess.ChessError):
                chess.review_move(game, wrong)
