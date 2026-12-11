import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from time import monotonic

from board import Position


ENGINE_DIR = Path(__file__).resolve().parent / "Pikafish"
ENGINE_NAME = "Pikafish-Windows-x86-64-universal.exe"
MOVE = re.compile(r"[a-i][0-9][a-i][0-9]")
SCORE = re.compile(r"\bscore (cp|mate) (-?\d+)")
DEPTH = re.compile(r"\bdepth (\d+)")
PV_MOVE = re.compile(rf"\bpv {MOVE.pattern}(?:\s|$)")
FAST_PLAY_SCORE = 8
BRILLIANT_GAIN = 200


def _move_time_factor(kind: str, side_score: int, previous_side_score: int | None = None) -> float:
    if kind == "mate" and side_score > 0:
        return 0.0
    if kind == "cp":
        if previous_side_score is not None and side_score - previous_side_score >= BRILLIANT_GAIN:
            return 2.0
        if side_score >= FAST_PLAY_SCORE:
            return 0.5
    return 1.0


@dataclass(frozen=True)
class Analysis:
    red_score: int
    score_kind: str
    depth: int
    move: str | None

    @property
    def red_cp(self) -> int | None:
        return self.red_score if self.score_kind == "cp" else None

    def move_time_factor(self, position: Position, previous_red_score: int | None = None) -> float:
        sign = 1 if position.red_to_move else -1
        previous_side_score = None if previous_red_score is None else sign * previous_red_score
        return _move_time_factor(self.score_kind, sign * self.red_score, previous_side_score)


def analyze(position: Position, engine_dir: Path = ENGINE_DIR, milliseconds: int = 1500,
            *, adaptive_time: bool = False, previous_red_score: int | None = None) -> Analysis:
    engine_path = engine_dir / ENGINE_NAME
    if not engine_path.is_file() or not (engine_dir / "pikafish.nnue").is_file():
        raise ValueError(f"找不到 Pikafish 程序或权重文件：{engine_dir}")
    process = subprocess.Popen(
        [str(engine_path)], cwd=engine_dir, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    lines: Queue[str | None] = Queue()
    recent = []

    def read_output():
        try:
            for line in process.stdout:
                lines.put(line.strip())
        finally:
            lines.put(None)

    reader = Thread(target=read_output, daemon=True)
    reader.start()

    def send(command: str):
        try:
            process.stdin.write(command + "\n")
            process.stdin.flush()
        except OSError as error:
            raise ValueError("Pikafish 已退出，请检查程序和权重文件。") from error

    def receive(deadline: float) -> str | None:
        remaining = deadline - monotonic()
        if remaining <= 0:
            return None
        try:
            line = lines.get(timeout=remaining)
        except Empty:
            return None
        if line is None:
            diagnostic = " ".join(recent[-2:])
            raise ValueError(f"Pikafish 已退出。{diagnostic}")
        recent.append(line)
        return line

    def wait_for(expected: str):
        deadline = monotonic() + 10
        while (line := receive(deadline)) is not None:
            if line == expected:
                return
        raise ValueError("Pikafish 响应超时，请重试。")

    try:
        send("uci")
        wait_for("uciok")
        send(f"setoption name Threads value {min(4, os.cpu_count() or 1)}")
        send("setoption name Hash value 64")
        send("isready")
        wait_for("readyok")
        send(f"position fen {position.fen()}")
        previous_side_score = None
        if adaptive_time and previous_red_score is not None:
            previous_side_score = previous_red_score if position.red_to_move else -previous_red_score
        maximum_ms = milliseconds * (2 if previous_side_score is not None else 1)
        search_started = monotonic()
        send(f"go movetime {maximum_ms}")
        response_deadline = search_started + 15 + maximum_ms / 1000
        stop_at = None
        stop_sent = False
        score = None
        depth = 0
        while True:
            if stop_at is not None and monotonic() >= stop_at:
                send("stop")
                stop_at = None
                stop_sent = True
            line = receive(stop_at if stop_at is not None else response_deadline)
            if line is None:
                if stop_at is not None:
                    continue
                raise ValueError("Pikafish 响应超时，请重试。")
            if line.startswith("info ") and not line.startswith("info string "):
                match = SCORE.search(line)
                if match and "lowerbound" not in line and "upperbound" not in line:
                    score = match[1], int(match[2])
                    search_depth = DEPTH.search(line)
                    depth = int(search_depth[1]) if search_depth else 0
                    if adaptive_time and not stop_sent:
                        # UCI scores here already use the side to move's perspective.
                        budget_ms = milliseconds * _move_time_factor(*score, previous_side_score)
                        if budget_ms >= maximum_ms:
                            stop_at = None
                        elif PV_MOVE.search(line):
                            stop_at = search_started + budget_ms / 1000
            elif line.startswith("bestmove "):
                token = line.split()[1]
                move = token if MOVE.fullmatch(token) else None
                if move is None and token not in ("(none)", "none", "0000"):
                    raise ValueError(f"Pikafish 返回了无法识别的走法：{token}")
                if score is None:
                    raise ValueError("Pikafish 没有返回局势评分，请核对棋盘后重试。")
                kind, value = score
                if kind == "mate" and value == 0 and move is None:
                    kind, value = "loss", -1
                return Analysis(value if position.red_to_move else -value, kind, depth, move)
    finally:
        if process.poll() is None:
            try:
                send("quit")
                process.wait(timeout=0.5)
            except (ValueError, subprocess.TimeoutExpired):
                process.kill()
                process.wait()
        reader.join()
        process.stdin.close()
        process.stdout.close()
