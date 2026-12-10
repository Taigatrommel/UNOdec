"""
UNOdec Control Panel — Prototype 14
Windows desktop GUI for UNOdec v0.9.5.
Requires Python 3.10+ and pyserial (pip install pyserial).
"""

import queue
import re
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox

import serial
import serial.tools.list_ports

BAUD = 115200
CHANNELS = 16
RELEASE_NAMES = {0: "Always on", 1: "Immediate", 2: "Timed"}


class UNOdecApp:
    def __init__(self, root):
        self.root = root
        self.root.title("UNOdec Control Panel")
        self.root.geometry("1180x700")
        self.root.minsize(760, 500)

        self.ser = None
        self.reader_thread = None
        self.stop_reader = threading.Event()
        self.rx_queue = queue.Queue()
        self.channels = {}
        self.selected_channel = 0
        self.loading_editor = False
        self.slider_committed = {0: 375, 1: 400}
        self.slider_after_ids = {0: None, 1: None}
        self.slider_last_sent = {0: 375, 1: 400}
        self.global_command_queue = []
        self.global_command_after = None
        self.pending_global_values = None
        self.auto_read_after = None

        self._build_ui()
        self.refresh_ports()
        self.root.after(100, self.process_rx)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    def _build_ui(self):
        # Dark industrial-control palette.  The clam theme is deliberately
        # used because it allows consistent colour styling across Windows.
        self.colors = {
            "bg": "#20252b", "panel": "#292f36", "panel2": "#323a43",
            "fg": "#e6e9ec", "muted": "#aab3bc", "accent": "#d49a35",
            "accent_hover": "#e5ad4d", "field": "#171c21",
            "border": "#46515c", "select": "#45596b",
            "green": "#78bd8a", "red": "#e07a72", "trough": "#14191e",
        }
        # Tk exposes installed Windows font family names.  Prefer DIN 1451;
        # Bahnschrift is a reasonable technical fallback if DIN is absent.
        import tkinter.font as tkfont
        available_fonts = set(tkfont.families(self.root))
        candidates = ("DIN 1451", "DIN 1451 Mittelschrift", "DIN 1451 Engschrift",
                     "Bahnschrift", "Arial")
        self.ui_font = next((name for name in candidates if name in available_fonts), "Arial")
        self.mono_font = self.ui_font

        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        c = self.colors
        style.configure(".", background=c["bg"], foreground=c["fg"],
                        font=(self.ui_font, 10), fieldbackground=c["field"])
        style.configure("TFrame", background=c["bg"])
        style.configure("TLabelframe", background=c["panel"], foreground=c["fg"],
                        bordercolor=c["border"], relief="solid")
        style.configure("TLabelframe.Label", background=c["panel"],
                        foreground=c["accent"], font=(self.ui_font, 10, "bold"))
        style.configure("TLabel", background=c["bg"], foreground=c["fg"])
        style.configure("TButton", background=c["panel2"], foreground=c["fg"],
                        bordercolor=c["border"], padding=(10, 5),
                        focusthickness=1, focuscolor=c["accent"])
        style.map("TButton", background=[("active", c["select"]),
                                          ("pressed", c["accent"])],
                  foreground=[("disabled", c["muted"])])
        style.configure("TCheckbutton", background=c["panel"], foreground=c["fg"])
        style.map("TCheckbutton", background=[("active", c["panel"])],
                  foreground=[("disabled", c["muted"])])
        style.configure("TEntry", fieldbackground=c["field"], foreground=c["fg"],
                        insertcolor=c["fg"], bordercolor=c["border"], padding=5)
        style.configure("TCombobox", fieldbackground=c["field"], foreground=c["fg"],
                        background=c["panel2"], arrowcolor=c["fg"], bordercolor=c["border"],
                        padding=4)
        style.map("TCombobox", fieldbackground=[("readonly", c["field"])],
                  foreground=[("readonly", c["fg"])],
                  selectbackground=[("readonly", c["select"])],
                  selectforeground=[("readonly", c["fg"])])
        style.configure("Treeview", background=c["field"], foreground=c["fg"],
                        fieldbackground=c["field"], rowheight=25,
                        bordercolor=c["border"], font=(self.ui_font, 10))
        style.configure("Treeview.Heading", background=c["panel2"],
                        foreground=c["accent"], relief="flat",
                        font=(self.ui_font, 10, "bold"), padding=5)
        style.map("Treeview", background=[("selected", c["select"])],
                  foreground=[("selected", c["fg"])])
        style.configure("TScrollbar", background=c["panel2"], troughcolor=c["field"],
                        bordercolor=c["bg"], arrowcolor=c["fg"])
        style.configure("TSeparator", background=c["border"])
        self.root.configure(background=c["bg"])
        self.root.option_add("*TCombobox*Listbox.background", c["field"])
        self.root.option_add("*TCombobox*Listbox.foreground", c["fg"])
        self.root.option_add("*TCombobox*Listbox.selectBackground", c["select"])
        self.root.option_add("*TCombobox*Listbox.selectForeground", c["fg"])

        # Scrollable application surface: the full control panel remains
        # accessible in a restored or otherwise compact window.
        shell = ttk.Frame(self.root)
        shell.pack(fill="both", expand=True)
        canvas = tk.Canvas(shell, background=c["bg"], highlightthickness=0)
        vscroll = ttk.Scrollbar(shell, orient="vertical", command=canvas.yview)
        hscroll = ttk.Scrollbar(shell, orient="horizontal", command=canvas.xview)
        canvas.configure(yscrollcommand=vscroll.set, xscrollcommand=hscroll.set)
        canvas.grid(row=0, column=0, sticky="nsew")
        vscroll.grid(row=0, column=1, sticky="ns")
        hscroll.grid(row=1, column=0, sticky="ew")
        shell.rowconfigure(0, weight=1)
        shell.columnconfigure(0, weight=1)
        outer = ttk.Frame(canvas, padding=8)
        canvas_window = canvas.create_window((0, 0), window=outer, anchor="nw")

        def update_scroll_region(_event=None):
            canvas.configure(scrollregion=canvas.bbox("all"))
            # Keep the layout at its natural minimum width; allow horizontal
            # scrolling rather than crushing controls in narrow windows.
            required = outer.winfo_reqwidth()
            available = canvas.winfo_width()
            canvas.itemconfigure(canvas_window, width=max(required, available))
            canvas.configure(scrollregion=canvas.bbox("all"))

        outer.bind("<Configure>", update_scroll_region)
        canvas.bind("<Configure>", update_scroll_region)

        def mousewheel(event):
            if event.delta:
                canvas.yview_scroll(int(-event.delta / 120), "units")
                return "break"
        canvas.bind_all("<MouseWheel>", mousewheel)

        top = ttk.Frame(outer)
        top.pack(fill="x")
        ttk.Label(top, text="UNOdec Control Panel",
                  font=(self.ui_font, 19, "bold")).pack(side="left")
        self.status_var = tk.StringVar(value="Disconnected")
        self.status_label = ttk.Label(top, textvariable=self.status_var,
                                      foreground=self.colors["red"], font=(self.ui_font, 10, "bold"))
        self.status_label.pack(side="right")

        connection = ttk.LabelFrame(outer, text="Connection", padding=8)
        connection.pack(fill="x", pady=(6, 6))
        ttk.Label(connection, text="Serial port").pack(side="left")
        self.port_var = tk.StringVar()
        self.port_combo = ttk.Combobox(connection, textvariable=self.port_var,
                                       width=16, state="readonly")
        self.port_combo.pack(side="left", padx=6)
        ttk.Button(connection, text="Refresh", command=self.refresh_ports).pack(side="left")
        self.connect_btn = ttk.Button(connection, text="Connect", command=self.toggle_connection)
        self.connect_btn.pack(side="left", padx=(8, 12))
        ttk.Label(connection, text="115200 baud  |  UNOdec v0.9.5").pack(side="right")

        overview = ttk.Frame(outer)
        overview.pack(fill="both", expand=True, pady=(0, 6))
        overview.columnconfigure(0, weight=1)
        overview.columnconfigure(1, weight=1)

        table_box = ttk.LabelFrame(overview, text="All 16 channels", padding=8)
        table_box.grid(row=0, column=0, sticky="nsew", padx=(0, 5))
        columns = ("ch", "address", "p0", "p1", "speed", "release", "delay")
        self.tree = ttk.Treeview(table_box, columns=columns, show="headings",
                                 height=6, selectmode="browse")
        specs = [
            ("ch", "Ch", 38), ("address", "DCC", 65),
            ("p0", "Pos 0", 62), ("p1", "Pos 1", 62),
            ("speed", "Speed", 58), ("release", "Release", 90),
            ("delay", "Delay", 65),
        ]
        for key, title, width in specs:
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, minwidth=width, anchor="center",
                             stretch=(key == "release"))
        yscroll = ttk.Scrollbar(table_box, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=yscroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        yscroll.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self.on_tree_select)
        for ch in range(CHANNELS):
            self.tree.insert("", "end", iid=str(ch),
                             values=(ch, "—", "—", "—", "—", "—", "—"))

        global_box = ttk.LabelFrame(overview, text="Apply settings to all channels", padding=8)
        global_box.grid(row=0, column=1, sticky="nsew", padx=(5, 0))
        self.global_speed_enabled = tk.BooleanVar(value=True)
        self.global_release_enabled = tk.BooleanVar(value=True)
        self.global_delay_enabled = tk.BooleanVar(value=True)
        self.global_speed_var = tk.StringVar(value="100")
        self.global_release_var = tk.StringVar(value="2 - Timed")
        self.global_delay_var = tk.StringVar(value="1000")

        ttk.Checkbutton(global_box, text="Speed", variable=self.global_speed_enabled).grid(
            row=0, column=0, sticky="w", padx=(0, 5), pady=5)
        ttk.Entry(global_box, textvariable=self.global_speed_var, width=8).grid(
            row=0, column=1, sticky="w", pady=3)
        ttk.Label(global_box, text="counts/sec").grid(row=0, column=2, sticky="w", padx=5)
        ttk.Checkbutton(global_box, text="Release mode",
                        variable=self.global_release_enabled).grid(
            row=1, column=0, sticky="w", padx=(0, 5), pady=5)
        ttk.Combobox(global_box, textvariable=self.global_release_var, state="readonly",
                     width=14, values=("0 - Always on", "1 - Immediate",
                                       "2 - Timed")).grid(row=1, column=1, columnspan=2,
                                                          sticky="w", pady=3)
        ttk.Checkbutton(global_box, text="Release delay",
                        variable=self.global_delay_enabled).grid(
            row=2, column=0, sticky="w", padx=(0, 5), pady=5)
        ttk.Entry(global_box, textvariable=self.global_delay_var, width=8).grid(
            row=2, column=1, sticky="w", pady=3)
        ttk.Label(global_box, text="ms").grid(row=2, column=2, sticky="w", padx=5)
        ttk.Button(global_box, text="Apply selected settings to all 16 channels",
                   command=self.apply_global_settings).grid(
            row=3, column=0, columnspan=3, sticky="ew", pady=(10, 4))
        ttk.Label(global_box,
                  text="Channel addresses and individual servo positions are left unchanged.",
                  wraplength=380, foreground=self.colors["muted"]).grid(
                      row=4, column=0, columnspan=3, sticky="w", pady=(4, 0))
        global_box.columnconfigure(2, weight=1)

        table_actions = ttk.Frame(outer)
        table_actions.pack(fill="x", pady=(4, 6))
        ttk.Button(table_actions, text="Read all channels", command=self.read_all).pack(side="left")
        ttk.Button(table_actions, text="Save to Arduino EEPROM",
                   command=self.save_settings).pack(side="right")

        lower = ttk.Frame(outer)
        lower.pack(fill="x")
        lower.columnconfigure(0, weight=3)
        lower.columnconfigure(1, weight=2)

        edit = ttk.LabelFrame(lower, text="Selected channel", padding=7)
        edit.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        self.channel_title = ttk.Label(edit, text="Channel 0",
                                       font=(self.ui_font, 13, "bold"))
        self.channel_title.grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 7))

        self.address_var = tk.StringVar(value="1")
        self.speed_var = tk.StringVar(value="100")
        self.release_var = tk.StringVar(value="2 - Timed")
        self.delay_var = tk.StringVar(value="1000")

        ttk.Label(edit, text="DCC address (1–2044)").grid(row=1, column=0, sticky="w", pady=2)
        ttk.Entry(edit, textvariable=self.address_var, width=12).grid(row=1, column=1, sticky="w", pady=2)
        ttk.Label(edit, text="Movement speed (10–500)").grid(row=2, column=0, sticky="w", pady=2)
        ttk.Entry(edit, textvariable=self.speed_var, width=12).grid(row=2, column=1, sticky="w", pady=2)
        ttk.Label(edit, text="Release mode").grid(row=3, column=0, sticky="w", pady=2)
        self.release_combo = ttk.Combobox(
            edit, textvariable=self.release_var, state="readonly", width=18,
            values=("0 - Always on", "1 - Immediate", "2 - Timed"))
        self.release_combo.grid(row=3, column=1, sticky="w", pady=2)
        ttk.Label(edit, text="Release delay (0–5000 ms)").grid(row=4, column=0, sticky="w", pady=2)
        ttk.Entry(edit, textvariable=self.delay_var, width=12).grid(row=4, column=1, sticky="w", pady=2)

        ttk.Separator(edit).grid(row=5, column=0, columnspan=3, sticky="ew", pady=5)
        ttk.Label(edit, text="Servo calibration",
                  font=(self.ui_font, 11, "bold")).grid(row=6, column=0, sticky="w")
        ttk.Label(edit, text="250–500 PCA9685 counts",
                  foreground=self.colors["muted"]).grid(row=6, column=1, columnspan=2, sticky="e")

        self.position_vars = {0: tk.IntVar(value=375), 1: tk.IntVar(value=400)}
        self.position_entry_vars = {0: tk.StringVar(value="375"), 1: tk.StringVar(value="400")}
        self.position_scales = {}
        self.position_entries = {}
        for row, which in ((7, 0), (8, 1)):
            ttk.Label(edit, text=f"Position {which}").grid(row=row, column=0, sticky="w", pady=3)
            scale = tk.Scale(edit, from_=250, to=500, orient="horizontal",
                             resolution=1, showvalue=False, length=310,
                             variable=self.position_vars[which],
                             command=lambda _v, w=which: self.on_slider_change(w),
                             bg=self.colors["accent"], fg=self.colors["fg"],
                             troughcolor=self.colors["trough"], activebackground=self.colors["accent_hover"],
                             highlightthickness=0, bd=0, borderwidth=0, sliderrelief="flat",
                             sliderlength=24, font=(self.ui_font, 9))
            scale.grid(row=row, column=1, sticky="ew", padx=5)
            scale.bind("<ButtonRelease-1>",
                       lambda _event: self.schedule_read_all(350))
            value_entry = ttk.Entry(edit, textvariable=self.position_entry_vars[which],
                                    width=7, justify="center")
            value_entry.grid(row=row, column=2, sticky="e", padx=(5, 0))
            value_entry.bind("<Return>", lambda _event, w=which: self.apply_typed_position(w))
            value_entry.bind("<FocusOut>", lambda _event, w=which: self.apply_typed_position(w))
            self.position_entries[which] = value_entry
            self.position_scales[which] = scale
        edit.columnconfigure(1, weight=1)

        edit_buttons = ttk.Frame(edit)
        edit_buttons.grid(row=9, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        ttk.Button(edit_buttons, text="Apply address / speed / release settings",
                   command=self.apply_other_settings).pack(side="left", fill="x", expand=True)
        ttk.Label(edit,
                  text="The servo follows the slider as you drag it. Updates are rate-limited to keep serial "
                       "traffic manageable. Values are not permanent until saved to EEPROM.",
                  wraplength=650, foreground=self.colors["muted"]).grid(
                      row=10, column=0, columnspan=3, sticky="w", pady=(7, 0))

        right = ttk.Frame(lower)
        right.grid(row=0, column=1, sticky="nsew")

        test = ttk.LabelFrame(right, text="Servo test", padding=10)
        test.pack(fill="x")
        ttk.Label(test, text="Send either calibrated position immediately:").pack(anchor="w")
        testrow = ttk.Frame(test)
        testrow.pack(fill="x", pady=(8, 0))
        ttk.Button(testrow, text="Position 0", command=lambda: self.test_position(0)).pack(
            side="left", fill="x", expand=True, padx=(0, 4))
        ttk.Button(testrow, text="Position 1", command=lambda: self.test_position(1)).pack(
            side="left", fill="x", expand=True, padx=(4, 0))

        log_frame = ttk.LabelFrame(right, text="Activity", padding=8)
        # Keep the activity area at a predictable height; older output is
        # available through the scrollbar rather than making the window grow.
        log_frame.pack(fill="x", expand=False, pady=(6, 0))
        self.log = tk.Text(log_frame, height=4, wrap="none", state="normal",
                           font=(self.ui_font, 9), exportselection=True,
                           background=self.colors["field"], foreground=self.colors["fg"],
                           insertbackground=self.colors["fg"], selectbackground=self.colors["select"],
                           selectforeground=self.colors["fg"], relief="flat",
                           highlightthickness=1, highlightbackground=self.colors["border"],
                           highlightcolor=self.colors["accent"])
        self.log.bind("<Key>", self.activity_keypress)
        logscroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.log.yview)
        logxscroll = ttk.Scrollbar(log_frame, orient="horizontal", command=self.log.xview)
        self.log.configure(yscrollcommand=logscroll.set, xscrollcommand=logxscroll.set)
        log_frame.columnconfigure(0, weight=1)
        log_frame.rowconfigure(0, weight=1)
        self.log.grid(row=0, column=0, sticky="nsew")
        logscroll.grid(row=0, column=1, sticky="ns")
        logxscroll.grid(row=1, column=0, sticky="ew")

        ttk.Label(outer,
                  text="Position sliders update the Arduino immediately. Changes are retained after power-off only when saved to EEPROM.",
                  foreground=self.colors["muted"]).pack(fill="x", pady=(5, 0))
        self.tree.selection_set("0")

    def activity_keypress(self, event):
        # The log is read-only, but text can be selected and copied.
        if event.state & 0x4 and event.keysym.lower() == "a":
            self.log.tag_add("sel", "1.0", "end-1c")
            return "break"
        if event.state & 0x4 and event.keysym.lower() == "c":
            return None  # Let Tk perform the normal Ctrl+C copy operation.
        return "break"

    def log_message(self, message):
        self.log.insert("end", message.rstrip() + "\n")
        self.log.see("end")  # Automatically follow the newest activity.

    def refresh_ports(self):
        ports = [p.device for p in serial.tools.list_ports.comports()]
        self.port_combo["values"] = ports
        if ports and self.port_var.get() not in ports:
            self.port_var.set(ports[0])
        elif not ports:
            self.port_var.set("")
        self.log_message("Ports: " + (", ".join(ports) if ports else "none found"))

    def set_connected(self, connected, message=None):
        self.status_var.set(message or ("Connected" if connected else "Disconnected"))
        self.status_label.configure(foreground=self.colors["green"] if connected else self.colors["red"])
        self.connect_btn.configure(text="Disconnect" if connected else "Connect")

    def toggle_connection(self):
        if self.ser and self.ser.is_open:
            self.disconnect()
        else:
            self.connect()

    def connect(self):
        port = self.port_var.get().strip()
        if not port:
            messagebox.showwarning("No serial port", "Choose the Arduino COM port first.")
            return
        try:
            self.ser = serial.Serial(port, BAUD, timeout=0.2, write_timeout=1)
        except Exception as exc:
            messagebox.showerror("Connection failed", str(exc))
            return
        self.stop_reader.clear()
        self.reader_thread = threading.Thread(target=self.reader_loop, daemon=True)
        self.reader_thread.start()
        self.set_connected(True, f"Connected · {port}")
        self.log_message(f"Connected to {port} at {BAUD} baud.")
        self.root.after(2600, self.read_all)

    def disconnect(self):
        self.stop_reader.set()
        try:
            if self.ser and self.ser.is_open:
                self.ser.close()
        except Exception:
            pass
        self.ser = None
        self.set_connected(False)
        self.log_message("Disconnected.")

    def reader_loop(self):
        while not self.stop_reader.is_set():
            try:
                if self.ser and self.ser.is_open:
                    raw = self.ser.readline()
                    if raw:
                        self.rx_queue.put(raw.decode("utf-8", errors="replace").strip())
            except Exception as exc:
                self.rx_queue.put(f"[SERIAL ERROR] {exc}")
                self.rx_queue.put("[[DISCONNECT]]")
                break
            time.sleep(0.01)

    def process_rx(self):
        try:
            while True:
                line = self.rx_queue.get_nowait()
                if line == "[[DISCONNECT]]":
                    self.disconnect()
                elif line:
                    self.log_message(line)
                    self.parse_line(line)
        except queue.Empty:
            pass
        self.root.after(100, self.process_rx)

    def send(self, command):
        if not self.ser or not self.ser.is_open:
            messagebox.showwarning("Not connected", "Connect to UNOdec first.")
            return False
        try:
            self.ser.write((command.strip() + "\n").encode("ascii"))
            self.log_message("> " + command)
            return True
        except Exception as exc:
            messagebox.showerror("Serial write failed", str(exc))
            return False

    def read_all(self):
        self.send("L")

    def schedule_read_all(self, delay_ms=300):
        """Read the full configuration after a change has had time to settle."""
        if self.auto_read_after is not None:
            self.root.after_cancel(self.auto_read_after)
        self.auto_read_after = self.root.after(delay_ms, self._automatic_read_all)

    def _automatic_read_all(self):
        self.auto_read_after = None
        if self.ser and self.ser.is_open:
            self.log_message("Reading all channels after configuration change...")
            self.send("L")

    def save_settings(self):
        if messagebox.askyesno("Save settings",
                               "Write all 16 channel settings to the Arduino's EEPROM?"):
            self.send("S")

    def parse_line(self, line):
        match = re.match(
            r"^\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*$",
            line)
        if not match:
            return
        ch, address, p0, p1, speed, release, delay = map(int, match.groups())
        if not 0 <= ch < CHANNELS:
            return
        self.channels[ch] = dict(address=address, p0=p0, p1=p1,
                                  speed=speed, release=release, delay=delay)
        self.tree.item(str(ch), values=(
            ch, address, p0, p1, speed,
            RELEASE_NAMES.get(release, f"Unknown ({release})"), delay))
        if ch == self.selected_channel:
            self.load_editor(ch)

    def on_tree_select(self, _event=None):
        selected = self.tree.selection()
        if selected:
            self.selected_channel = int(selected[0])
            self.load_editor(self.selected_channel)

    def load_editor(self, ch):
        data = self.channels.get(ch)
        self.channel_title.configure(text=f"Channel {ch}")
        if not data:
            return
        self.loading_editor = True
        self.address_var.set(str(data["address"]))
        self.speed_var.set(str(data["speed"]))
        self.release_var.set(f'{data["release"]} - {RELEASE_NAMES.get(data["release"], "Unknown")}')
        self.delay_var.set(str(data["delay"]))
        for which, key in ((0, "p0"), (1, "p1")):
            self.position_vars[which].set(data[key])
            self.slider_committed[which] = data[key]
            self.slider_last_sent[which] = data[key]
            if self.slider_after_ids[which] is not None:
                self.root.after_cancel(self.slider_after_ids[which])
                self.slider_after_ids[which] = None
            self.position_entry_vars[which].set(str(data[key]))
        self.loading_editor = False

    def on_slider_change(self, which):
        value = int(self.position_vars[which].get())
        self.position_entry_vars[which].set(str(value))
        if self.loading_editor:
            return
        # Coalesce rapid Tk slider events into a serial update every ~50 ms.
        # This gives responsive movement without flooding the Uno's serial input.
        pending = self.slider_after_ids[which]
        if pending is not None:
            self.root.after_cancel(pending)
        self.slider_after_ids[which] = self.root.after(
            50, lambda w=which: self.send_slider_position(w))

    def apply_typed_position(self, which):
        """Validate and apply a manually typed calibration count."""
        raw = self.position_entry_vars[which].get().strip()
        try:
            value = int(raw)
        except ValueError:
            messagebox.showerror("Invalid position", "Enter a whole number from 250 to 500.")
            self.position_entry_vars[which].set(str(self.position_vars[which].get()))
            return
        if not 250 <= value <= 500:
            messagebox.showerror("Out of range", "Position must be between 250 and 500 counts.")
            self.position_entry_vars[which].set(str(self.position_vars[which].get()))
            return
        self.position_vars[which].set(value)
        self.position_entry_vars[which].set(str(value))
        if self.loading_editor:
            return
        ch = self.selected_channel
        if value == self.slider_last_sent[which]:
            return
        if not self.ser or not self.ser.is_open:
            messagebox.showwarning("Not connected", "Connect to UNOdec before applying a position.")
            return
        if self.send(f"C={ch}") and self.send(f"{which}={value}"):
            self.slider_last_sent[which] = value
            self.slider_committed[which] = value
            if ch in self.channels:
                self.channels[ch][f"p{which}"] = value
                self.refresh_table_row(ch)
            self.schedule_read_all(350)

    def send_slider_position(self, which):
        self.slider_after_ids[which] = None
        if not (self.ser and self.ser.is_open):
            return
        value = int(self.position_vars[which].get())
        if value == self.slider_last_sent[which]:
            return
        ch = self.selected_channel
        if not self.send(f"C={ch}"):
            return
        if self.send(f"{which}={value}"):
            self.slider_last_sent[which] = value
            self.slider_committed[which] = value
            if ch in self.channels:
                self.channels[ch][f"p{which}"] = value
                self.refresh_table_row(ch)

    def refresh_table_row(self, ch):
        d = self.channels[ch]
        self.tree.item(str(ch), values=(
            ch, d["address"], d["p0"], d["p1"], d["speed"],
            RELEASE_NAMES.get(d["release"], f'Unknown ({d["release"]})'), d["delay"]))

    def release_value(self):
        text = self.release_var.get().strip()
        return int(text[0]) if text and text[0] in "012" else int(text)

    def apply_other_settings(self):
        try:
            address = int(self.address_var.get())
            speed = int(self.speed_var.get())
            release = self.release_value()
            delay = int(self.delay_var.get())
        except ValueError:
            messagebox.showerror("Invalid value", "All fields must contain whole numbers.")
            return
        checks = [
            (1 <= address <= 2044, "DCC address must be 1–2044."),
            (10 <= speed <= 500, "Speed must be 10–500."),
            (0 <= release <= 2, "Release mode must be 0, 1 or 2."),
            (0 <= delay <= 5000, "Delay must be 0–5000 ms."),
        ]
        for valid, error in checks:
            if not valid:
                messagebox.showerror("Out of range", error)
                return
        ch = self.selected_channel
        if not messagebox.askyesno(
                "Apply channel settings",
                f"Apply address, speed and release settings to channel {ch}?\n\n"
                f"DCC address: {address}\nSpeed: {speed}\n"
                f"Release: {release} · {delay} ms"):
            return
        commands = [f"C={ch}", f"A={address}", f"V={speed}",
                    f"R={release}", f"T={delay}"]
        for command in commands:
            if not self.send(command):
                return
        self.schedule_read_all(400)

    def apply_global_settings(self):
        apply_speed = self.global_speed_enabled.get()
        apply_release = self.global_release_enabled.get()
        apply_delay = self.global_delay_enabled.get()

        if not (apply_speed or apply_release or apply_delay):
            messagebox.showinfo("Nothing selected",
                                "Tick at least one setting to apply to all channels.")
            return

        try:
            speed = int(self.global_speed_var.get()) if apply_speed else None
            release = (int(self.global_release_var.get().strip()[0])
                       if apply_release else None)
            delay = int(self.global_delay_var.get()) if apply_delay else None
        except (ValueError, IndexError):
            messagebox.showerror("Invalid value",
                                 "Global settings must contain valid whole numbers.")
            return

        if apply_speed and not 10 <= speed <= 500:
            messagebox.showerror("Out of range", "Speed must be 10–500.")
            return
        if apply_release and release not in (0, 1, 2):
            messagebox.showerror("Out of range", "Release mode must be 0, 1 or 2.")
            return
        if apply_delay and not 0 <= delay <= 5000:
            messagebox.showerror("Out of range", "Release delay must be 0–5000 ms.")
            return

        summary = []
        if apply_speed:
            summary.append(f"Speed: {speed} counts/sec")
        if apply_release:
            summary.append(f"Release mode: {release} - {RELEASE_NAMES[release]}")
        if apply_delay:
            summary.append(f"Release delay: {delay} ms")

        if not messagebox.askyesno(
                "Apply settings to all channels",
                "Apply the selected settings to all 16 channels?\n\n"
                + "\n".join(summary)
                + "\n\nDCC addresses and servo positions will not be changed."):
            return

        commands = []
        for ch in range(CHANNELS):
            commands.append(f"C={ch}")
            if apply_speed:
                commands.append(f"V={speed}")
            if apply_release:
                commands.append(f"R={release}")
            if apply_delay:
                commands.append(f"T={delay}")
        # Send commands gradually. A rapid 16-channel burst can overrun the
        # Uno's small serial receive buffer, silently dropping later settings.
        if self.global_command_after is not None:
            self.root.after_cancel(self.global_command_after)
        self.global_command_queue = list(commands)
        self.pending_global_values = {
            "speed": speed if apply_speed else None,
            "release": release if apply_release else None,
            "delay": delay if apply_delay else None,
        }
        self.log_message("Applying global settings to 16 channels...")
        self.send_next_global_command()

    def send_next_global_command(self):
        self.global_command_after = None
        if not self.global_command_queue:
            self.log_message("Global settings sent. Verifying all 16 channels...")
            self.schedule_read_all(400)
            return
        command = self.global_command_queue.pop(0)
        if not self.send(command):
            self.global_command_queue.clear()
            return
        # Always schedule the next step, including after the final command.
        # The next call detects the empty queue and starts the read-back.
        self.global_command_after = self.root.after(40, self.send_next_global_command)

    def test_position(self, which):
        ch = self.selected_channel
        data = self.channels.get(ch)
        if not data:
            messagebox.showinfo("No channel data", "Read all channels first.")
            return
        value = data[f"p{which}"]
        self.send(f"C={ch}")
        self.send(f"{which}={value}")

    def on_close(self):
        if self.ser and self.ser.is_open:
            self.disconnect()
        self.root.destroy()


def main():
    root = tk.Tk()
    UNOdecApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
