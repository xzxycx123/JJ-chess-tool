from collections import deque
from dataclasses import dataclass
from math import isfinite
from random import random, shuffle, uniform

from board import Board, Position, Square, move_squares
from engine import Analysis


HESITATION_CHANCE = 0.20


@dataclass(frozen=True)
class AutoOptions:
    play: bool = False
    play_red: bool | None = None
    minimum: float = 1.0
    maximum: float = 2.0
    hold_minimum: float = 2.0
    hold_maximum: float = 3.0
    hesitate: bool = False

    def __post_init__(self):
        for low, high in ((self.minimum, self.maximum), (self.hold_minimum, self.hold_maximum)):
            if not (isfinite(low) and isfinite(high) and 0 <= low <= high):
                raise ValueError("反应时间必须是大于或等于 0 的数字，下限不能超过上限。")


@dataclass(frozen=True)
class TapStep:
    action: str
    square: Square
    selected: Square | None
    delay: float


@dataclass
class MovePlan:
    position: Position
    expected: Position
    steps: deque[TapStep]
    decoy: Square | None = None
    recovered: bool = False

    @classmethod
    def create(cls, position: Position, move: str, options: AutoOptions, *, time_factor: float = 1.0):
        source, target = move_squares(move)
        expected = position.after_move(source, target)
        start, finish = position.to_screen(source), position.to_screen(target)
        other = None
        if time_factor > 0 and options.hesitate and random() < HESITATION_CHANCE:
            other = _other_piece(position, source)
        think = uniform(options.minimum, options.maximum) * time_factor
        hold = uniform(options.hold_minimum, options.hold_maximum) * time_factor
        if other is None:
            steps = [TapStep("select", start, None, think)]
        else:
            other = position.to_screen(other)
            steps = [TapStep("decoy", other, None, think),
                     TapStep("select", start, other, uniform(0.25, 0.55) * time_factor)]
        steps.append(TapStep("land", finish, start, hold))
        return cls(position, expected, deque(steps), other)

    def recover_selection(self, selected: Square | None) -> bool:
        if self.recovered or (selected is not None and selected != self.decoy):
            return False
        source = self.steps[0].selected
        if source is None:
            return False
        self.recovered = True
        self.steps.appendleft(TapStep("select", source, None, 0))
        if selected is not None:
            self.steps.appendleft(TapStep("cancel", selected, selected, 0))
        return True


def _other_piece(position: Position, excluded: Square) -> Square | None:
    squares = [(row, col) for row in range(10) for col in range(9)]
    candidates = [square for square in squares if square != excluded
                  and position.board[square[0]][square[1]] != "."
                  and position.board[square[0]][square[1]].isupper() == position.red_to_move]
    shuffle(candidates)
    for source in candidates:
        for target in squares:
            try:
                position.after_move(source, target)
            except ValueError:
                continue
            return source
    return None


class GameTracker:
    def __init__(self, options: AutoOptions, first_red: bool | None, *, detect_opening: bool = True):
        self.options = options
        self.first_red = first_red
        self.detect_opening = detect_opening
        self.last_reading: Board | None = None
        self.position: Position | None = None
        self.expected: Position | None = None
        self.analysis: Analysis | None = None
        self.previous_position: Position | None = None
        self.previous_red_score: int | None = None

    @property
    def play_red(self) -> bool | None:
        if self.options.play_red is not None:
            return self.options.play_red
        return not self.position.rotated if self.position is not None else None

    def observe(self, board: Board | None) -> Position | None:
        if board is None or board != self.last_reading:
            self.last_reading = board
            return None
        if self.position is None:
            if self.detect_opening:
                self.position = Position.from_opening(board)
            if self.position is None and self.first_red is not None:
                self.position = Position.from_screen(board, self.first_red)
        elif board != self.position.screen_board():
            previous = self.position
            self.position, plies = self.position_after_gap(board)
            self.previous_position = previous if plies == 1 else None
            self.previous_red_score = self.analysis.red_cp if plies == 1 and self.analysis is not None else None
            self.analysis = None
            self.expected = None
        return self.position

    def position_after_gap(self, board: Board) -> tuple[Position, int]:
        if self.expected is not None:
            if board == self.expected.screen_board():
                return self.expected, 1
            try:
                return self.expected.follow(board), 2
            except ValueError:
                pass
        try:
            return self.position.follow(board), 1
        except ValueError:
            try:
                return self.position.follow_two(board), 2
            except ValueError:
                if self.expected is None:
                    raise
                return self.expected.follow_two(board), 3

    def can_play(self, position: Position) -> bool:
        return (self.options.play and self.play_red == position.red_to_move
                and self.position == position and self.expected is None
                and self.last_reading == position.screen_board())
