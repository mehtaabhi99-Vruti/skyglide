"""
SkyGlide v1.0 — Fast Desktop Computer-Use Agent for Google Gemini Free Tier
Engineered for Windows 10/11 (.exe ready via PyInstaller) with:
- Action Batching (up to 6 steps per API call)
- Free-Tier RPM Pacing + Exponential Backoff on HTTP 429
- Dual Modes: Act (full mouse/keyboard/drag/app-launch) & Guide (visual overlays)
- Live Batch Log HUD Overlay (top-right)
- Multi-Monitor Detection & Accurate Virtual-Desktop Coordinate Mapping
- Push-to-Talk Voice Commands (native Gemini audio transcription via sounddevice)
- Persistent Config & Task History / 1-Click Replay (%APPDATA%\SkyGlide\config.json)
- System Tray Mode + Global Hotkeys (Ctrl+Shift+Space to toggle, 2x Esc to abort)
- Zero-Disk-Cache Operation (all screenshots & audio processed strictly in RAM)
"""

import io
import json
import os
import subprocess
import sys
import threading
import time
import wave
import webbrowser
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any, Dict, List, Literal, Optional, Tuple

import mss
import pyautogui
from PIL import Image
from pydantic import BaseModel, Field
from google import genai
from google.genai import types

# Optional libraries (graceful fallback if unavailable)
try:
    from pynput import keyboard as pynput_kb
    HAS_PYNPUT = True
except Exception:
    HAS_PYNPUT = False

try:
    import sounddevice as sd
    HAS_AUDIO = True
except Exception:
    HAS_AUDIO = False

try:
    import pystray
    HAS_TRAY = True
except Exception:
    HAS_TRAY = False


# ==============================================================================
# Windows High-DPI Fix (ensures pixel-accurate clicks on 125%/150% scaled displays)
# ==============================================================================
if sys.platform == "win32":
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # Per-monitor DPI aware
    except Exception:
        try:
            import ctypes
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


# PyAutoGUI speed & emergency corner abort (slam mouse to top-left corner)
pyautogui.PAUSE = 0.06
pyautogui.FAILSAFE = True

APP_NAME = "SkyGlide"
APP_VERSION = "1.0"

# Current Google AI Studio Free Tier models & safe minimum pacing intervals (seconds)
MODEL_CONFIG: Dict[str, Dict[str, Any]] = {
    "gemini-3.5-flash-lite": {"min_gap": 4.2, "rpm_limit": 15, "label": "Fastest (~15 RPM Free)"},
    "gemini-helium":         {"min_gap": 6.5, "rpm_limit": 10, "label": "Smartest Fast (Free)"},
    "gemini-4-hydrogen":     {"min_gap": 6.5, "rpm_limit": 10, "label": "Gemini 4 Fast (Free)"},
    "gemini-3.8-flash":      {"min_gap": 6.5, "rpm_limit": 10, "label": "Dense UI Flash (Free)"},
}

# Safe direct-launch aliases so the agent skips slow Start-menu clicking
SAFE_APPS: Dict[str, str] = {
    "notepad": "notepad.exe",
    "calc": "calc.exe",
    "calculator": "calc.exe",
    "paint": "mspaint.exe",
    "explorer": "explorer.exe",
    "chrome": "chrome",
    "edge": "msedge",
    "msedge": "msedge",
    "firefox": "firefox",
    "excel": "excel",
    "word": "winword",
    "powerpoint": "powerpnt",
    "outlook": "outlook",
    "vscode": "code",
    "settings": "ms-settings:",
    "taskmgr": "taskmgr.exe",
}

RISKY_APPS = {"cmd", "cmd.exe", "powershell", "powershell.exe", "regedit", "diskpart", "format"}

SYSTEM_PROMPT = """You are SkyGlide, a fast desktop computer-use agent inspired by OpenAI Skydive.
You see the user's selected monitor screen on a normalized 0-1000 coordinate grid:
- (0, 0) is top-left of the selected monitor; (1000, 1000) is bottom-right.
- Ignore the dark floating "SkyGlide" command bar at the bottom and the small "SkyGlide Batch Log" card at top-right.

CRITICAL FREE-TIER SPEED RULES:
1. BATCH ACTIONS: Whenever predictable and safe, return 2 to 6 sequential steps in ONE response
   (example: click search bar -> type query -> hotkey ["enter"] -> wait 1.5).
2. FAST LAUNCHING: To open a website use action="open_url" with text="https://...".
   To open a common Windows app (chrome, edge, notepad, calc, excel, word, explorer, settings)
   use action="open_app" with text="chrome" (saves 2-3 API calls vs clicking Start menu!).
3. Stop the batch whenever the UI layout will change unpredictably (new page load, popup dialog).
4. MODE = "act": Use click, double_click, right_click, move, drag, type, hotkey, scroll,
   open_app, open_url, wait, done. For drag, provide start (x, y) and end (x2, y2).
5. MODE = "guide": NEVER perform mouse clicks, typing, or app launches.
   ONLY return "annotate" steps with exact (x, y) coordinates and concise labels showing
   where the user should click/type next, then set task_complete=true.
6. SAFETY: Always set requires_confirmation=true before deleting files, sending emails/messages,
   submitting payments/orders, modifying system settings, or running terminal commands.
7. Set task_complete=true and fill user_message as soon as the user's goal is achieved.
"""


# ==============================================================================
# Pydantic Schema for Structured Batched Actions
# ==============================================================================
class ActionStep(BaseModel):
    action: Literal[
        "click", "double_click", "right_click", "move", "drag",
        "type", "hotkey", "scroll", "open_app", "open_url",
        "wait", "annotate", "done"
    ]
    x: int = Field(default=0, description="Start/target normalized X (0-1000)")
    y: int = Field(default=0, description="Start/target normalized Y (0-1000)")
    x2: int = Field(default=0, description="End normalized X for drag (0-1000)")
    y2: int = Field(default=0, description="End normalized Y for drag (0-1000)")
    text: str = Field(default="", description="Text to type, URL, app name, or annotation label")
    keys: List[str] = Field(default_factory=list, description="Hotkey list e.g. ['ctrl', 'c'] or ['enter']")
    scroll_amount: int = Field(default=0, description="Positive scrolls up, negative scrolls down")
    seconds: float = Field(default=0.8, description="Wait duration in seconds")
    label: str = Field(default="", description="Short human-readable description for HUD log")
    requires_confirmation: bool = Field(default=False, description="True for irreversible or risky steps")


class ActionPlan(BaseModel):
    thought: str = Field(description="Concise 1-sentence plan")
    steps: List[ActionStep] = Field(description="1 to 6 sequential actions")
    task_complete: bool = Field(default=False)
    user_message: str = Field(default="", description="Short completion summary for the user")


# ==============================================================================
# Utilities: Resource Paths, Persistent Config, Screen Capture, Rate Limiting
# ==============================================================================
def resource_path(relative_name: str) -> Path:
    """Resolve resource path both in dev mode and inside PyInstaller --onefile .exe."""
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return Path(base) / relative_name
    return Path(__file__).resolve().parent / relative_name


def get_config_path() -> Path:
    if sys.platform == "win32":
        root_dir = Path(os.environ.get("APPDATA", Path.home())) / APP_NAME
    else:
        root_dir = Path.home() / ".config" / APP_NAME.lower()
    root_dir.mkdir(parents=True, exist_ok=True)
    return root_dir / "config.json"


def load_config() -> Dict[str, Any]:
    path = get_config_path()
    default: Dict[str, Any] = {
        "api_key": os.environ.get("GEMINI_API_KEY", ""),
        "save_key": True,
        "model": "gemini-3.5-flash-lite",
        "mode": "act",
        "monitor_idx": 1,
        "show_hud": True,
        "history": [],
    }
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            default.update(data)
        except Exception:
            pass
    return default


def save_config(cfg: Dict[str, Any]) -> None:
    path = get_config_path()
    to_save = dict(cfg)
    if not to_save.get("save_key", True):
        to_save["api_key"] = ""
    try:
        path.write_text(json.dumps(to_save, indent=2), encoding="utf-8")
    except Exception:
        pass


class RateLimiter:
    """Respects Google Free Tier RPM windows with clean pacing and live RPM tracking."""
    def __init__(self):
        self.last_call = 0.0
        self.timestamps: List[float] = []

    def wait_if_needed(self, model: str, stop_event: threading.Event, status_cb):
        min_gap = MODEL_CONFIG.get(model, {}).get("min_gap", 5.0)
        elapsed = time.time() - self.last_call
        if elapsed < min_gap:
            wait_s = min_gap - elapsed
            status_cb(f"Free-tier pacing: waiting {wait_s:.1f}s...")
            end_t = time.time() + wait_s
            while time.time() < end_t:
                if stop_event.is_set():
                    return
                time.sleep(0.08)

    def record_call(self):
        now = time.time()
        self.last_call = now
        self.timestamps = [t for t in self.timestamps if now - t < 60.0]
        self.timestamps.append(now)

    def recent_rpm(self) -> int:
        now = time.time()
        self.timestamps = [t for t in self.timestamps if now - t < 60.0]
        return len(self.timestamps)


def list_monitors() -> List[Dict[str, Any]]:
    """Returns metadata for all physical monitors (index 1..N in mss)."""
    monitors = []
    with mss.mss() as sct:
        for idx, mon in enumerate(sct.monitors[1:], start=1):
            monitors.append({
                "index": idx,
                "left": mon["left"],
                "top": mon["top"],
                "width": mon["width"],
                "height": mon["height"],
                "label": f"Mon {idx} ({mon['width']}x{mon['height']})",
            })
    return monitors or [{"index": 1, "left": 0, "top": 0, "width": 1920, "height": 1080, "label": "Mon 1"}]


def capture_monitor_jpeg(monitor_idx: int = 1, max_width: int = 1024, quality: int = 65) -> Tuple[bytes, Dict[str, int]]:
    """Captures selected monitor directly into RAM as a compact JPEG (~45-65 KB)."""
    with mss.mss() as sct:
        idx = monitor_idx if 1 <= monitor_idx < len(sct.monitors) else 1
        mon = sct.monitors[idx]
        raw = sct.grab(mon)
        img = Image.frombytes("RGB", raw.size, raw.rgb)

    if img.width > max_width:
        ratio = max_width / float(img.width)
        img = img.resize((max_width, int(img.height * ratio)), Image.Resampling.BILINEAR)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue(), {"left": mon["left"], "top": mon["top"], "width": mon["width"], "height": mon["height"]}


def norm_to_monitor_px(x: int, y: int, mon: Dict[str, int]) -> Tuple[int, int]:
    """Maps 0-1000 normalized coordinates accurately to any primary or secondary monitor."""
    cx = max(0, min(1000, x))
    cy = max(0, min(1000, y))
    px = mon["left"] + int((cx / 1000.0) * mon["width"])
    py = mon["top"] + int((cy / 1000.0) * mon["height"])
    px = max(mon["left"] + 2, min(mon["left"] + mon["width"] - 2, px))
    py = max(mon["top"] + 2, min(mon["top"] + mon["height"] - 2, py))
    return px, py


# ==============================================================================
# Live Batch Log HUD (Top-Right Floating Overlay Card)
# ==============================================================================
class BatchLogHUD:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.win: Optional[tk.Toplevel] = None
        self.title_var = tk.StringVar(value="SkyGlide Batch Log")
        self.footer_var = tk.StringVar(value="Saved 0 API calls via Action Batching")
        self.steps_frame: Optional[tk.Frame] = None
        self.visible = False

    def _ensure_window(self, mon: Dict[str, int]):
        if self.win and self.win.winfo_exists():
            return
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        try:
            win.attributes("-alpha", 0.92)
        except Exception:
            pass
        win.configure(bg="#1E293B")

        card = tk.Frame(win, bg="#0F172A", padx=12, pady=10, highlightbackground="#334155", highlightthickness=1)
        card.pack(fill="both", expand=True)

        header = tk.Frame(card, bg="#0F172A")
        header.pack(fill="x")
        tk.Label(header, textvariable=self.title_var, fg="#F8FAFC", bg="#0F172A", font=("Segoe UI", 9, "bold")).pack(side="left")
        tk.Button(header, text="✕", command=self.hide, bg="#0F172A", fg="#94A3B8", relief="flat", bd=0, cursor="hand2").pack(side="right")

        self.steps_frame = tk.Frame(card, bg="#0F172A")
        self.steps_frame.pack(fill="x", pady=(6, 6))

        tk.Frame(card, bg="#334155", height=1).pack(fill="x", pady=(2, 5))
        tk.Label(card, textvariable=self.footer_var, fg="#34D399", bg="#0F172A", anchor="w", font=("Segoe UI", 8)).pack(fill="x")

        width = 290
        x_pos = mon["left"] + mon["width"] - width - 22
        y_pos = mon["top"] + 22
        win.geometry(f"{width}x200+{x_pos}+{y_pos}")
        self.win = win
        self.visible = True

    def update_steps(self, mon: Dict[str, int], turn: int, max_turns: int, items: List[Tuple[str, str]], saved_calls: int):
        """items: list of (label, state) where state in {'done', 'active', 'next'}"""
        def _render():
            self._ensure_window(mon)
            if not self.win or not self.win.winfo_exists() or not self.steps_frame:
                return
            self.title_var.set(f"SkyGlide Batch Log (Turn {turn}/{max_turns})")
            self.footer_var.set(f"Saved {saved_calls} API calls via Action Batching")

            for child in self.steps_frame.winfo_children():
                child.destroy()

            for idx, (label, state) in enumerate(items, start=1):
                row = tk.Frame(self.steps_frame, bg="#0F172A")
                row.pack(fill="x", pady=1)
                short = (label[:28] + "…") if len(label) > 29 else label
                tk.Label(row, text=f"{idx}. {short}", fg="#E2E8F0" if state != "next" else "#94A3B8", bg="#0F172A", font=("Segoe UI", 8)).pack(side="left")

                if state == "done":
                    badge, color = "✓", "#34D399"
                elif state == "active":
                    badge, color = "[Active]", "#FBBF24"
                else:
                    badge, color = "[Next]", "#64748B"
                tk.Label(row, text=badge, fg=color, bg="#0F172A", font=("Segoe UI", 8, "bold")).pack(side="right")

            self.win.update_idletasks()
            req_h = max(120, self.win.winfo_reqheight())
            x_pos = mon["left"] + mon["width"] - 312
            y_pos = mon["top"] + 22
            self.win.geometry(f"290x{req_h}+{x_pos}+{y_pos}")
            self.win.deiconify()

        self.root.after(0, _render)

    def hide(self):
        def _do_hide():
            if self.win and self.win.winfo_exists():
                self.win.withdraw()
            self.visible = False
        self.root.after(0, _do_hide)


# ==============================================================================
# Main SkyGlide Desktop Application
# ==============================================================================
class SkyGlideApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.cfg = load_config()
        self.monitors = list_monitors()

        self.root.title(f"{APP_NAME} v{APP_VERSION} — Computer-Use Agent (Gemini Free Tier)")
        self.root.attributes("-topmost", True)
        self.root.configure(bg="#0F172A")
        self.root.resizable(False, False)

        # Window icon
        ico = resource_path("skyglide.ico")
        if ico.exists() and sys.platform == "win32":
            try:
                self.root.iconbitmap(str(ico))
            except Exception:
                pass

        self.stop_event = threading.Event()
        self.running = False
        self.recording_voice = False
        self.voice_frames: List[Any] = []
        self.voice_stream = None

        self.rate_limiter = RateLimiter()
        self.hud = BatchLogHUD(self.root)
        self.overlay_windows: List[tk.Toplevel] = []
        self.last_esc_time = 0.0
        self.tray_icon = None

        self._build_ui()
        self._position_bottom_center()
        self._start_global_hotkeys()
        self._setup_tray()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close_request)

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _build_ui(self):
        bg = "#0F172A"
        field_bg = "#1E293B"
        fg = "#F8FAFC"
        muted = "#94A3B8"

        # Row 1: API Key | Model | Monitor | Mode | HUD | RPM
        row1 = tk.Frame(self.root, bg=bg)
        row1.pack(fill="x", padx=10, pady=(9, 4))

        tk.Label(row1, text="API Key:", fg=muted, bg=bg, font=("Segoe UI", 8)).pack(side="left")
        self.api_var = tk.StringVar(value=self.cfg.get("api_key", ""))
        self.api_entry = tk.Entry(
            row1, textvariable=self.api_var, show="•", width=18,
            bg=field_bg, fg=fg, insertbackground="white", relief="flat", font=("Segoe UI", 9)
        )
        self.api_entry.pack(side="left", padx=(4, 4), ipady=2)

        self.save_key_var = tk.BooleanVar(value=bool(self.cfg.get("save_key", True)))
        tk.Checkbutton(
            row1, text="Save", variable=self.save_key_var, command=self._persist_settings,
            bg=bg, fg=muted, selectcolor=field_bg, activebackground=bg, font=("Segoe UI", 8)
        ).pack(side="left", padx=(0, 6))

        self.model_var = tk.StringVar(value=self.cfg.get("model", "gemini-3.5-flash-lite"))
        model_cb = ttk.Combobox(
            row1, textvariable=self.model_var, values=list(MODEL_CONFIG.keys()),
            state="normal", width=21
        )
        model_cb.pack(side="left", padx=(0, 6))
        model_cb.bind("<<ComboboxSelected>>", lambda _e: self._on_model_or_setting_change())

        mon_labels = [m["label"] for m in self.monitors]
        saved_mon = int(self.cfg.get("monitor_idx", 1))
        default_mon_label = mon_labels[saved_mon - 1] if 1 <= saved_mon <= len(mon_labels) else mon_labels[0]
        self.monitor_var = tk.StringVar(value=default_mon_label)
        mon_cb = ttk.Combobox(row1, textvariable=self.monitor_var, values=mon_labels, state="readonly", width=16)
        mon_cb.pack(side="left", padx=(0, 6))
        mon_cb.bind("<<ComboboxSelected>>", lambda _e: self._persist_settings())

        self.mode_var = tk.StringVar(value=self.cfg.get("mode", "act"))
        tk.Radiobutton(
            row1, text="Act", variable=self.mode_var, value="act", command=self._persist_settings,
            bg=bg, fg="#34D399", selectcolor=field_bg, activebackground=bg, font=("Segoe UI", 8, "bold")
        ).pack(side="left")
        tk.Radiobutton(
            row1, text="Guide", variable=self.mode_var, value="guide", command=self._persist_settings,
            bg=bg, fg="#38BDF8", selectcolor=field_bg, activebackground=bg, font=("Segoe UI", 8, "bold")
        ).pack(side="left", padx=(2, 6))

        self.hud_var = tk.BooleanVar(value=bool(self.cfg.get("show_hud", True)))
        tk.Checkbutton(
            row1, text="HUD", variable=self.hud_var, command=self._persist_settings,
            bg=bg, fg="#CBD5E1", selectcolor=field_bg, activebackground=bg, font=("Segoe UI", 8)
        ).pack(side="left", padx=(0, 8))

        self.rpm_label = tk.Label(row1, text="RPM: 0/15", fg="#FBBF24", bg=bg, font=("Segoe UI", 8, "bold"))
        self.rpm_label.pack(side="right")

        # Row 2: Prompt Input + History + Voice Mic + Run + Stop
        row2 = tk.Frame(self.root, bg=bg)
        row2.pack(fill="x", padx=10, pady=4)

        self.prompt_var = tk.StringVar()
        self.prompt_entry = tk.Entry(
            row2, textvariable=self.prompt_var, width=58,
            bg=field_bg, fg="#FFFFFF", insertbackground="white",
            font=("Segoe UI", 10), relief="flat"
        )
        self.prompt_entry.pack(side="left", padx=(0, 6), ipady=5)
        self.prompt_entry.bind("<Return>", lambda _e: self.start_task())

        self.hist_btn = tk.Button(
            row2, text="⏱", command=self._open_history_menu,
            bg="#334155", fg="white", relief="flat", padx=8, pady=4,
            font=("Segoe UI", 9), cursor="hand2"
        )
        self.hist_btn.pack(side="left", padx=(0, 4))

        self.mic_btn = tk.Button(
            row2, text="🎙 Mic", command=self.toggle_voice_input,
            bg="#0E7490", fg="white", relief="flat", padx=9, pady=4,
            font=("Segoe UI", 9, "bold"), cursor="hand2"
        )
        self.mic_btn.pack(side="left", padx=(0, 4))

        self.run_btn = tk.Button(
            row2, text="Run", command=self.start_task,
            bg="#2563EB", fg="white", relief="flat", padx=14, pady=4,
            font=("Segoe UI", 9, "bold"), cursor="hand2"
        )
        self.run_btn.pack(side="left", padx=(0, 4))

        self.stop_btn = tk.Button(
            row2, text="Stop [2x Esc]", command=self.stop_task,
            bg="#DC2626", fg="white", relief="flat", padx=10, pady=4,
            font=("Segoe UI", 9, "bold"), cursor="hand2"
        )
        self.stop_btn.pack(side="left")

        # Row 3: Status Line + Shortcut hint
        row3 = tk.Frame(self.root, bg=bg)
        row3.pack(fill="x", padx=10, pady=(2, 8))

        self.status_var = tk.StringVar(
            value="Ready. Ctrl+Shift+Space to toggle bar • 2x Esc or top-left corner to abort."
        )
        tk.Label(row3, textvariable=self.status_var, fg="#CBD5E1", bg=bg, anchor="w", font=("Segoe UI", 8)).pack(side="left", fill="x", expand=True)

        if HAS_TRAY:
            tk.Button(
                row3, text="Minimize to Tray", command=self._minimize_to_tray,
                bg=bg, fg="#64748B", relief="flat", bd=0, font=("Segoe UI", 8), cursor="hand2"
            ).pack(side="right")

        self._update_rpm_badge()

    def _position_bottom_center(self):
        self.root.update_idletasks()
        w = self.root.winfo_width()
        h = self.root.winfo_height()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        self.root.geometry(f"+{(sw - w) // 2}+{sh - h - 64}")

    def _selected_monitor_index(self) -> int:
        label = self.monitor_var.get()
        for m in self.monitors:
            if m["label"] == label:
                return m["index"]
        return 1

    def _persist_settings(self):
        self.cfg["api_key"] = self.api_var.get().strip()
        self.cfg["save_key"] = bool(self.save_key_var.get())
        self.cfg["model"] = self.model_var.get().strip()
        self.cfg["mode"] = self.mode_var.get()
        self.cfg["monitor_idx"] = self._selected_monitor_index()
        self.cfg["show_hud"] = bool(self.hud_var.get())
        save_config(self.cfg)

    def _on_model_or_setting_change(self):
        self._persist_settings()
        self._update_rpm_badge()

    def _update_rpm_badge(self):
        model = self.model_var.get().strip()
        limit = MODEL_CONFIG.get(model, {}).get("rpm_limit", 15)
        used = self.rate_limiter.recent_rpm()
        color = "#FBBF24" if used < limit - 2 else "#F87171"
        self.root.after(0, lambda: self.rpm_label.config(text=f"RPM: {used}/{limit}", fg=color))

    def set_status(self, text: str):
        self.root.after(0, lambda: self.status_var.set(text[:125]))
        self._update_rpm_badge()

    # ------------------------------------------------------------------
    # History Menu (Quick Replay)
    # ------------------------------------------------------------------
    def _add_history(self, goal: str):
        hist: List[str] = self.cfg.get("history", [])
        if goal in hist:
            hist.remove(goal)
        hist.insert(0, goal)
        self.cfg["history"] = hist[:20]
        self._persist_settings()

    def _open_history_menu(self):
        menu = tk.Menu(self.root, tearoff=0, bg="#1E293B", fg="#F8FAFC", activebackground="#2563EB")
        hist = self.cfg.get("history", [])
        if not hist:
            menu.add_command(label="(No recent tasks yet)", state="disabled")
        else:
            for item in hist[:12]:
                display = (item[:55] + "…") if len(item) > 56 else item
                menu.add_command(label=display, command=lambda g=item: self._replay_prompt(g))
            menu.add_separator()
            menu.add_command(label="Clear History", command=self._clear_history)

        x = self.hist_btn.winfo_rootx()
        y = self.hist_btn.winfo_rooty() - 10
        menu.tk_popup(x, y)

    def _replay_prompt(self, goal: str):
        self.prompt_var.set(goal)
        self.prompt_entry.focus_set()

    def _clear_history(self):
        self.cfg["history"] = []
        self._persist_settings()
        self.set_status("Task history cleared.")

    # ------------------------------------------------------------------
    # Global Hotkeys (2x Esc Abort + Ctrl+Shift+Space Toggle)
    # ------------------------------------------------------------------
    def _start_global_hotkeys(self):
        if not HAS_PYNPUT:
            return
        pressed = set()

        def on_press(key):
            pressed.add(key)
            if key == pynput_kb.Key.esc:
                now = time.time()
                if now - self.last_esc_time < 0.75:
                    self.root.after(0, self.stop_task)
                self.last_esc_time = now

            ctrl = pynput_kb.Key.ctrl_l in pressed or pynput_kb.Key.ctrl_r in pressed
            shift = pynput_kb.Key.shift in pressed or pynput_kb.Key.shift_l in pressed or pynput_kb.Key.shift_r in pressed
            if ctrl and shift and key == pynput_kb.Key.space:
                self.root.after(0, self._toggle_visibility)

        def on_release(key):
            pressed.discard(key)

        try:
            listener = pynput_kb.Listener(on_press=on_press, on_release=on_release, daemon=True)
            listener.start()
        except Exception:
            pass

    def _toggle_visibility(self):
        if self.root.state() == "withdrawn":
            self.root.deiconify()
            self.root.lift()
            self.prompt_entry.focus_force()
        else:
            self.root.withdraw()

    # ------------------------------------------------------------------
    # System Tray Support
    # ------------------------------------------------------------------
    def _setup_tray(self):
        if not HAS_TRAY:
            return

        def _run_tray():
            ico_path = resource_path("skyglide.ico")
            if ico_path.exists():
                img = Image.open(ico_path)
            else:
                img = Image.new("RGB", (64, 64), (37, 99, 235))

            menu = pystray.Menu(
                pystray.MenuItem("Show / Hide SkyGlide (Ctrl+Shift+Space)", lambda _i, _m: self.root.after(0, self._toggle_visibility)),
                pystray.MenuItem("Stop Running Task", lambda _i, _m: self.root.after(0, self.stop_task)),
                pystray.MenuItem("Exit SkyGlide", lambda _i, _m: self.root.after(0, self._quit_app)),
            )
            self.tray_icon = pystray.Icon(APP_NAME, img, f"{APP_NAME} (Gemini Free Tier)", menu)
            try:
                self.tray_icon.run()
            except Exception:
                pass

        threading.Thread(target=_run_tray, daemon=True).start()

    def _minimize_to_tray(self):
        self.root.withdraw()

    def _on_close_request(self):
        self._persist_settings()
        self._quit_app()

    def _quit_app(self):
        self.stop_event.set()
        self.clear_overlays()
        self.hud.hide()
        if self.tray_icon:
            try:
                self.tray_icon.stop()
            except Exception:
                pass
        self.root.destroy()

    # ------------------------------------------------------------------
    # Voice Command Input (Push-to-Talk -> Native Gemini Audio Transcription)
    # ------------------------------------------------------------------
    def toggle_voice_input(self):
        if not HAS_AUDIO:
            self.set_status("Voice input unavailable (sounddevice package or microphone driver missing).")
            return
        api_key = self.api_var.get().strip()
        if not api_key:
            self.set_status("Enter your Gemini API key before using voice commands.")
            return

        if not self.recording_voice:
            self.voice_frames = []
            try:
                def callback(indata, frames, time_info, status):
                    self.voice_frames.append(indata.copy())

                self.voice_stream = sd.InputStream(samplerate=16000, channels=1, dtype="int16", callback=callback)
                self.voice_stream.start()
                self.recording_voice = True
                self.mic_btn.config(text="⏹ Stop", bg="#B91C1C")
                self.set_status("Listening... Speak your command and click 'Stop' again.")
            except Exception as e:
                self.set_status(f"Mic error: {e}")
        else:
            self.recording_voice = False
            self.mic_btn.config(text="🎙 Mic", bg="#0E7490")
            try:
                if self.voice_stream:
                    self.voice_stream.stop()
                    self.voice_stream.close()
                    self.voice_stream = None
            except Exception:
                pass

            if not self.voice_frames:
                self.set_status("No audio captured.")
                return

            self.set_status("Transcribing voice command via Gemini...")
            threading.Thread(target=self._transcribe_voice, args=(api_key,), daemon=True).start()

    def _transcribe_voice(self, api_key: str):
        try:
            pcm_bytes = b"".join(chunk.tobytes() for chunk in self.voice_frames)
            wav_buf = io.BytesIO()
            with wave.open(wav_buf, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(pcm_bytes)
            wav_bytes = wav_buf.getvalue()

            client = genai.Client(api_key=api_key)
            resp = client.models.generate_content(
                model=self.model_var.get().strip() or "gemini-3.5-flash-lite",
                contents=[
                    types.Part.from_bytes(data=wav_bytes, mime_type="audio/wav"),
                    "Transcribe this spoken desktop task command cleanly in English. Return ONLY the command text.",
                ],
            )
            self.rate_limiter.record_call()
            transcript = (resp.text or "").strip().strip('"')
            if transcript:
                self.root.after(0, lambda: self.prompt_var.set(transcript))
                self.set_status(f"Voice captured: '{transcript}' — press Run or Enter.")
            else:
                self.set_status("Could not understand audio. Please try again.")
        except Exception as e:
            self.set_status(f"Voice transcription error: {e}")

    # ------------------------------------------------------------------
    # Guide Mode Visual Callout Overlays
    # ------------------------------------------------------------------
    def clear_overlays(self):
        def _clear():
            for win in list(self.overlay_windows):
                try:
                    win.destroy()
                except Exception:
                    pass
            self.overlay_windows.clear()
        self.root.after(0, _clear)

    def show_annotation(self, x: int, y: int, label: str, mon: Dict[str, int]):
        """Draws a glowing cyan Skydive-style target badge at the exact monitor coordinate."""
        px, py = norm_to_monitor_px(x, y, mon)

        def _draw():
            win = tk.Toplevel(self.root)
            win.overrideredirect(True)
            win.attributes("-topmost", True)
            win.configure(bg="#06B6D4")

            inner = tk.Frame(win, bg="#0F172A", padx=9, pady=4)
            inner.pack(padx=2, pady=2)

            tk.Label(
                inner, text=f"● {label or 'Click here'}",
                fg="#38BDF8", bg="#0F172A", font=("Segoe UI", 9, "bold")
            ).pack(side="left")

            tk.Button(
                inner, text="✕", command=win.destroy,
                bg="#0F172A", fg="#94A3B8", relief="flat", bd=0, cursor="hand2"
            ).pack(side="left", padx=(6, 0))

            win.geometry(f"+{max(mon['left'], px - 14)}+{max(mon['top'], py - 14)}")
            self.overlay_windows.append(win)
            win.after(14000, lambda: win.destroy() if win.winfo_exists() else None)

        self.root.after(0, _draw)

    # ------------------------------------------------------------------
    # Safety Confirmation Dialog
    # ------------------------------------------------------------------
    def ask_confirmation(self, summary: str) -> bool:
        result = {"approved": False}
        evt = threading.Event()

        def _prompt():
            result["approved"] = messagebox.askyesno(
                f"{APP_NAME} Safety Check",
                f"Allow SkyGlide to perform this action?\n\n{summary}",
                parent=self.root,
            )
            evt.set()

        self.root.after(0, _prompt)
        evt.wait()
        return result["approved"]

    # ------------------------------------------------------------------
    # Task Control
    # ------------------------------------------------------------------
    def start_task(self):
        if self.running:
            return
        api_key = self.api_var.get().strip()
        goal = self.prompt_var.get().strip()

        if not api_key:
            self.set_status("Please paste your Google AI Studio API key first.")
            return
        if not goal:
            self.set_status("Enter a task or use the Mic button first.")
            return

        self._persist_settings()
        self._add_history(goal)
        self.clear_overlays()
        self.stop_event.clear()
        self.running = True
        self.run_btn.config(state="disabled")

        threading.Thread(
            target=self._agent_loop,
            args=(api_key, self.model_var.get().strip(), self.mode_var.get(), self._selected_monitor_index(), goal),
            daemon=True,
        ).start()

    def stop_task(self):
        self.stop_event.set()
        self.clear_overlays()
        self.hud.hide()
        self.set_status("Stopped.")

    # ------------------------------------------------------------------
    # Gemini API Call with Free-Tier Pacing + 429 Exponential Backoff
    # ------------------------------------------------------------------
    def _call_gemini_with_retry(self, client: genai.Client, model: str, img_bytes: bytes, prompt: str) -> ActionPlan:
        backoff = 6.0
        for _attempt in range(4):
            if self.stop_event.is_set():
                raise InterruptedError("Stopped by user.")

            self.rate_limiter.wait_if_needed(model, self.stop_event, self.set_status)
            if self.stop_event.is_set():
                raise InterruptedError("Stopped by user.")

            try:
                self.set_status(f"Thinking with {model}...")
                response = client.models.generate_content(
                    model=model,
                    contents=[
                        types.Part.from_bytes(data=img_bytes, mime_type="image/jpeg"),
                        prompt,
                    ],
                    config=types.GenerateContentConfig(
                        system_instruction=SYSTEM_PROMPT,
                        response_mime_type="application/json",
                        response_schema=ActionPlan,
                        temperature=0.1,
                    ),
                )
                self.rate_limiter.record_call()
                self._update_rpm_badge()

                if getattr(response, "parsed", None):
                    return response.parsed
                return ActionPlan.model_validate(json.loads(response.text))

            except Exception as exc:
                msg = str(exc)
                if "429" in msg or "RESOURCE_EXHAUSTED" in msg:
                    self.set_status(f"Free-tier limit (429). Auto-retrying in {int(backoff)}s...")
                    end_t = time.time() + backoff
                    while time.time() < end_t:
                        if self.stop_event.is_set():
                            raise InterruptedError("Stopped by user.")
                        time.sleep(0.15)
                    backoff = min(backoff * 2.0, 45.0)
                else:
                    raise

        raise RuntimeError("Free-tier rate limit persisted. Wait 60 seconds or switch model.")

    # ------------------------------------------------------------------
    # Action Execution Engine
    # ------------------------------------------------------------------
    def _type_text_safely(self, text: str):
        """Uses fast ASCII typing; falls back to clipboard paste for Unicode/special symbols."""
        if all(32 <= ord(ch) <= 126 for ch in text):
            pyautogui.write(text, interval=0.012)
        else:
            evt = threading.Event()
            def _copy():
                self.root.clipboard_clear()
                self.root.clipboard_append(text)
                self.root.update()
                evt.set()
            self.root.after(0, _copy)
            evt.wait()
            pyautogui.hotkey("ctrl", "v")

    def _open_app_safely(self, app_name: str):
        cleaned = app_name.strip().lower()
        if cleaned in RISKY_APPS or any(r in cleaned for r in ("powershell", "cmd", "regedit", "format")):
            if not self.ask_confirmation(f"Launch system tool: {app_name}"):
                raise InterruptedError("App launch declined by user.")

        target = SAFE_APPS.get(cleaned, app_name.strip())
        if sys.platform == "win32":
            try:
                os.startfile(target)  # type: ignore[attr-defined]
            except Exception:
                subprocess.Popen(["cmd", "/c", "start", "", target], shell=False)
        else:
            subprocess.Popen([target])
        time.sleep(1.0)

    def _describe_step(self, step: ActionStep) -> str:
        if step.label:
            return step.label
        if step.action in ("click", "double_click", "right_click"):
            return f"{step.action.replace('_', ' ').title()} ({step.x}, {step.y})"
        if step.action == "drag":
            return f"Drag ({step.x},{step.y})→({step.x2},{step.y2})"
        if step.action == "type":
            return f"Type \"{step.text[:18]}\""
        if step.action == "hotkey":
            return f"Keys {'+'.join(step.keys)}"
        if step.action == "open_app":
            return f"Launch {step.text}"
        if step.action == "open_url":
            return f"Open {step.text[:20]}"
        if step.action == "wait":
            return f"Wait {step.seconds:.1f}s"
        return step.action.title()

    def _execute_step(self, step: ActionStep, mode: str, mon: Dict[str, int]):
        risky_hotkey = step.action == "hotkey" and any(k.lower() in ("delete", "del", "f4") for k in step.keys)
        if step.requires_confirmation or risky_hotkey:
            desc = self._describe_step(step)
            if not self.ask_confirmation(desc):
                raise InterruptedError("Action declined by user.")

        if mode == "guide" or step.action == "annotate":
            self.show_annotation(step.x, step.y, step.text or step.label, mon)
            return

        if step.action == "click":
            px, py = norm_to_monitor_px(step.x, step.y, mon)
            pyautogui.click(px, py)
        elif step.action == "double_click":
            px, py = norm_to_monitor_px(step.x, step.y, mon)
            pyautogui.doubleClick(px, py)
        elif step.action == "right_click":
            px, py = norm_to_monitor_px(step.x, step.y, mon)
            pyautogui.rightClick(px, py)
        elif step.action == "move":
            px, py = norm_to_monitor_px(step.x, step.y, mon)
            pyautogui.moveTo(px, py, duration=0.12)
        elif step.action == "drag":
            x1, y1 = norm_to_monitor_px(step.x, step.y, mon)
            x2, y2 = norm_to_monitor_px(step.x2, step.y2, mon)
            pyautogui.moveTo(x1, y1, duration=0.08)
            pyautogui.dragTo(x2, y2, duration=0.35, button="left")
        elif step.action == "type":
            self._type_text_safely(step.text)
        elif step.action == "hotkey":
            if step.keys:
                pyautogui.hotkey(*[k.lower() for k in step.keys])
        elif step.action == "scroll":
            if step.x or step.y:
                px, py = norm_to_monitor_px(step.x, step.y, mon)
                pyautogui.moveTo(px, py)
            pyautogui.scroll(step.scroll_amount)
        elif step.action == "open_app":
            self._open_app_safely(step.text)
        elif step.action == "open_url":
            url = step.text.strip()
            if url and not url.startswith(("http://", "https://")):
                url = "https://" + url
            webbrowser.open(url)
            time.sleep(1.2)
        elif step.action == "wait":
            end_t = time.time() + max(0.1, min(step.seconds, 5.0))
            while time.time() < end_t:
                if self.stop_event.is_set():
                    break
                time.sleep(0.1)

    # ------------------------------------------------------------------
    # Main Agent Loop
    # ------------------------------------------------------------------
    def _agent_loop(self, api_key: str, model: str, mode: str, monitor_idx: int, goal: str):
        client = genai.Client(api_key=api_key)
        history: List[str] = []
        max_turns = 15
        saved_api_calls = 0

        try:
            for turn in range(1, max_turns + 1):
                if self.stop_event.is_set():
                    break

                img_bytes, mon = capture_monitor_jpeg(monitor_idx=monitor_idx)
                recent_history = "\n".join(history[-6:]) or "None yet."
                prompt = (
                    f"MODE: {mode}\n"
                    f"USER GOAL: {goal}\n"
                    f"TURN: {turn}/{max_turns}\n"
                    f"RECENT ACTIONS:\n{recent_history}\n"
                    "Return the next batched ActionPlan JSON."
                )

                plan = self._call_gemini_with_retry(client, model, img_bytes, prompt)
                self.set_status(f"Plan: {plan.thought}")

                exec_steps = [s for s in plan.steps if s.action != "done"]
                if len(exec_steps) > 1:
                    saved_api_calls += len(exec_steps) - 1

                labels = [self._describe_step(s) for s in exec_steps]
                step_logs: List[str] = []

                for i, step in enumerate(exec_steps):
                    if self.stop_event.is_set():
                        break

                    if self.hud_var.get() and labels:
                        hud_items = [
                            (lbl, "done" if j < i else ("active" if j == i else "next"))
                            for j, lbl in enumerate(labels)
                        ]
                        self.hud.update_steps(mon, turn, max_turns, hud_items, saved_api_calls)

                    self.set_status(f"Step {i+1}/{len(exec_steps)}: {labels[i]}")
                    self._execute_step(step, mode, mon)
                    step_logs.append(labels[i])

                if self.hud_var.get() and labels and not self.stop_event.is_set():
                    hud_items = [(lbl, "done") for lbl in labels]
                    self.hud.update_steps(mon, turn, max_turns, hud_items, saved_api_calls)

                history.append(f"Turn {turn}: {plan.thought} -> {', '.join(step_logs)}")

                if plan.task_complete or mode == "guide":
                    msg = plan.user_message or f"Done! Saved {saved_api_calls} API calls via batching."
                    self.set_status(msg)
                    break

                time.sleep(0.35)

        except InterruptedError as e:
            self.set_status(str(e))
        except pyautogui.FailSafeException:
            self.set_status("Emergency fail-safe triggered (mouse moved to top-left corner).")
        except Exception as e:
            self.set_status(f"Error: {e}")
        finally:
            self.running = False
            self.root.after(0, lambda: self.run_btn.config(state="normal"))


if __name__ == "__main__":
    root = tk.Tk()
    app = SkyGlideApp(root)
    root.mainloop()
