"""Beautiful dark desktop client for net_error_bot (packaged as .exe).

All logic and secrets stay on the server. This app is a HWID-bound thin client:
on login it pulls data.db + sessions into a temporary cache and removes them on logout.
"""
from __future__ import annotations

import os
import sys
import threading
import time
import webbrowser
import tkinter as tk
from tkinter import font as tkfont
from pathlib import Path

if __package__ in (None, ""):  # launched as a loose script (not via main_desktop.py)
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    import customtkinter as ctk
except ImportError:
    raise SystemExit("Для запуска GUI нужен customtkinter: pip install customtkinter pillow")

from client.api import ClientAPI, SERVER_URL, plan_bulk_assign, update_available
from client import phone_web as _phone_web

def _enable_crash_log():
    """faulthandler -> crash.log BESIDE THE EXE (frozen) / repo root (dev).

    A native fault (access violation from a GC'd COM delegate, renderer
    crash) kills the process without a Python traceback; faulthandler dumps
    every thread's stack into crash.log so the cause is diagnosable.
    """
    global _CRASH_LOG_FH
    try:
        import faulthandler

        if getattr(sys, "frozen", False):
            _base = Path(sys.executable).resolve().parent
        else:
            _base = Path(__file__).resolve().parent.parent
        _CRASH_LOG_FH = open(_base / "crash.log", "a", encoding="utf-8", buffering=1)
        faulthandler.enable(file=_CRASH_LOG_FH, all_threads=True)
    except Exception:
        _CRASH_LOG_FH = None


_CRASH_LOG_FH = None
_enable_crash_log()


ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

BG = "#0b1020"
CARD = "#131b30"
CARD2 = "#18223b"
ACCENT = "#22d3ee"
ACCENT2 = "#a855f7"
TEXT = "#e8edf7"
MUTED = "#8b9bb8"
OK = "#4ade80"
BAD = "#f87171"

# Мониторинг: воронка переписки + виды логов (SEO-совместимо с core/monitor.py)
STAGE_FUNNEL = ["sent", "replied", "interested", "transitioned", "converted"]
STAGE_META = {
    "sent": ("📨 Отправлено", "#38bdf8"),
    "replied": ("💬 Ответил", "#a78bfa"),
    "interested": ("👀 Интерес", "#facc15"),
    "transitioned": ("➡️ Перешёл", "#fb923c"),
    "converted": ("🎣 Заманил", "#4ade80"),
    "refused": ("🚫 Отказ", "#f87171"),
}
LOG_KIND_META = {
    "warmup": ("🔥 Прогрев", "#fb923c"),
    "send": ("📣 Рассылка", "#38bdf8"),
    "incoming": ("💬 Входящие", "#a78bfa"),
}
SPAM_DOT = {"clean": "🟢", "limited": "🟡", "banned": "🔴", "unknown": "⚪"}


def _widget_class(widget) -> str:
    try:
        return str(widget.winfo_class() or "")
    except Exception:
        return ""


def _paste_into(widget, text: str):
    """Insert clipboard text: Text keeps newlines, Entry is single-line.
    For CTkEntry the placeholder must be cleared through the wrapper,
    otherwise pasted text mixes with placeholder text and disappears."""
    cls = _widget_class(widget)
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if cls == "Text":
        text = text.strip("\n")
        try:
            if widget.selection_present():
                widget.delete("sel.first", "sel.last")
        except Exception:
            pass
        try:
            widget.insert("insert", text)
            widget.see("insert")
        except Exception:
            pass
        return
    text = text.strip().replace("\n", " ")
    master = getattr(widget, "master", None)
    try:
        if master is not None and getattr(master, "_placeholder_text_active", False):
            master.delete(0, "end")
    except Exception:
        pass
    try:
        if widget.selection_present():
            widget.delete("sel.first", "sel.last")
    except Exception:
        pass
    try:
        if master is not None and getattr(master, "_entry", None) is widget:
            master.insert("insert", text)  # CTkEntry.insert handles placeholder state
        else:
            widget.insert("insert", text)
    except Exception:
        try:
            widget.insert("insert", text)
        except Exception:
            pass


def _paste_event(event):
    try:
        text = event.widget.clipboard_get()
    except Exception:
        return "break"
    _paste_into(event.widget, text)
    return "break"


def _copy_event(event):
    w = event.widget
    try:
        if w.selection_present():
            w.clipboard_clear()
            w.clipboard_append(w.selection_get())
    except Exception:
        pass
    return "break"


def _cut_event(event):
    w = event.widget
    _copy_event(event)
    try:
        if w.selection_present():
            w.delete("sel.first", "sel.last")
    except Exception:
        pass
    return "break"


def _select_all_event(event):
    w = event.widget
    try:
        w.selection_range(0, "end")
        w.icursor("end")
    except Exception:
        pass
    return "break"


class _FakeEv:
    def __init__(self, widget):
        self.widget = widget


def _clipboard_text(widget):
    try:
        return widget.clipboard_get()
    except Exception:
        return ""


def _text_menu_event(event):
    import tkinter as tk

    w = event.widget
    menu = tk.Menu(w, tearoff=0)
    menu.add_command(label="Вставить", command=lambda: _paste_into(w, _clipboard_text(w)))
    menu.add_command(label="Копировать", command=lambda: _copy_event(_FakeEv(w)))
    menu.add_command(label="Вырезать", command=lambda: _cut_event(_FakeEv(w)))
    menu.add_separator()
    menu.add_command(label="Выбрать всё", command=lambda: _select_all_event(_FakeEv(w)))
    try:
        menu.tk_popup(event.x_root, event.y_root)
    finally:
        menu.grab_release()
    return "break"


_PASTE_INSTALLED = False


def install_global_paste(root):
    """Ctrl+V/C/X/A + right-click menu for EVERY Entry/Text widget in the
    app via class bindings — customtkinter inner widgets, dialogs and
    separate tab windows created later included."""
    global _PASTE_INSTALLED
    if _PASTE_INSTALLED or root is None:
        return
    try:
        for cls in ("Entry", "Text"):
            for seq in ("<Control-v>", "<Control-V>", "<Control-Shift-V>"):
                root.bind_class(cls, seq, _paste_event)
            root.bind_class(cls, "<Control-c>", _copy_event)
            root.bind_class(cls, "<Control-x>", _cut_event)
            root.bind_class(cls, "<Control-a>", _select_all_event)
            root.bind_class(cls, "<Button-3>", _text_menu_event)
        _PASTE_INSTALLED = True
    except Exception:
        pass


def enable_paste(entry):
    """Legacy per-widget helper: now just ensures the global bindings."""
    try:
        install_global_paste(entry.winfo_toplevel())
    except Exception:
        pass
    return entry

def style_button(btn, primary=False, danger=False):
    if danger:
        btn.configure(fg_color="#3b1720", hover_color="#5b1f2c", text_color=BAD,
                      border_width=1, border_color="#7f1d1d")
    elif primary:
        btn.configure(fg_color=("#06b6d4", "#0891b2"), hover_color="#22d3ee",
                      text_color="#04121b", font=("Segoe UI Semibold", 13))
    else:
        btn.configure(fg_color=CARD2, hover_color="#233154", text_color=TEXT,
                      border_width=1, border_color="#2a3a5e")


def _plural(n: int, forms: tuple[str, str, str]) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return forms[0]
    if 2 <= n % 10 <= 4 and not (12 <= n % 100 <= 14):
        return forms[1]
    return forms[2]


def _format_elapsed(total_seconds: int) -> str:
    """Human Russian duration: '5 секунд', '1 минута 5 секунд', '1 час 2 минуты 3 секунды'."""
    seconds = total_seconds % 60
    minutes = (total_seconds // 60) % 60
    hours = total_seconds // 3600
    parts: list[str] = []
    if hours:
        parts.append(f"{hours} {_plural(hours, ('час', 'часа', 'часов'))}")
    if hours or total_seconds >= 60:
        parts.append(f"{minutes} {_plural(minutes, ('минута', 'минуты', 'минут'))}")
    parts.append(f"{seconds} {_plural(seconds, ('секунда', 'секунды', 'секунд'))}")
    return " ".join(parts)


# ===== Живой телефон на одном tk.Canvas: экран чата, анимации, демо (шаг 1) =====
_TG_BG = "#0e1621"
_TG_HEADER = "#17212b"
_TG_IN = "#182533"
_TG_OUT = "#2b5278"
_TG_MUTED = "#7f91a4"
_TG_TIME = "#9db3c8"
_TG_ACCENT = "#2aabee"
_TG_PILL = "#1c2937"
_RU_MONTHS = ["янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"]
_AVATAR_COLORS = ["#e17076", "#e5a93d", "#8e81cb", "#64b35c", "#2aabee", "#d672c8", "#5ca9e6", "#e67e22"]


def _tg_date_label(date_str):
    try:
        from datetime import date as _d, timedelta

        parts = str(date_str)[:10].split("-")
        dt = _d(int(parts[0]), int(parts[1]), int(parts[2]))
        today = _d.today()
        if dt == today:
            return "Сегодня"
        if dt == today - timedelta(days=1):
            return "Вчера"
        return f"{dt.day} {_RU_MONTHS[dt.month - 1]}"
    except Exception:
        return str(date_str or "")


def _is_emoji_char(ch):
    o = ord(ch)
    return (0x1F000 <= o <= 0x1FAFF or 0x2600 <= o <= 0x27BF or 0x2300 <= o <= 0x23FF
            or 0x2B00 <= o <= 0x2BFF or 0x2194 <= o <= 0x21AA
            or o in (0x203C, 0x2049, 0x2122, 0x2139, 0x3030, 0x303D))


def _emoji_runs(text):
    """Split into (chunk, is_emoji) runs, merging emoji clusters (ZWJ/VS16/tones/keycaps)."""
    s = str(text or "")
    runs = []
    buf = ""
    buf_e = None

    def flush():
        nonlocal buf, buf_e
        if buf:
            runs.append((buf, bool(buf_e)))
        buf = ""
        buf_e = None

    for ch in s:
        o = ord(ch)
        is_e = _is_emoji_char(ch)
        cont = bool(buf_e) and (o in (0xFE0F, 0x200D, 0x20E3) or 0x1F3FB <= o <= 0x1F3FF
                                or (buf.endswith("\u200d") and is_e))
        if is_e or cont:
            if buf_e is False:
                flush()
            buf += ch
            buf_e = True
        else:
            if buf_e:
                flush()
            buf += ch
            buf_e = False
    flush()
    return runs


_EMOJI_IMG_CACHE = {}


def _emoji_img(cluster, px):
    """Color emoji via PIL + seguiemj.ttf when available; None -> caller uses emoji font text."""
    key = (cluster, int(px))
    if key in _EMOJI_IMG_CACHE:
        return _EMOJI_IMG_CACHE[key]
    res = None
    try:
        font_path = os.path.join(os.environ.get("WINDIR", "C:\\Windows"), "Fonts", "seguiemj.ttf")
        if os.path.exists(font_path):
            from PIL import Image, ImageDraw, ImageFont, ImageTk

            fnt = ImageFont.truetype(font_path, int(px))
            img = Image.new("RGBA", (max(8, int(px * 2.4)), max(8, int(px * 2.4))), (0, 0, 0, 0))
            ImageDraw.Draw(img).text((2, 2), cluster, font=fnt, embedded_color=True)
            bbox = img.getbbox()
            if bbox:
                img = img.crop(bbox)
                res = (ImageTk.PhotoImage(img), img.width, img.height)
    except Exception:
        res = None
    _EMOJI_IMG_CACHE[key] = res
    return res


def _warm_cache_path(rel):
    try:
        from core.paths import DATA_DIR

        return Path(DATA_DIR) / "cache" / "warm_phone" / str(rel)
    except Exception:
        return None


class _WarmPhoneCanvas:
    """One phone on a single tk.Canvas: in-place redraws only (no widget churn),
    slide-in ~200ms on chat change, smooth scroll, char-by-char typing via after()."""

    STATUS_H = 20
    HEADER_H = 52
    INPUT_ZONE_H = 66

    def __init__(self, app, parent, width=254, height=532):
        self.app = app
        self.w = int(width)
        self.h = int(height)
        self.canvas = tk.Canvas(parent, width=self.w, height=self.h, highlightthickness=0, bg=_TG_BG)
        self._f = tkfont.Font(family="Segoe UI", size=13)
        self._f_b = tkfont.Font(family="Segoe UI", size=13, weight="bold")
        self._f_sm = tkfont.Font(family="Segoe UI", size=11)
        self._f_bsm = tkfont.Font(family="Segoe UI", size=11, weight="bold")
        self._f_tiny = tkfont.Font(family="Segoe UI", size=10)
        self._f_emoji = tkfont.Font(family="Segoe UI Emoji", size=13)
        self._f_emoji_sm = tkfont.Font(family="Segoe UI Emoji", size=11)
        self.state = None
        self.scroll = 0.0
        self.scroll_target = 0.0
        self._trans = None
        self._typing = None
        self._toast_text = ""
        self._toast_until = 0
        self._demo = False
        self._demo_tap = None
        self._anim_after = None
        self._img_cache = {}
        self._size_cache = {}
        self.render()

    # ---------- helpers ----------
    def _now_ms(self):
        return int(time.time() * 1000)

    def _run_width(self, chunk, is_e, emoji_px=13):
        if is_e:
            im = _emoji_img(chunk, emoji_px)
            if im:
                return im[1]
            return (self._f_emoji if emoji_px >= 13 else self._f_emoji_sm).measure(chunk)
        return self._f.measure(chunk)

    def _text_width(self, text):
        return sum(self._run_width(c, e) for c, e in _emoji_runs(text))

    def _truncate(self, text, font, max_w):
        text = str(text or "")
        if font.measure(text) <= max_w:
            return text
        lo, hi = 0, len(text)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if font.measure(text[:mid] + "…") <= max_w:
                lo = mid
            else:
                hi = mid - 1
        return text[:lo] + "…"

    def _rr(self, x0, y0, x1, y1, r, fill, outline=""):
        import math

        r = max(1.0, min(float(r), (x1 - x0) / 2.0, (y1 - y0) / 2.0))
        pts = []
        for cx, cy, a0 in [(x1 - r, y0 + r, -90), (x1 - r, y1 - r, 0), (x0 + r, y1 - r, 90), (x0 + r, y0 + r, 180)]:
            for a in range(a0, a0 + 91, 30):
                rad = math.radians(a)
                pts.append((cx + r * math.cos(rad), cy + r * math.sin(rad)))
        return self.canvas.create_polygon(pts, fill=fill, outline=outline, smooth=True)

    # ---------- state / animation ----------
    def set_demo(self, on):
        self._demo = bool(on)
        self._demo_tap = None
        self.render()

    def set_demo_tap(self, idx):
        self._demo_tap = idx
        self.render()

    def _typing_shown(self, now):
        if not self._typing:
            return 0
        return min(len(self._typing["full"]), max(0, int((now - self._typing["t0"]) / 45)))

    def set_state(self, st):
        if not st:
            return
        now = self._now_ms()
        prev = self.state or {}
        prev_chat = (prev.get("chat") or {}).get("id")
        new_chat = (st.get("chat") or {}).get("id")
        if self.state is not None and st.get("kind") == "chat" and prev_chat != new_chat:
            self._trans = {"t0": now, "from": self.state, "from_scroll": self.scroll}
            self.scroll = 0.0
            self.scroll_target = 0.0
        phase = st.get("phase") or "idle"
        if phase == "reading":
            self.scroll_target = self._max_scroll(st)
        elif phase == "typing":
            txt = st.get("typing_text") or ""
            if not self._typing or self._typing.get("full") != txt:
                self._typing = {"full": txt, "t0": now}
            self.scroll_target = 0.0
        else:
            self._typing = None
            if phase == "idle":
                self.scroll_target = 0.0
        err = st.get("error") or ""
        if err and err != self._toast_text:
            self._toast_text = err
            self._toast_until = now + 4000
        self.state = st
        self.render()
        self._ensure_anim()

    def _animating(self):
        now = self._now_ms()
        if self._trans and now - self._trans["t0"] < 210:
            return True
        if self._typing and (self.state or {}).get("phase") == "typing":
            return True
        if abs(self.scroll_target - self.scroll) > 0.6:
            return True
        return False

    def _ensure_anim(self):
        if self._anim_after is None and self._animating():
            try:
                self._anim_after = self.canvas.after(16, self._anim_tick)
            except Exception:
                self._anim_after = None

    def _anim_tick(self):
        self._anim_after = None
        now = self._now_ms()
        if self._trans and now - self._trans["t0"] >= 210:
            self._trans = None
        if abs(self.scroll_target - self.scroll) <= 0.6:
            self.scroll = self.scroll_target
        else:
            self.scroll += (self.scroll_target - self.scroll) * 0.22
        self.render()
        self._ensure_anim()

    # ---------- images ----------
    def _photo_size(self, rel):
        if rel in self._size_cache:
            return self._size_cache[rel]
        size = None
        path = _warm_cache_path(rel)
        if path is not None and path.exists():
            try:
                from PIL import Image

                with Image.open(path) as im:
                    size = im.size
            except Exception:
                size = None
        self._size_cache[rel] = size
        return size

    def _photo_image(self, rel, box_w, box_h):
        key = ("photo", rel, int(box_w), int(box_h))
        if key in self._img_cache:
            return self._img_cache[key]
        res = None
        path = _warm_cache_path(rel)
        if path is not None and path.exists():
            try:
                from PIL import Image, ImageDraw, ImageTk

                with Image.open(path) as im0:
                    im = im0.convert("RGBA")
                im.thumbnail((int(box_w), int(box_h)), Image.LANCZOS)
                w2, h2 = im.size
                mask = Image.new("L", (w2, h2), 0)
                ImageDraw.Draw(mask).rounded_rectangle([0, 0, w2 - 1, h2 - 1], radius=12, fill=255)
                out = Image.new("RGBA", (w2, h2), (0, 0, 0, 0))
                out.paste(im, (0, 0), mask)
                res = (ImageTk.PhotoImage(out), w2, h2)
            except Exception:
                res = None
        self._img_cache[key] = res
        return res

    def _avatar_image(self, rel, size=68):
        key = ("avatar", rel, int(size))
        if key in self._img_cache:
            return self._img_cache[key]
        res = None
        path = _warm_cache_path(rel) if rel else None
        if path is not None and path.exists():
            try:
                from PIL import Image, ImageDraw, ImageTk

                with Image.open(path) as im0:
                    im = im0.convert("RGBA")
                w0, h0 = im.size
                side = min(w0, h0)
                im = im.crop(((w0 - side) // 2, (h0 - side) // 2, (w0 + side) // 2, (h0 + side) // 2))
                im = im.resize((int(size), int(size)), Image.LANCZOS)
                mask = Image.new("L", (int(size), int(size)), 0)
                ImageDraw.Draw(mask).ellipse([0, 0, int(size) - 1, int(size) - 1], fill=255)
                out = Image.new("RGBA", (int(size), int(size)), (0, 0, 0, 0))
                out.paste(im, (0, 0), mask)
                res = ImageTk.PhotoImage(out)
            except Exception:
                res = None
        self._img_cache[key] = res
        return res

    # ---------- layout ----------
    def _wrap(self, text, max_w):
        space_w = self._f.measure(" ")
        lines = []
        cur = []
        cur_w = 0.0

        def flush():
            nonlocal cur, cur_w
            lines.append((cur, cur_w))
            cur = []
            cur_w = 0.0

        for word in str(text or "").split(" "):
            wruns = [(chunk, is_e, self._run_width(chunk, is_e)) for chunk, is_e in _emoji_runs(word)]
            ww = sum(x[2] for x in wruns)
            if ww > max_w:
                if cur:
                    flush()
                for kind_txt, is_e, cw in wruns:
                    if is_e:
                        if cur and cur_w + cw > max_w:
                            flush()
                        cur.append((kind_txt, is_e, cw))
                        cur_w += cw
                    else:
                        buf = ""
                        buf_w = 0.0
                        for ch in kind_txt:
                            chw = self._f.measure(ch)
                            if cur_w + buf_w + chw > max_w and (cur or buf):
                                if buf:
                                    cur.append((buf, False, buf_w))
                                    cur_w += buf_w
                                flush()
                                buf = ""
                                buf_w = 0.0
                            buf += ch
                            buf_w += chw
                        if buf:
                            cur.append((buf, False, buf_w))
                            cur_w += buf_w
                continue
            add = ww + (space_w if cur else 0)
            if cur and cur_w + add > max_w:
                flush()
                add = ww
            if cur:
                cur.append((" ", False, space_w))
            cur.extend(wruns)
            cur_w += add
        if cur or not lines:
            flush()
        return lines

    def _bubble_layout(self, m, max_text_w):
        text = m.get("text") or ""
        lines = self._wrap(text, max_text_w) if text else []
        photo_wh = None
        if m.get("photo"):
            sz = self._photo_size(m["photo"])
            if sz:
                box_w = min(max_text_w + 8, 190)
                box_h = 190
                scale = min(box_w / max(1, sz[0]), box_h / max(1, sz[1]), 1.0)
                photo_wh = (max(8, int(sz[0] * scale)), max(8, int(sz[1] * scale)))
        content_w = max([lw for _, lw in lines], default=0)
        if photo_wh:
            content_w = max(content_w, photo_wh[0])
        time_txt = (m.get("time") or "") + ("\u2713" if m.get("ticks") else "")
        time_w = self._f_tiny.measure(time_txt) + 6 if time_txt else 0
        line_h = 17
        pad_x, pad_top, pad_bot = 10, 7, 8
        time_below = bool(lines) and (content_w + time_w + 8 > max_text_w + (photo_wh[0] - content_w if photo_wh else 0))
        bw = content_w + pad_x * 2
        bh = pad_top + (photo_wh[1] + 5 if photo_wh else 0) + len(lines) * line_h + (13 if time_below else 0) + pad_bot
        return {"lines": lines, "bw": bw, "bh": bh, "photo": photo_wh,
                "time_txt": time_txt, "time_below": time_below, "line_h": line_h,
                "pad_x": pad_x, "pad_top": pad_top}

    def _layout_chat(self, st):
        items = []
        total = 0.0
        cur_date = None
        max_text_w = int(self.w * 0.74) - 24
        for m in st.get("messages") or []:
            d = m.get("date") or ""
            if d and d != cur_date:
                cur_date = d
                items.append(("date", _tg_date_label(d), None, 26))
                total += 26
            lay = self._bubble_layout(m, max_text_w)
            items.append(("msg", m, lay, lay["bh"]))
            total += lay["bh"] + 3
            if m.get("reactions"):
                total += 13
        return items, total

    def _viewport_h(self):
        return self.h - self.STATUS_H - self.HEADER_H - self.INPUT_ZONE_H

    def _max_scroll(self, st):
        _, total = self._layout_chat(st)
        return max(0.0, total - self._viewport_h())

    # ---------- drawing ----------
    def render(self):
        c = self.canvas
        try:
            c.delete("all")
        except Exception:
            return
        st = self.state
        now = self._now_ms()
        if self._trans and st is not None:
            p = min(1.0, (now - self._trans["t0"]) / 200.0)
            self._draw_screen(self._trans["from"], dx=-self.w * p, scroll=self._trans["from_scroll"])
            self._draw_screen(st, dx=self.w * (1.0 - p), scroll=self.scroll)
        elif st is not None:
            self._draw_screen(st, dx=0.0, scroll=self.scroll)
        else:
            self._draw_empty()
        self._draw_corner_cuts()

    def _draw_screen(self, st, dx, scroll):
        kind = (st or {}).get("kind") or "chat"
        if kind == "list":
            self._draw_list(st, dx)
        elif (st or {}).get("chat") is None and kind == "chat":
            self._draw_empty(dx)
        else:
            self._draw_chat(st, dx, scroll)

    def _draw_empty(self, dx=0.0):
        c = self.canvas
        c.create_rectangle(dx, 0, dx + self.w, self.h, fill=_TG_BG, outline="")
        self._draw_status(dx, with_header=True)
        c.create_text(dx + self.w / 2, self.h / 2 - 10, anchor="center",
                      text="Telegram", font=self._f_b, fill="white")
        c.create_text(dx + self.w / 2, self.h / 2 + 16, anchor="center",
                      text="Нет открытых чатов\nзапустите прогрев — здесь появятся экраны",
                      font=self._f_sm, fill=_TG_MUTED, justify="center")

    def _draw_status(self, dx, with_header=False):
        c = self.canvas
        W = self.w
        if with_header:
            c.create_rectangle(dx, 0, dx + W, self.STATUS_H + self.HEADER_H, fill=_TG_HEADER, outline="")
        c.create_text(dx + 12, 10, anchor="w", text=time.strftime("%H:%M"),
                      font=self._f_bsm, fill="white")
        # 5G + signal bars + battery (right side)
        c.create_text(dx + W - 74, 10, anchor="e", text="5G", font=self._f_bsm, fill="white")
        bx = dx + W - 70
        for i in range(4):
            bh = 4 + i * 3
            c.create_rectangle(bx + i * 5, 15 - bh, bx + i * 5 + 3, 15, fill="#c7d3e0", outline="")
        kx = dx + W - 46
        c.create_rectangle(kx, 5, kx + 20, 15, fill="", outline="#8fa3b8", width=1)
        c.create_rectangle(kx + 2, 7, kx + 13, 13, fill="#c7d3e0", outline="")
        c.create_rectangle(kx + 21, 8, kx + 23, 12, fill="#8fa3b8", outline="")
        # camera punch-hole
        c.create_oval(dx + W / 2 - 5, 5, dx + W / 2 + 5, 15, fill="#05070a", outline="")
        c.create_oval(dx + W / 2 - 2, 8, dx + W / 2 + 2, 12, fill="#1d2735", outline="")

    def _draw_avatar(self, cx, cy, r, chat):
        c = self.canvas
        if not chat:
            c.create_oval(cx - r, cy - r, cx + r, cy + r, fill="#33415c", outline="")
            return
        img = None
        if chat.get("photo"):
            img = self._avatar_image(chat["photo"], size=max(16, int(r * 2)))
        if img is not None:
            c.create_image(cx, cy, image=img, anchor="center")
            return
        seed = sum(ord(ch) for ch in str(chat.get("title") or "?"))
        color = _AVATAR_COLORS[seed % len(_AVATAR_COLORS)]
        c.create_oval(cx - r, cy - r, cx + r, cy + r, fill=color, outline="")
        initials = chat.get("initials") or ""
        if not initials:
            words = [w for w in str(chat.get("title") or "").replace("@", " ").split() if w]
            initials = "".join(w[0].upper() for w in words[:2]) or "?"
        c.create_text(cx, cy, anchor="center", text=initials[:2],
                      font=self._f_bsm, fill="white")

    def _draw_header_icons(self, dx, cy):
        c = self.canvas
        W = self.w
        # search: circle + handle
        sx = dx + W - 48
        c.create_oval(sx - 6, cy - 6, sx + 6, cy + 6, outline="#c7d3e0", width=2)
        c.create_line(sx + 4, cy + 4, sx + 9, cy + 9, fill="#c7d3e0", width=2)
        # three dots
        for i in range(3):
            yy = cy - 8 + i * 8
            c.create_oval(dx + W - 18, yy - 2, dx + W - 14, yy + 2, fill="#c7d3e0", outline="")

    def _draw_chat(self, st, dx, scroll):
        c = self.canvas
        W, H = self.w, self.h
        c.create_rectangle(dx, 0, dx + W, H, fill=_TG_BG, outline="")
        chat = st.get("chat") or {}
        items, total = self._layout_chat(st)
        vp_top = self.STATUS_H + self.HEADER_H
        vp_bottom = H - self.INPUT_ZONE_H
        maxoff = max(0.0, total - (vp_bottom - vp_top))
        eff_scroll = max(0.0, min(float(scroll or 0.0), maxoff))
        y = vp_bottom - 8 - eff_scroll - total
        for kind, payload, lay, ih in items:
            if kind == "date":
                label = payload
                tw = self._f_tiny.measure(label) + 20
                self._rr(dx + (W - tw) / 2, y + 3, dx + (W + tw) / 2, y + 23, 10, _TG_PILL)
                c.create_text(dx + W / 2, y + 13, anchor="center", text=label,
                              font=self._f_tiny, fill="#c7d3e0")
                y += ih
            else:
                m = payload
                bw = lay["bw"]
                bx = dx + W - 10 - bw if m.get("out") else dx + 10
                self._draw_bubble(m, lay, bx, y, dx)
                y += ih + 3
                if m.get("reactions"):
                    y += 13
        # header (opaque, covers message overflow)
        c.create_rectangle(dx, 0, dx + W, vp_top, fill=_TG_HEADER, outline="")
        c.create_line(dx + 20, vp_top - 26, dx + 11, vp_top - 18, fill="white", width=2)
        c.create_line(dx + 11, vp_top - 18, dx + 20, vp_top - 10, fill="white", width=2)
        self._draw_avatar(dx + 48, vp_top - 18, 17, chat)
        title_max = W - 118
        title = self._truncate(chat.get("title") or "Telegram", self._f_b, title_max)
        c.create_text(dx + 74, vp_top - 30, anchor="w", text=title, font=self._f_b, fill="white")
        sub = chat.get("subtitle") or ""
        if sub:
            c.create_text(dx + 74, vp_top - 10, anchor="w", text=self._truncate(sub, self._f_tiny, title_max),
                          font=self._f_tiny, fill=_TG_MUTED)
        self._draw_header_icons(dx, vp_top - 18)
        # status bar on top of header
        self._draw_status(dx)
        # input zone (opaque)
        c.create_rectangle(dx, vp_bottom, dx + W, H, fill=_TG_BG, outline="")
        self._draw_input(st, dx)
        # home indicator
        self._rr(dx + W / 2 - 35, H - 9, dx + W / 2 + 35, H - 4, 2, "#5b6b7d")
        # error toast (top, under header)
        now = self._now_ms()
        if self._toast_text and now < self._toast_until:
            tw = self._f_sm.measure(self._toast_text) + 28
            ty = vp_top + 8
            self._rr(dx + (W - tw) / 2, ty, dx + (W + tw) / 2, ty + 30, 15, "#232f42", outline="#31445c")
            c.create_text(dx + W / 2, ty + 15, anchor="center", text=self._truncate(self._toast_text, self._f_sm, tw - 16),
                          font=self._f_sm, fill="white")
        if self._demo:
            self._rr(dx + 8, vp_top + 8, dx + 66, vp_top + 28, 10, "#b45309")
            c.create_text(dx + 37, vp_top + 18, anchor="center", text="ДЕМО",
                          font=self._f_bsm, fill="white")

    def _draw_input(self, st, dx):
        c = self.canvas
        W, H = self.w, self.h
        y0 = H - self.INPUT_ZONE_H + 8
        y1 = H - 18
        cy = (y0 + y1) / 2
        self._rr(dx + 8, y0, dx + W - 8, y1, 22, _TG_HEADER)
        # smiley icon (drawn)
        sx = dx + 24
        c.create_oval(sx - 8, cy - 8, sx + 8, cy + 8, outline=_TG_MUTED, width=1)
        c.create_oval(sx - 4, cy - 3, sx - 2, cy - 1, fill=_TG_MUTED, outline="")
        c.create_oval(sx + 2, cy - 3, sx + 4, cy - 1, fill=_TG_MUTED, outline="")
        c.create_arc(sx - 5, cy - 2, sx + 5, cy + 7, start=200, extent=140, outline=_TG_MUTED, width=1, style="arc")
        now = self._now_ms()
        phase = st.get("phase") or "idle"
        shown_text = ""
        if phase == "typing" and self._typing:
            shown = self._typing_shown(now)
            shown_text = self._typing["full"][:shown]
        tx = dx + 42
        max_w = W - 110
        if shown_text:
            disp = shown_text
            while disp and self._text_width(disp) > max_w:
                disp = disp[:-1]
            c.create_text(tx, cy, anchor="w", text=disp, font=self._f, fill="#eef3f8")
            if (now // 450) % 2 == 0:
                curx = tx + self._text_width(disp) + 1
                c.create_line(curx, cy - 9, curx, cy + 9, fill=_TG_ACCENT, width=2)
            # send button
            bx = dx + W - 28
            c.create_oval(bx - 13, cy - 13, bx + 13, cy + 13, fill=_TG_ACCENT, outline="")
            c.create_polygon([(bx - 6, cy - 4), (bx + 8, cy), (bx - 6, cy + 4), (bx - 2, cy)],
                             fill="white", outline="")
        else:
            c.create_text(tx, cy, anchor="w", text="Сообщение", font=self._f, fill=_TG_MUTED)
            # mic icon (drawn)
            mx = dx + W - 28
            self._rr(mx - 4, cy - 10, mx + 4, cy + 2, 4, _TG_MUTED)
            c.create_arc(mx - 8, cy - 8, mx + 8, cy + 10, start=180, extent=180, outline=_TG_MUTED, width=2, style="arc")
            c.create_line(mx, cy + 9, mx, cy + 12, fill=_TG_MUTED, width=2)

    def _draw_bubble(self, m, lay, x, y, dx=0.0):
        c = self.canvas
        out = bool(m.get("out"))
        fill = _TG_OUT if out else _TG_IN
        bw, bh = lay["bw"], lay["bh"]
        self._rr(x, y, x + bw, y + bh, 10, fill)
        # tail
        if out:
            c.create_polygon([(x + bw - 13, y + bh - 2), (x + bw + 5, y + bh + 3), (x + bw - 3, y + bh - 9)],
                             fill=fill, outline="")
        else:
            c.create_polygon([(x + 13, y + bh - 2), (x - 5, y + bh + 3), (x + 3, y + bh - 9)],
                             fill=fill, outline="")
        ty = y + lay["pad_top"]
        if lay.get("photo"):
            pw, ph = lay["photo"]
            im = self._photo_image(m["photo"], pw + 24, ph + 24) if m.get("photo") else None
            if im is not None:
                img, iw, ih = im
                c.create_image(x + lay["pad_x"] + iw / 2, ty + ih / 2, image=img, anchor="center")
                ty += ih + 5
            else:
                self._rr(x + lay["pad_x"], ty, x + lay["pad_x"] + pw, ty + ph, 10, "#223146")
                c.create_text(x + lay["pad_x"] + pw / 2, ty + ph / 2, anchor="center",
                              text="фото", font=self._f_sm, fill=_TG_MUTED)
                ty += ph + 5
        cx = x + lay["pad_x"]
        for runs, _lw in lay["lines"]:
            rx = cx
            for chunk, is_e, cw in runs:
                if is_e:
                    im = _emoji_img(chunk, 13)
                    if im is not None:
                        img, iw, ih = im
                        c.create_image(rx + iw / 2, ty + lay["line_h"] / 2, image=img, anchor="center")
                    else:
                        c.create_text(rx, ty - 1, anchor="nw", text=chunk, font=self._f_emoji, fill="#eef3f8")
                elif chunk:
                    c.create_text(rx, ty - 1, anchor="nw", text=chunk, font=self._f, fill="#eef3f8")
                rx += cw
            ty += lay["line_h"]
        if lay.get("time_txt"):
            if lay["time_below"]:
                c.create_text(x + bw - lay["pad_x"], y + bh - 6, anchor="se",
                              text=lay["time_txt"], font=self._f_tiny, fill=_TG_TIME)
            else:
                c.create_text(x + bw - lay["pad_x"], y + bh - 6, anchor="se",
                              text=lay["time_txt"], font=self._f_tiny, fill=_TG_TIME)
        # reactions pill under the bubble
        reacts = m.get("reactions") or []
        if reacts:
            px = x + 8 if not out else x + bw - 8
            py = y + bh - 9
            for r in reacts:
                emo = str(r.get("emoji") or "")
                cnt = str(r.get("count") or 1)
                im = _emoji_img(emo, 11) if emo else None
                ew = im[1] if im else self._f_emoji_sm.measure(emo)
                pw = ew + self._f_tiny.measure(cnt) + 14
                rx0 = px if not out else px - pw
                self._rr(rx0, py, rx0 + pw, py + 19, 9, "#223146",
                         outline=_TG_ACCENT if r.get("me") else "")
                if im is not None:
                    c.create_image(rx0 + 7 + im[1] / 2, py + 10, image=im[0], anchor="center")
                elif emo:
                    c.create_text(rx0 + 7, py + 9, anchor="w", text=emo, font=self._f_emoji_sm, fill="white")
                c.create_text(rx0 + 7 + ew + 2, py + 10, anchor="w", text=cnt, font=self._f_tiny, fill="white")
                px = rx0 + pw + 5 if not out else rx0 - 5

    def _draw_list(self, st, dx):
        c = self.canvas
        W, H = self.w, self.h
        c.create_rectangle(dx, 0, dx + W, H, fill=_TG_BG, outline="")
        c.create_rectangle(dx, 0, dx + W, self.STATUS_H + 44, fill=_TG_HEADER, outline="")
        self._draw_status(dx)
        c.create_text(dx + 16, self.STATUS_H + 22, anchor="w", text="Telegram",
                      font=tkfont.Font(family="Segoe UI", size=17, weight="bold"), fill="white")
        self._draw_header_icons(dx, self.STATUS_H + 22)
        y = self.STATUS_H + 44
        for idx, ch in enumerate(st.get("chats") or []):
            if idx == self._demo_tap:
                c.create_rectangle(dx, y, dx + W, y + 64, fill="#1d2b3d", outline="")
            self._draw_avatar(dx + 34, y + 32, 20, ch)
            c.create_text(dx + 64, y + 20, anchor="w",
                          text=self._truncate(ch.get("title") or "", self._f_b, W - 140),
                          font=self._f_b, fill="white")
            c.create_text(dx + 64, y + 42, anchor="w",
                          text=self._truncate(ch.get("last") or "", self._f_sm, W - 110),
                          font=self._f_sm, fill=_TG_MUTED)
            c.create_text(dx + W - 12, y + 18, anchor="e", text=str(ch.get("time") or ""),
                          font=self._f_tiny, fill=_TG_MUTED)
            unread = int(ch.get("unread") or 0)
            if unread:
                tw = max(20, self._f_tiny.measure(str(unread)) + 12)
                self._rr(dx + W - 12 - tw, y + 34, dx + W - 12, y + 52, 9, _TG_ACCENT)
                c.create_text(dx + W - 12 - tw / 2, y + 43, anchor="center", text=str(unread),
                              font=self._f_tiny, fill="white")
            y += 64

    def _draw_corner_cuts(self):
        import math

        c = self.canvas
        W, H = self.w, self.h
        r = 20
        cut = BG
        corners = [(0, 0, 0), (W, 0, 90), (W, H, 180), (0, H, 270)]
        for cx0, cy0, base in corners:
            cx = min(max(cx0, r), W - r)
            cy = min(max(cy0, r), H - r)
            pts = [(cx0, cy0)]
            for a in range(base, base + 91, 18):
                rad = math.radians(a)
                pts.append((cx + r * math.cos(rad), cy + r * math.sin(rad)))
            pts.append((cx0, cy0))
            c.create_polygon(pts, fill=cut, outline="")



# ===== Телефон на встроенном WebView2 (дочерний HWND в Tk-слоте; шаг 1 — список чатов) =====
_WV_RUNTIME = {}
_WV_ENV_STATE = {"task": None, "env": None, "error": None}


def _wv_log(msg):
    try:
        logp = _warm_cache_path("webview.log")
        if logp is not None:
            logp.parent.mkdir(parents=True, exist_ok=True)
            with open(logp, "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
                f.flush()
    except Exception:
        pass


def _wv_dll_locations():
    """Locate Microsoft.Web.WebView2.Core.dll + WebView2Loader.dll (bundled via pywebview)."""
    bases = []
    try:
        import webview as _wv_mod

        bases.append(Path(_wv_mod.__file__).resolve().parent / "lib")
    except Exception:
        pass
    _mp = getattr(sys, "_MEIPASS", None)
    if _mp:
        bases.append(Path(_mp) / "webview" / "lib")
    try:
        bases.append(Path(sys.executable).resolve().parent / "webview" / "lib")
    except Exception:
        pass
    tried = []
    for base in bases:
        core = base / "Microsoft.Web.WebView2.Core.dll"
        loader = base / "runtimes" / "win-x64" / "native" / "WebView2Loader.dll"
        tried.append(str(base))
        if core.exists() and loader.exists():
            return base, core, loader
    raise RuntimeError("не найдены DLL WebView2 в сборке (искал: " + "; ".join(tried) + ")")


def _wv_import_clr():
    """STA-init this thread, then import clr with explicit runtime fallbacks.

    pythonnet starts its runtime by CoInitializeEx(MTA) on the calling thread;
    WebView2 environment creation then dies with RPC_E_CHANGED_MODE
    (0x80010106) because it requires STA. Initializing the thread as STA
    *before* the first clr import makes pythonnet tolerate the existing
    apartment and WebView2 can create its environment. The HRESULT is kept
    in _WV_RUNTIME["com_hr"] for the in-slot diagnostics.
    """
    if sys.platform.startswith("win") and not _WV_RUNTIME.get("_com_tried"):
        _WV_RUNTIME["_com_tried"] = True
        try:
            import ctypes

            _hr = ctypes.windll.ole32.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
            _WV_RUNTIME["com_hr"] = int(_hr) & 0xFFFFFFFF
            _wv_log(f"CoInitializeEx(STA) на потоке Tk: HRESULT=0x{_WV_RUNTIME['com_hr']:08X}")
        except Exception as e:
            _wv_log(f"CoInitializeEx(STA) не выполнился: {e}")
    try:
        import clr

        return clr
    except Exception as e_first:
        last = e_first
        for _mode in ("netfx", "coreclr"):
            try:
                from pythonnet import load as _pn_load

                _pn_load(_mode)
                import clr

                return clr
            except Exception as e:
                last = e
        raise RuntimeError(f"import clr (pythonnet) [обычный старт и netfx/coreclr]: {last}")


def _wv_load_runtime():
    if _WV_RUNTIME.get("env_cls") is not None:
        return _WV_RUNTIME
    try:
        clr = _wv_import_clr()
    except Exception as e:
        raise RuntimeError(f"этап 1/4 {_wv_import_clr.__name__}: {e}")
    _wv_log("этап 1/4 OK: pythonnet/clr загружен")
    try:
        base, core_dll, loader_dll = _wv_dll_locations()
    except Exception as e:
        raise RuntimeError(f"этап 2/4 поиск DLL WebView2: {e}")
    _wv_log(f"этап 2/4 OK: DLL WebView2 найдены в {base}")
    try:
        if sys.platform.startswith("win"):
            for _d in (str(loader_dll.parent), str(base)):
                try:
                    os.add_dll_directory(_d)
                except Exception:
                    pass
        clr.AddReference(str(core_dll))
    except Exception as e:
        raise RuntimeError(f"этап 3/4 загрузка Microsoft.Web.WebView2.Core.dll: {e}")
    _wv_log("этап 3/4 OK: Microsoft.Web.WebView2.Core.dll загружена")
    try:
        from Microsoft.Web.WebView2.Core import CoreWebView2Environment, CoreWebView2HostResourceAccessKind
    except Exception as e:
        raise RuntimeError(f"этап 4/4 типы WebView2.Core: {e}")
    _WV_RUNTIME.update(env_cls=CoreWebView2Environment, kind_cls=CoreWebView2HostResourceAccessKind, lib_base=base)
    _wv_log("этап 4/4 OK: типы WebView2.Core получены")
    return _WV_RUNTIME


class _WarmWebViewPhone:
    """Chat-list phone on a child WebView2 controller parented to a Tk frame HWND.

    All WebView2 calls run on the Tk thread; async creation is polled with
    after() so the UI (and the Telethon thread) never block. Every failure is
    reported via app._warm_webview_failed (webview.log + toast + in-slot label).
    """

    def __init__(self, app, host_frame):
        self.app = app
        self.host = host_frame
        self._controller = None
        self._core = None
        self._ready = False
        self._failed = False
        self._started = False
        self._last_json = None
        self._pending = None
        self._resize_after = None
        self._poll_after = None
        self._deadline = 0
        self._slot_w = None
        self._ctrl_task = None
        self._rect_cls = None
        self._nav_stage = None
        self._test_ok = False
        self._last_bounds_logged = None
        self._event_delegates = []
        self._nav_after = None
        self._nav_after2 = None
        try:
            host_frame.bind("<Configure>", lambda e: self._schedule_resize())
        except Exception:
            pass

    def _fail(self, reason):
        if self._failed:
            return
        self._failed = True
        try:
            self.app._warm_webview_failed(reason, self._slot_w)
        except Exception:
            pass

    def _diag(self, msg, bad=False):
        try:
            self.app._warm_webview_diag(msg, self._slot_w, bad=bad)
        except Exception:
            pass

    def start(self):
        if self._started:
            return
        self._started = True
        self._deadline = time.time() + 30
        self._diag("старт: загрузка pythonnet и DLL WebView2…")
        _wv_load_runtime()  # raises RuntimeError naming the failed stage (fast, sync)
        _com_hr = _WV_RUNTIME.get("com_hr")
        if _com_hr is not None:
            self._diag(f"COM на потоке Tk: CoInitializeEx(STA) = 0x{_com_hr:08X}")
            if _com_hr == 0x80010106:
                raise RuntimeError(
                    "поток Tk уже инициализирован как MTA (RPC_E_CHANGED_MODE): WebView2 требует STA — "
                    "нужен выделенный STA-поток для контроллера")
        self._diag("pythonnet и DLL WebView2 загружены; создаю среду WebView2…")
        self._poll_env()

    def _poll_env(self):
        if self._failed:
            return
        st = _WV_ENV_STATE
        if st["env"] is not None:
            self._start_controller(st["env"])
            return
        if st["error"]:
            self._fail(f"среда WebView2: {st['error']}")
            return
        if st["task"] is None:
            try:
                profile = _warm_cache_path("webview2_profile")
                profile.mkdir(parents=True, exist_ok=True)
                _opts = None
                try:
                    from Microsoft.Web.WebView2.Core import CoreWebView2EnvironmentOptions

                    _opts = CoreWebView2EnvironmentOptions()
                    _opts.AdditionalBrowserArguments = "--disable-gpu"
                except Exception as e:
                    self._diag(f"опции среды WebView2 (--disable-gpu) недоступны: {e}", bad=True)
                st["task"] = _WV_RUNTIME["env_cls"].CreateAsync(None, str(profile), _opts)
                if _opts is not None:
                    self._diag("среда WebView2: аргумент --disable-gpu задан")
            except Exception as e:
                st["error"] = f"CreateAsync: {e}"
                self._fail(f"среда WebView2: {st['error']}")
                return
        task = st["task"]
        try:
            done = bool(task.IsCompleted)
        except Exception as e:
            self._fail(f"среда WebView2 (проверка задачи): {e}")
            return
        if done:
            exc = None
            try:
                exc = task.Exception
            except Exception:
                exc = None
            if exc is not None:
                st["error"] = str(exc)
                self._fail(f"среда WebView2: {exc}")
                return
            st["env"] = task.Result
            _wv_log("среда WebView2 создана")
            self._diag("среда WebView2 создана; создаю контроллер…")
            self._start_controller(st["env"])
            return
        if time.time() > self._deadline:
            st["error"] = "таймаут 30 c"
            self._fail("среда WebView2: таймаут создания (30 c)")
            return
        self._poll_after = self.app.after(120, self._poll_env)

    def _start_controller(self, env):
        if self._failed or self._controller is not None:
            return
        try:
            hwnd = int(self.host.winfo_id())
        except Exception as e:
            self._fail(f"HWND слота телефона: {e}")
            return
        try:
            from System import IntPtr as _IntPtr

            _hwnd_arg = _IntPtr(hwnd)
        except Exception:
            _hwnd_arg = hwnd
        self._diag(f"HWND слота получен ({hwnd}; аргумент {type(_hwnd_arg).__name__}); создаю контроллер WebView2…")
        try:
            self._ctrl_task = env.CreateCoreWebView2ControllerAsync(_hwnd_arg)
        except Exception as e:
            self._fail(f"создание контроллера WebView2: {e}")
            return
        self._deadline = time.time() + 30
        self._poll_controller()

    def _poll_controller(self):
        if self._failed:
            return
        task = self._ctrl_task
        if task is None:
            return
        try:
            done = bool(task.IsCompleted)
        except Exception as e:
            self._fail(f"контроллер WebView2 (проверка задачи): {e}")
            return
        if done:
            exc = None
            try:
                exc = task.Exception
            except Exception:
                exc = None
            if exc is not None:
                self._fail(f"контроллер WebView2: {exc}")
                return
            self._on_controller(task.Result)
            return
        if time.time() > self._deadline:
            self._fail("контроллер WebView2: таймаут создания (30 c)")
            return
        self._poll_after = self.app.after(120, self._poll_controller)

    def _wv_subscribe(self, obj, event_name, handler, delegate_type_names=()):
        """Subscribe with an EXPLICITLY KEPT delegate object.

        pythonnet event delegates whose managed wrapper gets garbage-collected
        crash the process (access violation) when the native side fires the
        event. The delegate (and the bound handler) are stored on self for the
        phone's whole lifetime, so they can never be collected.
        """
        _delegate = None
        for _tn in delegate_type_names:
            try:
                _tmod = __import__("Microsoft.Web.WebView2.Core", fromlist=[_tn])
                _delegate = getattr(_tmod, _tn)(handler)
                break
            except Exception:
                _delegate = None
        if _delegate is None:
            _delegate = handler
        self._event_delegates.append(_delegate)
        if _delegate is not handler:
            self._event_delegates.append(handler)
        try:
            _ev = getattr(obj, event_name)
            _ev += _delegate
            self._diag(f"событие {event_name} подписано (делегат сохранён от GC)")
            return True
        except Exception as e:
            self._diag(f"событие {event_name} не подписано: {e}", bad=True)
            return False

    def _on_controller(self, controller):
        try:
            self._controller = controller
            core = controller.CoreWebView2
            self._core = core
            self._diag("контроллер WebView2 создан")
            try:
                controller.IsVisible = True
            except Exception:
                pass
            try:
                core.Settings.IsWebMessageEnabled = True
            except Exception:
                pass
            kind = _WV_RUNTIME["kind_cls"]
            webroot = _phone_web.ensure_webroot()
            media_root = _warm_cache_path("")
            core.SetVirtualHostNameToFolderMapping("app.local", str(webroot), kind.Allow)
            core.SetVirtualHostNameToFolderMapping("media.local", str(media_root), kind.Allow)
            # v1.2.6 (crash hunt): NO NavigationCompleted / DOMContentLoaded /
            # WebMessageReceived subscriptions and NO JS hook. v1.2.5 died
            # right after the first Navigate — the prime suspect is a pythonnet
            # delegate collected by GC before the first event fired. Only the
            # two process-failure events stay, with kept-alive delegates:
            # BrowserProcessExited belongs to the ENVIRONMENT, ProcessFailed
            # belongs to CoreWebView2. Navigation is sequenced by Tk timers.
            _env = _WV_ENV_STATE.get("env")
            if _env is not None:
                self._wv_subscribe(_env, "BrowserProcessExited", self._on_browser_exited,
                                   ("CoreWebView2BrowserProcessExitedEventHandler", "CoreWebView2BrowserExitedEventHandler"))
            self._wv_subscribe(core, "ProcessFailed", self._on_process_failed,
                               ("CoreWebView2ProcessFailedEventHandler",))
            try:
                self._rect_cls = type(controller.Bounds)
            except Exception:
                self._rect_cls = None
            self._do_resize()
            self._nav_stage = "test"
            core.Navigate("https://app.local/test.html")
            self._diag("открываю ТЕСТОВУЮ страницу (test.html)…")
            self._ready = True
            if self._pending is not None:
                self._push(self._pending)
            try:
                self._nav_after = self.app.after(1500, self._advance_to_phone)
            except Exception:
                pass
        except Exception as e:
            self._fail(f"инициализация страницы телефона: {e}")

    def _advance_to_phone(self):
        # Timed sequencing (no navigation events): the test page had ~1.5 s.
        self._nav_after = None
        if self._failed or self._nav_stage == "phone":
            return
        self._test_ok = True
        self._nav_stage = "phone"
        self._last_json = None
        self._diag("открываю страницу телефона (phone.html)…")
        try:
            self._core.Navigate("https://app.local/phone.html")
        except Exception as e:
            self._fail(f"Navigate на страницу телефона: {e}")
            return
        try:
            self._nav_after2 = self.app.after(1200, self._after_phone_nav)
        except Exception:
            pass

    def _after_phone_nav(self):
        self._nav_after2 = None
        if self._failed:
            return
        self._last_json = None
        try:
            if self._controller is not None:
                self._controller.IsVisible = True
        except Exception:
            pass
        self._schedule_resize()
        if self._pending is not None:
            self._push(self._pending)
        self._diag("страница телефона открыта (навигация по таймеру, без событий)")

    def _on_browser_exited(self, sender, args):
        self._diag("Браузерный процесс WebView2 завершился (среда)", bad=True)

    def _on_process_failed(self, sender, args):
        try:
            kind = str(args.ExitKind)
        except Exception:
            kind = "?"
        try:
            reason = str(args.Reason)
        except Exception:
            reason = "?"
        self._diag(f"Процесс страницы упал (ProcessFailed): kind={kind} reason={reason}", bad=True)

    def set_state(self, payload):
        if self._failed or payload is None:
            return
        if not self._ready:
            self._pending = payload
            return
        self._push(payload)

    def _push(self, payload):
        try:
            import json as _json

            text = _json.dumps(payload, ensure_ascii=False)
        except Exception:
            return
        if text == self._last_json:
            return
        self._last_json = text
        try:
            self._core.PostWebMessageAsJson(text)
        except Exception as e:
            self._fail(f"отправка состояния на страницу: {e}")

    def set_visible(self, visible):
        if self._controller is None or self._failed:
            return
        try:
            self._controller.IsVisible = bool(visible)
        except Exception:
            pass
        if visible:
            self._schedule_resize()

    def _schedule_resize(self):
        if self._resize_after is not None:
            try:
                self.app.after_cancel(self._resize_after)
            except Exception:
                pass
            self._resize_after = None
        try:
            self._resize_after = self.app.after(60, self._do_resize)
        except Exception:
            pass

    def _do_resize(self):
        self._resize_after = None
        if self._controller is None or self._failed:
            return
        try:
            import ctypes

            class _RECT(ctypes.Structure):
                _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                            ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

            rect = _RECT()
            if not ctypes.windll.user32.GetClientRect(int(self.host.winfo_id()), ctypes.byref(rect)):
                return
            w = max(10, int(rect.right - rect.left))
            h = max(10, int(rect.bottom - rect.top))
            rect_cls = self._rect_cls or _WV_RUNTIME.get("Rectangle")
            if rect_cls is None:
                try:
                    rect_cls = type(self._controller.Bounds)
                except Exception:
                    rect_cls = None
            if rect_cls is None:
                try:
                    from System.Drawing import Rectangle as rect_cls

                    _WV_RUNTIME["Rectangle"] = rect_cls
                except Exception:
                    return
            self._rect_cls = rect_cls
            self._controller.Bounds = rect_cls(0, 0, w, h)
            _bounds = (w, h)
            if _bounds != self._last_bounds_logged:
                self._last_bounds_logged = _bounds
                try:
                    _rb = str(self._controller.Bounds)
                except Exception:
                    _rb = "?"
                self._diag(f"контроллер WebView2: размер {w}x{h} (Bounds={_rb})")
        except Exception:
            pass  # transient during layout; the next Configure retries

    def destroy(self):
        for _attr in ("_nav_after", "_nav_after2"):
            _aid = getattr(self, _attr, None)
            if _aid is not None:
                try:
                    self.app.after_cancel(_aid)
                except Exception:
                    pass
                setattr(self, _attr, None)
        try:
            if self._controller is not None:
                self._controller.Close()
        except Exception:
            pass
        self._controller = None
        self._core = None
        self._ready = False



class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("net_error_bot · защищённая панель")
        self.geometry("1180x760")
        self.minsize(980, 640)
        self.configure(fg_color=BG)
        install_global_paste(self)  # Ctrl+V/C/X/A everywhere, incl. dialogs
        try:
            from core.paths import resource_path
            self.iconbitmap(str(resource_path("assets/icon.ico")))
        except Exception:
            pass
        self._tab_cache: dict = {}
        self.api = None  # created after the embedded server is up (see _boot)
        self.tunnel_url = ""
        self.tunnel_proc = None
        self.hist: list[dict] = []
        self.current_tab = "dashboard"
        self.nav_buttons: dict[str, ctk.CTkButton] = {}
        # Show the window FIRST, then start the embedded server in a background
        # thread. Starting it synchronously here meant a slow/failed start left
        # the user staring at nothing (windowed exe + SystemExit = silent exit).
        self._boot_stage = "Подготовка…"
        self._boot_started = time.time()
        self._boot_done = False
        self.lbl_startup = ctk.CTkLabel(
            self,
            text="⏳ Запускаю встроенный сервер…\nПервый запуск может занять до 30 секунд, не кликай несколько раз подряд.",
            font=("Segoe UI", 16), text_color=ACCENT,
        )
        self.lbl_startup.pack(expand=True)
        self.update_idletasks()
        self.update()
        self.after(1000, self._boot_tick)
        threading.Thread(target=self._boot, daemon=True, name="neterror-boot").start()

    def _refresh_splash(self):
        elapsed = _format_elapsed(int(time.time() - self._boot_started))
        self.lbl_startup.configure(
            text=f"⏳ {self._boot_stage}\nПрошло уже {elapsed} — не кликай несколько раз подряд."
        )

    def _boot_tick(self):
        if self._boot_done:
            return
        self._refresh_splash()
        self.after(1000, self._boot_tick)

    def _boot(self):
        """Background startup: embedded server + API client, then show login."""
        def progress(text: str):
            self._boot_stage = text
            self.after(0, self._refresh_splash)

        try:
            from client.local_server import log_startup, start_local_server
            local_url = start_local_server(8765, progress=progress)
            progress("Определяю HWID этого компьютера…")
            api = ClientAPI(local_url)
            log_startup(f"GUI boot OK, server={local_url}, hwid={api.hwid}")
        except Exception as e:  # noqa: BLE001 - surfaced in the UI + log
            try:
                from client.local_server import log_startup
                log_startup(f"GUI boot FAILED: {e!r}")
            except Exception:
                pass
            self.after(0, lambda: self._on_boot_error(str(e)))
            return
        self.after(0, lambda: self._on_boot_ready(api))

    def _on_boot_ready(self, api):
        self._boot_done = True
        self.api = api
        # Remembered session? Enter silently, without asking the password.
        # The server accepts the resume only from the same IP as the last
        # password login; from another IP it asks for the password again.
        sess = api.load_session() if hasattr(api, "load_session") else {}
        if sess.get("token"):
            self.lbl_startup.configure(
                text="🔁 Проверяю сохранённый вход…\nЕсли всё ок — пароль вводить не нужно.")
            threading.Thread(target=self._auto_login, daemon=True, name="neterror-autologin").start()
            return
        self.login_screen()

    def _auto_login(self):
        """Silent resume via saved token (same IP). Falls back to the
        password form when there is no usable remembered session."""
        try:
            res = self.api.token_login()
        except Exception:  # noqa: BLE001 - fall back to password form
            res = {"ok": False}
        if res.get("ok"):
            sync = self.api.download_server_data()
            self.after(0, lambda: self.main_screen(sync))
            self.after(0, lambda: self.toast("✅ Вход без пароля — сохранённая сессия (IP совпал)", OK))
            return
        notice = ""
        if res.get("code") == "ip_changed":
            notice = "⚠️ Заметил другой IP-адрес — для безопасности введи пароль заново."
        self.after(0, lambda: self.login_screen(notice))

    def _on_boot_error(self, message: str):
        self._boot_done = True
        from tkinter import messagebox

        from core.paths import DATA_DIR

        self.lbl_startup.configure(
            text=f"❌ Не удалось запустить встроенный сервер.\n{message}\n\nПодробный лог: {DATA_DIR / 'startup.log'}",
            text_color=BAD,
        )
        messagebox.showerror(
            "net_error_bot — ошибка запуска",
            f"Встроенный сервер не запустился.\n\n{message}\n\nЛог записан в:\n{DATA_DIR / 'startup.log'}",
            parent=self,
        )

    # ------------------------------------------------------------------
    # LOGIN
    # ------------------------------------------------------------------
    def login_screen(self, notice: str = ""):
        self._clear()
        frame = ctk.CTkFrame(self, fg_color=CARD, corner_radius=22, border_width=1, border_color="#263554")
        frame.place(relx=0.5, rely=0.5, anchor="center", relwidth=0.42, relheight=0.66)

        ctk.CTkLabel(frame, text="✦  net_error_bot", font=("Segoe UI Bold", 32), text_color=ACCENT).pack(pady=(34, 4))
        ctk.CTkLabel(frame, text="Защищённый доступ · привязка к железу (HWID)\nПароль спрашиваем один раз: с этого же IP дальше пускаем без пароля, с другого IP — снова пароль.",
                     font=("Segoe UI", 12), text_color=MUTED).pack(pady=(0, 24))

        self.e_login = ctk.CTkEntry(frame, placeholder_text="Логин", height=44, corner_radius=10)
        self.e_login.insert(0, "JefwixSS")
        self.e_login.pack(fill="x", padx=44, pady=6)
        enable_paste(self.e_login)
        pass_row = ctk.CTkFrame(frame, fg_color="transparent")
        pass_row.pack(fill="x", padx=44, pady=6)
        self.e_pass = ctk.CTkEntry(pass_row, placeholder_text="Пароль", show="•", height=44, corner_radius=10)
        self.e_pass.pack(side="left", fill="x", expand=True)
        enable_paste(self.e_pass)
        self.btn_pass_eye = ctk.CTkButton(pass_row, text="👁", width=44, height=44, corner_radius=10,
                                          command=self.toggle_password_visibility)
        self.btn_pass_eye.pack(side="left", padx=(8, 0))
        ctk.CTkLabel(frame, text=f"● Встроенный сервер запущен: {self.api.server}",
                     font=("Consolas", 11), text_color=OK).pack(pady=(8, 2))
        ctk.CTkLabel(frame, text=f"Твой HWID:  {self.api.hwid}",
                     font=("Consolas", 11), text_color=MUTED).pack(pady=(4, 2))
        self.lbl_login_status = ctk.CTkLabel(frame, text="", font=("Segoe UI", 12), text_color=BAD)
        self.lbl_login_status.pack()

        b_tun = ctk.CTkButton(frame, text="🌐 Бесплатный HTTPS-домен (Cloudflare)", height=34,
                              corner_radius=9, command=self.enable_tunnel)
        style_button(b_tun)
        b_tun.pack(fill="x", padx=44, pady=(4, 0))

        btn = ctk.CTkButton(frame, text="ВОЙТИ В ПАНЕЛЬ", height=46, corner_radius=12, command=self.do_login)
        style_button(btn, primary=True)
        btn.pack(fill="x", padx=44, pady=(12, 24))
        if notice:
            self.lbl_login_status.configure(text=notice, text_color=ACCENT)
        self.e_login.focus()

    def toggle_password_visibility(self):
        showing = self.e_pass.cget("show") == ""
        self.e_pass.configure(show="•" if showing else "")
        self.btn_pass_eye.configure(text="👁" if showing else "🙈")

    def enable_tunnel(self):
        from client.local_server import start_quick_tunnel
        self.lbl_login_status.configure(text="Подключаю бесплатный Cloudflare-домен…", text_color=ACCENT)
        def work():
            url, proc = start_quick_tunnel(8765)
            self.tunnel_url, self.tunnel_proc = url, proc
            msg = f"✅ Домен: {url}" if url else "⚠️ Не удалось получить домен (локально всё работает)"
            self.after(0, lambda: self.lbl_login_status.configure(text=msg, text_color=OK if url else BAD))
        threading.Thread(target=work, daemon=True).start()

    def do_login(self):
        self.lbl_login_status.configure(text="Проверяем логин, пароль и HWID…", text_color=ACCENT)
        login, password = self.e_login.get().strip(), self.e_pass.get()

        def work():
            res = self.api.login(login, password, bind_hwid=True)
            if not res.get("ok"):
                self.after(0, lambda: self.lbl_login_status.configure(text=res.get("error", "Ошибка входа"), text_color=BAD))
                return
            sync = self.api.download_server_data()
            self.after(0, lambda: self.main_screen(sync))

        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------------
    # MAIN SHELL
    # ------------------------------------------------------------------
    def _clear(self):
        # Logout/login rebuilds the whole UI: forget cached tab frames
        # (they are destroyed with the root children).
        self._tab_cache = {}
        for w in self.winfo_children():
            w.destroy()

    def main_screen(self, sync: dict):
        self._clear()
        grid = ctk.CTkFrame(self, fg_color="transparent")
        grid.pack(fill="both", expand=True, padx=14, pady=14)
        grid.grid_columnconfigure(1, weight=1)
        grid.grid_rowconfigure(1, weight=1)

        sidebar = ctk.CTkFrame(grid, width=230, fg_color=CARD, corner_radius=18, border_width=1, border_color="#263554")
        sidebar.grid(row=0, column=0, rowspan=2, sticky="nsew", padx=(0, 12))
        sidebar.grid_propagate(False)

        ctk.CTkLabel(sidebar, text="✦ net_error_bot", font=("Segoe UI Bold", 19), text_color=ACCENT).pack(pady=(22, 4))
        try:
            from core.paths import resource_path
            _ver = resource_path("VERSION").read_text(encoding="utf-8").strip() or "1.0.0"
        except Exception:
            _ver = "1.0.0"
        ctk.CTkLabel(sidebar, text="v" + _ver,
                     font=("Consolas", 11), text_color=MUTED).pack(pady=(0, 22))

        items = [
            ("dashboard", "🏠  Дашборд"),
            ("__sep1", "ОБЩЕНИЕ"),
            ("monitor", "🛰  Мониторинг"),
            ("ai", "🤖  ИИ-ассистент"),
            ("message", "✍️  ИИ-рассылка"),
            ("__sep2", "АККАУНТЫ"),
            ("accounts", "📱  TG-аккаунты"),
            ("warmup", "🔥  Прогрев"),
            ("proxies_top", "🌐  Прокси"),
            ("campaigns", "📣  Рассылка"),
            ("parsing", "🔎  Парсинг и чаты"),
            ("__sep3", "СИСТЕМА"),
            ("users", "👑  Юзеры и права"),
            ("bot", "🤖  TG-бот ( BotFather )"),
            ("prompt", "📝  Промпт ИИ"),
            ("settings", "⚙️  Настройки"),
            ("update", "⬆️  Обновление"),
        ]
        self._tab_titles: dict = {}
        _compact = False
        try:
            _compact = self.api.get_pref("compact_menu", False) is True
        except Exception:
            pass
        _btn_h, _btn_pady = (34, 2) if _compact else (40, 3)
        for key, label in items:
            if key.startswith("__sep"):
                ctk.CTkLabel(sidebar, text=label, font=("Segoe UI Bold", 10), text_color=MUTED,
                             anchor="w").pack(fill="x", padx=18, pady=(10, 1))
                continue
            b = ctk.CTkButton(sidebar, text=label, height=_btn_h, anchor="w", corner_radius=10,
                              command=lambda k=key: self.show_tab(k))
            style_button(b)
            b.pack(fill="x", padx=14, pady=_btn_pady)
            self.nav_buttons[key] = b
            self._tab_titles[key] = label.strip()

        ctk.CTkButton(sidebar, text="🔑  Сменить пароль", height=38, corner_radius=10,
                      command=self.change_password_dialog).pack(fill="x", padx=14, pady=(14, 4))
        ctk.CTkButton(sidebar, text="🌐  Веб-панель", height=40, corner_radius=10,
                      command=lambda: webbrowser.open(self.api.server + "/")).pack(fill="x", padx=14, pady=(4, 4))
        btn_out = ctk.CTkButton(sidebar, text="🚪  Выйти", height=38, corner_radius=10,
                                command=self.do_logout)
        style_button(btn_out, danger=True)
        btn_out.pack(fill="x", padx=14, pady=(4, 18))

        # Top bar
        top = ctk.CTkFrame(grid, height=58, fg_color=CARD, corner_radius=16, border_width=1, border_color="#263554")
        top.grid(row=0, column=1, sticky="ew", pady=(0, 12))
        top.grid_propagate(False)
        self.lbl_top = ctk.CTkLabel(top, text="", font=("Segoe UI Semibold", 14), text_color=TEXT)
        self.lbl_top.pack(side="left", padx=20)
        self.lbl_conn = ctk.CTkLabel(top, text="● подключено", font=("Segoe UI", 12), text_color=OK)
        self.lbl_conn.pack(side="right", padx=20)

        self.content = ctk.CTkFrame(grid, fg_color=CARD, corner_radius=18, border_width=1, border_color="#263554")
        self.content.grid(row=1, column=1, sticky="nsew")

        # Instant permission sync: founder changes take effect immediately
        self.sync_state()
        self.after(3000, self.poll_state)

        self.show_tab("dashboard")
        status = ("✅ data.db и sessions загружены с сервера" if sync.get("ok")
                  else f"⚠️ Локальный кэш: {sync.get('error', 'не удалось загрузить')}")
        if (self.api.user or {}).get("must_change_password"):
            status = "⚠️ Первый вход: смени пароль кнопкой «🔑 Сменить пароль»"
        self.toast(status, ACCENT if (self.api.user or {}).get("must_change_password") else OK)
        try:
            self._check_update_banner()
        except Exception:
            pass

    def poll_state(self):
        # Runs the /api/state call in a THREAD: doing it on the UI thread
        # froze the window ("Не отвечает") whenever the server was busy
        # (e.g. during warmup) — httpx waited up to the full timeout.
        if not self.api.token:
            return

        def work():
            st = self.api.state()
            err = str(st.get("error", ""))

            def apply():
                if not st.get("ok"):
                    if err.startswith("Нет связи"):
                        self.after(3000, self.poll_state)  # transient: keep session
                        return
                    self.toast("⛔ Доступ отозван основателем", BAD)
                    self.do_logout()
                    return
                if not st.get("enabled"):
                    self.toast("⛔ Доступ отозван основателем", BAD)
                    self.do_logout()
                    return
                if st.get("permissions") != self.api.permissions:
                    self.api.permissions = st["permissions"]
                    self.toast("⚡ Права обновлены основателем — меню перестроено", ACCENT)
                    self._rebuild_nav_visibility()
                self.after(3000, self.poll_state)
            self.after(0, apply)
        threading.Thread(target=work, daemon=True).start()

    def sync_state(self):
        # Render instantly from the login/token-login payload; refresh from
        # the server in a thread (a synchronous me() here froze the UI).
        u = self.api.user or {}
        dome = f"  ·  🌐 {self.tunnel_url}" if getattr(self, "tunnel_url", "") else ""
        self.lbl_top.configure(
            text=f"👤 {u.get('login','?')}  ·  {u.get('role','?').upper()}  ·  {self.api.hwid}{dome}"
        )
        self._rebuild_nav_visibility()

        def work():
            me = self.api.me()
            if not me.get("ok"):
                return

            def apply():
                self.api.permissions = me.get("permissions", self.api.permissions)
                uu = me.get("user", {})
                dome2 = f"  ·  🌐 {self.tunnel_url}" if getattr(self, "tunnel_url", "") else ""
                self.lbl_top.configure(
                    text=f"👤 {uu.get('login','?')}  ·  {uu.get('role','?').upper()}  ·  {self.api.hwid}{dome2}"
                )
                self._rebuild_nav_visibility()
            self.after(0, apply)
        threading.Thread(target=work, daemon=True).start()

    def _rebuild_nav_visibility(self):
        perms = self.api.permissions
        for key, btn in self.nav_buttons.items():
            need = {"users": "users_manage", "bot": "bot_manage", "prompt": "prompt_edit", "settings": "users_manage", "accounts": "accounts", "warmup": "warmup", "campaigns": "campaigns", "parsing": "parsing", "aichat": "settings", "monitor": "accounts"}.get(key)
            if need:
                btn.configure(state="normal" if perms.get(need) else "disabled")

    def change_password_dialog(self):
        d = ctk.CTkToplevel(self)
        d.title("Смена пароля")
        d.geometry("380x300")
        d.configure(fg_color=BG)
        ctk.CTkLabel(d, text="🔑 Смена пароля", font=("Segoe UI Bold", 18), text_color=ACCENT).pack(pady=(20, 10))
        e_old = ctk.CTkEntry(d, placeholder_text="Старый пароль", show="•", height=40)
        e_old.pack(fill="x", padx=26, pady=4)
        enable_paste(e_old)
        e_new = ctk.CTkEntry(d, placeholder_text="Новый пароль (мин. 8 символов)", show="•", height=40)
        e_new.pack(fill="x", padx=26, pady=4)
        enable_paste(e_new)
        lbl = ctk.CTkLabel(d, text="", text_color=BAD)
        lbl.pack()
        def save():
            old_pw, new_pw = e_old.get(), e_new.get()

            def work():
                r = self.api.change_password(old_pw, new_pw)

                def done():
                    if r.get("ok"):
                        self.toast("✅ Пароль изменён", OK)
                        d.destroy()
                    else:
                        lbl.configure(text=r.get("error", "Ошибка"))
                self.after(0, done)
            threading.Thread(target=work, daemon=True).start()
        b = ctk.CTkButton(d, text="Сохранить", height=40, command=save)
        style_button(b, primary=True)
        b.pack(fill="x", padx=26, pady=10)

    def do_logout(self):
        self.api.logout()
        self.login_screen()

    def toast(self, text: str, color: str = OK):
        self.lbl_conn.configure(text=text[:90], text_color=color)

    # Tabs live inside the main window; frames are cached (built once,
    # refresh hook runs on revisit). Stack-style tabs are wrapped in a
    # scrollable frame so the mouse wheel always scrolls the content,
    # even when the window is smaller than the content.
    _TAB_REFRESH = {
        "dashboard": "_dash_refresh", "accounts": "_acc_on_show",
        "warmup": "_warm_refresh", "campaigns": "_camp_refresh_list",
        "parsing": "_parse_refresh", "bot": "refresh_bot_status",
        "monitor": "_mon_refresh_all", "proxies_top": "_ptx_refresh",
    }
    _REBUILD_ON_SHOW = {"users"}  # toggling a user calls show_tab to refresh the list
    _WRAP_SCROLL_TABS = {"dashboard", "proxies_top", "warmup"}  # stack tabs wrapped in a scrollable frame

    def show_tab(self, key: str):
        self._acc_poll_token = getattr(self, "_acc_poll_token", 0) + 1  # stop account-login polling
        self._warm_poll_token = getattr(self, "_warm_poll_token", 0) + 1  # stop warmup-log polling
        if key == "aichat":  # ИИ-переписка now lives inside TG accounts
            self._acc_pending_sub = "ai"
            key = "accounts"
        self.current_tab = key
        try:
            _phones0 = (getattr(self, "_warm_phones", []) or [{}])[0]
            _wv = _phones0.get("webview_phone") if isinstance(_phones0, dict) else None
        except Exception:
            _wv = None
        if _wv is not None:
            try:
                _wv.set_visible(key == "warmup")
            except Exception:
                pass
        for k, b in self.nav_buttons.items():
            style_button(b, primary=(k == key))
        self._show_embedded_frame(key)

    def _run_tab_hook(self, key: str):
        hook_name = self._TAB_REFRESH.get(key)
        hook = getattr(self, hook_name, None) if hook_name else None
        if hook:
            try:
                hook()
            except Exception:
                pass

    def _show_embedded_frame(self, key: str):
        """Tab frame inside the main window content area, cached."""
        cache = getattr(self, "_tab_cache", None)
        if cache is None:
            cache = self._tab_cache = {}
        for fr in cache.values():
            try:
                fr.grid_remove()
            except Exception:
                pass
        try:
            # without weights the tab frame hugs its requested width (tiny column at the left)
            self.content.grid_columnconfigure(0, weight=1)
            self.content.grid_rowconfigure(0, weight=1)
        except Exception:
            pass
        frame = cache.get(key)
        if frame is not None:
            try:
                exists = frame.winfo_exists()
            except Exception:
                exists = False
            if exists and key not in self._REBUILD_ON_SHOW:
                frame.grid(row=0, column=0, sticky="nsew")
                self._run_tab_hook(key)
                return
            try:
                frame.destroy()
            except Exception:
                pass
            cache.pop(key, None)
        frame = ctk.CTkFrame(self.content, fg_color="transparent")
        frame.grid(row=0, column=0, sticky="nsew")
        target = frame
        if key in self._WRAP_SCROLL_TABS:
            target = ctk.CTkScrollableFrame(frame, fg_color="transparent")
            target.pack(fill="both", expand=True)
            try:
                _canvas = target._parent_canvas
                _win_id = target._create_window_id
                _canvas.bind("<Configure>", lambda e, c=_canvas, w=_win_id: c.itemconfigure(w, width=e.width), add="+")
            except Exception:
                pass
        cache[key] = frame  # cache BEFORE building: a builder crash must never
        # leave an orphan frame gridded over other tabs (grid_remove only touches cached frames)
        orig_content = self.content
        self.content = target  # tab builders pack into self.content
        try:
            getattr(self, "tab_" + key)()
        except Exception as exc:  # noqa: BLE001 - one broken tab must not poison the window
            try:
                for ch in list(frame.winfo_children()):
                    ch.destroy()
            except Exception:
                pass
            try:
                ctk.CTkLabel(frame, text=f"⚠️ Вкладка не построилась: {exc}",
                             font=("Segoe UI", 13), text_color=BAD).pack(anchor="w", padx=24, pady=24)
            except Exception:
                pass
            try:
                self.toast(f"Ошибка вкладки «{key}»: {exc}", BAD)
            except Exception:
                pass
        finally:
            self.content = orig_content

    def _show_dashboard_frame(self):
        self._show_embedded_frame("dashboard")

    # ------------------------------------------------------------------
    # TABS
    # ------------------------------------------------------------------
    def tab_dashboard(self):
        f = self.content
        ctk.CTkLabel(f, text="Панель управления", font=("Segoe UI Bold", 24), text_color=TEXT).pack(anchor="w", padx=24, pady=(22, 6))
        ctk.CTkLabel(f, text="Всё хранится на сервере · данные подтягиваются по HWID при входе",
                     font=("Segoe UI", 12), text_color=MUTED).pack(anchor="w", padx=24)

        # Update banner: appears when a newer exe is available on GitHub.
        self._upd_banner_visible = False
        self._pending_upd_info: dict = {}
        self.upd_banner = ctk.CTkFrame(f, fg_color="#2b2110", corner_radius=12, border_width=1, border_color="#a16207")
        self.lbl_upd_banner = ctk.CTkLabel(self.upd_banner, text="", font=("Segoe UI Semibold", 13), text_color="#facc15")
        self.lbl_upd_banner.pack(side="left", padx=16, pady=10)
        _bb = ctk.CTkButton(self.upd_banner, text="⬆️ Обновить сейчас", height=36, corner_radius=9,
                            command=self._banner_update)
        style_button(_bb, primary=True)
        _bb.pack(side="right", padx=12, pady=8)
        self.upd_banner.pack_forget()

        cards = ctk.CTkFrame(f, fg_color="transparent")
        cards.pack(fill="x", padx=24, pady=18)
        self._dash_vals: list = []
        for i, (title, col) in enumerate([("TG АККАУНТЫ", ACCENT),
                                          ("КАМПАНИИ", ACCENT2),
                                          ("ЧАТЫ В БАЗЕ", OK)]):
            c = ctk.CTkFrame(cards, fg_color=CARD2, corner_radius=14, border_width=1, border_color="#2a3a5e")
            c.grid(row=0, column=i, sticky="ew", padx=6, ipadx=14, ipady=16)
            cards.grid_columnconfigure(i, weight=1)
            ctk.CTkLabel(c, text=title, font=("Segoe UI", 10), text_color=MUTED).pack(anchor="w")
            lbl = ctk.CTkLabel(c, text="…", font=("Segoe UI Semibold", 20), text_color=col)
            lbl.pack(anchor="w", pady=(4, 0))
            self._dash_vals.append(lbl)

        self._dash_refresh()

        ctk.CTkLabel(f, text="Быстрые действия", font=("Segoe UI Semibold", 16), text_color=TEXT).pack(anchor="w", padx=24, pady=(6, 10))
        row = ctk.CTkFrame(f, fg_color="transparent")
        row.pack(fill="x", padx=24)
        actions = [
            ("🔄 Синхронизировать данные", lambda: self.run_bg(lambda: self.api.download_server_data(), "Синхронизация завершена")),
            ("🛡 Проверить спам-блок (все)", lambda: self.run_bg(lambda: self.api.run_action("check_spam"), "🛡 Проверяю все аккаунты через @SpamBot… статус — во вкладке TG-аккаунты")),
            ("🔎 ИИ-поиск чатов", lambda: self.run_bg(lambda: self.api.run_action("find_chats"), "ИИ-поиск запущен")),
            ("⬆️ Проверить обновление", lambda: self.show_tab("update")),
        ]
        for i, (label, cmd) in enumerate(actions):
            b = ctk.CTkButton(row, text=label, height=44, corner_radius=10, command=cmd)
            style_button(b, primary=(i == 0))
            b.grid(row=i // 2, column=i % 2, sticky="ew", padx=6, pady=6)
            row.grid_columnconfigure(i % 2, weight=1)

        self.lbl_log = ctk.CTkTextbox(f, height=170, corner_radius=12, fg_color=BG, text_color=MUTED, font=("Consolas", 12))
        self.lbl_log.pack(fill="both", expand=True, padx=24, pady=20)
        self.lbl_log.insert("1.0", "Готово к работе.\n")

    def _dash_refresh(self):
        if not hasattr(self, "_dash_vals"):
            return

        def work():
            try:
                vals = [
                    len(self.api.accounts().get("accounts") or []),
                    len(self.api.campaigns().get("campaigns") or []),
                    len(self.api.chats().get("chats") or []),
                ]
            except Exception:
                return

            def show():
                for lbl, val in zip(getattr(self, "_dash_vals", []), vals):
                    try:
                        lbl.configure(text=str(val))
                    except Exception:
                        pass
            self.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    def _check_update_banner(self):
        """Background version check after login: if a newer exe exists on
        GitHub, show the dashboard banner so the user actually notices
        (the old desktop copy keeps the old version otherwise)."""
        try:
            if self.api.get_pref("autoupdate_check", True) is False or self.api.get_pref("update_banner", True) is False:
                return
        except Exception:
            pass

        def work():
            try:
                info = self.api.check_update()
            except Exception:
                return
            if not update_available(info):
                return

            def show():
                self._pending_upd_info = info
                try:
                    self.lbl_upd_banner.configure(
                        text=f"⬆️ Доступна версия {info.get('latest')} (у тебя {info.get('current')}) — этот файл заменится сам")
                    if not getattr(self, "_upd_banner_visible", False):
                        self.upd_banner.pack(fill="x", padx=24, pady=(12, 0))
                        self._upd_banner_visible = True
                except Exception:
                    pass
            self.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    def _banner_update(self):
        self.show_tab("update")
        # tab_update() may have just been built; _pending_upd_info carries
        # the available version so apply starts without another check.
        if update_available(getattr(self, "_pending_upd_info", {}) or {}):
            self._upd_info = self._pending_upd_info
            self.apply_upd()

    def run_bg(self, fn, ok_msg: str):
        def work():
            res = fn()
            msg = ok_msg if (isinstance(res, dict) and res.get("ok", True)) else str(res.get("error", res))
            self.after(0, lambda: (self.lbl_log.insert("end", f"• {msg}\n"), self.lbl_log.see("end"), self.toast(msg)))
        threading.Thread(target=work, daemon=True).start()

    def tab_ai(self):
        f = self.content
        ctk.CTkLabel(f, text="🤖 ИИ-ассистент (Cloudflare)", font=("Segoe UI Bold", 22), text_color=ACCENT).pack(anchor="w", padx=22, pady=(18, 6))
        ctk.CTkLabel(f, text="Любое действие можно откатить кнопкой ниже или командой «откати #ID»",
                     font=("Segoe UI", 12), text_color=MUTED).pack(anchor="w", padx=22)

        self.chat_box = ctk.CTkTextbox(f, corner_radius=14, fg_color=BG, text_color=TEXT, font=("Segoe UI", 13))
        self.chat_box.pack(fill="both", expand=True, padx=22, pady=12)
        self.chat_box.configure(state="disabled")

        bar = ctk.CTkFrame(f, fg_color="transparent")
        bar.pack(fill="x", padx=22, pady=(0, 10))
        self.e_ai = ctk.CTkEntry(bar, placeholder_text="Напиши задачу ассистенту…", height=44, corner_radius=10)
        enable_paste(self.e_ai)
        self.e_ai.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.e_ai.bind("<Return>", lambda _: self.send_ai())
        b = ctk.CTkButton(bar, text="Отправить", width=120, height=44, corner_radius=10, command=self.send_ai)
        style_button(b, primary=True)
        b.pack(side="left", padx=4)
        b2 = ctk.CTkButton(bar, text="↩ Откатить", width=120, height=44, corner_radius=10,
                           command=lambda: self.run_bg(self.api.undo, "Последнее действие откачено"))
        style_button(b2, danger=True)
        b2.pack(side="left")

        hist = ctk.CTkFrame(f, fg_color="transparent")
        hist.pack(fill="x", padx=22, pady=(0, 14))
        ctk.CTkButton(hist, text="📜 Показать историю действий с откатом", height=34,
                      command=self.show_actions_window).pack(side="left")

    def _append_chat(self, who: str, text: str):
        self.chat_box.configure(state="normal")
        self.chat_box.insert("end", f"{who}: {text}\n\n")
        self.chat_box.see("end")
        self.chat_box.configure(state="disabled")

    def send_ai(self):
        text = self.e_ai.get().strip()
        if not text:
            return
        self.e_ai.delete(0, "end")
        self._append_chat("Ты", text)
        self.hist.append({"role": "user", "content": text})

        def work():
            res = self.api.ai_chat(text, self.hist[-8:])
            reply = res.get("reply") or res.get("error") or "…"
            self.hist.append({"role": "assistant", "content": reply})
            self.after(0, lambda: self._append_chat("Ассистент", reply))
        threading.Thread(target=work, daemon=True).start()

    def show_actions_window(self):
        d = ctk.CTkToplevel(self)
        d.title("История действий ИИ · откат")
        d.geometry("680x480")
        d.configure(fg_color=BG)
        box = ctk.CTkScrollableFrame(d, fg_color=CARD)
        box.pack(fill="both", expand=True, padx=14, pady=14)
        res = self.api.actions()
        for a in res.get("actions", []):
            row = ctk.CTkFrame(box, fg_color=CARD2, corner_radius=8)
            row.pack(fill="x", pady=4)
            ctk.CTkLabel(row, text=f"#{a['id']}  {a['action_type']}: {a['description'][:70]}",
                         font=("Consolas", 11), text_color=MUTED).pack(side="left", padx=10, pady=8)
            if not a["undone"]:
                b = ctk.CTkButton(row, text="↩ откатить", width=100, height=28,
                                  command=lambda aid=a["id"], win=d: (self.api.undo(aid), win.destroy(), self.show_actions_window()))
                style_button(b, danger=True)
                b.pack(side="right", padx=8)
            else:
                ctk.CTkLabel(row, text="откачено", text_color=MUTED).pack(side="right", padx=10)

    def tab_message(self):
        f = self.content
        ctk.CTkLabel(f, text="✍️ ИИ-генератор текста рассылки", font=("Segoe UI Bold", 22), text_color=ACCENT).pack(anchor="w", padx=22, pady=(18, 6))
        ctk.CTkLabel(f, text="Смысл + читаемая маскировка (транслит / латиница / греческие гомоглифы)",
                     font=("Segoe UI", 12), text_color=MUTED).pack(anchor="w", padx=22)

        self.e_base = ctk.CTkTextbox(f, height=90, corner_radius=12, fg_color=BG, text_color=TEXT)
        self.e_base.pack(fill="x", padx=22, pady=12)
        opts = ctk.CTkFrame(f, fg_color="transparent")
        opts.pack(fill="x", padx=22)
        self.cb_alpha = ctk.CTkOptionMenu(opts, values=["mixed", "latin", "greek", "soft"], width=140)
        self.cb_alpha.set("mixed")
        self.cb_alpha.pack(side="left", padx=4)
        self.cb_count = ctk.CTkOptionMenu(opts, values=["1", "2", "3", "4", "5"], width=80)
        self.cb_count.set("3")
        self.cb_count.pack(side="left", padx=4)
        self.sl_intensity = ctk.CTkSlider(opts, from_=0.1, to=0.6, number_of_steps=10, width=160)
        self.sl_intensity.set(0.35)
        self.sl_intensity.pack(side="left", padx=12)
        b = ctk.CTkButton(opts, text="✨ Сгенерировать", height=38, corner_radius=10, command=self.gen_message)
        style_button(b, primary=True)
        b.pack(side="right")

        self.txt_variants = ctk.CTkTextbox(f, corner_radius=12, fg_color=BG, text_color=OK, font=("Segoe UI", 14))
        self.txt_variants.pack(fill="both", expand=True, padx=22, pady=14)

    def gen_message(self):
        base = self.e_base.get("1.0", "end").strip()
        if not base:
            return
        def work():
            res = self.api.ai_message(base, int(self.cb_count.get()), "дружелюбно",
                                      self.cb_alpha.get(), float(self.sl_intensity.get()))
            out = "\n\n──────────\n\n".join(res.get("variants", [])) or res.get("error", "Ошибка")
            self.after(0, lambda: self.txt_variants.delete("1.0", "end") or self.txt_variants.insert("1.0", out))
        threading.Thread(target=work, daemon=True).start()

    def tab_users(self):
        f = self.content
        ctk.CTkLabel(f, text="👑 Пользователи и права", font=("Segoe UI Bold", 22), text_color=ACCENT).pack(anchor="w", padx=22, pady=(18, 6))
        ctk.CTkLabel(f, text="Отключил право → у пользователя оно пропадает сразу, без перезапуска",
                     font=("Segoe UI", 12), text_color=MUTED).pack(anchor="w", padx=22)
        box = ctk.CTkScrollableFrame(f, fg_color="transparent")
        box.pack(fill="both", expand=True, padx=22, pady=12)
        res = self.api.users()
        features = res.get("features", [])
        for u in res.get("users", []):
            card = ctk.CTkFrame(box, fg_color=CARD2, corner_radius=12, border_width=1, border_color="#2a3a5e")
            card.pack(fill="x", pady=6)
            head = ctk.CTkFrame(card, fg_color="transparent")
            head.pack(fill="x", padx=12, pady=(8, 0))
            ctk.CTkLabel(head, text=f"{u['login']}  [{u['role']}]  {'✅' if u['enabled'] else '⛔'}   HWID: {u['hwid'] or '—'}",
                         font=("Segoe UI Semibold", 13), text_color=TEXT).pack(side="left")
            if u["role"] != "founder":
                b = ctk.CTkButton(head, text="Выключить" if u["enabled"] else "Включить", width=110, height=30,
                                  command=lambda uid=u["id"], en=not u["enabled"]: (self.api.update_user(uid, enabled=en), self.show_tab("users")))
                style_button(b, danger=u["enabled"])
                b.pack(side="right")
            g = ctk.CTkFrame(card, fg_color="transparent")
            g.pack(fill="x", padx=12, pady=8)
            for i, feat in enumerate(features):
                v = ctk.BooleanVar(value=bool(u["permissions"].get(feat)))
                cb = ctk.CTkCheckBox(g, text=feat, variable=v, height=24,
                                     command=lambda uid=u["id"], ft=feat, var=v: self.api.set_permission(uid, ft, var.get()))
                cb.grid(row=i // 5, column=i % 5, sticky="w", padx=6, pady=2)

    def tab_bot(self):
        f = self.content
        ctk.CTkLabel(f, text="🤖 Управление Telegram-ботом (только основатель)",
                     font=("Segoe UI Bold", 22), text_color=ACCENT).pack(anchor="w", padx=22, pady=(18, 6))
        ctk.CTkLabel(f, text="Если бота заблокируют, сервер через добавленный аккаунт сам создаст нового через @BotFather",
                     font=("Segoe UI", 12), text_color=MUTED).pack(anchor="w", padx=22)
        self.txt_bot = ctk.CTkTextbox(f, corner_radius=12, fg_color=BG, text_color=TEXT, font=("Consolas", 12))
        self.txt_bot.pack(fill="both", expand=True, padx=22, pady=14)
        row = ctk.CTkFrame(f, fg_color="transparent")
        row.pack(fill="x", padx=22, pady=(0, 18))
        b1 = ctk.CTkButton(row, text="➕ Создать нового через BotFather", height=42, corner_radius=10,
                           command=self.create_bot)
        style_button(b1, primary=True)
        b1.pack(side="left", fill="x", expand=True, padx=(0, 8))
        b2 = ctk.CTkButton(row, text="♻️ Автозамена: переключить", height=42, corner_radius=10,
                           command=self.toggle_auto_bot)
        style_button(b2)
        b2.pack(side="left", fill="x", expand=True)
        self.refresh_bot_status()

    def refresh_bot_status(self):
        def work():
            st = self.api.bot_status()
            txt = (f"Токен: {st.get('token_masked') or 'не задан'}\n"
                   f"Бот: {st.get('username') or '—'}\n"
                   f"Здоровье: {'✅ жив' if st.get('health', {}).get('ok') else '⛔ ' + str(st.get('health', {}).get('error', '—'))}\n"
                   f"Автозамена при блоке: {'ВКЛ' if st.get('auto_replace') else 'ВЫКЛ'}\n"
                   f"Последняя ошибка: {st.get('last_error') or '—'}")
            self.after(0, lambda: (self.txt_bot.delete("1.0", "end"), self.txt_bot.insert("1.0", txt)))
        threading.Thread(target=work, daemon=True).start()

    def create_bot(self):
        self.txt_bot.insert("end", "\n⏳ Запрашиваю нового бота у @BotFather…")
        def work():
            res = self.api.bot_create()
            self.after(0, lambda: self.refresh_bot_status())
            self.after(0, lambda: self.toast(res.get("reply") or res.get("error", ""), OK if res.get("ok") else BAD))
        threading.Thread(target=work, daemon=True).start()

    def toggle_auto_bot(self):
        def work():
            st = self.api.bot_status()
            res = self.api.bot_auto_replace(not st.get("auto_replace", True))
            self.after(0, lambda: self.refresh_bot_status())
            self.after(0, lambda: self.toast(res.get("reply") or res.get("error", "")))
        threading.Thread(target=work, daemon=True).start()

    # Settings screen (EvoAI-style): left category menu + top sub-tabs +
    # right scrollable area of setting rows with switches/entries.
    _SET_CATS = [
        ("general", "Общие", "Общие"),
        ("ai", "Cloudflare ИИ", "ИИ"),
        ("tg", "Telegram", "TG"),
        ("security", "Защита", "Защита"),
        ("appearance", "Вид", "Вид"),
    ]
    _SET_KEYS = ["cf_account_id", "cf_api_token", "cf_ai_model", "cf_enabled",
                 "bot_token", "api_id", "api_hash", "handler_username",
                 "delay_min", "delay_max"]

    def tab_settings(self):
        f = self.content
        self._set_vals: dict = {}
        self._set_entries: dict = {}
        self._set_cat = "general"
        self._set_bot_auto_var = ctk.BooleanVar(value=True)
        f.grid_columnconfigure(0, weight=0, minsize=232)
        f.grid_columnconfigure(1, weight=1)
        f.grid_rowconfigure(0, weight=1)

        # --- left category menu ---
        left = ctk.CTkFrame(f, fg_color=CARD, corner_radius=14, border_width=1, border_color="#263554")
        left.grid(row=0, column=0, sticky="nsew", padx=(16, 8), pady=16)
        ctk.CTkLabel(left, text="⚙️ Настройки", font=("Segoe UI Bold", 16), text_color=TEXT).pack(anchor="w", padx=14, pady=(14, 8))
        self._set_cat_btns: dict = {}
        for key, label, _sub in self._SET_CATS:
            b = ctk.CTkButton(left, text=label, height=38, anchor="w", corner_radius=10,
                              command=lambda k=key: self._set_switch_category(k))
            style_button(b, primary=(key == "general"))
            b.pack(fill="x", padx=10, pady=2)
            self._set_cat_btns[key] = b
        ctk.CTkLabel(left, text="БЫСТРЫЙ ДОСТУП", font=("Segoe UI Bold", 10), text_color=MUTED).pack(anchor="w", padx=14, pady=(14, 2))
        b = ctk.CTkButton(left, text="💬 ИИ-переписка →", height=38, anchor="w", corner_radius=10,
                          command=lambda: self._open_accounts_ai())
        style_button(b)
        b.pack(fill="x", padx=10, pady=2)
        b = ctk.CTkButton(left, text="🤖 TG-бот →", height=38, anchor="w", corner_radius=10,
                          command=lambda: self.show_tab("bot"))
        style_button(b)
        b.pack(fill="x", padx=10, pady=2)
        self.lbl_set_status = ctk.CTkLabel(left, text="", font=("Segoe UI", 11), text_color=OK, anchor="w", justify="left")
        self.lbl_set_status.pack(side="bottom", anchor="w", padx=14, pady=14)

        # --- right side: header + sub-tabs + content ---
        right = ctk.CTkFrame(f, fg_color="transparent")
        right.grid(row=0, column=1, sticky="nsew", padx=(8, 16), pady=16)
        head = ctk.CTkFrame(right, fg_color="transparent")
        head.pack(fill="x", pady=(2, 8))
        self.lbl_set_title = ctk.CTkLabel(head, text="⚙️ Настройки · Общие", font=("Segoe UI Bold", 19), text_color=TEXT)
        self.lbl_set_title.pack(side="left")
        b_close = ctk.CTkButton(head, text="✕", width=40, height=34, corner_radius=9, command=self._set_close_window)
        style_button(b_close, danger=True)
        b_close.pack(side="right")
        try:
            from core.paths import resource_path
            _ver = resource_path("VERSION").read_text(encoding="utf-8").strip() or "1.0.0"
        except Exception:
            _ver = "1.0.0"
        ctk.CTkLabel(head, text=f"v{_ver}", font=("Consolas", 12), text_color=MUTED).pack(side="right", padx=10)

        subrow = ctk.CTkFrame(right, fg_color="transparent")
        subrow.pack(fill="x", pady=(0, 10))
        self._set_sub_btns: dict = {}
        for key, _label, sub in self._SET_CATS:
            b = ctk.CTkButton(subrow, text=sub, width=118, height=34, corner_radius=9,
                              command=lambda k=key: self._set_switch_category(k))
            style_button(b, primary=(key == "general"))
            b.pack(side="left", padx=3)
            self._set_sub_btns[key] = b

        self.set_content_box = ctk.CTkScrollableFrame(right, fg_color=CARD, corner_radius=14,
                                                      border_width=1, border_color="#263554")
        self.set_content_box.pack(fill="both", expand=True)

        # load stored values (local DB, fast — same pattern as before)
        import asyncio

        async def get_vals():
            from core import store
            return {k: await store.get_setting(k) for k in self._SET_KEYS}

        try:
            self._set_vals = asyncio.run(get_vals())
        except Exception:
            self._set_vals = {}

        def load_bot_auto():
            try:
                st = self.api.bot_status()
            except Exception:
                return
            if isinstance(st, dict) and "auto_replace" in st:
                self.after(0, lambda: self._set_bot_auto_var.set(bool(st.get("auto_replace", True))))
        threading.Thread(target=load_bot_auto, daemon=True).start()

        self._set_update_status_lines()
        self._set_render_category()

    def _set_close_window(self):
        try:
            self.show_tab("dashboard")
        except Exception:
            pass

    def _set_update_status_lines(self):
        try:
            auto = self.api.get_pref("autologin", True) is not False
            ai_on = str(getattr(self, "_set_vals", {}).get("cf_enabled", "1")) != "0"
            self.lbl_set_status.configure(
                text=f"● авто-вход: {'вкл' if auto else 'выкл'}\n"
                     f"● ИИ: {'вкл' if ai_on else 'выкл'}")
        except Exception:
            pass

    def _set_switch_category(self, cat: str):
        self._set_cat = cat
        for k, b in getattr(self, "_set_cat_btns", {}).items():
            style_button(b, primary=(k == cat))
        for k, b in getattr(self, "_set_sub_btns", {}).items():
            style_button(b, primary=(k == cat))
        label = dict((k, lbl) for k, lbl, _s in self._SET_CATS).get(cat, cat)
        try:
            self.lbl_set_title.configure(text=f"⚙️ Настройки · {label}")
        except Exception:
            pass
        self._set_render_category()

    def _set_row(self, parent, label_text: str):
        row = ctk.CTkFrame(parent, fg_color=CARD2, corner_radius=10, border_width=1, border_color="#263554")
        row.pack(fill="x", pady=4, padx=8)
        ctk.CTkLabel(row, text=label_text, font=("Segoe UI", 13), text_color=TEXT).pack(side="left", padx=14, pady=10)
        return row

    def _set_switch(self, parent, label_text: str, var, command):
        row = self._set_row(parent, label_text)
        sw = ctk.CTkSwitch(row, text="", variable=var, button_color=ACCENT2,
                           progress_color="#2563eb", command=command)
        sw.pack(side="right", padx=14)
        return row

    def _set_entry_row(self, parent, label_text: str, key: str, show=None):
        row = self._set_row(parent, label_text)
        e = ctk.CTkEntry(row, height=36, corner_radius=8, width=360, show=show)
        enable_paste(e)
        val = (getattr(self, "_set_vals", {}) or {}).get(key, "") or ""
        if val:
            e.insert(0, val)
        e.pack(side="right", padx=12, pady=6)
        self._set_entries[key] = e
        return row

    def _set_info_row(self, parent, label_text: str, value: str):
        row = self._set_row(parent, label_text)
        ctk.CTkLabel(row, text=value, font=("Segoe UI", 12), text_color=MUTED).pack(side="right", padx=14)
        return row

    def _set_button_row(self, parent, label_text: str, btn_text: str, command, primary=False, danger=False):
        row = self._set_row(parent, label_text)
        b = ctk.CTkButton(row, text=btn_text, height=36, corner_radius=9, command=command)
        style_button(b, primary=primary, danger=danger)
        b.pack(side="right", padx=12, pady=6)
        return row

    def _set_pref_from_switch(self, key: str, var):
        val = bool(var.get())
        try:
            self.api.set_pref(key, val)
        except Exception:
            pass
        self._set_update_status_lines()
        names = {"autologin": "Автовход", "autoupdate_check": "Проверка обновлений",
                 "update_banner": "Баннер обновления",
                 "compact_menu": "Компактное меню"}
        self.toast(f"✅ {names.get(key, key)}: {'вкл' if val else 'выкл'}", OK)

    def _set_pref_switch(self, parent, label_text: str, key: str, default=True):
        var = ctk.BooleanVar(value=self.api.get_pref(key, default) is not False)
        return self._set_switch(parent, label_text, var,
                                command=lambda v=var, k=key: self._set_pref_from_switch(k, v))

    def _set_cf_enabled(self, var):
        val = "1" if bool(var.get()) else "0"
        self._set_vals["cf_enabled"] = val
        self._set_update_status_lines()

        def work():
            res = self.api.run_action("set_setting", {"key": "cf_enabled", "value": val})
            msg = res.get("reply") or res.get("error", "Ошибка")
            self.after(0, lambda: self.toast(msg, OK if res.get("ok") else BAD))
        threading.Thread(target=work, daemon=True).start()

    def _set_bot_auto_toggle(self):
        val = bool(self._set_bot_auto_var.get())

        def work():
            res = self.api.bot_auto_replace(val)
            msg = res.get("reply") or res.get("error", "Ошибка")
            self.after(0, lambda: self.toast(msg, OK if res.get("ok") else BAD))
        threading.Thread(target=work, daemon=True).start()

    def _set_save_entries(self, keys: list):
        items = [(k, self._set_entries[k].get().strip()) for k in keys if k in getattr(self, "_set_entries", {})]

        def work():
            ok = True
            for k, v in items:
                res = self.api.run_action("set_setting", {"key": k, "value": v})
                if res.get("ok"):
                    self._set_vals[k] = v
                else:
                    ok = False
            if "bot_token" in keys:
                try:
                    self.api._req("POST", "/api/bot/restart")
                except Exception:
                    pass
            self.after(0, lambda: self.toast("✅ Настройки сохранены" if ok else "⚠️ Часть настроек не сохранилась", OK if ok else BAD))
        threading.Thread(target=work, daemon=True).start()

    def _set_copy_hwid(self):
        hwid = str(getattr(self.api, "hwid", "") or "")
        if not hwid:
            self.toast("HWID не определён", BAD)
            return
        try:
            self.clipboard_clear()
            self.clipboard_append(hwid)
            self.toast("✅ HWID скопирован", OK)
        except Exception as e:
            self.toast(f"Не скопировалось: {e}", BAD)

    def _set_render_category(self):
        box = self.set_content_box
        for w in box.winfo_children():
            w.destroy()
        self._set_entries = {}
        cat = getattr(self, "_set_cat", "general")
        if cat == "ai":
            var = ctk.BooleanVar(value=str((self._set_vals or {}).get("cf_enabled", "1")) != "0")
            self._set_switch(box, "ИИ включён (Cloudflare)", var,
                             command=lambda v=var: self._set_cf_enabled(v))
            self._set_entry_row(box, "Cloudflare Account ID", "cf_account_id")
            self._set_entry_row(box, "Cloudflare Workers AI API Token", "cf_api_token", show="•")
            self._set_entry_row(box, "Модель ИИ", "cf_ai_model")
            ctk.CTkLabel(box, text="Токен хранится только на сервере/в локальной БД — в exe его нет. Сюда вписывается сам основатель, мне токен не присылать.",
                         font=("Segoe UI", 11), text_color=MUTED, wraplength=640, justify="left").pack(anchor="w", padx=16, pady=(4, 0))
            b = ctk.CTkButton(box, text="💾 Сохранить ключи ИИ", height=42, corner_radius=10,
                              command=lambda: self._set_save_entries(["cf_account_id", "cf_api_token", "cf_ai_model"]))
            style_button(b, primary=True)
            b.pack(fill="x", padx=12, pady=10)
        elif cat == "tg":
            self._set_switch(box, "Автозамена TG-бота при блокировке", self._set_bot_auto_var,
                             command=self._set_bot_auto_toggle)
            self._set_entry_row(box, "Telegram API ID (my.telegram.org)", "api_id")
            self._set_entry_row(box, "Telegram API HASH", "api_hash", show="•")
            self._set_entry_row(box, "Токен Telegram-бота", "bot_token", show="•")
            self._set_entry_row(box, "Handler для рассылки (@…)", "handler_username")
            self._set_entry_row(box, "Пауза перед отправкой, мин. сек", "delay_min")
            self._set_entry_row(box, "Пауза перед отправкой, макс. сек", "delay_max")
            self._set_button_row(box, "Создать бота через BotFather", "Открыть 🤖",
                                 lambda: self.show_tab("bot"))
            b = ctk.CTkButton(box, text="💾 Сохранить настройки Telegram", height=42, corner_radius=10,
                              command=lambda: self._set_save_entries(
                                  ["api_id", "api_hash", "bot_token", "handler_username", "delay_min", "delay_max"]))
            style_button(b, primary=True)
            b.pack(fill="x", padx=12, pady=10)
        elif cat == "security":
            user = getattr(self.api, "user", {}) or {}
            self._set_info_row(box, "Логин", str(user.get("login") or "—"))
            self._set_info_row(box, "Роль", str(user.get("role") or "—").upper())
            self._set_info_row(box, "HWID этого ПК", str(getattr(self.api, "hwid", "") or "—"))
            self._set_button_row(box, "HWID этого ПК", "📋 Копировать", self._set_copy_hwid)
            self._set_button_row(box, "Сменить пароль", "🔑 Открыть", self.change_password_dialog, primary=True)
            self._set_button_row(box, "Выйти из аккаунта", "🚪 Выйти", self.do_logout, danger=True)
            ctk.CTkLabel(box, text="Автовход работает только с того же IP, с которого был введён пароль. Сменился IP — попросит пароль заново (так задумано).",
                         font=("Segoe UI", 11), text_color=MUTED, wraplength=640, justify="left").pack(anchor="w", padx=16, pady=(4, 0))
        elif cat == "appearance":
            self._set_pref_switch(box, "Компактное меню слева", "compact_menu", False)
            ctk.CTkLabel(box, text="Применится со следующего входа.",
                         font=("Segoe UI", 11), text_color=MUTED).pack(anchor="w", padx=16, pady=(0, 4))
            self._set_button_row(box, "Проверить обновление", "Открыть ⬆️",
                                 lambda: self.show_tab("update"))
        else:  # general
            self._set_pref_switch(box, "Автовход без пароля (тот же IP)", "autologin", True)
            self._set_pref_switch(box, "Проверять обновления при запуске", "autoupdate_check", True)
            self._set_pref_switch(box, "Показывать баннер новой версии", "update_banner", True)
            self._set_button_row(box, "ИИ-переписка аккаунта (текст + картинка + промпт)", "Открыть 💬",
                                 lambda: self._open_accounts_ai(), primary=True)
            self._set_button_row(box, "Проверить обновление", "Открыть ⬆️",
                                 lambda: self.show_tab("update"))

    # ------------------------------------------------------------------
    # TG ACCOUNTS (QR / phone login inside the exe)
    # ------------------------------------------------------------------
    def tab_accounts(self):
        self._acc_poll_token = getattr(self, "_acc_poll_token", 0) + 1
        self._acc_login_id = None
        self._acc_last_url = None
        self._acc_rendered_key = None
        f = self.content
        ctk.CTkLabel(f, text="📱 TG Аккаунты", font=("Segoe UI Bold", 21), text_color=ACCENT).pack(anchor="w", padx=22, pady=(18, 6))
        subrow = ctk.CTkFrame(f, fg_color="transparent")
        subrow.pack(fill="x", padx=22, pady=(0, 8))
        self._acc_sub_btns: dict = {}
        for sub, label in (("accounts", "Для переписки"), ("ai", "💬 ИИ-переписка"), ("proxy", "🌐 Прокси")):
            b = ctk.CTkButton(subrow, text=label, width=190, height=36, corner_radius=9,
                              command=lambda s=sub: self._acc_set_sub(s))
            style_button(b)
            b.pack(side="left", padx=3)
            self._acc_sub_btns[sub] = b
        self.acc_sub_box = ctk.CTkFrame(f, fg_color="transparent")
        self.acc_sub_box.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        self._acc_sub = getattr(self, "_acc_pending_sub", None) or getattr(self, "_acc_sub", "accounts")
        self._acc_pending_sub = None
        self._acc_render_sub()

    def _open_accounts_ai(self):
        self._acc_pending_sub = "ai"
        self.show_tab("accounts")

    def _acc_set_sub(self, sub: str):
        self._acc_sub = sub
        self._acc_render_sub()

    def _acc_on_show(self):
        pending = getattr(self, "_acc_pending_sub", None)
        if pending:
            self._acc_pending_sub = None
            self._acc_sub = pending
            self._acc_render_sub()
        elif getattr(self, "_acc_sub", "accounts") == "ai":
            self._aichat_load_accounts()
        elif getattr(self, "_acc_sub", "accounts") == "proxy":
            self._px_refresh()
        else:
            self._acc_refresh_accounts()

    def _acc_render_sub(self):
        for k, b in getattr(self, "_acc_sub_btns", {}).items():
            style_button(b, primary=(k == self._acc_sub))
        box = self.acc_sub_box
        for w in box.winfo_children():
            w.destroy()
        orig_content = self.content
        if self._acc_sub == "ai":
            self.content = box
            try:
                self.tab_aichat()
            finally:
                self.content = orig_content
        elif self._acc_sub == "proxy":
            scroll = ctk.CTkScrollableFrame(box, fg_color="transparent")
            scroll.pack(fill="both", expand=True)
            self.content = scroll
            try:
                self._acc_build_proxy_body()
            finally:
                self.content = orig_content
        else:
            scroll = ctk.CTkScrollableFrame(box, fg_color="transparent")
            scroll.pack(fill="both", expand=True)
            self.content = scroll
            try:
                self._acc_build_accounts_body()
            finally:
                self.content = orig_content

    def _acc_build_accounts_body(self):
        f = self.content
        ctk.CTkLabel(f, text="Аккаунты для переписки и рассылки. Сессии хранятся на сервере (в exe — в скрытой папке AppData). API ID/HASH задаются в «⚙️ Настройки» → Telegram.",
                     font=("Segoe UI", 12), text_color=MUTED, wraplength=900, justify="left").pack(anchor="w", padx=22, pady=(6, 0))

        self.acc_list_frame = ctk.CTkFrame(f, fg_color="transparent")
        self.acc_list_frame.pack(fill="x", padx=22, pady=(10, 4))

        btn_row = ctk.CTkFrame(f, fg_color="transparent")
        btn_row.pack(fill="x", padx=22, pady=6)
        b_qr = ctk.CTkButton(btn_row, text="📷 Войти по QR-коду", height=40, corner_radius=10, command=self._acc_start_qr)
        style_button(b_qr, primary=True)
        b_qr.pack(side="left")
        b_ref = ctk.CTkButton(btn_row, text="🔄 Обновить список", height=40, corner_radius=10, command=self._acc_refresh_accounts)
        style_button(b_ref)
        b_ref.pack(side="left", padx=8)

        self.acc_qr_label = ctk.CTkLabel(f, text="", font=("Segoe UI", 12), text_color=MUTED)
        self.acc_hint_label = ctk.CTkLabel(f, text="", font=("Segoe UI", 12), text_color=MUTED, wraplength=900)
        self.acc_hint_label.pack(anchor="w", padx=22)
        self.acc_pending_frame = ctk.CTkFrame(f, fg_color="transparent")
        self.acc_pending_frame.pack(fill="x", padx=22, pady=4)

        phone_row = ctk.CTkFrame(f, fg_color="transparent")
        phone_row.pack(fill="x", padx=22, pady=(8, 4))
        ctk.CTkLabel(phone_row, text="Или по номеру:", font=("Segoe UI", 12), text_color=MUTED).pack(side="left")
        self.e_acc_phone = ctk.CTkEntry(phone_row, placeholder_text="+37529...", height=38, corner_radius=9)
        enable_paste(self.e_acc_phone)
        self.e_acc_phone.pack(side="left", fill="x", expand=True, padx=10)
        b_code = ctk.CTkButton(phone_row, text="Получить код", height=38, corner_radius=9, command=self._acc_start_phone)
        style_button(b_code)
        b_code.pack(side="left")

        self._acc_refresh_accounts()

    def _acc_proxy_dialog(self, account_id: int, phone=None):
        try:
            res = self.api.proxies_list()
            proxies = res.get("proxies") or []
        except Exception as e:
            self.toast(f"Не загрузились прокси: {e}", BAD)
            return
        win = ctk.CTkToplevel(self)
        win.title(f"🌐 Прокси аккаунта {phone or account_id}")
        win.geometry("500x460")
        try:
            win.configure(fg_color=BG)
        except Exception:
            pass
        body = ctk.CTkFrame(win, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=18, pady=14)
        ctk.CTkLabel(body, text="🌐 Прокси аккаунта", font=("Segoe UI Bold", 17), text_color=TEXT).pack(anchor="w")
        ctk.CTkLabel(body, text=f"Аккаунт {phone or account_id} будет ходить в Telegram через выбранный прокси — у каждого аккаунта свой IP.\nПрокси добавляются в «📱 TG Аккаунты» → под-вкладка «🌐 Прокси».",
                     font=("Segoe UI", 12), text_color=MUTED, justify="left").pack(anchor="w", pady=(4, 10))
        none_label = "— без прокси (прямой IP) —"
        self._pxdlg_map = {none_label: 0}
        values = [none_label]
        current_pid = 0
        for px in proxies:
            proto = "MTProto" if str(px.get("protocol") or "").startswith("mt") else "SOCKS5"
            lab = f"{proto} {px.get('host')}:{px.get('port')} [{px.get('status') or '?'}]"
            if px.get("account_id") and int(px["account_id"]) not in (0, account_id):
                lab += " · занят"
            values.append(lab)
            self._pxdlg_map[lab] = int(px["id"])
            if px.get("account_id") and int(px["account_id"]) == account_id:
                current_pid = int(px["id"])
        menu = ctk.CTkOptionMenu(body, values=values, height=42, corner_radius=10)
        menu.pack(fill="x")
        for lab, pid in self._pxdlg_map.items():
            if pid == current_pid:
                menu.set(lab)
                break

        def do_assign():
            pid = self._pxdlg_map.get(menu.get(), 0)

            def work():
                r = self.api.proxy_assign(pid, account_id)
                self.after(0, lambda: (self.toast(r.get("reply") or r.get("error", ""), OK if r.get("ok") else BAD),
                                       self._acc_refresh_accounts()))
            threading.Thread(target=work, daemon=True).start()
            try:
                win.destroy()
            except Exception:
                pass

        b = ctk.CTkButton(body, text="✅ Назначить прокси", height=44, corner_radius=10, command=do_assign)
        style_button(b, primary=True)
        b.pack(fill="x", pady=(16, 6))
        b2 = ctk.CTkButton(body, text="✖ Закрыть", height=38, corner_radius=10, command=win.destroy)
        style_button(b2)
        b2.pack(fill="x")

    def _acc_build_proxy_body(self):
        f = self.content
        ctk.CTkLabel(f, text="🌐 Прокси на каждый аккаунт — свой IP: MTProto (секрет из ссылки t.me/proxy) или SOCKS5. Добавляй вручную, парсь свои сайты или жми готовый список «tgproxy.pink».",
                     font=("Segoe UI", 12), text_color=MUTED, wraplength=900, justify="left").pack(anchor="w", padx=22, pady=(6, 0))
        form = ctk.CTkFrame(f, fg_color=CARD, corner_radius=14, border_width=1, border_color="#263554")
        form.pack(fill="x", padx=22, pady=(12, 6))
        ctk.CTkLabel(form, text="➕ Добавить вручную", font=("Segoe UI Bold", 14), text_color=TEXT).pack(anchor="w", padx=16, pady=(12, 6))
        row1 = ctk.CTkFrame(form, fg_color="transparent")
        row1.pack(fill="x", padx=16, pady=(0, 6))
        self.px_proto_menu = ctk.CTkOptionMenu(row1, values=["MTProto", "SOCKS5"], width=150, height=38, corner_radius=9)
        self.px_proto_menu.pack(side="left", padx=(0, 8))
        self.e_px_host = ctk.CTkEntry(row1, placeholder_text="Хост / IP, напр. 1.2.3.4", height=38, corner_radius=9)
        enable_paste(self.e_px_host)
        self.e_px_host.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.e_px_port = ctk.CTkEntry(row1, placeholder_text="Порт", width=110, height=38, corner_radius=9)
        enable_paste(self.e_px_port)
        self.e_px_port.pack(side="left")
        row2 = ctk.CTkFrame(form, fg_color="transparent")
        row2.pack(fill="x", padx=16, pady=(0, 8))
        self.e_px_secret = ctk.CTkEntry(row2, placeholder_text="Секрет MTProto (для SOCKS5 — логин)", height=38, corner_radius=9)
        enable_paste(self.e_px_secret)
        self.e_px_secret.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.e_px_pass = ctk.CTkEntry(row2, placeholder_text="Пароль (только SOCKS5)", height=38, corner_radius=9)
        enable_paste(self.e_px_pass)
        self.e_px_pass.pack(side="left", fill="x", expand=True)
        b_add = ctk.CTkButton(form, text="➕ Добавить прокси", height=40, corner_radius=10, command=self._px_add)
        style_button(b_add, primary=True)
        b_add.pack(fill="x", padx=16, pady=(2, 14))

        srow = ctk.CTkFrame(f, fg_color="transparent")
        srow.pack(fill="x", padx=22, pady=(6, 4))
        self.e_px_site = ctk.CTkEntry(srow, placeholder_text="Сайт со списком прокси (найдёт t.me/proxy, t.me/socks и host:port)", height=38, corner_radius=9)
        enable_paste(self.e_px_site)
        self.e_px_site.insert(0, "https://tgproxy.pink/proxy-list.json")
        self.e_px_site.pack(side="left", fill="x", expand=True, padx=(0, 8))
        b_parse = ctk.CTkButton(srow, text="🌐 Спарсить сайт", width=170, height=38, corner_radius=10, command=self._px_parse)
        style_button(b_parse)
        b_parse.pack(side="left", padx=(0, 8))
        b_preset = ctk.CTkButton(srow, text="🌐 tgproxy.pink", width=150, height=38, corner_radius=10,
                                 command=lambda: self._px_parse_preset("https://tgproxy.pink/proxy-list.json"))
        style_button(b_preset, primary=True)
        b_preset.pack(side="left")
        brow = ctk.CTkFrame(f, fg_color="transparent")
        brow.pack(fill="x", padx=22, pady=(2, 6))
        b_chk = ctk.CTkButton(brow, text="🔍 Проверить все прокси", width=230, height=36, corner_radius=10,
                              command=lambda: self._px_check(None))
        style_button(b_chk)
        b_chk.pack(side="left")
        ctk.CTkLabel(brow, text="Назначаются кнопкой 🌐 у аккаунта во вкладке «Для переписки».",
                     font=("Segoe UI", 11), text_color=MUTED).pack(side="left", padx=10)
        self.px_list_frame = ctk.CTkFrame(f, fg_color="transparent")
        self.px_list_frame.pack(fill="both", expand=True, padx=22, pady=4)
        self._px_refresh()

    def _px_refresh(self):
        def work():
            res = self.api.proxies_list()
            self.after(0, lambda: self._px_render(res.get("proxies") or []))
        threading.Thread(target=work, daemon=True).start()

    def _px_render(self, proxies: list):
        box = getattr(self, "px_list_frame", None)
        if box is None:
            return
        for w in box.winfo_children():
            w.destroy()
        if not proxies:
            ctk.CTkLabel(box, text="Прокси пока нет — добавь вручную выше или спарсь сайт со списком.",
                         font=("Segoe UI", 12), text_color=MUTED).pack(anchor="w", pady=6)
            return
        for px in proxies:
            row = ctk.CTkFrame(box, fg_color=CARD2, corner_radius=10)
            row.pack(fill="x", pady=3)
            status = str(px.get("status") or "unknown")
            dot, dcol = {"alive": ("●", OK), "dead": ("●", BAD)}.get(status, ("●", MUTED))
            proto = "MTProto" if str(px.get("protocol") or "").startswith("mt") else "SOCKS5"
            who = f"→ {px.get('account_phone')}" if px.get("account_phone") else "свободен"
            lat = f" · {px.get('latency_ms')} мс" if px.get("latency_ms") else ""
            country = f" [{px.get('country')}]" if px.get("country") else ""
            main = f"{proto}{country} {px.get('host')}:{px.get('port')}"
            sub = f"{status}{lat} · {who} · #{px.get('id')}"
            ctk.CTkLabel(row, text=dot, font=("Segoe UI", 14), text_color=dcol).pack(side="left", padx=(12, 4), pady=8)
            ctk.CTkLabel(row, text=f"{main}\n{sub}", font=("Segoe UI", 12), text_color=TEXT, anchor="w").pack(side="left", fill="x", expand=True)
            b_chk = ctk.CTkButton(row, text="🔍", width=42, height=32, corner_radius=8,
                                  command=lambda pid=int(px["id"]): self._px_check(pid))
            style_button(b_chk)
            b_chk.pack(side="right", padx=(4, 10))
            b_del = ctk.CTkButton(row, text="🗑", width=42, height=32, corner_radius=8,
                                  command=lambda pid=int(px["id"]): self._px_delete(pid))
            style_button(b_del, danger=True)
            b_del.pack(side="right")

    def _px_add(self):
        proto = "mtproto" if self.px_proto_menu.get() == "MTProto" else "socks5"
        data = {
            "protocol": proto,
            "host": self.e_px_host.get().strip(),
            "port": self.e_px_port.get().strip(),
            "secret": self.e_px_secret.get().strip() if proto == "mtproto" else "",
            "username": self.e_px_secret.get().strip() if proto != "mtproto" else "",
            "password": self.e_px_pass.get().strip(),
        }

        def work():
            res = self.api.proxy_add(data)

            def show():
                self.toast(res.get("reply") or res.get("error", "Ошибка"), OK if res.get("ok") else BAD)
                if res.get("ok"):
                    self.e_px_host.delete(0, "end")
                    self.e_px_port.delete(0, "end")
                    self.e_px_secret.delete(0, "end")
                    self.e_px_pass.delete(0, "end")
                    self._px_refresh()
            self.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    def _px_parse_preset(self, url: str):
        try:
            self.e_px_site.delete(0, "end")
            self.e_px_site.insert(0, url)
        except Exception:
            pass
        self._px_parse()

    def _px_parse(self):
        url = self.e_px_site.get().strip()
        if not url:
            self.toast("Впиши адрес сайта со списком прокси", BAD)
            return
        self.toast("🌐 Парсю сайт…", ACCENT)

        def work():
            res = self.api.proxy_parse_site(url)
            self.after(0, lambda: (self.toast(res.get("reply") or res.get("error", "Ошибка"), OK if res.get("ok") else BAD),
                                   self._px_refresh()))
        threading.Thread(target=work, daemon=True).start()

    def _px_check(self, proxy_id):
        self.toast("🔍 Проверяю прокси…", ACCENT)

        def work():
            res = self.api.proxy_check(proxy_id)
            self.after(0, lambda: (self.toast(res.get("reply") or res.get("error", "Ошибка"), OK if res.get("ok") else BAD),
                                   self._px_refresh()))
        threading.Thread(target=work, daemon=True).start()

    def _px_delete(self, proxy_id: int):
        def work():
            res = self.api.proxy_delete(proxy_id)
            self.after(0, lambda: (self.toast(res.get("reply") or "Удалено", OK if res.get("ok") else BAD),
                                   self._px_refresh()))
        threading.Thread(target=work, daemon=True).start()

    def _acc_refresh_accounts(self):
        def work():
            res = self.api.accounts()
            self.after(0, lambda: self._acc_render_accounts(res.get("accounts") or []))
        threading.Thread(target=work, daemon=True).start()

    def _acc_render_accounts(self, accounts: list):
        for w in self.acc_list_frame.winfo_children():
            w.destroy()
        if not accounts:
            ctk.CTkLabel(self.acc_list_frame, text="Аккаунтов пока нет — добавь по QR или по номеру ниже.",
                         font=("Segoe UI", 12), text_color=MUTED).pack(anchor="w", pady=4)
            return
        for acc in accounts:
            row = ctk.CTkFrame(self.acc_list_frame, fg_color=CARD2, corner_radius=10)
            row.pack(fill="x", pady=3)
            _px = acc.get("proxy") or {}
            _px_txt = f"{_px.get('protocol')} {_px.get('host')}:{_px.get('port')}" if _px else "без прокси"
            text = (f"📱 {acc.get('phone')} · {acc.get('status')} · спам: {acc.get('spam_status')} "
                    f"· отправлено сегодня: {acc.get('sent_today')} · 🌐 {_px_txt}")
            ctk.CTkLabel(row, text=text, font=("Segoe UI", 12), text_color=TEXT).pack(side="left", padx=12, pady=8)
            b_spam = ctk.CTkButton(row, text="🛡 Спам", width=76, height=30, corner_radius=8,
                                   command=lambda aid=acc["id"]: self._acc_spam(aid))
            style_button(b_spam)
            b_spam.pack(side="right", padx=(4, 10))
            b_px = ctk.CTkButton(row, text="🌐", width=40, height=30, corner_radius=8,
                                 command=lambda aid=acc["id"], ph=acc.get("phone"): self._acc_proxy_dialog(int(aid), ph))
            style_button(b_px, primary=bool(_px))
            b_px.pack(side="right")
            b_del = ctk.CTkButton(row, text="🗑", width=40, height=30, corner_radius=8,
                                  command=lambda aid=acc["id"]: self._acc_delete(aid))
            style_button(b_del, danger=True)
            b_del.pack(side="right")

    def _acc_delete(self, account_id: int):
        def work():
            self.api.delete_account(account_id)
            self.after(0, self._acc_refresh_accounts)
        threading.Thread(target=work, daemon=True).start()
        self.toast("Аккаунт удалён", OK)

    def _acc_spam(self, account_id: int):
        self.toast("🛡 Пишу боту @SpamBot от имени аккаунта… ответ обычно за ~5 секунд", ACCENT)

        def work():
            res = self.api.check_account_spam(account_id)
            if res.get("ok"):
                st = res.get("status")
                color = OK if st == "clean" else (BAD if st in ("limited", "banned") else ACCENT)
                msg = res.get("reply") or "Проверка завершена"
            else:
                msg = res.get("error") or "Ошибка проверки спама"
                color = BAD
            self.after(0, lambda: (self.toast(msg, color), self._acc_refresh_accounts()))
        threading.Thread(target=work, daemon=True).start()

    def _acc_clear_pending(self):
        for w in self.acc_pending_frame.winfo_children():
            w.destroy()
        self._acc_rendered_key = None

    def _render_qr(self, url: str):
        def work():
            try:
                import qrcode

                qr = qrcode.QRCode(border=2, box_size=6)
                qr.add_data(url)
                qr.make(fit=True)
                try:
                    from qrcode.image.pil import PilImage

                    img = qr.make_image(fill_color="black", back_color="white", image_factory=PilImage)
                except Exception:
                    img = qr.make_image(fill_color="black", back_color="white")
                img = img.convert("RGB").resize((230, 230))
                photo = ctk.CTkImage(light_image=img, dark_image=img, size=(230, 230))
            except Exception as e:  # noqa: BLE001
                self.after(0, lambda: self.acc_hint_label.configure(
                    text=f"Не удалось нарисовать QR ({e}). Ссылка для входа: {url}", text_color=BAD))
                return

            def show():
                self._acc_qr_photo = photo
                self.acc_qr_label.configure(image=photo, text="")
                if not self.acc_qr_label.winfo_manager():
                    self.acc_qr_label.pack(padx=22, pady=6)
                self.acc_hint_label.configure(
                    text="📷 Открой Telegram на телефоне → Настройки → Устройства → «Подключить устройство» → наведи камеру на QR",
                    text_color=MUTED)
            self.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    def _render_acc_pending(self, st: dict):
        status = st.get("status")
        key = f"{self._acc_login_id}:{status}"
        if key == self._acc_rendered_key:
            return
        self._acc_rendered_key = key
        self._acc_clear_pending()
        self._acc_rendered_key = key
        fr = self.acc_pending_frame
        if status == "code_required":
            ctk.CTkLabel(fr, text=f"✉️ Код отправлен на {st.get('phone')}. Введи его:", font=("Segoe UI", 13), text_color=TEXT).pack(anchor="w", pady=(6, 2))
            row = ctk.CTkFrame(fr, fg_color="transparent")
            row.pack(fill="x", pady=2)
            self._acc_code_entry = ctk.CTkEntry(row, placeholder_text="Код из Telegram", height=40, corner_radius=9)
            enable_paste(self._acc_code_entry)
            self._acc_code_entry.pack(side="left", fill="x", expand=True)
            b = ctk.CTkButton(row, text="Войти по коду", height=40, corner_radius=9, command=self._acc_submit_code)
            style_button(b, primary=True)
            b.pack(side="left", padx=8)
        elif status == "password_required":
            ctk.CTkLabel(fr, text="🔐 У аккаунта включена двухфакторка — введи пароль:", font=("Segoe UI", 13), text_color=TEXT).pack(anchor="w", pady=(6, 2))
            row = ctk.CTkFrame(fr, fg_color="transparent")
            row.pack(fill="x", pady=2)
            self._acc_pw_entry = ctk.CTkEntry(row, placeholder_text="Пароль двухфакторки", show="•", height=40, corner_radius=9)
            enable_paste(self._acc_pw_entry)
            self._acc_pw_entry.pack(side="left", fill="x", expand=True)
            b = ctk.CTkButton(row, text="Подтвердить пароль", height=40, corner_radius=9, command=self._acc_submit_password)
            style_button(b, primary=True)
            b.pack(side="left", padx=8)

    def _acc_on_status(self, st: dict, token: int):
        try:
            if token != self._acc_poll_token:
                return
            status = st.get("status")
            if st.get("url") and st["url"] != self._acc_last_url:
                self._acc_last_url = st["url"]
                self._render_qr(st["url"])
            if st.get("error") and status not in ("waiting_qr", "code_required", "password_required"):
                self.acc_hint_label.configure(text=f"❌ {st['error']}", text_color=BAD)
            elif st.get("error"):
                self.acc_hint_label.configure(text=f"⚠️ {st['error']}", text_color=BAD)
            if status == "done":
                self._acc_poll_token += 1
                self._acc_clear_pending()
                if self.acc_qr_label.winfo_manager():
                    self.acc_qr_label.pack_forget()
                self.acc_hint_label.configure(text="", text_color=MUTED)
                self.toast(f"✅ Аккаунт {st.get('result_phone') or ''} добавлен", OK)
                self._acc_refresh_accounts()
            elif status in ("error", "expired"):
                self._acc_poll_token += 1
                self._render_acc_pending(st)
            else:
                self._render_acc_pending(st)
        except Exception:
            pass

    def _acc_poll(self, login_id: str, token: int):
        while token == getattr(self, "_acc_poll_token", None):
            time.sleep(2.5)
            st = self.api.login_status(login_id)
            self.after(0, lambda st=st: self._acc_on_status(st, token))
            if st.get("status") in ("done", "error", "expired"):
                return

    def _acc_begin_poll(self, login_id: str, token: int):
        threading.Thread(target=self._acc_poll, args=(login_id, token), daemon=True).start()

    def _acc_start_qr(self):
        self._acc_poll_token = getattr(self, "_acc_poll_token", 0) + 1
        token = self._acc_poll_token
        self._acc_last_url = None
        self._acc_clear_pending()
        if self.acc_qr_label.winfo_manager():
            self.acc_qr_label.pack_forget()
        self.acc_hint_label.configure(text="Получаю QR-код…", text_color=MUTED)

        def work():
            res = self.api.qr_start()
            def done():
                if res.get("ok"):
                    self._acc_login_id = res.get("id")
                    self._acc_on_status(res, token)
                    self._acc_begin_poll(self._acc_login_id, token)
                else:
                    self.acc_hint_label.configure(text=f"❌ {res.get('error', 'Не удалось начать QR-вход')}", text_color=BAD)
            self.after(0, done)
        threading.Thread(target=work, daemon=True).start()

    def _acc_start_phone(self):
        phone = self.e_acc_phone.get().strip()
        if not phone:
            self.toast("Введи номер телефона", BAD)
            return
        self._acc_poll_token = getattr(self, "_acc_poll_token", 0) + 1
        token = self._acc_poll_token
        self._acc_clear_pending()

        def work():
            res = self.api.phone_start(phone)
            def done():
                if res.get("ok"):
                    self._acc_login_id = res.get("id")
                    self._acc_on_status(res, token)
                    self._acc_begin_poll(self._acc_login_id, token)
                else:
                    self.toast(f"❌ {res.get('error', 'Ошибка отправки кода')}", BAD)
            self.after(0, done)
        threading.Thread(target=work, daemon=True).start()

    def _acc_submit_code(self):
        entry = getattr(self, "_acc_code_entry", None)
        if entry is None or not self._acc_login_id:
            return
        code = entry.get().strip()
        token = self._acc_poll_token
        threading.Thread(target=lambda: self.after(
            0, lambda: self._acc_on_status(self.api.login_code(self._acc_login_id, code), token)), daemon=True).start()

    def _acc_submit_password(self):
        entry = getattr(self, "_acc_pw_entry", None)
        if entry is None or not self._acc_login_id:
            return
        password = entry.get()
        token = self._acc_poll_token
        threading.Thread(target=lambda: self.after(
            0, lambda: self._acc_on_status(self.api.login_password(self._acc_login_id, password), token)), daemon=True).start()

    # ------------------------------------------------------------------
    # WARMUP / CAMPAIGNS / PARSING
    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # 🌐 Прокси (верхний уровень): контроль IP каждого аккаунта
    # ------------------------------------------------------------------
    def tab_proxies_top(self):
        f = self.content
        ctk.CTkLabel(f, text="🌐 Прокси — контроль IP", font=("Segoe UI Bold", 21), text_color=ACCENT).pack(anchor="w", padx=22, pady=(18, 6))
        ctk.CTkLabel(f, text="Каждый аккаунт должен ходить в Telegram через СВОЙ прокси. Аккаунт без прокси при входе и прогреве светит твой реальный домашний IP — такие аккаунты подсвечены красным, их надо закрыть прокси в один клик.", font=("Segoe UI", 12), text_color=MUTED, wraplength=950, justify="left").pack(anchor="w", padx=22)
        self.lbl_ptx_summary = ctk.CTkLabel(f, text="Загрузка…", font=("Segoe UI Semibold", 13), text_color=TEXT)
        self.lbl_ptx_summary.pack(anchor="w", padx=22, pady=(12, 2))
        brow = ctk.CTkFrame(f, fg_color="transparent")
        brow.pack(fill="x", padx=22, pady=(4, 6))
        b_bulk = ctk.CTkButton(brow, text="🛡 Всем без прокси — назначить свободные", width=340, height=40, corner_radius=10, command=self._ptx_bulk)
        style_button(b_bulk, primary=True)
        b_bulk.pack(side="left", padx=(0, 8))
        b_chk = ctk.CTkButton(brow, text="🔍 Проверить все прокси", width=220, height=40, corner_radius=10, command=lambda: self._ptx_check(None))
        style_button(b_chk)
        b_chk.pack(side="left", padx=(0, 8))
        b_ref = ctk.CTkButton(brow, text="♻ Обновить", width=140, height=40, corner_radius=10, command=self._ptx_refresh)
        style_button(b_ref)
        b_ref.pack(side="left")
        self.lbl_ptx_warn = ctk.CTkLabel(f, text="", font=("Segoe UI Semibold", 12), text_color=BAD, justify="left")
        self.lbl_ptx_warn.pack(anchor="w", padx=22, pady=(0, 4))
        ctk.CTkLabel(f, text="👤 Аккаунты и их прокси", font=("Segoe UI Semibold", 15), text_color=TEXT).pack(anchor="w", padx=22, pady=(8, 4))
        self.ptx_acc_frame = ctk.CTkFrame(f, fg_color="transparent")
        self.ptx_acc_frame.pack(fill="x", padx=22, pady=(0, 6))
        ctk.CTkLabel(f, text="📡 Пул прокси (серверы)", font=("Segoe UI Semibold", 15), text_color=TEXT).pack(anchor="w", padx=22, pady=(8, 4))
        self.ptx_pool_frame = ctk.CTkFrame(f, fg_color="transparent")
        self.ptx_pool_frame.pack(fill="x", padx=22, pady=(0, 6))
        form = ctk.CTkFrame(f, fg_color=CARD, corner_radius=14, border_width=1, border_color="#263554")
        form.pack(fill="x", padx=22, pady=(12, 6))
        ctk.CTkLabel(form, text="➕ Добавить прокси вручную или спарсить список", font=("Segoe UI Bold", 14), text_color=TEXT).pack(anchor="w", padx=16, pady=(12, 6))
        row1 = ctk.CTkFrame(form, fg_color="transparent")
        row1.pack(fill="x", padx=16, pady=(0, 6))
        self.ptx_proto_menu = ctk.CTkOptionMenu(row1, values=["MTProto", "SOCKS5"], width=150, height=38, corner_radius=9)
        self.ptx_proto_menu.pack(side="left", padx=(0, 8))
        self.e_ptx_host = ctk.CTkEntry(row1, placeholder_text="Хост / IP, напр. 1.2.3.4", height=38, corner_radius=9)
        enable_paste(self.e_ptx_host)
        self.e_ptx_host.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.e_ptx_port = ctk.CTkEntry(row1, placeholder_text="Порт", width=110, height=38, corner_radius=9)
        enable_paste(self.e_ptx_port)
        self.e_ptx_port.pack(side="left")
        row2 = ctk.CTkFrame(form, fg_color="transparent")
        row2.pack(fill="x", padx=16, pady=(0, 8))
        self.e_ptx_secret = ctk.CTkEntry(row2, placeholder_text="Секрет MTProto (для SOCKS5 — логин)", height=38, corner_radius=9)
        enable_paste(self.e_ptx_secret)
        self.e_ptx_secret.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.e_ptx_pass = ctk.CTkEntry(row2, placeholder_text="Пароль (только SOCKS5)", height=38, corner_radius=9)
        enable_paste(self.e_ptx_pass)
        self.e_ptx_pass.pack(side="left", fill="x", expand=True)
        b_add = ctk.CTkButton(form, text="➕ Добавить прокси", height=40, corner_radius=10, command=self._ptx_add)
        style_button(b_add, primary=True)
        b_add.pack(fill="x", padx=16, pady=(2, 10))
        srow = ctk.CTkFrame(form, fg_color="transparent")
        srow.pack(fill="x", padx=16, pady=(0, 14))
        self.e_ptx_site = ctk.CTkEntry(srow, placeholder_text="Сайт со списком прокси (найдёт tg://proxy, t.me/proxy, host:port)", height=38, corner_radius=9)
        enable_paste(self.e_ptx_site)
        self.e_ptx_site.insert(0, "https://tgproxy.pink/proxy-list.json")
        self.e_ptx_site.pack(side="left", fill="x", expand=True, padx=(0, 8))
        b_parse = ctk.CTkButton(srow, text="🌐 Спарсить сайт", width=170, height=38, corner_radius=10, command=self._ptx_parse)
        style_button(b_parse)
        b_parse.pack(side="left", padx=(0, 8))
        b_preset = ctk.CTkButton(srow, text="🌐 tgproxy.pink", width=150, height=38, corner_radius=10,
                                 command=lambda: self._ptx_parse_preset("https://tgproxy.pink/proxy-list.json"))
        style_button(b_preset, primary=True)
        b_preset.pack(side="left")
        lrow = ctk.CTkFrame(form, fg_color="transparent")
        lrow.pack(fill="x", padx=16, pady=(0, 14))
        self.e_ptx_link = ctk.CTkEntry(lrow, placeholder_text="Своя ссылка на прокси: tg://proxy?server=…&port=…&secret=… или https://t.me/proxy?…", height=38, corner_radius=9)
        enable_paste(self.e_ptx_link)
        self.e_ptx_link.pack(side="left", fill="x", expand=True, padx=(0, 8))
        b_link = ctk.CTkButton(lrow, text="➕ По ссылке", width=150, height=38, corner_radius=10, command=self._ptx_add_link)
        style_button(b_link)
        b_link.pack(side="left", padx=(0, 8))
        b_qr = ctk.CTkButton(lrow, text="📷 QR-картинка", width=170, height=38, corner_radius=10, command=self._ptx_qr_pick)
        style_button(b_qr, primary=True)
        b_qr.pack(side="left")
        self._ptx_refresh()

    def _ptx_refresh(self):
        def work():
            px = self.api.proxies_list()
            ws = self.api.warmup_status()
            self.after(0, lambda: self._ptx_render(ws.get("accounts") or [], px.get("proxies") or []))
        threading.Thread(target=work, daemon=True).start()

    @staticmethod
    def _ptx_proto_name(proto) -> str:
        return "MTProto" if str(proto or "").startswith("mt") else "SOCKS5"

    def _ptx_render(self, accounts: list, proxies: list):
        acc_box = getattr(self, "ptx_acc_frame", None)
        pool_box = getattr(self, "ptx_pool_frame", None)
        if acc_box is None or pool_box is None:
            return
        for box in (acc_box, pool_box):
            for w in box.winfo_children():
                w.destroy()
        with_px = [a for a in accounts if a.get("proxy_label")]
        without = [a for a in accounts if not a.get("proxy_label")]
        risky = [a for a in accounts if a.get("direct_ip_risk")]
        free_px = [p for p in proxies if not p.get("account_id")]
        self.lbl_ptx_summary.configure(
            text=f"Аккаунтов: {len(accounts)} · с прокси: {len(with_px)} · ⚠️ без прокси (твой IP): {len(without)}"
                 f"  ·  прокси в пуле: {len(proxies)} (свободных: {len(free_px)})"
                 + (f"  ·  ⚠️ заходили с твоего IP: {len(risky)}" if risky else ""))
        if without:
            phones = ", ".join(str(a.get("phone") or a.get("id")) for a in without[:6])
            self.lbl_ptx_warn.configure(
                text=f"⚠️ ВНИМАНИЕ: {len(without)} акк. без прокси ({phones}) — при входе/прогреве Telegram увидит твой реальный IP. "
                     f"Назначь прокси в строке аккаунта или кнопкой выше (свободных в пуле: {len(free_px)}).",
                text_color=BAD)
        elif risky:
            phones = ", ".join(str(a.get("phone") or a.get("id")) for a in risky[:6])
            self.lbl_ptx_warn.configure(
                text=f"⚠️ {len(risky)} акк. заходили с твоего IP ({phones}) — их сессии были созданы без прокси. "
                     "Нажми «♻ Перезайти» в строке аккаунта: сессия сбросится, новый вход пойдёт уже через прокси.",
                text_color="#f59e0b")
        else:
            self.lbl_ptx_warn.configure(text="🛡 Все аккаунты ходят через прокси — твой IP не светится." if accounts else "",
                                        text_color=OK)
        if not accounts:
            ctk.CTkLabel(acc_box, text="Аккаунтов пока нет — добавь во вкладке «📱 TG-аккаунты».",
                         font=("Segoe UI", 12), text_color=MUTED).pack(anchor="w", pady=6)
        for a in accounts:
            aid = int(a["id"])
            row = ctk.CTkFrame(acc_box, fg_color=CARD2, corner_radius=10)
            row.pack(fill="x", pady=3)
            px_label = a.get("proxy_label") or ""
            if px_label:
                country = f" [{a.get('proxy_country')}]" if a.get("proxy_country") else ""
                lat = f" · {a.get('proxy_latency')} мс" if a.get("proxy_latency") else ""
                risk_txt = " · ⚠️ заходил с твоего IP" if a.get("direct_ip_risk") else ""
                cur_txt = f"🌐 {self._ptx_proto_name(a.get('proxy_protocol'))}{country} {px_label}{lat}{risk_txt}"
            else:
                cur_txt = "⚠️ БЕЗ ПРОКСИ — вход с твоего IP!"
            ctk.CTkLabel(row, text=cur_txt, font=("Segoe UI Semibold", 12),
                         text_color=BAD if (not px_label or a.get("direct_ip_risk")) else TEXT,
                         anchor="w").pack(side="left", padx=(12, 8), pady=8)
            ctk.CTkLabel(row, text=str(a.get("phone") or ""), font=("Segoe UI", 12), text_color=MUTED).pack(side="left", padx=(0, 8))
            labels_map = {"— без прокси —": 0}
            values = ["— без прокси —"]
            current_value = "— без прокси —"
            for px in proxies:
                proto = self._ptx_proto_name(px.get("protocol"))
                lab = f"{px.get('host')}:{px.get('port')} · {proto}"
                holder = px.get("account_id")
                if holder and int(holder) != aid:
                    lab += f" · занят ({px.get('account_phone') or holder})"
                lab += f" · #{px.get('id')}"
                labels_map[lab] = int(px["id"])
                values.append(lab)
                if holder and int(holder) == aid:
                    current_value = lab
            menu = ctk.CTkOptionMenu(row, values=values, width=330, height=34, corner_radius=8,
                                     command=lambda v, aid=aid, m=dict(labels_map): self._ptx_assign_pick(aid, v, m))
            menu.set(current_value)
            menu.pack(side="right", padx=10, pady=6)
            if a.get("direct_ip_risk"):
                b_rel = ctk.CTkButton(row, text="♻ Перезайти", width=124, height=34, corner_radius=8,
                                      command=lambda aid=aid: self._ptx_relogin(aid))
                style_button(b_rel, danger=True)
                b_rel.pack(side="right", padx=(0, 4), pady=6)
        if not proxies:
            ctk.CTkLabel(pool_box, text="Пул пуст — добавь прокси вручную ниже или спарсь tgproxy.pink.",
                         font=("Segoe UI", 12), text_color=MUTED).pack(anchor="w", pady=6)
        for px in proxies:
            row = ctk.CTkFrame(pool_box, fg_color=CARD2, corner_radius=10)
            row.pack(fill="x", pady=3)
            status = str(px.get("status") or "unknown")
            dcol = OK if status == "alive" else (BAD if status == "dead" else MUTED)
            proto = self._ptx_proto_name(px.get("protocol"))
            who = f"→ {px.get('account_phone')}" if px.get("account_phone") else "свободен"
            lat = f" · {px.get('latency_ms')} мс" if px.get("latency_ms") else ""
            country = f" [{px.get('country')}]" if px.get("country") else ""
            ee = " · ee FakeTLS (автоподбор пропускает)" if str(px.get("secret") or "").lower().startswith("ee") else ""
            ctk.CTkLabel(row, text="●", font=("Segoe UI", 14), text_color=dcol).pack(side="left", padx=(12, 4), pady=8)
            ctk.CTkLabel(row, text=f"{proto}{country} {px.get('host')}:{px.get('port')}\n{status}{lat} · {who} · #{px.get('id')}{ee}",
                         font=("Segoe UI", 12), text_color=TEXT, anchor="w").pack(side="left", fill="x", expand=True)
            b_chk = ctk.CTkButton(row, text="🔍", width=42, height=32, corner_radius=8,
                                  command=lambda pid=int(px["id"]): self._ptx_check(pid))
            style_button(b_chk)
            b_chk.pack(side="right", padx=(4, 10))
            b_del = ctk.CTkButton(row, text="🗑", width=42, height=32, corner_radius=8,
                                  command=lambda pid=int(px["id"]): self._ptx_delete(pid))
            style_button(b_del, danger=True)
            b_del.pack(side="right")

    def _ptx_assign_pick(self, account_id: int, value: str, labels_map: dict):
        proxy_id = int(labels_map.get(value, 0) or 0)

        def work():
            res = self.api.proxy_assign(proxy_id, account_id)

            def show():
                self.toast(res.get("reply") or res.get("error", "Ошибка"), OK if res.get("ok") else BAD)
                self._ptx_refresh()
            self.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    def _ptx_bulk(self):
        def work():
            px = self.api.proxies_list().get("proxies") or []
            accs = self.api.warmup_status().get("accounts") or []
            pairs = plan_bulk_assign(accs, px)
            done = 0
            for pid, aid in pairs:
                if self.api.proxy_assign(pid, aid).get("ok"):
                    done += 1

            def show():
                if pairs:
                    self.toast(f"🛡 Назначено прокси аккаунтам: {done} из {len(pairs)}", OK)
                else:
                    self.toast("Все аккаунты уже с прокси или свободных прокси в пуле нет", OK)
                self._ptx_refresh()
            self.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    def _ptx_check(self, proxy_id):
        def work():
            res = self.api.proxy_check(proxy_id)

            def show():
                self.toast(res.get("reply") or res.get("error", "Ошибка проверки"), OK if res.get("ok") else BAD)
                self._ptx_refresh()
            self.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    def _ptx_delete(self, proxy_id: int):
        def work():
            res = self.api.proxy_delete(proxy_id)

            def show():
                self.toast(res.get("reply") or res.get("error", "Ошибка"), OK if res.get("ok") else BAD)
                self._ptx_refresh()
            self.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    def _ptx_add(self):
        proto = "mtproto" if self.ptx_proto_menu.get() == "MTProto" else "socks5"
        data = {
            "protocol": proto,
            "host": self.e_ptx_host.get().strip(),
            "port": self.e_ptx_port.get().strip(),
            "secret": self.e_ptx_secret.get().strip() if proto == "mtproto" else "",
            "username": self.e_ptx_secret.get().strip() if proto != "mtproto" else "",
            "password": self.e_ptx_pass.get().strip(),
        }

        def work():
            res = self.api.proxy_add(data)

            def show():
                self.toast(res.get("reply") or res.get("error", "Ошибка"), OK if res.get("ok") else BAD)
                if res.get("ok"):
                    self.e_ptx_host.delete(0, "end")
                    self.e_ptx_port.delete(0, "end")
                    self.e_ptx_secret.delete(0, "end")
                    self.e_ptx_pass.delete(0, "end")
                    self._ptx_refresh()
            self.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    def _ptx_parse_preset(self, url: str):
        try:
            self.e_ptx_site.delete(0, "end")
            self.e_ptx_site.insert(0, url)
        except Exception:
            pass
        self._ptx_parse()

    def _ptx_add_link(self):
        link = self.e_ptx_link.get().strip()
        if not link:
            self.toast("Вставь ссылку на прокси (tg://proxy?… или t.me/proxy?…)", BAD)
            return

        def work():
            res = self.api.proxy_add_link(link)

            def show():
                self.toast(res.get("reply") or res.get("error", "Ошибка"), OK if res.get("ok") else BAD)
                if res.get("ok"):
                    self.e_ptx_link.delete(0, "end")
                    self._ptx_refresh()
            self.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    def _ptx_qr_pick(self):
        try:
            from tkinter import filedialog

            path = filedialog.askopenfilename(
                title="Картинка с QR-кодом прокси",
                filetypes=[("Изображения", "*.png *.jpg *.jpeg *.webp *.bmp"), ("Все файлы", "*.*")])
        except Exception as e:  # noqa: BLE001
            self.toast(f"Не открыть выбор файла: {e}", BAD)
            return
        if not path:
            return
        try:
            raw = Path(path).read_bytes()
        except Exception as e:  # noqa: BLE001
            self.toast(f"Не прочитать файл: {e}", BAD)
            return
        import base64 as _b64

        payload = _b64.b64encode(raw).decode()

        def work():
            res = self.api.proxy_qr_add(payload)

            def show():
                self.toast(res.get("reply") or res.get("error", "Ошибка"), OK if res.get("ok") else BAD)
                if res.get("ok"):
                    self._ptx_refresh()
            self.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    def _ptx_relogin(self, account_id: int):
        def work():
            res = self.api.account_relogin(int(account_id))

            def show():
                self.toast(res.get("reply") or res.get("error", "Ошибка"), OK if res.get("ok") else BAD)
                self._ptx_refresh()
            self.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    def _ptx_parse(self):
        url = self.e_ptx_site.get().strip()
        if not url:
            self.toast("Впиши адрес сайта со списком прокси", BAD)
            return

        def work():
            res = self.api.proxy_parse_site(url)

            def show():
                self.toast(res.get("reply") or res.get("error", "Ошибка"), OK if res.get("ok") else BAD)
                if res.get("ok"):
                    self._ptx_refresh()
            self.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------------
    # 🔥 Прогрев: живые «телефоны» аккаунтов (обновление без пересоздания)
    # ------------------------------------------------------------------
    def _bind_click_all(self, widget, fn):
        try:
            widget.bind("<Button-1>", fn)
        except Exception:
            pass
        try:
            for ch in widget.winfo_children():
                self._bind_click_all(ch, fn)
        except Exception:
            pass

    def _warm_make_phone(self, parent, wrap=185, click_idx=None):
        """One 'phone': caption (name/status/progress) + messenger body with
        chat bubbles + 'now doing' line below. Returns widget dict."""
        slot = ctk.CTkFrame(parent, fg_color="transparent")
        cap = ctk.CTkFrame(slot, fg_color="transparent")
        cap.pack(fill="x", padx=4, pady=(0, 3))
        dot = ctk.CTkLabel(cap, text="●", font=("Segoe UI", 13), text_color=MUTED)
        dot.pack(side="left")
        name = ctk.CTkLabel(cap, text="—", font=("Segoe UI Semibold", 13), text_color=TEXT, anchor="w")
        name.pack(side="left", padx=(6, 0))
        status = ctk.CTkLabel(cap, text="", font=("Segoe UI", 11), text_color=MUTED, anchor="w")
        status.pack(side="left", padx=8)
        prow3 = ctk.CTkFrame(slot, fg_color="transparent")
        prow3.pack(fill="x", padx=4, pady=(0, 5))
        plan = ctk.CTkLabel(prow3, text="", font=("Segoe UI", 10), text_color=ACCENT, anchor="w")
        plan.pack(side="left")
        bar = ctk.CTkProgressBar(prow3, height=8, corner_radius=4, progress_color=ACCENT, width=110)
        bar.pack(side="right")
        bar.set(0)
        body = ctk.CTkFrame(slot, fg_color="#0d1526", corner_radius=20, border_width=2, border_color="#263554")
        body.pack(fill="x", padx=2)
        sbar = ctk.CTkFrame(body, fg_color="transparent")
        sbar.pack(fill="x", padx=12, pady=(7, 0))
        clock = ctk.CTkLabel(sbar, text="", font=("Segoe UI", 9), text_color=MUTED)
        clock.pack(side="left")
        ctk.CTkLabel(sbar, text="5G  ▂▄▆  🔋", font=("Segoe UI", 9), text_color=MUTED).pack(side="right")
        head = ctk.CTkFrame(body, fg_color="transparent")
        head.pack(fill="x", padx=12, pady=(6, 2))
        avatar = ctk.CTkLabel(head, text="·", width=34, height=34, corner_radius=17,
                              fg_color="#33415c", text_color="white", font=("Segoe UI Bold", 13))
        avatar.pack(side="left")
        mid = ctk.CTkFrame(head, fg_color="transparent")
        mid.pack(side="left", fill="x", expand=True, padx=8)
        chat_name = ctk.CTkLabel(mid, text="Telegram", font=("Segoe UI Semibold", 12), text_color=TEXT, anchor="w")
        chat_name.pack(anchor="w")
        chat_sub = ctk.CTkLabel(mid, text="", font=("Segoe UI", 10), text_color=MUTED, anchor="w")
        chat_sub.pack(anchor="w")
        chat_area = ctk.CTkFrame(body, fg_color="transparent")
        chat_area.configure(height=150)  # requested height goes to configure(), NOT pack() (Tk pack has no -height)
        chat_area.pack(fill="x", padx=8, pady=(4, 2))
        bubbles = []
        for _ in range(5):
            brow = ctk.CTkFrame(chat_area, fg_color="transparent")
            bub = ctk.CTkLabel(brow, text="", font=("Segoe UI", 10), corner_radius=10,
                               anchor="w", justify="left", wraplength=wrap)
            bubbles.append({"row": brow, "bub": bub, "side": None, "text": None, "fg": None, "packed": False})
        typing = ctk.CTkLabel(body, text="", font=("Segoe UI Italic", 10), text_color=ACCENT, anchor="w")
        typing.pack(fill="x", padx=14, pady=(0, 2))
        ibar = ctk.CTkFrame(body, fg_color=CARD2, corner_radius=12)
        ibar.pack(fill="x", padx=10, pady=(0, 10))
        ctk.CTkLabel(ibar, text=" Сообщение…", font=("Segoe UI", 10), text_color=MUTED, anchor="w").pack(side="left", padx=8, pady=6)
        ctk.CTkLabel(ibar, text="➤", font=("Segoe UI", 11), text_color=ACCENT).pack(side="right", padx=10)
        current = ctk.CTkLabel(slot, text="", font=("Segoe UI", 11), text_color=TEXT, anchor="w", wraplength=wrap + 40)
        current.pack(fill="x", padx=4, pady=(5, 0))
        timer = ctk.CTkLabel(slot, text="", font=("Segoe UI", 10), text_color=MUTED, anchor="w")
        timer.pack(fill="x", padx=4, pady=(0, 2))
        proxy_l = ctk.CTkLabel(slot, text="", font=("Segoe UI", 10), text_color=MUTED, anchor="w", wraplength=wrap + 40)
        proxy_l.pack(fill="x", padx=4, pady=(0, 4))
        w = {"slot": slot, "dot": dot, "name": name, "status": status, "plan": plan, "bar": bar,
             "clock": clock, "avatar": avatar, "chat_name": chat_name, "chat_sub": chat_sub,
             "bubbles": bubbles, "typing": typing, "current": current, "timer": timer, "proxy": proxy_l}
        try:
            slot.pack(fill="both", expand=True)
        except Exception:
            pass
        if click_idx is not None:
            self._bind_click_all(slot, lambda e, i=click_idx: self._warm_phone_click(i))
        return w

    def _warm_build_canvas_slot(self, content):
        """Slot 0: caption + single-canvas phone + under-phone status lines."""
        cap = ctk.CTkFrame(content, fg_color="transparent")
        cap.pack(fill="x", padx=4, pady=(0, 3))
        dot = ctk.CTkLabel(cap, text="●", font=("Segoe UI", 13), text_color=MUTED)
        dot.pack(side="left")
        name = ctk.CTkLabel(cap, text="—", font=("Segoe UI Semibold", 13), text_color=TEXT, anchor="w")
        name.pack(side="left", padx=(6, 0))
        status = ctk.CTkLabel(cap, text="", font=("Segoe UI", 11), text_color=MUTED, anchor="w")
        status.pack(side="left", padx=8)
        werr = ctk.CTkLabel(content, text="", font=("Segoe UI", 9), text_color=BAD, anchor="w", wraplength=300)
        _diag_lines = getattr(self, "_warm_webview_diag_lines", []) or []
        _fail_reason = getattr(self, "_warm_webview_fail_reason", "")
        if _diag_lines:
            werr.configure(text="\n".join(_diag_lines))
        elif _fail_reason:
            werr.configure(text=f"⚠ WebView2 не запустился: {_fail_reason[:170]}")
        werr.pack(fill="x", padx=4, pady=(0, 2))
        cp = _WarmPhoneCanvas(self, content, width=254, height=532)
        cp.canvas.pack(pady=(0, 2))
        try:
            cp.canvas.bind("<Button-1>", lambda e: self._warm_phone_click(0))
        except Exception:
            pass
        current = ctk.CTkLabel(content, text="", font=("Segoe UI", 11), text_color=TEXT, anchor="w", wraplength=300)
        current.pack(fill="x", padx=4, pady=(5, 0))
        timer = ctk.CTkLabel(content, text="", font=("Segoe UI", 10), text_color=MUTED, anchor="w")
        timer.pack(fill="x", padx=4, pady=(0, 2))
        proxy_l = ctk.CTkLabel(content, text="", font=("Segoe UI", 10), text_color=MUTED, anchor="w", wraplength=300)
        proxy_l.pack(fill="x", padx=4, pady=(0, 4))
        return {"canvas_phone": cp, "webview_error": werr, "dot": dot, "name": name, "status": status,
                "current": current, "timer": timer, "proxy": proxy_l}

    def _warm_slot_caption(self, w, a, screens, acc_logs):
        phone = str(a.get("phone") or a.get("id") or "?")
        running = bool(a.get("running"))
        paused = bool(a.get("paused"))
        last = acc_logs[0] if acc_logs else None
        last_action = str(last.get("action") or "") if last else ""
        w["name"].configure(text=phone)
        if last_action == "proxy_pause" and not running:
            st_txt, st_col = "⛔ пауза — нет прокси", BAD
        elif paused:
            st_txt, st_col = "⏸ пауза", "#facc15"
        elif running:
            st_txt, st_col = "● работает", OK
        elif last_action == "stop":
            st_txt, st_col = "⏹ остановлен", MUTED
        elif str(a.get("warm_status") or "") == "warmed":
            st_txt, st_col = "✅ прогрет", OK
        elif str(a.get("warm_status") or "") == "warming":
            st_txt, st_col = "ждёт завтра", MUTED
        elif last and str(last.get("status") or "") == "error":
            st_txt, st_col = "⚠ ошибка", BAD
        else:
            st_txt, st_col = "не грелся", MUTED
        w["status"].configure(text=st_txt, text_color=st_col)
        try:
            w["dot"].configure(text_color=st_col if (running or paused or last_action == "proxy_pause") else MUTED)
        except Exception:
            pass
        verb = self._WARM_VERBS.get(last_action, "")
        scr = (screens or {}).get(str(a.get("id"))) if screens else None
        if scr and scr.get("phase") == "waiting":
            w["current"].configure(text=f"⏳ Ждёт {int(scr.get('wait_seconds') or 0)} сек (лимит Telegram)")
        elif paused:
            w["current"].configure(text="⏸ Прогрев на паузе")
        elif last_action == "proxy_pause" and not running:
            w["current"].configure(text="⛔ Нет рабочего прокси — аккаунт на паузе")
        elif running and verb:
            w["current"].configure(text=f"Сейчас: {verb}…")
        elif verb:
            w["current"].configure(text=f"Последнее: {verb}")
        else:
            w["current"].configure(text="")
        w["timer"].configure(text=self._warm_ago(last))
        px_label = a.get("proxy_label") or ""
        if px_label:
            proto = self._ptx_proto_name(a.get("proxy_protocol"))
            country = f" [{a.get('proxy_country')}]" if a.get("proxy_country") else ""
            risk_txt = " · ⚠️ заходил с твоего IP" if a.get("direct_ip_risk") else ""
            w["proxy"].configure(text=f"🌐 {proto}{country} {px_label}{risk_txt}",
                                 text_color=BAD if a.get("direct_ip_risk") else MUTED)
        else:
            w["proxy"].configure(text="⚠️ без прокси — твой IP", text_color=BAD)
        return scr

    def _warm_render_canvas_slot(self, w, a, screens, acc_logs):
        self._warm_slot_caption(w, a, screens, acc_logs)
        scr = (screens or {}).get(str(a.get("id"))) if screens else None
        if scr and not getattr(self, "_warm_demo_on", False):
            w["canvas_phone"].set_state(scr)

    def _warm_render_webview_slot(self, w, a, screens, acc_logs):
        self._warm_slot_caption(w, a, screens, acc_logs)
        scr = (screens or {}).get(str(a.get("id"))) if screens else None
        if scr and not getattr(self, "_warm_demo_on", False):
            w["webview_phone"].set_state(_phone_web.state_for_js(scr))

    def _warm_webview_diag(self, msg, w=None, bad=False):
        """Diagnostics line -> webview.log + the label under the phone (last 5 lines)."""
        try:
            lines = getattr(self, "_warm_webview_diag_lines", None)
            if lines is None:
                lines = self._warm_webview_diag_lines = []
        except Exception:
            lines = []
        lines.append(f"{time.strftime('%H:%M:%S')} {msg}")
        del lines[:-5]
        _wv_log(str(msg))
        targets = []
        if w is not None:
            targets.append(w)
        try:
            _phones0 = (getattr(self, "_warm_phones", []) or [{}])[0]
            if isinstance(_phones0, dict) and _phones0 not in targets:
                targets.append(_phones0)
        except Exception:
            pass
        text = "\n".join(lines)
        col = BAD if (bad or "ОШИБКА" in text) else MUTED
        for tw in targets:
            try:
                lab = tw.get("webview_error")
                if lab is not None:
                    lab.configure(text=text, text_color=col)
            except Exception:
                pass

    def _warm_webview_failed(self, reason, w=None):
        """WebView2 failure must be VISIBLE: log file + toast + in-slot error label."""
        reason = str(reason or "неизвестная ошибка")[:300]
        try:
            self._warm_webview_fail_reason = reason
        except Exception:
            pass
        _wv_log(f"WebView2: {reason}")
        try:
            print(f"[warmup] WebView2 не запустился: {reason}")
        except Exception:
            pass
        self._warm_webview_diag(f"ОШИБКА: {reason}", w, bad=True)
        try:
            self.toast(f"⚠ WebView2: {reason[:120]}", BAD)
        except Exception:
            pass

    def _warm_build_webview_slot(self, content):
        """Slot 0: caption + WebView2 phone (HTML chat list) + under-phone lines.

        The .NET runtime is loaded BEFORE any widget is packed, so a sync
        failure leaves no half-built black host behind (the v1.2.0 screenshot
        bug). The phone keeps its fixed 9:19.5 size, centered in the slot.
        Raises on early (sync) startup failure — caller logs the reason and
        falls back to the Canvas phone; async failures land in
        _warm_webview_failed and stay visible under the phone.
        """
        _wv_load_runtime()
        cap = ctk.CTkFrame(content, fg_color="transparent")
        cap.pack(fill="x", padx=4, pady=(0, 3))
        dot = ctk.CTkLabel(cap, text="●", font=("Segoe UI", 13), text_color=MUTED)
        dot.pack(side="left")
        name = ctk.CTkLabel(cap, text="—", font=("Segoe UI Semibold", 13), text_color=TEXT, anchor="w")
        name.pack(side="left", padx=(6, 0))
        status = ctk.CTkLabel(cap, text="", font=("Segoe UI", 11), text_color=MUTED, anchor="w")
        status.pack(side="left", padx=8)
        try:
            cap.bind("<Button-1>", lambda e: self._warm_phone_click(0))
        except Exception:
            pass
        host = ctk.CTkFrame(content, fg_color="#000000", corner_radius=16, border_width=1,
                            border_color="#263554", width=272, height=590)
        host.pack(pady=(0, 2))
        err = ctk.CTkLabel(content, text="", font=("Segoe UI", 9), text_color=MUTED, anchor="w", wraplength=300)
        err.pack(fill="x", padx=4, pady=(0, 2))
        current = ctk.CTkLabel(content, text="", font=("Segoe UI", 11), text_color=TEXT, anchor="w", wraplength=300)
        current.pack(fill="x", padx=4, pady=(5, 0))
        timer = ctk.CTkLabel(content, text="", font=("Segoe UI", 10), text_color=MUTED, anchor="w")
        timer.pack(fill="x", padx=4, pady=(0, 2))
        proxy_l = ctk.CTkLabel(content, text="", font=("Segoe UI", 10), text_color=MUTED, anchor="w", wraplength=300)
        proxy_l.pack(fill="x", padx=4, pady=(0, 4))
        wv = _WarmWebViewPhone(self, host)
        w = {"webview_phone": wv, "webview_error": err, "dot": dot, "name": name, "status": status,
             "current": current, "timer": timer, "proxy": proxy_l}
        wv._slot_w = w
        try:
            wv.start()
        except Exception:
            try:
                wv.destroy()
            except Exception:
                pass
            for _wd in (cap, host, err, current, timer, proxy_l):
                try:
                    _wd.destroy()
                except Exception:
                    pass
            raise
        return w

    def _warm_demo_toggle_webview(self, wv):
        """Slice ДЕМО for the webview phone: fake dialog list + tap highlight (step 2 will play chat too)."""
        if getattr(self, "_warm_demo_on", False):
            self._warm_demo_on = False
            self._warm_demo_token = getattr(self, "_warm_demo_token", 0) + 1
            scr = None
            try:
                aid0 = (getattr(self, "_warm_slot_ids", {}) or {}).get(0)
                scr = (getattr(self, "_warm_screens", {}) or {}).get(str(aid0)) if aid0 else None
            except Exception:
                scr = None
            wv.set_state(_phone_web.state_for_js(scr))
            self.toast("ДЕМО выключено — снова настоящие данные", OK)
            return
        self._warm_demo_on = True
        self._warm_demo_token = getattr(self, "_warm_demo_token", 0) + 1
        tok = self._warm_demo_token
        demo_dialogs = [
            {"id": 900001, "title": "ДЕМО · Группа тестировщиков", "photo": "", "initials": "ДЕ",
             "unread": 2, "pinned": False, "muted": False, "verified": False,
             "last_text": "А теперь напишу сообщение…", "last_time": "12:03", "last_out": False, "last_read": False},
            {"id": 900002, "title": "ДЕМО · Канал новостей", "photo": "", "initials": "ДК",
             "unread": 5, "pinned": True, "muted": True, "verified": True,
             "last_text": "главное за день", "last_time": "11:15", "last_out": False, "last_read": False},
            {"id": 900003, "title": "Избранное", "photo": "", "initials": "★",
             "unread": 0, "pinned": False, "muted": False, "verified": False,
             "last_text": "заметка", "last_time": "11:40", "last_out": True, "last_read": True},
        ]
        wv.set_state({"kind": "list", "demo": True, "dialogs": demo_dialogs})

        def _tap():
            if getattr(self, "_warm_demo_on", False) and getattr(self, "_warm_demo_token", 0) == tok:
                wv.set_state({"kind": "list", "demo": True, "dialogs": demo_dialogs, "tap": 0})

        self.after(900, _tap)
        self.toast("ДЕМО телефона: список чатов (webview)", "#f59e0b")

    def _warm_demo_toggle(self):
        """ДЕМО: scripted open/scroll/type/react play on the canvas phone (no real sends)."""
        phones = getattr(self, "_warm_phones", []) or []
        wv = phones[0].get("webview_phone") if phones else None
        if wv is not None:
            self._warm_demo_toggle_webview(wv)
            return
        cp = phones[0].get("canvas_phone") if phones else None
        if cp is None:
            self.toast("Телефон ещё не построен — зайди во вкладку прогрева", BAD)
            return
        if getattr(self, "_warm_demo_on", False):
            self._warm_demo_on = False
            self._warm_demo_token = getattr(self, "_warm_demo_token", 0) + 1
            cp.set_demo(False)
            scr = None
            try:
                aid0 = (getattr(self, "_warm_slot_ids", {}) or {}).get(0)
                scr = (getattr(self, "_warm_screens", {}) or {}).get(str(aid0)) if aid0 else None
            except Exception:
                scr = None
            if scr:
                cp.set_state(scr)
            self.toast("ДЕМО выключено — снова настоящие данные", OK)
            return
        try:
            photo_path = _warm_cache_path("photos/demo_photo.jpg")
            if photo_path is not None and not photo_path.exists():
                from PIL import Image, ImageDraw

                photo_path.parent.mkdir(parents=True, exist_ok=True)
                img = Image.new("RGB", (640, 420), "#20344d")
                dr = ImageDraw.Draw(img)
                for i in range(420):
                    dr.line([(0, i), (640, i)], fill=(32 + i // 6, 52 + i // 4, 77 + i // 3))
                dr.ellipse([250, 60, 390, 200], fill="#f59e0b")
                dr.polygon([(0, 420), (220, 220), (420, 420)], fill="#16283e")
                dr.polygon([(300, 420), (480, 260), (640, 420)], fill="#1d3550")
                img.save(photo_path, "JPEG", quality=85)
        except Exception:
            pass
        self._warm_demo_on = True
        self._warm_demo_token = getattr(self, "_warm_demo_token", 0) + 1
        tok = self._warm_demo_token
        cp.set_demo(True)
        today = time.strftime("%Y-%m-%d")
        yesterday = time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400))

        def M(mid, out, text, tm, date, photo="", ticks=None, reactions=None):
            return {"id": mid, "out": out, "text": text, "time": tm, "date": date, "photo": photo,
                    "ticks": (1 if out else 0) if ticks is None else ticks, "reactions": reactions or []}

        base_msgs = [
            M(1, False, "Вчера обсуждали обновление телефонов 📱", "23:41", yesterday),
            M(2, False, "Сегодня запустили живые экраны, смотри", "11:58", today),
            M(3, True, "Доброе утро! 👍", "11:59", today),
            M(4, False, "Смотри, фото тоже показывается", "12:00", today, photo="photos/demo_photo.jpg"),
            M(5, False, "Привет! Так выглядит настоящий чат — пузыри, время, хвосты", "12:01", today),
            M(6, True, "Вижу: чат, пузыри и время", "12:02", today),
            M(7, False, "А теперь напишу сообщение — смотри в поле ввода", "12:03", today),
        ]
        lst = {"kind": "list", "phase": "idle", "chat": None, "messages": [],
               "chats": [{"title": "ДЕМО · Группа тестировщиков", "last": "А теперь напишу сообщение…", "time": "12:03", "unread": 2, "initials": "ДЕ"},
                         {"title": "Избранное", "last": "заметка", "time": "11:40", "unread": 0, "initials": "★"},
                         {"title": "Новости · канал", "last": "главное за день", "time": "11:15", "unread": 5, "initials": "Н"}]}
        chat = {"kind": "chat", "phase": "idle",
                "chat": {"id": 424242, "title": "ДЕМО · Группа тестировщиков", "subtitle": "128 участников", "photo": "", "initials": "ДЕ"},
                "messages": list(base_msgs), "typing_text": "", "error": ""}

        def alive():
            return getattr(self, "_warm_demo_on", False) and getattr(self, "_warm_demo_token", 0) == tok

        def step(fn):
            def go():
                if alive():
                    fn()
            return go

        cp.set_state(lst)
        self.after(900, step(lambda: cp.set_demo_tap(0)))

        def _open():
            cp.set_demo_tap(None)
            cp.set_state(chat)

        self.after(1200, step(_open))
        self.after(1800, step(lambda: cp.set_state({**chat, "phase": "reading"})))
        self.after(3400, step(lambda: cp.set_state({**chat, "phase": "typing", "typing_text": "Привет! Это демо живого телефона 📱"})))

        def _sent():
            cur = cp.state or chat
            m2 = dict(cur)
            m2["messages"] = list(cur.get("messages") or []) + [
                M(8, True, "Привет! Это демо живого телефона 📱", time.strftime("%H:%M"), today, ticks=2)]
            m2["phase"] = "idle"
            m2["typing_text"] = ""
            m2["error"] = ""
            cp.set_state(m2)

        self.after(5800, step(_sent))

        def _react():
            cur = cp.state or chat
            m2 = dict(cur)
            mm = [dict(x) for x in (cur.get("messages") or [])]
            for x in mm:
                if x.get("id") == 5:
                    x["reactions"] = [{"emoji": "❤️", "count": 1, "me": True}]
            m2["messages"] = mm
            m2["phase"] = "idle"
            m2["error"] = ""
            cp.set_state(m2)

        self.after(6700, step(_react))

        def _err():
            cur = cp.state or chat
            m2 = dict(cur)
            m2["phase"] = "error"
            m2["error"] = "ДЕМО: чат не найден"
            cp.set_state(m2)

        self.after(7800, step(_err))
        self.toast("ДЕМО телефона: открытие чата, прокрутка, набор текста", "#f59e0b")

    def _warm_build_phones(self, count=5):
        holder = getattr(self, "warm_phones_frame", None)
        if holder is None:
            return
        for _old in getattr(self, "_warm_phones", []) or []:
            try:
                _owv = _old.get("webview_phone") if isinstance(_old, dict) else None
                if _owv is not None:
                    _owv.destroy()
            except Exception:
                pass
        self._warm_phones = []
        for i in range(count):
            outer = ctk.CTkFrame(holder, fg_color="transparent")
            content = ctk.CTkFrame(outer, fg_color="transparent")
            content.pack(fill="both", expand=True)
            w = None
            if i == 0:
                try:
                    w = self._warm_build_webview_slot(content)
                except Exception as exc:
                    try:
                        self._warm_webview_failed(exc)
                    except Exception:
                        pass
                    try:
                        w = self._warm_build_canvas_slot(content)
                    except Exception:
                        w = None
            try:
                if w is None:
                    w = self._warm_make_phone(content, wrap=185, click_idx=i)
            except Exception as exc:  # one broken phone must not kill the whole tab
                w = {"slot": ctk.CTkFrame(content, fg_color=CARD, corner_radius=16),
                     "outer": outer, "content": content, "_shown": "phone"}
                ctk.CTkLabel(w["slot"], text=f"⚠️ телефон не построился:\n{exc}",
                             font=("Segoe UI", 10), text_color=BAD).pack(padx=10, pady=20)
                w["slot"].pack(fill="both", expand=True)
                w["empty"] = w["slot"]
                self._warm_phones.append(w)
                outer.grid(row=0, column=i, sticky="nsew", padx=4, pady=4)
                continue
            w["outer"] = outer
            w["content"] = content
            empty = ctk.CTkFrame(outer, fg_color=CARD, corner_radius=16, border_width=1, border_color="#263554")
            ctk.CTkLabel(empty, text="＋", font=("Segoe UI Bold", 26), text_color=ACCENT).pack(pady=(64, 4))
            ctk.CTkLabel(empty, text="Добавить аккаунт", font=("Segoe UI Semibold", 13), text_color=TEXT).pack()
            ctk.CTkLabel(empty, text="пустой слот — аккаунт добавляется\nво вкладке «📱 TG-аккаунты»",
                         font=("Segoe UI", 10), text_color=MUTED).pack(pady=(2, 40))
            w["empty"] = empty
            w["_shown"] = "phone"
            self._bind_click_all(empty, lambda e: self.show_tab("accounts"))
            self._warm_phones.append(w)
            outer.grid(row=0, column=i, sticky="nsew", padx=4, pady=4)
        for c in range(count):
            try:
                holder.grid_columnconfigure(c, weight=1)
            except Exception:
                pass

        def _on_configure(e):
            wdt = int(getattr(e, "width", 0) or 0)
            if not wdt or wdt == getattr(self, "_warm_last_width", 0):
                return
            prev = getattr(self, "_warm_reflow_after", None)
            if prev:
                try:
                    self.after_cancel(prev)
                except Exception:
                    pass
            self._warm_reflow_after = self.after(180, lambda: self._warm_reflow(wdt))
        try:
            holder.bind("<Configure>", _on_configure)
        except Exception:
            pass

    def _warm_reflow(self, width):
        if width <= 1 or width == getattr(self, "_warm_last_width", 0):
            return
        self._warm_last_width = width
        per_row = max(1, min(5, int(width // 292) or 1))
        holder = getattr(self, "warm_phones_frame", None)
        if holder is None:
            return
        for i, w in enumerate(getattr(self, "_warm_phones", [])):
            r, c = divmod(i, per_row)
            try:
                w["outer"].grid(row=r, column=c, sticky="nsew", padx=4, pady=4)
            except Exception:
                pass
        for c in range(5):
            try:
                holder.grid_columnconfigure(c, weight=1 if c < per_row else 0)
            except Exception:
                pass

    def _warm_ago(self, lg) -> str:
        if not lg:
            return ""
        try:
            from datetime import datetime

            dt = datetime.fromisoformat(str(lg.get("created_at") or ""))
            secs = int((datetime.now() - dt).total_seconds())
        except Exception:
            return ""
        if secs < 0:
            secs = 0
        if secs < 60:
            return f"· {secs} сек назад"
        if secs < 3600:
            return f"· {secs // 60} мин назад"
        return f"· {secs // 3600} ч назад"

    def _warm_apply_phone(self, w, a, acc_logs, tick):
        phone = str(a.get("phone") or a.get("id") or "?")
        running = bool(a.get("running"))
        paused = bool(a.get("paused"))
        last = acc_logs[0] if acc_logs else None
        last_action = str(last.get("action") or "") if last else ""
        w["name"].configure(text=phone)
        w["avatar"].configure(text=phone[-2:] or "?", fg_color=ACCENT if (running and not paused) else "#33415c")
        if last_action == "proxy_pause" and not running:
            st_txt, st_col = "⛔ пауза — нет прокси", BAD
        elif paused:
            st_txt, st_col = "⏸ пауза", "#facc15"
        elif running:
            st_txt, st_col = "● работает", OK
        elif last_action == "stop":
            st_txt, st_col = "⏹ остановлен", MUTED
        elif str(a.get("warm_status") or "") == "warmed":
            st_txt, st_col = "✅ прогрет", OK
        elif str(a.get("warm_status") or "") == "warming":
            st_txt, st_col = "ждёт завтра", MUTED
        elif last and str(last.get("status") or "") == "error":
            st_txt, st_col = "⚠ ошибка", BAD
        else:
            st_txt, st_col = "не грелся", MUTED
        w["status"].configure(text=st_txt, text_color=st_col)
        w["dot"].configure(text_color=st_col if (running or paused or last_action == "proxy_pause") else MUTED)
        day = a.get("day")
        plan_name = a.get("plan_name") or ""
        actions = int(a.get("actions") or 0)
        limit = int(a.get("limit") or 0)
        w["plan"].configure(text=f"День {day} · {plan_name} · {actions}/{limit}" if limit
                            else f"День {day} · {plan_name}")
        w["bar"].set(max(0.0, min(1.0, actions / limit)) if limit else 0)
        try:
            from datetime import datetime as _dt

            w["clock"].configure(text=_dt.now().strftime("%H:%M"))
        except Exception:
            pass
        tgt = str(last.get("target") or "") if last else ""
        w["chat_name"].configure(text=tgt if tgt and tgt != "—" else "Telegram")
        if running and not paused:
            w["chat_sub"].configure(text="в сети", text_color=OK)
        elif paused:
            w["chat_sub"].configure(text="пауза", text_color="#facc15")
        elif last:
            w["chat_sub"].configure(text=f"был(а) {str(last.get('created_at') or '')[11:16] or '—'}", text_color=MUTED)
        else:
            w["chat_sub"].configure(text="", text_color=MUTED)
        seq = list(reversed(acc_logs[:5]))
        for bi, b in enumerate(w["bubbles"]):
            if bi < len(seq):
                lg = seq[bi]
                act = str(lg.get("action") or "")
                meta = self._WARM_ACTION_META.get(act, (act or "—", MUTED))[0]
                st = str(lg.get("status") or "")
                mark = " ✓" if st == "ok" else (" ⏭" if st == "skip" else (" ⚠" if st == "error" else ""))
                txt = f"{meta} {str(lg.get('target') or '')}{mark}".strip()[:52]
                if st == "error":
                    fg, tc, side = "#3a1522", "#fda4af", "left"
                elif act in self._WARM_OUTGOING:
                    fg, tc, side = ACCENT, "white", "right"
                else:
                    fg, tc, side = "#1c2942", TEXT, "left"
                if b["text"] != txt or b["fg"] != fg:
                    b["bub"].configure(text=txt, fg_color=fg, text_color=tc)
                    b["text"] = txt
                    b["fg"] = fg
                if not b["packed"] or b["side"] != side:
                    try:
                        b["row"].pack_forget()
                    except Exception:
                        pass
                    b["row"].pack(fill="x", pady=1)
                    try:
                        b["bub"].pack_forget()
                    except Exception:
                        pass
                    b["bub"].pack(side=side, padx=(36, 6) if side == "right" else (6, 36), pady=3)
                    b["side"] = side
                    b["packed"] = True
            else:
                if b["packed"]:
                    try:
                        b["row"].pack_forget()
                    except Exception:
                        pass
                    b["packed"] = False
                    b["side"] = None
                if b["text"] is not None:
                    b["bub"].configure(text="")
                    b["text"] = None
                    b["fg"] = None
        if running and not paused and last_action in ("chat_msg", "inter_chat"):
            w["typing"].configure(text=f"печатает{'.' * (1 + tick % 3)}")
        else:
            w["typing"].configure(text="")
        verb = self._WARM_VERBS.get(last_action, "")
        if paused:
            w["current"].configure(text="⏸ Прогрев на паузе")
        elif last_action == "proxy_pause" and not running:
            w["current"].configure(text="⛔ Нет рабочего прокси — аккаунт на паузе")
        elif running and verb:
            w["current"].configure(text=f"Сейчас: {verb}…")
        elif verb:
            w["current"].configure(text=f"Последнее: {verb}")
        else:
            w["current"].configure(text="")
        w["timer"].configure(text=self._warm_ago(last))
        px_label = a.get("proxy_label") or ""
        if px_label:
            proto = self._ptx_proto_name(a.get("proxy_protocol"))
            country = f" [{a.get('proxy_country')}]" if a.get("proxy_country") else ""
            risk_txt = " · ⚠️ заходил с твоего IP" if a.get("direct_ip_risk") else ""
            w["proxy"].configure(text=f"🌐 {proto}{country} {px_label}{risk_txt}",
                                 text_color=BAD if a.get("direct_ip_risk") else MUTED)
        else:
            w["proxy"].configure(text="⚠️ без прокси — твой IP", text_color=BAD)

    def _warm_select_account(self, idx: int):
        aid = (getattr(self, "_warm_slot_ids", {}) or {}).get(idx)
        if aid is None or not hasattr(self, "warm_menu"):
            return
        label = next((k for k, v in (getattr(self, "_warm_sel", {}) or {}).items()
                      if v is not None and int(v) == int(aid)), None)
        if label:
            try:
                self.warm_menu.set(label)
            except Exception:
                pass

    def _warm_phone_click(self, idx: int):
        if (getattr(self, "_warm_slot_ids", {}) or {}).get(idx) is None:
            return
        self._warm_select_account(idx)
        self._warm_open_phone(idx)

    def _warm_render_phones(self, accs: list, logs: list, screens=None):
        slots = getattr(self, "_warm_phones", None)
        if not slots:
            return
        if screens is None:
            screens = getattr(self, "_warm_screens", {}) or {}
        by_id = {}
        for a in accs or []:
            try:
                by_id[int(a["id"])] = a
            except Exception:
                continue
        cur = getattr(self, "_warm_slot_ids", {}) or {}
        placed = {aid: i for i, aid in cur.items() if aid in by_id}
        slot_ids = {i: aid for aid, i in placed.items()}
        used = set(placed)
        ordered = sorted(by_id.values(), key=lambda a: (0 if a.get("running") else 1, int(a["id"])))
        free_idx = [i for i in range(len(slots)) if i not in slot_ids]
        for a in ordered:
            aid = int(a["id"])
            if aid in used or not free_idx:
                continue
            slot_ids[free_idx.pop(0)] = aid
            used.add(aid)
        self._warm_slot_ids = slot_ids
        feed_by_acc: dict = {}
        for lg in logs or []:
            try:
                aid = int(lg.get("account_id"))
            except Exception:
                continue
            feed_by_acc.setdefault(aid, []).append(lg)
        tick = int(getattr(self, "_warm_tick", 0)) + 1
        self._warm_tick = tick
        for i, w in enumerate(slots):
            aid = slot_ids.get(i)
            a = by_id.get(aid) if aid is not None else None
            if a is None:
                if w.get("_shown") != "empty":
                    try:
                        w["content"].pack_forget()
                    except Exception:
                        pass
                    w["empty"].pack(fill="both", expand=True)
                    w["_shown"] = "empty"
                continue
            if w.get("_shown") != "phone":
                try:
                    w["empty"].pack_forget()
                except Exception:
                    pass
                w["content"].pack(fill="both", expand=True)
                w["_shown"] = "phone"
            if w.get("webview_phone") is not None:
                try:
                    self._warm_render_webview_slot(w, a, screens, feed_by_acc.get(aid) or [])
                except Exception:
                    pass
                continue
            if w.get("canvas_phone") is not None:
                try:
                    self._warm_render_canvas_slot(w, a, screens, feed_by_acc.get(aid) or [])
                except Exception:
                    pass
                continue
            try:
                self._warm_apply_phone(w, a, feed_by_acc.get(aid) or [], tick)
            except Exception:
                pass

    # --- big phone modal -------------------------------------------------
    def _warm_open_phone(self, idx: int):
        aid = (getattr(self, "_warm_slot_ids", {}) or {}).get(idx)
        if aid is None:
            return
        if getattr(self, "_warm_modal", None):
            self._warm_modal_show(idx)
            return
        top = ctk.CTkToplevel(self)
        try:
            top.title("📱 Аккаунт крупно")
        except Exception:
            pass
        try:
            top.geometry("1180x680")
        except Exception:
            pass
        overlay = ctk.CTkFrame(top, fg_color="#05070d")
        overlay.pack(fill="both", expand=True)
        try:
            overlay.bind("<Button-1>", lambda e: self._warm_close_modal())
        except Exception:
            pass
        self._warm_modal = {"top": top, "overlay": overlay, "account_id": int(aid),
                            "idx": idx, "sig": None, "phone": None}
        self._warm_modal_show(idx)
        try:
            top.attributes("-alpha", 0.0)
        except Exception:
            pass

        def _fade(step=0):
            m = getattr(self, "_warm_modal", None)
            if not m or m.get("top") is not top:
                return
            av = min(1.0, 0.18 * (step + 1))
            try:
                top.attributes("-alpha", av)
            except Exception:
                return
            if av < 1.0:
                self.after(24, lambda: _fade(step + 1))
        _fade(0)
        try:
            top.focus_set()
        except Exception:
            pass

    def _warm_modal_show(self, idx: int):
        m = getattr(self, "_warm_modal", None)
        if not m:
            return
        aid = (getattr(self, "_warm_slot_ids", {}) or {}).get(idx)
        if aid is None:
            return
        m["idx"] = idx
        m["account_id"] = int(aid)
        m["sig"] = None
        for ch in m["overlay"].winfo_children():
            ch.destroy()
        body = ctk.CTkFrame(m["overlay"], fg_color="transparent")
        body.pack(fill="both", expand=True, padx=26, pady=22)
        left = ctk.CTkFrame(body, fg_color="transparent")
        left.pack(side="left", fill="y", padx=(0, 22))
        phone_w = self._warm_make_phone(left, wrap=270)
        phone_w["slot"].pack(fill="both", expand=True)
        m["phone"] = phone_w
        right = ctk.CTkFrame(body, fg_color="transparent")
        right.pack(side="left", fill="both", expand=True)
        title = ctk.CTkLabel(right, text="📱 …", font=("Segoe UI Bold", 18), text_color=TEXT, anchor="w")
        title.pack(anchor="w", pady=(0, 8))
        ctk.CTkLabel(right, text="🖥 Журнал действий аккаунта",
                     font=("Segoe UI Semibold", 14), text_color=ACCENT).pack(anchor="w", pady=(0, 6))
        journal = ctk.CTkScrollableFrame(right, fg_color=BG, corner_radius=12, border_width=1, border_color="#263554")
        journal.pack(fill="both", expand=True, pady=(0, 12))
        brow = ctk.CTkFrame(right, fg_color="transparent")
        brow.pack(fill="x")
        m["btn_pause"] = ctk.CTkButton(brow, text="⏸ Пауза", width=140, height=40, corner_radius=10,
                                      command=lambda: self._warm_modal_ctl("pause"))
        style_button(m["btn_pause"])
        m["btn_pause"].pack(side="left", padx=(0, 8))
        m["btn_resume"] = ctk.CTkButton(brow, text="▶ Продолжить", width=160, height=40, corner_radius=10,
                                        command=lambda: self._warm_modal_ctl("resume"))
        style_button(m["btn_resume"], primary=True)
        m["btn_resume"].pack(side="left", padx=(0, 8))
        m["btn_stop"] = ctk.CTkButton(brow, text="⏹ Стоп", width=120, height=40, corner_radius=10,
                                      command=lambda: self._warm_modal_ctl("stop"))
        style_button(m["btn_stop"], danger=True)
        m["btn_stop"].pack(side="left", padx=(0, 8))
        b_close = ctk.CTkButton(brow, text="✕ Закрыть", width=140, height=40, corner_radius=10,
                                command=self._warm_close_modal)
        style_button(b_close)
        b_close.pack(side="left")
        ctk.CTkLabel(brow, text="← → листать аккаунты · Esc закрыть",
                     font=("Segoe UI", 11), text_color=MUTED).pack(side="left", padx=14)
        m["title"] = title
        m["journal"] = journal
        top = m["top"]
        for seq, fn in (("<Escape>", lambda e: self._warm_close_modal()),
                        ("<Left>", lambda e: self._warm_modal_nav(-1)),
                        ("<Right>", lambda e: self._warm_modal_nav(1))):
            try:
                top.bind(seq, fn)
            except Exception:
                pass
        self._warm_select_account(idx)
        self._warm_modal_update(getattr(self, "_warm_last_accs", []), getattr(self, "_warm_last_logs", []))

    def _warm_modal_nav(self, delta: int):
        m = getattr(self, "_warm_modal", None)
        if not m:
            return
        ids = sorted((getattr(self, "_warm_slot_ids", {}) or {}).keys())
        if not ids:
            return
        cur = m.get("idx", 0)
        pos = ids.index(cur) if cur in ids else 0
        self._warm_modal_show(ids[(pos + delta) % len(ids)])

    def _warm_modal_update(self, accs, logs):
        m = getattr(self, "_warm_modal", None)
        if not m or not m.get("phone"):
            return
        by_id = {}
        for a in accs or []:
            try:
                by_id[int(a["id"])] = a
            except Exception:
                continue
        a = by_id.get(int(m.get("account_id") or 0))
        if not a:
            return
        acc_logs = [lg for lg in (logs or []) if int(lg.get("account_id") or -1) == int(m["account_id"])]
        self._warm_apply_phone(m["phone"], a, acc_logs, int(getattr(self, "_warm_tick", 0)))
        try:
            m["title"].configure(text=f"📱 {a.get('phone')} — день {a.get('day')} · {a.get('plan_name') or ''}")
        except Exception:
            pass
        sig = tuple((lg.get("id"), lg.get("status")) for lg in acc_logs)
        if sig != m.get("sig"):
            m["sig"] = sig
            box = m["journal"]
            for ch in box.winfo_children():
                ch.destroy()
            if not acc_logs:
                ctk.CTkLabel(box, text="Действий пока нет.",
                             font=("Segoe UI", 12), text_color=MUTED).pack(anchor="w", padx=10, pady=8)
            for lg in acc_logs:
                meta = self._WARM_ACTION_META.get(str(lg.get("action") or ""), (str(lg.get("action") or "—"), MUTED))
                st = str(lg.get("status") or "")
                scol = OK if st == "ok" else (BAD if st == "error" else MUTED)
                row = ctk.CTkFrame(box, fg_color=CARD2, corner_radius=8)
                row.pack(fill="x", pady=2, padx=4)
                ctk.CTkLabel(row, text=str(lg.get("created_at") or "")[11:19],
                             font=("Consolas", 10), text_color=MUTED).pack(side="left", padx=(10, 6), pady=5)
                ctk.CTkLabel(row, text=meta[0], font=("Segoe UI Semibold", 11),
                             text_color=meta[1]).pack(side="left", padx=(0, 8))
                ctk.CTkLabel(row, text=str(lg.get("target") or ""), font=("Segoe UI", 11),
                             text_color=TEXT).pack(side="left", fill="x", expand=True)
                ctk.CTkLabel(row, text=f"[{st}]", font=("Consolas", 10), text_color=scol).pack(side="right", padx=(0, 10))
        running = bool(a.get("running"))
        paused = bool(a.get("paused"))
        try:
            m["btn_pause"].configure(state="disabled" if (paused or not running) else "normal")
            m["btn_resume"].configure(state="normal" if paused else "disabled")
            m["btn_stop"].configure(state="normal" if running else "disabled")
        except Exception:
            pass

    def _warm_modal_ctl(self, action: str):
        m = getattr(self, "_warm_modal", None)
        if not m:
            return
        aid = int(m.get("account_id") or 0)

        def work():
            res = self.api.warmup_control(aid, action)

            def show():
                self.toast(res.get("reply") or res.get("error", "Ошибка"), OK if res.get("ok") else BAD)
                self._warm_refresh()
            self.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    def _warm_close_modal(self):
        m = getattr(self, "_warm_modal", None)
        self._warm_modal = None
        if m:
            try:
                m["top"].destroy()
            except Exception:
                pass

    def tab_warmup(self):
        f = self.content
        ctk.CTkLabel(f, text="🔥 Прогрев аккаунтов", font=("Segoe UI Bold", 21), text_color=ACCENT).pack(anchor="w", padx=22, pady=(18, 6))
        ctk.CTkLabel(f, text="План по дням (профиль → подписки/чтение → чаты и диалоги между своими аккаунтами), кулдаун 24 ч между днями. Телефоны ниже показывают живой прогрев каждого аккаунта, подробный лог — ещё ниже.",
                     font=("Segoe UI", 12), text_color=MUTED).pack(anchor="w", padx=22)
        self._warm_poll_token = getattr(self, "_warm_poll_token", 0) + 1
        self._warm_sel: dict = {}
        row = ctk.CTkFrame(f, fg_color="transparent")
        row.pack(fill="x", padx=22, pady=(16, 4))
        self.warm_menu = ctk.CTkOptionMenu(row, values=["Загрузка аккаунтов…"], height=40, corner_radius=10,
                                           dynamic_resizing=False, width=420)
        self.warm_menu.pack(side="left", fill="x", expand=True, padx=(0, 8))
        b = ctk.CTkButton(row, text="🔥 Запустить прогрев", width=200, height=40, corner_radius=10, command=self._warm_start)
        style_button(b, primary=True)
        b.pack(side="left")
        self.lbl_warm_plan = ctk.CTkLabel(f, text="", font=("Segoe UI", 12), text_color=ACCENT)
        self.lbl_warm_plan.pack(anchor="w", padx=22)
        prow = ctk.CTkFrame(f, fg_color="transparent")
        prow.pack(fill="x", padx=22, pady=(10, 2))
        ctk.CTkLabel(prow, text="📱 Живой прогрев", font=("Segoe UI Semibold", 15), text_color=TEXT).pack(side="left")
        ctk.CTkLabel(prow, text="до 5 телефонов · клик открывает телефон крупно (журнал + пауза/стоп) · обновляется без моргания",
                     font=("Segoe UI", 11), text_color=MUTED).pack(side="left", padx=10)
        _demo_btn = ctk.CTkButton(prow, text="▶ ДЕМО телефона", width=170, height=32, corner_radius=9,
                                  command=self._warm_demo_toggle)
        style_button(_demo_btn)
        _demo_btn.pack(side="right")
        ctk.CTkLabel(prow, text="ДЕМО", font=("Segoe UI Bold", 11), text_color="#f59e0b").pack(side="right", padx=(0, 6))
        self.warm_phones_frame = ctk.CTkFrame(f, fg_color="transparent")
        self.warm_phones_frame.pack(fill="x", padx=18, pady=(2, 6))
        self._warm_slot_ids: dict = {}
        try:
            self._warm_build_phones(5)
        except Exception as exc:  # phones are decorative — the tab/log must still work
            try:
                self.toast(f"Телефоны прогрева не построились: {exc}", BAD)
            except Exception:
                pass
        lrow = ctk.CTkFrame(f, fg_color="transparent")
        lrow.pack(fill="x", padx=22, pady=(6, 4))
        ctk.CTkLabel(lrow, text="🖥 Лог прогрева", font=("Segoe UI Semibold", 15), text_color=TEXT).pack(side="left")
        ctk.CTkLabel(lrow, text="свежее сверху · окно ниже телефонов · обновляется только когда есть новое",
                     font=("Segoe UI", 11), text_color=MUTED).pack(side="left", padx=10)
        self.warm_log_box = ctk.CTkScrollableFrame(f, fg_color=BG, corner_radius=12, border_width=1, border_color="#263554", height=205)
        self.warm_log_box.pack(fill="x", padx=22, pady=(0, 14))
        try:
            self._warm_refresh()
        except Exception:
            pass

    def _warm_refresh(self):
        token = getattr(self, "_warm_poll_token", 0)

        def work():
            try:
                res = self.api.warmup_status()
            except Exception as e:  # noqa: BLE001 - the poll must never die
                res = {"ok": False, "error": str(e)[:150]}

            def show():
                try:
                    if token != getattr(self, "_warm_poll_token", token):
                        return  # stale result (tab rebuilt) — reschedule below still runs
                    if res.get("ok"):
                        accs = res.get("accounts") or []
                        logs = res.get("logs") or []
                        self._warm_last_accs = accs
                        self._warm_last_logs = logs
                        screens = res.get("screens") or {}
                        self._warm_screens = screens
                        try:
                            prev_id = self._warm_sel.get(self.warm_menu.get()) if hasattr(self, "warm_menu") else None
                            self._warm_sel = {"Все аккаунты": None}
                            values = ["Все аккаунты"]
                            for a in accs:
                                label = f"{a.get('phone')} · день {a.get('day')} · {a.get('warm_status')} · действий: {a.get('actions')}"
                                self._warm_sel[label] = int(a["id"])
                                values.append(label)
                            self.warm_menu.configure(values=values)
                            restore = next((k for k, v in self._warm_sel.items() if v == prev_id and prev_id is not None), "Все аккаунты")
                            self.warm_menu.set(restore if restore in values else values[0])
                            sel_id = self._warm_sel.get(self.warm_menu.get())
                        except Exception:
                            sel_id = None
                        sel = next((a for a in accs if sel_id is not None and int(a["id"]) == sel_id), None)
                        if sel:
                            cd = ""
                            lf = sel.get("last_full_warmup_date") or ""
                            try:
                                from datetime import datetime, timedelta

                                if lf and datetime.now() - datetime.fromisoformat(str(lf)) < timedelta(hours=24):
                                    cd = " · ⏳ кулдаун до завтра"
                            except Exception:
                                pass
                            plan_txt = f"📅 День {sel.get('day')} — «{sel.get('plan_name')}» · статус: {sel.get('warm_status')} · действий сегодня: {sel.get('actions')}{cd}"
                        else:
                            plan_txt = f"Аккаунтов: {len(accs)} · прогрев пойдёт по очереди, между аккаунтами пауза"
                        try:
                            self._warm_render_phones(accs, logs, screens)
                        except Exception:
                            pass
                        try:
                            self._warm_render_logs(logs)
                        except Exception:
                            pass
                        try:
                            if getattr(self, "_warm_modal", None):
                                self._warm_modal_update(accs, logs)
                        except Exception:
                            pass
                        try:
                            self.lbl_warm_plan.configure(text=plan_txt)
                        except Exception:
                            pass
                    else:
                        try:
                            self.lbl_warm_plan.configure(
                                text=f"⚠️ Статус прогрева не обновился: {res.get('error') or 'сервер не отвечает'} (повтор через секунду)")
                        except Exception:
                            pass
                except Exception:
                    pass  # the poll must NEVER die — reschedule below
                finally:
                    if getattr(self, "current_tab", "") == "warmup":
                        try:
                            self.after(1000, self._warm_refresh)
                        except Exception:
                            pass
            self.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    _WARM_ACTION_META = {
        "login": ("🔑 Вход", "#38bdf8"), "online": ("🟢 Онлайн", "#22c55e"),
        "read": ("👁 Чтение", "#38bdf8"), "react": ("❤️ Реакция", "#f472b6"),
        "subscribe": ("➕ Подписка", "#22c55e"), "subscribe_random": ("➕ Подписка", "#22c55e"),
        "join_chat": ("💬 В чат", "#38bdf8"), "post": ("✍️ Пост", "#facc15"),
        "saved_msg": ("📝 Избранное", "#facc15"), "chat_msg": ("💬 Чат", "#38bdf8"),
        "chat": ("💬 Чат", "#38bdf8"), "dm": ("📩 Личка", "#facc15"),
        "dialog": ("💬 Диалог", "#38bdf8"), "inter_account": ("🤝 Диалог своих", "#facc15"),
        "profile": ("👤 Профиль", "#a78bfa"), "view_profile": ("👀 Профиль", "#a78bfa"),
        "view": ("👀 Профиль", "#a78bfa"), "privacy": ("🔒 Приват", "#a78bfa"),
        "finish": ("🏁 День готов", "#22c55e"), "floodwait": ("⏳ Пауза", "#facc15"),
        "setup_profile": ("🪪 Профиль", "#a78bfa"), "critical": ("💥 Ошибка", "#ef4444"),
        "pause": ("⏸ Пауза", "#facc15"), "resume": ("▶ Продолжить", "#22c55e"),
        "stop": ("⏹ Стоп", "#facc15"), "proxy_pause": ("⛔ Нет прокси", "#ef4444"),
        "inter_chat": ("🤝 Диалог своих", "#facc15"),
        "skip": ("⏭ Пропуск", "#64748b"), "error": ("⚠️ Ошибка", "#ef4444"),
    }

    _WARM_VERBS = {
        "login": "входит в аккаунт", "online": "открывает Telegram",
        "read": "открывает и читает канал", "react": "ставит реакцию",
        "subscribe": "подписывается на канал", "subscribe_random": "подписывается на канал",
        "join_chat": "вступает в чат", "view_profile": "смотрит профиль",
        "saved_msg": "пишет в Избранное", "chat_msg": "пишет в чат",
        "inter_chat": "переписывается со своим аккаунтом", "dialog": "переписывается",
        "profile_setup": "настраивает профиль", "setup_profile": "настраивает профиль",
        "finish": "завершил день плана", "pause": "на паузе", "resume": "продолжает прогрев",
        "stop": "остановлен вручную", "proxy_pause": "ждёт рабочий прокси",
        "floodwait": "ждёт после лимита Telegram",
    }
    _WARM_OUTGOING = {"chat_msg", "saved_msg", "inter_chat", "post", "dm", "dialog"}

    def _warm_render_logs(self, logs: list):
        box = getattr(self, "warm_log_box", None)
        if box is None:
            return
        # Anti-flicker: rebuild rows ONLY when the log content actually
        # changed (poll runs every 4s even when idle) + keep scroll position.
        sig = tuple((lg.get("id"), lg.get("status"), lg.get("error")) for lg in logs[:40])
        if getattr(self, "_warm_log_sig", None) == sig and getattr(self, "_warm_log_box", None) is box:
            return
        self._warm_log_box = box  # signature is stored only after a successful build (below)
        yview = None
        try:
            yview = box._parent_canvas.yview()
        except Exception:
            pass
        for w in box.winfo_children():
            w.destroy()
        if not logs:
            ctk.CTkLabel(box, text="Логов пока нет — запусти прогрев, действия появятся здесь цветными строками.",
                         font=("Segoe UI", 12), text_color=MUTED).pack(anchor="w", padx=12, pady=10)
            self._warm_log_sig = sig
            return
        for lg in logs[:40]:
            status = str(lg.get("status") or "")
            scol = OK if status == "ok" else (BAD if status == "error" else MUTED)
            action = str(lg.get("action") or "")
            alabel, acol = self._WARM_ACTION_META.get(action, (action or "—", MUTED))
            row = ctk.CTkFrame(box, fg_color=CARD2, corner_radius=8)
            row.pack(fill="x", pady=2, padx=4)
            ctk.CTkLabel(row, text=str(lg.get("created_at") or "")[11:19], font=("Consolas", 10), text_color=MUTED).pack(side="left", padx=(10, 6), pady=5)
            ctk.CTkLabel(row, text=alabel, font=("Segoe UI Semibold", 12), text_color=acol).pack(side="left", padx=(0, 8))
            ctk.CTkLabel(row, text=str(lg.get("phone") or "—"), font=("Segoe UI", 12), text_color=TEXT).pack(side="left", padx=(0, 8))
            ctk.CTkLabel(row, text=str(lg.get("target") or ""), font=("Segoe UI", 12), text_color=TEXT, wraplength=420, anchor="w").pack(side="left", fill="x", expand=True, padx=(0, 8))
            if lg.get("error"):
                ctk.CTkLabel(row, text=str(lg["error"])[:64], font=("Segoe UI", 11), text_color=BAD).pack(side="left", padx=(0, 8))
            ctk.CTkLabel(row, text=f"[{status or '…'}]", font=("Consolas", 11), text_color=scol).pack(side="right", padx=(0, 10))
        self._warm_log_sig = sig
        if yview:
            try:
                box._parent_canvas.yview_moveto(yview[0])
            except Exception:
                pass

    def _warm_start(self):
        aid = self._warm_sel.get(self.warm_menu.get()) if hasattr(self, "_warm_sel") else None

        def work():
            res = self.api.warmup_start(aid)
            self.after(0, lambda: (self.toast(res.get("reply") or res.get("error", ""), OK if res.get("ok") else BAD),
                                   self.after(500, self._warm_refresh)))
        threading.Thread(target=work, daemon=True).start()

    def tab_campaigns(self):
        f = self.content
        ctk.CTkLabel(f, text="📣 Рассылки (кампании)", font=("Segoe UI Bold", 21), text_color=ACCENT).pack(anchor="w", padx=22, pady=(18, 6))
        ctk.CTkLabel(f, text="Выбери аккаунты и тексты (несколько текстов — через пустую строку), кампания стартует сразу.",
                     font=("Segoe UI", 12), text_color=MUTED).pack(anchor="w", padx=22)
        self.e_camp_name = ctk.CTkEntry(f, placeholder_text="Название кампании", height=38, corner_radius=9)
        enable_paste(self.e_camp_name)
        self.e_camp_name.pack(fill="x", padx=22, pady=(12, 4))
        self.e_camp_handler = ctk.CTkEntry(f, placeholder_text="Handler username, напр. @myhandler", height=38, corner_radius=9)
        enable_paste(self.e_camp_handler)
        self.e_camp_handler.pack(fill="x", padx=22, pady=4)
        brow = ctk.CTkFrame(f, fg_color="transparent")
        brow.pack(fill="x", padx=22, pady=(2, 6))
        ctk.CTkLabel(brow, text="🌐 Обход фильтров:", font=("Segoe UI", 12), text_color=TEXT).pack(side="left")
        self.camp_bypass_menu = ctk.CTkOptionMenu(brow, values=["Нет", "Транслит латиницей", "Символы (обход)"], width=220, height=36, corner_radius=9)
        self.camp_bypass_menu.set("Символы (обход)")
        self.camp_bypass_menu.pack(side="left", padx=8)
        ctk.CTkLabel(brow, text="«Символы» = транслит + подмена букв + невидимые символы — как делаем мы", font=("Segoe UI", 11), text_color=MUTED).pack(side="left")
        ctk.CTkLabel(f, text="💾 Сохранившиеся тексты — кнопка «Вставить» добавит текст в кампанию:",
                     font=("Segoe UI Semibold", 12), text_color=TEXT).pack(anchor="w", padx=22, pady=(6, 2))
        self.camp_saved_box = ctk.CTkScrollableFrame(f, fg_color=CARD2, corner_radius=12, height=116)
        self.camp_saved_box.pack(fill="x", padx=22, pady=(0, 4))
        self.camp_acc_frame = ctk.CTkFrame(f, fg_color="transparent")
        self.camp_acc_frame.pack(fill="x", padx=22, pady=6)
        self._camp_checks: dict[int, object] = {}
        self.txt_camp_texts = ctk.CTkTextbox(f, height=110, corner_radius=12, fg_color=CARD2, text_color=TEXT, font=("Segoe UI", 13))
        self.txt_camp_texts.pack(fill="x", padx=22, pady=4)
        trow = ctk.CTkFrame(f, fg_color="transparent")
        trow.pack(fill="x", padx=22, pady=(0, 2))
        self.e_camp_test_target = ctk.CTkEntry(trow, placeholder_text="Тест: @твой_юзер или ID — пришлёт первый выбранный аккаунт", height=38, corner_radius=9)
        enable_paste(self.e_camp_test_target)
        self.e_camp_test_target.pack(side="left", fill="x", expand=True, padx=(0, 8))
        b_test = ctk.CTkButton(trow, text="🧪 Отправить тест", width=180, height=38, corner_radius=10, command=self._camp_test_send)
        style_button(b_test)
        b_test.pack(side="left")
        b = ctk.CTkButton(f, text="🚀 Создать и запустить кампанию", height=42, corner_radius=10, command=self._camp_create)
        style_button(b, primary=True)
        b.pack(fill="x", padx=22, pady=8)
        ctk.CTkLabel(f, text="Существующие кампании", font=("Segoe UI Semibold", 15), text_color=TEXT).pack(anchor="w", padx=22, pady=(10, 4))
        self.camp_list_frame = ctk.CTkFrame(f, fg_color="transparent")
        self.camp_list_frame.pack(fill="both", expand=True, padx=22, pady=4)

        def load_accs():
            res = self.api.accounts()
            accs = res.get("accounts") or []

            def show():
                for w in self.camp_acc_frame.winfo_children():
                    w.destroy()
                self._camp_checks = {}
                if not accs:
                    ctk.CTkLabel(self.camp_acc_frame, text="Нет аккаунтов — добавь во вкладке «📱 TG-аккаунты».",
                                 font=("Segoe UI", 12), text_color=MUTED).pack(anchor="w")
                for a in accs:
                    var = ctk.BooleanVar(value=True)
                    self._camp_checks[int(a["id"])] = var
                    ctk.CTkCheckBox(self.camp_acc_frame, text=str(a.get("phone")), variable=var,
                                    fg_color=ACCENT).pack(anchor="w", pady=2)
            self.after(0, show)
        threading.Thread(target=load_accs, daemon=True).start()
        self._camp_load_saved()
        self._camp_refresh_list()

    def _camp_refresh_list(self):
        def work():
            res = self.api.campaigns()
            camps = res.get("campaigns") or []

            def show():
                for w in self.camp_list_frame.winfo_children():
                    w.destroy()
                if not camps:
                    ctk.CTkLabel(self.camp_list_frame, text="Кампаний пока нет.", font=("Segoe UI", 12), text_color=MUTED).pack(anchor="w")
                    return
                for camp in camps:
                    row = ctk.CTkFrame(self.camp_list_frame, fg_color=CARD2, corner_radius=10)
                    row.pack(fill="x", pady=3)
                    ctk.CTkLabel(row, text=f"#{camp.get('id')} {camp.get('name')} · {camp.get('handler_username')} · {camp.get('status')}",
                                 font=("Segoe UI", 12), text_color=TEXT).pack(side="left", padx=12, pady=8)
                    b_stop = ctk.CTkButton(row, text="⏸ Пауза", width=84, height=30, corner_radius=8,
                                           command=lambda cid=camp["id"]: self._camp_set_status(cid, False))
                    style_button(b_stop, danger=True)
                    b_stop.pack(side="right", padx=(4, 10))
                    b_start = ctk.CTkButton(row, text="▶ Старт", width=84, height=30, corner_radius=8,
                                            command=lambda cid=camp["id"]: self._camp_set_status(cid, True))
                    style_button(b_start, primary=True)
                    b_start.pack(side="right")
            self.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    def _camp_set_status(self, campaign_id: int, start: bool):
        def work():
            res = self.api.start_campaign(campaign_id) if start else self.api.stop_campaign(campaign_id)
            self.after(0, lambda: (self.toast(res.get("reply") or res.get("error", ""), OK if res.get("ok") else BAD),
                                   self._camp_refresh_list()))
        threading.Thread(target=work, daemon=True).start()

    def _camp_create(self):
        name = self.e_camp_name.get().strip() or "Кампания"
        handler = self.e_camp_handler.get().strip()
        ids = [aid for aid, var in self._camp_checks.items() if var.get()]
        raw = self.txt_camp_texts.get("1.0", "end").strip()
        texts = [t.strip() for t in raw.split("\n\n") if t.strip()] or ([raw] if raw else [])
        if not texts:
            self.toast("Добавь хотя бы один текст рассылки", BAD)
            return
        if not ids:
            self.toast("Выбери хотя бы один аккаунт", BAD)
            return

        def work():
            res = self.api.create_campaign(name, handler, ids, texts, self._camp_bypass_mode())
            self.after(0, lambda: (self.toast(res.get("reply") or res.get("error", "Ошибка"), OK if res.get("ok") else BAD),
                                   self._camp_refresh_list()))
        threading.Thread(target=work, daemon=True).start()

    def _camp_bypass_mode(self) -> int:
        try:
            v = self.camp_bypass_menu.get()
        except Exception:
            return 0
        return {"Транслит латиницей": 1, "Символы (обход)": 2}.get(v, 0)

    def _camp_load_saved(self):
        def work():
            res = self.api.mail_texts()
            templates = res.get("templates") or []
            aichat = res.get("aichat") or []

            def show():
                box = getattr(self, "camp_saved_box", None)
                if box is None:
                    return
                for w in box.winfo_children():
                    w.destroy()
                items = []
                for t in templates:
                    items.append((f"Шаблон #{t.get('id')}", str(t.get("text") or "")))
                for a in aichat:
                    who = a.get("phone") or f"акк #{a.get('account_id')}"
                    extra = " 🖼" if a.get("image_name") else ""
                    items.append((f"ИИ-переписка · {who}{extra}", str(a.get("text") or "")))
                if not items:
                    ctk.CTkLabel(box, text="Пока пусто: впиши текст в поле кампаний ниже или настрой «💬 ИИ-переписка» в «📱 TG Аккаунты» — сохранённый текст появится здесь.",
                                 font=("Segoe UI", 12), text_color=MUTED, wraplength=860, justify="left").pack(anchor="w", padx=10, pady=8)
                    return
                for label, text in items:
                    row = ctk.CTkFrame(box, fg_color="transparent")
                    row.pack(fill="x", pady=2, padx=4)
                    preview = text.replace("\n", " ")[:92]
                    ctk.CTkLabel(row, text=f"{label}: {preview}", font=("Segoe UI", 12), text_color=TEXT, anchor="w").pack(side="left", fill="x", expand=True)
                    b_ins = ctk.CTkButton(row, text="Вставить", width=96, height=30, corner_radius=8,
                                          command=lambda t=text: self._camp_insert_saved(t))
                    style_button(b_ins, primary=True)
                    b_ins.pack(side="right")
            self.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    def _camp_insert_saved(self, text: str):
        handler = self.e_camp_handler.get().strip()
        t = text.replace("__HANDLER__", handler) if handler else text
        cur = self.txt_camp_texts.get("1.0", "end").strip()
        new = f"{cur}\n\n{t.strip()}" if cur else t.strip()
        self.txt_camp_texts.delete("1.0", "end")
        self.txt_camp_texts.insert("1.0", new)
        self.toast("✅ Текст вставлен в кампанию", OK)

    def _camp_test_send(self):
        target = self.e_camp_test_target.get().strip()
        ids = [aid for aid, var in self._camp_checks.items() if var.get()]
        raw = self.txt_camp_texts.get("1.0", "end").strip()
        texts = [t.strip() for t in raw.split("\n\n") if t.strip()] or ([raw] if raw else [])
        if not target:
            self.toast("Впиши @username или ID — куда отправить тест (например, свой основной аккаунт)", BAD)
            return
        if not ids:
            self.toast("Отметь хотя бы один аккаунт-отправитель", BAD)
            return
        if not texts:
            self.toast("Добавь текст рассылки", BAD)
            return
        text = texts[0].replace("{handler}", self.e_camp_handler.get().strip())
        bypass_mode = self._camp_bypass_mode()
        self.toast("🧪 Отправляю тест…", ACCENT)

        def work():
            res = self.api.campaign_test_send(ids[0], target, text, bypass_mode)
            self.after(0, lambda: self.toast(res.get("reply") or res.get("error", "Ошибка"), OK if res.get("ok") else BAD))
        threading.Thread(target=work, daemon=True).start()

    def tab_parsing(self):
        f = self.content
        ctk.CTkLabel(f, text="🔎 Парсинг и чаты", font=("Segoe UI Bold", 21), text_color=ACCENT).pack(anchor="w", padx=22, pady=(18, 6))
        ctk.CTkLabel(f, text="ИИ-поиск находит и оценивает чаты, парсинг собирает участников из чатов в базе.",
                     font=("Segoe UI", 12), text_color=MUTED).pack(anchor="w", padx=22)
        btn_row = ctk.CTkFrame(f, fg_color="transparent")
        btn_row.pack(fill="x", padx=22, pady=12)
        b1 = ctk.CTkButton(btn_row, text="🔎 ИИ-поиск чатов", height=40, corner_radius=10,
                           command=lambda: self._parse_action("find_chats"))
        style_button(b1, primary=True)
        b1.pack(side="left")
        b2 = ctk.CTkButton(btn_row, text="📥 Парсить участников", height=40, corner_radius=10,
                           command=lambda: self._parse_action("parse_chats"))
        style_button(b2)
        b2.pack(side="left", padx=8)
        b3 = ctk.CTkButton(btn_row, text="🔄 Обновить список", height=40, corner_radius=10,
                           command=self._parse_refresh)
        style_button(b3)
        b3.pack(side="left")
        self.lbl_parse_status = ctk.CTkLabel(f, text="", font=("Segoe UI", 12), text_color=MUTED)
        self.lbl_parse_status.pack(anchor="w", padx=22)
        self.txt_chats = ctk.CTkTextbox(f, corner_radius=12, fg_color=BG, text_color=TEXT, font=("Consolas", 12))
        self.txt_chats.pack(fill="both", expand=True, padx=22, pady=14)
        self._parse_refresh()

    def _parse_action(self, action: str):
        self.lbl_parse_status.configure(text="Запущено… результат придёт в список чатов, обнови его через минуту.")
        def work():
            res = self.api.run_action(action, {})
            self.after(0, lambda: self.lbl_parse_status.configure(text=res.get("reply") or res.get("error", "")))
        threading.Thread(target=work, daemon=True).start()

    def _parse_refresh(self):
        def work():
            res = self.api.chats()
            chats = res.get("chats") or []

            def show():
                self.txt_chats.delete("1.0", "end")
                if not chats:
                    self.txt_chats.insert("1.0", "Чатов в базе пока нет — запусти ИИ-поиск чатов.")
                    return
                lines = []
                for ch in chats:
                    uname = ch.get("username") or ch.get("chat_id") or "?"
                    parsed = " · спарсен ✓" if ch.get("parsed") else ""
                    lines.append(f"@{uname} · {ch.get('title') or ''} · 👥 {ch.get('members_count') or 0}{parsed}")
                self.txt_chats.insert("1.0", "\n".join(lines))
            self.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    def tab_aichat(self):
        self._aichat_sel: dict = {}
        self._aichat_acc_id = None
        self._aichat_image_path = ""
        self._aichat_image_rel = ""
        self._aichat_image_name = ""
        f = self.content
        scroll = ctk.CTkScrollableFrame(f, fg_color="transparent")
        scroll.pack(fill="both", expand=True, padx=8, pady=8)

        def card(title, sub=""):
            fr = ctk.CTkFrame(scroll, fg_color=CARD, corner_radius=16, border_width=1, border_color="#263554")
            fr.pack(fill="x", padx=16, pady=(12, 0))
            ctk.CTkLabel(fr, text=title, font=("Segoe UI Bold", 15), text_color=TEXT).pack(anchor="w", padx=18, pady=(14, 2))
            if sub:
                ctk.CTkLabel(fr, text=sub, font=("Segoe UI", 11), text_color=MUTED,
                             wraplength=780, justify="left").pack(anchor="w", padx=18)
            body = ctk.CTkFrame(fr, fg_color="transparent")
            body.pack(fill="x", padx=18, pady=(8, 14))
            return body

        ctk.CTkLabel(scroll, text="💬 ИИ-переписка аккаунта", font=("Segoe UI Bold", 22), text_color=ACCENT).pack(anchor="w", padx=18, pady=(16, 2))
        ctk.CTkLabel(scroll, text="Настройки на каждый аккаунт: текст, который ИИ отправит людям (можно вместе с картинкой), обработчик @… и промпт, по которому ИИ общается с людьми дальше. Сохраняется в базу, откат — в «🤖 ИИ-ассистент».",
                     font=("Segoe UI", 12), text_color=MUTED, wraplength=900, justify="left").pack(anchor="w", padx=18)

        b1 = card("👤 Аккаунт", "Выбери аккаунт и включи переписку — у каждого аккаунта свои настройки. Этот же текст можно брать в рассылку: «📣 Рассылка» → сохранённые тексты.")
        row = ctk.CTkFrame(b1, fg_color="transparent")
        row.pack(fill="x")
        self.aichat_menu = ctk.CTkOptionMenu(row, values=["Загрузка аккаунтов…"], height=42, corner_radius=10,
                                             command=self._aichat_on_account)
        self.aichat_menu.pack(side="left", fill="x", expand=True)
        self.aichat_enabled_var = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(b1, text="Включить ИИ-переписку для этого аккаунта",
                        variable=self.aichat_enabled_var, fg_color=ACCENT,
                        font=("Segoe UI", 13), text_color=TEXT).pack(anchor="w", pady=(12, 0))

        b2 = card("✉️ Текст людям", "Основной текст ИИ отправит человеку первым сообщением — можно вместе с картинкой. В тексте пишется обработчик {handler} или __HANDLER__ — подставится тот, что ниже.")
        ctk.CTkLabel(b2, text="Обработчик (куда вести заинтересованных):", font=("Segoe UI", 12), text_color=MUTED).pack(anchor="w", pady=(0, 4))
        self.e_aichat_handler = ctk.CTkEntry(b2, placeholder_text="@handler", height=40, corner_radius=9)
        enable_paste(self.e_aichat_handler)
        self.e_aichat_handler.pack(fill="x")
        ctk.CTkLabel(b2, text="Основной текст — ИИ отправит его человеку (можно вместе с картинкой):", font=("Segoe UI", 12), text_color=MUTED).pack(anchor="w", pady=(12, 4))
        self.txt_aichat_text = ctk.CTkTextbox(b2, height=96, corner_radius=12, fg_color=CARD2, text_color=TEXT, font=("Segoe UI", 13))
        self.txt_aichat_text.pack(fill="x")
        img_row = ctk.CTkFrame(b2, fg_color="transparent")
        img_row.pack(fill="x", pady=(12, 0))
        self.lbl_aichat_image = ctk.CTkLabel(img_row, text="🖼 Картинка: не выбрана", font=("Segoe UI", 12), text_color=TEXT)
        self.lbl_aichat_image.pack(side="left")
        b_pick = ctk.CTkButton(img_row, text="🖼 Выбрать картинку…", width=190, height=38, corner_radius=10,
                               command=self._aichat_pick_image)
        style_button(b_pick)
        b_pick.pack(side="right", padx=(8, 0))
        b_clear = ctk.CTkButton(img_row, text="✖ Убрать", width=104, height=38, corner_radius=10,
                                command=self._aichat_clear_image)
        style_button(b_clear, danger=True)
        b_clear.pack(side="right")

        b3 = card("🤖 Промпт ИИ-переписки", "Как ИИ общается с людьми после первого текста. Токены: __HANDLER__ — обработчик выше, __TEXT__ — основной текст.")
        self.txt_aichat_prompt = ctk.CTkTextbox(b3, height=170, corner_radius=12, fg_color=CARD2, text_color=TEXT, font=("Segoe UI", 12))
        self.txt_aichat_prompt.pack(fill="x")

        b_save = ctk.CTkButton(scroll, text="💾 Сохранить настройки аккаунта", height=46, corner_radius=12,
                               command=lambda: self._aichat_do("save"))
        style_button(b_save, primary=True)
        b_save.pack(fill="x", padx=16, pady=(16, 2))

        b4 = card("🧪 Проверка", "Сначала сохранит настройки, потом отправит/спросит ИИ. Сюда удобно вписать свой основной аккаунт и проверить всё на себе.")
        trow = ctk.CTkFrame(b4, fg_color="transparent")
        trow.pack(fill="x")
        self.e_aichat_target = ctk.CTkEntry(trow, placeholder_text="Кому отправить тест: @username или ID", height=40, corner_radius=9)
        enable_paste(self.e_aichat_target)
        self.e_aichat_target.pack(side="left", fill="x", expand=True, padx=(0, 8))
        b_send = ctk.CTkButton(trow, text="📤 Отправить текст+картинку", width=240, height=40, corner_radius=10,
                               command=self._aichat_test_send)
        style_button(b_send)
        b_send.pack(side="left")
        rrow = ctk.CTkFrame(b4, fg_color="transparent")
        rrow.pack(fill="x", pady=(10, 0))
        self.e_aichat_msg = ctk.CTkEntry(rrow, placeholder_text="Сообщение человека — проверить, что ответит ИИ", height=40, corner_radius=9)
        enable_paste(self.e_aichat_msg)
        self.e_aichat_msg.pack(side="left", fill="x", expand=True, padx=(0, 8))
        b_reply = ctk.CTkButton(rrow, text="🧪 Что ответит ИИ", width=240, height=40, corner_radius=10,
                                command=self._aichat_try_reply)
        style_button(b_reply)
        b_reply.pack(side="left")

        b5 = card("🖥 Журнал")
        self.txt_aichat_log = ctk.CTkTextbox(b5, height=110, corner_radius=12, fg_color=BG, text_color=TEXT, font=("Segoe UI", 12))
        self.txt_aichat_log.pack(fill="x")
        ctk.CTkFrame(scroll, fg_color="transparent").pack(pady=6)
        self._aichat_log("Выбери аккаунт выше, впиши текст, при желании выбери картинку, поправь промпт и нажми «Сохранить». "
                         "Кнопки проверки сначала сохранят настройки, потом отправят/спросят ИИ.")

        self._aichat_load_accounts()

    def _aichat_load_accounts(self):
        def work():
            res = self.api.accounts()

            def show():
                accs = res.get("accounts") or []
                self._aichat_sel = {}
                values = []
                for a in accs:
                    label = f"{a.get('phone')} · id {a.get('id')}"
                    self._aichat_sel[label] = int(a["id"])
                    values.append(label)
                if values:
                    prev = getattr(self, "_aichat_acc_id", None)
                    self.aichat_menu.configure(values=values)
                    restore = next((k for k, v in self._aichat_sel.items() if v == prev), values[0])
                    self.aichat_menu.set(restore)
                    self._aichat_acc_id = self._aichat_sel[restore]
                    if prev != self._aichat_acc_id:
                        self._aichat_load_config(self._aichat_acc_id)
                else:
                    self.aichat_menu.configure(values=["Нет аккаунтов"])
                    self._aichat_log("Аккаунтов пока нет — добавь их во вкладке «📱 TG-аккаунты».")
            self.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    def _aichat_log(self, text: str):
        try:
            self.txt_aichat_log.insert("end", text.rstrip() + "\n")
            self.txt_aichat_log.see("end")
        except Exception:
            pass

    def _aichat_image_label_update(self):
        if self._aichat_image_path:
            txt = f"🖼 Картинка: {Path(self._aichat_image_path).name} (загрузится при сохранении)"
        elif self._aichat_image_rel:
            txt = f"🖼 Картинка: {self._aichat_image_name or self._aichat_image_rel} (уже на сервере)"
        else:
            txt = "🖼 Картинка: не выбрана"
        try:
            self.lbl_aichat_image.configure(text=txt)
        except Exception:
            pass

    def _aichat_on_account(self, label: str):
        aid = self._aichat_sel.get(label)
        if aid and aid != self._aichat_acc_id:
            self._aichat_acc_id = aid
            self._aichat_load_config(aid)

    def _aichat_load_config(self, account_id: int):
        def work():
            res = self.api.aichat_settings(account_id)

            def show():
                if getattr(self, "_aichat_acc_id", None) != account_id:
                    return
                if not res.get("ok"):
                    self._aichat_log(f"⚠️ Не загрузились настройки аккаунта #{account_id}: {res.get('error', 'ошибка')}")
                    return
                cfg = res.get("config") or {}
                self.aichat_enabled_var.set(bool(cfg.get("enabled")))
                self.e_aichat_handler.delete(0, "end")
                if cfg.get("handler"):
                    self.e_aichat_handler.insert(0, cfg["handler"])
                self.txt_aichat_text.delete("1.0", "end")
                self.txt_aichat_text.insert("1.0", cfg.get("text") or "")
                self.txt_aichat_prompt.delete("1.0", "end")
                self.txt_aichat_prompt.insert("1.0", cfg.get("prompt") or "")
                self._aichat_image_path = ""
                self._aichat_image_rel = cfg.get("image") or ""
                self._aichat_image_name = cfg.get("image_name") or ""
                self._aichat_image_label_update()
                self._aichat_log(f"Настройки аккаунта #{account_id} загружены.")
            self.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    def _aichat_pick_image(self):
        from tkinter import filedialog
        path = filedialog.askopenfilename(
            title="Выбери картинку",
            filetypes=[("Картинки", "*.jpg *.jpeg *.png *.webp *.gif"), ("Все файлы", "*.*")])
        if not path:
            return
        try:
            if os.path.getsize(path) > 10 * 1024 * 1024:
                self.toast("Картинка больше 10 МБ — сожми или выбери поменьше", BAD)
                return
        except Exception:
            pass
        self._aichat_image_path = path
        self._aichat_image_name = Path(path).name
        self._aichat_image_label_update()

    def _aichat_clear_image(self):
        self._aichat_image_path = ""
        self._aichat_image_rel = ""
        self._aichat_image_name = ""
        self._aichat_image_label_update()

    def _aichat_collect(self) -> dict:  # UI thread only
        return {
            "enabled": bool(self.aichat_enabled_var.get()),
            "handler": self.e_aichat_handler.get().strip(),
            "text": self.txt_aichat_text.get("1.0", "end").strip(),
            "image": self._aichat_image_rel,
            "image_name": self._aichat_image_name,
            "prompt": self.txt_aichat_prompt.get("1.0", "end").strip(),
        }

    def _aichat_do(self, action: str, arg: str = ""):
        aid = self._aichat_acc_id
        if not aid:
            self.toast("Сначала выбери аккаунт (или добавь во вкладке «📱 TG-аккаунты»)", BAD)
            return
        cfg = self._aichat_collect()
        img_path = self._aichat_image_path
        busy = {"save": "💾 Сохраняю…", "send": "📤 Сохраняю и отправляю…", "reply": "🧪 Спрашиваю ИИ…"}[action]
        self.toast(busy, ACCENT)

        def work():
            out_cfg = dict(cfg)
            uploaded = False

            def finish(ok: bool, msg: str):
                def apply():
                    if uploaded:
                        self._aichat_image_rel = out_cfg.get("image") or ""
                        self._aichat_image_name = out_cfg.get("image_name") or ""
                        self._aichat_image_path = ""
                        self._aichat_image_label_update()
                    self._aichat_log(msg)
                    self.toast(msg.split("\n")[0][:90], OK if ok else BAD)
                self.after(0, apply)

            if img_path:
                try:
                    import base64 as _b64
                    data = Path(img_path).read_bytes()
                except Exception as e:
                    finish(False, f"Не прочитать картинку: {e}")
                    return
                up = self.api.aichat_upload_image(aid, Path(img_path).name, _b64.b64encode(data).decode())
                if not up.get("ok"):
                    finish(False, f"Загрузка картинки не удалась: {up.get('error', 'ошибка')}")
                    return
                uploaded = True
                out_cfg["image"] = up.get("image", "")
                out_cfg["image_name"] = up.get("image_name", Path(img_path).name)
            saved = self.api.aichat_save(aid, out_cfg)
            if not saved.get("ok"):
                finish(False, f"Не удалось сохранить: {saved.get('error', 'ошибка')}")
                return
            if action == "send":
                res = self.api.aichat_send(aid, arg)
                finish(bool(res.get("ok")), res.get("reply") or res.get("error", "Ошибка отправки"))
            elif action == "reply":
                res = self.api.aichat_reply(aid, arg)
                if res.get("ok"):
                    finish(True, f"🤖 ИИ ответит так:\n{res.get('reply', '')}")
                else:
                    finish(False, res.get("error", "ИИ не ответил"))
            else:
                finish(True, saved.get("reply") or "✅ Настройки сохранены")
        threading.Thread(target=work, daemon=True).start()

    def _aichat_test_send(self):
        target = self.e_aichat_target.get().strip()
        if not target:
            self.toast("Укажи, кому отправить тест: @username или ID", BAD)
            return
        self._aichat_do("send", target)

    def _aichat_try_reply(self):
        msg = self.e_aichat_msg.get().strip()
        if not msg:
            self.toast("Впиши сообщение человека для проверки", BAD)
            return
        self._aichat_do("reply", msg)

    # ------------------------------------------------------------------
    # MONITORING: accounts -> people -> conversation + funnel + logs
    # ------------------------------------------------------------------
    def tab_monitor(self):
        self._mon_acc_id = None  # None = not chosen yet, 0 = all accounts
        self._mon_person: dict | None = None
        self._mon_accounts_data: list = []
        self._mon_people: list = []
        self._mon_log_kind = "all"
        self._mon_mode = "people"
        self._mon_chat = None
        self._mon_dialogs: list = []
        f = self.content
        f.grid_columnconfigure(0, weight=1)
        f.grid_rowconfigure(1, weight=1)
        f.grid_rowconfigure(2, weight=0)

        head = ctk.CTkFrame(f, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=20, pady=(16, 4))
        ctk.CTkLabel(head, text="🛰 Мониторинг аккаунтов", font=("Segoe UI Bold", 21), text_color=ACCENT).pack(side="left")
        ctk.CTkLabel(head, text="аккаунт → человек → переписка и статус",
                     font=("Segoe UI", 12), text_color=MUTED).pack(side="left", padx=12)
        b_ref = ctk.CTkButton(head, text="🔄 Обновить всё", width=160, height=36, corner_radius=10,
                              command=self._mon_refresh_all)
        style_button(b_ref, primary=True)
        b_ref.pack(side="right")

        cols = ctk.CTkFrame(f, fg_color="transparent")
        cols.grid(row=1, column=0, sticky="nsew", padx=20, pady=(6, 10))
        cols.grid_columnconfigure(0, weight=0, minsize=292)
        cols.grid_columnconfigure(1, weight=1)
        cols.grid_columnconfigure(2, weight=0, minsize=360)
        cols.grid_rowconfigure(0, weight=1)

        left = ctk.CTkFrame(cols, fg_color=CARD, corner_radius=14, border_width=1, border_color="#263554")
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        ctk.CTkLabel(left, text="📱 Аккаунты", font=("Segoe UI Semibold", 14), text_color=TEXT).pack(anchor="w", padx=12, pady=(12, 4))
        self.mon_acc_box = ctk.CTkScrollableFrame(left, fg_color="transparent")
        self.mon_acc_box.pack(fill="both", expand=True, padx=6, pady=(0, 8))
        ctk.CTkLabel(self.mon_acc_box, text="Загрузка…", font=("Segoe UI", 12), text_color=MUTED).pack(anchor="w", padx=8)

        mid = ctk.CTkFrame(cols, fg_color=CARD, corner_radius=14, border_width=1, border_color="#263554")
        mid.grid(row=0, column=1, sticky="nsew", padx=(0, 10))
        mid_head = ctk.CTkFrame(mid, fg_color="transparent")
        mid_head.pack(fill="x", padx=12, pady=(12, 4))
        self.lbl_mon_mid = ctk.CTkLabel(mid_head, text="👥 Люди и переписки", font=("Segoe UI Semibold", 14), text_color=TEXT)
        self.lbl_mon_mid.pack(side="left")
        self._mon_mode_btns: dict = {}
        for mode, txt in (("people", "👥 Люди"), ("chats", "💬 Все чаты")):
            b = ctk.CTkButton(mid_head, text=txt, width=118, height=30, corner_radius=8,
                              command=lambda m=mode: self._mon_set_mode(m))
            style_button(b, primary=(mode == "people"))
            b.pack(side="right", padx=3)
            self._mon_mode_btns[mode] = b
        self.mon_people_box = ctk.CTkScrollableFrame(mid, fg_color="transparent")
        self.mon_people_box.pack(fill="both", expand=True, padx=6, pady=(0, 8))
        ctk.CTkLabel(self.mon_people_box, text="Сначала выбери аккаунт слева.", font=("Segoe UI", 12), text_color=MUTED).pack(anchor="w", padx=8)

        right = ctk.CTkFrame(cols, fg_color=CARD, corner_radius=14, border_width=1, border_color="#263554")
        right.grid(row=0, column=2, sticky="nsew")
        self.mon_person_label = ctk.CTkLabel(right, text="👤 Выбери человека в середине", font=("Segoe UI Semibold", 14), text_color=TEXT)
        self.mon_person_label.pack(anchor="w", padx=12, pady=(12, 4))
        self.mon_funnel_box = ctk.CTkFrame(right, fg_color="transparent")
        self.mon_funnel_box.pack(fill="x", padx=12)
        srow = ctk.CTkFrame(right, fg_color="transparent")
        srow.pack(fill="x", padx=12, pady=(8, 2))
        self.mon_stage_btns: list = []
        for txt, stage, danger in [("➡️ Перешёл", "transitioned", False), ("🎣 Заманил", "converted", False),
                                   ("🚫 Отказ", "refused", True), ("↺ Авто", "auto", False)]:
            b = ctk.CTkButton(srow, text=txt, height=32, corner_radius=9,
                              command=lambda s=stage: self._mon_set_stage(s))
            style_button(b, danger=danger)
            self.mon_stage_btns.append(b)
            b.pack(side="left", fill="x", expand=True, padx=2)
        ctk.CTkLabel(right, text="💬 Переписка", font=("Segoe UI Semibold", 13), text_color=TEXT).pack(anchor="w", padx=12, pady=(8, 2))
        self.mon_thread_box = ctk.CTkScrollableFrame(right, fg_color="transparent")
        self.mon_thread_box.pack(fill="both", expand=True, padx=6, pady=(0, 8))
        send_row = ctk.CTkFrame(right, fg_color="transparent")
        send_row.pack(fill="x", padx=12, pady=(0, 10))
        self.e_mon_send = ctk.CTkEntry(send_row, placeholder_text="Сообщение в этот чат…", height=38, corner_radius=9)
        enable_paste(self.e_mon_send)
        self.e_mon_send.pack(side="left", fill="x", expand=True, padx=(0, 8))
        b_send = ctk.CTkButton(send_row, text="📤", width=52, height=38, corner_radius=9, command=self._mon_send_chat)
        style_button(b_send, primary=True)
        b_send.pack(side="left")
        self.mon_send_row = send_row
        send_row.pack_forget()

        logs_wrap = ctk.CTkFrame(f, fg_color="transparent")
        logs_wrap.grid(row=2, column=0, sticky="ew", padx=20, pady=(0, 14))
        lrow = ctk.CTkFrame(logs_wrap, fg_color="transparent")
        lrow.pack(fill="x", pady=(0, 6))
        ctk.CTkLabel(lrow, text="🖥 Логи", font=("Segoe UI Semibold", 14), text_color=TEXT).pack(side="left", padx=(0, 12))
        self.mon_log_btns: dict = {}
        for kind, txt in [("all", "Всё вместе"), ("warmup", "🔥 Прогрев"), ("send", "📣 Рассылка"), ("incoming", "💬 Входящие")]:
            b = ctk.CTkButton(lrow, text=txt, width=130, height=32, corner_radius=9,
                              command=lambda k=kind: self._mon_set_log_kind(k))
            style_button(b, primary=(kind == "all"))
            b.pack(side="left", padx=3)
            self.mon_log_btns[kind] = b
        b_lref = ctk.CTkButton(lrow, text="🔄 Логи", width=100, height=32, corner_radius=9,
                               command=self._mon_load_logs)
        style_button(b_lref)
        b_lref.pack(side="right")
        self.mon_logs_box = ctk.CTkScrollableFrame(logs_wrap, fg_color=BG, corner_radius=12, height=168)
        self.mon_logs_box.pack(fill="x")

        self._mon_refresh_all()

    def _mon_refresh_all(self):
        def work():
            res = self.api.monitor_accounts()

            def show():
                accs = res.get("accounts") or []
                self._mon_accounts_data = accs
                ids = [int(a["id"]) for a in accs]
                if getattr(self, "_mon_acc_id", None) is None:
                    self._mon_acc_id = ids[0] if ids else 0
                elif self._mon_acc_id != 0 and self._mon_acc_id not in ids:
                    self._mon_acc_id = ids[0] if ids else 0
                self._mon_render_accounts()
                self._mon_load_conversations()
                self._mon_load_logs()
            self.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    def _mon_render_accounts(self):
        for w in self.mon_acc_box.winfo_children():
            w.destroy()
        total_persons = 0

        def acc_btn(aid, title, sub, height=56):
            b = ctk.CTkButton(self.mon_acc_box, text=f"{title}\n{sub}", height=height, anchor="w", corner_radius=10,
                              command=lambda a=aid: self._mon_select_account(a))
            style_button(b, primary=(self._mon_acc_id == aid))
            b.pack(fill="x", pady=3, padx=4)

        for a in self._mon_accounts_data:
            total_persons += int((a.get("stats") or {}).get("persons") or 0)
        acc_btn(0, "🌐 Все аккаунты", f"людей всего: {total_persons}")
        if not self._mon_accounts_data:
            ctk.CTkLabel(self.mon_acc_box, text="Аккаунтов пока нет — добавь во вкладке «📱 TG-аккаунты».",
                         font=("Segoe UI", 12), text_color=MUTED, wraplength=260).pack(anchor="w", padx=8, pady=6)
            return
        for a in self._mon_accounts_data:
            st = a.get("stats") or {}
            title = f"{SPAM_DOT.get(str(a.get('spam_status')), '⚪')} {a.get('phone') or a.get('id')}"
            sub = (f"📨{st.get('sent', 0)} 💬{st.get('replied', 0)} 👀{st.get('interested', 0)} "
                   f"➡️{st.get('transitioned', 0)} 🎣{st.get('converted', 0)} · 🔥день {a.get('warmup_day', 1)} · сегодня {a.get('sent_today', 0)}")
            _px = a.get("proxy") or {}
            _px_txt = f"🌐 {_px.get('protocol')} {_px.get('host')}:{_px.get('port')}" if _px else "🌐 без прокси (прямой IP)"
            acc_btn(int(a["id"]), title, f"{sub}\n{_px_txt}", height=76)

    def _mon_select_account(self, account_id: int):
        self._mon_acc_id = int(account_id or 0)
        self._mon_person = None
        self._mon_render_accounts()
        try:
            self.mon_person_label.configure(text="👤 Выбери человека в середине")
            for w in self.mon_funnel_box.winfo_children():
                w.destroy()
            for w in self.mon_thread_box.winfo_children():
                w.destroy()
        except Exception:
            pass
        self._mon_chat = None
        self._mon_load_conversations()
        self._mon_load_logs()

    def _mon_load_conversations(self):
        aid = int(getattr(self, "_mon_acc_id", 0) or 0)
        if getattr(self, "_mon_mode", "people") == "chats":
            self._mon_load_dialogs()
            return

        def work():
            res = self.api.monitor_conversations(aid or None)

            def show():
                if not res.get("ok"):
                    self.toast(res.get("error", "Не загрузились переписки"), BAD)
                    return
                self._mon_people = res.get("people") or []
                self._mon_render_people()
            self.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    def _mon_render_people(self):
        for w in self.mon_people_box.winfo_children():
            w.destroy()
        aid = int(getattr(self, "_mon_acc_id", 0) or 0)
        self.lbl_mon_mid.configure(text=f"👥 Люди и переписки — {'все аккаунты' if aid == 0 else 'аккаунт #' + str(aid)}")
        if not self._mon_people:
            ctk.CTkLabel(self.mon_people_box, text="Переписок пока нет. Отправь первую рассылку или тест из «💬 ИИ-переписка» — человек появится здесь.",
                         font=("Segoe UI", 12), text_color=MUTED, wraplength=420).pack(anchor="w", padx=8, pady=8)
            return
        for p in self._mon_people:
            stage = str(p.get("stage") or "sent")
            meta = STAGE_META.get(stage, (str(p.get("stage_label") or stage), MUTED))
            manual_mark = " ✋" if p.get("manual_stage") not in (None, "auto") else ""
            snippet = (p.get("last_incoming") or p.get("last_outgoing") or "—")[:64]
            when = str(p.get("last_at") or "")[5:16]
            is_sel = bool(self._mon_person) and str(self._mon_person.get("user_id")) == str(p.get("user_id")) \
                and int(self._mon_person.get("account_id") or 0) == int(p.get("account_id") or 0)
            b = ctk.CTkButton(self.mon_people_box,
                              text=f"{meta[0]}{manual_mark} · @{p.get('username')}\n{snippet} · {when}",
                              height=54, anchor="w", corner_radius=10,
                              command=lambda pp=p: self._mon_select_person(pp))
            style_button(b, primary=is_sel)
            b.pack(fill="x", pady=3, padx=4)

    def _mon_select_person(self, person: dict):
        self._mon_person = {"account_id": int(person.get("account_id") or 0),
                            "user_id": str(person.get("user_id") or ""),
                            "username": str(person.get("username") or "")}
        self._mon_render_people()
        self._mon_load_thread()

    def _mon_load_thread(self):
        person = dict(getattr(self, "_mon_person", None) or {})
        if not person.get("user_id"):
            return

        def work():
            res = self.api.monitor_thread(int(person.get("account_id") or 0), str(person["user_id"]))

            def show():
                cur = getattr(self, "_mon_person", None) or {}
                if str(cur.get("user_id")) != str(person.get("user_id")):
                    return
                if not res.get("ok"):
                    self.toast(res.get("error", "Не загрузилась переписка"), BAD)
                    return
                self.mon_person_label.configure(text=f"👤 @{res.get('username') or person.get('username')} · id {res.get('user_id')}")
                self._mon_render_funnel(str(res.get("stage") or "sent"))
                self._mon_render_thread(res.get("messages") or [])
            self.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    def _mon_render_funnel(self, stage: str):
        for w in self.mon_funnel_box.winfo_children():
            w.destroy()
        rank = STAGE_FUNNEL.index(stage) if stage in STAGE_FUNNEL else -1
        for i, st in enumerate(STAGE_FUNNEL):
            reached = rank >= 0 and i <= rank
            col = STAGE_META[st][1] if reached else MUTED
            row = ctk.CTkFrame(self.mon_funnel_box, fg_color="transparent")
            row.pack(fill="x", pady=1)
            ctk.CTkLabel(row, text="●", font=("Segoe UI", 13), text_color=col).pack(side="left", padx=(2, 6))
            ctk.CTkLabel(row, text=STAGE_META[st][0],
                         font=("Segoe UI Semibold" if st == stage else "Segoe UI", 12),
                         text_color=col).pack(side="left")
            if st == stage:
                ctk.CTkLabel(row, text="← сейчас", font=("Segoe UI", 11), text_color=col).pack(side="left", padx=8)
        if stage == "refused":
            row = ctk.CTkFrame(self.mon_funnel_box, fg_color="transparent")
            row.pack(fill="x", pady=1)
            ctk.CTkLabel(row, text="●", font=("Segoe UI", 13), text_color=STAGE_META["refused"][1]).pack(side="left", padx=(2, 6))
            ctk.CTkLabel(row, text="🚫 Отказ", font=("Segoe UI Semibold", 12), text_color=STAGE_META["refused"][1]).pack(side="left")

    def _mon_render_thread(self, messages: list):
        for w in self.mon_thread_box.winfo_children():
            w.destroy()
        if not messages:
            ctk.CTkLabel(self.mon_thread_box, text="Сообщений пока нет.", font=("Segoe UI", 12), text_color=MUTED).pack(anchor="w", padx=8, pady=8)
            return
        for m in messages:
            is_out = str(m.get("dir")) == "out"
            row = ctk.CTkFrame(self.mon_thread_box, fg_color="transparent")
            row.pack(fill="x", pady=3, padx=6)
            who = "📤 Аккаунт" if is_out else "👤 Собеседник"
            when = str(m.get("time") or "")[5:16]
            lab = ctk.CTkLabel(row, text=f"{who} · {when}\n{m.get('text') or '…'}",
                               fg_color="#12352a" if is_out else "#1e2c47", corner_radius=10,
                               wraplength=330, justify="left", text_color=TEXT, font=("Segoe UI", 12))
            lab.pack(anchor="e" if is_out else "w", padx=8, pady=4, ipadx=8, ipady=4)

    def _mon_set_stage(self, stage: str):
        person = getattr(self, "_mon_person", None)
        if not person or not person.get("user_id"):
            self.toast("Сначала выбери человека в середине", BAD)
            return
        acc_id, uid = int(person.get("account_id") or 0), str(person["user_id"])

        def work():
            res = self.api.monitor_set_stage(acc_id, uid, stage)

            def show():
                self.toast(res.get("reply") or res.get("error", "Ошибка"), OK if res.get("ok") else BAD)
                if res.get("ok"):
                    self._mon_load_conversations()
                    self._mon_load_thread()
            self.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    def _mon_set_mode(self, mode: str):
        aid = int(getattr(self, "_mon_acc_id", 0) or 0)
        if mode == "chats" and aid == 0:
            self.toast("Выбери конкретный аккаунт слева — чаты собираются по аккаунту", BAD)
            mode = "people"
        self._mon_mode = mode
        for k, b in getattr(self, "_mon_mode_btns", {}).items():
            style_button(b, primary=(k == mode))
        for b in getattr(self, "mon_stage_btns", []) or []:
            try:
                b.configure(state="disabled" if mode == "chats" else "normal")
            except Exception:
                pass
        if mode == "chats":
            try:
                self.mon_send_row.pack(fill="x", padx=12, pady=(0, 10))
            except Exception:
                pass
            self._mon_chat = None
            self._mon_load_dialogs()
        else:
            try:
                self.mon_send_row.pack_forget()
            except Exception:
                pass
            self._mon_load_conversations()

    def _mon_load_dialogs(self):
        aid = int(getattr(self, "_mon_acc_id", 0) or 0)
        if not aid:
            return

        def work():
            res = self.api.monitor_dialogs(aid, 80)

            def show():
                if not res.get("ok"):
                    self.toast(res.get("error", "Не загрузились чаты"), BAD)
                    self._mon_dialogs = []
                else:
                    self._mon_dialogs = res.get("dialogs") or []
                self._mon_render_dialogs()
            self.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    def _mon_render_dialogs(self):
        for w in self.mon_people_box.winfo_children():
            w.destroy()
        aid = int(getattr(self, "_mon_acc_id", 0) or 0)
        self.lbl_mon_mid.configure(text=f"💬 Все чаты — аккаунт #{aid}" if aid else "💬 Все чаты")
        if not self._mon_dialogs:
            ctk.CTkLabel(self.mon_people_box, text="Чатов пока нет или список ещё грузится. Выбери аккаунт слева — подтянутся все его диалоги.",
                         font=("Segoe UI", 12), text_color=MUTED, wraplength=420).pack(anchor="w", padx=8, pady=8)
            return
        kind_icon = {"user": "👤", "group": "👥", "channel": "📢", "bot": "🤖"}
        for d in self._mon_dialogs:
            unread = f" · ●{d.get('unread')}" if d.get("unread") else ""
            who = d.get("username") or str(d.get("peer_id"))
            snippet = (d.get("last_text") or "—").replace("\n", " ")[:54]
            when = str(d.get("last_time") or "")[5:16]
            is_sel = bool(getattr(self, "_mon_chat", None)) and int(self._mon_chat.get("peer_id") or 0) == int(d.get("peer_id") or 0)
            b = ctk.CTkButton(self.mon_people_box,
                              text=f"{kind_icon.get(str(d.get('kind')), '💬')} {d.get('name') or who}{unread}\n{who} · {snippet} · {when}",
                              height=54, anchor="w", corner_radius=10,
                              command=lambda dc=d: self._mon_select_chat(dc))
            style_button(b, primary=is_sel)
            b.pack(fill="x", pady=3, padx=4)

    def _mon_select_chat(self, dchat: dict):
        self._mon_chat = {"peer_id": int(dchat.get("peer_id") or 0),
                          "name": dchat.get("name") or "", "username": dchat.get("username") or ""}
        self._mon_render_dialogs()
        self.mon_person_label.configure(
            text=f"💬 {self._mon_chat['name'] or self._mon_chat['username']} · id {self._mon_chat['peer_id']}")
        for w in self.mon_funnel_box.winfo_children():
            w.destroy()
        ctk.CTkLabel(self.mon_funnel_box, text="Режим всех чатов: пиши сообщением снизу, правь ✏️ и удаляй 🗑 свои сообщения — полный доступ от аккаунта.",
                     font=("Segoe UI", 11), text_color=MUTED, wraplength=360, justify="left").pack(anchor="w", pady=2)
        self._mon_load_chat_messages()

    def _mon_load_chat_messages(self):
        chat = dict(getattr(self, "_mon_chat", None) or {})
        aid = int(getattr(self, "_mon_acc_id", 0) or 0)
        if not chat.get("peer_id"):
            return

        def work():
            res = self.api.monitor_chat(aid, int(chat["peer_id"]), 60)

            def show():
                cur = getattr(self, "_mon_chat", None) or {}
                if int(cur.get("peer_id") or 0) != int(chat["peer_id"]):
                    return
                if not res.get("ok"):
                    self.toast(res.get("error", "Не загрузились сообщения"), BAD)
                    return
                self._mon_render_chat_thread(res.get("messages") or [])
            self.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    def _mon_render_chat_thread(self, messages: list):
        for w in self.mon_thread_box.winfo_children():
            w.destroy()
        if not messages:
            ctk.CTkLabel(self.mon_thread_box, text="Сообщений пока нет — напиши первое вниз.",
                         font=("Segoe UI", 12), text_color=MUTED).pack(anchor="w", padx=8, pady=8)
            return
        for m in messages:
            is_out = bool(m.get("out"))
            row = ctk.CTkFrame(self.mon_thread_box, fg_color="transparent")
            row.pack(fill="x", pady=3, padx=6)
            who = "📤 Аккаунт" if is_out else "👤 Собеседник"
            when = str(m.get("time") or "")[5:16]
            edited = " · ред." if m.get("edited") else ""
            lab = ctk.CTkLabel(row, text=f"{who} · {when}{edited}\n{m.get('text') or '…'}",
                               fg_color="#12352a" if is_out else "#1e2c47", corner_radius=10,
                               wraplength=300, justify="left", text_color=TEXT, font=("Segoe UI", 12))
            lab.pack(anchor="e" if is_out else "w", padx=8, pady=4, ipadx=8, ipady=4)
            if is_out:
                arow = ctk.CTkFrame(row, fg_color="transparent")
                arow.pack(anchor="e", padx=8)
                b_edit = ctk.CTkButton(arow, text="✏️", width=38, height=28, corner_radius=7,
                                       command=lambda mid=m.get("id"), t=m.get("text") or "": self._mon_edit_chat(mid, t))
                style_button(b_edit)
                b_edit.pack(side="left", padx=2)
                b_del = ctk.CTkButton(arow, text="🗑", width=38, height=28, corner_radius=7,
                                      command=lambda mid=m.get("id"): self._mon_delete_chat(mid))
                style_button(b_del, danger=True)
                b_del.pack(side="left", padx=2)

    def _mon_send_chat(self):
        chat = getattr(self, "_mon_chat", None) or {}
        text = self.e_mon_send.get().strip()
        if not chat.get("peer_id"):
            self.toast("Сначала выбери чат в середине", BAD)
            return
        if not text:
            return
        aid = int(getattr(self, "_mon_acc_id", 0) or 0)
        peer_id = int(chat["peer_id"])
        self.e_mon_send.delete(0, "end")

        def work():
            res = self.api.monitor_send(aid, peer_id, text)
            self.after(0, lambda: (self.toast(res.get("reply") or res.get("error", "Ошибка"), OK if res.get("ok") else BAD),
                                   self._mon_load_chat_messages()))
        threading.Thread(target=work, daemon=True).start()

    def _mon_edit_chat(self, message_id, old_text: str):
        chat = getattr(self, "_mon_chat", None) or {}
        if not chat.get("peer_id") or not message_id:
            return
        dlg = ctk.CTkInputDialog(title="✏️ Изменить сообщение", text="Новый текст:")
        new_text = dlg.get_input()
        if not new_text or not new_text.strip():
            return
        aid = int(getattr(self, "_mon_acc_id", 0) or 0)
        peer_id = int(chat["peer_id"])

        def work():
            res = self.api.monitor_edit(aid, peer_id, int(message_id), new_text.strip())
            self.after(0, lambda: (self.toast(res.get("reply") or res.get("error", "Ошибка"), OK if res.get("ok") else BAD),
                                   self._mon_load_chat_messages()))
        threading.Thread(target=work, daemon=True).start()

    def _mon_delete_chat(self, message_id):
        chat = getattr(self, "_mon_chat", None) or {}
        if not chat.get("peer_id") or not message_id:
            return
        aid = int(getattr(self, "_mon_acc_id", 0) or 0)
        peer_id = int(chat["peer_id"])

        def work():
            res = self.api.monitor_delete(aid, peer_id, [int(message_id)])
            self.after(0, lambda: (self.toast(res.get("reply") or res.get("error", "Ошибка"), OK if res.get("ok") else BAD),
                                   self._mon_load_chat_messages()))
        threading.Thread(target=work, daemon=True).start()

    def _mon_set_log_kind(self, kind: str):
        self._mon_log_kind = kind
        for k, b in getattr(self, "mon_log_btns", {}).items():
            style_button(b, primary=(k == kind))
        self._mon_load_logs()

    def _mon_load_logs(self):
        kind = getattr(self, "_mon_log_kind", "all")
        aid = int(getattr(self, "_mon_acc_id", 0) or 0)

        def work():
            res = self.api.monitor_logs(kind, aid or None, 80)

            def show():
                if not res.get("ok"):
                    self.toast(res.get("error", "Не загрузились логи"), BAD)
                    return
                self._mon_render_logs(res.get("logs") or [])
            self.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    def _mon_render_logs(self, rows: list):
        for w in self.mon_logs_box.winfo_children():
            w.destroy()
        if not rows:
            ctk.CTkLabel(self.mon_logs_box, text="Логов пока нет — запусти прогрев, рассылку или напиши тест из «💬 ИИ-переписка».",
                         font=("Segoe UI", 12), text_color=MUTED).pack(anchor="w", padx=10, pady=8)
            return
        for r in rows:
            kind = str(r.get("kind") or "")
            klabel, kcol = LOG_KIND_META.get(kind, (kind, MUTED))
            status = str(r.get("status") or "")
            scol = OK if status in ("ok", "done", "success") else BAD if status.startswith(("error", "fail")) else MUTED
            row = ctk.CTkFrame(self.mon_logs_box, fg_color=CARD2, corner_radius=8)
            row.pack(fill="x", pady=2, padx=4)
            ctk.CTkLabel(row, text=str(r.get("time") or "")[5:19], font=("Consolas", 10), text_color=MUTED).pack(side="left", padx=(10, 6), pady=5)
            ctk.CTkLabel(row, text=klabel, font=("Segoe UI Semibold", 12), text_color=kcol).pack(side="left", padx=(0, 8))
            ctk.CTkLabel(row, text=str(r.get("phone") or "—"), font=("Segoe UI", 12), text_color=TEXT).pack(side="left", padx=(0, 8))
            main_txt = f"{r.get('target') or ''} · {str(r.get('text') or '')[:110]}"
            ctk.CTkLabel(row, text=main_txt, font=("Segoe UI", 12), text_color=TEXT, wraplength=540, anchor="w").pack(side="left", fill="x", expand=True, padx=(0, 8))
            if r.get("error"):
                ctk.CTkLabel(row, text=str(r["error"])[:80], font=("Segoe UI", 11), text_color=BAD).pack(side="left", padx=(0, 8))
            ctk.CTkLabel(row, text=f"[{status or '…'}]", font=("Consolas", 11), text_color=scol).pack(side="right", padx=(0, 10))

    def tab_prompt(self):
        f = self.content
        ctk.CTkLabel(f, text="📝 Системный промпт ИИ (Cloudflare)", font=("Segoe UI Bold", 22), text_color=ACCENT).pack(anchor="w", padx=22, pady=(18, 6))
        ctk.CTkLabel(f, text="Хранится на сервере · сразу применяется в exe, Telegram-боте и веб-панели · изменение откатывается",
                     font=("Segoe UI", 12), text_color=MUTED).pack(anchor="w", padx=22)
        res = self.api.get_prompt()
        self.txt_prompt = ctk.CTkTextbox(f, corner_radius=12, fg_color=BG, text_color=TEXT, font=("Consolas", 12))
        self.txt_prompt.pack(fill="both", expand=True, padx=22, pady=14)
        self.txt_prompt.insert("1.0", res.get("prompt", ""))
        b = ctk.CTkButton(f, text="💾 Сохранить промпт (с откатом)", height=42, corner_radius=10,
                          command=self.save_prompt)
        style_button(b, primary=True)
        b.pack(fill="x", padx=22, pady=(0, 18))

    def save_prompt(self):
        res = self.api.set_prompt(self.txt_prompt.get("1.0", "end").strip())
        self.toast(res.get("reply") or res.get("error", ""), OK if res.get("ok") else BAD)

    def tab_update(self):
        f = self.content
        ctk.CTkLabel(f, text="⬆️ Автообновление", font=("Segoe UI Bold", 22), text_color=ACCENT).pack(anchor="w", padx=22, pady=(18, 6))
        ctk.CTkLabel(f, text="Если выйдет новая версия — этот же exe скачает её, заменит себя (именно тот файл, с которого ты запустился, хоть на рабочем столе) и запустится снова. Если на рабочем столе лежит ещё одна копия net_error_bot.exe — она тоже станет новой версией. Браузер не открывается.",
                     font=("Segoe UI", 12), text_color=MUTED).pack(anchor="w", padx=22)
        ctk.CTkLabel(f, text=f"📂 Сейчас запущен: {sys.executable}\nПосле обновления свежая версия ляжет сюда же, в AppData и на рабочий стол, а ярлык «NetError» на рабочем столе будет указывать на неё.",
                     font=("Segoe UI", 11), text_color=MUTED, justify="left").pack(anchor="w", padx=22, pady=(6, 0))
        self._upd_info: dict = {}
        self.txt_upd = ctk.CTkTextbox(f, corner_radius=12, fg_color=BG, text_color=TEXT, font=("Segoe UI", 13))
        self.txt_upd.pack(fill="both", expand=True, padx=22, pady=14)
        self.btn_upd = ctk.CTkButton(f, text="🔄 Проверить сейчас", height=42, corner_radius=10, command=self.check_upd)
        style_button(self.btn_upd, primary=True)
        self.btn_upd.pack(fill="x", padx=22, pady=(0, 18))
        pending = getattr(self, "_pending_upd_info", {}) or {}
        if update_available(pending):
            self._upd_info = pending
            self._upd_show(f"Текущая версия: {pending.get('current')}\nПоследняя: {pending.get('latest')}\n"
                           "Статус: ⬇️ Доступно обновление — нажми кнопку ниже: новый exe скачается, "
                           "заменит именно этот файл (хоть на рабочем столе) и запустится снова.")
            self.btn_upd.configure(text="⬇️ Скачать и обновить сейчас", state="normal", command=self.apply_upd)
        else:
            self.check_upd()

    def _upd_show(self, text: str):
        self.txt_upd.delete("1.0", "end")
        self.txt_upd.insert("1.0", text)

    def check_upd(self):
        self.btn_upd.configure(text="🔄 Проверяю…", state="disabled")

        def work():
            info = self.api.check_update()

            def done():
                self._upd_info = info
                avail = update_available(info)
                status = ("⬇️ Доступно обновление — нажми кнопку ниже: новый exe скачается, "
                          "заменит этот и перезапустится сам." if avail else
                          "✅ У тебя актуальная версия — ничего скачивать не нужно.")
                txt = (f"Текущая версия: {info.get('current')}\nПоследняя: {info.get('latest')}\n"
                       f"Статус: {status}\n\n{info.get('notes', '')[:800]}")
                self._upd_show(txt)
                if avail:
                    self.btn_upd.configure(text="⬇️ Скачать и обновить сейчас", state="normal", command=self.apply_upd)
                else:
                    self.btn_upd.configure(text="✅ Актуально — проверить ещё раз", state="normal", command=self.check_upd)
            self.after(0, done)
        threading.Thread(target=work, daemon=True).start()

    def apply_upd(self):
        url = (self._upd_info or {}).get("exe_url")
        if not url:
            self.toast("Сначала проверь обновления", BAD)
            return
        self.btn_upd.configure(text="⬇️ Скачиваю обновление…", state="disabled")
        last_pct = [-1]

        def progress(done_b: int, total: int):
            pct = int(done_b * 100 / total) if total else -1
            if pct == last_pct[0]:
                return
            last_pct[0] = pct
            label = f"{pct}%" if pct >= 0 else "…"
            mb = done_b // (1024 * 1024)
            self.after(0, lambda: self._upd_show(f"⬇️ Скачиваю обновление… {label} ({mb} МБ)\nНе закрывай окно."))

        def work():
            try:
                path = self.api.download_update(url, progress_cb=progress)
                self.api.apply_update(path)
            except Exception as e:  # noqa: BLE001
                def fail():
                    self._upd_show(f"❌ Ошибка обновления: {e}")
                    self.btn_upd.configure(text="⬇️ Скачать и обновить сейчас", state="normal", command=self.apply_upd)
                    self.toast(f"Ошибка обновления: {e}", BAD)
                self.after(0, fail)
                return

            def restart():
                self.toast("♻️ Перезапускаюсь с новой версией…", OK)
                self.destroy()
                # Immediate exit (not sys.exit): release the exe file locks
                # NOW so the updater bat can replace us without a lingering
                # process keeping the old image alive.
                os._exit(0)
            self.after(0, restart)
        threading.Thread(target=work, daemon=True).start()


if __name__ == "__main__":
    App().mainloop()
