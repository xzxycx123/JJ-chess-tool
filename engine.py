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


@dataclass(frozen=True)
class Analysis:
    red_score: int
    score_kind: str
    depth: int
    move: str | None


def analyze(position: Position, engine_dir: Path = ENGINE_DIR, milliseconds: int = 1500) -> Analysis:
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

    def receive(timeout: float):
        deadline = monotonic() + timeout
        while True:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise ValueError("Pikafish 响应超时，请重试。")
            try:
                line = lines.get(timeout=remaining)
            except Empty as error:
                raise ValueError("Pikafish 响应超时，请重试。") from error
            if line is None:
                diagnostic = " ".join(recent[-2:])
                raise ValueError(f"Pikafish 已退出。{diagnostic}")
            recent.append(line)
            yield line

    try:
        send("uci")
        for line in receive(10):
            if line == "uciok":
                break
        send(f"setoption name Threads value {min(4, os.cpu_count() or 1)}")
        send("setoption name Hash value 64")
        send("isready")
        for line in receive(10):
            if line == "readyok":
                break
        send(f"position fen {position.fen()}")
        send(f"go movetime {milliseconds}")
        score = None
        depth = 0
        for line in receive(15 + milliseconds / 1000):
            if line.startswith("info ") and not line.startswith("info string "):
                match = SCORE.search(line)
                if match and "lowerbound" not in line and "upperbound" not in line:
                    score = match[1], int(match[2])
                    search_depth = DEPTH.search(line)
                    depth = int(search_depth[1]) if search_depth else 0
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
