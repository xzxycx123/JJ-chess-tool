import tkinter as tk
from dataclasses import dataclass, replace
from math import copysign
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from time import monotonic
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

from automation import AutoOptions, GameTracker, MovePlan
from board import Geometry, PIECE_NAMES, PIECES, Position, Recognizer, bottom_color, move_squares
from board_stream import BoardFrame, BoardStream
from engine import Analysis, analyze
from mirror import Mirror, enable_dpi_awareness, prepare_frame
from rematch import RematchButton
from settings import load_settings, save_settings


ROOT = Path(__file__).resolve().parent
REFERENCE = ROOT / "UI.png"
REMATCH_REFERENCE = ROOT / "assets" / "rematch-button.png"
BG = "#101712"
PANEL = "#18231c"
CANVAS = "#111b15"
TEXT = "#f1eee3"
MUTED = "#a4b3a8"
ACCENT = "#efd29a"
RED = "#ff9d84"
BLACK = "#b8d1c4"
LINE = "#35483b"
FONT = "Microsoft YaHei UI"
CORNER_NAMES = ("左上", "右上", "左下", "右下")
PLAY_COLORS = (None, True, False)
SCORE_BAR_LIMIT = 1000
SCORE_TRAIL_HOLD = 0.16
SCORE_TRAIL_DECAY = 0.48
SCORE_TRAIL_COLOR = "#f4c84a"


def label(parent, text="", size=11, fg=TEXT, bg=PANEL, bold=False, **options):
    style = "bold" if bold else "normal"
    return tk.Label(parent, text=text, font=(FONT, size, style), fg=fg, bg=bg,
                    justify="left", anchor="w", **options)


def button(parent, text, command, primary=False, *, pady=8):
    return tk.Button(
        parent, text=text, command=command, font=(FONT, 10, "bold"), relief="flat",
        bd=0, padx=14, pady=pady, cursor="hand2", fg=BG if primary else TEXT,
        bg=ACCENT if primary else LINE, disabledforeground="#7d8c81",
        activebackground="#ffe3aa" if primary else "#455e4d",
        activeforeground=BG if primary else TEXT,
    )


def black_score_share(result: Analysis) -> float:
    if result.score_kind == "cp":
        advantage = max(-SCORE_BAR_LIMIT, min(SCORE_BAR_LIMIT, result.red_score))
        return 0.5 - 0.45 * advantage / SCORE_BAR_LIMIT
    return 0.05 if result.red_score > 0 else 0.95


@dataclass
class RematchSession:
    button_seen: bool = False
    waiting_for_opening: bool = False


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.mirror = Mirror()
        self.recognizer = Recognizer(REFERENCE)
        self.geometry = Geometry()
        self.frame = None
        self.source = None
        self.recognition = None
        self.corrections = {}
        self.calibration = None
        self.preview = None
        self.image_transform = None
        self.arrow = None
        self.last_score = None
        self.last_score_detail = ""
        self.score_bar_share: float | None = None
        self.score_trail: tuple[float, float] | None = None
        self.score_timer = None
        self.manual_evaluation: tuple[Position, Analysis, int | None] | None = None
        self.result: Queue[tuple[Position, Analysis | Exception]] = Queue()
        self.busy = False
        self.analysis_session = None
        self.last_reported_process = None
        self.options, show_arrow = load_settings()
        self.show_arrow = tk.BooleanVar(root, show_arrow)
        self.settings_window = None
        self.settings_commit = None
        self.tracker = None
        self.rematch = None
        self.stream = None
        self.watch_timer = None
        self.move_plan = None
        self.step_ready_at = 0.0
        self.confirm_source = False
        self.preview_at = 0.0
        self.tap_revision = -1
        self.sync_window = None
        self.click_process = None
        self.clicked_at = 0.0

        root.title("象棋助手")
        root.geometry("895x700+35+55")
        root.minsize(760, 650)
        root.configure(bg=BG)
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Escape>", self.escape)
        self.build()
        self.load(REFERENCE)
        self.poll_mirror()

    def build(self):
        header = tk.Frame(self.root, bg=BG)
        header.pack(fill="x", padx=22, pady=(17, 12))
        heading = tk.Frame(header, bg=BG)
        heading.pack(side="left")
        label(heading, "象棋助手", 23, bg=BG, bold=True).pack(anchor="w")
        label(heading, "Pikafish  /  scrcpy", 10, fg=MUTED, bg=BG).pack(anchor="w", pady=(1, 0))
        actions = tk.Frame(header, bg=BG)
        actions.pack(side="right")
        self.connect_button = button(actions, "连接投屏", self.connect)
        self.connect_button.pack(side="left", padx=(0, 8))
        self.open_button = button(actions, "打开截图", self.open_image)
        self.open_button.pack(side="left", padx=(0, 8))
        self.capture_button = button(actions, "抓取并分析", self.capture, primary=True)
        self.capture_button.pack(side="left", padx=(0, 8))
        button(actions, "设置", self.open_settings).pack(side="left")

        content = tk.Frame(self.root, bg=BG)
        content.pack(expand=True, fill="both", padx=22)
        board_panel = tk.Frame(content, bg=PANEL)
        board_panel.pack(side="left", expand=True, fill="both", padx=(0, 14))
        board_header = tk.Frame(board_panel, bg=PANEL)
        board_header.pack(fill="x", padx=13, pady=11)
        self.source_label = label(board_header, "棋盘", 12, bold=True)
        self.source_label.pack(side="left")
        self.calibrate_button = button(board_header, "校准棋盘", self.calibrate)
        self.calibrate_button.pack(side="right")
        self.player_label = label(board_header, "", 10, fg=MUTED)
        self.player_label.pack(side="right", padx=10)
        self.canvas = tk.Canvas(board_panel, bg=CANVAS, highlightthickness=0, width=1, height=1)
        self.canvas.pack(expand=True, fill="both", padx=10)
        self.canvas.bind("<Configure>", self.draw)
        self.canvas.bind("<Button-1>", self.board_click)
        self.canvas.bind("<Button-3>", self.board_click)
        self.board_hint = label(board_panel, "点击交点可修正识别结果", 9, fg=MUTED)
        self.board_hint.pack(fill="x", padx=13, pady=8)

        sidebar = tk.Frame(content, bg=PANEL, width=302)
        sidebar.pack(side="right", fill="y")
        sidebar.pack_propagate(False)
        inner = tk.Frame(sidebar, bg=PANEL)
        inner.pack(expand=True, fill="both", padx=18, pady=10)
        label(inner, "当前执棋方", 11, fg=MUTED).pack(fill="x")
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("Side.TCombobox", padding=5, fieldbackground=CANVAS,
                        background=LINE, foreground=TEXT, selectbackground=CANVAS,
                        selectforeground=TEXT, arrowcolor=TEXT, bordercolor=LINE)
        style.map("Side.TCombobox", fieldbackground=[("readonly", CANVAS)],
                  foreground=[("readonly", TEXT)], selectforeground=[("readonly", TEXT)])
        self.side = ttk.Combobox(inner, values=("红方", "黑方"), state="readonly",
                                 style="Side.TCombobox", font=(FONT, 11))
        self.side.current(0)
        self.side.pack(fill="x", pady=(4, 7))
        self.side.bind("<<ComboboxSelected>>", self.change_side)
        self.analyze_button = button(inner, "分析当前棋盘", self.start_analysis, primary=True, pady=5)
        self.analyze_button.pack(fill="x")
        auto_actions = tk.Frame(inner, bg=PANEL)
        auto_actions.pack(fill="x", pady=(5, 0))
        self.auto_button = button(auto_actions, "开始自动", self.toggle_automatic, pady=5)
        self.auto_button.pack(side="left", fill="x", expand=True)
        self.sync_button = button(auto_actions, "同步局面", self.open_sync, pady=5)
        self.sync_button.pack(side="right", padx=(7, 0))
        self.one_click_button = button(inner, "一键游戏", self.toggle_one_click, primary=True, pady=5)
        self.one_click_button.pack(fill="x", pady=(5, 0))
        tk.Frame(inner, bg=LINE, height=1).pack(fill="x", pady=7)

        label(inner, "局势评分", 14, bold=True).pack(fill="x")
        scores = tk.Frame(inner, bg=PANEL)
        scores.pack(fill="x", pady=(6, 4))
        self.score_labels = []
        for index, (color, anchor) in enumerate(((BLACK, "w"), (RED, "e"))):
            value = label(scores, "", 12, fg=color, bold=True)
            value.configure(anchor=anchor)
            value.grid(row=0, column=index, sticky="ew")
            scores.columnconfigure(index, weight=1, uniform="score")
            self.score_labels.append(value)
        self.score_bar = tk.Canvas(inner, bg=PANEL, height=19, highlightthickness=0)
        self.score_bar.pack(fill="x")
        self.score_bar.bind("<Configure>", self.draw_score_bar)
        self.score_detail = label(inner, "", 9, fg=MUTED, wraplength=260)
        self.score_detail.pack(fill="x", pady=(4, 0))
        tk.Frame(inner, bg=LINE, height=1).pack(fill="x", pady=8)

        label(inner, "推荐走法", 14, bold=True).pack(fill="x")
        self.move_label = label(inner, "", 21, fg=ACCENT, bold=True, wraplength=260)
        self.move_label.pack(fill="x", pady=(5, 2))
        self.move_detail = label(inner, "", 10, fg=MUTED, wraplength=260)
        self.move_detail.pack(fill="x")

        footer = tk.Frame(self.root, bg=BG)
        footer.pack(fill="x", padx=22, pady=(9, 13))
        self.status = label(footer, "", 10, bg=BG, wraplength=620)
        self.status.pack(side="left", fill="x", expand=True)
        self.mirror_status = label(footer, "投屏未连接", 9, bg=BG, fg=MUTED)
        self.mirror_status.pack(side="right", padx=(10, 0))

    def set_status(self, text, error=False):
        self.status.configure(text=text, fg=RED if error else TEXT)

    def persist_settings(self, options, parent):
        try:
            save_settings(options, self.show_arrow.get())
        except OSError as error:
            messagebox.showerror("设置", f"保存设置失败。{error}", parent=parent)
            return False
        return True

    def open_settings(self):
        if self.settings_window is not None and self.settings_window.winfo_exists():
            self.settings_window.lift()
            self.settings_window.focus_set()
            return
        window = tk.Toplevel(self.root, bg=PANEL)
        self.settings_window = window
        window.title("设置")
        window.transient(self.root)
        window.resizable(False, False)
        panel = tk.Frame(window, bg=PANEL)
        panel.pack(fill="both", padx=18, pady=16)

        def update_arrow():
            if not self.persist_settings(self.options, window):
                self.show_arrow.set(not self.show_arrow.get())
            self.draw()

        tk.Checkbutton(
            panel, text="显示推荐箭头", variable=self.show_arrow, command=update_arrow,
            font=(FONT, 11), bg=PANEL, fg=TEXT, selectcolor=CANVAS,
            activebackground=PANEL, activeforeground=TEXT, highlightthickness=0,
        ).pack(anchor="w", pady=(0, 12))
        label(panel, "自动模式", 11, fg=MUTED).pack(fill="x")
        mode = ttk.Combobox(panel, values=("自动分析", "自动游戏"), state="readonly",
                            style="Side.TCombobox", font=(FONT, 11))
        mode.current(int(self.options.play))
        mode.pack(fill="x", pady=(5, 12))
        label(panel, "自动执棋方", 11, fg=MUTED).pack(fill="x")
        side = ttk.Combobox(panel, values=("屏幕下方（自动识别）", "红方", "黑方"), state="readonly",
                            style="Side.TCombobox", font=(FONT, 11))
        side.current(PLAY_COLORS.index(self.options.play_red))
        side.pack(fill="x", pady=(5, 12))
        intervals = (
            ("抬子前思考（秒）", self.options.minimum, self.options.maximum),
            ("抬子后思考（秒）", self.options.hold_minimum, self.options.hold_maximum),
        )
        entries = []
        for caption, low, high in intervals:
            label(panel, caption, 11, fg=MUTED).pack(fill="x")
            row = tk.Frame(panel, bg=PANEL)
            row.pack(fill="x", pady=(5, 12))
            for index, delay in enumerate((low, high)):
                if index:
                    label(row, " 至 ", 10, fg=MUTED).pack(side="left")
                entry = tk.Entry(row, width=10, font=(FONT, 11), bg=CANVAS, fg=TEXT,
                                 disabledbackground=LINE, insertbackground=TEXT, relief="flat")
                entry.insert(0, f"{delay:g}")
                entry.pack(side="left", ipady=5)
                entries.append(entry)
        hesitate = tk.BooleanVar(window, self.options.hesitate)
        hesitate_button = tk.Checkbutton(
            panel, text="犹豫一下（每手约 20%）", variable=hesitate,
            font=(FONT, 10), bg=PANEL, fg=TEXT, selectcolor=CANVAS,
            activebackground=PANEL, activeforeground=TEXT, highlightthickness=0,
        )
        hesitate_button.pack(anchor="w", pady=(0, 10))

        def update_mode(event=None):
            playing = mode.current() == 1
            side.configure(state="readonly" if playing else "disabled")
            hesitate_button.configure(state="normal" if playing else "disabled")
            for entry in entries:
                entry.configure(state="normal" if playing else "disabled")

        def save(start=False):
            playing = mode.current() == 1
            try:
                delays = tuple(float(entry.get()) for entry in entries)
                options = AutoOptions(playing, PLAY_COLORS[side.current()], *delays, hesitate.get())
            except ValueError:
                messagebox.showerror("设置", "请输入有效的反应时间区间。下限至少为 0 秒，且不能超过上限。",
                                     parent=window)
                return False
            if not self.persist_settings(options, window):
                return False
            if self.tracker is not None and options != self.options:
                self.stop_automatic("自动模式已停止。")
            self.options = options
            self.settings_window = None
            self.settings_commit = None
            window.destroy()
            if start and self.tracker is None:
                self.toggle_automatic()
            return True

        def stop():
            if save() and self.tracker is not None:
                self.stop_automatic("自动模式已停止。")

        def close_settings(event):
            save()
            return "break"

        label(panel, "copyright 2026 xzxycx | MIT License", 9, fg=MUTED).pack(fill="x", pady=(0, 12))
        actions = tk.Frame(panel, bg=PANEL)
        actions.pack(fill="x")
        if self.tracker is not None:
            button(actions, "停止自动", stop, primary=True).pack(side="left")
        else:
            button(actions, "开始自动", lambda: save(start=True), primary=True).pack(side="left")
        button(actions, "保存", save).pack(side="right")
        mode.bind("<<ComboboxSelected>>", update_mode)
        self.settings_commit = save
        window.protocol("WM_DELETE_WINDOW", save)
        window.bind("<Escape>", close_settings)
        update_mode()

    def open_image(self):
        path = filedialog.askopenfilename(
            title="打开象棋截图", filetypes=[("图像", "*.png *.jpg *.jpeg *.bmp *.webp"), ("全部文件", "*.*")]
        )
        if path:
            self.load(Path(path))

    def load(self, path: Path):
        try:
            with Image.open(path) as image:
                frame = prepare_frame(image)
            title = "示例棋盘" if path.resolve() == REFERENCE else "截图棋盘"
            self.set_frame(frame, path.resolve(), title)
        except (OSError, ValueError) as error:
            self.set_status(f"打开截图失败。{error}", error=True)

    def set_frame(self, image, source, title):
        if self.source != source or self.aspect_changed(image):
            self.geometry = Geometry()
            self.manual_evaluation = None
            self.reset_score_animation()
        self.frame = image
        self.source = source
        self.source_label.configure(text=title)
        self.calibration = None
        self.read_board()

    def aspect_changed(self, image):
        return self.frame and abs(image.width / image.height - self.frame.width / self.frame.height) > 0.06

    def read_board(self):
        self.corrections.clear()
        self.recognition = None
        self.player_label.configure(text="")
        self.clear_analysis()
        try:
            self.recognition = self.recognizer.recognize(self.frame, self.geometry)
        except ValueError as error:
            self.set_status(str(error), error=True)
            return
        self.report_reading()

    def report_reading(self):
        remaining = self.recognition.uncertain - self.corrections.keys()
        board = self.corrected_board()
        pieces = [piece for line in board for piece in line]
        self.update_player(board, remaining)
        if remaining:
            self.set_status(f"有 {len(remaining)} 个交点需要确认，点击黄色圈修正后即可分析。")
        elif pieces.count("K") != 1 or pieces.count("k") != 1:
            self.set_status("未找到完整的棋盘。请确认画面、校准交点，或修正红帅和黑将。", error=True)
        else:
            self.set_status("棋盘已识别。请确认当前执棋方。")
        self.draw()

    def corrected_board(self):
        return tuple(tuple(self.corrections.get((row, col), piece) for col, piece in enumerate(line))
                     for row, line in enumerate(self.recognition.board))

    def update_player(self, board, uncertain):
        confirmed = not any(row >= 7 and 3 <= col <= 5 for row, col in uncertain)
        self.show_player("下方", bottom_color(board) if confirmed else None)

    def show_player(self, label, color):
        text = "" if color is None else f"{label} {'红方' if color else '黑方'}"
        self.player_label.configure(text=text, fg=RED if color else BLACK)

    def connect(self):
        try:
            self.mirror.start()
        except (OSError, ValueError) as error:
            self.set_status(str(error), error=True)

    def poll_mirror(self):
        self.poll_click()
        if self.mirror.window():
            text = "投屏已连接"
        elif self.mirror.running:
            text = "正在连接投屏…"
        else:
            text = "投屏未连接"
            message = self.mirror.problem() if self.mirror.process else ""
            if self.tracker is not None:
                self.stop_automatic("投屏已断开，自动模式已停止。", error=True)
            if message and self.last_reported_process is not self.mirror.process:
                self.last_reported_process = self.mirror.process
                self.set_status(message, error=self.mirror.process.returncode != 0)
        self.mirror_status.configure(text=text)
        self.update_controls()
        self.root.after(300, self.poll_mirror)

    def update_controls(self):
        automatic = self.tracker is not None
        blocked = self.busy or self.calibration is not None or automatic
        mirror_available = bool(self.mirror.window())
        self.connect_button.configure(state="disabled" if self.busy or self.mirror.running else "normal")
        self.open_button.configure(state="disabled" if blocked else "normal")
        self.capture_button.configure(state="normal" if not blocked and mirror_available else "disabled")
        self.calibrate_button.configure(state="disabled" if self.busy or automatic or self.frame is None else "normal")
        self.analyze_button.configure(state="disabled" if blocked or self.recognition is None else "normal")
        can_start = not blocked and mirror_available and self.click_process is None
        one_click = self.rematch is not None
        regular = automatic and not one_click
        self.auto_button.configure(text="停止自动" if regular else "开始自动",
                                   state="normal" if regular or can_start else "disabled")
        self.one_click_button.configure(text="停止一键游戏" if one_click else "一键游戏",
                                        state="normal" if one_click or can_start else "disabled")
        self.sync_button.configure(state="normal" if automatic and self.click_process is None else "disabled")
        current = "disabled" if blocked else "readonly"
        if self.side.cget("state") != current:
            self.side.configure(state=current)

    def capture(self):
        try:
            frame = self.mirror.capture()
            self.set_frame(frame, self.mirror.process, "投屏棋盘")
        except (OSError, ValueError) as error:
            self.set_status(str(error), error=True)
            return
        self.start_analysis()

    def toggle_automatic(self):
        self.toggle_game_mode()

    def toggle_one_click(self):
        self.toggle_game_mode(one_click=True)

    def toggle_game_mode(self, *, one_click=False):
        if self.tracker is not None:
            self.stop_automatic("自动模式已停止。")
            return
        if self.busy or self.click_process is not None or self.calibration is not None:
            self.set_status("请等待当前操作完成，再启动自动模式。")
            return
        if not self.mirror.window():
            self.set_status("请先连接投屏，并在手机上打开棋盘。", error=True)
            return
        options = replace(self.options, play=True, play_red=None) if one_click else self.options
        if options.play and (not self.mirror.serial or not self.mirror.texture):
            self.set_status("投屏还未就绪，请等手机画面出现后重试。", error=True)
            return
        find_rematch = None
        if one_click:
            try:
                find_rematch = RematchButton(REMATCH_REFERENCE).find
            except OSError:
                self.set_status("无法加载「再来一局」按钮图样。", error=True)
                return
        self.rematch = RematchSession() if one_click else None
        self.tracker = GameTracker(options, None if one_click else self.side.current() == 0)
        if self.source != self.mirror.process:
            self.geometry = Geometry()
        self.stream = BoardStream(self.mirror.capture, self.recognizer.recognize, self.geometry, find_rematch)
        self.tap_revision = -1
        self.manual_evaluation = None
        self.reset_score_animation()
        self.show_player("我方", None)
        self.clear_analysis()
        self.update_controls()
        self.set_status("正在读取实时棋盘。")
        self.watch_board()

    def stop_automatic(self, text, error=False):
        if self.watch_timer is not None:
            self.root.after_cancel(self.watch_timer)
            self.watch_timer = None
        if self.stream is not None:
            self.stream.close()
            self.stream = None
        self.close_sync()
        self.cancel_reaction()
        self.tracker = None
        self.rematch = None
        self.update_controls()
        self.set_status(text, error=error)
        self.draw()

    def cancel_reaction(self):
        self.move_plan = None

    def open_sync(self):
        if self.tracker is None or self.click_process is not None or self.sync_window is not None:
            return
        self.cancel_reaction()
        window = tk.Toplevel(self.root, bg=PANEL)
        self.sync_window = window
        window.title("同步局面")
        window.transient(self.root)
        window.resizable(False, False)
        panel = tk.Frame(window, bg=PANEL)
        panel.pack(fill="both", padx=18, pady=16)
        label(panel, "当前轮到哪一方走棋？", 12, bold=True).pack(anchor="w", pady=(0, 12))
        button(panel, "红方", lambda: self.sync_board(True)).pack(side="left", padx=(0, 7))
        button(panel, "黑方", lambda: self.sync_board(False)).pack(side="left", padx=(0, 7))
        button(panel, "取消", self.close_sync).pack(side="left")
        window.protocol("WM_DELETE_WINDOW", self.close_sync)
        window.bind("<Escape>", lambda event: self.close_sync())

    def close_sync(self):
        if self.sync_window is not None:
            self.sync_window.destroy()
            self.sync_window = None

    def sync_board(self, red_to_move):
        self.close_sync()
        if self.tracker is None:
            return
        self.tracker = GameTracker(self.tracker.options, red_to_move, detect_opening=False)
        self.tap_revision = -1
        self.side.current(0 if red_to_move else 1)
        self.reset_score_animation()
        self.show_player("我方", None)
        self.clear_analysis()
        self.set_status("正在重新确认当前棋盘。")
        self.confirm_source = False

    def watch_board(self):
        self.watch_timer = None
        self.poll_click()
        tracker = self.tracker
        if tracker is None:
            return
        self.watch_timer = self.root.after(35, self.watch_board)
        sample = self.stream.take()
        if sample is None:
            return
        if isinstance(sample, Exception):
            if self.rematch is not None:
                self.rematch.button_seen = False
            tracker.observe(None)
            self.clear_analysis(redraw=False)
            self.set_status(f"{sample} 正在等待投屏恢复。", error=True)
            self.refresh_live_preview()
            return
        if tracker.position is not None and (self.source != self.mirror.process or self.aspect_changed(sample.image)):
            self.stop_automatic("投屏画面尺寸或设备已变化，请确认棋盘后重新启动。", error=True)
            return
        if self.sync_window is not None:
            if self.rematch is not None:
                self.rematch.button_seen = False
            self.frame = sample.image
            self.refresh_live_preview()
            return
        if self.rematch is not None:
            if sample.rematch_point is not None:
                self.observe_rematch(tracker, sample)
                self.refresh_live_preview()
                return
            self.rematch.button_seen = False
            if self.rematch.waiting_for_opening and (
                    self.click_process is not None or sample.captured_at <= self.clicked_at):
                return
        if sample.reading is None:
            return
        self.observe_live_board(tracker, sample)
        if self.tracker is tracker:
            self.advance_step(sample)
            self.refresh_live_preview()

    def observe_rematch(self, tracker, sample: BoardFrame):
        rematch = self.rematch
        confirmed = rematch.button_seen
        fresh = monotonic() - sample.captured_at <= 0.5
        rematch.button_seen = fresh
        tracker.observe(None)
        self.cancel_reaction()
        self.frame = sample.image
        self.source = self.mirror.process
        self.recognition = None
        self.source_label.configure(text="结算画面")
        self.show_player("我方", None)
        self.clear_analysis(redraw=False)
        if rematch.waiting_for_opening:
            self.set_status("已点击「再来一局」，正在等待新棋局。")
            return
        self.set_status("本局已结束，正在确认「再来一局」按钮。")
        if not confirmed or not fresh or self.click_process is not None:
            return
        try:
            self.click_process = self.mirror.tap(sample.image, sample.rematch_point)
        except (OSError, ValueError) as error:
            self.stop_automatic(str(error), error=True)
            return
        self.clicked_at = monotonic()
        self.tap_revision = sample.revision
        self.tracker = GameTracker(tracker.options, None)
        self.reset_score_animation()
        rematch.waiting_for_opening = True
        self.set_status("已点击「再来一局」，正在等待新棋局。")

    def observe_live_board(self, tracker, sample: BoardFrame):
        image, reading = sample.image, sample.reading
        self.frame = image
        self.source = self.mirror.process
        self.source_label.configure(text="实时棋盘")
        self.recognition = reading
        self.corrections.clear()
        if not tracker.options.play:
            self.update_player(reading.board, reading.uncertain)
        previous = tracker.position
        observed = self.observed_board(tracker, reading)
        try:
            position = tracker.observe(observed)
        except ValueError as error:
            tracker.observe(None)
            self.clear_analysis(redraw=False)
            self.set_status(f"{error} 正在继续识图。也可点击「同步局面」。")
            return
        if tracker.expected is not None:
            text = ("仍在识图，等待确认落点。" if monotonic() - self.clicked_at > 6
                    else "已点击落点，等待棋盘确认。")
            self.set_status(text)
            return
        if position is None:
            self.clear_analysis(redraw=False)
            if self.move_plan is None:
                if self.rematch is not None and self.rematch.waiting_for_opening:
                    self.set_status("已点击「再来一局」，正在等待新棋局。")
                elif self.rematch is not None and tracker.position is None:
                    self.set_status("正在等待标准开局。对局已开始时可点击「同步局面」。")
                elif reading.lifted is not None:
                    self.set_status("棋子已抬起，等待落子。")
                else:
                    self.set_status("正在确认棋盘。" if not reading.uncertain else "识图有疑点，等待清晰的棋盘。")
        elif position != previous:
            self.cancel_reaction()
            if self.rematch is not None:
                self.rematch.waiting_for_opening = False
            if tracker.options.play:
                self.show_player("我方", tracker.play_red)
            self.side.current(0 if position.red_to_move else 1)
            self.clear_analysis(redraw=False)
        if position is None:
            return
        if tracker.analysis is not None:
            self.apply_live_analysis(tracker, position, tracker.analysis)
        elif not self.busy:
            self.submit_analysis(position, tracker)

    def refresh_live_preview(self):
        now = monotonic()
        if now - self.preview_at >= 0.2:
            self.preview_at = now
            self.draw()

    def observed_board(self, tracker, reading):
        if not reading.uncertain:
            return reading.board
        if tracker.expected is not None:
            old = tracker.position.screen_board()
            expected = tracker.expected.screen_board()
            changed = {(row, col) for row, line in enumerate(expected) for col, piece in enumerate(line)
                       if piece != old[row][col]}
            if reading.matches(expected, changed):
                return expected
        if tracker.position is not None and tracker.expected is None:
            confirmed = tracker.position.screen_board()
            if reading.matches(confirmed, set()):
                return confirmed
        return None

    def brilliant_baseline(self, tracker: GameTracker | None) -> int | None:
        return tracker.previous_red_score if self.rematch is not None and tracker is not None else None

    def schedule_move(self, position, result):
        tracker = self.tracker
        if not result.move:
            if self.rematch is None:
                self.stop_automatic("当前一方无合法走法，自动模式已停止。")
            else:
                self.cancel_reaction()
                self.set_status("本局已结束，正在寻找「再来一局」。")
            return
        if (not tracker.can_play(position) or self.move_plan is not None
                or self.click_process is not None or self.sync_window is not None):
            return
        try:
            self.move_plan = MovePlan.create(
                position, result.move, tracker.options,
                time_factor=result.move_time_factor(position, self.brilliant_baseline(tracker)),
            )
        except ValueError as error:
            self.stop_automatic(str(error), error=True)
            return
        self.schedule_step()

    def schedule_step(self):
        plan = self.move_plan
        step = plan.steps[0]
        self.confirm_source = step.action == "land" and step.delay > 0
        if self.confirm_source:
            self.step_ready_at = monotonic()
            self.set_status("等待画面确认抬子。")
        else:
            self.delay_step(plan)

    def delay_step(self, plan):
        step = plan.steps[0]
        actions = {"decoy": "试抬", "select": "抬推荐棋子", "cancel": "取消试抬", "land": "落子"}
        action = actions[step.action]
        self.set_status(f"思考 {step.delay:.3g} 秒后{action}。" if step.delay else f"正在{action}。")
        self.confirm_source = False
        self.step_ready_at = monotonic() + step.delay

    def advance_step(self, sample: BoardFrame):
        plan = self.move_plan
        tracker = self.tracker
        if plan is None or self.click_process is not None or tracker.position != plan.position:
            return
        if sample.captured_at < self.step_ready_at or monotonic() - sample.captured_at > 0.5:
            return
        if sample.revision <= self.tap_revision:
            if sample.captured_at - self.step_ready_at > 0.5:
                self.set_status("等待投屏画面更新。")
            return
        step = plan.steps[0]
        image, reading = sample.image, sample.reading
        selected = plan.position.selected_square(reading)
        board = plan.position.screen_board()
        if selected is not None:
            row, col = selected
            piece = board[row][col]
            if piece == "." or piece.isupper() != plan.position.red_to_move:
                selected = None
        board_matches = reading.matches(board, {step.square}, lifted_square=selected)
        if board_matches and self.use_current_selection(plan, step, reading, selected):
            return
        if step.action in ("select", "decoy"):
            selection_matches = True
        else:
            selection_matches = selected == step.selected
        if not board_matches or not selection_matches:
            self.recheck_selection(plan, step, reading, selected, board_matches, sample.captured_at)
            return
        if self.confirm_source:
            self.delay_step(plan)
            return
        try:
            point = self.geometry.center(step.square, image.size)
            self.click_process = self.mirror.tap(image, point)
        except (OSError, ValueError) as error:
            self.stop_automatic(str(error), error=True)
            return
        self.clicked_at = monotonic()
        self.tap_revision = sample.revision
        plan.steps.popleft()
        if not plan.steps:
            tracker.expected = plan.expected
            self.cancel_reaction()
            self.clear_analysis()
            self.set_status("已点击落点，等待棋盘确认。")

    def use_current_selection(self, plan, step, reading, selected):
        if step.action == "decoy" and selected is not None:
            plan.decoy = selected
        elif step.action == "select" and selected is not None and selected != step.square:
            plan.decoy = selected
            return False
        elif not ((step.action == "select" and selected == step.square)
                  or (step.action == "cancel" and not reading.selecting)):
            return False
        plan.steps.popleft()
        self.schedule_step()
        return True

    def recheck_selection(self, plan, step, reading, selected, board_matches, captured_at):
        if (step.action == "land" and board_matches and captured_at - self.step_ready_at >= 1.2
                and (not reading.selecting or (plan.decoy is not None and selected == plan.decoy))
                and plan.recover_selection(selected)):
            self.schedule_step()
            return
        if not board_matches:
            self.set_status("当前棋盘未确认，继续识图。")
        elif selected is not None:
            self.set_status("正在确认选中的棋子，暂缓落子。")
        else:
            self.set_status("暂未找到抬起的棋子，继续识图。")

    def poll_click(self):
        process = self.click_process
        if process is None:
            return
        if process.poll() is None:
            if monotonic() - self.clicked_at <= 6:
                return
            process.kill()
        _, errors = process.communicate()
        self.click_process = None
        if process.returncode and self.tracker is not None:
            detail = errors.strip().splitlines()
            self.stop_automatic(f"自动走子失败。{detail[-1] if detail else '请检查手机和投屏连接。'}", error=True)
        elif self.move_plan is not None:
            self.schedule_step()

    def escape(self, event):
        if self.tracker is not None:
            self.stop_automatic("自动模式已停止。")
        else:
            self.cancel_calibration()

    def calibrate(self):
        if self.calibration is not None:
            self.cancel_calibration()
            return
        self.calibration = []
        self.calibrate_button.configure(text="取消校准")
        self.draw()
        self.update_controls()

    def cancel_calibration(self):
        if self.calibration is None:
            return
        self.calibration = None
        self.calibrate_button.configure(text="校准棋盘")
        self.draw()
        self.update_controls()

    def board_click(self, event):
        if self.busy or self.tracker is not None or not self.image_transform:
            return
        x_offset, y_offset, scale_x, scale_y, bounds = self.image_transform
        x = (event.x - x_offset) / scale_x + bounds[0]
        y = (event.y - y_offset) / scale_y + bounds[1]
        if not (bounds[0] <= x < bounds[2] and bounds[1] <= y < bounds[3]):
            return
        if self.calibration is not None:
            if event.num == 1:
                self.add_calibration_point(x, y)
            return
        if self.recognition is None:
            return
        squares = ((row, col) for row in range(10) for col in range(9))

        def distance(square):
            cx, cy = self.geometry.center(square, self.frame.size)
            return (x - cx) ** 2 + (y - cy) ** 2

        square = min(squares, key=distance)
        if distance(square) <= (24 * self.geometry.scale(square[0], self.frame.size)) ** 2:
            self.piece_menu(event, square)

    def add_calibration_point(self, x, y):
        width, height = self.frame.size
        self.calibration.append((x / width, y / height))
        if len(self.calibration) < 4:
            self.draw()
            return
        top_left, top_right, bottom_left, bottom_right = self.calibration
        geometry = Geometry(tuple(self.calibration))
        self.cancel_calibration()
        if (min(top_right[0] - top_left[0], bottom_right[0] - bottom_left[0]) < 0.20
                or min(bottom_left[1] - top_left[1], bottom_right[1] - top_right[1]) < 0.20):
            self.set_status("校准点的顺序或范围有误。请按左上、右上、左下、右下重新点击。", error=True)
            return
        self.geometry = geometry
        self.read_board()

    def piece_menu(self, event, square):
        menu = tk.Menu(self.root, tearoff=False)
        menu.add_command(label="空位", command=lambda: self.correct(square, "."))
        for side, pieces in (("红方", PIECES), ("黑方", PIECES.lower())):
            options = tk.Menu(menu, tearoff=False)
            for piece in pieces:
                options.add_command(label=PIECE_NAMES[piece], command=lambda p=piece: self.correct(square, p))
            menu.add_cascade(label=side, menu=options)
        if square in self.corrections:
            menu.add_separator()
            menu.add_command(label="恢复识别结果", command=lambda: self.correct(square, None))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def correct(self, square, piece):
        if piece is None:
            self.corrections.pop(square, None)
        else:
            self.corrections[square] = piece
        self.clear_analysis()
        self.report_reading()

    def draw(self, event=None):
        self.canvas.delete("all")
        if self.frame is None:
            return
        width, height = self.frame.size
        if self.calibration is None:
            corners = [self.geometry.center(square, self.frame.size)
                       for square in ((0, 0), (0, 8), (9, 0), (9, 8))]
            margin = max(20, int(26 * self.geometry.scale(0, self.frame.size)))
            bounds = (max(0, int(min(x for x, _ in corners)) - margin),
                      max(0, int(min(y for _, y in corners)) - margin),
                      min(width, int(max(x for x, _ in corners)) + margin),
                      min(height, int(max(y for _, y in corners)) + margin))
            hint = "正在连续识别投屏棋盘" if self.tracker else "点击交点可修正识别结果"
            self.board_hint.configure(text=hint)
        else:
            bounds = (0, 0, width, height)
            self.board_hint.configure(text=f"校准棋盘 · 请点击{CORNER_NAMES[len(self.calibration)]}角交点")
        crop = self.frame.crop(bounds)
        canvas_width, canvas_height = self.canvas.winfo_width(), self.canvas.winfo_height()
        scale = min((canvas_width - 10) / crop.width, (canvas_height - 10) / crop.height)
        if scale <= 0:
            return
        preview_size = max(1, round(crop.width * scale)), max(1, round(crop.height * scale))
        preview = crop.resize(preview_size, Image.Resampling.LANCZOS)
        self.preview = ImageTk.PhotoImage(preview)
        x_offset = (canvas_width - preview.width) // 2
        y_offset = (canvas_height - preview.height) // 2
        self.canvas.create_image(x_offset, y_offset, anchor="nw", image=self.preview)
        scale_x, scale_y = preview.width / crop.width, preview.height / crop.height
        self.image_transform = x_offset, y_offset, scale_x, scale_y, bounds

        def coords(point):
            x, y = point
            return x_offset + (x - bounds[0]) * scale_x, y_offset + (y - bounds[1]) * scale_y

        if self.calibration is not None:
            for x, y in self.calibration:
                self.mark(*coords((x * width, y * height)), radius=6, color=ACCENT)
            return
        if self.recognition:
            for square in self.recognition.uncertain - self.corrections.keys():
                self.mark(*coords(self.geometry.center(square, self.frame.size)), radius=11, color="#ffe273")
            for square, piece in self.corrections.items():
                x, y = coords(self.geometry.center(square, self.frame.size))
                self.mark(x, y, radius=11, color=ACCENT, fill=CANVAS)
                color = RED if piece.isupper() else BLACK
                self.canvas.create_text(x, y, text=PIECE_NAMES.get(piece, "空"), fill=color, font=(FONT, 9, "bold"))
        if self.arrow and self.show_arrow.get():
            start, finish = (coords(self.geometry.center(square, self.frame.size)) for square in self.arrow)
            self.mark(*start, radius=11, color=ACCENT)
            self.canvas.create_line(*start, *finish, width=8, fill=BG, arrow="last", arrowshape=(16, 18, 8))
            self.canvas.create_line(*start, *finish, width=4, fill=ACCENT, arrow="last", arrowshape=(14, 16, 6))

    def mark(self, x, y, radius, color, fill=""):
        self.canvas.create_oval(x - radius, y - radius, x + radius, y + radius,
                                width=2, outline=color, fill=fill)

    def change_side(self, event):
        self.clear_analysis()
        if self.recognition:
            self.report_reading()

    def clear_analysis(self, redraw=True):
        self.arrow = None
        if self.last_score is not None:
            self.score_detail.configure(text=f"上次分析 · {self.last_score_detail}")
        self.move_label.configure(text="")
        self.move_detail.configure(text="")
        if redraw:
            self.draw()

    def start_analysis(self):
        if self.busy or self.tracker is not None or self.recognition is None or self.calibration is not None:
            return
        if self.recognition.uncertain - self.corrections.keys():
            self.report_reading()
            return
        try:
            position = Position.from_screen(self.corrected_board(), self.side.current() == 0)
        except ValueError as error:
            self.set_status(str(error), error=True)
            return
        self.submit_analysis(position)

    def submit_analysis(self, position, tracker=None):
        self.clear_analysis()
        self.busy = True
        self.analysis_session = tracker
        self.update_controls()
        self.set_status("Pikafish 正在分析…")
        adaptive_time = tracker is not None and tracker.can_play(position)
        baseline = self.brilliant_baseline(tracker) if adaptive_time else None
        Thread(target=self.run_analysis, args=(position, adaptive_time, baseline), daemon=True).start()
        self.root.after(75, self.check_analysis)

    def run_analysis(self, position, adaptive_time: bool, previous_red_score: int | None):
        try:
            result = analyze(position, adaptive_time=adaptive_time, previous_red_score=previous_red_score)
        except (ValueError, OSError) as error:
            result = error
        self.result.put((position, result))

    def check_analysis(self):
        try:
            position, result = self.result.get_nowait()
        except Empty:
            self.root.after(75, self.check_analysis)
            return
        self.busy = False
        tracker = self.analysis_session
        self.analysis_session = None
        self.update_controls()
        if tracker is not None:
            if self.tracker is not tracker:
                return
            if tracker.position is not position:
                if tracker.previous_position is position and isinstance(result, Analysis):
                    tracker.previous_red_score = result.red_cp
                return
        if isinstance(result, Exception):
            if tracker is None:
                self.set_status(str(result), error=True)
            else:
                self.stop_automatic(str(result), error=True)
            return
        if tracker is None:
            self.show_manual_analysis(position, result)
            return
        tracker.analysis = result
        if tracker.last_reading == position.screen_board():
            self.apply_live_analysis(tracker, position, result)

    def apply_live_analysis(self, tracker: GameTracker, position: Position, result: Analysis):
        can_play = tracker.can_play(position)
        if self.arrow is None:
            brilliant = (can_play and result.move is not None
                         and result.move_time_factor(position, self.brilliant_baseline(tracker)) == 2)
            self.show_analysis(position, result, tracker.previous_red_score, brilliant=brilliant)
        if not can_play and result.move:
            self.set_status("等待对方走棋。" if tracker.options.play else "自动分析已更新。")
        self.schedule_move(position, result)

    def show_manual_analysis(self, position: Position, result: Analysis):
        previous_red_score = None
        if self.manual_evaluation is not None:
            last_position, last_result, last_baseline = self.manual_evaluation
            if last_position == position:
                previous_red_score = last_baseline
            else:
                try:
                    if last_position.follow(position.screen_board()) == position:
                        previous_red_score = last_result.red_cp
                except ValueError:
                    pass
        self.manual_evaluation = position, result, previous_red_score
        self.show_analysis(position, result, previous_red_score)

    def show_analysis(self, position: Position, result: Analysis,
                      previous_red_score: int | None = None, *, brilliant: bool = False):
        depth = f" · 深度 {result.depth}" if result.depth else ""
        if result.score_kind == "cp":
            scores = [f"{value:+d}" if value else "0"
                      for value in (result.red_score, -result.red_score)]
            detail = f"Pikafish 局势分（cp）{depth}"
            if previous_red_score is not None:
                change = result.red_score - previous_red_score
                detail += (f"\n较上一步 · 红方 {change:+d} · 黑方 {-change:+d}"
                           if change else "\n较上一步 · 持平（0 cp）")
            if brilliant:
                detail += "\n神之一手 · 思考 ×2"
        else:
            scores = ["胜势", "败势"] if result.red_score > 0 else ["败势", "胜势"]
            winner = "红方" if result.red_score > 0 else "黑方"
            detail = (f"{winner}胜" if result.score_kind == "loss"
                      else f"预计{winner} {abs(result.red_score)} 步成杀")
            detail += depth
        for display, side, score in zip(self.score_labels, ("黑方", "红方"), reversed(scores)):
            display.configure(text=f"{side} {score}")
        self.last_score = result
        self.last_score_detail = detail
        self.score_detail.configure(text=detail)
        share = black_score_share(result)
        if self.score_bar_share is not None and share != self.score_bar_share:
            self.score_trail = self.score_bar_share, monotonic()
        self.score_bar_share = share
        self.draw_score_bar()
        if result.move:
            source, target = move_squares(result.move)
            piece = position.board[source[0]][source[1]]
            self.arrow = position.to_screen(source), position.to_screen(target)
            side = "红" if position.red_to_move else "黑"
            self.move_label.configure(text=f"{result.move[:2]} → {result.move[2:]}")
            self.move_detail.configure(text=f"{side}{PIECE_NAMES.get(piece, '方')}")
        else:
            self.move_label.configure(text="无合法走法")
        self.draw()
        self.set_status("分析完成。")

    def reset_score_animation(self):
        self.score_bar_share = None
        self.score_trail = None
        if self.score_timer is not None:
            self.root.after_cancel(self.score_timer)
            self.score_timer = None
        self.draw_score_bar()

    def tick_score_bar(self):
        self.score_timer = None
        self.draw_score_bar()

    def draw_score_bar(self, event=None):
        canvas = self.score_bar
        canvas.delete("all")
        result = self.last_score
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if result is None or width < 3 or height < 3:
            return
        black_share = black_score_share(result)
        divider = round(width * black_share)
        canvas.create_rectangle(0, 0, width, height, fill="#ee252b", width=0)
        canvas.create_rectangle(0, 0, divider, height, fill="#080a0a", width=0)
        if self.score_trail is not None:
            old_share, started_at = self.score_trail
            progress = max(0, (monotonic() - started_at - SCORE_TRAIL_HOLD) / SCORE_TRAIL_DECAY)
            if progress >= 1:
                self.score_trail = None
            else:
                loss = width * (old_share - black_share)
                visible_loss = copysign(max(2, abs(loss)), loss)
                tail = max(0, min(width, round(divider + visible_loss * (1 - progress) ** 2)))
                if tail != divider:
                    left, right = sorted((divider, tail))
                    canvas.create_rectangle(left, 0, right, height, fill=SCORE_TRAIL_COLOR, width=0)
                if self.score_timer is None:
                    self.score_timer = self.root.after(16, self.tick_score_bar)
        canvas.create_rectangle(0, 0, width - 1, height - 1, outline=LINE)

    def close(self):
        if self.settings_commit is not None:
            self.settings_commit()
        try:
            if self.tracker:
                self.stop_automatic("自动模式已停止。")
            self.mirror.close()
        finally:
            self.root.destroy()


def main():
    enable_dpi_awareness()
    root = tk.Tk()
    try:
        App(root)
    except (OSError, ValueError) as error:
        messagebox.showerror("象棋助手", str(error), parent=root)
        root.destroy()
        return
    root.mainloop()


if __name__ == "__main__":
    main()
