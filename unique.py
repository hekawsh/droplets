import flet as ft
import threading
import time
import math
import random
import numpy as np
import sounddevice as sd
import pystray
import win32event
import win32api
import win32gui
import win32con
import winerror
from PIL import Image, ImageDraw
import sys
import tempfile
import os

APP_NAME = "Unique"
WINDOW_WIDTH = 256
WINDOW_HEIGHT = 256
RAIN_STEP = 5
RAIN_MAX = 100
RAIN_MIN = 0
DEFAULT_RAIN = 0

NOISE_TYPES = {
    "White": "white",
    "Pink": "pink",
    "Brown": "brown"
}
DEFAULT_NOISE = "White"

def check_single_instance():
    mutex_name = f"{APP_NAME}-{{F1A2B3C4-D5E6-4789-A0B1-C2D3E4F5A6B7}}"
    mutex = win32event.CreateMutex(None, False, mutex_name)
    if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
        hwnd = win32gui.FindWindow(None, APP_NAME)
        if hwnd:
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            try:
                win32gui.SetForegroundWindow(hwnd)
            except:
                pass
        sys.exit(0)

def create_timer_icon(size=64, background=(33,150,243), outline=(255,255,255)):
    img = Image.new('RGBA', (size, size), (0,0,0,0))
    d = ImageDraw.Draw(img)
    d.ellipse((4,4,size-4,size-4), fill=background, outline=outline, width=2)
    cx = cy = size//2
    d.ellipse((cx-3,cy-3,cx+3,cy+3), fill=outline)
    d.line((cx,cy,cx,cy-20), fill=outline, width=3)
    d.line((cx,cy,cx+18,cy), fill=outline, width=2)
    return img

def get_window_icon_path():
    img = create_timer_icon()
    fd, path = tempfile.mkstemp(suffix='.ico')
    with os.fdopen(fd, 'wb') as f:
        img.save(f, format='ICO', sizes=[(64,64)])
    return path

def get_tray_icon_image():
    return create_timer_icon()

def set_taskbar_visibility(show):
    try:
        hwnd = win32gui.FindWindow(None, APP_NAME)
        if hwnd:
            ex = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
            if show:
                ex = (ex & ~win32con.WS_EX_TOOLWINDOW) | win32con.WS_EX_APPWINDOW
            else:
                ex = (ex & ~win32con.WS_EX_APPWINDOW) | win32con.WS_EX_TOOLWINDOW
            win32gui.SetWindowLong(hwnd, win32con.GWL_EXSTYLE, ex)
            win32gui.SetWindowPos(hwnd,0,0,0,0,0, win32con.SWP_NOMOVE|win32con.SWP_NOSIZE|win32con.SWP_FRAMECHANGED)
            return hwnd
    except:
        pass
    return None

class AudioEngine:
    def __init__(self, rain_level, noise_type):
        self.interval = 5.0
        self.rate = 44100
        self.tick_len = 0.05
        self.tick_freq = 1000
        self.rain_amp = rain_level / 100.0
        self.noise_type = noise_type
        self.tick_wave = self._make_tick()
        self.tick_samples = len(self.tick_wave)
        self.tick_playing = False
        self.tick_pos = 0
        self.stream = None
        self.stop = threading.Event()
        self.tick_needed = False
        self.cur_rain_amp = self.rain_amp
        self.duck_attack = int(0.05 * self.rate)
        self.duck_release = int(0.25 * self.rate)
        self.duck_counter = 0
        self.duck_target = 1.0
        self.duck_current = 1.0
        self.noise_state = None
        self._init_noise_state()

    def _init_noise_state(self):
        if self.noise_type == "white":
            self.noise_state = None
        elif self.noise_type == "pink":
            self.noise_state = {"b0": 0.0, "b1": 0.0, "b2": 0.0, "b3": 0.0, "b4": 0.0, "b5": 0.0, "b6": 0.0}
        elif self.noise_type == "brown":
            self.noise_state = {"last": 0.0}

    def _generate_noise(self):
        if self.noise_type == "white":
            return random.uniform(-1.0, 1.0)
        elif self.noise_type == "pink":
            white = random.uniform(-1.0, 1.0)
            self.noise_state["b0"] = 0.99886 * self.noise_state["b0"] + white * 0.0555179
            self.noise_state["b1"] = 0.99332 * self.noise_state["b1"] + white * 0.0750759
            self.noise_state["b2"] = 0.96900 * self.noise_state["b2"] + white * 0.1538520
            self.noise_state["b3"] = 0.86650 * self.noise_state["b3"] + white * 0.3104856
            self.noise_state["b4"] = 0.55000 * self.noise_state["b4"] + white * 0.5329522
            self.noise_state["b5"] = -0.7616 * self.noise_state["b5"] - white * 0.0168980
            pink = self.noise_state["b0"] + self.noise_state["b1"] + self.noise_state["b2"] + self.noise_state["b3"] + self.noise_state["b4"] + self.noise_state["b5"] + self.noise_state["b6"] + white * 0.5362
            self.noise_state["b6"] = white * 0.115926
            return pink * 0.11
        elif self.noise_type == "brown":
            white = random.uniform(-1.0, 1.0)
            self.noise_state["last"] = (self.noise_state["last"] + (0.02 * white)) / 1.02
            return self.noise_state["last"] * 3.5
        return random.uniform(-1.0, 1.0)

    def _make_tick(self):
        n = int(self.rate * self.tick_len)
        t = np.linspace(0, self.tick_len, n, False)
        w = np.sin(2 * np.pi * self.tick_freq * t)
        env = np.exp(-6 * t / self.tick_len)   # slightly slower decay for more presence
        w = w * env
        w = w / (np.max(np.abs(w)) or 1)
        # Boost amplitude to make droplet louder
        w = w * 1.5
        w = np.clip(w, -1.0, 1.0)   # prevent clipping
        return w.astype(np.float32)

    def set_rain(self, rain_level):
        self.cur_rain_amp = rain_level / 100.0

    def set_noise_type(self, noise_type):
        if noise_type == self.noise_type:
            return
        self.noise_type = noise_type
        self._init_noise_state()

    def _sched(self):
        nxt = math.ceil(time.time() / self.interval) * self.interval
        while not self.stop.is_set():
            wait = nxt - time.time()
            if wait > 0: time.sleep(wait)
            if self.stop.is_set(): break
            self.tick_needed = True
            nxt += self.interval

    def _audio_cb(self, outdata, frames, info, status):
        if self.tick_needed and not self.tick_playing:
            self.tick_playing = True
            self.tick_pos = 0
            self.tick_needed = False
            self.duck_counter = self.duck_attack
            self.duck_target = 0.2

        outdata[:] = 0.0
        for i in range(frames):
            if self.duck_counter > 0:
                self.duck_current += (self.duck_target - self.duck_current) * 0.3
                self.duck_counter -= 1
                if self.duck_counter == 0:
                    self.duck_target = 1.0
                    self.duck_counter = -self.duck_release
            elif self.duck_counter < 0:
                self.duck_current += (self.duck_target - self.duck_current) * 0.1
                self.duck_counter += 1
                if self.duck_counter == 0:
                    self.duck_current = 1.0
            else:
                self.duck_current = 1.0

            rain = self._generate_noise() * 0.5   # rain max amplitude 0.5

            tick = 0.0
            if self.tick_playing:
                if self.tick_pos < self.tick_samples:
                    tick = self.tick_wave[self.tick_pos]
                    self.tick_pos += 1
                else:
                    self.tick_playing = False

            outdata[i] = (self.cur_rain_amp * rain * self.duck_current) + tick

    def start(self):
        self.stream = sd.OutputStream(samplerate=self.rate, channels=1, callback=self._audio_cb)
        self.stream.start()
        self.sched = threading.Thread(target=self._sched, daemon=True)
        self.sched.start()
        self.stop.clear()

    def stop_audio(self):
        self.stop.set()
        if self.stream:
            self.stream.stop()
            self.stream.close()
        if hasattr(self, 'sched') and self.sched.is_alive():
            self.sched.join(1)

class SystemTray:
    def __init__(self, page, on_exit):
        self.page = page
        self.on_exit = on_exit
        self.icon = None

    def run(self):
        img = get_tray_icon_image()
        def on_click(icon, item):
            if str(item) == "Show":
                self.page.run_thread(self.restore_window)
            elif str(item) == "Exit":
                icon.stop()
                self.page.run_thread(self.on_exit)
        menu = pystray.Menu(pystray.MenuItem("Show", on_click), pystray.MenuItem("Exit", on_click))
        self.icon = pystray.Icon(APP_NAME, img, APP_NAME, menu)
        self.icon.run()

    def restore_window(self):
        set_taskbar_visibility(True)
        self.page.window.visible = True
        self.page.update()
        time.sleep(0.1)
        hwnd = win32gui.FindWindow(None, APP_NAME)
        if hwnd:
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            try:
                win32gui.SetForegroundWindow(hwnd)
            except:
                pass

def main(page: ft.Page):
    page.title = APP_NAME
    page.window.width = WINDOW_WIDTH
    page.window.height = WINDOW_HEIGHT
    page.window.resizable = False
    page.window.visible = True
    page.window.skip_task_bar = False

    icon_path = get_window_icon_path()
    page.window.icon = icon_path
    set_taskbar_visibility(True)

    rain_level = DEFAULT_RAIN
    noise_type = DEFAULT_NOISE
    audio = None
    is_playing = False

    rain_display = ft.Text(f"{rain_level}%", size=18, weight="bold", color=ft.Colors.BLUE_400)

    noise_dropdown = ft.Dropdown(
        width=120,
        value=noise_type,
        options=[ft.dropdown.Option(name) for name in NOISE_TYPES.keys()]
    )

    def change_noise(e):
        nonlocal noise_type
        noise_type = noise_dropdown.value
        if is_playing and audio:
            audio.set_noise_type(noise_type)

    noise_dropdown.on_change = change_noise

    def update_rain_display():
        rain_display.value = f"{rain_level}%"
        rain_display.update()
        if is_playing and audio:
            audio.set_rain(rain_level)

    def increase_rain(e):
        nonlocal rain_level
        rain_level = min(RAIN_MAX, rain_level + RAIN_STEP)
        update_rain_display()

    def decrease_rain(e):
        nonlocal rain_level
        rain_level = max(RAIN_MIN, rain_level - RAIN_STEP)
        update_rain_display()

    plus_btn = ft.IconButton(ft.Icons.ADD_CIRCLE, icon_size=40, on_click=increase_rain)
    minus_btn = ft.IconButton(ft.Icons.REMOVE_CIRCLE, icon_size=40, on_click=decrease_rain)
    rain_row = ft.Row([minus_btn, rain_display, plus_btn], alignment="center", spacing=20)

    start_btn = ft.Button("Start", icon=ft.Icons.PLAY_ARROW,
                          style=ft.ButtonStyle(bgcolor=ft.Colors.BLUE_400, color=ft.Colors.WHITE, text_style=ft.TextStyle(16)))
    stop_btn = ft.Button("Stop", icon=ft.Icons.STOP, visible=False,
                         style=ft.ButtonStyle(bgcolor=ft.Colors.RED_500, color=ft.Colors.WHITE, text_style=ft.TextStyle(16)))

    def start_playback(e=None):
        nonlocal is_playing, audio
        if is_playing: return
        audio = AudioEngine(rain_level, noise_type)
        audio.start()
        start_btn.visible, stop_btn.visible = False, True
        is_playing = True
        page.update()

    def stop_playback(e=None):
        nonlocal is_playing, audio
        if not is_playing: return
        if audio:
            audio.stop_audio()
            audio = None
        start_btn.visible, stop_btn.visible = True, False
        is_playing = False
        page.update()

    start_btn.on_click = start_playback
    stop_btn.on_click = stop_playback

    def hide_to_tray(e):
        set_taskbar_visibility(False)
        page.window.visible = False
        page.update()
        if not hasattr(page, "_tray_started"):
            page._tray_started = True
            tray = SystemTray(page, exit_app)
            threading.Thread(target=tray.run, daemon=True).start()

    page.on_close = hide_to_tray
    hide_btn = ft.Button("Hide", icon=ft.Icons.HIDE_IMAGE, on_click=hide_to_tray,
                         style=ft.ButtonStyle(text_style=ft.TextStyle(14)))

    def on_keyboard(e: ft.KeyboardEvent):
        if e.key == " ":
            if is_playing: stop_playback()
            else: start_playback()
    page.on_keyboard_event = on_keyboard

    def exit_app():
        stop_playback()
        try:
            os.unlink(icon_path)
        except:
            pass
        os._exit(0)

    page.add(
        ft.Column(
            [
                #ft.Row([ft.Text("Rain Level", size=14, weight="bold", color="#455A64")], alignment="center"),
                ft.Row(height=5),
                rain_row,
                #ft.Row([ft.Text("Noise Type", size=14, weight="bold", color="#455A64")], alignment="center"),
                #ft.Row([noise_dropdown], alignment="center"),
                ft.Row([start_btn, stop_btn, hide_btn], alignment="center", spacing=16),
                ft.Text("Credits: DeepSeek & Gemini", size=11, color=ft.Colors.GREY_500),
                ft.TextButton("Check Updates", url="https://github.com/hekawsh/focusmini",
                              style=ft.ButtonStyle(color=ft.Colors.GREY_500, text_style=ft.TextStyle(12, weight="bold"))),
            ],
            horizontal_alignment="center",
            spacing=12
        )
    )

if __name__ == "__main__":
    check_single_instance()
    ft.run(main)