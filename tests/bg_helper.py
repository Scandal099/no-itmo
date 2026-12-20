"""Фоновое topmost-окно в отдельном процессе для проверки click-through.

Запускается тестом clickthrough_app_test.py:
    python bg_helper.py <log_path> <ready_path>
Пишет в лог клики и колесо мыши, которые до него дошли.
"""

from __future__ import annotations

import pathlib
import sys
import tkinter as tk

log_path = pathlib.Path(sys.argv[1])
ready_path = pathlib.Path(sys.argv[2])
log_path.write_text("", encoding="utf-8")

root = tk.Tk()
root.title("bg-helper")
root.geometry("1700x1000+0+40")
root.configure(bg="#2ecc71")
root.attributes("-topmost", True)
label = tk.Label(
    root, text="BG HELPER PROCESS", bg="#2ecc71", fg="#083b1c", font=("Segoe UI", 24, "bold")
)
label.pack(fill="both", expand=True)


def append(line: str) -> None:
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def on_click(event):
    append(f"click {event.x_root} {event.y_root}")


def on_wheel(event):
    append(f"wheel {event.delta}")


for widget in (root, label):
    widget.bind("<Button-1>", on_click)
    widget.bind("<MouseWheel>", on_wheel)

root.update_idletasks()
root.update()
root.lift()
ready_path.write_text("ready", encoding="utf-8")
root.after(90000, root.destroy)
root.mainloop()
