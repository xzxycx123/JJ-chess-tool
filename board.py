from collections import Counter
from dataclasses import dataclass
from itertools import product
from pathlib import Path

from PIL import Image


REFERENCE_SIZE = (425, 942)
REFERENCE_CORNERS = ((30.4, 267.6), (395.2, 267.6), (26.7, 667.1), (398.9, 667.1))
ROW_HEIGHTS = (267.6, 311.9, 355.2, 400.0, 443.4, 487.7, 532.4, 577.2, 621.9, 667.1)
REFERENCE_ROWS = (
    "RNBAKABNR", ".........", ".C.....C.", "P.P.P.P.P", ".........",
    ".........", "p.p.p.p.p", ".c.....c.", ".........", "rnbakabnr",
)
OPENING_BOARD = tuple(tuple(reversed(row)) for row in reversed(REFERENCE_ROWS))
PIECE_NAMES = dict(zip("RNBAKCPrnbakcp", "车马相仕帅炮兵车马象士将炮卒"))
PIECES = "RNBAKCP"
MAX_COUNTS = {"K": 1, "A": 2, "B": 2, "N": 2, "R": 2, "C": 2, "P": 5}
PATCH_SIZE = 42
PATCH_CENTER = PATCH_SIZE // 2
FACE_RING = tuple(y * PATCH_SIZE + x for y, x in product(range(PATCH_SIZE), repeat=2)
                  if 13 ** 2 <= (x - PATCH_CENTER) ** 2 + (y - PATCH_CENTER) ** 2 <= 17 ** 2)
OUTSIDE_RING = tuple(y * PATCH_SIZE + x for y, x in product(range(PATCH_SIZE), repeat=2)
                     if 20 ** 2 <= (x - PATCH_CENTER) ** 2 + (y - PATCH_CENTER) ** 2 <= 23 ** 2)
HINT_CENTER = tuple(y * PATCH_SIZE + x for y, x in product(range(PATCH_SIZE), repeat=2)
                    if (x - PATCH_CENTER) ** 2 + (y - PATCH_CENTER) ** 2 <= 10 ** 2)
MIN_FACE = 0.42
GLYPH = tuple(y * PATCH_SIZE + x for y, x in product(range(PATCH_SIZE), repeat=2)
              if (x - PATCH_CENTER) ** 2 + (y - PATCH_CENTER) ** 2 <= 16 ** 2)
GLYPH_BITS = tuple(1 << index for index in range(len(GLYPH)))
Square = tuple[int, int]
Point = tuple[float, float]
Board = tuple[tuple[str, ...], ...]


@dataclass(frozen=True)
class Geometry:
    corners: tuple[Point, Point, Point, Point] = tuple(
        (x / REFERENCE_SIZE[0], y / REFERENCE_SIZE[1]) for x, y in REFERENCE_CORNERS
    )

    def center(self, square: Square, size: tuple[int, int]) -> Point:
        row, col = square
        left_top, right_top, left_bottom, right_bottom = self.corners
        across = col / 8
        down = (ROW_HEIGHTS[row] - ROW_HEIGHTS[0]) / (ROW_HEIGHTS[-1] - ROW_HEIGHTS[0])
        dimensions = []
        for axis, length in enumerate(size):
            top = left_top[axis] + across * (right_top[axis] - left_top[axis])
            bottom = left_bottom[axis] + across * (right_bottom[axis] - left_bottom[axis])
            dimensions.append((top + down * (bottom - top)) * length)
        return dimensions[0], dimensions[1]

    def scale(self, row: int, size: tuple[int, int]) -> float:
        left, _ = self.center((row, 0), size)
        right, _ = self.center((row, 8), size)
        _, top = self.center((0, 4), size)
        _, bottom = self.center((9, 4), size)
        return min((right - left) / 365, (bottom - top) / 400)


@dataclass(frozen=True)
class Recognition:
    board: Board
    uncertain: frozenset[Square]
    lifted: Square | None = None
    hints: frozenset[Square] = frozenset()

    @property
    def selecting(self) -> bool:
        return bool(self.hints) or self.lifted is not None

    def matches(self, board: Board, required: set[Square], lifted_square: Square | None = None) -> bool:
        return (len(self.uncertain) <= 2 and self.uncertain.isdisjoint(required)
                and all(piece == board[row][col] or (row, col) in self.uncertain
                        or ((row, col) == lifted_square and piece == ".")
                        for row, line in enumerate(self.board) for col, piece in enumerate(line)))


def _patch(image: Image.Image, center: Point, scale: float) -> Image.Image:
    x, y = center
    half = PATCH_SIZE * scale / 2
    # Align output pixel 21 with the intersection in the source image.
    offset = scale / 2
    return image.transform(
        (PATCH_SIZE, PATCH_SIZE), Image.Transform.EXTENT,
        (x - half - offset, y - half - offset, x + half - offset, y + half - offset),
        Image.Resampling.BICUBIC,
    )


def _ink(pixels, red: bool) -> tuple[int, int]:
    mask = 0
    for bit, index in zip(GLYPH_BITS, GLYPH):
        r, g, _ = pixels[index]
        is_ink = (g < 124 and r - g > 43) if red else (g < 105 and r - g < 57)
        if is_ink:
            mask |= bit
    return mask, mask.bit_count()


def _color(pixels) -> bool:
    red_ink = sum(pixels[index][0] - pixels[index][1] > 43 and pixels[index][1] < 124
                  for index in GLYPH)
    return red_ink > 0.12 * len(GLYPH)


def _face_fraction(pixels, indices=FACE_RING) -> float:
    # A piece has a bright gold face around its glyph. Grid lines and move
    # markers occupy only a small part of this outer band.
    return sum(g >= 120 and r - b > 30 and g - b > 12
               for r, g, b in (pixels[index] for index in indices)) / len(indices)


def _pixels(patch: Image.Image):
    return patch.get_flattened_data()


def _has_hint(pixels) -> bool:
    # Legal-destination dots are centered on intersections. The game's
    # larger glow around a piece can overlap several neighboring patches.
    return sum(g > 150 and g - max(r, b) > 50
               for r, g, b in (pixels[index] for index in HINT_CENTER)) >= 30


class Recognizer:
    def __init__(self, reference: Path):
        self.templates = {piece: [] for piece in PIECE_NAMES}
        with Image.open(reference) as source:
            image = source.convert("RGB")
        geometry = Geometry()
        for row, line in enumerate(REFERENCE_ROWS):
            for col, piece in enumerate(line):
                if piece == ".":
                    continue
                x, y = geometry.center((row, col), image.size)
                scale = geometry.scale(row, image.size)
                for dx, dy, factor in product(range(-2, 3), range(-2, 3), (0.94, 1, 1.06)):
                    patch = _patch(image, (x + dx, y + dy), scale * factor)
                    self.templates[piece].append(_ink(_pixels(patch), piece.isupper()))

    def _match(self, pixels):
        red = _color(pixels)
        mask, count = _ink(pixels, red)
        if count < 85:
            return 0.0, 0.0, "."
        candidates = []
        for piece in PIECES if red else PIECES.lower():
            score = max(2 * (mask & template).bit_count() / (count + size)
                        for template, size in self.templates[piece])
            candidates.append((score, piece))
        candidates.sort(reverse=True)
        score, piece = candidates[0]
        return score, score - candidates[1][0], piece

    def _match_face(self, image: Image.Image, center: Point, scale: float):
        pixels = _pixels(_patch(image, center, scale))
        if _face_fraction(pixels) < MIN_FACE:
            return 0.0, 0.0, "."
        return self._match(pixels)

    def recognize(self, image: Image.Image, geometry: Geometry) -> Recognition:
        image = image.convert("RGB")
        board = [["."] * 9 for _ in range(10)]
        uncertain = set()
        lifts = []
        hints = set()
        for row in range(10):
            scale = geometry.scale(row, image.size)
            if scale < 0.48:
                raise ValueError("棋盘画面太小。请放大 scrcpy 窗口，或重新校准棋盘。")
            for col in range(9):
                square = row, col
                center = geometry.center(square, image.size)
                pixels = _pixels(_patch(image, center, scale))
                if _has_hint(pixels):
                    hints.add(square)
                face = _face_fraction(pixels)
                if face < 0.22:
                    continue
                score, margin, piece = self._match(pixels)
                if face >= MIN_FACE and score >= 0.65 and margin >= 0.10:
                    board[row][col] = piece
                    continue
                if score >= 0.22:
                    x, y = center
                    lifted_score, lifted_margin, lifted_piece = max(
                        self._match_face(image, (x, y - rise * scale), scale * zoom)
                        for rise, zoom in product((6, 10, 13, 16), (1.08, 1.16))
                    )
                    if lifted_score >= max(0.67, score + 0.13) and lifted_margin >= 0.10:
                        board[row][col] = lifted_piece
                        lifts.append(square)
                        continue
                if face < MIN_FACE:
                    continue
                if score >= 0.55:
                    x, y = center
                    score, margin, piece = max(
                        (score, margin, piece),
                        *(self._match_face(image, (x + dx * scale, y + dy * scale), scale)
                          for dx, dy in ((-2, 0), (2, 0), (0, -2), (0, 2))),
                    )
                rim_contrast = face - _face_fraction(pixels, OUTSIDE_RING)
                glyph_clear = score >= 0.65 and margin >= 0.10
                rim_and_glyph_clear = rim_contrast >= 0.28 and score >= 0.59 and margin >= 0.075
                if glyph_clear or rim_and_glyph_clear:
                    board[row][col] = piece
                elif score >= 0.48 and (rim_contrast >= 0.18 or margin >= 0.07):
                    board[row][col] = piece
                    uncertain.add(square)
        if len(lifts) > 1:
            uncertain.update(lifts)
        return Recognition(tuple(map(tuple, board)), frozenset(uncertain),
                           lifts[0] if len(lifts) == 1 else None, frozenset(hints))


def bottom_color(board: Board) -> bool | None:
    kings = [board[row][col] for row in range(7, 10) for col in range(3, 6)
             if board[row][col] in ("K", "k")]
    return kings[0] == "K" if len(kings) == 1 else None


def move_squares(move: str) -> tuple[Square, Square]:
    return (9 - int(move[1]), ord(move[0]) - ord("a")), (9 - int(move[3]), ord(move[2]) - ord("a"))


@dataclass(frozen=True)
class Position:
    board: Board
    red_to_move: bool
    rotated: bool

    @classmethod
    def from_opening(cls, board: Board) -> "Position | None":
        color = bottom_color(board)
        if color is None:
            return None
        opening = cls(OPENING_BOARD, True, not color)
        if board == opening.screen_board():
            return opening
        try:
            return opening.follow(board)
        except ValueError:
            return None

    @classmethod
    def from_screen(cls, board: Board, red_to_move: bool):
        red_kings = [(r, c) for r, line in enumerate(board) for c, piece in enumerate(line) if piece == "K"]
        black_kings = [(r, c) for r, line in enumerate(board) for c, piece in enumerate(line) if piece == "k"]
        if len(red_kings) != 1 or len(black_kings) != 1:
            raise ValueError("请确认棋盘上红帅、黑将各有一枚。")
        rotated = red_kings[0][0] < black_kings[0][0]
        if rotated:
            board = _rotate(board)
        position = cls(board, red_to_move, rotated)
        position.validate()
        return position

    def to_screen(self, square: Square) -> Square:
        row, col = square
        return (9 - row, 8 - col) if self.rotated else square

    def screen_board(self) -> Board:
        return _rotate(self.board) if self.rotated else self.board

    def after_move(self, source: Square, target: Square) -> "Position":
        row, col = source
        target_row, target_col = target
        piece = self.board[row][col]
        captured = self.board[target_row][target_col]
        if (piece == "." or piece.isupper() != self.red_to_move or source == target
                or (captured != "." and (captured.isupper() == self.red_to_move or captured.upper() == "K"))
                or not _can_move(self.board, source, target)):
            raise ValueError("这一步棋无法从当前局面走出。")
        board = [list(line) for line in self.board]
        board[row][col] = "."
        board[target_row][target_col] = piece
        next_position = Position(tuple(map(tuple, board)), not self.red_to_move, self.rotated)
        next_position.validate()
        return next_position

    def follow(self, screen_board: Board) -> "Position":
        board = _rotate(screen_board) if self.rotated else screen_board
        changed = [(row, col) for row, line in enumerate(board) for col, piece in enumerate(line)
                   if piece != self.board[row][col]]
        if len(changed) != 2:
            raise ValueError("棋盘变化超过一步。")
        source, target = changed
        if board[target[0]][target[1]] == ".":
            source, target = target, source
        result = self.after_move(source, target)
        if result.board != board:
            raise ValueError("棋盘变化与本回合走法不符。")
        return result

    def follow_two(self, screen_board: Board) -> "Position":
        board = _rotate(screen_board) if self.rotated else screen_board
        changed = [(row, col) for row, line in enumerate(board) for col, piece in enumerate(line)
                   if piece != self.board[row][col]]
        if 2 <= len(changed) <= 4:
            for source in changed:
                row, col = source
                piece = self.board[row][col]
                if piece == "." or piece.isupper() != self.red_to_move:
                    continue
                for target in product(range(10), range(9)):
                    try:
                        return self.after_move(source, target).follow(screen_board)
                    except ValueError:
                        continue
        raise ValueError("暂未确认两次截图之间的走法。")

    def selected_square(self, reading: Recognition) -> Square | None:
        if reading.lifted is not None or len(reading.hints) < 2:
            return reading.lifted
        targets = [self.to_screen(square) for square in reading.hints]
        matching = []
        for row, line in enumerate(self.board):
            for col, piece in enumerate(line):
                if piece == "." or piece.isupper() != self.red_to_move:
                    continue
                source = row, col
                try:
                    for target in targets:
                        self.after_move(source, target)
                except ValueError:
                    continue
                matching.append(source)
        return self.to_screen(matching[0]) if len(matching) == 1 else None

    def fen(self) -> str:
        rows = []
        for row in self.board:
            runs = []
            empty = 0
            for piece in (*row, "/"):
                if piece == ".":
                    empty += 1
                    continue
                if empty:
                    runs.append(str(empty))
                    empty = 0
                if piece != "/":
                    runs.append(piece)
            rows.append("".join(runs))
        side = "w" if self.red_to_move else "b"
        return f"{'/'.join(rows)} {side} - - 0 1"

    def validate(self):
        counts = Counter(piece for row in self.board for piece in row if piece != ".")
        kings = {}
        for row, line in enumerate(self.board):
            for col, piece in enumerate(line):
                if piece == ".":
                    continue
                kind = piece.upper()
                red = piece.isupper()
                home_row = 9 - row if red else row
                if counts[piece] > MAX_COUNTS[kind]:
                    raise ValueError(f"{'红' if red else '黑'}{PIECE_NAMES[piece]}的数量超出上限。")
                if not _valid_square(kind, home_row, col):
                    raise ValueError(f"{'红' if red else '黑'}{PIECE_NAMES[piece]}的位置不合法，请核对截图。")
                if kind == "K":
                    kings[red] = row, col
        if kings[True][1] == kings[False][1]:
            top, bottom = kings[False][0], kings[True][0]
            if all(self.board[row][kings[True][1]] == "." for row in range(top + 1, bottom)):
                raise ValueError("红帅和黑将照面，请核对棋子识别结果。")
        other_king = kings[not self.red_to_move]
        if any(piece != "." and piece.isupper() == self.red_to_move
               and _attacks(self.board, (row, col), other_king)
               for row, line in enumerate(self.board) for col, piece in enumerate(line)):
            raise ValueError("对方将帅正被将军，请核对执棋方和棋子识别结果。")


def _valid_square(kind: str, row: int, col: int) -> bool:
    if kind == "K":
        return row <= 2 and 3 <= col <= 5
    if kind == "A":
        return (row, col) in {(0, 3), (0, 5), (1, 4), (2, 3), (2, 5)}
    if kind == "B":
        return (row, col) in {(0, 2), (0, 6), (2, 0), (2, 4), (2, 8), (4, 2), (4, 6)}
    if kind == "P":
        return row >= 5 or (row >= 3 and col % 2 == 0)
    return True


def _rotate(board: Board) -> Board:
    return tuple(tuple(reversed(row)) for row in reversed(board))


def _can_move(board: Board, source: Square, target: Square) -> bool:
    row, col = source
    target_row, target_col = target
    dr, dc = target_row - row, target_col - col
    kind = board[row][col].upper()
    if kind == "K":
        return abs(dr) + abs(dc) == 1
    if kind == "A":
        return abs(dr) == abs(dc) == 1
    if kind == "B":
        return abs(dr) == abs(dc) == 2 and board[row + dr // 2][col + dc // 2] == "."
    if kind == "C" and board[target_row][target_col] == ".":
        return (dr == 0 or dc == 0) and _line_blockers(board, source, target) == 0
    return _attacks(board, source, target)


def _line_blockers(board: Board, source: Square, target: Square) -> int:
    row, col = source
    target_row, target_col = target
    if row == target_row:
        first, last = sorted((col, target_col))
        return sum(board[row][c] != "." for c in range(first + 1, last))
    first, last = sorted((row, target_row))
    return sum(board[r][col] != "." for r in range(first + 1, last))


def _attacks(board: Board, source: Square, target: Square) -> bool:
    row, col = source
    target_row, target_col = target
    piece = board[row][col]
    dr, dc = target_row - row, target_col - col
    if piece.upper() in ("R", "C") and (dr == 0 or dc == 0):
        return _line_blockers(board, source, target) == (1 if piece.upper() == "C" else 0)
    if piece.upper() == "N" and sorted((abs(dr), abs(dc))) == [1, 2]:
        return board[row + int(dr / 2)][col + int(dc / 2)] == "."
    if piece.upper() == "P":
        forward = -1 if piece.isupper() else 1
        crossed = row <= 4 if piece.isupper() else row >= 5
        return (dr == forward and dc == 0) or (crossed and dr == 0 and abs(dc) == 1)
    return False
